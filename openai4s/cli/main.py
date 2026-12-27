"""openai4s CLI: serve / status / stop / url / run / init / setup.

openai4s serve    start the daemon (supports --port/--no-browser/--detached)
openai4s status   is the daemon up? (reads pidfile + /health)
openai4s stop     stop the running daemon
openai4s url      print the local web UI url
openai4s run "<task>"   run one Code-as-Action task (in-process, no daemon)
openai4s init     guided first-run model configuration
openai4s setup    create/update conda envs from envs/*.yml
openai4s jupyter  describe/export/install the optional Jupyter bridge
"""

from __future__ import annotations

import argparse
import errno
import getpass
import ipaddress
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from openai4s import __version__
from openai4s.config import get_config
from openai4s.execution.process_group import TERM_GRACE_S
from openai4s.storage.migrations import (
    FutureSchemaError,
    MigrationError,
    preflight_schema,
)


def _statefile_payload(cfg) -> str:
    return json.dumps(
        {
            "pid": os.getpid(),
            "pid_start": _process_start_token(os.getpid()),
            "host": cfg.host,
            "port": cfg.port,
            "started_at": int(time.time()),
            "version": __version__,
            "bundle_id": os.environ.get("OPENAI4S_BUNDLE_ID", ""),
            "team_mode": bool(getattr(cfg, "team_mode", False)),
        }
    )


