"""Host-side kernel manager.

Spawns worker.py as a long-lived subprocess and drives the JSON-per-line
protocol. When the worker emits a `host_call` frame mid-execution, this manager
routes it to the host RPC dispatcher and writes back a `host_response` frame —
this is the inner synchronous RPC loop.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from openai4s.kernel.environment import build_kernel_environment
from openai4s.kernel.errors import (
    KernelBusyError,
    KernelInterruptUnavailable,
    KernelProtocolError,
    KernelWorkerExited,
)
from openai4s.kernel.font_cache import seed_kernel_font_cache
from openai4s.kernel.sink_drain import CAP_BYTES as _SINK_CAP
from openai4s.kernel.sink_drain import SinkCapture, SinkDirectory
from openai4s.kernel.transport import KernelTransport, PipeTransport
from openai4s.observability import kernel_event as _kernel_event
from openai4s.security.egress_proxy import owner_frame_scope
from openai4s.security.sandbox import (
    KernelReadIsolation,
    KernelSandbox,
    SandboxUnavailableError,
    create_kernel_sandbox,
)


def _sandbox_mode() -> str:
    """The requested posture, read the same way the sandbox itself reads it."""
    return (os.environ.get("OPENAI4S_KERNEL_SANDBOX") or "auto").strip().lower()


_WORKER = Path(__file__).resolve().parent / "worker.py"
_KERNEL_RUNTIME_SOURCE_ROOT = Path(__file__).resolve().parents[2]


def _kernel_runtime_read_roots(
    python: str,
    argv: list[str] | None,
    env_root: str | None,
) -> tuple[Path, ...]:
    """Return exact immutable roots needed to start a local worker.

    Team isolation also masks the canonical system-temp directory. Source
    checkouts, virtual environments and CI runtimes can legitimately live
    there, so preserve only the actual worker source/runtime roots rather than
    reopening the whole temp tree (which would expose stale sibling kernels).
    """

    roots: list[Path] = [_KERNEL_RUNTIME_SOURCE_ROOT]
    if env_root:
        roots.append(Path(env_root).expanduser())

    for value in (python, *(argv or ())):
        path = Path(value).expanduser()
        try:
            is_runtime_file = path.is_absolute() and path.is_file()
        except (OSError, ValueError):
            is_runtime_file = False
        if not is_runtime_file:
            continue
        # Keep both a venv's lexical prefix and the resolved interpreter's
        # framework/base prefix. The latter matters when bin/python is a
        # symlink; the former contains the selected environment's packages.
        for executable in (path, path.resolve(strict=False)):
            prefix = executable.parent.parent
            if prefix == Path(prefix.anchor) or not prefix.is_dir():
                continue
            if prefix not in roots:
                roots.append(prefix)
    return tuple(roots)


# A host-call dispatcher: (method:str, args:list) -> data. Raises to signal error.
Dispatcher = Callable[[str, list], Any]


#: The worker's stderr tail, in bytes. Generous enough that a traceback plus a
#: chatty R `system()` fits; the point is that it is a ceiling on what the
#: daemon allocates, not on what the caller is shown.
_STDERR_TAIL_BYTES = 64 * 1024
#: A worker has already authenticated at the transport layer by the time this
#: handshake starts, but it has not yet become a supervisor candidate.  An old
#: or wedged peer must not hold that lifecycle ticket forever.  A timer kills
#: the transport to wake the existing (and only) frame reader; it never starts
#: a competing reader.
_SKILL_SIDECAR_INITIALIZATION_TIMEOUT_S = 15.0
#: Starts of one local worker while bubblewrap keeps exiting at a file its
#: command masked that was gone by the time it mounted (`_vanished_mask_target`).
_VANISHED_MASK_SPAWN_ATTEMPTS = 3
#: Execute requests sent to the current worker whose response no caller read
#: (the caller left early). Their responses may still arrive; each is
#: discarded once, and only these ids are. The oldest is forgotten past this.
_MAX_UNANSWERED_REQUESTS = 32


def _vanished_mask_target(wrapped_command: list[str], stderr: str) -> str | None:
    """The file this command masked that bubblewrap exited at, if it did.

    `_bwrap_read_masks` masks a secret file with ``--ro-bind /dev/null
    <file>`` only if the file exists when the command is built. The Store
    keeps its own rollback journal, but a writer in SQLite's DELETE mode (an
    external sqlite3, a build of this schema that does not keep it, or
    OpenAI4S 0.1.0 or 0.2.0, which do not refuse a newer schema) deletes it at
    commit, so a masked journal can be there then and gone when bubblewrap
    mounts. bubblewrap then has to create the mount point under the read-only
    root, cannot, and exits before the worker starts; its last line is
    ``bwrap: Can't create file at <file>: Read-only file system``. Any other
    ending, or a file this command did not mask, gives None.
    """
    lines = stderr.strip().splitlines()
    prefix, suffix = "bwrap: Can't create file at ", ": Read-only file system"
    if not lines or not (lines[-1].startswith(prefix) and lines[-1].endswith(suffix)):
        return None
    named = lines[-1][len(prefix) : -len(suffix)]
    # bubblewrap's own options only: what follows `--` is the worker's argv.
    options = list(wrapped_command)
    if "--" in options:
        options = options[: options.index("--")]
    for index in range(len(options) - 2):
        if options[index : index + 3] == ["--ro-bind", "/dev/null", named]:
            return named
    return None


class _StderrTail:
    """The last N bytes of a stream, bounded as it arrives.

    Bytes rather than lines, and a bound rather than a count, because the
    producers named at the drain site emit whatever a child wrote to fd2 --
    including one line of arbitrary length. `deque(maxlen=400)` bounded the
    number of lines and nothing else.

    Reports what it saw, kept and dropped, which is the per-channel accounting
    plan section 7.4 asks every bounded channel for; the kernel-stderr channel
    had none.
    """

    __slots__ = ("_budget", "_buf", "seen_bytes", "dropped_bytes")

    def __init__(self, budget: int) -> None:
        self._budget = int(budget)
        self._buf = bytearray()
        self.seen_bytes = 0
        self.dropped_bytes = 0

    def feed(self, data: bytes) -> None:
        if not data:
            return
        self.seen_bytes += len(data)
        self._buf.extend(data)
        excess = len(self._buf) - self._budget
        if excess > 0:
            del self._buf[:excess]
            self.dropped_bytes += excess

    @property
    def retained_bytes(self) -> int:
        return len(self._buf)

    @property
    def truncated(self) -> bool:
        return self.dropped_bytes > 0

    def text(self) -> str:
        # A budget cut lands wherever the byte count ran out, which is
        # mid-character often enough to matter; `replace` keeps the tail
        # readable rather than raising on the boundary.
        return self._buf.decode("utf-8", "replace")

    # The death path joins the tail with `"".join(...)`, which is what the
    # deque supported. Staying iterable keeps that call site unchanged.
    def __iter__(self):
        return iter((self.text(),))

    def __bool__(self) -> bool:
        return bool(self._buf)


# Re-exported, not redefined: both live in `kernel/errors.py` so that
# `supervisor` -- which this module reaches through the watchdog -- can catch
# them without importing a partially-initialised `manager`. Every existing
# `from openai4s.kernel.manager import KernelBusyError` keeps working.
KernelBusyError = KernelBusyError
KernelInterruptUnavailable = KernelInterruptUnavailable


@dataclass(frozen=True)
class InterruptDelivery:
    """What actually happened when a cell was asked to stop.

    `delivered` is the field to branch on: False means the cell is still
    running and nothing further will stop it before the watchdog replaces the
    worker. `target` names which path was taken (``transport`` for a remote
    allocation, ``sandbox`` for bubblewrap's pinned identity, ``local-process``
    for a direct signal) and `reason` says why a False is False.

    Falsy when nothing was delivered, so the common check reads as
    `if not kernel.interrupt():` and a caller that ignores the result keeps the
    behaviour it had when this method returned None.
    """

    delivered: bool
    target: str
    reason: str | None = None

    def __bool__(self) -> bool:
        return self.delivered


# tgkill(2)'s syscall numbers, per architecture. Linux syscall numbers are
# stable ABI -- these values cannot change -- and an architecture missing from
# this table simply keeps the process-directed kill() below.
_TGKILL_NR = {"x86_64": 234, "aarch64": 131}


def _signal_worker_main_thread(pid: int, signum: int) -> bool:
    """Deliver ``signum`` to the worker's MAIN thread on Linux, via tgkill(2).

    A process-directed signal may be handed to ANY thread that has it
    unblocked. The worker is not single-threaded in practice: a Cell's own
    ``import numpy`` or ``import matplotlib`` pulls in OpenBLAS, whose pool
    threads inherit the main thread's empty signal mask and outlive that
    Cell. When one of those consumes the SIGINT, CPython's C trampoline only
    sets a flag -- the Python-level handler runs on the main thread alone --
    and a main thread blocked in ``clock_nanosleep`` (``time.sleep``) is never
    woken by a flag another thread set. Observed on a CI runner as a cell
    that slept its remaining 30 s with ``SigPnd: 0`` on every thread and the
    main thread parked in ``hrtimer_nanosleep``, then reported
    ``interrupted=True`` at wall=30.0005 -- the stop arrived, was consumed by
    a BLAS thread, and did nothing until the sleep expired on its own.

    tgkill directs the signal at one thread; the main thread's tid equals the
    pid, so it is addressable without reading /proc. R workers ride the same
    path: the ``sh -c 'exec ...'`` spawn keeps pid == R's main thread.

    False means "not attempted or not delivered here" -- the caller falls
    back to the process-directed ``Popen.send_signal`` it always used, so a
    non-Linux host, an unlisted architecture, or a failed syscall keep
    exactly the previous behaviour.
    """
    if sys.platform != "linux":
        return False
    try:
        nr = _TGKILL_NR.get(os.uname().machine)
    except (AttributeError, OSError):
        return False
    if nr is None:
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        result = libc.syscall(
            ctypes.c_long(nr),
            ctypes.c_long(pid),
            ctypes.c_long(pid),
            ctypes.c_long(signum),
        )
    except (OSError, AttributeError, TypeError):
        return False
    return result == 0


class Kernel:
    def __init__(
        self,
        dispatcher: Dispatcher | None = None,
        cwd: str | None = None,
        mode: str = "repl",
        python: str | None = None,
        env_root: str | None = None,
        env_name: str | None = None,
        argv: list[str] | None = None,
        sandbox: KernelSandbox | None = None,
        read_isolation: KernelReadIsolation | None = None,
        capture_sinks: bool = False,
        transport_factory: Callable[[], KernelTransport] | None = None,
    ):
        self.dispatcher = dispatcher
        self.mode = mode
        self.cwd = cwd
        # Which interpreter runs worker.py, and (for a conda env) its prefix — so
        # cells run in a *selected* prebuilt environment rather than always the
        # daemon's own Python. Defaults to sys.executable (the base kernel).
        self.python = python or sys.executable
        self.env_root = env_root
        self.env_name = env_name
        # Full worker command override. The frame protocol is language-neutral;
        # a non-python worker (kernel/r_kernel.py) supplies its own argv and the
        # manager loop (execute/host_call routing/restart/interrupt) is reused
        # verbatim. Kept across restart() so a respawn preserves the language.
        self.argv = argv
        # How this kernel reaches its worker. None means the local path:
        # a child process over pipes, byte-for-byte what it always was. A
        # factory (not an instance) because `restart()` builds a fresh one,
        # and a transport that could only be created once would make a
        # respawn impossible for exactly the remote case that needs it most.
        self.transport_factory = transport_factory
        self._transport: KernelTransport | None = None
        # The OS boundary is independent of the JSON frame protocol: it only
        # wraps the worker argv and supplies a private temp directory.  Host RPC
        # remains on the existing pipes and is still serviced by this manager's
        # one synchronous reader loop.
        if read_isolation is not None:
            read_isolation = read_isolation.with_allowed_roots(
                _kernel_runtime_read_roots(self.python, self.argv, self.env_root)
            )
        self._sandbox = sandbox or create_kernel_sandbox(
            self.cwd,
            read_isolation=read_isolation,
            # G-76: a local worker may reach the Host egress proxy; the
            # sandbox decides whether it gets it. A remote worker never does.
            egress_proxy=self.transport_factory is None,
            egress_scope=owner_frame_scope(self),
        )
        # Exactly one host thread may write a request and consume worker frames
        # at a time.  ``inspect_variables`` deliberately acquires this lock
        # without waiting: an inspector is an idle-only read, never a second
        # reader racing an executing Cell's host_call/response loop.
        self._protocol_transaction_lock = threading.Lock()
        self._action_context_local = threading.local()
        self._skill_sidecar_capture_failed = False
        # Chunks that arrived stamped with someone else's cell id. Counted
        # rather than silently dropped: a number nobody can read is the same
        # dropped frame with a better conscience.
        self._stale_stdout_chunks = 0
        # Responses discarded because they answered an earlier, abandoned
        # request (see `_unanswered_requests`, reset with each worker).
        self._stale_responses = 0
        # The worker's own diagnostics, bounded. Public because the only point
        # of keeping them is that something can read them back.
        self.worker_log_tail: deque[str] = deque(maxlen=32)
        self._skill_sidecar_attestation_key = b""
        self.generation = 0  # bumped on every (re)spawn
        # Minted here for a local worker, which learns it through
        # `_child_env`. A remote worker cannot: the transport branch of
        # `_spawn` returns before any child environment is built, and by the
        # time this runs its bootstrap credential was already issued. So for
        # a cluster kernel the Host mints the value during the *handshake*
        # instead and the caller replaces this one -- see
        # `adopt_authorization_generation`.
        self.authorization_generation = f"kernel:{uuid.uuid4()}"
        # A worker that cannot bound its own output between top-level
        # expressions (r_worker.R) sinks to a fifo per cell and lets the host
        # do the bounding. Created here, so a temp directory where fifos cannot
        # be made refuses the kernel instead of producing one whose cells
        # silently have no cap.
        self._sinks: "SinkDirectory | None" = None
        if capture_sinks:
            self._sinks = SinkDirectory(self._sandbox.status.temp_dir)
        try:
            if self.transport_factory is None and self.argv is None:
                # Once per sandbox, before its first worker: an enforced
                # sandbox starts matplotlib with an empty private cache, so
                # copy in the font list the host built -- never one a kernel
                # wrote. Best effort; a miss only costs the old font scan.
                seed_kernel_font_cache(self._sandbox, interpreter=self.python)
            self._proc = self._spawn()
        except Exception:
            if self._sinks is not None:
                self._sinks.close()
            self._sandbox.close()
            raise

    def _spawn(self) -> "subprocess.Popen | None":
        """Create this kernel's transport and return its local child, if any.

        Fail closed on an unsupported platform, here rather than in a warning
        at onboarding: every Python and R kernel passes through this method,
        so there is no route that reaches a subprocess without being asked.
        A program that warns and proceeds has made a different promise from
        one that refuses, and a half-working kernel is the worse outcome for
        a product whose claim is that its results can be trusted.

        The transport is where "local pipes" and "a worker that dialled in
        from a compute node" differ; everything above this line — the single
        frame reader, the id-routed host_response, the host-call transaction
        lock — is identical for both and stays that way.
        """
        from openai4s.platform_support import require_supported

        require_supported()
        # A new worker owes no answer to a request the previous one was sent.
        self._unanswered_requests: deque[str] = deque(maxlen=_MAX_UNANSWERED_REQUESTS)
        # The origin the dispatcher had bound for each of them (None: none).
        self._unanswered_origins: dict[str, str | None] = {}
        is_python_worker = self.argv is None
        if is_python_worker:
            self._skill_sidecar_attestation_key = os.urandom(32)
        else:
            self._skill_sidecar_attestation_key = b""

        if self.transport_factory is not None:
            # `enforce` is the posture that promises the boundary is really
            # there and fails closed when it is not. A remote worker is
            # started by a scheduler on another machine, so `wrap_command`
            # and `apply_environment` have nothing to wrap -- the daemon
            # cannot confine a process it does not spawn. Silently running
            # the cell anyway is what turns `enforce` into `auto` for the
            # one execution path furthest from the operator; the boundary
            # for remote work belongs to the resource plane (a job cgroup, a
            # container image), and until it is declared there this refuses.
            if _sandbox_mode() == "enforce":
                raise SandboxUnavailableError(
                    "OPENAI4S_KERNEL_SANDBOX=enforce, but this kernel runs on "
                    "a remote node where the daemon cannot establish an OS "
                    "boundary. Confine the job in the resource plane and set "
                    "the mode to `auto`, or run this session locally."
                )
            self._transport = self.transport_factory()
            self._stderr_tail = self._transport.stderr_tail
            if is_python_worker:
                self._initialize_skill_sidecar_attestation()
            _kernel_event("kernel.spawn", self, is_python_worker=is_python_worker)
            return self._transport.process

        command = self.argv or [self.python, "-u", str(_WORKER)]
        child_environment = self._child_env()
        for attempt in range(1, _VANISHED_MASK_SPAWN_ATTEMPTS + 1):
            wrapped_command = self._sandbox.wrap_command(command)
            pass_fds_for = getattr(self._sandbox, "popen_pass_fds", None)
            adopt_process = getattr(self._sandbox, "adopt_process", None)
            pass_fds = tuple(pass_fds_for()) if callable(pass_fds_for) else ()
            self._transport = PipeTransport(
                wrapped_command,
                cwd=self.cwd,
                env=self._sandbox.apply_environment(child_environment),
                stderr_tail_factory=lambda: _StderrTail(_STDERR_TAIL_BYTES),
                pass_fds=pass_fds,
                # The process-adoption callback exists solely for the inherited
                # bubblewrap ``--info-fd`` channel. Keeping it off the ordinary
                # Seatbelt/single-user path preserves the historical Popen
                # contract (including lightweight process fakes in embedders).
                process_started=(
                    adopt_process if pass_fds and callable(adopt_process) else None
                ),
            )
            self._stderr_tail = self._transport.stderr_tail
            if is_python_worker:
                try:
                    self._initialize_skill_sidecar_attestation()
                except RuntimeError:
                    # bubblewrap exited before the worker started, at a file
                    # this command masked that was gone when it mounted (see
                    # `_vanished_mask_target`). Nothing ran, so build the
                    # command again, which recomputes its masks, and start it
                    # again. Any other failure, and the last attempt, fail as
                    # they always have.
                    if (
                        attempt == _VANISHED_MASK_SPAWN_ATTEMPTS
                        or _vanished_mask_target(
                            wrapped_command, "".join(self._stderr_tail or [])
                        )
                        is None
                    ):
                        raise
                    _kernel_event(
                        "kernel.spawn.retry",
                        self,
                        is_python_worker=is_python_worker,
                        attempt=attempt + 1,
                        reason="mask_target_vanished",
                    )
                    continue
            break
        _kernel_event("kernel.spawn", self, is_python_worker=is_python_worker)
        return self._transport.process

    def _initialize_skill_sidecar_attestation(self) -> None:
        """Give a Python worker its per-generation diagnostic signing key.

        This handshake belongs above the transport boundary: local workers use
        pipes and cluster workers use a socket, but both run the same Python
        worker and must receive the initialization frame before any Cell. The
        key cannot ride in the environment because Linux retains the initial
        environment bytes in ``/proc/self/environ`` after ``unsetenv()``. The
        key detects malformed/accidental protocol traffic only; because it
        lives in the Cell interpreter it is not recovery evidence.
        """
        transport = self._transport
        if transport is None:  # pragma: no cover - `_spawn` establishes it first
            raise RuntimeError("kernel worker transport is unavailable")

        initialization_id = f"initialize-{uuid.uuid4()}"
        initialized = False
        failure: BaseException | None = None
        timed_out = False
        finished = False
        # What came back instead of the answer, for the failure's message: an
        # answer that never came is otherwise indistinguishable from a worker
        # that exited at start, sent some other frame, or only logged.
        received: str | None = None
        timer_state_lock = threading.Lock()

        def _expire_initialization() -> None:
            nonlocal timed_out
            with timer_state_lock:
                if finished:
                    return
                timed_out = True
            try:
                # `kill` is the transport-neutral way to wake a blocked
                # `read_line`: SIGKILL for a local child, socket shutdown for
                # a remote worker.  No second protocol reader is introduced.
                transport.kill()
            except Exception:  # noqa: BLE001 - cleanup continues below
                pass

        deadline = threading.Timer(
            _SKILL_SIDECAR_INITIALIZATION_TIMEOUT_S,
            _expire_initialization,
        )
        deadline.daemon = True
        deadline.start()
        try:
            self._send(
                {
                    "type": "initialize",
                    "id": initialization_id,
                    "skill_attestation_key": self._skill_sidecar_attestation_key.hex(),
                }
            )
            diagnostic_frames = 0
            while diagnostic_frames <= 8:
                frame = self._readline()
                if not isinstance(frame, dict):
                    received = "eof" if frame is None else type(frame).__name__
                    break
                if frame.get("type") == "log":
                    diagnostic_frames += 1
                    continue
                initialized = (
                    frame.get("type") == "initialized"
                    and frame.get("id") == initialization_id
                )
                if not initialized:
                    received = f"a {frame.get('type')!r} frame"
                break
            else:
                received = f"{diagnostic_frames} log frames"
        except BaseException as exc:  # cleanup also covers cancellation/exit
            failure = exc
        finally:
            with timer_state_lock:
                finished = True
            deadline.cancel()

        if initialized and not timed_out:
            return
        try:
            transport.close(graceful=True)
        except Exception:  # noqa: BLE001 — initialization already failed
            try:
                transport.kill()
            except Exception:  # noqa: BLE001 — best-effort final cleanup
                pass
        if failure is not None and not isinstance(failure, Exception):
            raise failure
        message = "kernel worker attestation initialization failed"
        if timed_out:
            message += f" after {_SKILL_SIDECAR_INITIALIZATION_TIMEOUT_S:g}s deadline"
        elif failure is not None:
            message += f": {type(failure).__name__}: {failure}"
            if isinstance(failure, (BrokenPipeError, ConnectionResetError)):
                # The pipe closed under the initialize frame: the worker (or
                # what starts it) has already gone, so say how, as below.
                message += "; " + self._early_exit_detail()
        elif received == "eof":
            message += ": " + self._early_exit_detail(" before it answered")
        elif received is not None:
            message += f": the worker sent {received} instead of its answer"
        if failure is not None:
            raise RuntimeError(message) from failure
        raise RuntimeError(message)

    def _early_exit_detail(self, when: str = "") -> str:
        """How a worker that went away during its handshake exited.

        Its status and the end of its stderr, as a Cell's unexpected exit
        reports them (and, like that, ``public_exception`` keeps the stderr
        from a user). ``when`` follows the status, before the stderr.
        """
        import time as _time

        _time.sleep(0.05)  # let the drain thread flush the last lines
        err = "".join(getattr(self, "_stderr_tail", None) or []).strip()
        code = self._exit_code_after_eof()
        detail = (
            f"the worker exited (exit code {'unknown' if code is None else code}){when}"
        )
        if err:
            detail += f"; its stderr ended: {err[-2000:]}"
        return detail

    def _child_env(self) -> dict:
        # Build from a strict runtime allowlist: daemon LLM/provider keys,
        # cloud credentials and loader-injection variables must never enter a
        # Python/R worker or any subprocess launched from a cell.
        repo_root = str(Path(__file__).resolve().parent.parent.parent)
        return build_kernel_environment(
            mode=self.mode,
            cwd=self.cwd,
            env_root=self.env_root,
            env_name=self.env_name,
            kernel_generation=self.authorization_generation,
            repo_root=repo_root,
            # A Python worker's shell resolves `python` to this worker's own
            # interpreter. An R worker (its own argv) keeps the host PATH.
            interpreter=self.python if self.argv is None else None,
        )

    def _send(self, obj: dict) -> None:
        self._transport.write_line(json.dumps(obj, ensure_ascii=False) + "\n")

    def _readline(self) -> dict | None:
        line = self._transport.read_line()
        if not line:
            return None
        line = line.strip()
        if not line:
            return {}
        try:
            frame = json.loads(line)
        except ValueError as error:
            # K02: not a frame at all. A protocol error, like a response to a
            # request never sent, and not a JSONDecodeError for a caller to
            # mistake for its own.
            raise KernelProtocolError(
                f"kernel protocol: the worker sent a line that is not JSON ({error})"
            ) from None
        except RecursionError:
            # R4-DEEP-1: a worker on another interpreter (or one that raised
            # its recursion limit) encodes deeper than this one decodes. A
            # host_call it sends must still get its answer, or the worker
            # waits for it while every later Cell queues behind.
            from openai4s.kernel.protocol import (
                UNREADABLE_HOST_CALL,
                unreadable_host_call,
            )

            call_id = unreadable_host_call(line)
            if call_id is None:
                raise
            self._respond(
                {"type": "host_response", "id": call_id, "error": UNREADABLE_HOST_CALL}
            )
            return {}
        if not isinstance(frame, dict):
            # `1`, `"x"`, `[]`, `null`: JSON, but no frame has that shape, and
            # every reader of this method calls `.get` on what it returns.
            raise KernelProtocolError(
                "kernel protocol: the worker sent a line that is not a JSON "
                f"object (a {type(frame).__name__})"
            )
        return frame

    def _discard_stale_response(self, frame: dict, cell_id: str) -> None:
        """Drop the response to an abandoned request, or refuse the stream.

        Bounded by construction: only ids in ``_unanswered_requests`` are
        dropped, each once, so a stream of responses nobody asked for fails
        the cell instead of being read forever.
        """
        pending = getattr(self, "_unanswered_requests", None)
        stale_id = frame.get("id")
        if pending is not None and isinstance(stale_id, str) and stale_id in pending:
            pending.remove(stale_id)
            origins = getattr(self, "_unanswered_origins", None)
            if origins is not None:
                origins.pop(stale_id, None)
            self._stale_responses = getattr(self, "_stale_responses", 0) + 1
            return
        raise KernelProtocolError(
            f"kernel protocol desynchronized: cell {cell_id!r} received a "
            f"response to {stale_id!r:.80}, a request this kernel has no record of"
        )

    def _settle_abandoned_requests(self) -> None:
        """Read on until every request a caller left has been answered.

        A worker waiting on a host call drops every frame that is not that
        call's answer, an ``execute`` request included. A caller that left
        before its response may have left the worker in that wait, so the
        next request is written only once the worker is back at reading
        requests; written earlier, it was dropped and both sides waited.
        What the abandoned Cell still asks of the host is answered here,
        under no Cell id, no action context and the origin its own
        ``execute`` ran under -- never the origin the caller bound for the
        Cell being started. What it still prints is dropped.
        """
        pending = getattr(self, "_unanswered_requests", None)
        if not pending:
            return
        marker = object()
        active = getattr(self, "_active_action_context", marker)
        self._active_action_context = {}
        try:
            while pending:
                frame = self._readline()
                if frame is None:
                    tail = "".join(getattr(self, "_stderr_tail", None) or [])
                    raise KernelWorkerExited(
                        f"kernel worker exited unexpectedly: {tail}",
                        exit_code=self._exit_code_after_eof(),
                        partial_stdout="",
                    )
                ftype = frame.get("type")
                if ftype == "response":
                    self._discard_stale_response(frame, "")
                elif ftype == "host_call":
                    # The worker runs one request at a time: the call is the
                    # oldest unanswered request's, or it says that it is no
                    # Cell's (``_serving_no_cell``).
                    with self._serving_abandoned_cell(pending[0]):
                        self._service_host_call(frame)
                elif ftype == "stdout_chunk":
                    self._stale_stdout_chunks += 1
                elif ftype == "log":
                    message = frame.get("msg")
                    if isinstance(message, str) and message:
                        self.worker_log_tail.append(message[:2000])
        finally:
            if active is marker:
                del self._active_action_context
            else:
                self._active_action_context = active

    def _remember_abandoned_origin(self, request_id: str, pending: deque[str]) -> None:
        """Keep the origin the dispatcher has bound for a request being left.

        Read from the dispatcher, on the thread that is leaving: the caller
        bound it around this ``execute``, and it is what the Cell's Host calls
        were served under. ``execute``'s own ``origin`` argument is not that:
        a caller that binds nothing may still pass one.
        """
        origins = getattr(self, "_unanswered_origins", None)
        if origins is None:
            return
        read = getattr(self.dispatcher, "bound_cell_origin", None)
        bound = read() if callable(read) else None
        origins[request_id] = bound if isinstance(bound, str) and bound else None
        for stale in [key for key in origins if key not in pending]:
            del origins[stale]

    @contextmanager
    def _serving_abandoned_cell(self, request_id: str):
        """Serve a Host call as the abandoned Cell that made it.

        The thread reading it is starting another Cell, and its caller bound
        that Cell's origin on the dispatcher. Served under it, an abandoned
        agent Cell's ``host.exec_background`` read while a Notebook Cell
        starts would be the user's launch, which a turn's Stop leaves alone.
        A request with no origin on record is served under none. A
        dispatcher that knows abandoned Cells (``serving_abandoned_cell``)
        is told this is one, and decides what such a Cell may still ask.
        """
        serve = getattr(self.dispatcher, "serving_abandoned_cell", None)
        if not callable(serve):
            serve = getattr(self.dispatcher, "bind_cell_origin", None)
        if not callable(serve):
            yield
            return
        origins = getattr(self, "_unanswered_origins", None) or {}
        with serve(origins.get(request_id)):
            yield

    @contextmanager
    def _serving_no_cell(self):
        """Serve a Host call that a thread began while no Cell ran.

        The worker keeps such a call until a Cell runs, since the host reads only
        then. It is not that Cell's: one from a thread of an agent Cell would be
        served as the person's who runs the next Cell. So it is served like what a
        Cell still asks after its reader left, under no origin and no action
        context. The worker says which call it is, so this keeps honest code
        apart; a thread that calls while a Cell runs is not told from that Cell.
        """
        context = getattr(self, "_active_action_context", None)
        self._active_action_context = {}
        try:
            with self._serving_abandoned_cell(""):
                yield
        finally:
            self._active_action_context = context

    def execute(
        self,
        code: str,
        origin: str = "agent",
        on_chunk: Callable[[str], None] | None = None,
        *,
        cell_id: str | None = None,
        action_context: dict[str, Any] | None = None,
        cell_label: str | int | None = None,
    ) -> dict:
        """Run one cell; block until the response frame, servicing host_calls.

        `on_chunk` (if given) is invoked with each live stdout chunk — used by
        the background executor to expose a running cell's output to exec_peek.
        A caller that owns the cell transaction may provide ``cell_id`` so the
        kernel protocol, provenance records, artifact versions, and execution
        log all refer to the same identity.
        """
        with self._protocol_transaction_lock:
            marker = object()
            previous_context = getattr(self, "_active_action_context", marker)
            inherited_context = getattr(self._action_context_local, "value", None)
            self._active_action_context = dict(
                action_context
                if action_context is not None
                else inherited_context or {}
            )
            capture: SinkCapture | None = None
            # K01: the id of a request on the wire whose response was not
            # read yet; still set on the way out means this call left early.
            unanswered: str | None = None
            try:
                if not self.is_alive():
                    raise RuntimeError("kernel worker is not alive")
                # Before this Cell has an id on the host: a host call the
                # abandoned Cell still makes is not this Cell's.
                self._settle_abandoned_requests()
                # Allowlist admits a Cell only after this kernel has proven it
                # blocks raw network. The check is before any fifo or frame,
                # and it applies to every origin, including bootstrap. Read
                # the mode first: ``sandbox_status`` is not needed while
                # egress is off, and it is a measured snapshot.
                from openai4s.egress import (
                    EgressBoundaryUnavailable,
                    cell_admission_refusal,
                    egress_mode,
                )

                if egress_mode() == "allowlist":
                    decision = cell_admission_refusal(self.sandbox_status)
                    if decision is not None:
                        raise EgressBoundaryUnavailable(decision)
                cell_id = str(cell_id or uuid.uuid4())
                # Host copy of the id on the execute frame. Artifact host
                # calls are stamped from it; the worker global is not.
                self._inflight_execute_cell_id = cell_id
                request: dict[str, Any] = {
                    "type": "execute",
                    "id": cell_id,
                    "code": code,
                    "origin": origin,
                }
                if cell_label is not None and str(cell_label).isdigit():
                    # The number the chat and the Notebook show; the worker
                    # names the cell's code `<cell N>` for tracebacks.
                    request["label"] = str(cell_label)[:9]
                if self._sinks is not None:
                    # Opened before the request is sent, so the worker's
                    # blocking open finds a reader already waiting and never
                    # blocks on one that has not arrived.
                    capture = self._sinks.open(
                        cap=_SINK_CAP, on_chunk=on_chunk if on_chunk else None
                    )
                    request["sink_out"] = capture.out_path
                    request["sink_err"] = capture.err_path
                unanswered = cell_id
                self._send(request)

                stdout_chunks: list[str] = []
                sidecar_loads: list[dict[str, Any]] = []
                while True:
                    frame = self._readline()
                    if frame is None:
                        # Worker died; surface the drained stderr tail for debugging
                        # (the drain thread owns the pipe — never read it here too).
                        import time as _time

                        _time.sleep(0.05)  # let the drain thread flush the last lines
                        tail = getattr(self, "_stderr_tail", None)
                        err = "".join(tail or [])
                        # The tail's own accounting, which until now was
                        # computed one attribute away and dropped on the floor.
                        # `record_diagnostic` is the reader: an operator handed
                        # 64 KiB of a 20 MB stream, with nothing saying so, is
                        # reading the end of a failure as though it were the
                        # whole of it. Redacted from the user by
                        # `public_exception` before publication, as before.
                        if getattr(tail, "truncated", False):
                            err += (
                                f" (stderr tail: {tail.retained_bytes} of "
                                f"{tail.seen_bytes} bytes kept, "
                                f"{tail.dropped_bytes} dropped)"
                            )
                        raise KernelWorkerExited(
                            f"kernel worker exited unexpectedly: {err}",
                            exit_code=self._exit_code_after_eof(),
                            partial_stdout="".join(stdout_chunks),
                        )
                    ftype = frame.get("type")
                    if ftype == "response":
                        if frame.get("id") != cell_id:
                            # K01: the answer to an earlier request whose
                            # caller left before reading it, or a protocol
                            # error -- never this cell's result.
                            self._discard_stale_response(frame, cell_id)
                            continue
                        unanswered = None
                        if capture is not None and frame.get("sink_capture"):
                            # The worker declares it sank to the host's fifos,
                            # so the host — not the worker — is what has the
                            # cell's output. A worker that did not (the R
                            # protocol fixture) keeps its own fields.
                            frame["stdout"], frame["stderr"] = capture.finish()
                            # What was read and what was kept, reported rather
                            # than inferred. A capped `stdout` looks the same
                            # whether the host read 300 MB and declined 299 of
                            # them or the worker quietly dropped them before
                            # they were ever written — R's fifo() defaults to
                            # non-blocking, and that second reading is what it
                            # produces. These are the only fields that tell
                            # those two apart.
                            usage = frame.get("usage")
                            if isinstance(usage, dict):
                                usage.update(capture.counters())
                        elif stdout_chunks and not frame.get("stdout"):
                            frame["stdout"] = "".join(stdout_chunks)
                        # A Python Cell and its audit hook share one interpreter.
                        # The Cell can therefore recover or invoke any signing
                        # oracle held by the hook. Worker frames are useful only
                        # as private diagnostics; they are never durable recovery
                        # evidence. The recorder independently enforces the same
                        # fail-closed boundary.
                        frame.pop("skill_sidecar_loads", None)
                        if sidecar_loads:
                            frame["skill_sidecar_loads"] = sidecar_loads
                        # Host-side annotation, not a protocol field: the
                        # observation formatter needs somewhere inside the
                        # workspace to spill an oversized stdout, and the
                        # manager is the only layer that knows where that is.
                        # Adding it to the worker's frame would be a protocol
                        # change for information the worker does not have to
                        # produce.
                        frame.setdefault("cwd", str(self.cwd))
                        # H-63: what the egress proxy refused for this Cell,
                        # host-side like ``cwd``; absent when nothing was.
                        taker = getattr(self._sandbox, "take_egress_refusals", None)
                        refusals = taker(cell_id) if callable(taker) else None
                        if isinstance(refusals, list) and refusals:
                            frame["egress_refusals"] = refusals
                        return frame
                    if ftype == "host_call":
                        self._service_host_call(frame)
                    elif ftype == "stdout_chunk":
                        # A chunk belongs to the cell whose id it carries.
                        # Without this comparison ANY chunk read during this
                        # call was attributed here -- including one stamped
                        # with a previous cell's id, which is what a
                        # `logging.StreamHandler` bound to that cell's
                        # `sys.stdout`, a finalizer, or a background thread
                        # still writing produces. Two things went wrong with
                        # that: the stale text was concatenated into THIS
                        # cell's stdout, and `on_chunk` fired for it -- so a
                        # caller watching for the cell's first output (the
                        # Notebook, `exec_peek`, and the interrupt contract's
                        # own test) could be told user code had started before
                        # this cell had compiled a line.
                        if frame.get("id") != cell_id:
                            self._stale_stdout_chunks += 1
                            continue
                        text = frame.get("text", "")
                        stdout_chunks.append(text)
                        if on_chunk is not None and text:
                            on_chunk(text)
                    elif ftype == "skill_sidecar_load":
                        # A MAC generated inside the untrusted Cell interpreter
                        # cannot attest that a sidecar executed: Python
                        # introspection can recover the key or signing callable.
                        # Do not retain source bytes or event claims here.
                        if not sidecar_loads:
                            sidecar_loads.append(
                                {"event": "untrusted_worker_sidecar_event"}
                            )
                        self._skill_sidecar_capture_failed = True
                    elif ftype == "log":
                        # Retained, bounded, instead of dropped. The worker
                        # emits these for conditions it cannot put in a
                        # response -- "SIGINT could not be armed for this
                        # cell" is the one that matters, because a cell nobody
                        # can stop otherwise looks exactly like a cell that is
                        # merely slow. `openai4s doctor` and the watchdog read
                        # `worker_log_tail`; nothing branches on it.
                        message = frame.get("msg")
                        if isinstance(message, str) and message:
                            self.worker_log_tail.append(message[:2000])
            finally:
                if unanswered is not None:
                    # Left before its response (an `on_chunk` that raised, a
                    # host call that did, a frame that could not be read):
                    # the worker still answers it, and the next reader must
                    # know that answer is not its own.
                    pending = getattr(self, "_unanswered_requests", None)
                    if pending is not None:
                        pending.append(unanswered)
                        self._remember_abandoned_origin(unanswered, pending)
                # No execute is in flight on the way out, including a refusal
                # that never chose an id. A later host call must not reuse it.
                self._inflight_execute_cell_id = None
                if capture is not None:
                    # Unconditional: an interrupt, a dead worker or a raising
                    # host call all leave a fifo and two reader threads behind,
                    # and the reader is what keeps a blocked writer moving.
                    capture.close()
                if previous_context is marker:
                    try:
                        del self._active_action_context
                    except AttributeError:
                        pass
                else:
                    self._active_action_context = previous_context

    @contextmanager
    def bind_action_context(self, context: dict[str, Any] | None):
        """Bind audit identity without changing the compatible execute shape."""

        marker = object()
        previous = getattr(self._action_context_local, "value", marker)
        self._action_context_local.value = dict(context or {})
        try:
            yield
        finally:
            if previous is marker:
                try:
                    del self._action_context_local.value
                except AttributeError:
                    pass
            else:
                self._action_context_local.value = previous

    def inspect_variables(self, *, limit: int = 200) -> dict[str, Any]:
        """Read a bounded namespace summary from an idle, live worker.

        This is a dedicated protocol request, not a synthetic Cell: it does
        not compile code, allocate a Cell id/revision, emit stdout, or enter
        the execution log.  Busy inspection fails immediately so this method
        can never become a competing frame reader.
        """

        if isinstance(limit, bool) or not isinstance(limit, int):
            raise TypeError("variable inspection limit must be an integer")
        if not 1 <= limit <= 500:
            raise ValueError("variable inspection limit must be between 1 and 500")
        if not self.is_alive():
            raise RuntimeError("kernel worker is not alive")
        if not self._protocol_transaction_lock.acquire(blocking=False):
            raise KernelBusyError("kernel worker is busy")
        try:
            # Re-check after acquiring: the worker may have exited between the
            # optimistic status probe and ownership of the protocol channel.
            if not self.is_alive():
                raise RuntimeError("kernel worker is not alive")
            if getattr(self, "_unanswered_requests", None):
                # The Cell that a caller left may still ask the host something. Only
                # the next execute answers that (``_settle_abandoned_requests``).
                raise KernelBusyError("kernel worker is busy")
            request_id = f"variables-{uuid.uuid4()}"
            self._send({"type": "inspect_variables", "id": request_id, "limit": limit})
            diagnostic_frames = 0
            while True:
                frame = self._readline()
                if frame is None:
                    raise RuntimeError(
                        "kernel worker exited during variable inspection"
                    )
                if frame.get("type") == "log" and diagnostic_frames < 8:
                    # A startup audit-hook diagnostic can precede the first
                    # request.  It is not a second response and is bounded.
                    diagnostic_frames += 1
                    continue
                if (
                    frame.get("type") != "variables_response"
                    or frame.get("id") != request_id
                ):
                    raise RuntimeError(
                        "kernel protocol desynchronized during variable inspection"
                    )
                error = frame.get("error")
                if error is not None:
                    raise RuntimeError(f"variable inspection failed: {error}")
                if not isinstance(frame.get("variables"), list):
                    raise RuntimeError("invalid variables response from kernel worker")
                return frame
        finally:
            self._protocol_transaction_lock.release()

    @property
    def pid(self) -> int | None:
        """The local child's pid, or None for a worker on another machine.

        None rather than a remote pid: callers record this as "a process on
        this host", and a number that means nothing here is worse than an
        absence a reader can see.
        """
        return self._proc.pid if self._proc is not None else None

    @property
    def executing_cell_id(self) -> str | None:
        """The Cell this kernel runs right now, or None between Cells.

        Read from another thread by the egress proxy (H-62), which lets a
        connection waiting for approval go once its Cell has ended.
        """
        value = getattr(self, "_inflight_execute_cell_id", None)
        return value if isinstance(value, str) and value else None

    @property
    def sandbox_status(self) -> dict[str, Any]:
        """Serializable OS-boundary state for status APIs and the UI.

        A remote kernel reports what is actually true of it, which is that
        this daemon's sandbox does not apply. `create_kernel_sandbox` runs in
        `__init__` for every kernel and self-tests on the *daemon's* host, so
        a cluster session used to render `enforced: true`, `backend:
        "seatbelt"` and `self_test_passed: true` in the Security panel for
        cells running unconfined on a compute node -- and the same values
        were written into the durable generation record. The transport branch
        of `_spawn` never calls `wrap_command` or `apply_environment`, and it
        could not: the process is on another machine, started by a scheduler.
        Saying so is the fix available here; confining it is the resource
        plane's job (a job-level cgroup, a container image), not something
        the daemon can assert from a distance.
        """
        if self.transport_factory is None:
            return self._sandbox.status.to_dict()
        status = dict(self._sandbox.status.to_dict())
        status.update(
            {
                "enforced": False,
                "backend": "remote",
                "self_test_passed": False,
                "network_policy": "unproven",
                "reason": (
                    "this kernel runs on a remote node; the daemon's OS "
                    "sandbox does not apply to it"
                ),
            }
        )
        return status

    def adopt_authorization_generation(self, generation: str) -> None:
        """Use the generation a remote worker was admitted under.

        Only meaningful for a transport-backed kernel, and only with a value
        that came from a `Registration` -- which exists solely for a peer
        that presented a valid, unburned, in-epoch bootstrap credential. The
        Host minted it in the handshake and echoed it to the worker there,
        so this is the two ends agreeing on the Host's own value, not the
        Host accepting the worker's.

        Refused on a local kernel: there the environment already carries a
        generation the child was started with, and replacing it afterwards
        would leave the running worker authorizing against one string while
        the Host checked another.
        """
        text = str(generation or "")
        if not text:
            return
        if self.transport_factory is None:
            raise RuntimeError(
                "a local kernel's generation comes from its child environment "
                "and must not be replaced after the worker has started"
            )
        self.authorization_generation = text

    def interrupt(self) -> "InterruptDelivery":
        """Deliver ONE SIGINT to the worker ( exec_interrupt).

        The worker's one-shot handler raises KeyboardInterrupt inside user code
        and self-disarms, so the interrupt stops the cell but keeps the kernel
        (and its namespace) alive.

        Returns what actually happened. This used to return None, so "the
        signal went to the worker" and "no signal was sent at all" were the
        same answer, and every caller reported a cancel it had no evidence for
        -- while the sandbox's own diagnosis of the gap went to stderr, where
        no caller can read it. The result is falsy when nothing was delivered,
        so `if not kernel.interrupt():` is the whole check; callers that ignore
        it behave exactly as before.
        """
        import signal

        # A remote worker has no pid here; its transport knows whether it
        # can deliver an interrupt at all, and says so rather than
        # pretending. Local kernels fall straight through to the signal path
        # they always used.
        proc = self._proc
        if proc is None:
            if not self._transport.interrupt():
                # Nothing delivered it. Silence here would leave a cell
                # apparently cancelled and actually running.
                raise KernelInterruptUnavailable(
                    "no way to interrupt this worker: it is remote and no "
                    "signal delivery was configured for its allocation"
                )
            return InterruptDelivery(True, "transport")
        sender = getattr(self._sandbox, "send_interrupt", None)
        if callable(sender) and sender(proc.pid, signal.SIGINT):
            # The bool said only "this adapter owns delivery". Ask it whether
            # delivery actually happened.
            taker = getattr(self._sandbox, "take_interrupt_gap", None)
            gap = taker() if callable(taker) else None
            return InterruptDelivery(gap is None, "sandbox", gap)
        if proc.poll() is not None:
            # `Popen.send_signal` returns silently for an exited child, so
            # without this the dead-worker case reported a delivered stop.
            return InterruptDelivery(
                False, "local-process", "the worker had already exited"
            )
        # Aim at the MAIN thread first. A process-directed signal may be
        # consumed by any helper thread (OpenBLAS's pool, spawned by the guard
        # phase's matplotlib import, has SIGINT unblocked), and a main thread
        # blocked in `time.sleep` is then never woken -- the cell runs its
        # sleep out and only then reports the interrupt. tgkill removes the
        # race instead of narrowing it; see _signal_worker_main_thread.
        if _signal_worker_main_thread(proc.pid, int(signal.SIGINT)):
            return InterruptDelivery(True, "local-process")
        try:
            # Popen owns the direct child identity and synchronizes its poll /
            # signal path. Bubblewrap's numeric grandchild never reaches here;
            # KernelSandbox pins that target with a pidfd above.
            proc.send_signal(signal.SIGINT)
        except (ProcessLookupError, OSError) as error:
            return InterruptDelivery(
                False, "local-process", f"{type(error).__name__}: {error}"
            )
        return InterruptDelivery(True, "local-process")

    def kill_worker(self) -> None:
        """Kill this exact worker without spawning or reading frames.

        This is the watchdog's last-resort escape hatch.  Keeping it on the
        manager avoids callers reaching through the private ``_proc`` field;
        recovery or abandonment remains the owner's responsibility.

        ``_proc`` stays the canonical handle for a local child — it is what
        the sandbox signals and what the watchdog's tests substitute — but the
        kill goes through the transport whenever the transport is holding that
        same process, because only the transport knows the session it spawned
        it into. `proc.kill()` ends the leader; the cell's own subprocesses are
        grandchildren and outlived it, so this escape hatch left the actual
        work running with nothing holding a handle to it. A substituted
        ``_proc`` still takes the direct path, which is what those tests are
        about.
        """
        # `getattr`, not attribute access: this method is the watchdog's escape
        # hatch and its tests build a Kernel through `__new__` with `_proc`
        # substituted and nothing else. Requiring a transport here made the
        # exact-and-idempotent contract raise AttributeError instead.
        transport = getattr(self, "_transport", None)
        proc = self._proc
        if proc is not None and getattr(transport, "process", None) is proc:
            transport.kill()
            return
        if proc is not None:
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass
            return
        if transport is not None:
            transport.kill()

    _EXECUTION_CELL_STAMP_METHODS = frozenset(
        {"save_artifact", "materialise_artifact", "prov_record"}
    )

    #: The producing Cell recorded when the worker's own claim and the Cell
    #: the host is executing disagree. No ``execution_log`` row has this id,
    #: so the evidence check never verifies such a version.
    UNATTRIBUTED_EXECUTION_CELL = "unattributed"

    def _stamp_inflight_execution_cell(self, method: str, args: Any) -> None:
        """Decide ``executionCellId`` on the three version-writing calls.

        The worker copies a process-global cell id into the call. Cell code
        can rewrite that global, or add a snake-case ``execution_cell_id``
        that wins when the dispatcher decodes the keys; and a thread can
        send a call after its Cell returned, which this read loop then
        services during the next execute. So every spelling of the key is
        removed, and the host writes the id of the execute it is reading
        for -- only when the worker's own claim, if it made one, is that same
        id. Any disagreement, or no execute in flight, records
        ``UNATTRIBUTED_EXECUTION_CELL``. ``producingCellId`` is the caller's
        claim and is left alone; the host prefers the execution id.
        """

        if method not in self._EXECUTION_CELL_STAMP_METHODS:
            return
        if not isinstance(args, list) or not args or not isinstance(args[0], dict):
            return
        spec = args[0]
        claimed: set[str] = set()
        for key in [
            key
            for key in spec
            if str(key).replace("_", "").lower() == "executioncellid"
        ]:
            value = spec.pop(key)
            if value is not None and value != "":
                claimed.add(str(value))
        cell_id = getattr(self, "_inflight_execute_cell_id", None)
        if isinstance(cell_id, str) and cell_id and claimed <= {cell_id}:
            spec["executionCellId"] = cell_id
        else:
            spec["executionCellId"] = self.UNATTRIBUTED_EXECUTION_CELL

    def _respond(self, frame: dict) -> None:
        """Send one ``host_response``; a worker that died meanwhile is not an error here.

        The host can spend minutes on a call (a sub-agent, a model call, a
        wait). A worker killed in that time has closed its end of the pipe, and
        writing the answer raised ``BrokenPipeError`` out of ``execute``, so the
        Cell failed as an internal error instead of a kernel death (H-1). The
        reader's next read sees the end of the stream and raises
        ``KernelWorkerExited`` with the exit status, as for any other death.
        """
        try:
            self._send(frame)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _service_host_call(self, frame: dict) -> None:
        if frame.pop("no_cell", False):
            with self._serving_no_cell():
                self._service_host_call(frame)
            return
        call_id = frame.get("id")
        method = frame.get("method", "")
        args = frame.get("args", [])
        if self.dispatcher is None:
            self._respond(
                {
                    "type": "host_response",
                    "id": call_id,
                    "error": "no host dispatcher configured",
                }
            )
            return
        try:
            # Inside the try: a malformed frame still gets its one response.
            self._stamp_inflight_execution_cell(method, args)
            bind_generation = getattr(self.dispatcher, "bind_bash_generation", None)
            bind_action = getattr(self.dispatcher, "bind_action_context", None)
            bind_sandbox = getattr(self.dispatcher, "bind_sandbox_status", None)
            action_context = getattr(self, "_active_action_context", None)
            sandbox_status = self.sandbox_status
            if callable(bind_generation) and callable(bind_action):
                with bind_generation(self.authorization_generation):
                    with bind_action(action_context):
                        if callable(bind_sandbox):
                            with bind_sandbox(sandbox_status):
                                data = self.dispatcher(method, args)
                        else:
                            data = self.dispatcher(method, args)
            elif callable(bind_generation):
                # HostDispatcher is shared by the session and can service a
                # main and background worker on different reader threads.  A
                # thread-local binding prevents either worker from borrowing
                # the other's shell capability generation.
                with bind_generation(self.authorization_generation):
                    if callable(bind_sandbox):
                        with bind_sandbox(sandbox_status):
                            data = self.dispatcher(method, args)
                    else:
                        data = self.dispatcher(method, args)
            elif callable(bind_action):
                with bind_action(action_context):
                    if callable(bind_sandbox):
                        with bind_sandbox(sandbox_status):
                            data = self.dispatcher(method, args)
                    else:
                        data = self.dispatcher(method, args)
            elif callable(bind_sandbox):
                with bind_sandbox(sandbox_status):
                    data = self.dispatcher(method, args)
            else:
                data = self.dispatcher(method, args)
            # soft-fail contract: a single-key {"error": msg} return is a
            # soft failure the worker must raise, not a normal result.
            if isinstance(data, dict) and set(data.keys()) == {"error"}:
                self._respond(
                    {"type": "host_response", "id": call_id, "error": data["error"]}
                )
            else:
                self._respond({"type": "host_response", "id": call_id, "data": data})
        except Exception as e:  # noqa: BLE001
            self._respond({"type": "host_response", "id": call_id, "error": str(e)})
        except BaseException as e:
            # K10: a KeyboardInterrupt or SystemExit in the dispatcher still
            # owes the worker its one answer -- it waits for it inside its
            # host-call transaction, holding every later call -- and then
            # goes on, to whoever is stopping this host.
            self._respond(
                {
                    "type": "host_response",
                    "id": call_id,
                    "error": f"the host call was interrupted ({type(e).__name__})",
                }
            )
            raise

    def restart(self) -> None:
        """Tear down the worker and spawn a clean one — a brand-new namespace.

        Used after a mid-task ``pip install`` so freshly installed packages are
        picked up by a fresh process, and to clear a wedged/polluted kernel. The
        caller is responsible for re-running any bootstrap (skill sidecars, etc.)
        against the new process — the ``Kernel`` object itself is reused so all
        references held by the session stay valid.
        """
        # Refused *before* anything is torn down. A remote worker is not this
        # process's to spawn, so this can only ever fail for one -- and it
        # used to fail after closing the transport and bumping the
        # generation, which left the supervisor's slot and the durable
        # `kernel_generations` row pointing at a worker whose socket was
        # already gone, with the exception escaping before
        # `_finish_generation` could record anything. The session's kernel
        # was destroyed by a request that answered 500.
        #
        # The caller's correct move is recovery -- a new epoch, state
        # declared lost -- and it can only make it if the kernel it has is
        # still the one it had.
        if self.transport_factory is not None:
            raise RuntimeError(
                "this worker cannot be respawned in place: it dialled in "
                "from elsewhere, so a new one has to be placed and dial back "
                "in. Recover the session (a new epoch) instead of restarting "
                "its kernel."
            )
        # Teardown belongs to the transport: a local child needs a shutdown
        # frame, a wait, a kill and a reap (a restart that skipped the reap
        # leaked a zombie every time); a remote worker has a socket to close
        # and no pid to signal. Each sequence lives with the thing it is a
        # sequence for.
        try:
            self._transport.close(graceful=True)
        except Exception:  # noqa: BLE001
            pass
        self.authorization_generation = f"kernel:{uuid.uuid4()}"
        try:
            self._proc = self._spawn()
        except Exception as exc:
            from openai4s.kernel.errors import KernelRestartFailed

            raise KernelRestartFailed(
                "the old kernel was cleared but its replacement could not "
                f"start: {exc}"
            ) from exc
        # Every respawn bumps the generation: a lease, a watchdog or an
        # in-flight interrupt naming the previous incarnation has to be
        # refused, and this counter is the whole of how it is refused.
        self._skill_sidecar_capture_failed = False
        self.generation += 1
        if not self._transport.alive():
            # A local respawn that produced a dead child. The remote case is
            # refused at the top of this method, before the old worker is
            # torn down, so reaching here means the fresh local process did
            # not come up.
            from openai4s.kernel.errors import KernelRestartFailed

            raise KernelRestartFailed(
                "the restarted worker is not alive: its process failed to "
                "start or exited immediately"
            )

    def is_alive(self) -> bool:
        return self._transport.alive()

    def _exit_code_after_eof(self) -> int | None:
        """The local worker's exit status once its stdout closed, if known.

        Bounded: EOF normally means the process is exiting, but one that closed
        stdout and kept running must not hold up the cell's failure. A remote
        worker has no local process, so its status is unknown. Under Linux
        bubblewrap ``process`` is bwrap, not the worker; the sandbox reads
        bwrap's 128 + N back to the worker's -N.
        """
        process = getattr(self._transport, "process", None)
        if process is None or not callable(getattr(process, "wait", None)):
            return None
        try:
            code = process.wait(timeout=1.0)
        except Exception:  # noqa: BLE001 - still running, or not ours to reap
            return None
        _kernel_event("kernel.exit", self, reason="eof", returncode=code)
        if not isinstance(code, int):
            return None
        worker_exit_status = getattr(self._sandbox, "worker_exit_status", None)
        return worker_exit_status(code) if callable(worker_exit_status) else code

    def shutdown(self) -> None:
        _kernel_event("kernel.exit", self, reason="shutdown")
        try:
            self._transport.close(graceful=True)
        except Exception:  # noqa: BLE001
            self._transport.kill()
        finally:
            if self._sinks is not None:
                self._sinks.close()
            self._sandbox.close()

    def __enter__(self) -> "Kernel":
        return self

    def __exit__(self, *exc: object) -> None:
        self.shutdown()
