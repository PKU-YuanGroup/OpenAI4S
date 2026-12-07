"""Kernel exception types, in a module that imports nothing.

`KernelInterruptUnavailable` has to be catchable by `KernelSupervisor`, and
the supervisor is reachable from `manager` through the watchdog -- so
defining it in `manager` and importing it from `supervisor` closes a cycle
that only fails on the import orders where `manager` happens to be
initialised first. A leaf module is the fix that does not depend on which
module some future caller reaches first.
"""

from __future__ import annotations

__all__ = [
    "KernelBusyError",
    "KernelInterruptUnavailable",
    "KernelProtocolError",
    "KernelRestartFailed",
    "KernelWorkerExited",
]


class KernelBusyError(RuntimeError):
    """The worker protocol is owned by an in-flight cell transaction."""


class KernelProtocolError(RuntimeError):
    """The worker's stream held something the protocol does not allow.

    A response to a request this manager has no record of sending, for one.
    The cell that read it fails with this rather than taking that frame for
    its own answer.
    """


class KernelWorkerExited(RuntimeError):
    """The worker process ended while a cell was running.

    A RuntimeError with the message it always had, so existing callers are
    unchanged. It also carries what a person needs to understand the loss:
    the exit status (`-9`/`137` is a SIGKILL, typically the out-of-memory
    killer) and the stdout the cell had already streamed, which used to be
    discarded with the frame that never arrived.
    """

    def __init__(
        self, message: str, *, exit_code: int | None = None, partial_stdout: str = ""
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.partial_stdout = partial_stdout
        # H-1: set by the Cell service once the failed Cell is recorded, so an
        # agent turn can hand that Cell back to the model instead of failing.
        self.cell_execution: object | None = None


class KernelInterruptUnavailable(RuntimeError):
    """This kernel cannot be interrupted at all — not "the attempt failed".

    A local kernel is interrupted with a signal to a pid we hold. A remote
    one has no pid here, so delivery depends on the allocation having been
    given a signal path; when it was not, there is nothing to try and no
    later attempt that would work. Its own type because every caller of
    `interrupt()` wraps it in `except Exception: pass` -- correctly, for the
    transient errors interruption really is best-effort about -- so a bare
    RuntimeError was swallowed by all of them, and the cancel API answered
    `interrupted: true` for a cell still running on the cluster.
    """


class KernelRestartFailed(RuntimeError):
    """The old local namespace was destroyed but no replacement is usable.

    A remote kernel refuses restart before touching its worker and must not use
    this type. Local restart raises it only after teardown, allowing watchdog
    callers to say variables were cleared without claiming a replacement is
    ready or that cluster work may still be running.
    """
