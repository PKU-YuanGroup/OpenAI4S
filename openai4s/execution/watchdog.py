"""Protocol-neutral timeout recovery for one supervised kernel cell.

The watchdog knows nothing about Web sessions, stores, artifacts, or task
completion.  It runs one callable against a frozen ``KernelLease`` and applies
the namespace-preserving interrupt -> exact kill -> restart/abandon ladder.
"""

from __future__ import annotations

import math
import os
import threading
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping, TypeVar

from openai4s.execution.coordinator import ExecutionCancelled
from openai4s.kernel.errors import KernelRestartFailed
from openai4s.kernel.supervisor import KernelLease, KernelSupervisor

T = TypeVar("T")
Flag = Callable[[], bool]


def _never() -> bool:
    return False


class KernelNotResetTimeout(TimeoutError):
    """A cell was stopped, but its worker was not respawned.

    A `TimeoutError` subclass so every existing `except TimeoutError` keeps
    catching it; a distinct type so the surfaces that tell a user what
    happened to their variables can tell the two apart.
    """


class KernelResetUnavailableTimeout(TimeoutError):
    """The timed-out namespace was cleared, but its replacement is unusable.

    This is distinct from :class:`KernelNotResetTimeout`: the old local worker
    was destroyed, so no cluster allocation may still be running the cell, but
    bootstrap failed and the replacement was detached rather than left ready.
    """


class KernelCancellation(ExecutionCancelled):
    """Cancellation needed a hard stop and reset the local namespace."""


class KernelNotResetCancellation(KernelCancellation):
    """Cancellation stopped waiting here, but could not reset the worker."""


class KernelResetUnavailableCancellation(KernelCancellation):
    """Cancellation cleared the old namespace but replacement bootstrap failed."""


#: The longest cell timeout the watchdog keeps: a year. A longer one, however
#: written, is this. Far below 2**43 s, from where `remaining -= poll` (a
#: poll is at least 1 ms) can round back to `remaining`, so a budget this
#: size still runs out; above 2**54 s a one-second poll never spent any.
MAX_TIMEOUT_S = 365 * 24 * 3600.0


@dataclass(frozen=True)
class WatchdogPolicy:
    """Timing policy for a long-running persistent-kernel cell.

    ``timeout_s`` (``OPENAI4S_CELL_TIMEOUT``, 900 s by default): a positive
    value enables the watchdog, clamped to ``MAX_TIMEOUT_S``; 0, a negative
    value, ``inf`` or ``nan`` disables it; text that is no number keeps 900.
    """

    timeout_s: float = 900.0
    poll_s: float = 1.0
    interrupt_grace_s: float = 10.0
    kill_grace_s: float = 10.0

    def __post_init__(self) -> None:
        if math.isfinite(self.timeout_s) and self.timeout_s > MAX_TIMEOUT_S:
            object.__setattr__(self, "timeout_s", MAX_TIMEOUT_S)

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        poll_s: float = 1.0,
        interrupt_grace_s: float = 10.0,
        kill_grace_s: float = 10.0,
    ) -> "WatchdogPolicy":
        source = os.environ if environ is None else environ
        raw = source.get("OPENAI4S_CELL_TIMEOUT", "900") or 900
        try:
            timeout_s = float(raw)
        except (TypeError, ValueError):
            timeout_s = 900.0
        else:
            if timeout_s == 0.0 or math.isinf(timeout_s):
                # E07: `1e-400` reads as 0.0 and `1e309` as inf, the two
                # spellings of "disabled", though each names a positive,
                # finite number of seconds. Read what the text says.
                timeout_s = _positive_finite_meaning(str(raw), timeout_s)
        return cls(
            timeout_s=timeout_s,
            poll_s=poll_s,
            interrupt_grace_s=interrupt_grace_s,
            kill_grace_s=kill_grace_s,
        )

    @property
    def enabled(self) -> bool:
        return math.isfinite(self.timeout_s) and self.timeout_s > 0


def _positive_finite_meaning(text: str, parsed: float) -> float:
    """``parsed`` (0.0 or inf) unless ``text`` names a positive finite number.

    Then the nearest positive float to it: the smallest one for a value that
    underflowed, ``MAX_TIMEOUT_S`` (the clamp) for one that overflowed.
    """

    try:
        exact = Decimal(text.strip())
    except (InvalidOperation, ValueError):
        return parsed
    if not exact.is_finite() or exact <= 0:
        return parsed
    return math.ulp(0.0) if parsed == 0.0 else MAX_TIMEOUT_S


