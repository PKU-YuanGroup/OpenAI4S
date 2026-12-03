"""One-click provisioning of the managed ``python`` and ``r`` environments.

The first-run wizard and Settings used to say "Environments not created yet"
and offer one thing: a terminal command to copy. Nothing in the browser could
build them, so a scientist who never opened a terminal ran every cell on the
daemon's own interpreter.

This module is the job behind a single button. It builds the same managed
generations ``openai4s env apply python r`` builds -- through
:class:`~openai4s.kernel.env_generations.EnvironmentStore`, so a build that
fails or verifies short leaves the current environment exactly as it was --
on a background thread, and records what it is doing in
``<data_dir>/env-provision/``:

* ``state.json`` -- the job: which environments, which one is building, how
  each ended, and, for a failure, the last lines of the command that failed;
* ``build.log`` -- the package manager's own output, of which the status
  projection carries a tail.

Both survive a reload and a daemon restart. A job that was running when its
daemon stopped is reported as ``interrupted`` rather than left "running" for
ever: the job holds an OS advisory lock (``job.lock``) for as long as it
runs, the kernel releases that lock when the process dies, and a recorded
``running`` with nobody holding the lock is therefore a job that ended
without saying so. A pid check could not tell a dead daemon from a reused pid.

Nothing starts without an explicit request -- a click, which reaches
:meth:`Provisioner.start` through ``POST /environments/provision`` -- except
when ``OPENAI4S_AUTO_PROVISION_ENVS=1`` asks the serving daemon to start it
once, at its first start (:func:`auto_provision_at_start`).

The build subprocess does not inherit the daemon's environment. It gets the
small allowlist a package manager needs (``PATH``, ``HOME``, locale, temp
directories, CA bundles, proxies) plus the proxy, conda channel alias and PyPI
index a person set in Settings -> Network, so provider keys stay in the daemon.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import urlparse

#: The pair the first-run step and Settings build. ``phylo``/``struct`` stay
#: CLI-only: they are large, domain-specific and not what "ready" means.
STANDARD_ENVIRONMENTS: tuple[str, ...] = ("python", "r")

#: H-53: built here only when a request names it ("Add deep learning"); a
#: request that names nothing still builds the standard pair alone.
OPTIONAL_ENVIRONMENTS: tuple[str, ...] = ("deep-learning",)

#: Opt-in: start the build at the serving daemon's first start.
AUTO_PROVISION_ENV = "OPENAI4S_AUTO_PROVISION_ENVS"

#: ``off`` stops the daemon from ever starting a build: the browser's button
#: is refused and the first-start hook does nothing. ``openai4s setup`` in a
#: terminal is unaffected. The offline suite and the response-contract prober
#: pin it, because a build is a real package-manager run that downloads
#: gigabytes into the machine's package cache.
DAEMON_BUILDS_ENV = "OPENAI4S_ENV_PROVISION"

#: Settings written by Settings -> Network and read by every build.
SETTING_PROXY = "network_proxy_url"
SETTING_CHANNEL_ALIAS = "network_conda_channel_alias"
SETTING_PYPI_INDEX = "network_pypi_index_url"

IDLE = "idle"
RUNNING = "running"
SUCCEEDED = "succeeded"
FAILED = "failed"
INTERRUPTED = "interrupted"

#: Per-environment result states.
PENDING = "pending"
BUILDING = "building"
READY = "ready"
UP_TO_DATE = "up_to_date"
ENV_FAILED = "failed"

#: Stable failure codes; the UI words them, the detail stays technical.
ERR_NO_TOOL = "no_tool"
ERR_BOOTSTRAP = "bootstrap_failed"
ERR_BUILD = "build_failed"
ERR_SPEC = "spec_unavailable"
ERR_INTERRUPTED = "interrupted"
ERR_INTERNAL = "internal"

#: One conda solve + download can take a long while on a slow mirror.
BUILD_TIMEOUT_S = 3 * 3600
#: How much of the log the status projection carries.
LOG_TAIL_LINES = 40
#: How many lines of a failing command the failure message quotes.
ERROR_TAIL_LINES = 20

#: Inherited by the build subprocess when the daemon has them; nothing else.
_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LANGUAGE",
        "LC_ALL",
        "LC_CTYPE",
        "LC_MESSAGES",
        "TZ",
        "TMPDIR",
        "TMP",
        "TEMP",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "PIP_CERT",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "CONDA_PKGS_DIRS",
        "CONDARC",
        "MAMBARC",
        "MAMBA_ROOT_PREFIX",
        "PIP_INDEX_URL",
        "PIP_EXTRA_INDEX_URL",
        "PIP_TRUSTED_HOST",
    }
)


def daemon_builds_enabled() -> bool:
    """False when ``OPENAI4S_ENV_PROVISION`` turns daemon-started builds off."""
    value = os.environ.get(DAEMON_BUILDS_ENV, "").strip().lower()
    return value not in {"off", "0", "false", "no"}


class ProvisionBusy(RuntimeError):
    """A provisioning job is already running."""


class ProvisionRefused(ValueError):
    """The request names something this job does not build."""


class ToolUnavailable(RuntimeError):
    """No package manager could be found or prepared."""

    def __init__(self, message: str, *, code: str = ERR_NO_TOOL) -> None:
        super().__init__(message)
        self.code = code


def _now_ms() -> int:
    return int(time.time() * 1000)


def specs_dir() -> Path:
    """The shipped ``envs/`` directory (a sibling of the package)."""
    return Path(__file__).resolve().parents[2] / "envs"


def conda_tool_on_path() -> str | None:
    """The first of micromamba / mamba / conda on ``PATH``, as a path."""
    for tool in ("micromamba", "mamba", "conda"):
        found = shutil.which(tool)
        if found:
            return found
    return None


def tool_kind(tool: str) -> str:
    """``micromamba`` / ``mamba`` / ``conda`` for a tool path (path-free)."""
    name = Path(str(tool)).name.lower()
    for kind in ("micromamba", "mamba", "conda"):
        if name.startswith(kind):
            return kind
    return name or "conda"


def _usable_url(value: Any) -> str | None:
    """An http(s) URL with no credentials in it, or None.

    Settings -> Network validates on write; this re-checks on read, because a
    value with ``user:password@`` in it would be copied into a subprocess's
    environment and from there into the build log.
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = urlparse(text)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    if parsed.username or parsed.password:
        return None
    return text