def _acquire_singleton(cfg) -> bool:
    """Atomically claim the daemon pidfile. True iff we now own the singleton.

    ``O_CREAT|O_EXCL`` makes "create the pidfile or fail" a single atomic step,
    closing the check-then-write race where two concurrent ``serve`` runs each
    passed a separate liveness check and then both booted the same data dir. A
    stale pidfile (its recorded pid is gone) is reclaimed once; a live one
    means another daemon holds the slot. The statefile is a non-authoritative
    sidecar written after — the pidfile is the lock.
    """
    for reclaim in (True, False):
        try:
            fd = os.open(cfg.pidfile, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            existing = _read_pid(cfg)
            if existing and _daemon_alive(cfg, existing):
                return False
            if not reclaim:
                return False  # a concurrent booter won the reclaim
            try:
                cfg.pidfile.unlink()
            except FileNotFoundError:
                pass
            continue
        try:
            # The statefile first, then the pid — the reverse of the obvious
            # order, and load-bearing since the statefile started carrying the
            # identity `_daemon_alive` compares against.
            #
            # Written second, there was a window holding a readable *new* pid
            # beside the *previous* generation's record. When the two happen to
            # name the same pid — negligible on a desktop, the ordinary case in
            # a container where the daemon lands on the same low pid every boot
            # — a reader in that window compares this process against its
            # predecessor's start token, concludes stale, and acts on it: a
            # second `serve` reclaims a live pidfile, and `stop` reports "not
            # running" and then deletes the live daemon's state.
            #
            # This way round there is no such state. The pidfile is empty until
            # the record describing it is already on disk, and an empty pidfile
            # is a case every reader already handles as "no daemon".
            cfg.statefile.write_text(_statefile_payload(cfg), "utf-8")
            with os.fdopen(fd, "w") as handle:
                handle.write(str(os.getpid()))
        except OSError:
            _clear_state(cfg, only_if_owned_by=os.getpid())
            raise
        return True
    return False


def _clear_state(cfg, *, only_if_owned_by: int | None = None) -> None:
    """Remove the daemon state files.

    ``only_if_owned_by`` guards the serve path: on a startup failure a booter
    must delete only the pidfile it actually wrote, never one a concurrent
    winner now owns (deleting that stranded a live daemon whose port stayed
    bound while ``status`` and ``stop`` read "not running"). ``stop`` clears
    unconditionally — it is deliberately removing another process's state after
    confirming that process is gone.
    """
    if only_if_owned_by is not None:
        current = _read_pid(cfg)
        if current is not None and current != only_if_owned_by:
            return
    for p in (cfg.pidfile, cfg.statefile):
        try:
            p.unlink()
        except FileNotFoundError:
            pass


def _read_pid(cfg) -> int | None:
    try:
        return int(cfg.pidfile.read_text("utf-8").strip())
    except (FileNotFoundError, ValueError):
        return None


def _pid_alive(pid: int) -> bool:
    """Whether ``pid`` names a process that has not exited yet.

    ``os.kill(pid, 0)`` only says the pid is still allocated, and an exited
    process keeps its pid as a zombie until its parent reaps it. A detached
    daemon is reparented to init/launchd, which reaps at once, but a
    supervisor that runs ``serve`` as its own child and then ``openai4s stop``
    holds the corpse for as long as it waits on ``stop``. The release smoke
    did exactly that: ``stop`` polled the zombie for its whole timeout, called
    a finished shutdown "still shutting down" and returned 2 — and ``--force``
    would have reported that the corpse "ignored SIGKILL".
    """
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return not _is_zombie(pid)


#: ``p_stat`` of an exited, unreaped process in XNU's ``<sys/proc.h>``.
_DARWIN_SZOMB = 5
#: ``sizeof(struct kinfo_proc)`` on LP64 macOS (arm64 and x86_64 alike), and
#: the offset of ``kp_proc.p_stat`` inside it — the record ``ps`` reads.
_DARWIN_KINFO_PROC_SIZE = 648
_DARWIN_P_STAT_OFFSET = 36
#: ``kp_proc.p_starttime`` opens the record: a ``struct timeval`` whose
#: ``tv_sec`` is a little-endian int64 and ``tv_usec`` the int32 after it.
_DARWIN_P_STARTTIME_FORMAT = "<qi"


def _is_zombie(pid: int) -> bool:
    """True only when the platform positively reports ``pid`` as a zombie.

    Where the state cannot be read the answer is False, so the caller keeps
    the older pid-existence answer instead of guessing that a live daemon is
    gone.
    """
    fields = _proc_stat_fields(pid)
    if fields:
        # Field 3: Z is a zombie; X (dead) is never meant to be visible.
        return fields[0] in (b"Z", b"X", b"x")
    if sys.platform == "darwin":
        return _darwin_process_stat(pid) == _DARWIN_SZOMB
    return False


def _darwin_process_stat(pid: int) -> int | None:
    """``kp_proc.p_stat`` from ``sysctl kern.proc.pid.<pid>``, or None."""
    record = _darwin_kinfo_proc(pid)
    return None if record is None else record[_DARWIN_P_STAT_OFFSET]


def _darwin_process_start(pid: int) -> str | None:
    """``kp_proc.p_starttime`` from ``sysctl kern.proc.pid.<pid>``, or None.

    The kernel stamps it when the process is created and never changes it, so
    it tells two processes that shared a pid apart the way Linux's field 22
    does -- at microsecond rather than clock-tick resolution.
    """
    import struct

    record = _darwin_kinfo_proc(pid)
    if record is None:
        return None
    seconds, micros = struct.unpack_from(_DARWIN_P_STARTTIME_FORMAT, record, 0)
    if seconds <= 0 or not 0 <= micros < 1_000_000:
        return None
    return f"{seconds}.{micros:06d}"


def _darwin_kinfo_proc(pid: int) -> bytes | None:
    """The raw ``struct kinfo_proc`` for ``pid`` on macOS, or None."""
    try:
        import ctypes

        sysctl = ctypes.CDLL(None, use_errno=True).sysctl
    except (ImportError, OSError, AttributeError):
        return None
    sysctl.argtypes = [
        ctypes.POINTER(ctypes.c_int),
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.c_void_p,
        ctypes.c_size_t,
    ]
    sysctl.restype = ctypes.c_int
    mib = (ctypes.c_int * 4)(1, 14, 1, pid)  # CTL_KERN, KERN_PROC, KERN_PROC_PID
    record = ctypes.create_string_buffer(_DARWIN_KINFO_PROC_SIZE)
    size = ctypes.c_size_t(_DARWIN_KINFO_PROC_SIZE)
    if sysctl(mib, 4, record, ctypes.byref(size), None, 0) != 0:
        return None
    # Zero bytes means no such process; any other size is a layout this code
    # was not written against, and reading an offset into it would be a guess.
    if size.value != _DARWIN_KINFO_PROC_SIZE:
        return None
    return record.raw


def _proc_stat_fields(pid: int) -> list[bytes] | None:
    """Fields 3 onward of Linux ``/proc/<pid>/stat``, or None where unreadable."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as handle:
            raw = handle.read()
    except OSError:
        return None
    # comm (field 2) is the one field that may contain spaces and parentheses,
    # and it is always parenthesised — so split after its *last* ')' rather
    # than on whitespace, which a process named "(x) 1 2 3" would otherwise
    # shift by four fields.
    close = raw.rfind(b")")
    if close == -1:
        return None
    return raw[close + 2 :].split()


def _process_start_token(pid: int) -> str | None:
    """An identity for *this* incarnation of ``pid``, or None where unknowable.

    ``os.kill(pid, 0)`` answers "some process has this pid", which is not the
    question the singleton is asking — "is the daemon we recorded still
    running". The two come apart wherever pids are reused quickly, and a
    container is the worst case rather than a corner one: every restart starts
    a fresh pid namespace at 1, so a pidfile persisted on a volume names a low
    pid that the *new* container has almost certainly handed to something else
    — often to the init that just launched this very daemon. `serve` then
    reports "daemon already running (pid 1)" and exits 1, every time, on the
    volume whose whole purpose was to make restarts safe.

    Linux exposes the distinguishing fact: field 22 of ``/proc/<pid>/stat`` is
    the process's start time in clock ticks since boot. Two processes may share
    a pid, but a process that started at a different moment is a different
    process. macOS has no procfs, but the same fact is ``kp_proc.p_starttime``
    in the ``sysctl`` record ``ps`` reads. Without it a daemon recorded
    ``pid_start: null``, `_recorded_endpoint` rightly refused that record, and
    `url` and `status` fell back to the default port for a daemon started with
    ``--port``. Elsewhere there is nothing cheap and correct to read, so this
    returns None and the caller keeps the older, weaker answer instead of
    guessing.
    """
    fields = _proc_stat_fields(pid)
    if fields is not None:
        # Field 22 overall. Fields 1 and 2 are behind us, so it is index 19.
        if len(fields) < 20:
            return None
        return fields[19].decode("ascii", "replace")
    if sys.platform == "darwin":
        return _darwin_process_start(pid)
    return None


def _recorded_state(cfg) -> dict[str, object] | None:
    """Return the daemon sidecar when it is a JSON object, otherwise ``None``."""
    path = getattr(cfg, "statefile", None)
    if path is None:
        return None
    try:
        payload = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _recorded_identity(cfg) -> tuple[int | None, str | None]:
    """The (pid, start token) the running daemon wrote, as far as it is known."""
    payload = _recorded_state(cfg)
    if payload is None:
        return (None, None)
    pid = payload.get("pid")
    start = payload.get("pid_start")
    return (
        pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        start if isinstance(start, str) and start else None,
    )


def _valid_recorded_host(value: object) -> bool:
    """Whether a sidecar value is a bind host, rather than URL-shaped input."""
    if not isinstance(value, str):
        return False
    # The empty string is Python's IPv4 wildcard bind and is rendered as
    # localhost by `_reachable_host`. Preserve that established meaning.
    if value == "":
        return True
    if value != value.strip() or any(char.isspace() for char in value):
        return False
    if any(char in value for char in "/?#@\\[]"):
        return False

    if ":" in value:
        try:
            ipaddress.IPv6Address(value)
        except ValueError:
            return False
        return True

    try:
        ascii_host = value.encode("idna").decode("ascii")
    except UnicodeError:
        return False
    if len(ascii_host) > 253:
        return False
    candidate = ascii_host[:-1] if ascii_host.endswith(".") else ascii_host
    if not candidate:
        return False
    if all(char in "0123456789." for char in candidate):
        try:
            ipaddress.IPv4Address(candidate)
        except ValueError:
            return False
        return True
    for label in candidate.split("."):
        if (
            not label
            or len(label) > 63
            or label.startswith("-")
            or label.endswith("-")
            or not all(char.isalnum() or char == "-" for char in label)
        ):
            return False
    return True


def _recorded_endpoint(cfg, expected_pid: int) -> tuple[str, int] | None:
    """The live daemon endpoint, only for the exact recorded process generation.

    ``daemon.json`` is a non-authoritative sidecar. A stale generation, a
    partially written file, or a malformed host/port must therefore fall back
    to the caller's current config rather than steering a local control request.
    A pid alone is not an identity: after reuse, a stale sidecar could otherwise
    redirect the local access-token URL to an unrelated host that happens to
    hold the same pid.  Linux (procfs) and macOS (sysctl ``p_starttime``)
    provide the process start token needed to bind the endpoint to one
    generation.  On platforms where that token is unavailable, callers safely
    fall back to their current configuration.
    """
    payload = _recorded_state(cfg)
    if payload is None:
        return None
    recorded_pid = payload.get("pid")
    if (
        not isinstance(recorded_pid, int)
        or isinstance(recorded_pid, bool)
        or recorded_pid != expected_pid
    ):
        return None
    recorded_start = payload.get("pid_start")
    if not isinstance(recorded_start, str) or not recorded_start:
        return None
    current_start = _process_start_token(expected_pid)
    if current_start is None or current_start != recorded_start:
        return None
    host = payload.get("host")
    port = payload.get("port")
    if not isinstance(host, str) or not _valid_recorded_host(host):
        return None
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        return None
    return (host, port)


def _daemon_alive(cfg, pid: int) -> bool:
    """Is the daemon that wrote the pidfile still the process holding ``pid``?

    Liveness first, because it is the cheap half and the only half available
    where no start token can be read (off Linux and macOS). When the statefile
    corroborates the pidfile — same pid, and a start token to compare — a
    mismatched token means the pid was reused and the pidfile is stale.

    A statefile naming a *different* pid is deliberately treated as no
    information rather than as evidence of staleness. It is written just after
    the pidfile is claimed, so during that window it still describes the
    previous generation; reading it as proof would let a second booter declare
    the live winner stale and reclaim its pidfile — reopening the double-boot
    race ``O_EXCL`` exists to close.
    """
    if not _pid_alive(pid):
        return False
    recorded_pid, recorded_start = _recorded_identity(cfg)
    if recorded_pid != pid or recorded_start is None:
        return True
    current = _process_start_token(pid)
    if current is None:
        return True
    return current == recorded_start


def _live_endpoint(cfg) -> tuple[str, int] | None:
    """The endpoint of the daemon that currently owns this data dir, if known.

    Every command that dials the local daemon needs the same answer, and
    getting it in only some of them is how one CLI comes to disagree with
    itself: under the WSL NAT fallback the launcher starts `serve` with an
    explicit `OPENAI4S_HOST`, while a later `openai4s <cmd>` has only the
    default. ``None`` means "no better information than the caller's config".
    """

    if getattr(cfg, "pidfile", None) is None:
        return None
    pid = _read_pid(cfg)
    if not pid or not _daemon_alive(cfg, pid):
        return None
    return _recorded_endpoint(cfg, pid)


def _live_team_mode(cfg) -> bool:
    """Whether the live daemon was started in team mode.

    ``openai4s url`` is a separate process and only sees its own
    ``OPENAI4S_TEAM_MODE``. The statefile is the daemon's record. An old
    statefile with no ``team_mode`` key, a non-bool value, a pid that is not
    the live one, or no live daemon at all falls back to this process's
    config. A JSON bool is required: ``bool("false")`` is True.
    """
    fallback = bool(getattr(cfg, "team_mode", False))
    if getattr(cfg, "pidfile", None) is None:
        return fallback
    pid = _read_pid(cfg)
    if not pid or not _daemon_alive(cfg, pid):
        return fallback
    payload = _recorded_state(cfg)
    if payload is None:
        return fallback
    recorded = payload.get("pid")
    if not isinstance(recorded, int) or isinstance(recorded, bool) or recorded != pid:
        return fallback
    mode = payload.get("team_mode", None)
    if not isinstance(mode, bool):
        return fallback
    return mode


def _reachable_host(host: str) -> str:
    """A bind address, rendered as somewhere a client can actually connect.

    A wildcard bind is a statement about which interfaces to listen on, not an
    address: nothing dials `http://0.0.0.0:8760/`. Every caller of `_url` is
    either handing the string to a person to open or opening it itself, and
    both were being given a URL that is wrong on macOS and merely peculiar on
    Linux. Containers made it the common case rather than the exotic one —
    `OPENAI4S_HOST=0.0.0.0` is the only way a published port reaches the
    daemon — so the address a container operator reads, and the `openai4s url`
    they run for a sign-in link, both printed an address they then had to
    know to translate. Startup logs do not include the token.

    Loopback is the honest rendering: it is reachable from inside the
    namespace that is listening, and it is what the operator's own port
    publishing or `kubectl port-forward` puts on the other end.
    """
    return "localhost" if host in ("0.0.0.0", "::", "") else host


def _url(
    cfg,
    *,
    with_token: bool = True,
    endpoint: tuple[str, int] | None = None,
) -> str:
    """The URL a person can actually open.

    This returned the bare origin, and every human-facing caller used it: the
    browser auto-open on `serve`, the `status` line, the `url` command, and the
    macOS .app. Since the access token became required by default on loopback,
    that URL answers 401 — and so does `/static/app.js`, so the SPA never loads
    and cannot offer a way in. The one working URL went to stderr, which the
    .app redirects into a log file nobody is looking at on first launch.

    `with_token=False` is for anywhere the string is not being handed to a
    person to open — a credential does not belong in a log line or a title.
    `serve` startup, the already-running line, and daemon logs pass it.
    A browser open and `openai4s url` go through `_sign_in_url`, which keeps
    the token in single-user mode and points at `/login` in team mode.
    """
    host, port = endpoint if endpoint is not None else (cfg.host, cfg.port)
    reachable_host = _reachable_host(host)
    authority = f"[{reachable_host}]" if ":" in reachable_host else reachable_host
    base = f"http://{authority}:{port}/"
    if not with_token:
        return base
    try:
        from openai4s.server import local_auth

        token = local_auth.read_token(cfg.data_dir)
    except Exception:  # noqa: BLE001 — never let this break `serve`
        token = None
    return f"{base}?token={token}" if token else base


def _sign_in_url(cfg, *, endpoint=None, team_mode=None) -> str:
    """The URL a person opens to sign in.

    Single-user mode is the tokenized `_url`. Team mode is `/login`: a
    `?token=` link does not authenticate a browser there, and it would only
    land in history. ``team_mode=None`` reads ``cfg.team_mode`` when the
    attribute exists. Callers that talk to an already-running daemon pass
    `_live_team_mode(cfg)` so a separate `url` process follows the daemon.
    """
    if team_mode is None:
        team_mode = bool(getattr(cfg, "team_mode", False))
    if team_mode:
        return _url(cfg, with_token=False, endpoint=endpoint) + "login"
    return _url(cfg, endpoint=endpoint)


def _sign_in_hint(cfg, *, endpoint=None, team_mode=None) -> str:
    """The line printed under a token-free origin."""
    if team_mode is None:
        team_mode = bool(getattr(cfg, "team_mode", False))
    if team_mode:
        return "sign in: " + _sign_in_url(cfg, endpoint=endpoint, team_mode=True)
    # ./setup.sh installs into the checkout's .venv, which is not on PATH in a
    # new terminal, so the bare command alone answered "command not found".
    return (
        "sign in: run `openai4s url` to print a sign-in link "
        "(in the OpenAI4S folder without it on PATH: `uv run openai4s url`)"
    )


def _print_already_running(cfg, pid: int) -> None:
    endpoint = _live_endpoint(cfg)
    print(
        f"daemon already running (pid {pid}) at "
        f"{_url(cfg, with_token=False, endpoint=endpoint)}"
    )
    print(_sign_in_hint(cfg, endpoint=endpoint, team_mode=_live_team_mode(cfg)))


def _sigterm_to_keyboard_interrupt(signum, frame):
    """Turn `openai4s stop`'s SIGTERM into the Ctrl-C path — nothing more.

    The state files must outlive the process they describe: clearing them
    here, at signal arrival, deleted the pidfile before the (possibly slow)
    runner/kernel teardown ran, so a `stop` that timed out told the user to
    retry against a pidfile the daemon had already removed — the retry and
    `stop --force` both saw "not running" while the port stayed bound.  The
    serve loop's finally clears state after teardown completes.
    """
    raise KeyboardInterrupt


def _foreground_cell_interrupt(agent):
    """Restore what Ctrl-C did before the worker had its own session.

    Until the kernel worker was moved into its own session, a terminal Ctrl-C
    was delivered to the whole foreground process group -- so it reached both
    this process, where the default handler raised KeyboardInterrupt out of
    `Agent.run`, and the worker, whose handler ended the running cell. Session
    isolation is deliberate (a stray Ctrl-C must not end every cell a daemon is
    running) and it takes the second half away from the CLI, where `Agent.run`
    executes cells on this very thread.

    So this restores exactly that pair and invents nothing: interrupt this
    Agent's own workers, then raise, which is what the two handlers did between
    them. Returns a context manager; off the main thread, or where the
    disposition cannot be set, it is a no-op and the old behaviour stands.
    """

    import contextlib
    import threading

    @contextlib.contextmanager
    def _installed():
        if threading.current_thread() is not threading.main_thread():
            yield
            return

        def _handler(signum, frame):  # noqa: ANN001, ARG001
            try:
                agent.interrupt_foreground()
            finally:
                # Unconditionally: the CLI has always exited on Ctrl-C, and a
                # run that survived because no worker happened to be up would
                # be a new behaviour arriving through a signal handler.
                raise KeyboardInterrupt

        try:
            previous = signal.signal(signal.SIGINT, _handler)
        except (ValueError, OSError):  # pragma: no cover - unsupported platform
            yield
            return
        try:
            yield
        finally:
            try:
                signal.signal(signal.SIGINT, previous)
            except (ValueError, OSError):  # pragma: no cover
                pass

    return _installed()


def _bind_failure_message(exc: OSError, cfg) -> str | None:
    """One clear line naming the env var to fix, or ``None`` to re-raise.

    ``build_server`` does more than bind, so only bind-shaped errnos map to
    the port: EADDRINUSE and EADDRNOTAVAIL cannot come from anywhere else,
    while EACCES is blamed on the port only when the port is actually
    privileged — a read-only data dir raises EACCES too, and that one must
    stay a traceback pointing at the real path.
    """
    prefix = f"error: cannot listen on {cfg.host}:{cfg.port} — "
    if exc.errno == errno.EADDRINUSE:
        return prefix + (
            "address already in use. A previous daemon may still be "
            "shutting down, or another process holds the port; free it or "
            "change OPENAI4S_PORT."
        )
    if exc.errno == errno.EACCES and cfg.port < 1024:
        return prefix + (
            "permission denied. Ports below 1024 are privileged; pick an "
            "unprivileged one via OPENAI4S_PORT (default 8760)."
        )
    if exc.errno == errno.EADDRNOTAVAIL:
        return prefix + (
            "this machine has no such address. Check OPENAI4S_HOST "
            "(127.0.0.1 serves locally)."
        )
    return None


def _unsettled_upload_message(journal: Path, reason: str) -> str:
    """The one line for an interrupted upload that keeps the daemon from starting."""
    version = journal.stem.removeprefix(".upload-")
    return (
        "error: an interrupted upload can be neither finished nor taken back "
        f"({reason}). If the disk is in order, move its journal to another folder "
        f"and start again: {journal}. The files then stay as they are. If it was "
        "replacing a file, the old one may be beside it, as a hidden file whose name "
        f"ends in {version}.backup."
    )


def _apply_serve_overrides(args, cfg) -> None:
    """Apply command-line listen overrides to config and the child environment.

    Host and port historically came only from environment variables.  Config's
    dataclass defaults are evaluated when its module is imported, so changing
    the environment alone here would be too late for the foreground process.
    Updating both keeps this process and a detached child on the same address.
    """

    host = getattr(args, "host", None)
    port = getattr(args, "port", None)
    if host:
        cfg.host = str(host)
        os.environ["OPENAI4S_HOST"] = str(host)
    if port is not None:
        cfg.port = int(port)
        os.environ["OPENAI4S_PORT"] = str(port)
    base = getattr(args, "base_path", None)
    if base is not None:
        # G-10: the gateway reads the base from the environment when it
        # builds its handler; a detached child inherits it the same way.
        from openai4s.server.base_path import ENV

        os.environ[ENV] = base


def _base_path_arg(value: str) -> str:
    """`--base-path`: the normalized prefix (`/` is the root, ``""``)."""
    from openai4s.server.base_path import normalize

    try:
        return normalize(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"{value!r} is not a path prefix: use plain segments such as /bio "
            "or /lab/openai4s"
        ) from exc


def _tcp_port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("port must be an integer") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1 and 65535")
    return port


def _open_daemon(request, *, timeout: float):
    """Open a local daemon URL without consulting environment proxies.

    Under WSL2 the daemon can be reached through its NAT address rather than
    loopback.  It is still a local control-plane request, so sending it through
    an inherited HTTP(S) proxy is both incorrect and a source of false startup
    failures.
    """

    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(request, timeout=timeout)


def _health_ready(cfg) -> bool:
    """True only when the listener identifies itself as an OpenAI4S daemon."""

    try:
        with _open_daemon(
            _url(cfg, with_token=False) + "health", timeout=1
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
        # The occupant may be any local service: a JSON body that is not an
        # object is "not our daemon", never a crash.
        return (
            response.status == 200
            and isinstance(payload, dict)
            and payload.get("status") == "ok"
        )
    except (OSError, ValueError):
        return False


def _cleanup_failed_detached_child(process) -> None:
    """Stop and reap a detached child whose readiness contract failed."""

    if process.poll() is not None:
        return
    try:
        process.terminate()
    except (ProcessLookupError, OSError):
        pass
    try:
        process.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    except (ProcessLookupError, OSError):
        return

    try:
        process.kill()
    except (ProcessLookupError, OSError):
        pass
    try:
        process.wait(timeout=5)
    except (ProcessLookupError, OSError, subprocess.TimeoutExpired):
        pass


def _cmd_serve_detached(args, cfg) -> int:
    """Start the same foreground server in a new POSIX session.

    The detached child owns the pid/state files and all shutdown handling.  The
    parent only redirects its descriptors, waits until the child-owned pidfile
    and the real ``/health`` response agree, and then returns.  This is
    intentionally a CLI convenience for Linux/macOS (including WSL2), not a
    native-Windows kernel path.
    """

    if os.name != "posix":
        print(
            "error: --detached is supported on Linux/macOS; on Windows run "
            "OpenAI4S inside WSL2.",
            file=sys.stderr,
        )
        return 2

    cfg.ensure_dirs()
    log_path = cfg.logs_dir / "app.out"
    command = [
        sys.executable,
        "-m",
        "openai4s",
        "serve",
        "--host",
        str(cfg.host),
        "--port",
        str(cfg.port),
        "--no-browser",
    ]
    with log_path.open("ab", buffering=0) as log:
        log_start = log.tell()
        process = subprocess.Popen(
            command,
            cwd=cfg.data_dir,
            env=dict(os.environ),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            start_new_session=True,
        )

    # A packaged bundle's first start can spend most of a minute on imports and
    # Store migrations on a slow disk; 30s produced false "did not become
    # ready" failures for a daemon that was seconds from healthy.
    ready_timeout = 60.0
    raw_timeout = os.environ.get("OPENAI4S_DETACHED_READY_TIMEOUT", "")
    if raw_timeout:
        try:
            ready_timeout = max(1.0, float(raw_timeout))
        except ValueError:
            pass
    deadline = time.monotonic() + ready_timeout
    exited: int | None = None
    while time.monotonic() < deadline:
        exited = process.poll()
        if exited is not None:
            break
        if _read_pid(cfg) == process.pid and _health_ready(cfg):
            # Re-check both identities after the request.  Another daemon on
            # the same address can answer /health, and a child that loses the
            # bind race can exit while that request is in flight.
            exited = process.poll()
            if exited is not None or _read_pid(cfg) != process.pid:
                break
            print(
                f"daemon started (pid {process.pid}) at "
                f"{_url(cfg, with_token=False)}"
            )
            print(_sign_in_hint(cfg))
            print(f"log: {log_path}")
            if not os.environ.get("OPENAI4S_NO_OPEN") and not getattr(
                args, "no_open", False
            ):
                try:
                    import webbrowser

                    webbrowser.open(_sign_in_url(cfg))
                except Exception:
                    pass
            return 0
        time.sleep(0.25)

    _cleanup_failed_detached_child(process)
    # Only inspect this child's bounded log segment, and only render lines
    # rebuilt from values this process owns (numbers, its config, its paths).
    # Never echo arbitrary startup output.
    try:
        with log_path.open("rb") as log:
            log.seek(log_start)
            startup = log.read(65536).decode("utf-8", errors="replace")
    except OSError:
        startup = ""
    refusal = _detached_startup_refusal(startup, cfg, log_path)
    if refusal is not None:
        message, status = refusal
        print(message, file=sys.stderr)
        return status
    if exited is not None:
        # The child is gone, so no wait ran out: say that, and keep a refusal's
        # status. Anything else a failed start exits with maps to 1.
        how = (
            f"was terminated by signal {-exited}"
            if exited < 0
            else f"exited with status {exited}"
        )
        print(
            f"error: detached daemon {how} before it became ready; "
            f"inspect {log_path}",
            file=sys.stderr,
        )
        return 2 if exited == 2 else 1
    print(
        f"error: detached daemon did not become ready within {ready_timeout:.0f}s "
        f"(OPENAI4S_DETACHED_READY_TIMEOUT overrides); inspect {log_path}",
        file=sys.stderr,
    )
    return 1


def _detached_startup_refusal(
    startup: str, cfg, log_path: Path
) -> tuple[str, int] | None:
    """The one-line diagnosis a detached child printed, rebuilt, or None.

    The foreground `serve` ends a refused start with one `error:` line and its
    exit status; the detached parent's caller should get the same line rather
    than a pointer to a log. Each shape is matched on its fixed words and
    re-rendered from what it carries that is safe to repeat -- version numbers,
    and paths this process computes itself -- so no free text from the log (a
    SQLite message, a path the log claims) reaches the terminal.
    """
    future = re.search(
        r"\[future_schema\] database schema (\d{1,10}) exceeds supported schema (\d{1,10});",
        startup,
    )
    if future:
        return (f"error: {FutureSchemaError(int(future[1]), int(future[2]))}", 2)
    failed = re.search(
        r"^error: migration to version (\d{1,10}) failed at step (\d{1,10}): "
        r"[^\n]{0,4096}?\. The database was rolled back and remains at version "
        r"(\d{1,10}); re-running is safe\.",
        startup,
        re.MULTILINE,
    )
    if failed:
        target, step, kept = (int(value) for value in failed.groups())
        db_path = Path(cfg.db_path)
        # The name `backup_database` gives the copy; named only if it is there.
        backup = db_path.with_name(f"{db_path.name}.v{kept}.bak")
        return (
            f"error: migration to version {target} failed at step {step}. The "
            f"database was rolled back and remains at version {kept}; re-running "
            f"is safe."
            + (f" A pre-upgrade backup is at {backup}." if backup.exists() else "")
            + f" The reason is in {log_path}.",
            2,
        )
    unsettled = re.search(
        r"^error: an interrupted upload can be neither finished nor taken back "
        r"[^\n]{1,8192}/(\.upload-v-[A-Za-z0-9_-]{1,64}\.json)\. The files then ",
        startup,
        re.MULTILINE,
    )
    if unsettled:
        journal = Path(cfg.data_dir) / "artifact-versions" / unsettled[1]
        return (
            _unsettled_upload_message(journal, f"the reason is in {log_path}"),
            1,
        )
    lines = set(startup.splitlines())
    for code in (errno.EADDRINUSE, errno.EACCES, errno.EADDRNOTAVAIL):
        bind = _bind_failure_message(OSError(code, os.strerror(code)), cfg)
        if bind is not None and bind in lines:
            return (bind, 1)
    return None


def _prepared_config():
    """``get_config()``, or None after one ``error:`` line about the data dir.

    ``get_config()`` creates the data directory. When ``OPENAI4S_DATA_DIR``
    names a file, or a place this user cannot create or write, that ``mkdir``
    was the last line of a traceback; ``doctor`` already said the same thing
    in words, so this says it the way doctor does and points at it.
    """
    try:
        return get_config()
    except OSError as exc:
        target = Path(get_config(initialize_dirs=False).data_dir)
        if target.exists() and not target.is_dir():
            reason = "it is not a directory"
        else:
            reason = exc.strerror or str(exc)
            if exc.filename:
                reason += f": {exc.filename}"
        print(
            f"error: cannot use the data directory {target} ({reason}); point "
            "OPENAI4S_DATA_DIR at a directory this user can write to "
            "(`openai4s doctor` checks it)",
            file=sys.stderr,
        )
        return None


def cmd_serve(args) -> int:
    from openai4s.server import build_server, run_server
    from openai4s.server.artifacts import UploadRecoveryError

    try:
        preflight_schema(get_config(initialize_dirs=False).db_path)
    except FutureSchemaError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    cfg = _prepared_config()
    if cfg is None:
        return 1
    _apply_serve_overrides(args, cfg)
    if getattr(args, "verbose", False):
        # Read by the gateway's startup notes; a detached child inherits it.
        from openai4s.server.local_auth import STARTUP_VERBOSE_ENV

        os.environ[STARTUP_VERBOSE_ENV] = "1"
    if getattr(args, "detached", False):
        # The parent never claims the singleton: the detached child re-runs
        # this command and acquires the pidfile under its own pid, which is
        # exactly the identity the readiness wait checks. A quick liveness
        # peek keeps the common "already running" answer immediate.
        existing = _read_pid(cfg)
        if existing and _daemon_alive(cfg, existing):
            _print_already_running(cfg, existing)
            return 1
        return _cmd_serve_detached(args, cfg)
    # Atomically claim the singleton, covering the whole boot. A plain
    # read-then-write let a second `serve` racing a slow store open/migration
    # pass a separate liveness check and boot the same data dir concurrently;
    # O_EXCL makes the claim one step so exactly one booter wins. Every
    # build-failure path below clears only the state this process owns.
    if not _acquire_singleton(cfg):
        existing = _read_pid(cfg)
        if existing and _daemon_alive(cfg, existing):
            _print_already_running(cfg, existing)
        else:
            print(
                "another `openai4s serve` is starting on this data dir; "
                "retry in a moment",
                file=sys.stderr,
            )
        return 1
    my_pid = os.getpid()
    # Arm the SIGTERM handler before the (possibly slow) build_server: a signal
    # arriving mid-build must run teardown, not the interpreter's default
    # terminate, which would orphan the pidfile just claimed above. A startup
    # that fails puts back the disposition it found, so an in-process caller
    # does not inherit this one from a `serve` that never served.
    previous_sigterm = signal.signal(signal.SIGTERM, _sigterm_to_keyboard_interrupt)
    # Bind before the banner: "listening" printed ahead of the actual bind made
    # a port collision look like a crash after a successful start. Binding also
    # mints the access token, so a following `openai4s url` or browser open can
    # include it. The listening line itself does not.
    try:
        httpd = build_server(cfg)
    except MigrationError as exc:
        # A newer database (FutureSchemaError) or an upgrade that failed and
        # was rolled back. Either way the message is the whole diagnosis --
        # the versions, and for a failed upgrade where the kept backup is --
        # so it is the one line printed, not the last line of a traceback.
        signal.signal(signal.SIGTERM, previous_sigterm)
        _clear_state(cfg, only_if_owned_by=my_pid)
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except UploadRecoveryError as exc:
        signal.signal(signal.SIGTERM, previous_sigterm)
        _clear_state(cfg, only_if_owned_by=my_pid)
        reason = getattr(exc.error, "strerror", None) or str(exc.error)
        print(_unsettled_upload_message(exc.journal, reason), file=sys.stderr)
        return 1
    except OSError as exc:
        signal.signal(signal.SIGTERM, previous_sigterm)
        _clear_state(cfg, only_if_owned_by=my_pid)
        message = _bind_failure_message(exc, cfg)
        if message is None:
            raise
        print(message, file=sys.stderr)
        return 1
    except BaseException:
        signal.signal(signal.SIGTERM, previous_sigterm)
        _clear_state(cfg, only_if_owned_by=my_pid)
        raise
    # Flushed: stdout is block-buffered whenever it is not a terminal, so under
    # nohup, a redirect to a log file or `--detached` these lines -- the only
    # ones naming the address actually bound -- sat in the buffer until the
    # daemon exited, and the log of a running daemon never showed them.
    # No sign-in line here: build_server has just printed the gateway's
    # startup notice with the same sentence (or team mode's /login address),
    # and printing ours too showed it twice in two wordings.
    # G-14: with the gateway's one sign-in line, these make the whole
    # three-line banner: address, data dir, how to sign in. The optional
    # packages this Python lacks are `openai4s doctor`'s (or `--verbose`'s).
    print(
        f"openai4s listening at {_url(cfg, with_token=False)} "
        f"(model={cfg.llm.model}); web UI ready, Ctrl-C to stop.",
        flush=True,
    )
    print(f"data dir: {cfg.data_dir}", flush=True)
    if cfg.team_mode:
        # First boot of team mode with no accounts: print the bootstrap
        # command and start normally — never prompt, never block (M1-3).
        try:
            from openai4s.store import get_store

            if get_store(cfg.db_path).team.count_users() == 0:
                print(
                    "team mode is ON but no users exist yet; create the "
                    "first admin with:\n"
                    "  openai4s user add <name> --role admin",
                    flush=True,
                )
        except Exception:
            pass
    if not os.environ.get("OPENAI4S_NO_OPEN") and not getattr(args, "no_open", False):

        def _open():
            time.sleep(1.0)
            try:
                import webbrowser

                webbrowser.open(_sign_in_url(cfg))
            except Exception:
                pass

        import threading

        threading.Thread(target=_open, daemon=True).start()
    try:
        # The shared service loop (gateway.run_server): serve_app and this
        # command must not carry two copies of serve/teardown that can drift.
        run_server(httpd)
    finally:
        _clear_state(cfg, only_if_owned_by=my_pid)
    return 0


def _doctor_config():
    """A config for doctor that does not have to create anything to exist.

    ``get_config()`` calls ``ensure_dirs()``, and that is exactly what fails
    when ``OPENAI4S_DATA_DIR`` names a file, or a directory this user cannot
    write to, or one that cannot be created — the startup failure doctor is
    meant to diagnose. Raising here handed back a traceback instead of the
    report and its documented exit code 2, in the one situation the command
    exists for. The plain ``Config`` reads env and defaults and touches
    nothing; ``doctor``'s data check then reports what is wrong with it.
    """
    from openai4s.config import Config

    try:
        return get_config()
    except Exception:  # noqa: BLE001 - the bootstrap failure is the diagnosis
        return Config()


_DOCTOR_EXIT_STATUS_HELP = """\
exit status:
  0  every check passed
  1  usable, with the degradations the report names (warnings)
  2  not ready: at least one check failed

Without --network nothing leaves this machine, and the model line says the API
key is "not verified". With --network (and networking allowed), doctor also sends
one small request to the provider to confirm the key and the model id, and one
HEAD to each built-in science database.
"""


def cmd_doctor(args) -> int:
    """Check whether this installation can actually do the work.

    Deliberately needs no daemon: the situation that motivates running it is
    usually one where the daemon will not start.

    Exit code is the verdict — 0 for ok, 1 for degraded-but-usable, 2 when a
    check failed outright — so a setup script can branch on it rather than
    grepping prose.
    """
    from openai4s import doctor
    from openai4s.cli.lang import cli_language

    # CLI-35: the human form speaks `OPENAI4S_LANG` / the locale's language;
    # `--json` is a machine interface and stays English, byte for byte.
    as_json = bool(getattr(args, "json", False))
    language = "en" if as_json else cli_language()
    # `--network` is the one switch for everything that leaves this machine:
    # the built-in science hosts (one HEAD each) and one small authenticated
    # request that confirms the API key and the model id with the provider.
    # Without it the model line says the key was not verified, rather than
    # reading "All checks passed" beside a key the provider would refuse.
    if getattr(args, "network", False):
        result = doctor.report(
            _doctor_config(),
            network=True,
            live_model=doctor.send_test_request,
            language=language,
        )
    else:
        result = doctor.report(_doctor_config(), language=language)
    # G-14: the optional packages this Python lacks used to be the first line
    # of every `serve`; they are a fact about the install, so doctor says them.
    # Informational: they never change the verdict or the exit status.
    optional_missing = _optional_packages_missing()
    if as_json:
        result = {**result, "optional_packages_missing": optional_missing}
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        rendered = doctor.render(result, language=language)
        if optional_missing:
            from openai4s.cli.lang import phrases

            note = phrases(language)(
                "doctor.optional_missing",
                count=len(optional_missing),
                names=", ".join(optional_missing),
                remedy=_optional_packages_remedy(language),
            )
            # Under the checks, above the blank line and the verdict, which
            # stays the last line (scripts and the language tests read it).
            checks, _, verdict = rendered.rpartition("\n\n")
            rendered = f"{checks}\n{note}\n\n{verdict}"
        print(rendered)
    return {doctor.OK: 0, doctor.WARN: 1, doctor.FAIL: 2}[result["status"]]


def _optional_packages_missing() -> list[str]:
    """The optional scientific packages this Python lacks (pip names).

    `missing_core` only reads package metadata: nothing is installed, and
    nothing leaves the machine.
    """
    try:
        from openai4s.kernel import preinstall

        return [pip for pip, _module in preinstall.missing_core()]
    except Exception:  # noqa: BLE001 - a note must not break doctor
        return []


def _optional_packages_remedy(language: str) -> str:
    from openai4s import doctor

    return doctor._COPY["zh" if language == "zh" else "en"][
        "runtime.missing_envs.remedy"
    ]


def _diagnostics_bundle_note(path) -> str | None:
    """What to say when a package command is handed a diagnostics bundle.

    Both are zips the CLI writes, and "has no manifest.json; it is not an
    OpenAI4S package" (the bundle has MANIFEST.json) did not say which command
    the file belongs to.
    """
    import zipfile

    try:
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
    except (OSError, zipfile.BadZipFile):
        return None
    if {"report.json", "MANIFEST.json"} <= names and "manifest.json" not in names:
        return (
            f"{Path(path).name} is a diagnostics bundle from `openai4s "
            "diagnostics`, not an exported session: read its report.json "
            "directly. verify-package and inspect-package read session packages "
            "exported from the workbench (.openai4s-session.zip)."
        )
    return None


def cmd_verify_package(args) -> int:
    """Verify an exported session/evidence package in a clean environment."""
    from openai4s.evidence import EvidenceError, verify_package

    try:
        report = verify_package(args.package)
    except EvidenceError as e:
        print(f"cannot verify: {_diagnostics_bundle_note(args.package) or e}")
        return 2
    print(f"package: {report['path']}")
    print(f"  format: {report['format']} (schema {report['schema_version']})")
    print(f"  archive sha256: {report['archive_sha256']}")
    print(f"  files verified: {len(report['files_verified'])}")
    if report["ok"]:
        print("  OK — every listed file matches its recorded hash, and the")
        print("       manifest matches its own digest.")
        if report.get("importable"):
            print("       Its records pass the importer's checks.")
        print(f"  note: {report['verifies']}")
        return 0
    print(f"  FAILED — {len(report['problems'])} problem(s):")
    for problem in report["problems"]:
        print(f"    - {problem}")
    return 1


def cmd_inspect_package(args) -> int:
    """Say how an exported session's runtime behaved, from the package alone.

    Integrity first, with the same verifier as `verify-package`, then the
    diagnosis the exporter writes into DIAGNOSTICS.md -- recomputed here, so a
    package from an older release (with no `runtime/` members at all) still
    gets turns, stops, parse errors, gaps and Cell failures from its ledger,
    messages and Notebook. Exit 0 when the package is intact, 1 when it is
    not, 2 when it cannot be read. Findings do not change the exit code.
    """
    from openai4s.evidence import EvidenceError, verify_package
    from openai4s.package_diagnosis import (
        PackageReadError,
        diagnose,
        read_package,
        render_markdown,
    )

    try:
        report = verify_package(args.package)
        diagnosis = diagnose(read_package(args.package))
    except (EvidenceError, PackageReadError) as e:
        print(f"cannot inspect: {_diagnostics_bundle_note(args.package) or e}")
        return 2
    if args.json:
        print(
            json.dumps(
                {
                    "integrity": {
                        "ok": report["ok"],
                        "archive_sha256": report["archive_sha256"],
                        "problems": report["problems"],
                    },
                    "diagnosis": diagnosis,
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
        return 0 if report["ok"] else 1
    if not report["ok"]:
        print(
            f"WARNING: this package does not verify ({len(report['problems'])} "
            "problem(s)); what follows describes modified contents."
        )
        for problem in report["problems"]:
            print(f"  - {problem}")
        print()
    print(render_markdown(diagnosis))
    return 0 if report["ok"] else 1


def cmd_diagnostics(args) -> int:
    """Write a redacted diagnostic bundle for a bug report."""
    from openai4s.diagnostics import build_bundle

    cfg = _prepared_config()
    if cfg is None:
        return 1
    target = (
        Path(args.output) if args.output else Path.cwd() / "openai4s-diagnostics.zip"
    )
    if target.is_dir():
        print(
            f"error: {target} is a directory; give the bundle a file name, "
            f"e.g. -o {target / 'openai4s-diagnostics.zip'}",
            file=sys.stderr,
        )
        return 1
    from openai4s import doctor

    # Doctor's verdicts go in (offline: no request to the model provider), so
    # the bundle says whether the sandbox, runtime and model setup held, not
    # only which knobs were set.
    try:
        result = build_bundle(cfg, target, doctor_report=doctor.report(cfg))
    except OSError as exc:
        reason = exc.strerror or str(exc)
        if exc.filename and str(exc.filename) != str(target):
            reason += f": {exc.filename}"
        print(f"error: cannot write {target} ({reason})", file=sys.stderr)
        return 1
    print(f"wrote {result['path']}")
    print(f"  included: {', '.join(result['included']) or 'nothing'}")
    for item in result["excluded"]:
        print(f"  excluded: {item['path']} ({item['reason']})")
    print(
        "\nLog lines and report fields are redacted, but review the file before "
        "sharing it — only you know what your own output contains."
    )
    return 0


def _state_config():
    """The config for `status`, `url` and `stop`, which only read state files.

    ``get_config()`` creates the data directory and its subdirectories, so a
    mistyped ``OPENAI4S_DATA_DIR`` answered "not running" and left a new empty
    data directory behind, and one naming a file or an unwritable place was a
    traceback from ``mkdir``.
    """
    return get_config(initialize_dirs=False)


def _data_dir_not_a_directory(cfg) -> str | None:
    """The `error:` line for a data dir that names a file, else None.

    Reading the pidfile below such a path raises ``NotADirectoryError``.
    """
    data_dir = getattr(cfg, "data_dir", None)
    if data_dir is None:
        return None
    target = Path(data_dir)
    if target.exists() and not target.is_dir():
        return (
            f"error: the data directory {target} is not a directory; point "
            "OPENAI4S_DATA_DIR at the one the daemon was started with"
        )
    return None


def _not_running_line(cfg) -> str:
    """`daemon: not running`, naming the data dir that was checked."""
    data_dir = getattr(cfg, "data_dir", None)
    if data_dir is None:
        return "daemon: not running"
    if not Path(data_dir).exists():
        return (
            f"daemon: not running (there is no data directory at {data_dir}; "
            "check OPENAI4S_DATA_DIR)"
        )
    return f"daemon: not running (data dir {data_dir})"


def cmd_status(args) -> int:
    cfg = _state_config()
    refusal = _data_dir_not_a_directory(cfg)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    pid = _read_pid(cfg)
    if not pid or not _daemon_alive(cfg, pid):
        if getattr(args, "json", False):
            print(json.dumps({"running": False, "data_dir": str(cfg.data_dir)}))
        else:
            print(_not_running_line(cfg))
        return 1
    endpoint = _recorded_endpoint(cfg, pid)
    # confirm via /health
    try:
        with _open_daemon(
            _url(cfg, with_token=False, endpoint=endpoint) + "health", timeout=3
        ) as r:
            health = json.loads(r.read().decode("utf-8"))
        if getattr(args, "json", False):
            # Keyed on the sidecar describing *this* pid, not on
            # `_recorded_endpoint`: that answers a stricter question (is the
            # recorded generation still the live one, which needs a process
            # start token from Linux procfs or macOS sysctl) and has nothing to
            # do with which build is running. Gating on it reported
            # `version: null, bundle_id: null` for a healthy current daemon,
            # and the Windows launcher renders that as "your session is still
            # running an older version".
            state = _recorded_state(cfg)
            recorded = (state or {}).get("pid")
            if (
                not isinstance(recorded, int)
                or isinstance(recorded, bool)
                or recorded != pid
            ):
                state = None
            # Everything the text form says, so a script that wants the port
            # does not have to parse the sentence. The plain origin, as there.
            host, port = endpoint if endpoint is not None else (cfg.host, cfg.port)
            print(
                json.dumps(
                    {
                        "running": True,
                        "pid": pid,
                        "version": (state or {}).get("version")
                        or health.get("version"),
                        "bundle_id": (state or {}).get("bundle_id"),
                        "url": _url(cfg, with_token=False, endpoint=endpoint),
                        "host": host,
                        "port": port,
                        "model": health.get("model"),
                        "data_dir": str(cfg.data_dir),
                        # G-5: what the daemon reports about itself.
                        **_status_runtime(health, state),
                    }
                )
            )
            return 0
        # The plain origin, never the `?token=` bootstrap URL: `status` is a
        # health check whose output ends up in CI and support logs, and the
        # release pipeline itself treats that URL as a credential. The URL a
        # person opens is one explicit command away.
        print(
            f"daemon: running (pid {pid}) at "
            f"{_url(cfg, with_token=False, endpoint=endpoint)}"
        )
        print(
            "  open     : run `openai4s url` for the sign-in URL (in the "
            "OpenAI4S folder without it on PATH: `uv run openai4s url`)"
        )
        print(f"  model    : {health.get('model')}")
        # G-5: the same facts `--json` carries, one short line each.
        recorded_state = _recorded_state(cfg)
        version = health.get("version") or (recorded_state or {}).get("version")
        if version:
            print(f"  version  : {version}")
        runtime = _status_runtime(health, recorded_state)
        for line in _status_runtime_lines(runtime):
            print(line)
        from openai4s import doctor

        if doctor.credential_missing(cfg):
            # A model name alone reads as "ready". Local configuration, like
            # the data directory below: nothing is asked of the daemon.
            print(
                "  api key  : not configured — add one in Settings → Models "
                "(or set OPENAI4S_LLM_API_KEY in .env and restart)"
            )
        # The loopback health response is intentionally a minimal public
        # projection.  The CLI already owns the local configuration, so it can
        # report the data directory without publishing an absolute host path
        # over HTTP.
        print(f"  data_dir : {cfg.data_dir}")
        return 0
    except (OSError, ValueError):
        # `URLError` is an `OSError`, but it is not the only way this fails: a
        # daemon that accepts the connection and then never answers raises a
        # bare `TimeoutError` from the read, and a non-JSON body is a
        # `ValueError`. Both used to escape as a traceback and exit 1.
        print(f"daemon: pid {pid} alive but /health unreachable")
        return 2


def _status_runtime(health: dict, state: dict | None) -> dict:
    """`uptime_s`, `sandbox`, `rss_mb`, `active_sessions` for `status` (G-5).

    From the daemon's own `/health`; an older daemon without those fields
    still gets an uptime from the statefile it wrote at start.
    """
    uptime = health.get("uptime_s")
    if not isinstance(uptime, (int, float)) or isinstance(uptime, bool):
        started = (state or {}).get("started_at")
        uptime = (
            max(0, int(time.time()) - started)
            if isinstance(started, int) and not isinstance(started, bool)
            else None
        )
    sandbox = health.get("sandbox")
    return {
        "uptime_s": uptime,
        "sandbox": sandbox if isinstance(sandbox, dict) else None,
        "rss_mb": health.get("rss_mb"),
        "active_sessions": health.get("active_sessions"),
    }


def _status_runtime_lines(runtime: dict) -> list[str]:
    from openai4s.server.health import format_uptime

    lines = [f"  uptime   : {format_uptime(runtime.get('uptime_s'))}"]
    sandbox = runtime.get("sandbox")
    if isinstance(sandbox, dict):
        state = "active" if sandbox.get("active") else "NOT active"
        lines.append(f"  sandbox  : {sandbox.get('mode')} ({state})")
    if runtime.get("rss_mb") is not None:
        lines.append(f"  memory   : {runtime['rss_mb']} MB")
    if runtime.get("active_sessions") is not None:
        lines.append(f"  sessions : {runtime['active_sessions']} running a turn")
    return lines


def _wait_pid_exit(
    pid: int, *, attempts: int | None = None, interval: float = 0.1
) -> bool:
    """Poll until ``pid`` is gone; True means it actually exited.

    The default grace period is ``TERM_GRACE_S`` — the same budget
    ``execution/process_group.py`` gives a job's SIGTERM — so daemon stops
    and job stops cannot quietly drift apart.  The pid-shaped ladder itself
    stays local on purpose: the daemon is not this CLI's child (there is no
    ``Popen`` to reap, which the group helpers require) and it is not
    reliably its own process-group leader (under nohup/launchd the pgid may
    be shared with siblings), so ``killpg`` semantics do not transfer.
    Leader-only signalling is safe here: kernel workers exit on their
    manager pipe's EOF when the daemon dies.
    """
    if attempts is None:
        attempts = max(1, round(TERM_GRACE_S / interval))
    for _ in range(attempts):
        if not _pid_alive(pid):
            return True
        time.sleep(interval)
    return not _pid_alive(pid)


#: How long `openai4s stop` waits, in total, for the daemon to exit before it
#: reports failure (or, with ``--force``, escalates to SIGKILL). The first
#: stretch is the shared SIGTERM grace, ``TERM_GRACE_S``; a daemon tearing down
#: a first-kernel bootstrap or several live kernels was measured at 8-9s, and
#: returning 2 at the 5s grace sent scripts toward ``--force`` for a shutdown
#: that was about to finish by itself.
STOP_TIMEOUT_S = 30.0
_STOP_POLL_INTERVAL_S = 0.1


def _positive_seconds(value: str) -> float:
    try:
        seconds = float(value)
    except ValueError:
        seconds = math.nan
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return seconds


def _poll_attempts(seconds: float) -> int:
    return max(1, round(seconds / _STOP_POLL_INTERVAL_S))


def cmd_stop(args) -> int:
    cfg = _state_config()
    refusal = _data_dir_not_a_directory(cfg)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    pid = _read_pid(cfg)
    if not pid or not _daemon_alive(cfg, pid):
        print(_not_running_line(cfg))
        _clear_state(cfg)
        return 1
    timeout = getattr(args, "timeout", None) or STOP_TIMEOUT_S
    force = getattr(args, "force", False)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass  # exited between the aliveness check and the signal
    grace = min(timeout, TERM_GRACE_S)
    stopped = _wait_pid_exit(
        pid, attempts=_poll_attempts(grace), interval=_STOP_POLL_INTERVAL_S
    )
    remaining = timeout - grace
    if not stopped and remaining > 0:
        # Past the SIGTERM grace a live daemon is usually still tearing down
        # (a cell's interrupt, kernel workers, the store). Say so and keep
        # polling instead of calling a shutdown in progress a failure.
        print(
            f"daemon (pid {pid}) is shutting down… waiting up to "
            f"{remaining:g}s more",
            file=sys.stderr,
            flush=True,
        )
        stopped = _wait_pid_exit(
            pid, attempts=_poll_attempts(remaining), interval=_STOP_POLL_INTERVAL_S
        )
    if not stopped and force:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stopped = _wait_pid_exit(pid)
    if not stopped:
        # An in-flight cell can hold shutdown past the timeout. The state
        # files must outlive the process they describe: clearing them here left
        # a live daemon on a bound port that `status` and a second `stop` both
        # called "not running", and the next `serve` crashed into.
        hint = (
            "it ignored SIGKILL"
            if force
            else "retry `openai4s stop`, `openai4s stop --timeout <seconds>` to "
            "wait longer, or `openai4s stop --force` to SIGKILL it"
        )
        print(
            f"error: daemon (pid {pid}) is still shutting down after "
            f"{timeout:g}s — {hint}",
            file=sys.stderr,
        )
        return 2
    _clear_state(cfg)
    print(f"daemon stopped (pid {pid})")
    return 0


def cmd_lab(args) -> int:
    from openai4s.mhs_lab.cli import main as lab_main

    return lab_main(list(args.lab_args))


def _open_in_browser(url: str) -> bool:
    """Hand ``url`` to the default browser; False when none could be started."""
    try:
        import webbrowser

        return bool(webbrowser.open(url))
    except Exception:  # noqa: BLE001 - no browser is an answer, not a crash
        return False


def cmd_open(args) -> int:
    """Open the running daemon's web UI in the default browser, signed in (G-2).

    `serve` opens a tab once, at startup; after that the only way back in was
    `openai4s url` and a copy-paste. This is the explicit request, so
    OPENAI4S_NO_OPEN (which silences the implicit open at startup) does not
    apply. With no daemon running it opens nothing and says how to start one.
    """
    cfg = _state_config()
    refusal = _data_dir_not_a_directory(cfg)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    pid = _read_pid(cfg) if getattr(cfg, "pidfile", None) is not None else None
    if not (pid and _daemon_alive(cfg, pid)):
        print(
            f"error: no OpenAI4S daemon is running for data dir {cfg.data_dir}. "
            "Start one with `openai4s serve` (it opens the browser itself) or "
            "`openai4s serve --detached` to keep this terminal, then run "
            "`openai4s open` again. If it was started with another data dir or "
            "port, pass the same --data-dir / OPENAI4S_PORT here.",
            file=sys.stderr,
        )
        return 1
    endpoint = _live_endpoint(cfg)
    team_mode = _live_team_mode(cfg)
    # G-8: the single-use link `openai4s url` prints (one click on its Sign in
    # page), or the long-lived form from a daemon that predates those.
    link, _kind = _browser_link(cfg, endpoint, team_mode)
    origin = _url(cfg, with_token=False, endpoint=endpoint)
    if _open_in_browser(link):
        print(f"opened {origin} in your browser")
        return 0
    # No browser here (a server, an SSH session): the link is the way in.
    print(
        "could not start a browser here; open this link yourself "
        "(`openai4s url` prints it again, with how to reach it remotely):",
        file=sys.stderr,
    )
    print(link)
    return 1


def _running_daemon_health(cfg) -> dict | None:
    """The running daemon's `/health`, ``{}`` when it does not answer, or
    None when no daemon runs for this data dir."""
    pid = _read_pid(cfg) if getattr(cfg, "pidfile", None) is not None else None
    if not (pid and _daemon_alive(cfg, pid)):
        return None
    endpoint = _live_endpoint(cfg)
    try:
        with _open_daemon(
            _url(cfg, with_token=False, endpoint=endpoint) + "health", timeout=3
        ) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


def cmd_update(args) -> int:
    """`openai4s update --check | --apply | --to VERSION` (G-6)."""
    from openai4s.update import install

    cfg = _prepared_config()
    if cfg is None:
        return 1
    deps = install.Deps(health=lambda: _running_daemon_health(cfg))
    if getattr(args, "apply", False) or getattr(args, "to", None):
        return install.run_apply(
            cfg, deps, to=getattr(args, "to", None), force=bool(args.force)
        )
    return install.run_check(cfg, deps, as_json=bool(args.json), out=sys.stdout)


def cmd_service(args) -> int:
    """`openai4s service install|uninstall|status|print` (G-12)."""
    from openai4s.cli import service

    cfg = _state_config()
    refusal = _data_dir_not_a_directory(cfg)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    pid = _read_pid(cfg) if getattr(cfg, "pidfile", None) is not None else None
    return service.run(
        args.service_action,
        cfg,
        daemon_running=bool(pid and _daemon_alive(cfg, pid)),
        dry_run=bool(getattr(args, "dry_run", False)),
    )


def cmd_logs(args) -> int:
    """Print the daemon's event log, `--follow` to keep printing (G-3)."""
    from openai4s.cli import logs

    cfg = _state_config()
    refusal = _data_dir_not_a_directory(cfg)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    return logs.run(
        Path(cfg.data_dir) / "logs",
        tail=int(getattr(args, "tail", 50)),
        as_json=bool(getattr(args, "json", False)),
        follow_file=bool(getattr(args, "follow", False)),
    )


