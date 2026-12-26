"""ModalProvider — the Modal shim for host.compute.create("byoc:modal").

The only file in OpenAI4S that imports the Modal SDK, and it does so inside
``import_and_patch``, never at module top level: the confined helper loads this
module after the baseline environment scrub, and the SDK import happens only
after the second scrub and after the credential has arrived on the helper's
stdin. The token is handed to ``modal.Client.from_credentials`` directly; it is
never written to ``os.environ``, and nothing here reads ``MODAL_*`` variables.

A handle's "sandbox" is a Modal Sandbox on the user's own Modal account: a
container whose main process sleeps until its lifetime runs out or the handle
is closed. The base ``ByocResident`` untars inputs through ``exec`` into a
directory under ``/work``, one for each job, launches the job wrapper there
detached, polls its ``.phase`` and harvests its ``out.tar.gz``, exactly as for
every other byoc provider. Ownership rides Modal sandbox tags, applied at create
time with the install-id tag merged last.

No sandbox has been created on a live Modal account. The offline suite drives
this file through a fake ``modal`` module that implements only the calls below.
They were checked against the real ``modal`` 1.7.0 package (every call and
keyword exists, and a made-up token is refused by the live service and comes
back ``unauthorized``); a maintainer with an account should still run one job:

  modal.Client.from_credentials(token_id, token_secret)
  modal.App.lookup(name, create_if_missing=True, client=...)
  modal.Image.debian_slim(python_version=...) / modal.Image.from_registry(tag, add_python=...)
  modal.Sandbox.create(*cmd, app=, image=, timeout=, tags=, gpu=, cpu=, memory=, client=)
  modal.Sandbox.from_id(sandbox_id, client=...)
  modal.Sandbox.list(app_id=..., tags=..., client=...)
  Sandbox.object_id · Sandbox.get_tags() · Sandbox.poll() · Sandbox.terminate()
  Sandbox.exec(*argv, text=False, timeout=, env=) -> ContainerProcess
  ContainerProcess.stdout / .stderr (iterated for bytes) · .stdin.write/.drain/.write_eof · .wait()
  modal.exception.{AuthError, PermissionDeniedError, NotFoundError,
    ResourceExhaustedError, ImageBuildError, InvalidError,
    SandboxTerminatedError, SandboxTimeoutError}
"""

from __future__ import annotations

import re
import sys
from typing import Any, Callable, Iterable, NoReturn

from openai4s_compute_provider import ByocError, ExecResult

# Ownership tag — the tenancy boundary every op checks. A sandbox this install
# did not create reads back a different owner and is refused by the resident.
OWNER_TAG = "openai4s-install-id"
# Marks every sandbox we create, for a person browsing the Modal dashboard.
MANAGED_TAG = "openai4s-managed"
MANAGED_VALUE = "modal"
# The Modal App sandboxes are grouped under, unless the host names another.
DEFAULT_APP_NAME = "openai4s"
_APP_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# The sandbox's main process. It does no work: jobs are exec'd beside it, and
# it keeps the container alive until its lifetime ends or the handle closes.
KEEPALIVE_CMD = ("sleep", "infinity")
# Modal ends every sandbox at its `timeout`, five minutes when none is given.
# The host arms its job watchdog from `provider_params['modal']['timeout']`;
# with none declared the sandbox gets this lifetime and the watchdog stays
# unarmed, which the Skill tells the agent to avoid.
DEFAULT_LIFETIME_S = 3600
MAX_LIFETIME_S = 24 * 3600
# Same keys, same order, as the host's `_sandbox_lifetime_s`, so the deadline
# the host computes and the lifetime the sandbox gets cannot disagree.
LIFETIME_KEYS = ("timeout", "timeout_seconds", "lifetime_s")
SPEC_KEYS = frozenset({"image", "add_python", "gpu", "cpu", "memory", *LIFETIME_KEYS})
# The default image needs bash, tar, gzip, coreutils `timeout` and util-linux
# `setsid` for the wrapper, all of which Debian slim carries. The Python series
# is pinned rather than inherited from the helper's own interpreter.
DEFAULT_PYTHON = "3.11"
# ResourceExhaustedError covers both a throttle and an exhausted quota.
_RATE = re.compile(r"\brate\b|too many requests", re.IGNORECASE)