def network_settings(
    settings: Callable[[str], Any] | None,
) -> dict[str, str]:
    """The proxy / channel alias / PyPI index a person set, validated."""
    if settings is None:
        return {}
    out: dict[str, str] = {}
    for key in (SETTING_PROXY, SETTING_CHANNEL_ALIAS, SETTING_PYPI_INDEX):
        try:
            value = _usable_url(settings(key))
        except Exception:  # noqa: BLE001 - an unreadable setting is unset
            value = None
        if value:
            out[key] = value
    return out


def build_environment(
    base: Mapping[str, str],
    settings: Callable[[str], Any] | None,
    *,
    tool: str | None = None,
    root_prefix: Path | None = None,
    own_root: bool = False,
) -> dict[str, str]:
    """The environment the package manager runs with.

    Only :data:`_ENV_ALLOWLIST` is inherited. Settings -> Network then wins
    over whatever the daemon inherited: a proxy becomes all four proxy
    spellings, a channel alias becomes ``CONDA_CHANNEL_ALIAS`` (and the
    micromamba spelling), and a PyPI index becomes ``PIP_INDEX_URL`` for the
    specs' ``pip:`` sections. A micromamba with no root prefix of its own gets
    one inside the data directory, so it never creates or fills a root in the
    person's home; the micromamba OpenAI4S downloaded itself (``own_root``)
    always uses that one, never a root the person's own tools keep.
    """
    env = {key: value for key, value in base.items() if key in _ENV_ALLOWLIST}
    chosen = network_settings(settings)
    proxy = chosen.get(SETTING_PROXY)
    if proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            env[key] = proxy
    alias = chosen.get(SETTING_CHANNEL_ALIAS)
    if alias:
        env["CONDA_CHANNEL_ALIAS"] = alias
        env["MAMBA_CHANNEL_ALIAS"] = alias
    index = chosen.get(SETTING_PYPI_INDEX)
    if index:
        env["PIP_INDEX_URL"] = index
    if tool is not None and tool_kind(tool) == "micromamba" and root_prefix:
        if own_root:
            env["MAMBA_ROOT_PREFIX"] = str(root_prefix)
        else:
            env.setdefault("MAMBA_ROOT_PREFIX", str(root_prefix))
    # The build never asks a question, and conda must not stop to ask one.
    env["CONDA_ALWAYS_YES"] = "true"
    return env