def _signin_link(cfg, endpoint=None) -> str | None:
    """A single-use, three-minute sign-in link from the running daemon (G-8).

    Minted by the daemon over an authenticated local call (the access token
    in a header, never in the URL). None when there is no token to present,
    no daemon answers, or the daemon predates single-use links.
    """
    from openai4s.server import contract, local_auth

    token = _daemon_token(cfg)
    if not token:
        return None
    base = _url(cfg, with_token=False, endpoint=endpoint).rstrip("/")
    request = urllib.request.Request(
        base + contract.API_ROOT + "/auth/signin-code", data=b"{}", method="POST"
    )
    request.add_header("Content-Type", "application/json")
    request.add_header(local_auth.TOKEN_HEADER, token)
    try:
        with _open_daemon(request, timeout=5) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError):
        return None
    path = payload.get("path") if isinstance(payload, dict) else None
    if not isinstance(path, str) or not path.startswith("/signin?code="):
        return None
    return base + path


def _browser_link(cfg, endpoint=None, team_mode: bool = False) -> tuple[str, str]:
    """``(link, kind)`` to hand a person: ``single_use``, ``token`` or ``team``.

    The single-use link when the daemon can mint one; the long-lived token
    form only for a daemon that cannot (one that predates single-use links).
    """
    if team_mode:
        return _sign_in_url(cfg, endpoint=endpoint, team_mode=True), "team"
    link = _signin_link(cfg, endpoint)
    if link:
        return link, "single_use"
    return _sign_in_url(cfg, endpoint=endpoint, team_mode=False), "token"


def _url_notes(cfg, *, endpoint=None, kind: str = "token") -> list[str]:
    """What a person needs beside the sign-in link (G-9), one line each.

    How long the link works, and how to reach the daemon from another
    computer. OpenAI4S needs one forwarded port: artifact previews run on the
    same port under the other loopback name (`localhost` <-> `127.0.0.1`),
    which an SSH forward to loopback serves under both names.
    """
    port = endpoint[1] if endpoint is not None else cfg.port
    if kind == "team":
        valid = (
            "valid: this is the sign-in page; it asks for your account and the "
            "link itself grants nothing."
        )
    elif kind == "single_use":
        valid = (
            "valid: one sign-in, within 3 minutes. It opens a page with a Sign "
            "in button, so a link preview cannot use it up; this browser then "
            "stays signed in. Scripts that need the long-lived form: "
            "`openai4s url --token`."
        )
    elif kind == "none":
        return []
    else:
        valid = (
            "valid: this link carries the daemon's long-lived access token. It "
            "signs a browser in for 30 days and keeps working after restarts, "
            "so do not share it."
        )
    remote = (
        f"remote: from another computer, forward port {port} over SSH "
        f"(`ssh -L {port}:127.0.0.1:{port} <this machine>`) and open the link "
        "there. That one port carries the app and its artifact previews; keep "
        "it on loopback there (localhost / 127.0.0.1), not a network address."
    )
    return [valid, remote]


def cmd_url(args) -> int:
    cfg = _state_config()
    refusal = _data_dir_not_a_directory(cfg)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    endpoint = _live_endpoint(cfg)
    team_mode = _live_team_mode(cfg)
    pid = _read_pid(cfg) if getattr(cfg, "pidfile", None) is not None else None
    alive = bool(pid and _daemon_alive(cfg, pid))
    fallback = False
    if getattr(args, "token", False) and not team_mode:
        # The long-lived form, for scripts and launchers (G-8).
        link, kind = _sign_in_url(cfg, endpoint=endpoint, team_mode=False), "token"
    elif alive or team_mode:
        link, kind = _browser_link(cfg, endpoint, team_mode)
        fallback = kind == "token"
    else:
        # No daemon to mint a single-use code: the plain address, and the
        # warning below. `--token` still prints the long-lived form.
        link, kind = _url(cfg, with_token=False, endpoint=endpoint), "none"
    print(link)
    # G-9: how long the link works and how to use it from another computer.
    # On stderr, so stdout stays exactly one URL for `$(openai4s url)`.
    for line in _url_notes(cfg, endpoint=endpoint, kind=kind):
        print(line, file=sys.stderr)
    if fallback:
        print(
            "note: the running daemon did not issue a single-use link (it may "
            "predate them; restart it to get them), so this is the long-lived "
            "form.",
            file=sys.stderr,
        )
    # The URL still goes to stdout (scripts read it, and a daemon may be about
    # to start), but a link to a port nothing listens on is a dead end for a
    # person: say so on stderr, and name the usual cause — a daemon started
    # with a different data dir or port than this shell has.
    if getattr(cfg, "pidfile", None) is not None and not alive:
        missing = "" if Path(cfg.data_dir).exists() else " (it does not exist)"
        print(
            "warning: no OpenAI4S daemon is running for data dir "
            f"{cfg.data_dir}{missing}; start it with ./start.sh or `openai4s serve`. If "
            "it was started with OPENAI4S_DATA_DIR or OPENAI4S_PORT, run this "
            "command with the same variables.",
            file=sys.stderr,
        )
    return 0


#: `openai4s run` exit status for a run that ended without a completion.
#: Only ``stop_reason == "submitted"`` is a completion; ``max_turns``,
#: ``no_progress``, ``cancelled`` and any reason the CLI does not know all map
#: here, so an unknown terminal fails closed. Not 2, which already means a
#: refusal (a usage error, a code mode whose test runner nothing can
#: authorize, environment readiness, a newer database schema, an upgrade
#: migration that failed and was rolled back).
RUN_NOT_COMPLETED_EXIT = 3

#: The `--json` code for a Store refusal that is not a newer schema: an upgrade
#: migration that failed and was rolled back, or one refused before it began.
MIGRATION_FAILED_CODE = "migration_failed"

_RUN_DESCRIPTION = """\
Run one task in this process and print the result. No daemon is needed, and
the model comes from the environment or a .env file (OPENAI4S_LLM_PROVIDER,
OPENAI4S_LLM_MODEL and the provider's API key variable).

The agent works in the current directory: the files it writes land here and
are listed when it finishes. The run is also stored as a session: start the
web UI (`openai4s serve`) to open it, read its answer and see the code that
ran in its Notebook.
"""

_RUN_EXIT_STATUS_HELP = """\
exit status:
  0  the run completed (stop_reason "submitted")
  1  an unhandled error: a Python traceback on stderr, also saved in
     <data_dir>/logs/cli-run.log (summarised by `openai4s diagnostics`)
  2  refused: a usage error (an empty task: empty_task; an invalid
     --allow-test-command: invalid_allow_test_command), an explicit --mode
     reusable_pipeline|codebase_change whose test command nothing can
     authorize (code_mode_test_runner_unauthorized), the standard environment
     is not ready, the database schema is newer than this build
     (future_schema), or an upgrade of an older database failed and was
     rolled back (migration_failed; the error line names the kept backup);
     --json prints the error and its code on stdout, and the two database
     refusals still print their error line on stderr
  3  the run ended without completing: stop_reason max_turns, no_progress,
     cancelled (also Ctrl-C: one "interrupted:" line on stderr), or any
     other value; or the kernel process exited three times in a row
     (kernel_execution_failed: one "error:" line on stderr, --json prints
     the error and its code on stdout, -v adds the Python traceback)
  4  the model call failed: no API key (llm_not_configured), a key the
     provider rejected (llm_auth_failed), a model or endpoint it does not
     have (llm_model_not_found), a rate limit (llm_rate_limited), an
     endpoint that could not be reached (llm_unreachable), or another
     llm_* code; one "error:" line on stderr says what failed and what to
     check, --json prints the error and its code on stdout, and --debug
     (or OPENAI4S_DEBUG=1) adds the Python traceback

--json prints the full result, stop_reason included, for exit 0 and 3 alike.
With --auto the status still follows stop_reason alone; read
auto_mode.terminal for the review verdict.
"""


def _run_refusal(args, payload: dict) -> int:
    """Print a pre-run refusal in the same JSON/text contract as a run error."""

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"error: {payload['error']}", file=sys.stderr)
    return 2


#: `openai4s run` exit status when the model call itself failed. Its own
#: status so a wrapper can tell "fix the model configuration" from a refusal
#: (2), a run that ended without completing (3) and a bug (1).
RUN_LLM_FAILED_EXIT = 4


def _provider_error_detail(error) -> str:
    """The provider's own sentence about a failed call, bounded and redacted.

    A terminal is where the reader needs it ("The API key format is
    incorrect"), and a provider may echo part of a credential in it, so every
    credential-shaped word is replaced before it is printed.
    """
    from openai4s.observability import redact_text

    body = getattr(error, "body", None)
    if not isinstance(body, str) or not body.strip():
        return ""
    detail = body
    try:
        parsed = json.loads(body)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        inner = parsed.get("error")
        if isinstance(inner, dict):
            parsed = inner
        elif isinstance(inner, str):
            detail = inner
        if isinstance(parsed.get("message"), str):
            detail = parsed["message"]
    detail = " ".join(redact_text(detail).split())
    return detail[:300] + ("…" if len(detail) > 300 else "")