class ModalProvider:
    # Folded into the prologue's second scrub before the credential is read.
    secret_env_prefixes = ("MODAL_",)
    # Modal token ids are `ak-…` and secrets `as-…`; both are redacted from
    # every tail that leaves the helper (exact values are redacted as well).
    token_scrub_regex = re.compile(r"\ba[ks]-[A-Za-z0-9]{8,}")

    def __init__(self, *, repl: bool = False):
        self._repl = repl
        self._creds: dict[str, str] = {}
        self._modal: Any = None
        self._client: Any = None
        self._app_name = DEFAULT_APP_NAME
        self._handles: dict[str, Any] = {}

    # ── auth + import ─────────────────────────────────────────────────────
    def apply_auth(self, creds: dict[str, str]) -> None:
        """Stash the token pair handed over on the helper's credential channel.

        The keys are the names ``provider.json`` declares under ``secret_env``.
        Only this payload is read: the environment is never consulted, so a
        token cannot reach the SDK by any route but this one."""
        self._creds = {
            str(k): str(v) for k, v in (creds or {}).items() if isinstance(v, str)
        }

    def import_and_patch(self) -> None:
        """Import the SDK and open an authenticated client.

        A missing package or a missing half of the token is a loud,
        structured failure before any sandbox call is attempted."""
        try:
            import modal  # noqa: PLC0415 — the one SDK import, after the scrub
        except ImportError:
            raise ByocError(
                "provider_degraded",
                "the `modal` Python package is not installed in the interpreter "
                f"that runs the compute helper ({sys.executable}). Install it "
                "there (for example `uv pip install modal` in the OpenAI4S "
                "environment) and submit again.",
            ) from None
        self._modal = modal
        token_id = self._creds.get("MODAL_TOKEN_ID", "").strip()
        token_secret = self._creds.get("MODAL_TOKEN_SECRET", "").strip()
        if not token_id or not token_secret:
            missing = [
                name
                for name, value in (
                    ("MODAL_TOKEN_ID", token_id),
                    ("MODAL_TOKEN_SECRET", token_secret),
                )
                if not value
            ]
            raise ByocError(
                "unauthorized",
                "a Modal token needs both MODAL_TOKEN_ID and MODAL_TOKEN_SECRET; "
                f"not set: {', '.join(missing)}. Save them in Settings → Compute "
                "or set them in the daemon's environment.",
            )
        self._client = self._call(modal.Client.from_credentials, token_id, token_secret)

    def install_unauth_hook(self, on_expired: Callable[[], NoReturn]) -> None:
        # Each oneshot op opens its own client; there is no long-lived
        # authenticated channel whose expiry needs watching.
        return None

    def set_app_name(self, name: Any) -> None:
        """Host hook: the Modal App sandboxes are created under."""
        if isinstance(name, str) and _APP_NAME.match(name):
            self._app_name = name

    # ── helper-mode ops ───────────────────────────────────────────────────
    def create_sandbox(
        self, spec: dict[str, Any], install_id: str, tags: dict[str, str] | None = None
    ) -> str:
        if not isinstance(install_id, str) or not install_id:
            raise ByocError("invalid_request", "install_id must be a non-empty string")
        opts = _parse_spec(spec)
        merged = {str(k): str(v) for k, v in (tags or {}).items() if k != OWNER_TAG}
        merged[MANAGED_TAG] = MANAGED_VALUE
        # Owner stamped LAST so an incoming tag can never override it.
        merged[OWNER_TAG] = install_id
        modal = self._sdk()
        try:
            app = self._call(
                modal.App.lookup,
                self._app_name,
                create_if_missing=True,
                client=self._client,
            )
        except ByocError as e:
            e.may_have_started = False  # no sandbox was asked for yet
            raise
        if "image" in opts:
            image_kwargs = {}
            if "add_python" in opts:
                image_kwargs["add_python"] = opts["add_python"]
            image = self._call(modal.Image.from_registry, opts["image"], **image_kwargs)
        else:
            image = self._call(modal.Image.debian_slim, python_version=DEFAULT_PYTHON)
        kwargs: dict[str, Any] = {
            "app": app,
            "image": image,
            "timeout": opts["lifetime"],
            "tags": merged,
            "client": self._client,
        }
        for key in ("gpu", "cpu", "memory"):
            if key in opts:
                kwargs[key] = opts[key]
        sandbox = self._call(modal.Sandbox.create, *KEEPALIVE_CMD, **kwargs)
        sid = getattr(sandbox, "object_id", None)
        if not isinstance(sid, str) or not sid:
            # Something may now be running that nothing can name. Stop it if we
            # can, and fail rather than hand back an id we made up.
            try:
                sandbox.terminate()
            except Exception:  # noqa: BLE001
                pass
            raise ByocError(
                "provider_degraded",
                "Modal returned a sandbox without an id; it was asked to "
                "terminate. Check the Modal dashboard for a stray sandbox.",
            )
        self._handles[sid] = sandbox
        return sid

    def exec(
        self,
        sandbox_id: str,
        argv: list[str],
        *,
        stdin: Iterable[bytes] | None = None,
        env: dict[str, str] | None = None,
        timeout: int | None = None,
    ) -> ExecResult:
        """Run ``argv`` in the sandbox as bytes in, bytes out."""
        sandbox = self._sandbox(sandbox_id)
        kwargs: dict[str, Any] = {"text": False}
        if timeout is not None:
            kwargs["timeout"] = int(timeout)
        if env:
            kwargs["env"] = {str(k): str(v) for k, v in env.items()}
        proc = self._call(sandbox.exec, *[str(a) for a in argv], **kwargs)
        if stdin is not None:
            writer = proc.stdin
            try:
                for chunk in stdin:
                    if chunk:
                        # The SDK queues writes; drain each chunk so its send
                        # buffer never fills.
                        writer.write(bytes(chunk))
                        writer.drain()
                writer.write_eof()
                writer.drain()
            except Exception as exc:  # noqa: BLE001
                raise self._byoc_error(exc) from exc
        return _ExecAdapter(proc)

    def list_owned(self, install_id: str) -> list[dict[str, Any]]:
        modal = self._sdk()
        # Modal lists sandboxes per App. A listing with no `app_id` scans the
        # whole environment, which the SDK deprecated on 2026-08-10 (1.7 warns
        # and a later release refuses). The App is looked up without creating
        # it: a listing must not leave an App behind on the user's account,
        # and an App that does not exist has no sandboxes.
        try:
            app = self._call(
                modal.App.lookup,
                self._app_name,
                create_if_missing=False,
                client=self._client,
            )
        except ByocError as e:
            if e.kind == "not_found":
                return []
            raise
        out: list[dict[str, Any]] = []
        try:
            for sandbox in modal.Sandbox.list(
                app_id=app.app_id, tags={OWNER_TAG: install_id}, client=self._client
            ):
                tags = dict(sandbox.get_tags() or {})
                # The server-side filter is the first line; this is the second.
                if tags.get(OWNER_TAG) != install_id:
                    continue
                out.append({"sandbox_id": sandbox.object_id, "tags": tags})
        except ByocError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._byoc_error(exc) from exc
        return out

    def read_owner(self, sandbox_id: str) -> str | None:
        try:
            tags = self._call(self._sandbox(sandbox_id).get_tags)
        except ByocError as e:
            if e.kind == "not_found":
                return None
            raise
        owner = (tags or {}).get(OWNER_TAG)
        return owner if isinstance(owner, str) and owner else None

    def terminate(self, sandbox_id: str) -> None:
        try:
            self._call(self._sandbox(sandbox_id).terminate)
        except ByocError as e:
            if e.kind == "not_found":
                return  # already gone — terminate is idempotent
            raise
        finally:
            self._handles.pop(sandbox_id, None)

    def sandbox_state(self, sandbox_id: str) -> str:
        """``ended`` when its lifetime ran out, or something terminated it.

        Its tags can still be read then, and `exec` is refused as a conflict,
        which Modal also answers for other reasons. The exit status is what
        tells: there is none while the sandbox runs. A token of another workspace
        does not see the sandbox, and gets ``not_found``."""
        running = self._call(self._sandbox(sandbox_id).poll) is None
        return "running" if running else "ended"

    # ── internals ─────────────────────────────────────────────────────────
    def _sdk(self) -> Any:
        if self._modal is None or self._client is None:
            raise ByocError(
                "provider_degraded", "the Modal client was not opened before use"
            )
        return self._modal

    def _sandbox(self, sandbox_id: str) -> Any:
        if not isinstance(sandbox_id, str) or not sandbox_id:
            raise ByocError("invalid_request", "sandbox_id must be a non-empty string")
        handle = self._handles.get(sandbox_id)
        if handle is None:
            handle = self._call(
                self._sdk().Sandbox.from_id, sandbox_id, client=self._client
            )
            self._handles[sandbox_id] = handle
        return handle

    def _call(self, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ByocError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._byoc_error(exc) from exc

    def _byoc_error(self, exc: BaseException) -> ByocError:
        """Map an SDK exception onto a structured kind; never swallow it."""
        if isinstance(exc, ByocError):
            return exc
        errors = getattr(self._modal, "exception", None)

        def is_a(name: str) -> bool:
            cls = getattr(errors, name, None)
            return isinstance(cls, type) and isinstance(exc, cls)

        detail = f"{type(exc).__name__}: {exc}"[:400]
        if is_a("AuthError") or is_a("PermissionDeniedError"):
            return ByocError(
                "unauthorized",
                "Modal refused the token: check MODAL_TOKEN_ID and "
                f"MODAL_TOKEN_SECRET belong to a workspace you can use. ({detail})",
            )
        if is_a("NotFoundError"):
            return ByocError("not_found", detail)
        if is_a("SandboxTerminatedError") or is_a("SandboxTimeoutError"):
            return ByocError(
                "not_found",
                "the Modal sandbox has ended (terminated, or its lifetime "
                f"ran out). ({detail})",
            )
        if is_a("ResourceExhaustedError"):
            throttled = _RATE.search(str(exc))
            return ByocError("rate_limited" if throttled else "quota_exhausted", detail)
        if is_a("ImageBuildError"):
            return ByocError("image_build_failed", detail)
        if is_a("InvalidError"):
            return ByocError("invalid_request", detail)
        if isinstance(exc, (TypeError, AttributeError)):
            return ByocError(
                "provider_degraded",
                "the installed `modal` package does not accept the calls this "
                f"provider makes; it may be older or newer than expected. ({detail})",
            )
        return ByocError("transient", detail)


def _parse_spec(spec: Any) -> dict[str, Any]:
    """Validate ``provider_params['modal']``. Unknown keys are refused, so a
    misspelt ``gpu`` fails here instead of quietly running on a CPU."""
    if spec is None:
        spec = {}
    if not isinstance(spec, dict):
        raise ByocError("invalid_request", "provider_params['modal'] must be a dict")
    unknown = sorted(str(k) for k in spec if k not in SPEC_KEYS)
    if unknown:
        raise ByocError(
            "invalid_request",
            f"unknown provider_params['modal'] key(s): {', '.join(unknown)}; "
            f"accepted: {', '.join(sorted(SPEC_KEYS))}",
        )
    opts: dict[str, Any] = {"lifetime": _lifetime(spec)}
    image = spec.get("image")
    if image is not None:
        if (
            not isinstance(image, str)
            or not image.strip()
            or any(ch.isspace() for ch in image.strip())
        ):
            raise ByocError(
                "invalid_request",
                "image must be a registry reference such as 'python:3.11-slim'",
            )
        opts["image"] = image.strip()
    add_python = spec.get("add_python")
    if add_python is not None:
        if "image" not in opts:
            raise ByocError("invalid_request", "add_python only applies with image")
        if not isinstance(add_python, str) or not add_python.strip():
            raise ByocError("invalid_request", "add_python must be a version string")
        opts["add_python"] = add_python.strip()
    gpu = spec.get("gpu")
    if gpu is not None:
        if isinstance(gpu, str) and gpu.strip():
            opts["gpu"] = gpu.strip()
        elif (
            isinstance(gpu, list)
            and gpu
            and all(isinstance(g, str) and g.strip() for g in gpu)
        ):
            opts["gpu"] = [g.strip() for g in gpu]
        else:
            raise ByocError(
                "invalid_request",
                "gpu must be a string such as 'A100' or 'H100:2', or a list of them",
            )
    cpu = spec.get("cpu")
    if cpu is not None:
        if isinstance(cpu, bool) or not isinstance(cpu, (int, float)) or cpu <= 0:
            raise ByocError("invalid_request", "cpu must be a positive number")
        opts["cpu"] = cpu
    memory = spec.get("memory")
    if memory is not None:
        if isinstance(memory, bool) or not isinstance(memory, int) or memory <= 0:
            raise ByocError("invalid_request", "memory must be a positive int (MiB)")
        opts["memory"] = memory
    return opts


def _lifetime(spec: dict[str, Any]) -> int:
    """The sandbox lifetime in seconds, read the way the host reads it."""
    for key in LIFETIME_KEYS:
        if key not in spec or spec[key] in (None, 0, ""):
            continue
        value = spec[key]
        if isinstance(value, bool):
            raise ByocError("invalid_request", f"{key} must be a number of seconds")
        try:
            seconds = int(value)
        except (TypeError, ValueError):
            raise ByocError(
                "invalid_request", f"{key} must be a number of seconds"
            ) from None
        if seconds <= 0:
            raise ByocError("invalid_request", f"{key} must be positive")
        if seconds > MAX_LIFETIME_S:
            raise ByocError(
                "invalid_request",
                f"{key}={seconds} exceeds Modal's {MAX_LIFETIME_S} s sandbox limit",
            )
        return seconds
    return DEFAULT_LIFETIME_S


class _Chunks:
    """Bytes from one SDK stream. Every iteration continues the same
    underlying stream, so a reader that stops early and resumes (the harvest
    cap path) drains what is left instead of starting over."""

    def __init__(self, reader: Any):
        self._reader = reader
        self._it: Any = None

    def __iter__(self):
        if self._reader is None:
            return
        if self._it is None:
            self._it = iter(self._reader)
        for chunk in self._it:
            if isinstance(chunk, str):
                chunk = chunk.encode("utf-8")
            yield bytes(chunk)


class _ExecAdapter:
    """Adapts a Modal ``ContainerProcess`` to the base package's ExecResult
    (stdout iterator + stderr iterator + wait())."""

    def __init__(self, proc: Any):
        self._p = proc
        self._stdout = _Chunks(getattr(proc, "stdout", None))
        self._stderr = _Chunks(getattr(proc, "stderr", None))

    @property
    def stdout(self) -> Iterable[bytes]:
        return self._stdout

    @property
    def stderr(self) -> Iterable[bytes]:
        return self._stderr

    def wait(self) -> int:
        rc = self._p.wait()
        return int(rc) if rc is not None else 137


PROVIDER = ModalProvider