def execute_with_watchdog(
    supervisor: KernelSupervisor,
    lease: KernelLease,
    run: Callable[[Any], T],
    *,
    policy: WatchdogPolicy,
    cancelled: Flag = _never,
    paused: Flag = _never,
    after_restart: Callable[[Any], None] | None = None,
    thread_name: str | None = None,
) -> T:
    """Run one exact lease and recover a worker that stops producing frames.

    ``paused`` freezes the timeout budget while a human permission decision is
    pending. Cancellation still cuts through a pause. A hard recovery raises a
    timeout- or cancellation-specific exception according to what triggered
    it; a successful SIGINT may return the cell's normal interrupted result so
    the caller can persist it before observing cancel.
    """
    kernel = lease.kernel
    if not policy.enabled:
        return run(kernel)

    box: dict[str, Any] = {}

    def invoke() -> None:
        try:
            box["result"] = run(kernel)
        except BaseException as error:  # noqa: BLE001 — relay on the owner thread
            box["error"] = error

    worker = threading.Thread(target=invoke, name=thread_name, daemon=True)
    worker.start()
    remaining = policy.timeout_s
    poll_s = max(0.001, policy.poll_s)
    cancellation_triggered = False
    while remaining > 0:
        slice_s = min(remaining, poll_s)
        worker.join(slice_s)
        if not worker.is_alive():
            return _completed(box)
        if _flag(cancelled):
            cancellation_triggered = True
            break
        if _flag(paused):
            continue
        remaining -= slice_s

    delivered = supervisor.interrupt_if_current(lease)
    # The grace period exists for a worker that is unwinding. A stop that
    # reached nobody has nothing to unwind, so waiting it out is ten seconds of
    # the user's cell still running before the ladder reaches the rung that can
    # actually end it. The return value said "delivered" for both cases until
    # the sandbox's own verdict started reaching it.
    worker.join(max(0.0, policy.interrupt_grace_s if delivered else 0.0))
    if not worker.is_alive():
        if "error" in box:
            if cancellation_triggered:
                raise KernelCancellation(
                    "cell was cancelled and stopped during interrupt"
                ) from box["error"]
            raise box["error"]
        if "result" in box:
            return box["result"]
        return {
            "stdout": "",
            "stderr": "",
            "error": (
                "cell interrupted after cancellation"
                if cancellation_triggered
                else f"cell interrupted after exceeding {int(policy.timeout_s)}s"
            ),
        }

    supervisor.kill_if_current(lease)
    worker.join(max(0.0, policy.kill_grace_s))
    # Whether the ladder actually finished. It was assumed, and the assumption
    # is false for a worker this daemon did not spawn: `kill_if_current` drops
    # a remote worker's *socket*, `restart()` refuses to respawn something that
    # dialled in from elsewhere, and the refusal was swallowed one line below.
    # The message then told the user their kernel had been reset and their
    # variables cleared, while the interpreter was untouched on a compute node
    # and the cell was very possibly still running there. Reporting a reset
    # that did not happen is worse than reporting a timeout, because the user
    # stops looking for the work.
    was_reset = False
    replacement_unavailable = False
    if worker.is_alive():
        supervisor.abandon_if_current(lease)
    else:
        try:
            restarted = supervisor.restart_if_current(lease)
            was_reset = restarted is not None
            if restarted is not None and after_restart is not None:
                try:
                    after_restart(restarted.kernel)
                except Exception:
                    supervisor.shutdown_if_current(restarted)
                    replacement_unavailable = True
        except KernelRestartFailed:
            # Local restart tears down the old namespace before spawning its
            # replacement. A spawn/generation failure is therefore a reset
            # that left no usable worker, not the remote/no-reset case whose
            # warning says cluster work may still be running.
            supervisor.shutdown_if_current(
                lease,
                reason="watchdog_restart_failed",
                terminal_state="crashed",
            )
            replacement_unavailable = True
        except Exception:  # noqa: BLE001 — remote/no-reset stays distinguishable
            pass
    if replacement_unavailable:
        if cancellation_triggered:
            raise KernelResetUnavailableCancellation(
                "cell cancellation required a hard stop; the old kernel was "
                "reset and its variables were cleared, but the replacement "
                "failed to initialize and is unavailable. Retry to start a "
                "fresh kernel."
            )
        raise KernelResetUnavailableTimeout(
            f"cell exceeded {int(policy.timeout_s)}s with no result and was "
            "stopped; the old kernel was reset and its variables were cleared, "
            "but the replacement failed to initialize and is unavailable. "
            "Retry to start a fresh kernel, break the work into smaller steps, "
            "or raise OPENAI4S_CELL_TIMEOUT."
        )
    if was_reset:
        if cancellation_triggered:
            raise KernelCancellation(
                "cell cancellation required a hard stop; the kernel was reset "
                "and variables from earlier cells were cleared."
            )
        raise TimeoutError(
            f"cell exceeded {int(policy.timeout_s)}s with no result and was "
            "stopped; the kernel was reset (variables from earlier cells were "
            "cleared). Break the work into smaller steps, or raise "
            "OPENAI4S_CELL_TIMEOUT."
        )
    if cancellation_triggered:
        raise KernelNotResetCancellation(
            "cell was cancelled and stopped here, but its worker could not be "
            "reset from this daemon. If the session runs on a cluster the work "
            "may still be running on its allocation; recover or release the "
            "session rather than assuming it stopped."
        )
    raise KernelNotResetTimeout(
        f"cell exceeded {int(policy.timeout_s)}s with no result and was stopped "
        "here, but its worker could not be reset from this daemon. If the "
        "session runs on a cluster the work may still be running on its "
        "allocation; recover or release the session rather than assuming it "
        "stopped. Break the work into smaller steps, or raise "
        "OPENAI4S_CELL_TIMEOUT."
    )


def _completed(box: dict[str, Any]) -> Any:
    if "error" in box:
        raise box["error"]
    return box["result"]


def _flag(probe: Flag) -> bool:
    try:
        return bool(probe())
    except Exception:  # noqa: BLE001 — a telemetry probe cannot strand a reader
        return False


__all__ = [
    "KernelCancellation",
    "KernelNotResetCancellation",
    "KernelNotResetTimeout",
    "KernelResetUnavailableCancellation",
    "KernelResetUnavailableTimeout",
    "WatchdogPolicy",
    "execute_with_watchdog",
]