def _run_config_with_saved_model(cfg):
    """`run` calls the model that `openai4s init` and Settings → Models saved.

    Those live in the data dir's store, which the daemon and `doctor` read
    through `resolve_llm_config`. `run` read only the environment, so after
    `init` it called the provider's default model (or found no key) while
    `doctor --network` had verified the saved one. A store that does not exist
    or cannot be opened leaves the environment's answer, as before.
    """
    import dataclasses

    from openai4s.llm.resolve import resolve_llm_config

    if not Path(cfg.db_path).is_file():
        return cfg
    try:
        from openai4s.store import get_store

        store = get_store(cfg.db_path)
    except Exception:  # noqa: BLE001 - no readable settings, no override
        return cfg
    llm = resolve_llm_config(cfg.llm, store)
    return cfg if llm is cfg.llm else dataclasses.replace(cfg, llm=llm)


def _run_llm_failure(error, cfg) -> dict:
    """What failed in a model call and what to check, as `error` + `code`.

    Chosen from the exception's type and its `status` only, never by matching
    its prose: those are the fields the transport sets deliberately.
    """
    from openai4s.endpoint_identity import display_endpoint
    from openai4s.llm.models import (
        MissingCredentialError,
        TransportError,
        llm_failure_code,
    )

    llm = cfg.llm
    provider = str(getattr(llm, "provider", "") or "")
    model = str(getattr(llm, "model", "") or "") or "the provider's default"
    # Printed, so without the userinfo, query or path parameters a configured
    # URL can carry (`OPENAI4S_LLM_BASE_URL` is read as typed).
    base_url = display_endpoint(getattr(llm, "base_url", "")) or "its default endpoint"
    key_vars = f"OPENAI4S_{provider.upper()}_API_KEY (or OPENAI4S_LLM_API_KEY)"
    status = getattr(error, "status", None)
    code = llm_failure_code(error)
    if isinstance(error, MissingCredentialError):
        code = "llm_not_configured"
        message = (
            f"no API key is configured for provider {provider!r}. Run "
            "`openai4s init` (or add the model under Settings → Models), or "
            f"set {key_vars} in the shell or in a .env file (see "
            ".env.example), then run it again."
        )
    elif status in (401, 403):
        code = "llm_auth_failed"
        message = (
            f"the model provider rejected the API key for provider "
            f"{provider!r} (HTTP {status}). Check the key saved by `openai4s "
            f"init` (Settings → Models) or {key_vars}."
        )
    elif status == 404:
        code = "llm_model_not_found"
        message = (
            f"the model provider has no model {model!r} at {base_url} (HTTP "
            "404). Choose a model with `openai4s init --model <id>`, or check "
            "OPENAI4S_LLM_MODEL and OPENAI4S_LLM_BASE_URL."
        )
    elif code in ("llm_rate_limited", "llm_request_burst", "llm_upstream_overloaded"):
        message = (
            "the model provider is rate-limiting or overloaded"
            + (f" (HTTP {status})" if status else "")
            + ". Try again later; OPENAI4S_LLM_MAX_RETRIES and "
            "OPENAI4S_LLM_RETRY_BUDGET set how long one call keeps retrying."
        )
    elif code in ("llm_deadline_exceeded", "llm_stream_timeout"):
        message = (
            "the model call timed out. Try again, or raise "
            "OPENAI4S_LLM_TIMEOUT / OPENAI4S_LLM_TOTAL_TIMEOUT."
        )
    elif code is None and isinstance(error, TransportError) and status is None:
        # No HTTP status means the request never got an answer: a connect,
        # DNS or read failure by construction.
        code = "llm_unreachable"
        message = (
            f"could not reach the model provider at {base_url}. Check the "
            "network and OPENAI4S_LLM_BASE_URL."
        )
    else:
        code = code or "llm_error"
        message = (
            "the model call failed"
            + (f" (HTTP {status})" if status else "")
            + ". Check OPENAI4S_LLM_PROVIDER, OPENAI4S_LLM_MODEL and "
            "OPENAI4S_LLM_BASE_URL, or try again."
        )
    payload: dict = {"error": message, "code": code, "provider": provider}
    if status is not None:
        payload["status"] = status
    detail = _provider_error_detail(error)
    if detail:
        payload["detail"] = detail
    return payload


def _run_llm_failed(args, error, cfg, agent) -> int:
    """Report a failed model call in one paragraph and exit 4, no traceback."""

    if getattr(args, "debug", False) or os.environ.get("OPENAI4S_DEBUG", "").strip():
        import traceback

        traceback.print_exception(type(error), error, error.__traceback__)
    payload = _run_llm_failure(error, cfg)
    _record_run_answer(agent, args.task, error=payload)
    frame_id = getattr(agent, "frame_id", None)
    if frame_id:
        payload["frame_id"] = str(frame_id)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        line = f"error: {payload['error']}"
        if payload.get("detail"):
            line += f" The provider said: {payload['detail']}"
        print(line, file=sys.stderr)
    return RUN_LLM_FAILED_EXIT


def _run_kernel_failure_text(error, language: str = "en") -> str:
    """R1-RUN-16: one sentence for a run that kernel deaths ended.

    The Web turn's wording for the same limit (`kernel_turn_failure_text`):
    how many times in a row, how the process ended, and that the run stopped.
    Its "press Continue" is the Web's own button and has no CLI meaning.
    """

    from openai4s.server.cell_run import _kernel_exit_detail, _kernel_exit_detail_zh

    deaths = int(getattr(error, "consecutive_deaths", 0) or 0)
    code = getattr(error, "exit_code", None)
    if language == "zh":
        repeated = f"已连续退出 {deaths} 次，最后一次" if deaths > 1 else ""
        return (
            f"内核进程{repeated}在单元运行时退出"
            f"（{_kernel_exit_detail_zh(code)}），本次运行已停止。"
        )
    repeated = f" {deaths} times in a row, the last time" if deaths > 1 else ""
    return (
        f"the kernel process exited{repeated} while a cell was running "
        f"({_kernel_exit_detail(code)}), so this run stopped."
    )


def _run_kernel_failed(args, error, agent) -> int:
    """A run that kernel deaths ended: one line and exit 3, no traceback.

    The traceback is printed only with -v (or --debug).
    """

    from openai4s.cli.lang import cli_language
    from openai4s.server.cell_run import KERNEL_TURN_FAILURE_CODE

    if getattr(args, "verbose", False) or getattr(args, "debug", False):
        import traceback

        traceback.print_exception(type(error), error, error.__traceback__)
    payload = {
        "error": _run_kernel_failure_text(error),
        "code": KERNEL_TURN_FAILURE_CODE,
        "consecutive_deaths": int(getattr(error, "consecutive_deaths", 0) or 0),
        "exit_code": getattr(error, "exit_code", None),
    }
    _record_run_answer(agent, args.task, error=payload)
    frame_id = getattr(agent, "frame_id", None)
    if frame_id:
        payload["frame_id"] = str(frame_id)
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        language = cli_language()
        prefix = "错误：" if language == "zh" else "error: "
        print(prefix + _run_kernel_failure_text(error, language), file=sys.stderr)
    return RUN_NOT_COMPLETED_EXIT


#: How many directory entries `run` walks to list the files it wrote. Past
#: this the working directory is too large to diff cheaply (a home directory)
#: and the list is left out rather than paid for twice.
_RUN_FILES_SCAN_LIMIT = 50_000


def _run_files_snapshot(root: Path, skip: Path | None = None) -> dict | None:
    """Identity of each visible file under ``root``; None when it is too large.

    Hidden entries (``.git``, the run's own ``.openai4s/``) and the data
    directory are not the run's deliverables and are not walked.
    """

    out: dict = {}
    seen = 0
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            entries = list(os.scandir(directory))
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > _RUN_FILES_SCAN_LIMIT:
                return None
            if entry.name.startswith(".") or entry.name == "__pycache__":
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if skip is None or Path(entry.path).resolve() != skip:
                        pending.append(entry.path)
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
                st = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            out[entry.path] = (st.st_ino, st.st_size, st.st_mtime_ns)
    return out


def _run_files_written(root: Path, before, skip: Path | None = None):
    """Absolute paths the run created or changed under ``root``, or None."""

    if before is None:
        return None
    after = _run_files_snapshot(root, skip)
    if after is None:
        return None
    return sorted(path for path, state in after.items() if before.get(path) != state)


#: The run-scoped copies the runtime spills into the kernel's working
#: directory, by subdirectory of ``.openai4s/``: oversized tool results
#: (`agent/compaction.py`) and oversized cell output (`agent/runtime.py`).
_RUN_SPILL_NAMES = {
    "context": re.compile(r"[0-9a-f]{64}\.(json|txt)"),
    "observations": re.compile(r"obs-(stdout|stderr)-[0-9a-f]{16}\.txt"),
}


def _run_context_spill_cleanup(root: Path):
    """Return a callable that removes the run's spilled copies from ``root``.

    An oversized tool result or cell output is copied under ``.openai4s/`` in
    the kernel's working directory so a later cell of the same run can read
    it back (the data directory's archive and the recorded cell keep the
    bytes). For a CLI run that directory is wherever the user stood, and the
    copies stayed behind as an untracked hidden directory after the run. Only
    files this run added are removed, and a directory only when this run
    created it and it is empty: a project folder keeps its own ``.openai4s/``.
    """

    base = root / ".openai4s"
    existed = {base: base.exists()}
    before: dict[str, set[str]] = {}
    for sub in _RUN_SPILL_NAMES:
        existed[base / sub] = (base / sub).exists()
        try:
            before[sub] = set(os.listdir(base / sub)) if existed[base / sub] else set()
        except OSError:
            before[sub] = set()

    def cleanup() -> None:
        for sub, spilled in _RUN_SPILL_NAMES.items():
            directory = base / sub
            try:
                if directory.is_symlink() or not directory.is_dir():
                    continue
                names = os.listdir(directory)
            except OSError:
                continue
            for name in names:
                if name not in before[sub] and spilled.fullmatch(name):
                    try:
                        os.unlink(directory / name)
                    except OSError:
                        pass
        # Children first, then `.openai4s/` itself.
        for directory, was_there in reversed(list(existed.items())):
            if not was_there:
                try:
                    directory.rmdir()
                except OSError:
                    pass

    return cleanup


def _run_session(agent) -> tuple:
    """The Store and root frame a CLI run records its conversation in."""

    store = getattr(getattr(agent, "dispatcher", None), "store", None)
    frame_id = getattr(agent, "frame_id", None)
    if store is None or not frame_id or not hasattr(store, "add_message"):
        return None, None
    return store, str(frame_id)


def _record_run_task(agent, task: str) -> None:
    """Open the run's session the way the Web composer opens one.

    A CLI run left a root frame with no message and no title: the Web UI
    listed it as a blank "Untitled session" -- or hid it when the run wrote
    no file -- and its export and share page were empty. The task is the
    user message and, until something better names it, the title.
    """

    store, frame_id = _run_session(agent)
    if store is None:
        return
    try:
        frame = store.get_frame(frame_id) or {}
        if not (frame.get("name") or frame.get("task_summary")):
            store.update_frame(frame_id, task_summary=" ".join(task.split())[:80])
        store.add_message(
            root_frame_id=frame_id, role="user", content=task, frame_id=frame_id
        )
    except Exception:  # noqa: BLE001 - a record cannot stop the run
        pass


def _record_run_answer(agent, task: str, result=None, *, error=None) -> None:
    """Store how the run ended as the session's assistant message.

    The same words the Web turn stores: the rendered completion, the stop
    marker for a cancelled run, or the error a failed run printed.
    """

    store, frame_id = _run_session(agent)
    if store is None:
        return
    try:
        from openai4s.server.completions import (
            cancellation_marker,
            completion_message,
            response_language,
        )

        language = response_language(task)
        metadata = None
        result = result or {}
        stop_reason = result.get("stop_reason")
        if error is not None:
            content = f"error: {error['error']}"
            metadata = {"failure": {"code": str(error.get("code") or "run_failed")}}
        elif stop_reason == "submitted" and result.get("submitted_output"):
            content = completion_message(result["submitted_output"], language=language)
        elif stop_reason == "cancelled":
            content = cancellation_marker("user", language)
            metadata = {"cancelled": {"reason": "user"}}
        else:
            content = str(result.get("final_message") or "").strip() or (
                f"_The run ended without completing ({stop_reason})._"
            )
        store.add_message(
            root_frame_id=frame_id,
            role="assistant",
            content=content,
            frame_id=frame_id,
            metadata=metadata,
        )
    except Exception:  # noqa: BLE001 - the run's own result is already final
        pass


#: Where `run` keeps the traceback of a crash. `<data_dir>/logs/*.log*` is what
#: `openai4s diagnostics` collects -- as a structured record plus line counts
#: and a fingerprint, never the text -- and the file itself stays readable here.
_RUN_CRASH_LOG = "cli-run.log"
_RUN_CRASH_LOG_MAX_BYTES = 1_000_000


def _record_run_crash(
    cfg, error: BaseException, *, agent=None, task: str = ""
) -> Path | None:
    """Record a crashed run: in its session, and in the CLI run log.

    The session gets the same kind of failure message the other exits store;
    the log gets a structured record and the redacted traceback. Returns the
    log's path, or None when it could not be written.
    """

    import traceback

    _record_run_answer(
        agent,
        task,
        error={
            "error": f"the run stopped on an unexpected error ({type(error).__name__})",
            "code": "run_crashed",
        },
    )

    from openai4s.observability import redact_text
    from openai4s.server.errors import (
        DIAGNOSTIC_DETAIL,
        error_class,
        safe_type_name,
    )

    try:
        logs = Path(cfg.data_dir) / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / _RUN_CRASH_LOG
        if path.exists() and path.stat().st_size > _RUN_CRASH_LOG_MAX_BYTES:
            # One older generation; `cli-run.log.1` still matches the glob.
            path.replace(logs / f"{_RUN_CRASH_LOG}.1")
        # The shape `server.errors.record_diagnostic` emits, so the bundle
        # keeps the same fields for a CLI crash as for a daemon one.
        record = {
            "ts": round(time.time(), 3),
            "event": "unhandled_exception",
            "level": "error",
            "surface": "cli:run",
            "exception": safe_type_name(error),
            "detail": DIAGNOSTIC_DETAIL,
            "error_class": error_class(error),
        }
        trace = "".join(
            traceback.format_exception(type(error), error, error.__traceback__)
        )
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")
            # Line by line: `redact_text` scans space-separated words, and a
            # token at the end of a line would otherwise carry its newline.
            for line in trace.splitlines():
                handle.write(redact_text(line) + "\n")
        try:
            from openai4s.security.permissions import harden_file

            harden_file(path)
        except Exception:  # noqa: BLE001 - hardening is best-effort
            pass
        return path
    except Exception:  # noqa: BLE001 - reporting a crash must not mask it
        return None


def _run_interrupted(args, agent) -> int:
    """Report a run that Ctrl-C ended: one line (or the --json result), exit 3.

    It was a 39-line KeyboardInterrupt traceback and exit 130, while `--help`
    promised exit 3 and a `--json` result for a cancelled run.
    """

    result = agent.interrupted_result()
    _record_run_answer(agent, args.task, result)
    frame_id = getattr(agent, "frame_id", None)
    if frame_id:
        result["frame_id"] = str(frame_id)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        turns = result.get("turns") or 0
        session = f"session {frame_id}" if frame_id else "the session"
        print(
            f"interrupted: the run was cancelled after {turns} "
            f"turn{'' if turns == 1 else 's'}; {session} is recorded as "
            "cancelled.",
            file=sys.stderr,
        )
    return RUN_NOT_COMPLETED_EXIT


def cmd_run(args) -> int:
    from openai4s.agent import Agent
    from openai4s.agent.loop import (
        allowed_test_command_error,
        enable_auto_run_environment,
        review_cli_result,
    )
    from openai4s.host.code_evidence import EVIDENCE_REQUIRED_MODES
    from openai4s.kernel.errors import KernelWorkerExited
    from openai4s.kernel.readiness import EnvironmentReadinessError
    from openai4s.llm.models import LLMError

    if not str(getattr(args, "task", "") or "").strip():
        # A blank task is a usage error, refused before any config, store or
        # provider call: otherwise the model is paid to answer nothing, and
        # the run can even finalize with exit 0.
        return _run_refusal(
            args,
            {"error": "the task must not be empty or whitespace", "code": "empty_task"},
        )
    mode = getattr(args, "mode", None)
    allowed_tests = [
        str(item) for item in getattr(args, "allow_test_command", None) or []
    ]
    if allowed_tests:
        # Validated before anything else happens: the flag widens what a
        # headless run may execute, so a flag that cannot mean exactly one
        # command must not reach a rule.
        problem = None
        if mode not in EVIDENCE_REQUIRED_MODES:
            problem = (
                "--allow-test-command applies only with --mode reusable_pipeline "
                "or --mode codebase_change, whose completion cites test commands"
            )
        else:
            for command in allowed_tests:
                reason = allowed_test_command_error(command)
                if reason is not None:
                    problem = f"--allow-test-command {command!r}: {reason}"
                    break
        if problem is not None:
            return _run_refusal(
                args, {"error": problem, "code": "invalid_allow_test_command"}
            )

    auto_applied: dict[str, str] = {}
    if getattr(args, "auto", False):
        # Before get_config(), which reads these at construction.
        auto_applied = enable_auto_run_environment()
    cfg = _run_config_with_saved_model(get_config())
    agent_options: dict = {}
    if allowed_tests:
        agent_options["allowed_test_commands"] = tuple(allowed_tests)
    # Every run records its cells: the session's Notebook is where the code
    # behind a number is found later (it was in no file, no terminal and no
    # Notebook), and `--auto`'s post-run review judges what the run recorded.
    agent_options["record_cells"] = True
    # G-23: the default kernel environment a Web session gets (the managed
    # `python` generation when one exists), not the CLI's own virtualenv.
    from openai4s.agent.models import KernelEnvSpec
    from openai4s.kernel.environments import default_kernel_environment

    default_env = default_kernel_environment()
    if default_env is not None:
        agent_options["env"] = KernelEnvSpec(
            python=default_env.interpreter,
            env_root=str(default_env.root) if default_env.is_conda else None,
            env_name=default_env.name,
        )
    progress = None
    if not getattr(args, "quiet", False):
        # On stderr, so stdout stays the result. Without it a run printed
        # nothing until it ended, and a hung run, a rate-limit wait and a long
        # cell were indistinguishable.
        from openai4s.agent.runtime import RunProgress

        def _progress_line(line: str) -> None:
            # One write per line: the repeats come from another thread and
            # must not split a `-v` trace line in two.
            sys.stderr.write(line + "\n")
            sys.stderr.flush()

        progress = RunProgress(
            _progress_line,
            # `-v` already shows where each turn begins; it keeps only the
            # elapsed-time repeats for a phase that lasts.
            phases=not args.verbose,
        )
        agent_options["progress"] = progress
    # A cell's stdout as it arrives (CLI-29): under `-v` it is written to the
    # trace while the cell runs; either way Ctrl-C keeps what it printed.
    from openai4s.agent.runtime import LiveCellOutput

    def _live_cell_output(text: str) -> None:
        sys.stderr.write(text)
        sys.stderr.flush()

    agent_options["live_output"] = LiveCellOutput(
        _live_cell_output if args.verbose else None
    )
    agent = Agent(cfg=cfg, verbose=args.verbose, task_mode=mode, **agent_options)
    if mode in EVIDENCE_REQUIRED_MODES:
        # Before the first model call: an explicit code mode that can never
        # obtain its test receipt would otherwise spend every turn it has.
        # The Agent has already opened its turn frame and only `run` closes
        # it, so a refusal here closes it too -- or it stays `processing`.
        try:
            refusal = agent.code_mode_preflight_refusal()
        except KeyboardInterrupt:
            agent.close_unrun_frame("cancelled")
            raise
        except BaseException:
            agent.close_unrun_frame("failed")
            raise
        if refusal is not None:
            agent.close_unrun_frame("failed")
            return _run_refusal(
                args,
                {"error": refusal, "code": "code_mode_test_runner_unauthorized"},
            )
    _record_run_task(agent, args.task)
    # The Agent runs its kernel in the current directory; what the run writes
    # there is listed at the end, and its context spill is not left behind.
    workdir = Path.cwd()
    data_dir = Path(cfg.data_dir).expanduser().resolve()
    files_before = _run_files_snapshot(workdir, data_dir)
    remove_context_spill = _run_context_spill_cleanup(workdir)
    try:
        try:
            with _foreground_cell_interrupt(agent):
                result = agent.run(args.task)
        finally:
            if progress is not None:
                progress.close()
            remove_context_spill()
    except KeyboardInterrupt:
        return _run_interrupted(args, agent)
    except EnvironmentReadinessError as error:
        # A standard-profile refusal is raised only at the first Code Cell.
        # Keeping this adapter typed lets native tools and structured
        # finalization run with zero kernel while retaining the existing CLI
        # JSON/text failure contract for a scientific execution attempt.
        payload = {
            "error": str(error),
            "code": error.error_code,
            "standard_profile_readiness": error.readiness,
        }
        _record_run_answer(agent, args.task, error=payload)
        if args.json:
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        else:
            print(f"error: {payload['error']}", file=sys.stderr)
        return 2
    except LLMError as error:
        # The most common first failure -- no key, a wrong key, a model name
        # the provider does not have -- used to surface as an 89-line
        # traceback with the cause on its last line, and as nothing at all on
        # stdout under --json.
        return _run_llm_failed(args, error, cfg, agent)
    except KernelWorkerExited as error:
        # R1-RUN-16: kernel deaths end a run (three in a row, as on the
        # Web); that is a failed run, not a crash of this program.
        return _run_kernel_failed(args, error, agent)
    except Exception as error:
        # A crash still ends with its traceback (exit 1), but it used to exist
        # only in the terminal: the support bundle had no trace of it.
        where = _record_run_crash(cfg, error, agent=agent, task=args.task)
        if where is not None:
            print(
                f"error: the run crashed ({type(error).__name__}). The traceback "
                f"below is also saved in {where}; `openai4s diagnostics` "
                "includes a summary of it.",
                file=sys.stderr,
            )
        raise
    _record_run_answer(agent, args.task, result)
    if getattr(agent, "frame_id", None):
        # The session the run is stored as (`openai4s share create <id>`).
        result = {**result, "frame_id": str(agent.frame_id)}
    files_written = _run_files_written(workdir, files_before, data_dir)
    if files_written is not None:
        # Absolute paths: the run's internal artifact ids name nothing a
        # person can open, and no CLI command resolves them.
        result = {**result, "files_written": files_written}
    if getattr(args, "auto", False):
        # A machine-readable terminal is the point of --auto: CI needs to tell
        # "ran and was verified" from "ran and nobody checked".
        review = review_cli_result(
            args.task,
            result,
            cfg=cfg,
            store=getattr(getattr(agent, "dispatcher", None), "store", None),
            root_frame_id=getattr(agent, "frame_id", None),
        )
        result = dict(result)
        result["auto_mode"] = {
            "preset": "autonomous",
            "enabled_environment": auto_applied,
            **review,
        }
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("\n=== stop_reason:", result["stop_reason"], "===")
        if result.get("submitted_output"):
            # CLI-1: the answer, rendered as the session stores it, comes
            # first; a run ended on raw JSON. The JSON stays for `-v` (and
            # `--json` carries all of it).
            from openai4s.server.completions import (
                completion_message,
                response_language,
            )

            print(
                completion_message(
                    result["submitted_output"],
                    language=response_language(args.task),
                )
            )
            if args.verbose:
                print(
                    "submitted_output:",
                    json.dumps(
                        result["submitted_output"], ensure_ascii=False, indent=2
                    ),
                )
        final = result.get("final_message")
        submitted = result.get("submitted_output")
        output = submitted.get("output") if isinstance(submitted, dict) else None
        summaries = [
            str(block.get("summary") or "").strip()
            for block in (submitted, output)
            if isinstance(block, dict)
        ]
        # A structured completion's summary IS the final message; printing it
        # again under another label only made the answer look like two.
        if final and str(final).strip() not in summaries:
            print("final:", final)
        if result.get("files_written"):
            print("files written:")
            for path in result["files_written"]:
                print(f"  {path}")
        if result.get("frame_id"):
            print(f"session: {result['frame_id']} (open it in the Web UI)")
        auto = result.get("auto_mode")
        if auto:
            print(f"=== review: {auto['terminal']} — {auto['user_truth']} ===")
            for item in auto.get("findings") or []:
                print(
                    f"  - {item.get('severity')} {item.get('category')}: "
                    f"{str(item.get('claim_ref'))[:80]}"
                )
    # The result above is printed for every terminal; the status is the verdict.
    # A wrapper checking `$?` read max_turns and no_progress as success while
    # the Action Ledger recorded the same run as failed.
    if result.get("stop_reason") == "submitted":
        return 0
    return RUN_NOT_COMPLETED_EXIT