def _lock_held(path: Path) -> bool:
    """Whether some process holds ``path``'s advisory lock right now."""
    if not path.exists():
        return False
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _write_json(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex[:8]}")
    temporary.write_text(json.dumps(payload, indent=2, sort_keys=True), "utf-8")
    os.replace(temporary, path)


def _tail_lines(text: str, limit: int) -> list[str]:
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return lines[-limit:]


ToolResolver = Callable[["Provisioner"], tuple[str, str]]
Verifier = Callable[[Path, str], tuple[str, list[str]]]


def _default_verify(prefix: Path, name: str) -> tuple[str, list[str]]:
    from openai4s.kernel.env_generations import verify_standard_environment

    return verify_standard_environment(prefix, name)


def resolve_tool_on_path(provisioner: "Provisioner") -> tuple[str, str]:
    """``(tool path, source)`` from ``PATH``, or :class:`ToolUnavailable`."""
    del provisioner
    tool = conda_tool_on_path()
    if tool:
        return tool, "path"
    raise ToolUnavailable(
        "no conda, mamba or micromamba was found on PATH", code=ERR_NO_TOOL
    )


def resolve_build_tool(provisioner: "Provisioner") -> tuple[str, str]:
    """The package manager a build uses, and where it came from (G-18).

    ``OPENAI4S_MICROMAMBA`` first (an operator's explicit binary), then a
    conda-family tool on ``PATH``, then the checksum-pinned micromamba in
    ``<data_dir>/bin`` -- downloaded and verified when it is not there yet,
    unless ``OPENAI4S_NO_BOOTSTRAP=1``.
    """
    from openai4s.kernel import micromamba

    try:
        override = micromamba.override_path()
    except micromamba.BootstrapError as exc:
        raise ToolUnavailable(str(exc), code=exc.code) from exc
    if override:
        return override, "override"
    tool = conda_tool_on_path()
    if tool:
        return tool, "path"
    if micromamba.bootstrap_disabled():
        raise ToolUnavailable(
            "no conda, mamba or micromamba was found on PATH, and "
            f"{micromamba.NO_BOOTSTRAP_ENV}=1 turns the micromamba download off",
            code=micromamba.ERR_DISABLED,
        )
    proxy = network_settings(provisioner.settings).get(SETTING_PROXY)
    try:
        path = micromamba.ensure_micromamba(
            provisioner.data_dir, proxy=proxy, log=provisioner._log
        )
    except micromamba.BootstrapError as exc:
        provisioner._log(f"error: {exc}")
        code = exc.code if exc.code == micromamba.ERR_CHECKSUM else ERR_BOOTSTRAP
        raise ToolUnavailable(str(exc), code=code) from exc
    return str(path), "bootstrap"


