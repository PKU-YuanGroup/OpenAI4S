"""`openai4s update --check | --apply | --to <version>` for the two channels
that can be automated safely (G-6).

The settings page could only *check*; applying meant reading a `git pull` /
`uv sync` recipe and doing it by hand. This module does it for:

* **a git checkout** (channel ``source``): fast-forward the checked-out branch
  to the release tag ``v<version>``, then ``uv sync --locked`` (with
  ``--extra science`` when that stack is present). Only a fast-forward, and
  only over a clean tracked tree: an updater has no right to discard work, so
  local changes, local commits or a move backwards are refused with the exact
  commands to run by hand.
* **a pip-installed wheel** (channel ``venv``): install the exact version into
  this interpreter, ``--no-deps`` (the package has no dependencies). For
  ``--apply`` the wheel is pinned with ``--require-hashes`` to the digest the
  two release witnesses agreed on (`discovery.check(allow_single_witness=
  False)`); ``--to`` installs a named version from the index as is.

Every other channel (the macOS app, a container image, the Linux and WSL
bundles, an unidentified install) prints its exact manual steps and installs
nothing.

``--apply`` refuses while a session is running a turn (asked of the running
daemon's ``/health``) unless ``--force``, and a move to an older version
needs ``--force`` too (an older build refuses a database a newer one already
upgraded). After installing it runs the new ``openai4s --version``; if that
does not report the target, it puts the previous version back the same way
and says so. Nothing restarts the daemon behind the operator's back: the last
line says how.

Every subprocess goes through the injected `Deps.run`, and the discovery,
channel and health answers are injected too, so the tests are offline.
Nothing here is reachable from a turn or a web route: only the CLI calls it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from openai4s.update import discovery

#: Exit statuses, for scripts.
OK = 0
FAILED = 1
REFUSED = 2
ROLLED_BACK = 3

Runner = Callable[..., "subprocess.CompletedProcess[str]"]


def _default_run(
    argv: Sequence[str], *, cwd: Path | None = None, timeout: float = 1800
) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(
        [str(part) for part in argv],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
        stdin=subprocess.DEVNULL,
    )


def _has_pip(python: str) -> bool:
    if Path(python).resolve() == Path(sys.executable).resolve():
        from importlib.util import find_spec

        return find_spec("pip") is not None
    probe = _default_run([python, "-c", "import pip"], timeout=60)
    return probe.returncode == 0


def _has_science() -> bool:
    from importlib.util import find_spec

    try:
        return find_spec("numpy") is not None
    except (ImportError, ValueError):  # pragma: no cover - broken meta path
        return False


@dataclass
class Deps:
    """Everything that touches the world, so a test can replace it."""

    run: Runner = _default_run
    check: Callable[..., dict] = discovery.check
    detect: Callable[..., Any] = None  # type: ignore[assignment]
    health: Callable[[], dict | None] = lambda: None
    has_pip: Callable[[str], bool] = _has_pip
    which: Callable[[str], str | None] = shutil.which
    has_science: Callable[[], bool] = _has_science
    running: Callable[[], str] = discovery.running_version
    python: str = field(default_factory=lambda: sys.executable)

    def __post_init__(self) -> None:
        if self.detect is None:
            from openai4s.update.channel import detect

            self.detect = detect


class _Refused(Exception):
    def __init__(self, message: str, code: int = REFUSED) -> None:
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------
# --check
# --------------------------------------------------------------------------


def manual_steps(channel: Any) -> list[str]:
    """The exact commands for a channel this module does not automate."""
    commands = list(getattr(channel, "refusal_command", ()) or ())
    if channel.id in ("linux-bundle", "wsl-bundle"):
        commands = commands or [
            "download the new bundle from the release page and run its "
            "installer; your data directory is kept"
        ]
    return commands


def run_check(cfg, deps: Deps, *, as_json: bool, out: TextIO) -> int:
    channel = deps.detect(cfg)
    result = deps.check(cfg, refresh=True)
    automated = channel.id in ("source", "venv")
    if as_json:
        print(
            json.dumps(
                {
                    "running": result.get("running") or deps.running(),
                    "latest": result.get("latest", ""),
                    "status": result.get("status"),
                    "reason": result.get("reason"),
                    "update_available": bool(result.get("update_available")),
                    "channel": channel.id,
                    "apply_supported": automated,
                    "manual_steps": [] if automated else manual_steps(channel),
                },
                indent=2,
            ),
            file=out,
        )
    else:
        running = result.get("running") or deps.running()
        status = result.get("status")
        if status == "update_available":
            print(f"update available: {running} -> {result.get('latest')}", file=out)
        elif status == "up_to_date":
            print(f"up to date: {running}", file=out)
        else:
            print(
                f"could not tell whether an update exists ({result.get('reason')}); "
                f"running {running}",
                file=out,
            )
        if automated:
            print(
                f"this install ({channel.id}) can update itself: "
                "`openai4s update --apply`",
                file=out,
            )
        else:
            print(f"this install ({channel.id}) is updated by hand:", file=out)
            if getattr(channel, "refusal", ""):
                print(f"  {channel.refusal}", file=out)
            for step in manual_steps(channel):
                print(f"  {step}", file=out)
    return OK if result.get("status") in ("update_available", "up_to_date") else FAILED


# --------------------------------------------------------------------------
# --apply / --to
# --------------------------------------------------------------------------


def _guard_sessions(deps: Deps, force: bool) -> bool:
    """Refuse while a turn runs; True when a daemon is running at all."""
    health = deps.health()
    if health is None:
        return False
    sessions = health.get("active_sessions")
    if force:
        return True
    if not isinstance(sessions, int) or isinstance(sessions, bool):
        raise _Refused(
            "the running daemon does not say whether a session is busy (it "
            "predates that report); stop it first (`openai4s stop`) or pass "
            "--force"
        )
    if sessions > 0:
        raise _Refused(
            f"{sessions} session(s) are running a turn; let them finish or stop "
            "them, then run this again (or pass --force)"
        )
    return True


def _target(
    cfg, deps: Deps, to: str | None, force: bool
) -> tuple[str, str, dict | None]:
    """``(running, target, witnesses)``; witnesses only for a checked --apply."""
    running = deps.running()
    if to:
        if discovery.parse_version(to) is None:
            raise _Refused(f"not a release version: {to!r} (expected X.Y.Z)")
        if to == running:
            raise _Refused(f"already running {running}", code=OK)
        if discovery.is_newer(running, to) and not force:
            raise _Refused(
                f"{to} is older than the running {running}. An older build "
                "refuses a database a newer one already upgraded, so a "
                "downgrade can leave the data directory unreadable until you "
                "upgrade again. Pass --force to install it anyway."
            )
        return running, to, None
    result = deps.check(cfg, refresh=True, allow_single_witness=False)
    status = result.get("status")
    if status == "up_to_date":
        raise _Refused(f"already up to date: {running}", code=OK)
    if status != "update_available":
        raise _Refused(
            "could not establish a verified newer release "
            f"({result.get('reason')}); nothing was installed",
            code=FAILED,
        )
    return running, str(result.get("latest")), dict(result.get("witnesses") or {})


def _ok(done: "subprocess.CompletedProcess[str]") -> bool:
    return done.returncode == 0


def _tail(done: "subprocess.CompletedProcess[str]") -> str:
    text = ((done.stderr or "") + "\n" + (done.stdout or "")).strip()
    return "\n".join(text.splitlines()[-5:])


def _reports(deps: Deps, version: str) -> bool:
    """Whether the installed code now answers `openai4s --version` with it."""
    done = deps.run([deps.python, "-m", "openai4s", "--version"], timeout=120)
    return _ok(done) and (done.stdout or "").split()[-1:] == [version]


def _sync_argv(deps: Deps) -> list[str]:
    uv = deps.which("uv")
    if not uv:
        raise _Refused(
            "`uv` is not on PATH, and a checkout is synced with `uv sync "
            "--locked`; install uv (https://docs.astral.sh/uv/) and retry"
        )
    argv = [uv, "sync", "--locked"]
    if deps.has_science():
        argv += ["--extra", "science"]
    return argv


def _git_apply(
    repo: Path, running: str, target: str, deps: Deps, out: TextIO, err: TextIO
) -> int:
    git = ["git", "-C", str(repo)]
    sync = _sync_argv(deps)
    dirty = deps.run(git + ["status", "--porcelain", "--untracked-files=no"])
    if not _ok(dirty):
        raise _Refused(f"`git status` failed: {_tail(dirty)}", code=FAILED)
    if (dirty.stdout or "").strip():
        raise _Refused(
            "this checkout has uncommitted changes to tracked files; an "
            "update never discards work. Commit or stash them, then retry"
        )
    fetched = deps.run(git + ["fetch", "--tags", "--quiet", "origin"])
    if not _ok(fetched):
        raise _Refused(f"`git fetch` failed: {_tail(fetched)}", code=FAILED)
    tag = f"v{target}"
    found = deps.run(
        git + ["rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}"]
    )
    if not _ok(found) or not (found.stdout or "").strip():
        raise _Refused(f"the release tag {tag} is not in this repository's origin")
    head = deps.run(git + ["rev-parse", "HEAD"])
    previous = (head.stdout or "").strip()
    if not _ok(head) or not previous:
        raise _Refused("could not read this checkout's HEAD", code=FAILED)
    ahead = deps.run(git + ["merge-base", "--is-ancestor", "HEAD", tag])
    if not _ok(ahead):
        raise _Refused(
            f"{tag} is not a fast-forward of this checkout (it has commits the "
            "release does not, or the release is older). Update by hand: "
            f"`git checkout {tag}` then `uv {' '.join(sync[1:])}`"
        )
    print(f"fast-forwarding to {tag} ...", file=out)
    merged = deps.run(git + ["merge", "--ff-only", "--quiet", tag])
    if not _ok(merged):
        raise _Refused(
            f"`git merge --ff-only {tag}` failed: {_tail(merged)}", code=FAILED
        )
    print(f"syncing the environment ({' '.join(sync[1:])}) ...", file=out)
    synced = deps.run(sync, cwd=repo)
    if _ok(synced) and _reports(deps, target):
        return OK
    print(
        f"error: {target} did not start (`openai4s --version`); restoring "
        f"{running}. {_tail(synced) if not _ok(synced) else ''}".rstrip(),
        file=err,
    )
    deps.run(git + ["reset", "--keep", previous])
    restored = deps.run(sync, cwd=repo)
    if _ok(restored) and _reports(deps, running):
        print(f"restored {running}", file=err)
        return ROLLED_BACK
    print(
        f"error: could not restore {running} automatically. Run `git -C {repo} "
        f"reset --keep {previous}` and `{' '.join(sync)}` in {repo}",
        file=err,
    )
    return FAILED


def _pip_argv(deps: Deps) -> list[str]:
    if deps.has_pip(deps.python):
        return [
            deps.python,
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            "--no-input",
        ]
    uv = deps.which("uv")
    if uv:
        return [uv, "pip", "install", "--python", deps.python]
    raise _Refused(
        f"{deps.python} has no pip module and `uv` is not on PATH; install "
        "pip (`python -m ensurepip --upgrade`) or uv, then retry"
    )


def _pip_apply(
    running: str,
    target: str,
    witnesses: dict | None,
    deps: Deps,
    out: TextIO,
    err: TextIO,
) -> int:
    base = _pip_argv(deps) + ["--no-deps", "--only-binary", ":all:"]

    def install(version: str, digest: str | None) -> "subprocess.CompletedProcess[str]":
        if not digest:
            return deps.run(base + [f"openai4s=={version}"])
        with tempfile.TemporaryDirectory(prefix="openai4s-update-") as tmp:
            requirements = Path(tmp) / "requirements.txt"
            requirements.write_text(
                f"openai4s=={version} --hash=sha256:{digest}\n", encoding="utf-8"
            )
            return deps.run(base + ["--require-hashes", "-r", str(requirements)])

    digest = None
    if witnesses is not None:
        wheel = str(witnesses.get("wheel") or "")
        digest = str((witnesses.get("pypi") or {}).get(wheel) or "") or None
        if not digest:
            raise _Refused(
                "the release's wheel digest was not agreed by both witnesses; "
                "nothing was installed",
                code=FAILED,
            )
    print(f"installing openai4s {target} into {deps.python} ...", file=out)
    done = install(target, digest)
    if _ok(done) and _reports(deps, target):
        return OK
    print(
        f"error: {target} did not install or start; reinstalling {running}. "
        f"{_tail(done) if not _ok(done) else ''}".rstrip(),
        file=err,
    )
    back = install(running, None)
    if _ok(back) and _reports(deps, running):
        print(f"restored {running}", file=err)
        return ROLLED_BACK
    print(
        f"error: could not restore {running} automatically. Run "
        f"`{' '.join(base + [f'openai4s=={running}'])}`",
        file=err,
    )
    return FAILED


def run_apply(
    cfg,
    deps: Deps,
    *,
    to: str | None = None,
    force: bool = False,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """`--apply` (the latest verified release) or `--to <version>`."""
    out = out or sys.stdout
    err = err or sys.stderr
    channel = deps.detect(cfg)
    try:
        if channel.id not in ("source", "venv"):
            print(
                f"this install ({channel.id}) is not updated by `openai4s "
                "update`; nothing was changed. Do this instead:",
                file=err,
            )
            if getattr(channel, "refusal", ""):
                print(f"  {channel.refusal}", file=err)
            for step in manual_steps(channel):
                print(f"  {step}", file=err)
            return REFUSED
        daemon_running = _guard_sessions(deps, force)
        running, target, witnesses = _target(cfg, deps, to, force)
        if channel.id == "source":
            root = getattr(channel, "install_root", None)
            if root is None:
                raise _Refused("could not find this checkout's root", code=FAILED)
            code = _git_apply(Path(root), running, target, deps, out, err)
        else:
            code = _pip_apply(running, target, witnesses, deps, out, err)
    except _Refused as refused:
        stream = out if refused.code == OK else err
        prefix = "" if refused.code == OK else "error: "
        print(f"{prefix}{refused}", file=stream)
        return refused.code
    if code == OK:
        print(f"installed openai4s {target} (was {running})", file=out)
        if daemon_running:
            print(
                "the running daemon still runs the old code: restart it with "
                "`openai4s stop` then `openai4s serve` (or `openai4s serve "
                "--detached`)",
                file=out,
            )
    return code


__all__ = [
    "Deps",
    "FAILED",
    "OK",
    "REFUSED",
    "ROLLED_BACK",
    "manual_steps",
    "run_apply",
    "run_check",
]