# --------------------------------------------------------------------------- #
#  init — guided first-run configuration without checkout-local files
# --------------------------------------------------------------------------- #


def _onboarding_service():
    from openai4s.llm import PROVIDERS
    from openai4s.onboarding import OnboardingService
    from openai4s.store import get_store

    cfg = get_config()
    cfg.ensure_dirs()
    store = get_store(cfg.db_path)
    return OnboardingService(cfg, store, PROVIDERS), store


def _prompt_search(say) -> tuple[str | None, str]:
    """Interactive init's one web-search decision; (None, "") keeps the setup."""

    # Doubao is not one of the backups: whenever an Agent Plan key is stored
    # (an Ark Agent Plan model key counts) it is tried before them, whatever is
    # picked here. Item 4 said "built-in keyless engines only" and the run then
    # said "Web search: Doubao, then builtin".
    print(say("init.search.title"))
    print(say("init.search.menu1"))
    print(say("init.search.menu2"))
    choices = {
        "1": "doubao",
        "2": "tavily",
        "3": "you",
        "4": "builtin",
        "5": "parallel",
    }
    # Asked again on anything else: `9` used to be read as "keep the current
    # setup", and the run ended "Configured ..." with no web-search line.
    while True:
        answer = input(say("init.search.choose"))
        answer = answer.strip()
        if not answer:
            return None, ""
        choice = choices.get(answer)
        if choice is not None:
            break
        print(say("init.search.again"))
    if choice in _INIT_KEYED_SEARCH:
        return choice, getpass.getpass(say(f"init.search.key.{choice}"))
    return choice, ""


def _prompt_value(label: str, default: str, say) -> str:
    suffix = say("init.prompt_default", default=default) if default else ""
    return input(say("init.prompt", label=label, default=suffix)).strip() or default


def _prompt_yes_no(question: str, say) -> bool:
    """y/yes, or n/no/Enter; anything else is asked again.

    `maybe` used to count as no, silently, and the run went on to store no key.
    """
    while True:
        answer = input(question).strip().lower()
        if answer in {"", "n", "no"}:
            return False
        if answer in {"y", "yes"}:
            return True
        print(say("init.answer_y_or_n"))


#: Each built-in provider id under the name the README and the workbench give
#: the same choice; what speaks it is `init.what.<id>` in the CLI's phrase
#: table (`cli/lang.py`). The wizard listed bare ids, so someone holding a
#: DeepSeek, vLLM or OpenRouter key had nothing to tell them that `chatgpt` is
#: the "OpenAI-compatible" protocol. A name is what a person types, so it is
#: the same in every language.
_INIT_PROVIDER_NAMES = {
    "ark": "Ark-compatible",
    "stepfun": "StepFun",
    "chatgpt": "OpenAI-compatible",
    "openai_responses": "OpenAI Responses",
    "claude": "Anthropic-compatible",
    "gemini": "Gemini-compatible",
    "ollama": "Ollama",
}
#: The vendor names people type for a protocol.
_INIT_PROVIDER_ALIASES = {
    "openai": "chatgpt",
    "anthropic": "claude",
    "google": "gemini",
    "step-plan": "stepfun",
}


#: The `--search` choices a key can be stored for.
_INIT_KEYED_SEARCH = ("doubao", "tavily", "you")


def _init_provider_id(value, providers) -> str | None:
    """The provider id a typed name selects, or None when it names none."""
    text = str(value or "").strip().lower()
    if text in providers:
        return text
    folded = re.sub(r"[\s_]+", "-", text)
    for provider, name in _INIT_PROVIDER_NAMES.items():
        if folded in (provider.replace("_", "-"), name.lower().replace(" ", "-")):
            return provider if provider in providers else None
    alias = _INIT_PROVIDER_ALIASES.get(folded)
    return alias if alias in providers else None


def _init_provider_lines(providers, say) -> list[str]:
    """One line per provider: its id, its UI name, and what speaks it."""
    lines = []
    for provider, name in _INIT_PROVIDER_NAMES.items():
        if provider in providers:
            what = say(f"init.what.{provider}")
            lines.append(
                say("init.provider_line", provider=provider, name=name, what=what)
            )
    lines.extend(
        f"  {provider}"
        for provider in sorted(providers)
        if provider not in _INIT_PROVIDER_NAMES
    )
    return lines


def cmd_init(args) -> int:
    from openai4s.cli.lang import phrases, service_refusal

    # One language for the whole run (CLI-35): `OPENAI4S_LANG`, else the
    # locale. Only the prose follows it; `--json` and the exit code do not.
    say = phrases()
    service, store = _onboarding_service()
    try:
        if args.provider:
            # `--provider OpenAI-compatible` is the same request as `chatgpt`.
            args.provider = (
                _init_provider_id(args.provider, service.providers) or args.provider
            )
        defaults = service.defaults(args.provider)
        if args.api_key_stdin and args.search_key_stdin:
            raise ValueError(say("init.one_key_per_run"))
        if args.search_key_stdin and args.search not in _INIT_KEYED_SEARCH:
            # Refused before anything is read or saved. The piped key used to
            # be read and dropped, and the run still ended "Configured ...",
            # exit 0, with no web-search line to show nothing had happened.
            raise ValueError(
                say(
                    "init.search_key_needs_engine",
                    engines="|".join(_INIT_KEYED_SEARCH),
                )
                + (
                    say("init.search_takes_no_key", choice=args.search)
                    if args.search
                    else ""
                )
            )
        interactive = (
            not args.non_interactive
            and not args.api_key_stdin
            and not args.search_key_stdin
            and sys.stdin.isatty()
        )
        if (
            not interactive
            and not args.non_interactive
            and not args.api_key_stdin
            and not args.search_key_stdin
        ):
            # `echo | openai4s init`, `docker exec` without -t, ssh without a
            # tty: the guided command asked nothing and saved the defaults as
            # if they had been chosen, without a word.
            print(say("init.not_a_terminal"), file=sys.stderr)
        provider = args.provider or defaults["provider"]
        model = args.model
        base_url = args.base_url
        api_key = None

        if interactive:
            known = ", ".join(sorted(service.providers))
            print(say("init.title"))
            print(say("init.providers"))
            for line in _init_provider_lines(service.providers, say):
                print(line)
            # Asked again until it names a provider this build has. A typo used
            # to be carried through every later question -- each showing the
            # *current* provider's defaults -- and refused only at the end,
            # with every answer discarded.
            while True:
                typed = _prompt_value(say("init.label.provider"), provider, say).lower()
                chosen = _init_provider_id(typed, service.providers)
                if chosen is not None:
                    break
                print(say("init.unknown_provider", typed=typed, known=known))
            if chosen != typed:
                print(say("init.using_provider", provider=chosen))
            provider = chosen
            defaults = service.defaults(provider)
            model = model or _prompt_value(
                say("init.label.model"), defaults["model"], say
            )
            base_url = base_url or _prompt_value(
                say("init.label.base_url"), defaults["base_url"], say
            )
            if not args.clear_api_key:
                if _prompt_yes_no(say("init.ask_api_key"), say):
                    api_key = getpass.getpass(say("init.api_key"))
        elif args.api_key_stdin:
            api_key = sys.stdin.readline().rstrip("\r\n")

        result = service.configure(
            provider=provider,
            model=model,
            base_url=base_url,
            api_key=api_key,
            clear_api_key=args.clear_api_key,
        )

        search_choice, search_key = args.search, ""
        if interactive and not search_choice:
            search_choice, search_key = _prompt_search(say)
        elif args.search_key_stdin:
            search_key = sys.stdin.readline().rstrip("\r\n")
        search = None
        if search_choice:
            from openai4s import search_settings

            search = search_settings.apply_setup_choice(
                store, search_choice, search_key
            )
    except EOFError:
        # Ctrl-D, or a pipe that ran dry, at a question that now repeats until
        # it is answered: end the wizard instead of looping or tracing back.
        print("\n" + say("error", message=say("init.input_ended")), file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        message = service_refusal(str(exc), say)
        print(say("error", message=message), file=sys.stderr)
        return 1
    finally:
        store.close()

    from openai4s.llm.resolve import keyless_endpoint

    # `complete` says the first-run setup was saved (the Web wizard's flag),
    # not that a model can be called: `"has_api_key": false, "complete": true`
    # read as ready to a script. A keyless local endpoint needs no key. The
    # flag is derived from the secret-free projection, never from the store.
    payload = result.as_dict()
    payload["needs_api_key"] = not payload["has_api_key"] and not keyless_endpoint(
        result.provider, result.model, result.base_url
    )
    if search is not None:
        payload["search"] = search
    if args.json:
        # OnboardingResult.as_dict() is an explicit secret-free projection:
        # has_api_key is a boolean and the credential value never reaches it,
        # which tests/test_onboarding.py asserts against a live secret.
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(say("init.configured", provider=result.provider, model=result.model))
        print(say("init.stored_in", data_dir=result.data_dir))
        if payload["needs_api_key"]:
            print(say("init.no_api_key"))
        if search is not None:
            backups = [e["id"] for e in search["engines"] if e["usable"]]
            lead = (
                say("init.web_search_doubao_first")
                if search["doubao_configured"]
                else ""
            )
            print(say("init.web_search", lead=lead, order=" → ".join(backups)))
        if not result.native_runtime_supported:
            print(say("init.no_native_windows"))
        # ./setup.sh leaves `openai4s` in .venv/bin, which is not on PATH in a
        # new terminal; ./start.sh is the launcher that works from a checkout.
        print(say("init.next"))
    return 0


# --------------------------------------------------------------------------- #
#  optional Jupyter adapter — stdlib KernelSpec operations, lazy wire import
# --------------------------------------------------------------------------- #


def cmd_jupyter_describe(args) -> int:
    from openai4s.adapters.jupyter import adapter_status

    status = adapter_status()
    if args.json:
        print(json.dumps(status, ensure_ascii=False, indent=2))
        return 0
    bridge = (
        "available"
        if status["bridge_available"]
        else "not installed (ipykernel is missing in this Python)"
    )
    # Said in the user's terms: "host RPC: unavailable" and "Jupyter wire
    # adapter -> hardened OpenAI4S JSON-line worker" described the plumbing.
    print(f"Jupyter bridge: {bridge}")
    print("  what it is : OpenAI4S's Python and R kernels, usable from Jupyter")
    print(
        "  sessions   : standalone; a Jupyter kernel does not see a workbench "
        "session's variables"
    )
    print(
        "  host.*     : not available (host.llm, host.delegate, "
        "host.submit_output, ...); plain Python and R code runs"
    )
    for kernel in status["kernels"]:
        print(f"  kernelspec : {kernel['name']} ({kernel['language']})")
    if not status["bridge_available"]:
        print(f"  install    : {_ipykernel_installer()} 'ipykernel>=7,<8'")
    return 0


def _print_kernelspec_writes(written: list[dict], action: str) -> None:
    for item in written:
        print(f"{action} {item['name']}: {item['kernel_json']}")
    from openai4s.adapters.jupyter import adapter_status

    # The specs' argv is `<this python> -m openai4s.adapters.jupyter.bridge`.
    # Without ipykernel in this interpreter they appear in JupyterLab and fail
    # the moment one is started, and "installed …" said nothing about it.
    if written and not adapter_status()["bridge_available"]:
        print(
            "warning: ipykernel is not installed in this Python, so these "
            "kernels will appear in Jupyter but fail to start. Install it "
            f"with: {_ipykernel_installer()} 'ipykernel>=7,<8'",
            file=sys.stderr,
        )


def _ipykernel_installer() -> str:
    """The install command for this interpreter; a uv-made .venv has no pip."""
    import importlib.util

    if importlib.util.find_spec("pip") is not None:
        return f"{sys.executable} -m pip install"
    return f"uv pip install --python {sys.executable}"


def cmd_jupyter_export(args) -> int:
    from openai4s.adapters.jupyter import write_kernelspecs
    from openai4s.adapters.jupyter.kernelspec import KernelSpecError

    try:
        written = write_kernelspecs(
            args.output,
            languages=args.language,
            replace=args.replace,
        )
    except (KernelSpecError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _print_kernelspec_writes(written, "exported")
    return 0


def cmd_jupyter_install(args) -> int:
    from openai4s.adapters.jupyter import install_kernelspecs
    from openai4s.adapters.jupyter.kernelspec import KernelSpecError

    try:
        written = install_kernelspecs(
            prefix=args.prefix,
            languages=args.language,
            replace=args.replace,
        )
    except (KernelSpecError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    _print_kernelspec_writes(written, "installed")
    return 0


# --------------------------------------------------------------------------- #
#  setup — create the four default conda environments from envs/*.yml
# --------------------------------------------------------------------------- #
# The four default envs, in the order we create them (python first: it's the
# default kernel env). Names must match the `name:` in each envs/<name>.yml.
_DEFAULT_ENVS = ["python", "phylo", "r", "struct"]

# H-53: specs nothing builds unless named (`--profile deep-learning`,
# `--only deep-learning`, `env apply deep-learning`); not part of `full`.
_OPTIONAL_ENVS = ["deep-learning"]

# Named setup profiles. The standard profile is the broad, everyday Python/R
# stack used by setup.sh; full preserves the historical four-env setup.
_ENV_PROFILES = {
    "standard": ["python", "r"],
    "full": list(_DEFAULT_ENVS),
    "deep-learning": list(_OPTIONAL_ENVS),
}

# Conda-family tools we know how to drive, fastest first.
_CONDA_TOOLS = ["micromamba", "mamba", "conda"]


def _envs_dir() -> Path:
    """The repo's ``envs/`` directory (sibling of the ``openai4s`` package)."""
    return Path(__file__).resolve().parents[2] / "envs"


def _find_conda_tool() -> str | None:
    """First available of micromamba / mamba / conda on PATH, or None."""
    for tool in _CONDA_TOOLS:
        if shutil.which(tool):
            return tool
    return None


def _existing_envs() -> dict[str, Path]:
    """Existing conda envs, mapped name → prefix.

    Prefers the daemon's own discovery (:mod:`openai4s.kernel.environments`,
    which honours ``OPENAI4S_ENV_ROOTS`` and the reference-daemon envs dir);
    falls back to ``conda env list`` parsing if that import isn't available.

    The prefix matters: we decide create-vs-update from *these* roots, so an
    update has to name the very prefix we found. Passing only the spec file
    would make the conda tool re-resolve the yml's ``name:`` inside its own
    root prefix, which is a different namespace — see :func:`_update_cmd`."""
    try:
        from openai4s.kernel.environments import discover_environments

        return {e.name: e.root for e in discover_environments(force=True) if e.is_conda}
    except Exception:  # noqa: BLE001 — fall back to CLI probing
        pass
    tool = _find_conda_tool()
    if not tool:
        return {}
    try:
        out = subprocess.run(
            [tool, "env", "list"], capture_output=True, text=True, timeout=30
        )
    except Exception:  # noqa: BLE001
        return {}
    envs: dict[str, Path] = {}
    for line in out.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # rows look like:  "python   *  /path/to/envs/python"
        fields = line.split()
        path = fields[-1]
        if os.sep not in path:
            continue
        prefix = Path(path)
        envs.setdefault(prefix.name, prefix)
        first = fields[0]
        if first and first != "*":
            envs.setdefault(first, prefix)
    return envs


def _create_cmd(tool: str, name: str, yml: Path) -> list[str]:
    """The env-creation argv for ``tool`` from spec file ``yml``.

    Solved from the spec's own channels only (G-17): see
    `openai4s.kernel.conda_argv` for why each tool spells that differently."""
    from openai4s.kernel.conda_argv import create_argv

    return create_argv(tool, yml, name=name)


def _update_cmd(tool: str, prefix: Path, yml: Path) -> list[str]:
    """Non-destructively update the env at ``prefix`` from ``yml``.

    ``-p`` is not optional. Without it, micromamba/mamba/conda resolve the
    yml's ``name:`` against *their own* root prefix — but we chose "update"
    because :func:`_existing_envs` found the env somewhere else (a second conda
    root, ``OPENAI4S_ENV_ROOTS``, …). conda would then happily build a brand-new
    env under its own root and report success while the env the agent actually
    runs in stays untouched; micromamba would abort with "Prefix does not exist".

    ``--prune`` is deliberately omitted so setup never removes packages the user
    installed after the initial environment creation.

    Like :func:`_create_cmd`, solved from the spec's own channels only (G-17).
    """
    from openai4s.kernel.conda_argv import update_argv

    return update_argv(tool, prefix, yml)


def _setup_managed(args, say) -> int:
    """`openai4s setup` without --in-place (G-19): `env apply` for a profile.

    Applied generations under <data dir>/environments are what discovery
    resolves first (they win a name collision with a conda env of the same
    name), so building them by default keeps the product's envs out of the
    user's own conda installation, where `python` and `r` are easily names
    the user already has.
    """
    if args.only:
        names = [args.only]
    elif getattr(args, "profile", None):
        names = list(_ENV_PROFILES[args.profile])
    else:
        names = list(_DEFAULT_ENVS)
    tool = _find_conda_tool()
    if not tool:
        print(say("setup.no_conda"), file=sys.stderr)
        print(say("setup.install_conda"), file=sys.stderr)
        return 1
    cfg = _prepared_config()
    if cfg is None:
        return 1
    dry_run = bool(args.dry_run)
    print(
        say(
            "setup.managed.using",
            tool=tool,
            root=Path(cfg.data_dir) / "environments",
            dry_run=say("setup.dry_run") if dry_run else "",
        )
    )
    code = cmd_env_apply(
        argparse.Namespace(
            names=names, repair=bool(getattr(args, "update", False)), dry_run=dry_run
        )
    )
    if not dry_run:
        print(say("setup.managed.done" if code == 0 else "setup.managed.failed"))
    print(say("setup.managed.in_place_hint"))
    return code


def cmd_setup(args) -> int:
    from openai4s.cli.lang import phrases

    say = phrases()  # CLI-35: one language for the whole run
    if not getattr(args, "in_place", False):
        return _setup_managed(args, say)
    tool = _find_conda_tool()
    if not tool:
        print(say("setup.no_conda"), file=sys.stderr)
        print(say("setup.install_conda"), file=sys.stderr)
        return 1

    envs_dir = _envs_dir()
    if not envs_dir.is_dir():
        print(say("setup.no_envs_dir", path=envs_dir), file=sys.stderr)
        return 1

    if args.only:
        if args.only not in _DEFAULT_ENVS + _OPTIONAL_ENVS:
            print(
                say(
                    "setup.unknown_env",
                    name=args.only,
                    choices=", ".join(_DEFAULT_ENVS + _OPTIONAL_ENVS),
                ),
                file=sys.stderr,
            )
            return 1
        wanted = [args.only]
    elif getattr(args, "profile", None):
        wanted = list(_ENV_PROFILES[args.profile])
    else:
        wanted = list(_DEFAULT_ENVS)

    existing = _existing_envs()
    update_existing = bool(getattr(args, "update", False))

    dry_run = say("setup.dry_run") if args.dry_run else ""
    print(say("setup.using", tool=tool, envs_dir=envs_dir, dry_run=dry_run))
    created = 0
    updated = 0
    skipped = 0
    failed = 0
    for name in wanted:
        yml = envs_dir / f"{name}.yml"
        if not yml.is_file():
            print(say("setup.spec_missing", name=name, yml=yml))
            failed += 1
            continue
        prefix = existing.get(name)
        if prefix is not None and not update_existing:
            # Named with its prefix: these are ordinary conda env names
            # (`python`, `r`), easily one the user already has for themselves.
            print(say("setup.exists", name=name, prefix=prefix))
            skipped += 1
            continue
        cmd = (
            _update_cmd(tool, prefix, yml)
            if prefix is not None
            else _create_cmd(tool, name, yml)
        )
        command = " ".join(cmd)
        if args.dry_run:
            if prefix is not None:
                print(say("setup.would_update", name=name, prefix=prefix, cmd=command))
            else:
                print(say("setup.would_create", name=name, tool=tool, cmd=command))
            continue
        updating = prefix is not None
        print(
            say(
                "setup.updating" if updating else "setup.creating",
                name=name,
                cmd=command,
            )
        )
        try:
            rc = subprocess.run(cmd).returncode
        except Exception as exc:  # noqa: BLE001
            print(say("setup.error", name=name, error=exc), file=sys.stderr)
            failed += 1
            continue
        if rc == 0:
            print(say("setup.updated" if updating else "setup.created", name=name))
            if updating:
                updated += 1
            else:
                created += 1
        else:
            print(say("setup.failed", name=name, rc=rc), file=sys.stderr)
            failed += 1

    if args.dry_run:
        return 0
    print(
        say(
            "setup.done",
            created=created,
            updated=updated,
            skipped=skipped,
            failed=failed,
        )
    )
    return 1 if failed else 0


# --------------------------------------------------------------------------
# environments as a transaction: plan / apply / rollback
# --------------------------------------------------------------------------


def _env_store(cfg, runner=None):
    from openai4s.kernel.env_generations import EnvironmentStore

    return EnvironmentStore(Path(cfg.data_dir) / "environments", runner=runner)


def _env_spec(name: str) -> Path:
    return _envs_dir() / f"{name}.yml"


def _env_verify(prefix: Path, *, name: str | None = None) -> tuple[str, list[str]]:
    """Prove the generation runs and satisfies standard before it is current.

    A build that exits 0 having produced nothing usable is the false success
    this step exists to catch, and it is the same rule the compute manager
    applies to a job that exits 0 having written no outputs. The check used to
    stop at "a file exists at that path"; it now *starts the interpreter*, in
    both languages, because a file is not an environment.  The standard Python
    and R generations additionally require every direct package in their
    shipped manifests; a runnable but partial prefix is not ready.
    """
    from openai4s.kernel.env_generations import (
        probe_interpreter,
        verify_standard_environment,
    )

    if name in ("python", "r"):
        return verify_standard_environment(prefix, name)
    return probe_interpreter(prefix)


def _unknown_env_names(names) -> str | None:
    """The `error:` line for names with no spec in envs/, else None.

    A name without ``envs/<name>.yml`` was two chained tracebacks ending in
    ``EnvironmentError_: cannot read the spec``, and never said which names
    there are.
    """
    unknown = [name for name in names if not _env_spec(name).is_file()]
    if not unknown:
        return None
    known = [
        name for name in _DEFAULT_ENVS + _OPTIONAL_ENVS if _env_spec(name).is_file()
    ]
    return (
        f"error: no environment named {', '.join(repr(n) for n in unknown)}; "
        f"choose from: {', '.join(known)} (the specs in {_envs_dir()})"
    )


def cmd_env_plan(args) -> int:
    from openai4s.kernel.env_generations import EnvironmentError_

    refusal = _unknown_env_names(args.names)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    cfg = _prepared_config()
    if cfg is None:
        return 1
    tool = _find_conda_tool() or "conda"
    store = _env_store(cfg)
    try:
        plans = [
            store.plan(
                name,
                _env_spec(name),
                tool=tool,
                force_replace=bool(getattr(args, "repair", False)),
            )
            for name in args.names
        ]
    except EnvironmentError_ as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps([p.public() for p in plans], indent=2, sort_keys=True))
    else:
        for plan in plans:
            print(f"  [{plan.name}] {plan.action}: {plan.reason}")
    return 0


def cmd_env_apply(args) -> int:
    from openai4s.kernel.env_generations import EnvironmentError_

    refusal = _unknown_env_names(args.names)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return 1
    cfg = _prepared_config()
    if cfg is None:
        return 1
    tool = _find_conda_tool()
    if not tool:
        print("error: no conda/mamba/micromamba found on PATH.", file=sys.stderr)
        return 1
    store = _env_store(cfg)
    failed = 0
    for name in args.names:
        spec = _env_spec(name)
        try:
            plan = store.plan(
                name,
                spec,
                tool=tool,
                force_replace=bool(getattr(args, "repair", False)),
            )
        except EnvironmentError_ as e:
            failed += 1
            print(f"  [{name}] FAILED: {e}", file=sys.stderr)
            continue
        if args.dry_run:
            if plan.changes:
                print(f"  [{name}] would {plan.action}: {plan.reason}")
            else:
                print(f"  [{name}] up to date ({plan.reason})")
            continue
        # A real (non-dry-run) no-op still goes through `store.apply`, not a
        # short-circuit here: its locked validation is what catches the pointer
        # or spec moving between plan and apply, which a bare "up to date" would
        # report success over.

        def build(prefix: Path, staged_spec: Path, _tool=tool):
            # The *staged* spec, never the live one: the manifest records the
            # hash taken under the apply lock, and building from a file that
            # can still be edited would make that hash describe something else.
            # Solved from that spec's channels only, so a `.condarc` naming
            # `defaults` cannot stop the build at conda's terms check (G-17).
            from openai4s.kernel.conda_argv import create_argv

            return create_argv(_tool, staged_spec, prefix=prefix, assume_yes=True)

        try:
            result = store.apply(
                plan,
                spec,
                tool=tool,
                build=build,
                verify=lambda prefix, _name=name: _env_verify(prefix, name=_name),
            )
        except EnvironmentError_ as e:
            failed += 1
            print(f"  [{name}] FAILED: {e}", file=sys.stderr)
            continue
        if result.ok and not plan.changes:
            print(f"  [{name}] up to date ({result.detail or 'no change'})")
        elif result.ok:
            print(f"  [{name}] now generation {result.generation.id}")
        else:
            failed += 1
            print(f"  [{name}] FAILED: {result.detail}", file=sys.stderr)
            # The exit status alone says nothing actionable; the package
            # manager's own last lines do (an unaccepted channel ToS, a solver
            # conflict, a network failure), and they were captured but dropped.
            for line in _stderr_tail_lines(result.stderr_tail):
                print(f"  [{name}]   {line}", file=sys.stderr)
            print(
                f"  [{name}] the current environment is unchanged "
                f"({result.previous or 'none'})",
                file=sys.stderr,
            )
    return 1 if failed else 0


def _stderr_tail_lines(tail: str, limit: int = 20) -> list[str]:
    """The last non-blank lines of a failed build's stderr, for the terminal."""
    lines = [line.rstrip() for line in str(tail or "").splitlines() if line.strip()]
    return lines[-limit:]


def cmd_env_list(args) -> int:
    cfg = _prepared_config()
    if cfg is None:
        return 1
    store = _env_store(cfg)
    names = args.names or store.environments()
    payload = {
        name: {
            "current": store.current_id(name),
            "generations": [g.public() for g in store.list(name)],
        }
        for name in names
    }
    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        for name, info in payload.items():
            print(f"  {name}: current={info['current'] or '-'}")
            for generation in info["generations"]:
                mark = "*" if generation["generation_id"] == info["current"] else " "
                print(
                    f"   {mark} {generation['generation_id']} "
                    f"{generation['state']} "
                    f"({generation['package_count']} packages)"
                )
    return 0


def cmd_env_rollback(args) -> int:
    from openai4s.kernel.env_generations import EnvironmentError_

    cfg = _prepared_config()
    if cfg is None:
        return 1
    store = _env_store(cfg)
    try:
        result = store.rollback(args.name, args.generation)
    except EnvironmentError_ as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"  [{args.name}] now generation {result.generation.id} (pointer moved)")
    return 0


def cmd_env_recover(args) -> int:
    cfg = _prepared_config()
    if cfg is None:
        return 1
    store = _env_store(cfg)
    names = args.names or store.environments()
    report = {name: store.recover(name) for name in names}
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 0
    for name, info in report.items():
        print(f"  {name}: current={info['current'] or '-'}")
        for item in info["abandoned"]:
            print(f"    abandoned {item['state']}: {item['path']}")
        if info.get("apply_in_progress"):
            print("    an apply is currently in progress (holding the lock)")
    return 0


def cmd_benchmark(args) -> int:
    """Run the versioned workflow benchmark against the real subsystems."""
    from openai4s.benchmark import load_workflows, run_acceptance_pack, run_all

    if getattr(args, "acceptance", False):
        report = run_acceptance_pack()
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            for item in report["field_paths"]:
                if not item["pass"]:
                    mark = "FAIL"
                elif item["claim"] == "capability":
                    mark = "CAPABILITY"
                else:
                    mark = "BASELINE"
                status = item["observed"].get("status", "unknown")
                print(f"  [{mark:10}] {item['id']} — {status}")
            for item in report["safety_actions"]:
                mark = "ok" if item["pass"] else "FAIL"
                decision = item["observed"].get("effective_decision", "unknown")
                print(f"  [{mark:10}] safety:{item['id']} — {decision}")
            summary = report["summary"]
            print(
                "\n"
                f"{summary['capability_passes']} current capability path(s), "
                f"{summary['baseline_observations_reproduced']} baseline gap/behavior "
                "observation(s) reproduced, "
                f"{summary['field_path_failures']} field failure(s), "
                f"{summary['safety_action_failures']} safety failure(s)"
            )
            print(
                "A BASELINE match reproduces current behavior; it does not claim "
                "that an incomplete capability works."
            )
        return 0 if report["pass"] else 1

    if args.list:
        for workflow in load_workflows():
            print(f"  {workflow.id} v{workflow.version} — {workflow.title}")
            for case in workflow.cases:
                print(f"    {case.id} [{case.outcome}] {case.title}")
        return 0
    report = run_all()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in report["results"]:
            mark = "skip" if item["skipped"] else ("ok  " if item["passed"] else "FAIL")
            line = f"  [{mark}] {item['case_id']} ({item['expected_outcome']})"
            if item["detail"]:
                line += f" — {item['detail']}"
            print(line)
        print(
            f"\n{report['passed']} passed, {report['failed']} failed, "
            f"{report['skipped']} skipped "
            f"across {report['workflows']} workflow(s)"
        )
    # Zero workflows is a failure, not a pass. An installed wheel that did not
    # ship the manifests would otherwise report "0 failed" and exit 0 — a
    # silent green on the suite that is supposed to decide whether a release is
    # good. There is always at least one workflow in a correct install.
    if report["workflows"] == 0:
        print(
            "error: no benchmark workflows were found; the manifests are "
            "missing from this installation",
            file=sys.stderr,
        )
        return 1
    return 1 if report["failed"] else 0


def _daemon_token(cfg) -> str | None:
    """The credential this CLI presents, or None when there is none to find.

    Two sources, in this order. `OPENAI4S_TOKEN` exists because the token file
    is owner-only: a daemon running under another account (a systemd unit, say)
    writes a file this user cannot read, and without an override the CLI would
    be unusable without changing permissions or switching user.

    Never a query parameter. A URL carrying a credential is logged by proxies
    and kept in history, and the daemon refuses query tokens on mutations for
    that reason.
    """
    override = (os.environ.get("OPENAI4S_TOKEN") or "").strip()
    if override:
        return override
    from openai4s.server import local_auth

    return local_auth.read_token(cfg.data_dir)


def _daemon_credential_hint(cfg) -> str:
    """Why the CLI has no token, phrased so the reader can act on it."""
    from openai4s.server import local_auth

    path = local_auth.token_path(cfg.data_dir)
    if path.exists():
        return (
            f"error: cannot read the daemon's access token at {path} "
            "(it is owner-only). The token lives in that file on the host the "
            "daemon runs on; in single-user mode, `openai4s url` run as the "
            "daemon's user prints a sign-in link that includes it. Run this "
            "as that user, or set OPENAI4S_TOKEN to the contents of that file."
        )
    return (
        f"error: no daemon access token at {path}. Start the daemon with "
        "`openai4s serve`, or set OPENAI4S_TOKEN if it runs elsewhere."
    )


def _daemon_request(cfg, method: str, path: str, body: dict | None = None):
    """Call the running daemon's REST API; returns (status, parsed_json).

    `path` is relative to the API root -- "/shares", not "/api/shares". Every
    `openai4s share` subcommand passed the latter, and the daemon serves the
    API only under `/api/v1`, so all nine requests answered with the daemon's
    own "the API is versioned" 404 -- nine and not eight because `share create
    latest` resolves the session with a `GET /frames` of its own before it
    posts. The whole feature had never reached a route, including the
    `openai4s share import <url>` line the generated share page tells a
    recipient to run.

    The version is joined from `contract.API_ROOT`, the constant the gateway
    routes on, so the two cannot drift.
    """
    from openai4s.server import contract

    if path.startswith("/api/"):
        # A caller supplying its own prefix is the bug this signature exists to
        # prevent, and papering over it would be wrong: a merely-wrong path
        # produces a 404 that nobody reads as a defect.
        raise ValueError(
            f"path must be relative to the API root, not {path!r} "
            f"(it is joined with {contract.API_ROOT})"
        )
    base = _url(cfg, with_token=False, endpoint=_live_endpoint(cfg))
    url = base.rstrip("/") + contract.API_ROOT + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    # The gate is required by default now, so every daemon-backed subcommand
    # has to present a credential. Sent as a header rather than `?token=`,
    # which the daemon refuses on mutations anyway.
    from openai4s.server import local_auth

    token = _daemon_token(cfg)
    if token:
        req.add_header(local_auth.TOKEN_HEADER, token)
    # The daemon's CSRF guard passes non-browser clients (no Origin header).
    try:
        with _open_daemon(req, timeout=300) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as error:
        raw = error.read().decode("utf-8", "replace")
        if error.code == 401 and not token:
            # A bare 401 tells the reader nothing they can act on. Say which
            # file could not be read and what to do instead.
            print(_daemon_credential_hint(cfg), file=sys.stderr)
        try:
            return error.code, json.loads(raw)
        except ValueError:
            return error.code, {"error": raw}


def _require_daemon(cfg) -> bool:
    pid = _read_pid(cfg)
    if not pid or not _daemon_alive(cfg, pid):
        print(
            "error: daemon is not running — start it with `openai4s serve`",
            file=sys.stderr,
        )
        return False
    return True


def _parse_duration(text: str) -> int:
    """Parse '30m' / '24h' / '7d' / '3600' into seconds. Raises SystemExit on error."""

    text = str(text).strip().lower()
    units = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
    try:
        if text and text[-1] in units:
            return int(float(text[:-1]) * units[text[-1]])
        return int(text)
    except (ValueError, IndexError):
        print(
            f"error: invalid duration {text!r} (use e.g. 30m, 24h, 7d)", file=sys.stderr
        )
        raise SystemExit(2) from None


#: From "no relay" to a share link: the Share dialog's three steps, for the
#: terminal.
_SHARE_SETUP_STEPS = """\
Sharing publishes a read-only snapshot through a relay server you run, and no
relay is configured yet. To set it up:
  1. Set OPENAI4S_SHARE_RELAY_URL and OPENAI4S_SHARE_AUTH_TOKEN (and
     OPENAI4S_SHARE_BASE_DOMAIN) in the daemon's environment or its .env file.
     The relay itself runs on a public host with `openai4s relay serve`.
  2. Restart the daemon (`openai4s stop`, then `openai4s serve`).
  3. Run `openai4s share enable`.
Full steps: docs/webshare.md"""

#: The daemon's `share/status` names missing settings by field; a person sets
#: the variable.
_SHARE_SETTING_VARS = {
    "relay_url": "OPENAI4S_SHARE_RELAY_URL",
    "auth_token": "OPENAI4S_SHARE_AUTH_TOKEN",
}


def _share_status_text(rec: dict) -> str:
    """`share status` / `enable` / `disable` in words, with the next step.

    They printed the daemon's JSON (`{"state": "disabled", "configured":
    false}`) whatever the outcome; `--json` still does.
    """

    state = str(rec.get("state") or "")
    if state == "disabled":
        if rec.get("configured"):
            return "Sharing is off. Turn it on with `openai4s share enable`."
        return "Sharing is off.\n" + _SHARE_SETUP_STEPS
    if state == "unconfigured":
        missing = ", ".join(
            _SHARE_SETTING_VARS.get(str(name), str(name))
            for name in rec.get("missing") or []
        )
        return (
            f"Sharing is on, but no relay is configured (missing: {missing}).\n"
            + _SHARE_SETUP_STEPS
        )
    if state == "connected":
        return "Sharing is on and connected to the relay."
    if state == "connecting":
        return "Sharing is on; connecting to the relay."
    return f"Sharing state: {state or 'unknown'}"


def _share_session_title(item: dict) -> str:
    """A share's or a session's name, as the Web UI would show it."""

    session = item.get("session") if isinstance(item.get("session"), dict) else {}
    return str(
        item.get("title")
        or session.get("name")
        or session.get("task_summary")
        or item.get("name")
        or item.get("task_summary")
        or "untitled session"
    )


def _share_counts_text(item: dict) -> str:
    counts = item.get("counts") or {}
    return ", ".join(
        f"{int(counts.get(key) or 0)} {key}"
        for key in ("messages", "cells", "artifacts")
    )


def _share_expiry_text(expires_at) -> str:
    """`expires 2026-11-27 14:03` (local time) or `never expires`."""

    try:
        stamp = float(expires_at) / 1000.0  # the daemon stores epoch ms
    except (TypeError, ValueError):
        return "never expires"
    if stamp <= 0:
        return "never expires"
    return "expires " + time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp))