class Provisioner:
    """The provisioning job for one data directory."""

    def __init__(
        self,
        data_dir: str | os.PathLike[str],
        *,
        settings: Callable[[str], Any] | None = None,
        resolve_tool: ToolResolver | None = None,
        verify: Verifier | None = None,
        specs: Path | None = None,
        popen: Callable[..., Any] = subprocess.Popen,
        base_env: Mapping[str, str] | None = None,
        timeout: float = BUILD_TIMEOUT_S,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.home = self.data_dir / "env-provision"
        self.settings = settings
        self._resolve_tool = resolve_tool or resolve_build_tool
        self._verify = verify or _default_verify
        self._specs = specs
        self._popen = popen
        self._base_env = base_env
        self.timeout = timeout
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._proc: Any = None
        self._stopping = threading.Event()
        self._lock_fd: int | None = None
        self._env: dict[str, str] = {}

    # --- paths --------------------------------------------------------------
    @property
    def state_path(self) -> Path:
        return self.home / "state.json"

    @property
    def log_path(self) -> Path:
        return self.home / "build.log"

    @property
    def lock_path(self) -> Path:
        return self.home / "job.lock"

    @property
    def environments_root(self) -> Path:
        return self.data_dir / "environments"

    def spec_for(self, name: str) -> Path:
        return (self._specs or specs_dir()) / f"{name}.yml"

    # --- state --------------------------------------------------------------
    def _read_state(self) -> dict[str, Any] | None:
        try:
            record = json.loads(self.state_path.read_text("utf-8"))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    def _save(self, record: dict[str, Any]) -> None:
        self.home.mkdir(parents=True, exist_ok=True)
        _write_json(self.state_path, record)

    def _running_here(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _reconcile(self, record: dict[str, Any] | None) -> dict[str, Any] | None:
        """A recorded ``running`` job nobody is running is ``interrupted``."""
        if record is None or record.get("state") != RUNNING:
            return record
        if self._running_here() or _lock_held(self.lock_path):
            return record
        # R6-LEAD-4: the job writes its last state and only then lets go of
        # the lock, so the record read above can be older than the file.
        # Judged from that first read, a build that ended between the read
        # and the check had "interrupted" written over the result it had
        # just recorded, for good. Nobody holds the lock now: read again.
        record = self._read_state()
        if record is None or record.get("state") != RUNNING:
            return record
        record = dict(record)
        record.update(
            {
                "state": INTERRUPTED,
                "error_code": ERR_INTERRUPTED,
                "error": (
                    "the build stopped when OpenAI4S stopped; the environments "
                    "that had not finished are unchanged"
                ),
                "finished_at": record.get("finished_at") or _now_ms(),
                "current": None,
            }
        )
        results = dict(record.get("results") or {})
        for name, result in results.items():
            if isinstance(result, dict) and result.get("state") in (
                PENDING,
                BUILDING,
            ):
                results[name] = {**result, "state": ENV_FAILED}
        record["results"] = results
        try:
            self._save(record)
        except OSError:  # pragma: no cover - a read must still answer
            pass
        return record

    def has_record(self) -> bool:
        return self.state_path.exists()

    def status(self) -> dict[str, Any]:
        """The path-free projection the routes return."""
        with self._lock:
            record = self._reconcile(self._read_state())
        return self._project(record)

    def _project(self, record: dict[str, Any] | None) -> dict[str, Any]:
        if record is None:
            return {
                "schema_version": 1,
                "state": IDLE,
                "job_id": None,
                "environments": [],
                "repair": False,
                "origin": None,
                "current": None,
                "results": {},
                "tool": None,
                "tool_source": None,
                "started_at": None,
                "finished_at": None,
                "error_code": None,
                "error": None,
                "error_tail": [],
                "log_tail": [],
                "running": False,
                "auto": os.environ.get(AUTO_PROVISION_ENV, "").strip() == "1",
            }
        state = str(record.get("state") or IDLE)
        results = {
            str(name): {
                "state": str((value or {}).get("state") or PENDING),
                "generation_id": (value or {}).get("generation_id"),
                "detail": self._scrub(str((value or {}).get("detail") or "")),
            }
            for name, value in (record.get("results") or {}).items()
            if isinstance(value, dict)
        }
        return {
            "schema_version": 1,
            "state": state,
            "job_id": record.get("job_id"),
            "environments": list(record.get("environments") or []),
            "repair": bool(record.get("repair")),
            "origin": record.get("origin"),
            "current": record.get("current") if state == RUNNING else None,
            "results": results,
            "tool": record.get("tool"),
            "tool_source": record.get("tool_source"),
            "started_at": record.get("started_at"),
            "finished_at": record.get("finished_at"),
            "error_code": record.get("error_code"),
            "error": self._scrub(str(record.get("error") or "")) or None,
            "error_tail": [
                self._scrub(line) for line in record.get("error_tail") or []
            ],
            "log_tail": self._log_tail(),
            "running": state == RUNNING,
            "auto": os.environ.get(AUTO_PROVISION_ENV, "").strip() == "1",
        }

    def _scrub(self, text: str) -> str:
        """Replace this machine's data and home directories with placeholders.

        The log is the package manager's own output and names prefixes; the
        projection is shown in a browser and may be screenshotted.
        """
        out = str(text or "")
        for path, label in (
            (str(self.data_dir), "<data_dir>"),
            (str(Path.home()), "~"),
        ):
            if path and path not in ("/", "."):
                out = out.replace(path, label)
        return out

    def _log_tail(self) -> list[str]:
        try:
            size = self.log_path.stat().st_size
            with open(self.log_path, "rb") as handle:
                handle.seek(max(0, size - 64 * 1024))
                text = handle.read().decode("utf-8", "replace")
        except OSError:
            return []
        return [self._scrub(line) for line in _tail_lines(text, LOG_TAIL_LINES)]

    def _log(self, line: str) -> None:
        try:
            self.home.mkdir(parents=True, exist_ok=True)
            with open(self.log_path, "a", encoding="utf-8") as handle:
                handle.write(line.rstrip("\n") + "\n")
        except OSError:  # pragma: no cover - the log is diagnostics
            pass

    # --- start --------------------------------------------------------------
    def start(
        self,
        environments: Iterable[str] | None = None,
        *,
        repair: bool = False,
        origin: str = "user",
    ) -> dict[str, Any]:
        """Start building ``environments`` in the background; return status."""
        names = list(dict.fromkeys(environments or STANDARD_ENVIRONMENTS))
        buildable = STANDARD_ENVIRONMENTS + OPTIONAL_ENVIRONMENTS
        unknown = [name for name in names if name not in buildable]
        if not names or unknown:
            raise ProvisionRefused(
                "only these environments can be built here: " + ", ".join(buildable)
            )
        with self._lock:
            if self._running_here():
                raise ProvisionBusy("an environment build is already running")
            self.home.mkdir(parents=True, exist_ok=True)
            fd = os.open(self.lock_path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                os.close(fd)
                raise ProvisionBusy("an environment build is already running")
            self._lock_fd = fd
            self._stopping.clear()
            record = {
                "job_id": "prov-" + uuid.uuid4().hex[:12],
                "state": RUNNING,
                "environments": names,
                "repair": bool(repair),
                "origin": origin,
                "current": None,
                "phase": "starting",
                "results": {name: {"state": PENDING} for name in names},
                "tool": None,
                "tool_source": None,
                "started_at": _now_ms(),
                "finished_at": None,
                "error_code": None,
                "error": None,
                "error_tail": [],
                "owner_pid": os.getpid(),
            }
            try:
                self.log_path.write_text("", encoding="utf-8")
                self._save(record)
            except OSError:
                self._release_lock()
                raise
            thread = threading.Thread(
                target=self._work,
                args=(record,),
                name="openai4s-env-provision",
                daemon=True,
            )
            self._thread = thread
            thread.start()
        return self.status()

    def wait(self, timeout: float | None = None) -> bool:
        """Join the running job (tests and shutdown); True when it ended."""
        thread = self._thread
        if thread is None:
            return True
        thread.join(timeout)
        return not thread.is_alive()

    def shutdown(self, grace: float = 3.0) -> None:
        """Stop a running build: its process group, then the job thread."""
        self._stopping.set()
        proc = self._proc
        if proc is not None and getattr(proc, "poll", lambda: 0)() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (OSError, AttributeError):
                try:
                    proc.terminate()
                except Exception:  # noqa: BLE001
                    pass
        self.wait(grace)

    def _release_lock(self) -> None:
        fd, self._lock_fd = self._lock_fd, None
        if fd is None:
            return
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:  # pragma: no cover
            pass
        os.close(fd)

    # --- the job ------------------------------------------------------------
    def _update(self, record: dict[str, Any], **changes: Any) -> None:
        record.update(changes)
        try:
            self._save(record)
        except OSError:  # pragma: no cover - the job continues regardless
            pass

    def _set_result(self, record: dict[str, Any], name: str, **result: Any) -> None:
        results = dict(record.get("results") or {})
        results[name] = {**(results.get(name) or {}), **result}
        self._update(record, results=results)

    def _work(self, record: dict[str, Any]) -> None:
        try:
            self._run_job(record)
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            self._update(
                record,
                state=FAILED,
                error_code=ERR_INTERNAL,
                error=f"{type(exc).__name__}: {exc}",
                finished_at=_now_ms(),
                current=None,
            )
        finally:
            self._proc = None
            self._release_lock()

    def _run_job(self, record: dict[str, Any]) -> None:
        from openai4s.kernel.env_generations import (
            EnvironmentError_,
            EnvironmentStore,
            managed_build_argv,
        )

        self._update(record, phase="tool")
        try:
            tool, source = self._resolve_tool(self)
        except ToolUnavailable as exc:
            self._log(f"error: {exc}")
            # Nothing was built: no environment is left reading "waiting".
            results = {
                name: {**(value or {}), "state": ENV_FAILED}
                for name, value in (record.get("results") or {}).items()
            }
            self._update(
                record,
                state=FAILED,
                error_code=exc.code,
                error=str(exc),
                results=results,
                finished_at=_now_ms(),
                phase="done",
            )
            return
        kind = tool_kind(tool)
        self._update(record, tool=kind, tool_source=source)
        self._env = build_environment(
            self._base_env if self._base_env is not None else os.environ,
            self.settings,
            tool=tool,
            root_prefix=self.data_dir / "micromamba",
            own_root=source == "bootstrap",
        )
        store = EnvironmentStore(self.environments_root, runner=self._run)
        failures: list[tuple[str, str, list[str], str]] = []
        for name in list(record.get("environments") or []):
            if self._stopping.is_set():
                break
            self._update(record, current=name, phase="building")
            self._set_result(record, name, state=BUILDING)
            self._log(f"== {name}: planning with {kind}")
            spec = self.spec_for(name)
            try:
                plan = store.plan(
                    name, spec, tool=kind, force_replace=bool(record.get("repair"))
                )
            except EnvironmentError_ as exc:
                self._log(f"error: {exc}")
                self._set_result(record, name, state=ENV_FAILED, detail=str(exc))
                failures.append((name, ERR_SPEC, [], str(exc)))
                continue

            def build(prefix: Path, staged: Path, _tool: str = tool) -> list[str]:
                return managed_build_argv(_tool, prefix, staged)

            try:
                result = store.apply(
                    plan,
                    spec,
                    tool=kind,
                    build=build,
                    verify=lambda prefix, _name=name: self._verify(prefix, _name),
                )
            except EnvironmentError_ as exc:
                self._log(f"error: {exc}")
                self._set_result(record, name, state=ENV_FAILED, detail=str(exc))
                failures.append((name, ERR_BUILD, [], str(exc)))
                continue
            if result.ok and not plan.changes:
                self._log(f"== {name}: already up to date")
                self._set_result(
                    record,
                    name,
                    state=UP_TO_DATE,
                    generation_id=result.generation.id if result.generation else None,
                )
            elif result.ok:
                generation = result.generation.id if result.generation else None
                self._log(f"== {name}: ready (generation {generation})")
                self._set_result(
                    record, name, state=READY, generation_id=generation, detail=""
                )
            else:
                tail = _tail_lines(result.stderr_tail or "", ERROR_TAIL_LINES)
                self._log(f"error: {name}: {result.detail}")
                self._set_result(record, name, state=ENV_FAILED, detail=result.detail)
                failures.append((name, ERR_BUILD, tail, result.detail))
        if self._stopping.is_set():
            self._update(
                record,
                state=INTERRUPTED,
                error_code=ERR_INTERRUPTED,
                error="the build was stopped before it finished",
                finished_at=_now_ms(),
                current=None,
                phase="done",
            )
            return
        if failures:
            name, code, tail, detail = failures[0]
            self._update(
                record,
                state=FAILED,
                error_code=code,
                error=f"{name}: {detail}",
                error_tail=tail,
                finished_at=_now_ms(),
                current=None,
                phase="done",
            )
            return
        self._update(
            record,
            state=SUCCEEDED,
            finished_at=_now_ms(),
            current=None,
            phase="done",
        )

    def _run(
        self, argv: Sequence[str], cwd: Path
    ) -> "subprocess.CompletedProcess[bytes]":
        """Run one package-manager command, its output appended to the log."""
        argv = [str(part) for part in argv]
        self.home.mkdir(parents=True, exist_ok=True)
        try:
            offset = self.log_path.stat().st_size
        except OSError:
            offset = 0
        self._log("$ " + " ".join(self._scrub(part) for part in argv))
        with open(self.log_path, "ab") as out:
            proc = self._popen(
                argv,
                cwd=str(cwd),
                stdout=out,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=dict(self._env),
                start_new_session=True,
            )
            self._proc = proc
            try:
                returncode = proc.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (OSError, AttributeError):
                    proc.kill()
                proc.wait()
                returncode = -9
                self._log(f"error: the command did not finish in {self.timeout:.0f}s")
        try:
            with open(self.log_path, "rb") as handle:
                handle.seek(offset)
                output = handle.read()
        except OSError:
            output = b""
        return subprocess.CompletedProcess(argv, returncode, b"", output[-8000:])


_PROVISIONERS: dict[str, Provisioner] = {}
_REGISTRY_LOCK = threading.Lock()


def provisioner_for(
    data_dir: str | os.PathLike[str],
    *,
    settings: Callable[[str], Any] | None = None,
) -> Provisioner:
    """The one job object for a data directory, shared by every request."""
    key = str(Path(data_dir).expanduser().resolve())
    with _REGISTRY_LOCK:
        provisioner = _PROVISIONERS.get(key)
        if provisioner is None:
            provisioner = Provisioner(key, settings=settings)
            _PROVISIONERS[key] = provisioner
        elif settings is not None:
            provisioner.settings = settings
        return provisioner


def managed_generation_missing(data_dir: str | os.PathLike[str]) -> list[str]:
    """Which standard environments have no current managed generation."""
    from openai4s.kernel.env_generations import READY as GEN_READY
    from openai4s.kernel.env_generations import SUPERSEDED, EnvironmentStore

    store = EnvironmentStore(Path(data_dir) / "environments")
    missing = []
    for name in STANDARD_ENVIRONMENTS:
        try:
            generation = store.current(name)
        except Exception:  # noqa: BLE001 - unreadable is missing
            generation = None
        if generation is None or generation.state not in (GEN_READY, SUPERSEDED):
            missing.append(name)
    return missing


def auto_provision_at_start(
    data_dir: str | os.PathLike[str] | None,
    *,
    settings: Callable[[str], Any] | None = None,
) -> bool:
    """Start the build at the first daemon start, only when asked to.

    ``OPENAI4S_AUTO_PROVISION_ENVS=1`` and no job ever recorded in this data
    directory and a standard environment without a managed generation: all
    three, so a failed first attempt is reported rather than silently retried
    on every restart, and an install that already has both is left alone.
    """
    if os.environ.get(AUTO_PROVISION_ENV, "").strip() != "1" or not data_dir:
        return False
    if not daemon_builds_enabled():
        return False
    provisioner = provisioner_for(data_dir, settings=settings)
    if provisioner.has_record():
        return False
    missing = managed_generation_missing(data_dir)
    if not missing:
        return False
    try:
        provisioner.start(missing, origin="auto")
    except (ProvisionBusy, OSError):
        return False
    return True


def shutdown_provisioning() -> None:
    """Stop every running build of this process (daemon teardown)."""
    with _REGISTRY_LOCK:
        provisioners = list(_PROVISIONERS.values())
    for provisioner in provisioners:
        try:
            provisioner.shutdown()
        except Exception:  # noqa: BLE001 - teardown continues regardless
            pass


__all__ = [
    "AUTO_PROVISION_ENV",
    "DAEMON_BUILDS_ENV",
    "FAILED",
    "IDLE",
    "INTERRUPTED",
    "Provisioner",
    "ProvisionBusy",
    "OPTIONAL_ENVIRONMENTS",
    "ProvisionRefused",
    "RUNNING",
    "SETTING_CHANNEL_ALIAS",
    "SETTING_PROXY",
    "SETTING_PYPI_INDEX",
    "STANDARD_ENVIRONMENTS",
    "SUCCEEDED",
    "ToolUnavailable",
    "auto_provision_at_start",
    "build_environment",
    "conda_tool_on_path",
    "managed_generation_missing",
    "network_settings",
    "provisioner_for",
    "resolve_build_tool",
    "shutdown_provisioning",
]