def _share_published_text(rec: dict, session: dict | None) -> str:
    """`shared "<title>" (f-…, N messages, …) → <url>, expires <when>`.

    The daemon's share record names no session, so a create describes the
    session the CLI resolved; an update names the share instead.
    """

    counts = _share_counts_text(rec)
    tail = f"→ {rec.get('url')}, {_share_expiry_text(rec.get('expires_at'))}"
    if session is None:
        return f"updated share {rec.get('share_id')} ({counts}) {tail}"
    title = rec.get("title") or _share_session_title(session)
    return f'shared "{title}" ({session.get("id")}, {counts}) {tail}'


def cmd_share(args) -> int:
    cfg = get_config()
    action = args.share_action
    if action in (
        "create",
        "update",
        "list",
        "revoke",
        "enable",
        "disable",
        "status",
        "import",
    ):
        if not _require_daemon(cfg):
            return 1
    shared_session: dict | None = None  # what a create published, for its echo
    try:
        if action == "create":
            root = args.session
            if root == "latest":
                _, frames = _daemon_request(cfg, "GET", "/frames")
                items = frames.get("frames") if isinstance(frames, dict) else frames
                if not items:
                    print("error: no sessions found", file=sys.stderr)
                    return 2
                root = items[0].get("frame_id") or items[0].get("id")
                shared_session = items[0]
                # A public link to whichever session happens to be newest:
                # say which one, and on a terminal ask first.
                latest = (
                    f'{root} "{_share_session_title(items[0])}" '
                    f"({int(items[0].get('message_count') or 0)} messages)"
                )
                if not (args.yes or args.json) and sys.stdin.isatty():
                    print(
                        f"Publish the latest session, {latest}, as a read-only "
                        "link? [y/N] ",
                        end="",
                        file=sys.stderr,
                        flush=True,
                    )
                    if sys.stdin.readline().strip().lower() not in ("y", "yes"):
                        print("nothing was shared", file=sys.stderr)
                        return 1
            body: dict = {}
            if args.title:
                body["title"] = args.title
            if args.expires:
                body["expires_in"] = _parse_duration(args.expires)
            status, rec = _daemon_request(cfg, "POST", f"/frames/{root}/shares", body)
            if shared_session is None and status < 400 and not args.json:
                _, frame = _daemon_request(cfg, "GET", f"/frames/{root}")
                shared_session = frame if isinstance(frame, dict) else {}
            shared_session = {"id": root, **(shared_session or {})}
        elif action == "update":
            ubody: dict = {}
            if getattr(args, "no_expiry", False):
                ubody["expires_in"] = 0
            elif args.expires:
                ubody["expires_in"] = _parse_duration(args.expires)
            status, rec = _daemon_request(
                cfg, "PUT", f"/shares/{args.share_id}", ubody or None
            )
        elif action == "list":
            status, rec = _daemon_request(cfg, "GET", "/shares")
        elif action == "revoke":
            status, rec = _daemon_request(cfg, "DELETE", f"/shares/{args.share_id}")
        elif action == "enable":
            status, rec = _daemon_request(
                cfg, "PUT", "/share/settings", {"enabled": True}
            )
        elif action == "disable":
            status, rec = _daemon_request(
                cfg, "PUT", "/share/settings", {"enabled": False}
            )
        elif action == "status":
            status, rec = _daemon_request(cfg, "GET", "/share/status")
        elif action == "import":
            status, rec = _daemon_request(
                cfg, "POST", "/sessions/import-url", {"url": args.url}
            )
        else:  # pragma: no cover
            print("error: unknown share action", file=sys.stderr)
            return 2
    except urllib.error.URLError as error:
        print(f"error: could not reach daemon: {error}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(rec, ensure_ascii=False, indent=2))
    elif status >= 400:
        detail = rec.get("error") if isinstance(rec, dict) else rec
        if not detail:
            # Never the dict's repr.
            code = rec.get("code") if isinstance(rec, dict) else None
            detail = f"HTTP {status}" + (f" ({code})" if code else "")
        print(f"error: {detail}", file=sys.stderr)
        if isinstance(rec, dict) and rec.get("code") == "sharing_unconfigured":
            print(_SHARE_SETUP_STEPS, file=sys.stderr)
    elif action == "create" or action == "update":
        # Publishing is an outward action: say what went out, not only where.
        print(_share_published_text(rec, shared_session))
        counts = rec.get("counts") or {}
        if not any(int(counts.get(k) or 0) for k in ("messages", "cells", "artifacts")):
            print(
                "warning: this session has no messages, cells or artifacts to "
                "show, so the shared page is empty",
                file=sys.stderr,
            )
        _warn_share_tunnel_down(cfg)
    elif action == "list":
        for item in rec.get("shares", []):
            # Which session went out, next to the share's own title.
            print(
                f"{item['share_id']}\t{item['status']}\t"
                f"{item.get('root_frame_id') or '(unknown session)'}\t"
                f"{item.get('title') or '(no title)'}\t{_share_counts_text(item)}\t"
                f"{_share_expiry_text(item.get('expires_at'))}\t{item.get('url', '')}"
            )
        if not rec.get("shares"):
            # Nothing at all read as "the command did not run".
            print("no shares")
        else:
            _warn_share_tunnel_down(cfg)
    elif action == "import":
        rid = rec.get("root_frame_id")
        print(
            f"imported session {rid} (view-only). Open the web UI and use "
            "“Restart fresh” to continue."
        )
    elif action in ("status", "enable", "disable"):
        print(_share_status_text(rec))
    elif action == "revoke":
        print(
            # `already` is also the answer for an id that never existed.
            f"share {args.share_id} was not active (nothing to revoke)"
            if rec.get("already")
            else f"revoked share {args.share_id}; its link no longer works"
        )
    else:
        print(json.dumps(rec, ensure_ascii=False))
    return 0 if status < 400 else 2


def _warn_share_tunnel_down(cfg) -> None:
    """TEAM-16: a `ready` share whose relay tunnel is down does not open."""

    try:
        _status, tunnel = _daemon_request(cfg, "GET", "/share/status")
    except (urllib.error.URLError, OSError, ValueError):
        return
    if not isinstance(tunnel, dict) or tunnel.get("state") != "connecting":
        return
    detail = str(tunnel.get("last_error") or "").strip()
    print(
        "warning: the relay tunnel is not connected, so share links do not open "
        "until it connects" + (f" (last error: {detail})" if detail else ""),
        file=sys.stderr,
    )


def cmd_relay_serve(args) -> int:
    from openai4s.share.relay import RelayConfig, serve_relay

    base_domain = args.base_domain or os.environ.get("OPENAI4S_RELAY_BASE_DOMAIN", "")
    if not base_domain:
        print(
            "error: --base-domain (or OPENAI4S_RELAY_BASE_DOMAIN) is required",
            file=sys.stderr,
        )
        return 1
    listen = args.listen or os.environ.get("OPENAI4S_RELAY_LISTEN", "127.0.0.1:8770")
    host, _, port_s = listen.rpartition(":")
    host = host or "127.0.0.1"
    try:
        port = int(port_s)
    except ValueError:
        print(f"error: invalid --listen {listen!r}", file=sys.stderr)
        return 1
    tokens_file = args.tokens_file or os.environ.get("OPENAI4S_RELAY_TOKENS_FILE")
    single = os.environ.get("OPENAI4S_RELAY_AUTH_TOKEN")
    tokens = {"env": single} if single else None
    if not tokens_file and not tokens:
        print(
            "error: provide --tokens-file or OPENAI4S_RELAY_AUTH_TOKEN", file=sys.stderr
        )
        return 1
    trust_proxy = args.trust_proxy or os.environ.get(
        "OPENAI4S_RELAY_TRUST_PROXY", ""
    ) in ("1", "true", "yes")
    config = RelayConfig(
        base_domain=base_domain,
        tunnel_host=args.tunnel_host,
        tokens=tokens,
        tokens_file=tokens_file,
        trust_proxy=trust_proxy,
    )
    print(f"openai4s relay listening on {host}:{port} for *.{base_domain}")
    print("front this with TLS (Caddy/nginx) — see docs/webshare.md")
    try:
        serve_relay(host=host, port=port, config=config, block=True)
    except KeyboardInterrupt:
        pass
    return 0


def cmd_relay_gen_token(args) -> int:
    import secrets as _secrets

    print(f"openai4s_pub_{_secrets.token_urlsafe(32)}")
    return 0


def _cluster_command_refusal(command: list[str]) -> str | None:
    """Why ``command`` cannot be what the user meant, or None.

    `cluster submit "echo hi"` is the natural way to type a command, and it
    asks for a program named `echo hi`: the job was accepted, FAILED, and
    showed the same `echo hi` as a job that ran. One argument with a space in
    it that is not an existing path is refused with the form that works.
    """

    if len(command) != 1 or not any(ch.isspace() for ch in command[0]):
        return None
    if os.path.exists(command[0]):
        return None
    return (
        f"{command[0]!r} is one argument, which names a program called "
        "exactly that. Give the command as separate arguments, without the "
        f"quotes: openai4s cluster submit {command[0].strip()}"
    )


def cmd_cluster(args) -> int:
    """`openai4s cluster …` — batch jobs, through the daemon.

    Through the daemon rather than the store directly, unlike `user`: a
    submission has to reach the reconciler that will act on it, and a second
    process writing workload rows behind the daemon's back is how two
    reconcilers end up disagreeing about one job.
    """
    cfg = get_config()
    action = args.cluster_action
    if action == "submit":
        refusal = _cluster_command_refusal(list(args.command))
        if refusal is not None:
            if getattr(args, "json", False):
                print(json.dumps({"error": refusal, "code": "command_is_one_string"}))
            else:
                print(f"error: {refusal}", file=sys.stderr)
            return 2
    if not _require_daemon(cfg):
        return 1
    try:
        if action == "submit":
            body = {
                "command": list(args.command),
                "profile": args.profile,
            }
            if args.backend:
                body["backend"] = args.backend
            if args.workdir:
                body["workdir"] = args.workdir
            status, rec = _daemon_request(cfg, "POST", "/orchestration/jobs", body)
        elif action == "list":
            status, rec = _daemon_request(cfg, "GET", "/orchestration/jobs")
        elif action == "cancel":
            status, rec = _daemon_request(
                cfg, "POST", f"/orchestration/jobs/{args.job_id}/cancel", {}
            )
        elif action == "logs":
            status, rec = _daemon_request(
                cfg, "GET", f"/orchestration/jobs/{args.job_id}/logs"
            )
        elif action == "profiles":
            status, rec = _daemon_request(cfg, "GET", "/orchestration/profiles")
        else:  # pragma: no cover - argparse enforces choices
            return 2
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if getattr(args, "json", False):
        print(json.dumps(rec, indent=2))
    elif int(status) >= 400:
        # A refusal is not a result. Rendered through the branches below, a
        # refused submit printed "submitted None (None)" and a 401 on `list`
        # printed "no jobs", with the daemon's own explanation nowhere.
        detail = rec.get("error") if isinstance(rec, dict) else None
        if isinstance(rec, dict) and rec.get("code") == "already_final":
            # The body has no `error`, so this printed the dict's repr.
            detail = f"job {args.job_id} already finished ({rec.get('phase')})"
        elif not detail and isinstance(rec, dict):
            detail = f"HTTP {status}" + (f" ({rec['code']})" if rec.get("code") else "")
        print(f"error: {detail or rec or f'HTTP {status}'}", file=sys.stderr)
    elif action == "cancel":
        print(f"cancel requested for {rec.get('id')} ({rec.get('reason')})")
    elif action == "list":
        import shlex

        jobs = (rec or {}).get("jobs") or []
        for job in jobs:
            # Quoted as a shell would need it: `['echo hi']` and
            # `['echo', 'hi']` printed the same `echo hi`, and only one ran.
            why = [str(job["reason"])] if job.get("reason") else []
            if job.get("exit_code") not in (None, 0):
                why.append(f"exit {job['exit_code']}")
            print(
                f"{job['id']}  {job['phase']:<10} {job['profile']:<16} "
                f"{shlex.join(job['command'])[:48]}"
                + (f"  ({', '.join(why)})" if why else "")
            )
        if not jobs:
            print("no jobs")
    elif action == "submit":
        print(f"submitted {rec.get('id')} ({rec.get('phase')})")
    elif action == "logs":
        if rec.get("stdout"):
            print(rec["stdout"], end="")
        if rec.get("stderr"):
            print(rec["stderr"], end="", file=sys.stderr)
        if not (rec.get("stdout") or rec.get("stderr")):
            print("(no output)", file=sys.stderr)
    elif action == "profiles":
        for profile in (rec or {}).get("profiles") or []:
            print(
                f"{profile['name']:<20} cpus={profile['cpus']} "
                f"gpus={profile['gpus']} walltime={profile['walltime_s']}s"
            )
        if not (rec or {}).get("configured"):
            # Where the file goes, and what works until it exists: the bare
            # "not configured" left both to a search of the docs.
            print(
                "(no cluster.toml configured; local backend only, with the "
                "default 'cpu-interactive' profile. To add a cluster, describe "
                f"it in {Path(cfg.data_dir) / 'cluster.toml'} -- see "
                "docs/team-server.md -- and restart the daemon.)"
            )
    else:
        print(json.dumps(rec))
    return 0 if 200 <= int(status) < 300 else 2


def _team_store():
    """Direct-store access for offline account management on the server
    (the same template as _onboarding_service: no daemon required)."""
    from openai4s.store import get_store

    cfg = get_config()
    cfg.ensure_dirs()
    return get_store(cfg.db_path)


def _read_new_password(args) -> tuple[str, str | None]:
    """(password, generated) per M1-3: --password-stdin reads one line from
    stdin; otherwise a random password is generated and returned for a
    single print. The password never appears in argv or logs."""
    import secrets as _secrets

    if getattr(args, "password_stdin", False):
        # `\r\n` as well as `\n`: a CRLF pipe (a Windows-authored secrets
        # file, a CI runner, `printf 'pw\r\n'`) otherwise stores the hash of
        # `pw\r`, and the account is then permanently unloginnable with the
        # password that was supplied -- behind a login error that is
        # deliberately indistinguishable from a wrong one, so nothing points
        # at the cause. Docker's own `--password-stdin` trims `\r` for the
        # same reason.
        pw = sys.stdin.readline().rstrip("\r\n")
        if not pw:
            raise ValueError("empty password on stdin")
        from openai4s.storage.team import check_new_password

        # A lab server's account: `echo 1 | ... --password-stdin` was
        # accepted (CLI-16).
        return check_new_password(pw), None
    generated = _secrets.token_urlsafe(12)
    return generated, generated


def _team_mode_next_step(cfg) -> tuple[bool, str]:
    """(team mode is on, the line that says what happens next).

    Accounts do nothing until the daemon runs in team mode, and `user add`
    used to end on "created ..." with no word about that: the operator made
    an account, opened the browser, and still met the token page (CLI-16).
    The live daemon's own record decides when one is running; otherwise
    this shell's OPENAI4S_TEAM_MODE.
    """
    url = _sign_in_url(cfg, team_mode=True)
    if _live_team_mode(cfg):
        return True, f"sign in at {url}"
    return False, (
        "note: team mode is off, so accounts cannot sign in yet. Start the "
        "daemon with OPENAI4S_TEAM_MODE=1 (restart `openai4s serve` if it is "
        f"running), then sign in at {url}"
    )


def cmd_user(args) -> int:
    action = args.user_action
    store = _team_store()
    try:
        if action == "add":
            try:
                password, generated = _read_new_password(args)
            except ValueError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
            user = store.team.create_user(
                username=args.username,
                password=password,
                role=args.role,
                display_name=args.display_name,
            )
            store.team.audit(
                actor="cli", action="user_add", user_id=user["id"], target=args.username
            )
            print(f"created {user['role']} {user['username']} ({user['id']})")
            if generated is not None:
                # printed exactly once, never stored or logged
                print(f"initial password: {generated}")
            team_on, next_step = _team_mode_next_step(get_config())
            print(next_step, file=sys.stdout if team_on else sys.stderr)
        elif action == "list":
            users = store.team.list_users()
            if getattr(args, "json", False):
                print(json.dumps(users, indent=2))
            else:
                # A header, and the display name: it was set with
                # --display-name and then visible only under --json (TEAM-7).
                # Last, because it is free text and may be wide.
                width = max([len("USERNAME")] + [len(u["username"]) for u in users])
                if users:
                    print(
                        f"{'USERNAME':<{width}}  {'ROLE':<6}  {'STATE':<8}  "
                        f"{'ID':<17}  DISPLAY NAME"
                    )
                for u in users:
                    state = "disabled" if u["disabled"] else "active"
                    row = (
                        f"{u['username']:<{width}}  {u['role']:<6}  {state:<8}  "
                        f"{u['id']:<17}  {u['display_name'] or ''}"
                    )
                    print(row.rstrip())
                if not users:
                    print(
                        "no users; create one with: openai4s user add <name> --role admin"
                    )
                team_on, next_step = _team_mode_next_step(get_config())
                if not team_on:
                    print(next_step, file=sys.stderr)
        elif action == "disable":
            user = store.team.get_user_by_username(args.username)
            if user is None:
                print(f"error: no such user {args.username!r}", file=sys.stderr)
                return 2
            # A mistyped name signs somebody out everywhere and deletes their
            # personal LLM keys, so a person at a terminal is asked first. A
            # script (no TTY) and `--yes` are not.
            if not getattr(args, "yes", False) and sys.stdin.isatty():
                answer = input(
                    f"Disable {user['username']} ({user['role']})? This signs "
                    "them out everywhere and deletes their personal LLM "
                    "key(s). [y/N] "
                )
                if answer.strip().lower() not in ("y", "yes"):
                    print("aborted; nothing changed")
                    return 1
            # Raises LastAdminError (a ValueError, reported below) rather
            # than leave the instance with nobody who can manage it.
            store.team.set_disabled(user["id"], True)
            # What the HTTP route does, on the path an operator uses when the
            # daemon is down. Leaving the row behind made the credential
            # unreachable *and* unrevocable: nothing in the product would
            # ever name that keychain slot again, while a turn in one of this
            # user's sessions still resolves it by owner and bills their
            # personal provider key.
            cleared = store.user_keys.delete_all_for_user(
                user["id"], secrets=store.secrets
            )
            store.team.audit(
                actor="cli",
                action="user_disable",
                user_id=user["id"],
                target=args.username,
            )
            # The key deletion is deliberate (a credential must not outlive
            # the account that watches it), so say that it is not undone.
            keys = (
                f", {cleared} personal LLM key(s) deleted and not restored "
                "by `user enable`"
                if cleared
                else ""
            )
            print(f"disabled {user['username']} (live sessions revoked{keys})")
            print(f"undo with: openai4s user enable {user['username']}")
        elif action == "enable":
            user = store.team.get_user_by_username(args.username)
            if user is None:
                print(f"error: no such user {args.username!r}", file=sys.stderr)
                return 2
            if not user["disabled"]:
                print(f"{user['username']} is already enabled")
                return 0
            store.team.set_disabled(user["id"], False)
            store.team.audit(
                actor="cli",
                action="user_enable",
                user_id=user["id"],
                target=user["username"],
            )
            print(
                f"enabled {user['username']}; they can sign in again with "
                "their existing password"
            )
        elif action == "reset-password":
            user = store.team.get_user_by_username(args.username)
            if user is None:
                print(f"error: no such user {args.username!r}", file=sys.stderr)
                return 2
            try:
                password, generated = _read_new_password(args)
            except ValueError as e:
                print(f"error: {e}", file=sys.stderr)
                return 2
            store.team.set_password(user["id"], password)
            store.team.audit(
                actor="cli",
                action="user_reset_password",
                user_id=user["id"],
                target=args.username,
            )
            print(f"password reset for {user['username']} (live sessions revoked)")
            if generated is not None:
                print(f"new password: {generated}")
            if user["disabled"]:
                # A new password does not lift a disable, and the login page
                # would keep refusing with no hint why.
                print(
                    f"note: {user['username']} is disabled and still cannot "
                    f"sign in; run: openai4s user enable {user['username']}"
                )
        else:  # pragma: no cover - argparse enforces choices
            return 2
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    return 0


#: `openai4s --help` lists every subcommand once, in one of three groups
#: (G-1): what a scientist runs daily, what an operator runs to install and
#: keep it healthy, and the rest. Each line is `help.cmd.<name>` in
#: `openai4s.cli.lang`, so the overview follows the CLI's language.
_COMMAND_GROUPS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("everyday", ("serve", "open", "url", "status", "stop", "run")),
    (
        "maintenance",
        (
            "init",
            "doctor",
            "logs",
            "update",
            "service",
            "setup",
            "env",
            "diagnostics",
        ),
    ),
    (
        "advanced",
        (
            "share",
            "cluster",
            "user",
            "lab",
            "jupyter",
            "verify-package",
            "inspect-package",
            "benchmark",
            "relay",
        ),
    ),
)

#: (command line, `help.example.<key>`) for the overview's examples.
_HELP_EXAMPLES = (
    ("openai4s init", "init"),
    ("openai4s serve --detached", "serve"),
    ("openai4s url", "url"),
    ('openai4s run "summarise data.csv"', "run"),
)


def _overview_description(say) -> str:
    import textwrap

    width = max(len(name) for _, names in _COMMAND_GROUPS for name in names) + 2
    lines = [textwrap.fill(say("help.intro"), width=78), ""]
    for group, names in _COMMAND_GROUPS:
        lines.append(say(f"help.group.{group}"))
        for name in names:
            lines.append(
                textwrap.fill(
                    say(f"help.cmd.{name}"),
                    width=78,
                    initial_indent=f"  {name:<{width}}",
                    subsequent_indent=" " * (width + 2),
                )
            )
        lines.append("")
    return "\n".join(lines).rstrip()


def _overview_epilog(say) -> str:
    width = max(len(line) for line, _ in _HELP_EXAMPLES) + 2
    lines = [say("help.examples")]
    for line, key in _HELP_EXAMPLES:
        lines.append(f"  {line:<{width}}{say(f'help.example.{key}')}")
    lines += ["", say("help.more")]
    return "\n".join(lines)


_SERVE_DESCRIPTION = (
    "Start the OpenAI4S daemon: the web UI, the agent and its Python/R\n"
    "kernels, on this machine. It listens on 127.0.0.1 unless told otherwise,\n"
    "every page needs the sign-in link, and it runs until Ctrl-C or\n"
    "`openai4s stop`. ./start.sh runs this command."
)

_SERVE_EXAMPLES = """\
examples:
  openai4s serve
      start here and open a signed-in browser tab
  openai4s serve --detached --no-open
      start in the background, e.g. on a server; `openai4s url` prints the link
  OPENAI4S_DATA_DIR=~/second openai4s serve --port 8770
      a second instance with its own sessions, beside the first
  ssh -L 8760:127.0.0.1:8760 <server>
      use a daemon on <server> from this computer: run this here, then open
      the link `openai4s url` prints on the server
"""


def build_parser() -> argparse.ArgumentParser:
    from openai4s.cli.lang import phrases

    say = phrases()
    p = argparse.ArgumentParser(
        prog="openai4s",
        usage=say("help.usage"),
        description=_overview_description(say),
        epilog=_overview_epilog(say),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument(
        "-V",
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    # The grouped overview above lists the commands; argparse's own flat
    # `{serve,status,...}` list is suppressed so each one is said once.
    # `prog` keeps each subcommand's usage line `openai4s serve [...]`: argparse
    # otherwise prefixes it with the custom top-level usage above.
    sub = p.add_subparsers(
        dest="cmd",
        required=True,
        metavar="<command>",
        help=argparse.SUPPRESS,
        prog="openai4s",
    )

    ps = sub.add_parser(
        "serve",
        help="start the daemon",
        description=_SERVE_DESCRIPTION,
        epilog=_SERVE_EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ps.add_argument(
        "--host",
        metavar="ADDRESS",
        help="the address to listen on (default: OPENAI4S_HOST, else "
        "127.0.0.1: this machine only). Keep the default; to use OpenAI4S from "
        "another computer, forward the port over SSH (see the examples). "
        "Risk: 0.0.0.0 or a network address lets anyone who can reach this "
        "machine try to sign in, and the access token is then the only lock "
        "(docs/security.md).",
    )
    ps.add_argument(
        "--port",
        type=_tcp_port,
        help="the port to listen on (default: OPENAI4S_PORT, else 8760). "
        "Change it when 8760 is taken, or to run a second instance beside the "
        "first -- give that one its own data directory too, or both use the "
        "same sessions and settings. Ports below 1024 need root; do not run "
        "OpenAI4S as root.",
    )
    ps.add_argument(
        "--base-path",
        type=_base_path_arg,
        metavar="PATH",
        help="serve the web UI under a sub-path such as /bio, for a reverse "
        "proxy that publishes it at https://<host>/bio/ (default: "
        "OPENAI4S_BASE_PATH, else the root). The proxy must forward the "
        "prefix unchanged (the daemon strips it itself) and pass WebSocket "
        "upgrades through (the UI's socket is <prefix>/api/v1/ws). "
        "Plain path segments only. No risk of its own: it relaxes no Host or "
        "Origin check, and a proxy that rewrites Host still needs "
        "OPENAI4S_TRUSTED_PROXY_ORIGINS (docs/configuration.md).",
    )
    ps.add_argument(
        "--no-open",
        "--no-browser",
        dest="no_open",
        action="store_true",
        help="do not open a browser tab (OPENAI4S_NO_OPEN=1 does the same). "
        "Use it on a server, over SSH or in a script; print the sign-in link "
        "later with `openai4s url`. No risk.",
    )
    ps.add_argument(
        "--detached",
        action="store_true",
        help="start in the background and return once the daemon answers "
        "(Linux/macOS, including WSL2). Its output goes to "
        "<data dir>/logs/app.out and `openai4s stop` ends it. It is not "
        "restarted after a crash or a reboot; `openai4s service install` "
        "does that.",
    )
    ps.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="also print the startup notes a plain start leaves out, such as "
        "the optional scientific packages this Python lacks (`openai4s "
        "doctor` lists those too). Use it when something seems missing. No "
        "risk.",
    )
    ps.set_defaults(fn=cmd_serve)
    pstatus = sub.add_parser("status", help="check daemon status")
    pstatus.add_argument(
        "--json",
        action="store_true",
        help="machine-readable: running, pid, version, url, host, port, model, "
        "data_dir, uptime_s, sandbox (mode, active), rss_mb, active_sessions",
    )
    pstatus.set_defaults(fn=cmd_status)
    pdoc = sub.add_parser(
        "doctor",
        help="check model, runtime, isolation, disk, connectors and remote "
        "compute (no daemon needed)",
        epilog=_DOCTOR_EXIT_STATUS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pdoc.add_argument("--json", action="store_true", help="machine-readable report")
    pdoc.add_argument(
        "--network",
        action="store_true",
        help="also contact the outside world: one small test request that "
        "verifies the API key and model with the provider, and one HEAD to "
        "each built-in science database; without it nothing leaves this "
        "machine and the model line says 'not verified'",
    )
    pdoc.set_defaults(fn=cmd_doctor)
    pv = sub.add_parser(
        "verify-package",
        help="verify an exported session/evidence package (no daemon needed)",
    )
    pv.add_argument("package", help="path to the .openai4s-session.zip")
    pv.set_defaults(fn=cmd_verify_package)
    pinspect = sub.add_parser(
        "inspect-package",
        help="say how an exported session's runtime behaved: turns, stops, "
        "failures, children, host calls (no daemon needed)",
    )
    pinspect.add_argument("package", help="path to the .openai4s-session.zip")
    pinspect.add_argument(
        "--json", action="store_true", help="machine-readable diagnosis"
    )
    pinspect.set_defaults(fn=cmd_inspect_package)
    pupdate = sub.add_parser(
        "update",
        help="check for a new release, and install it on a checkout or venv",
        description="--check (the default) asks whether a newer release "
        "exists. --apply installs the latest verified release on the two "
        "installs that can be updated safely: a git checkout (fast-forward to "
        "the release tag, then `uv sync --locked`; refused over uncommitted "
        "changes or local commits) and a pip-installed wheel (the exact "
        "version, pinned to the digest both release witnesses agree on). "
        "Other installs (the macOS app, a container, the Linux/WSL bundles) "
        "get their exact manual steps. --apply refuses while a session is "
        "running a turn unless --force; after installing it runs the new "
        "`openai4s --version` and puts the previous version back if that "
        "fails. It never restarts the daemon itself.",
    )
    update_mode = pupdate.add_mutually_exclusive_group()
    update_mode.add_argument(
        "--check", action="store_true", help="only report (the default)"
    )
    update_mode.add_argument(
        "--apply", action="store_true", help="install the latest verified release"
    )
    update_mode.add_argument(
        "--to",
        metavar="VERSION",
        help="install this exact version (X.Y.Z), e.g. to go back to the one "
        "you had; an older one needs --force",
    )
    pupdate.add_argument(
        "--force",
        action="store_true",
        help="install even while a session is running a turn, or when the "
        "version is older than the running one (a newer database may then "
        "be refused until you upgrade again)",
    )
    pupdate.add_argument(
        "--json", action="store_true", help="with --check: machine-readable"
    )
    pupdate.set_defaults(fn=cmd_update)
    pservice = sub.add_parser(
        "service",
        help="keep the daemon running: start at login, restart after a crash",
        description="Run the daemon under this computer's own supervisor: a "
        "launchd agent on macOS, a systemd user unit on Linux (no root). It "
        "starts `openai4s serve` for this data dir, port and host at login, "
        "restarts it when it crashes (not when `openai4s stop` ends it), with "
        "a throttle, and appends its output to <data dir>/logs/service.out. "
        "One unit per data dir.",
    )
    svsub = pservice.add_subparsers(dest="service_action", required=True)
    svi = svsub.add_parser("install", help="write the unit and load it")
    svi.add_argument(
        "--dry-run", action="store_true", help="say what would be done, do nothing"
    )
    svi.set_defaults(fn=cmd_service)
    svu = svsub.add_parser("uninstall", help="unload the unit and remove it")
    svu.add_argument(
        "--dry-run", action="store_true", help="say what would be done, do nothing"
    )
    svu.set_defaults(fn=cmd_service)
    svsub.add_parser(
        "status", help="is the unit installed, and what the supervisor says"
    ).set_defaults(fn=cmd_service)
    svsub.add_parser(
        "print", help="show the unit and its commands; touches nothing"
    ).set_defaults(fn=cmd_service)
    plogs = sub.add_parser(
        "logs",
        help="show the daemon's event log",
        description="Print <data dir>/logs/events.log, oldest first across its "
        "rotated generations: the daemon's start and stop, each model call "
        "(duration, retries, why it failed), tool errors, approval waits and "
        "kernel spawns and exits. Ids, durations and reason codes only; no "
        "prompts, messages or keys are ever written there. Needs no daemon.",
    )
    plogs.add_argument(
        "-n",
        "--tail",
        type=int,
        default=50,
        metavar="N",
        help="how many of the latest events to print (default 50; 0 prints all)",
    )
    plogs.add_argument(
        "-f",
        "--follow",
        action="store_true",
        help="keep printing new events as they are written, until Ctrl-C",
    )
    plogs.add_argument("--json", action="store_true", help="print the raw JSON lines")
    plogs.set_defaults(fn=cmd_logs)
    pd = sub.add_parser(
        "diagnostics",
        help="write a redacted diagnostic bundle for a bug report (its "
        "report.json is the summary; not a session package)",
    )
    pd.add_argument(
        "-o", "--output", help="destination zip (default ./openai4s-diagnostics.zip)"
    )
    pd.set_defaults(fn=cmd_diagnostics)
    pstop = sub.add_parser("stop", help="stop the daemon")
    pstop.add_argument(
        "--force",
        action="store_true",
        help="escalate to SIGKILL if the daemon does not exit within --timeout",
    )
    pstop.add_argument(
        "--timeout",
        type=_positive_seconds,
        default=STOP_TIMEOUT_S,
        metavar="SECONDS",
        help=(
            "how long to wait for the daemon to exit before reporting failure "
            "(exit 2) or, with --force, sending SIGKILL (default: %(default)gs)"
        ),
    )
    pstop.set_defaults(fn=cmd_stop)
    purl = sub.add_parser(
        "url",
        help="print the web UI url",
        description="Print a link that signs a browser in to the running "
        "daemon. By default it is single use and lasts 3 minutes: it opens a "
        "page with a Sign in button, so a link preview cannot use it up. The "
        "link goes to stdout alone; how long it works and how to use it from "
        "another computer go to stderr. In team mode it is the /login page.",
    )
    purl.add_argument(
        "--token",
        action="store_true",
        help="print the long-lived form instead (/?token=<access token>), for "
        "scripts and launchers: it keeps working until the token changes, so "
        "keep it out of chats, tickets and logs",
    )
    purl.set_defaults(fn=cmd_url)
    sub.add_parser(
        "open",
        help="open the running daemon's web UI in your browser, signed in",
        description="Open the running daemon's web UI in the default browser, "
        "already signed in. Unlike the tab `serve` opens at startup, this "
        "ignores OPENAI4S_NO_OPEN: you asked for it. With no daemon running it "
        "says how to start one; with no browser available it prints the link.",
    ).set_defaults(fn=cmd_open)

    pr = sub.add_parser(
        "run",
        help="run one task here, without the daemon or the web UI",
        description=_RUN_DESCRIPTION,
        epilog=_RUN_EXIT_STATUS_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pr.add_argument("task", help="what you want done, in plain words")
    pr.add_argument(
        "--json",
        action="store_true",
        help="print the whole result as JSON on stdout (progress stays on stderr)",
    )
    pr.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="trace every turn on stderr: the model's reply, each tool call "
        "with its arguments, a cell's output as it runs, and the head of each "
        "result (the result itself stays on stdout)",
    )
    pr.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="no progress lines on stderr (by default each turn says what it "
        "is doing, and repeats it every 30s while it lasts)",
    )
    pr.add_argument(
        "--debug",
        action="store_true",
        help="also print the Python traceback when the model call fails "
        "(same as OPENAI4S_DEBUG=1)",
    )
    from openai4s.agent.task_modes import TaskMode

    pr.add_argument(
        "--mode",
        choices=[mode.value for mode in TaskMode],
        default=None,
        help=(
            "what the task should leave behind: analysis_run (the default: "
            "an answer backed by an analysis), reusable_pipeline (scripts "
            "you can run again) or codebase_change (a change to the code in "
            "this directory). The last two finish only when their saved code "
            "and its tests really ran; a run with nobody to approve the test "
            "commands needs --allow-test-command"
        ),
    )
    pr.add_argument(
        "--allow-test-command",
        action="append",
        metavar="CMD",
        default=None,
        help=(
            "with --mode reusable_pipeline or codebase_change: let this run "
            "execute this exact command string as a test without asking anyone "
            "(repeat the flag for more commands; nothing else is allowed by "
            "it). The run must still execute it: the kernel worker reports its "
            "real exit status, which catches a test that never ran, was only "
            "printed or failed -- it is not proof against code written to fake "
            "a test runner"
        ),
    )
    pr.add_argument(
        "--auto",
        action="store_true",
        help=(
            "run without stopping for approvals: an action that would ask you "
            "is decided by an automatic safety reviewer instead (it approves "
            "read-only actions only, so this is not full access), and the "
            "result is checked before the run reports it (auto_mode in --json)"
        ),
    )
    pr.set_defaults(fn=cmd_run)

    pi = sub.add_parser("init", help="guided first-run model configuration")
    pi.add_argument(
        "--provider",
        help="provider id: ark, stepfun, chatgpt, openai_responses, claude, "
        "gemini or ollama; the web UI's name for one (OpenAI-compatible, "
        "Anthropic-compatible, ...) is accepted too (default: current provider)",
    )
    pi.add_argument(
        "--model",
        help="model id (default: the model already saved for this provider, "
        "else the provider default). A saved model takes precedence over "
        "OPENAI4S_LLM_MODEL; `openai4s doctor` shows which one is in use",
    )
    pi.add_argument(
        "--base-url",
        help="provider API base URL (default: the saved URL, else the "
        "provider default)",
    )
    pi.add_argument(
        "--api-key-stdin",
        action="store_true",
        help="read one API-key line from stdin (never from command arguments)",
    )
    pi.add_argument(
        "--clear-api-key",
        action="store_true",
        help="remove the stored API key for the selected profile",
    )
    pi.add_argument(
        "--search",
        choices=("doubao", "tavily", "you", "builtin", "parallel"),
        help="web search: Doubao (Agent Plan key), or the backup engine to try "
        "first (builtin = only the keyless engines as backups; Doubao is still "
        "tried before them whenever its key is stored)",
    )
    pi.add_argument(
        "--search-key-stdin",
        action="store_true",
        help="read the --search key from stdin (not with --api-key-stdin)",
    )
    pi.add_argument(
        "--non-interactive",
        action="store_true",
        help="accept supplied options and provider defaults without prompting",
    )
    pi.add_argument("--json", action="store_true", help="emit secret-free JSON")
    pi.set_defaults(fn=cmd_init)

    pu = sub.add_parser(
        "setup",
        help="build the kernel envs (python, r, phylo, struct) in the data "
        "dir; --in-place puts them in your own conda instead",
        description="Build the kernel environments from envs/*.yml with "
        "micromamba, mamba or conda. By default they are managed generations "
        "under <data dir>/environments, exactly what `openai4s env apply` "
        "builds: each is verified before it becomes current, the previous one "
        "is kept, `openai4s env rollback` returns to it, and nothing is "
        "written into your own conda installation. --in-place instead creates "
        "ordinary conda envs named python, r, phylo or struct in that tool's "
        "own envs directory (where names like `python` easily collide with "
        "envs you already have); an env of that name that already exists is "
        "then skipped unless --update is given. The agent finds envs made "
        "either way, and a managed one wins a name collision.",
    )
    setup_selection = pu.add_mutually_exclusive_group()
    setup_selection.add_argument(
        "--only",
        metavar="NAME",
        choices=_DEFAULT_ENVS + _OPTIONAL_ENVS,
        help="create just one env (%(choices)s)",
    )
    setup_selection.add_argument(
        "--profile",
        choices=tuple(_ENV_PROFILES),
        help=(
            "environment profile: standard=python+r, full=all four, "
            "deep-learning=the opt-in CPU PyTorch env (built only when named)"
        ),
    )
    pu.add_argument(
        "--dry-run",
        action="store_true",
        help="print the commands that would run, without executing",
    )
    pu.add_argument(
        "--update",
        action="store_true",
        help="managed (default): build a fresh generation even when the spec "
        "is unchanged, to pick up newer packages (the previous one stays for "
        "`env rollback`; packages you installed into it are not carried "
        "over). --in-place: update existing conda envs without pruning "
        "packages you installed",
    )
    pu.add_argument(
        "--in-place",
        dest="in_place",
        action="store_true",
        help="create or update ordinary conda envs named python, r, phylo, "
        "struct in your conda tool's own envs directory (the behaviour before "
        "managed generations)",
    )
    pu.set_defaults(fn=cmd_setup)

    pb = sub.add_parser(
        "benchmark",
        help="run the versioned workflow benchmark against the real subsystems",
    )
    pb.add_argument("--json", action="store_true", help="machine-readable report")
    benchmark_mode = pb.add_mutually_exclusive_group()
    benchmark_mode.add_argument(
        "--list", action="store_true", help="list workflows and cases"
    )
    benchmark_mode.add_argument(
        "--acceptance",
        action="store_true",
        help="replay the Stage 0 field-and-safety baseline pack",
    )
    pb.set_defaults(fn=cmd_benchmark)

    pe = sub.add_parser(
        "env",
        help="build the kernel envs as verified generations you can roll back; "
        "`setup` does the same for a profile, `setup --in-place` builds them in "
        "place",
        description="Build the envs/*.yml specs as generations under "
        "<data dir>/environments: each apply builds a fresh environment, "
        "verifies it by starting its interpreter, and only then makes it "
        "current, keeping the previous generation for `env rollback`. "
        "`openai4s setup` runs this same apply for a profile; `openai4s setup "
        "--in-place` instead creates or updates ordinary conda envs in "
        "place; the agent finds envs made either way.",
    )
    esub = pe.add_subparsers(dest="env_action", required=True)
    env_names_help = (
        "environments, by spec name in envs/: python, r, phylo, struct "
        "(default: all four)"
    )
    ep = esub.add_parser("plan", help="what would change; touches nothing")
    ep.add_argument(
        "names", nargs="*", default=list(_DEFAULT_ENVS), help=env_names_help
    )
    ep.add_argument(
        "--repair",
        action="store_true",
        help="plan a fresh verified generation even when the spec is unchanged",
    )
    ep.add_argument("--json", action="store_true", help="machine-readable plan")
    ep.set_defaults(fn=cmd_env_plan)
    ea = esub.add_parser(
        "apply", help="build a new generation and switch to it if it verifies"
    )
    ea.add_argument(
        "names", nargs="*", default=list(_DEFAULT_ENVS), help=env_names_help
    )
    ea.add_argument(
        "--repair",
        action="store_true",
        help="build a fresh verified generation even when the spec is unchanged",
    )
    ea.add_argument(
        "--dry-run",
        action="store_true",
        help="say what would be built, without building anything",
    )
    ea.set_defaults(fn=cmd_env_apply)
    el = esub.add_parser("list", help="generations, and which one is current")
    el.add_argument(
        "names", nargs="*", help="environments to list (default: all that have one)"
    )
    el.add_argument("--json", action="store_true", help="machine-readable list")
    el.set_defaults(fn=cmd_env_list)
    er = esub.add_parser("rollback", help="point at a generation already on disk")
    er.add_argument("name", help="environment name, e.g. python or r")
    er.add_argument("generation", help="generation id, from `openai4s env list`")
    er.set_defaults(fn=cmd_env_rollback)
    ev = esub.add_parser(
        "recover",
        help="after a crash: list generations an interrupted apply left "
        "behind, and whether an apply still holds the lock",
    )
    ev.add_argument(
        "names", nargs="*", help="environments to check (default: all that have one)"
    )
    ev.add_argument("--json", action="store_true", help="machine-readable report")
    ev.set_defaults(fn=cmd_env_recover)

    pj = sub.add_parser(
        "jupyter",
        help="describe/export/install the optional Jupyter adapter",
    )
    jsub = pj.add_subparsers(dest="jupyter_action", required=True)
    jd = jsub.add_parser("describe", help="show adapter capabilities and limits")
    jd.add_argument("--json", action="store_true", help="emit JSON")
    jd.set_defaults(fn=cmd_jupyter_describe)
    je = jsub.add_parser("export", help="export standard KernelSpec directories")
    je.add_argument("output", type=Path, help="destination kernels directory")
    je.add_argument(
        "--language",
        choices=("all", "python", "r"),
        default="all",
    )
    je.add_argument(
        "--replace",
        action="store_true",
        help="replace kernel.json in an existing spec directory",
    )
    je.set_defaults(fn=cmd_jupyter_export)
    ji = jsub.add_parser("install", help="install KernelSpecs for Jupyter clients")
    ji.add_argument(
        "--prefix",
        type=Path,
        help="install below PREFIX/share/jupyter/kernels (default: user data dir)",
    )
    ji.add_argument(
        "--language",
        choices=("all", "python", "r"),
        default="all",
    )
    ji.add_argument(
        "--replace",
        action="store_true",
        help="replace kernel.json in an existing spec directory",
    )
    ji.set_defaults(fn=cmd_jupyter_install)

    psh = sub.add_parser("share", help="publish / manage read-only session shares")
    ssub = psh.add_subparsers(dest="share_action", required=True)

    def _share_sub(name: str, help_text: str):
        sp = ssub.add_parser(name, help=help_text)
        sp.add_argument("--json", action="store_true", help="emit JSON")
        sp.set_defaults(fn=cmd_share)
        return sp

    sc = _share_sub("create", "publish a session as a share")
    sc.add_argument("session", help="root frame id, or 'latest'")
    sc.add_argument("--title", help="optional share title")
    sc.add_argument("--expires", help="auto-revoke after this long, e.g. 30m/24h/7d")
    sc.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="with 'latest': publish without asking which session it is",
    )
    su = _share_sub("update", "refresh a share snapshot")
    su.add_argument("share_id")
    su.add_argument("--expires", help="reset the expiry, e.g. 30m/24h/7d")
    su.add_argument("--no-expiry", action="store_true", help="clear any expiry")
    _share_sub("list", "list shares")
    _share_sub("revoke", "revoke a share").add_argument("share_id")
    _share_sub("enable", "enable sharing")
    _share_sub("disable", "disable sharing (keeps shares offline)")
    _share_sub("status", "show tunnel status")
    _share_sub("import", "import a shared session by URL").add_argument("url")

    pcl = sub.add_parser("cluster", help="submit and manage batch jobs")
    clsub = pcl.add_subparsers(dest="cluster_action", required=True)
    cls = clsub.add_parser("submit", help="submit a batch job")
    cls.add_argument(
        "command",
        nargs="+",
        help="the command to run, as separate arguments (never one string: "
        "splitting a command line is where quoting bugs become injection)",
    )
    cls.add_argument(
        "--profile",
        default="cpu-interactive",
        help="a profile from <data_dir>/cluster.toml (`cluster profiles` lists "
        "them); without one, only the default cpu-interactive exists",
    )
    cls.add_argument(
        "--backend",
        help="local | cluster (cluster needs <data_dir>/cluster.toml; default: "
        "cluster when it is configured, else local)",
    )
    cls.add_argument("--workdir")
    cls.add_argument("--json", action="store_true")
    cls.set_defaults(fn=cmd_cluster)
    cll = clsub.add_parser("list", help="list batch jobs")
    cll.add_argument("--json", action="store_true")
    cll.set_defaults(fn=cmd_cluster)
    clc = clsub.add_parser("cancel", help="ask for a job to be cancelled")
    clc.add_argument("job_id")
    clc.add_argument("--json", action="store_true")
    clc.set_defaults(fn=cmd_cluster)
    clg = clsub.add_parser("logs", help="tail a job's output")
    clg.add_argument("job_id")
    clg.add_argument("--json", action="store_true")
    clg.set_defaults(fn=cmd_cluster)
    clp = clsub.add_parser("profiles", help="show the configured cluster profiles")
    clp.add_argument("--json", action="store_true")
    clp.set_defaults(fn=cmd_cluster)

    puser = sub.add_parser(
        "user",
        help="manage team-mode accounts (direct database access, no daemon needed)",
        description="Manage team-mode accounts. Direct database access: no "
        "daemon needed. Accounts are used only while the daemon runs with "
        "OPENAI4S_TEAM_MODE=1; people then sign in at /login.",
    )
    usub = puser.add_subparsers(dest="user_action", required=True)
    ua = usub.add_parser("add", help="create an account")
    ua.add_argument("username")
    ua.add_argument(
        "--role",
        choices=("admin", "member", "guest"),
        default="member",
        help="admin: everything a member can, plus accounts, instance settings "
        "(models, compute, installs) and every session; member (default): runs "
        "their own sessions and reads project-visible ones of their projects; "
        "guest: read-only replay of project-visible sessions in projects they "
        "were invited to",
    )
    ua.add_argument("--display-name", dest="display_name")
    ua.add_argument(
        "--password-stdin",
        dest="password_stdin",
        action="store_true",
        help="read the password from stdin (at least 8 characters); otherwise "
        "one is generated and printed once (a password never goes on the "
        "command line)",
    )
    ua.set_defaults(fn=cmd_user)
    ul = usub.add_parser("list", help="list accounts")
    ul.add_argument("--json", action="store_true")
    ul.set_defaults(fn=cmd_user)
    ud = usub.add_parser(
        "disable",
        help="disable an account, revoke its live sessions and delete its "
        "personal LLM keys (undo with `user enable`; the keys are not restored)",
    )
    ud.add_argument("username")
    ud.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="do not ask for confirmation (a terminal is asked; a script is not)",
    )
    ud.set_defaults(fn=cmd_user)
    ue = usub.add_parser("enable", help="re-enable a disabled account")
    ue.add_argument("username")
    ue.set_defaults(fn=cmd_user)
    ur = usub.add_parser(
        "reset-password", help="set a new password and revoke live sessions"
    )
    ur.add_argument("username")
    ur.add_argument(
        "--password-stdin",
        dest="password_stdin",
        action="store_true",
        help="read the new password from stdin (at least 8 characters); "
        "otherwise one is generated and printed once",
    )
    ur.set_defaults(fn=cmd_user)

    plab = sub.add_parser(
        "lab",
        help="the simulated OpenMHS lab: install market devices, start, stop",
        add_help=False,
    )
    plab.add_argument("lab_args", nargs=argparse.REMAINDER)
    plab.set_defaults(fn=cmd_lab)
    prelay = sub.add_parser("relay", help="run the public share relay (on a VPS)")
    rsub = prelay.add_subparsers(dest="relay_action", required=True)
    rs = rsub.add_parser("serve", help="serve the relay (front with TLS)")
    rs.add_argument("--listen", help="host:port (default 127.0.0.1:8770)")
    rs.add_argument("--base-domain", help="wildcard base domain, e.g. openai4s.org")
    rs.add_argument("--tunnel-host", help="host for the /tunnel endpoint (optional)")
    rs.add_argument("--tokens-file", help="publisher tokens file (one per line)")
    rs.add_argument(
        "--trust-proxy",
        action="store_true",
        help="read X-Forwarded-For only when the direct peer is loopback",
    )
    rs.set_defaults(fn=cmd_relay_serve)
    rg = rsub.add_parser("gen-token", help="print a fresh publisher token")
    rg.set_defaults(fn=cmd_relay_gen_token)
    _add_global_options(p)
    return p


_DATA_DIR_HELP = (
    "use this data directory instead of OPENAI4S_DATA_DIR / ~/.openai4s: "
    "sessions, settings, the access token and the daemon's pidfile all live "
    "there. Accepted before or after the command, and it wins over the "
    "environment variable; give each instance its own when running more than one"
)


def _add_global_options(parser: argparse.ArgumentParser) -> None:
    """`--data-dir`, on the top level and on every (sub)subcommand (G-11).

    On the top level it has a default; on each subcommand the default is
    `SUPPRESS`, so `openai4s --data-dir A status` is not reset to None by the
    subparser that never saw it, and `openai4s status --data-dir A` works too.
    `lab` hands its tail to the lab's own parser; `main` takes the option out
    of that tail instead.
    """

    def _walk(node: argparse.ArgumentParser, *, top: bool) -> None:
        if node.prog != "openai4s lab":
            node.add_argument(
                "--data-dir",
                dest="global_data_dir",
                metavar="PATH",
                default=None if top else argparse.SUPPRESS,
                help=_DATA_DIR_HELP if top else argparse.SUPPRESS,
            )
        for action in node._actions:
            if isinstance(action, argparse._SubParsersAction):
                for child in dict.fromkeys(action.choices.values()):
                    _walk(child, top=False)

    _walk(parser, top=True)


def _take_data_dir(argv: list[str]) -> tuple[list[str], str | None]:
    """``argv`` without its ``--data-dir PATH`` / ``--data-dir=PATH``, and PATH.

    Only for the argv `argparse` never sees: the leading options before `lab`
    and the lab's own tail. Stops at ``--``.
    """
    rest: list[str] = []
    value: str | None = None
    index = 0
    while index < len(argv):
        part = argv[index]
        if part == "--":
            rest.extend(argv[index:])
            break
        if part == "--data-dir" and index + 1 < len(argv):
            value = argv[index + 1]
            index += 2
            continue
        if part.startswith("--data-dir="):
            value = part.split("=", 1)[1]
            index += 1
            continue
        rest.append(part)
        index += 1
    return rest, value


def _lab_position(raw: list[str]) -> int | None:
    """Index of the `lab` subcommand when only `--data-dir` precedes it."""
    index = 0
    while index < len(raw):
        part = raw[index]
        if part == "--data-dir":
            index += 2
            continue
        if part.startswith("--data-dir="):
            index += 1
            continue
        return index if part == "lab" else None
    return None


def _use_data_dir(value: str) -> Path:
    """Point this process (and any child it starts) at data dir ``value``.

    Applied before any command reads its config, through the same
    `OPENAI4S_DATA_DIR` every module and a detached `serve` child already
    honour; a relative path is made absolute first, since the detached child
    runs with the data dir as its working directory.
    """
    from openai4s import config as config_module

    path = Path(value).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    os.environ["OPENAI4S_DATA_DIR"] = str(path)
    current = config_module._CONFIG
    if current is not None and Path(current.data_dir) != path:
        # A config resolved earlier in this process names another directory.
        config_module._CONFIG = None
    return path


def main(argv: list[str] | None = None) -> int:
    from openai4s.security.wsl import is_wsl, linux_path

    if is_wsl():
        os.environ["PATH"] = linux_path(os.environ.get("PATH", os.defpath))
    raw = list(sys.argv[1:] if argv is None else argv)
    lab_at = _lab_position(raw)
    if lab_at is not None:
        # `lab` hands its whole tail to the lab's own parser, but
        # `argparse.REMAINDER` does not capture a *leading* option: `openai4s
        # lab --help` -- the command the lab's own errors point people at --
        # died here as "unrecognized arguments: --help", exit 2. A global
        # `--data-dir` before `lab` or inside its tail is taken out here.
        _, data_dir = _take_data_dir(raw[:lab_at])
        tail, tail_data_dir = _take_data_dir(raw[lab_at + 1 :])
        args = argparse.Namespace(
            cmd="lab",
            fn=cmd_lab,
            lab_args=tail,
            global_data_dir=tail_data_dir or data_dir,
        )
    else:
        args = build_parser().parse_args(raw)
    if getattr(args, "global_data_dir", None):
        _use_data_dir(args.global_data_dir)
    try:
        return args.fn(args)
    except MigrationError as exc:
        # Every subcommand that opens the Store (run, init, user, …) refuses a
        # newer database, and reports an upgrade that failed and was rolled
        # back, the same way `serve` does: one line, exit 2, no traceback. The
        # message already names the versions and the kept backup. `serve`
        # still catches it earlier so it can clear the singleton state it
        # already claimed.
        if getattr(args, "json", False):
            # The exit-2 contract every other refusal keeps: with --json the
            # code is on stdout. The stderr line stays -- it is the one line
            # the upgrade guide tells an operator to look for.
            payload = {
                "error": str(exc),
                "code": getattr(exc, "code", None) or MIGRATION_FAILED_CODE,
            }
            print(json.dumps(payload, ensure_ascii=False, indent=2))
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
