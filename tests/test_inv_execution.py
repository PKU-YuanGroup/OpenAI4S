"""Implicit invariants of execution, the coordinator and the SDK, settled as tests.

P = proven by exhaustive enumeration of the real code over the stated finite
domain; S = searched with Hypothesis (a search, not a proof); C = false, with
the minimal counterexample pinned as a strict xfail. ``OPENAI4S_INV_DEPTH``
raises the bound of the depth-bounded proofs for a longer run.

| id  | class | domain, or the counterexample |
|-----|-------|-------------------------------|
| E01 | P | 36 ladders: the cell thread ends before the timeout, at the interrupt, at the kill or never x delivery x restart outcome x after-restart hook x cancellation x result |
| E02 | P | 9 (timeout, poll) pairs x every pause pattern up to length 5 x cancellation at no iteration or at any of 0..5 (3,969 runs, virtual clock) |
| E03 | P | every 0 <= retained <= seen <= 40 x two prefixes and units, and the documented clamp for seen < retained over -5..5 |
| E04 | P | 5 cell outcomes x stop x shutdown fault x lifetime-exit fault x receipt fault (80 runs): one terminal state, and the Notebook record, the receipt and the job all name it, a lifetime exit that raises included; every sequence of 7 receipt operations up to depth 4 on the real SQLite repository (2,800) |
| E05 | P | every branch of the flush path (nothing pending, timer armed, timer already armed, due by bytes, due by time, failed write, back-off, timer firing, not running, finish) plus one launched job, with recording locks and a hand-fired timer |
| E06 | P | every sequence of 5 launch/finish operations up to depth 4 with the cap at 2 (780), plus 8 concurrent launches |
| E07 | P | 144 spellings (signs, exponents that underflow or overflow, digit runs, underscores, junk): a positive finite value enables the watchdog, kept below `MAX_TIMEOUT_S` (a year) so every budget decreases on each poll; 0, negative, inf and nan disable it; junk keeps 900 |
| C01 | P | every sequence of 13 coordinator operations on one session up to depth 4 (30,940), queue depth 2 |
| C02 | P | the same sequences, per session lifetime (reuse after `cleanup_session` is documented) |
| C03 | P | the same sequences: queue order is submission order and a held ticket runs only through `release_held` |
| S01 | S+C | wire-encoded args x Skill names without surrounding whitespace (S); a Skill named " " loses its attribution (C) |
"""

from __future__ import annotations

import itertools
import json
import math
import os
import sqlite3
import sys
import threading
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from types import SimpleNamespace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.execution import budget as budget_mod
from openai4s.execution import watchdog as watchdog_mod
from openai4s.execution.coordinator import (
    TERMINAL_STATES,
    CoordinatorClosed,
    ExecutionOwner,
    QueueDepthExceeded,
    SessionExecutionCoordinator,
    TicketState,
)
from openai4s.execution.watchdog import WatchdogPolicy, execute_with_watchdog
from openai4s.kernel import background as background_mod
from openai4s.kernel.background import BackgroundExecutor
from openai4s.kernel.errors import KernelRestartFailed
from openai4s.sdk import host as sdk_host
from openai4s.storage import background_execs as receipts_mod
from tests._timing import RENDEZVOUS_TIMEOUT

_DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0)


def _depth(default: int) -> int:
    return max(default, _DEPTH)


def _sequences(ops: tuple, depth: int):
    for length in range(1, depth + 1):
        yield from itertools.product(ops, repeat=length)


# ---------------------------------------------------------------------------
# E01 -- the watchdog restarts a worker only after the cell thread is gone
# ---------------------------------------------------------------------------


class _Cell:
    """The callable the watchdog runs: it ends when released."""

    def __init__(self, outcome: str) -> None:
        self.release = threading.Event()
        self.thread: threading.Thread | None = None
        self.outcome = outcome

    def __call__(self, kernel):  # noqa: ARG002
        self.thread = threading.current_thread()
        self.release.wait(10)
        if self.outcome == "error":
            raise ValueError("cell failed")
        return {"stdout": "done", "error": None}


class _LadderSupervisor:
    """Records each rung, and whether the cell thread was alive at it."""

    def __init__(self, cell: _Cell, *, exit_on: str, delivered: bool, restart: str):
        self.cell = cell
        self.exit_on = exit_on
        self.delivered = delivered
        self.restart = restart
        self.calls: list[tuple[str, bool]] = []

    def _record(self, rung: str) -> None:
        thread = self.cell.thread
        self.calls.append((rung, thread is not None and thread.is_alive()))

    def interrupt_if_current(self, lease):  # noqa: ARG002
        self._record("interrupt")
        if self.exit_on == "interrupt":
            self.cell.release.set()
        return self.delivered

    def kill_if_current(self, lease):  # noqa: ARG002
        self._record("kill")
        if self.exit_on == "kill":
            self.cell.release.set()
        return True

    def abandon_if_current(self, lease):  # noqa: ARG002
        self._record("abandon")
        return True

    def restart_if_current(self, lease, after_restart=None):  # noqa: ARG002
        self._record("restart")
        if self.restart == "fails":
            raise KernelRestartFailed("replacement did not start")
        if self.restart == "refused":
            raise RuntimeError("a remote worker cannot be respawned here")
        if self.restart == "none":
            return None
        return SimpleNamespace(kernel=object())

    def shutdown_if_current(self, lease, **kwargs):  # noqa: ARG002
        self._record("shutdown")
        return True


def _e01_scenarios():
    for cancelled, outcome in itertools.product((False, True), ("result", "error")):
        yield ("before-timeout", True, "lease", None, cancelled, outcome)
        yield ("interrupt", True, "lease", None, cancelled, outcome)
    for delivered, cancelled in itertools.product((True, False), (False, True)):
        yield ("never", delivered, "lease", None, cancelled, "result")
    for delivered, restart, after, cancelled in itertools.product(
        (True, False),
        ("lease", "none", "fails", "refused"),
        (None, "ok", "raises"),
        (False, True),
    ):
        if after is not None and restart != "lease":
            continue
        yield ("kill", delivered, restart, after, cancelled, "result")


def test_e01_the_watchdog_restarts_only_a_worker_whose_cell_thread_ended():
    """P over 36 ladders: the cell thread ends before the timeout, at the
    interrupt, at the kill, or never; the interrupt is delivered or not; the
    restart returns a lease, None, fails or is refused; an after-restart hook
    is absent, succeeds or raises; cancellation or not; a result or an error.
    `restart_if_current` is only ever called while the cell thread is dead;
    after the kill rung exactly one of restart and abandon runs, abandon
    exactly when the thread outlived the kill; neither runs otherwise."""

    scenarios = list(_e01_scenarios())
    assert len(scenarios) == 36
    for exit_on, delivered, restart, after, cancelled, outcome in scenarios:
        cell = _Cell(outcome)
        supervisor = _LadderSupervisor(
            cell, exit_on=exit_on, delivered=delivered, restart=restart
        )
        if exit_on == "before-timeout":
            cell.release.set()
            policy = WatchdogPolicy(timeout_s=0.2, poll_s=0.2)
        else:
            policy = WatchdogPolicy(
                timeout_s=0.002,
                poll_s=0.001,
                interrupt_grace_s=2.0 if exit_on == "interrupt" else 0.005,
                kill_grace_s=2.0 if exit_on == "kill" else 0.005,
            )

        def after_restart(kernel, after=after):  # noqa: ARG001
            if after == "raises":
                raise RuntimeError("bootstrap failed")

        try:
            execute_with_watchdog(
                supervisor,
                SimpleNamespace(kernel=object()),
                cell,
                policy=policy,
                cancelled=lambda cancelled=cancelled: cancelled,
                after_restart=after_restart if after is not None else None,
            )
        except Exception:  # noqa: BLE001 - every ladder ends in some outcome
            pass
        finally:
            cell.release.set()
            if cell.thread is not None:
                cell.thread.join(5)
        scenario = (exit_on, delivered, restart, after, cancelled, outcome)
        rungs = [rung for rung, _ in supervisor.calls]
        assert all(not alive for rung, alive in supervisor.calls if rung == "restart")
        if "kill" in rungs:
            after_kill = rungs[rungs.index("kill") + 1 :]
            assert after_kill.count("restart") + after_kill.count("abandon") == 1
            assert ("abandon" in after_kill) == (exit_on == "never"), scenario
        else:
            assert "restart" not in rungs and "abandon" not in rungs, scenario
        expected_first = [] if exit_on == "before-timeout" else ["interrupt"]
        assert rungs[:1] == expected_first, scenario


# ---------------------------------------------------------------------------
# E02 -- the timeout budget: exact while running, frozen while paused
# ---------------------------------------------------------------------------


class _InterruptRung(Exception):
    pass


class _VirtualThread:
    """A cell thread that never ends. `join` records its wait, and the
    watchdog's `remaining` at that moment, instead of sleeping."""

    joins: list[float] = []
    remaining: list[float] = []

    def __init__(self, target=None, name=None, daemon=None) -> None:  # noqa: ARG002
        pass

    def start(self) -> None:
        pass

    def join(self, timeout=None) -> None:
        _VirtualThread.joins.append(timeout)
        _VirtualThread.remaining.append(sys._getframe(1).f_locals["remaining"])

    def is_alive(self) -> bool:
        return True


class _Probe:
    """Scripted flags for the iteration whose join just returned."""

    def __init__(self, paused: tuple[bool, ...], cancel_at: int | None) -> None:
        self.paused = paused
        self.cancel_at = cancel_at

    def cancelled(self) -> bool:
        return len(_VirtualThread.joins) - 1 == self.cancel_at

    def is_paused(self) -> bool:
        i = len(_VirtualThread.joins) - 1
        return i < len(self.paused) and self.paused[i]


def _raise_interrupt_rung(lease):  # noqa: ARG001
    raise _InterruptRung


def _run_virtual_watchdog(monkeypatch, policy, probe) -> None:
    monkeypatch.setattr(
        watchdog_mod, "threading", SimpleNamespace(Thread=_VirtualThread)
    )
    _VirtualThread.joins = []
    _VirtualThread.remaining = []
    with pytest.raises(_InterruptRung):
        execute_with_watchdog(
            SimpleNamespace(interrupt_if_current=_raise_interrupt_rung),
            SimpleNamespace(kernel=None),
            lambda kernel: None,
            policy=policy,
            cancelled=probe.cancelled,
            paused=probe.is_paused,
        )


_E02_PAIRS = (
    (1.0, 1.0),
    (2.5, 1.0),
    (3.0, 1.0),
    (0.3, 0.1),
    (0.7, 0.25),
    (1.0, 4.0),
    (5.0, 2.0),
    (0.004, 0.0),
    (0.004, -1.0),
)


def test_e02_the_budget_is_spent_only_while_running(monkeypatch):
    """P over 9 (timeout, poll) pairs, polls below the 1 ms floor included,
    x every pause pattern up to length 5 x cancellation at no iteration or
    at any of iterations 0..5 (3,969 runs), on a virtual clock. Without a
    cancellation the interrupt rung is reached once the unpaused waits sum
    to the timeout: within float rounding of it, and never more than one
    (floored) poll past it; paused waits are not counted. A cancellation,
    paused or not, reaches the rung right after the wait it was seen in."""

    patterns = [
        bits for n in range(0, 6) for bits in itertools.product((False, True), repeat=n)
    ]
    runs = 0
    for timeout, poll in _E02_PAIRS:
        floor_poll = max(0.001, poll)
        for paused in patterns:
            for cancel_at in (None, 0, 1, 2, 3, 4, 5):
                probe = _Probe(paused, cancel_at)
                policy = WatchdogPolicy(timeout_s=timeout, poll_s=poll)
                _run_virtual_watchdog(monkeypatch, policy, probe)
                joins = _VirtualThread.joins
                case = (timeout, poll, paused, cancel_at)
                assert all(0 < t <= floor_poll for t in joins), case
                unpaused = [
                    Fraction(t)
                    for i, t in enumerate(joins)
                    if not (i < len(paused) and paused[i])
                ]
                rounding = Fraction(len(joins) * math.ulp(timeout))
                if cancel_at is not None and cancel_at < len(joins):
                    assert len(joins) - 1 == cancel_at, case
                else:
                    spent = sum(unpaused)
                    assert abs(spent - Fraction(timeout)) <= rounding, case
                    assert spent <= Fraction(timeout) + Fraction(floor_poll), case
                runs += 1
    assert runs == len(_E02_PAIRS) * len(patterns) * 7 == 3969


# ---------------------------------------------------------------------------
# E03 -- channel counters
# ---------------------------------------------------------------------------


def test_e03_channel_counters_conserve_and_flag_truncation():
    """P over every 0 <= retained <= seen <= 40 under two prefixes and
    units: dropped = seen - retained >= 0, seen = retained + dropped, and
    truncated iff dropped > 0. For seen < retained (-5..5 squared) the
    documented clamp holds instead: dropped is 0 and nothing is truncated."""

    for seen in range(0, 41):
        for retained in range(0, seen + 1):
            for prefix, unit in (("", "bytes"), ("stdout_", "chars")):
                record = budget_mod.channel_counters(
                    seen=seen, retained=retained, prefix=prefix, unit=unit
                )
                dropped = record[f"{prefix}dropped_{unit}"]
                assert record[f"{prefix}seen_{unit}"] == seen
                assert record[f"{prefix}retained_{unit}"] == retained
                assert dropped >= 0 and seen == retained + dropped
                assert record[f"{prefix}truncated"] is (dropped > 0)
                assert len(record) == 4
    for seen, retained in itertools.product(range(-5, 6), repeat=2):
        if seen < retained:
            record = budget_mod.channel_counters(seen=seen, retained=retained)
            assert record["dropped_bytes"] == 0
            assert record["truncated"] is False


# ---------------------------------------------------------------------------
# E04 -- a background job reaches one terminal state, once
# ---------------------------------------------------------------------------


class _Kernel:
    def __init__(
        self, outcome: str = "done", *, shutdown_raises: bool = False, chunk="out\n"
    ):
        self.outcome = outcome
        self.shutdown_raises = shutdown_raises
        self.chunk = chunk
        self.entered = threading.Event()
        self.release = threading.Event()

    def execute(self, code, origin="agent", on_chunk=None):  # noqa: ARG002
        self.entered.set()
        if on_chunk is not None and self.chunk:
            on_chunk(self.chunk)
        self.release.wait(10)
        if self.outcome == "raises":
            raise RuntimeError("worker exited")
        if self.outcome == "interrupt":
            raise KeyboardInterrupt
        return {
            "done": {"error": None, "interrupted": False},
            "error": {"error": "boom", "interrupted": False},
            "interrupted": {"error": "Interrupted", "interrupted": True},
        }[self.outcome]

    def interrupt(self):
        return None

    def kill_worker(self) -> None:
        self.release.set()

    def shutdown(self) -> None:
        if self.shutdown_raises:
            raise KeyboardInterrupt


class _Receipts:
    def __init__(self, log: list, *, finish_raises: bool = False) -> None:
        self.log = log
        self.finish_raises = finish_raises
        self.refuse_begin = False
        self.begun: list[str] = []

    def begin(self, **kwargs):
        self.begun.append(kwargs["exec_id"])
        self.log.append(("begin", kwargs["exec_id"]))
        if self.refuse_begin:
            raise OSError("disk full")

    def mark_running(self, exec_id, started_at):  # noqa: ARG002
        self.log.append(("mark_running", exec_id))

    def save_output(self, exec_id, text, truncated):  # noqa: ARG002
        self.log.append(("save_output", exec_id))

    def finish(self, exec_id, **kwargs):
        self.log.append(("finish", exec_id, kwargs["status"]))
        if self.finish_raises:
            raise sqlite3.OperationalError("database is locked")

    def prune(self, now):  # noqa: ARG002
        return {}


class _Lifetime:
    def __init__(self, log: list, *, exit_raises: bool) -> None:
        self.log = log
        self.exit_raises = exit_raises

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.log.append(("lifetime_exit",))
        if self.exit_raises:
            raise RuntimeError("admission release failed")
        return False

    def record_background_outcome(self, record):
        self.log.append(("notebook", record["status"]))


def _instrumented_job_class(log: list):
    """The real job, with its status writes and its `finished` recorded."""

    class _RecordingEvent(threading.Event):
        def set(self) -> None:
            log.append(("finished.set",))
            super().set()

    class _Job(background_mod._BackgroundJob):
        def __setattr__(self, name, value):
            if name == "status":
                log.append(("status", value))
            if name == "finished":
                value = _RecordingEvent()
            object.__setattr__(self, name, value)

    return _Job


def _run_background(
    monkeypatch, *, outcome, stop, shutdown_raises, exit_raises, finish_raises
):
    log: list = []
    monkeypatch.setattr(background_mod, "_receipt_prune_last_ms", None)
    monkeypatch.setattr(background_mod, "_BackgroundJob", _instrumented_job_class(log))
    kernel = _Kernel(outcome, shutdown_raises=shutdown_raises)
    executor = BackgroundExecutor(
        lambda: kernel,
        dispatcher=None,
        lifetime_factory=lambda: _Lifetime(log, exit_raises=exit_raises),
        receipts=_Receipts(log, finish_raises=finish_raises),
        clock_ms=lambda: 0,
    )
    launched = executor.launch("work()")
    job = executor._get(launched["exec_id"])
    try:
        assert kernel.entered.wait(5)
        if stop:
            job.stop_requested = True
    finally:
        kernel.release.set()
        assert job.finished.wait(RENDEZVOUS_TIMEOUT)
        job._thread.join(5)
    return log, job


@pytest.mark.stubbed_backend
def test_e04_a_background_job_reaches_one_terminal_state_once(monkeypatch):
    """P over 5 cell outcomes (done, an error, interrupted, the kernel
    raising, KeyboardInterrupt) x stop requested x shutdown raising x the
    lifetime exit raising x the terminal receipt failing (80 runs) through
    the real `launch` and `_run`: the status is written `running` once and
    then exactly one terminal value, which the job keeps; the terminal
    receipt is attempted once, with that value, before `finished` is set;
    `finished` is set exactly once, after the terminal status write."""

    runs = 0
    for outcome, stop, shutdown_raises, exit_raises, finish_raises in itertools.product(
        ("done", "error", "interrupted", "raises", "interrupt"),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
    ):
        log, job = _run_background(
            monkeypatch,
            outcome=outcome,
            stop=stop,
            shutdown_raises=shutdown_raises,
            exit_raises=exit_raises,
            finish_raises=finish_raises,
        )
        case = (outcome, stop, shutdown_raises, exit_raises, finish_raises)
        writes = [i for i, entry in enumerate(log) if entry[0] == "status"]
        statuses = [log[i][1] for i in writes]
        assert len(statuses) == 2 and statuses[0] == "running", (statuses, case)
        terminal = statuses[1]
        assert terminal in ("done", "failed", "interrupted"), case
        assert job.status == terminal
        sets = [i for i, entry in enumerate(log) if entry[0] == "finished.set"]
        finishes = [i for i, entry in enumerate(log) if entry[0] == "finish"]
        assert len(sets) == 1 and len(finishes) == 1, case
        assert finishes[0] < writes[1] < sets[0], case
        assert log[finishes[0]][2] == terminal, case
        runs += 1
    assert runs == 80


@pytest.mark.stubbed_backend
def test_e04_the_notebook_record_names_the_jobs_terminal_status(monkeypatch):
    """P over the same 80 runs: the lifetime is handed the outcome once,
    before it exits (that exit is where it writes the Notebook cell), and
    what it was handed is the job's terminal status and the receipt's --
    a lifetime exit that raises afterwards changes none of them."""

    for outcome, stop, shutdown_raises, exit_raises, finish_raises in itertools.product(
        ("done", "error", "interrupted", "raises", "interrupt"),
        (False, True),
        (False, True),
        (False, True),
        (False, True),
    ):
        log, job = _run_background(
            monkeypatch,
            outcome=outcome,
            stop=stop,
            shutdown_raises=shutdown_raises,
            exit_raises=exit_raises,
            finish_raises=finish_raises,
        )
        case = (outcome, stop, shutdown_raises, exit_raises, finish_raises)
        notebook = [i for i, entry in enumerate(log) if entry[0] == "notebook"]
        exits = [i for i, entry in enumerate(log) if entry[0] == "lifetime_exit"]
        assert [log[i][1] for i in notebook] == [job.status], case
        assert len(exits) == 1 and notebook[0] < exits[0], case
        finish = [entry[2] for entry in log if entry[0] == "finish"]
        assert finish == [job.status], case


_E04_RECEIPT_OPS = (
    "mark_running",
    "save_output",
    "finish-done",
    "finish-failed",
    "finish-launch_failed",
    "prune-other-instance",
    "prune-this-instance",
)


def _receipt_apply(repository, op, step):
    if op == "mark_running":
        repository.mark_running("exec-1", step)
    elif op == "save_output":
        repository.save_output("exec-1", f"out {step}", False)
    elif op.startswith("finish-"):
        repository.finish(
            "exec-1",
            status=op.split("-", 1)[1],
            error=f"error {step}",
            interrupted=False,
            ended_at=2_000 + step,
            output=f"final {step}",
            truncated=False,
        )
    else:
        instance = "other" if op == "prune-other-instance" else "this"
        repository.prune(3_000 + step, current_instance=instance)


def test_e04_a_terminal_receipt_never_changes_again():
    """P over every sequence of the 7 receipt operations (mark_running,
    save_output, three finishes, prune from another and from this daemon)
    up to depth 4 (2,800 sequences) on the real repository over SQLite:
    a row leaves `launching` for `running` only through mark_running; once
    terminal, its status, error, end time and output never change (outputs
    here stay far below the quota whose clearing is the one designed
    exception), and it never returns to launching or running."""

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    receipts_mod.create_background_exec_receipts_schema(conn)
    repository = receipts_mod.BackgroundExecReceiptRepository(
        conn, threading.Lock(), clock_ms=lambda: 1_000
    )

    def row():
        found = conn.execute(
            "SELECT status, error, ended_at, output FROM background_exec_receipts "
            "WHERE exec_id='exec-1'"
        ).fetchone()
        assert found is not None
        return tuple(found)

    depth = _depth(4)
    count = 0
    try:
        for ops in _sequences(_E04_RECEIPT_OPS, depth):
            conn.execute("DELETE FROM background_exec_receipts")
            repository.begin(
                exec_id="exec-1",
                root_frame_id="root",
                frame_id=None,
                owner_user_id=None,
                daemon_instance="this",
                origin="agent",
                code_sha256="0" * 64,
                code_chars=1,
            )
            previous = row()
            for step, op in enumerate(ops):
                _receipt_apply(repository, op, step)
                current = row()
                if previous[0] in receipts_mod.TERMINAL_STATUSES:
                    assert current == previous, (ops, step)
                elif current[0] == receipts_mod.RUNNING != previous[0]:
                    assert op == "mark_running", (ops, step)
                    assert previous[0] == receipts_mod.LAUNCHING
                previous = current
            count += 1
    finally:
        conn.close()
    assert count == sum(len(_E04_RECEIPT_OPS) ** n for n in range(1, depth + 1))


# ---------------------------------------------------------------------------
# E05 -- lock order: _flush_lock before job._lock, no receipt write under it
# ---------------------------------------------------------------------------


class _RecordingLock:
    """A lock that knows which threads hold it, and refuses the wrong order."""

    def __init__(self, name: str, held: dict, violations: list) -> None:
        self._lock = threading.Lock()
        self.name = name
        self._held = held
        self._violations = violations

    def _mine(self) -> set:
        return self._held.setdefault(threading.get_ident(), set())

    def acquire(self, blocking=True, timeout=-1):
        if self.name == "flush" and "job" in self._mine():
            self._violations.append("job._lock held while taking _flush_lock")
            raise AssertionError(self._violations[-1])
        acquired = self._lock.acquire(blocking, timeout)
        if acquired:
            self._mine().add(self.name)
        return acquired

    def release(self) -> None:
        self._mine().discard(self.name)
        self._lock.release()

    __enter__ = acquire

    def __exit__(self, *exc) -> None:
        self.release()


class _LockAuditReceipts:
    def __init__(self, held: dict, violations: list, *, save_raises=False) -> None:
        self.held = held
        self.violations = violations
        self.save_raises = save_raises
        self.calls: list[str] = []

    def _check(self, name: str) -> None:
        if "job" in self.held.get(threading.get_ident(), set()):
            self.violations.append(f"receipts.{name} under job._lock")
        self.calls.append(name)

    def begin(self, **kwargs):  # noqa: ARG002
        self._check("begin")

    def mark_running(self, exec_id, started_at):  # noqa: ARG002
        self._check("mark_running")

    def save_output(self, exec_id, text, truncated):  # noqa: ARG002
        self._check("save_output")
        if self.save_raises:
            raise sqlite3.OperationalError("database is locked")

    def finish(self, exec_id, **kwargs):  # noqa: ARG002
        self._check("finish")

    def prune(self, now):  # noqa: ARG002
        self._check("prune")
        return {}


class _ManualTimer(threading.Thread):
    """`threading.Timer` that fires when the test says so, on its own thread."""

    created: list = []

    def __init__(self, interval, function, args=None, kwargs=None) -> None:
        super().__init__(daemon=True)
        self.interval = interval
        self._fn = function
        self._fn_args = tuple(args or ())
        self._go = threading.Event()
        self._cancelled = False
        _ManualTimer.created.append(self)

    def cancel(self) -> None:
        self._cancelled = True
        self._go.set()

    def fire(self) -> None:
        self._go.set()
        self.join(5)

    def run(self) -> None:
        self._go.wait(10)
        if not self._cancelled:
            self._fn(*self._fn_args)


class _ThreadingWithManualTimer:
    Timer = _ManualTimer

    def __getattr__(self, name):
        return getattr(threading, name)


@pytest.mark.stubbed_backend
def test_e05_the_flush_path_keeps_its_lock_order(monkeypatch):
    """P over every branch of `_maybe_flush` (nothing pending, not due so a
    timer is armed, a timer already armed, due by bytes, due by time, a
    failed write, the degraded back-off, not running), the timer firing on
    its own thread, `peek`, `stdout_so_far`, `_on_chunk`, `_finish_receipt`,
    and one job launched and finished through the real `launch` and `_run`:
    no thread takes `_flush_lock` while holding `job._lock`, and no receipt
    method runs under `job._lock`."""

    clock = {"ms": 0}
    monkeypatch.setattr(
        background_mod, "time", SimpleNamespace(time=lambda: clock["ms"] / 1000.0)
    )
    monkeypatch.setattr(background_mod, "threading", _ThreadingWithManualTimer())
    monkeypatch.setattr(background_mod, "_receipt_prune_last_ms", None)
    monkeypatch.setattr(BackgroundExecutor, "FLUSH_BYTES", 4)
    monkeypatch.setattr(BackgroundExecutor, "FLUSH_INTERVAL_MS", 100)
    held: dict = {}
    violations: list = []

    class _AuditedJob(background_mod._BackgroundJob):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            self._lock = _RecordingLock("job", held, violations)
            self._flush_lock = _RecordingLock("flush", held, violations)

    monkeypatch.setattr(background_mod, "_BackgroundJob", _AuditedJob)
    for degraded in (False, True):
        _ManualTimer.created = []
        clock["ms"] = 0
        receipts = _LockAuditReceipts(held, violations, save_raises=degraded)
        executor = BackgroundExecutor(
            lambda: None, dispatcher=None, receipts=receipts, clock_ms=lambda: 0
        )
        job = _AuditedJob("exec-e05", "work()", persistent=True)
        try:
            executor._maybe_flush(job)  # nothing pending
            job._on_chunk("ab")
            executor._maybe_flush(job)  # 2 < 4 bytes at 0 ms: a timer is armed
            executor._maybe_flush(job)  # that timer is still armed
            assert len(_ManualTimer.created) == 1
            clock["ms"] = 150
            _ManualTimer.created[0].fire()  # due by time, on the timer thread
            job._on_chunk("cdefgh")
            executor._maybe_flush(job)  # due by bytes, or the back-off's timer
            clock["ms"] = 300
            job._on_chunk("i")
            executor._maybe_flush(job)  # due by time
            job.peek()
            job.stdout_so_far()
            job.status = "done"
            executor._maybe_flush(job)  # not running
            executor._finish_receipt(
                job, status="done", error=None, interrupted=False, ended_at=300
            )
        finally:
            for timer in _ManualTimer.created:
                timer.cancel()
                timer.join(5)
        assert receipts.calls.count("save_output") == (2 if degraded else 3)
        assert len(_ManualTimer.created) == (2 if degraded else 1)
        assert job.receipt_degraded is degraded
        assert "finish" in receipts.calls

    receipts = _LockAuditReceipts(held, violations)
    kernel = _Kernel(chunk="abcdefgh")
    executor = BackgroundExecutor(
        lambda: kernel, dispatcher=None, receipts=receipts, clock_ms=lambda: 0
    )
    job = executor._get(executor.launch("work()")["exec_id"])
    try:
        assert kernel.entered.wait(5)
    finally:
        kernel.release.set()
        assert job.finished.wait(5)
        job._thread.join(5)
    assert sorted(receipts.calls[:3]) == ["begin", "mark_running", "save_output"]
    assert "finish" in receipts.calls
    assert violations == []


# ---------------------------------------------------------------------------
# E06 -- never more running background jobs than the cap, no leaked slot
# ---------------------------------------------------------------------------


class _E06Harness:
    def __init__(self, monkeypatch) -> None:
        monkeypatch.setattr(BackgroundExecutor, "MAX_ACTIVE_JOBS", 2)
        monkeypatch.setattr(background_mod, "_receipt_prune_last_ms", None)
        self.kernels: list[_Kernel] = []
        self.mode = "ok"
        self.receipts = _Receipts([])
        self.executor = BackgroundExecutor(
            self._factory, dispatcher=None, receipts=self.receipts, clock_ms=lambda: 0
        )
        self.turns = 0
        self.launched = 0
        self.finished = 0

    def _factory(self):
        if self.mode == "factory-raises":
            raise RuntimeError("spawn failed")
        kernel = _Kernel(chunk="")
        self.kernels.append(kernel)
        if self.mode == "stopped-while-spawning":
            # The turn that launched this cell is stopped mid-spawn.
            self.executor.stop_turn(f"turn-{self.turns}", grace_s=0.0)
        return kernel

    def launch(self, mode: str) -> None:
        self.mode = mode
        self.turns += 1
        self.receipts.refuse_begin = mode == "receipt-refused"
        try:
            self.executor.launch("work()", turn_id=f"turn-{self.turns}")
        except RuntimeError:
            return
        self.launched += 1

    def finish_oldest(self) -> None:
        running = [j for j in self.executor._jobs.values() if j.status == "running"]
        if not running:
            return
        job = running[0]
        job._kernel.release.set()
        assert job.finished.wait(5)
        job._thread.join(5)
        self.finished += 1

    def check(self) -> None:
        running = [j for j in self.executor._jobs.values() if j.status == "running"]
        assert len(running) <= BackgroundExecutor.MAX_ACTIVE_JOBS
        assert len(running) == self.launched - self.finished
        mine = set(self.receipts.begun)
        live = {i for i in background_mod._live_exec_ids if i in mine}
        assert live == {job.exec_id for job in running}

    def close(self) -> None:
        for kernel in self.kernels:
            kernel.release.set()
        self.executor.shutdown(timeout_per_job=5)


_E06_OPS = (
    "ok",
    "factory-raises",
    "receipt-refused",
    "stopped-while-spawning",
    "finish",
)


@pytest.mark.stubbed_backend
def test_e06_running_jobs_never_exceed_the_cap_and_failures_return_slots(
    monkeypatch,
):
    """P over every sequence of 5 operations (a launch; launches that fail
    at the spawn, at the receipt, and because the turn was stopped while
    spawning; finishing the oldest running job) up to depth 4 (780
    sequences) with the cap at 2: after every operation at most 2 jobs run,
    they are exactly the launches that returned and have not finished, and
    only they are registered as live -- no failed launch keeps a slot."""

    depth = _depth(4)
    count = 0
    for ops in _sequences(_E06_OPS, depth):
        harness = _E06Harness(monkeypatch)
        try:
            for op in ops:
                if op == "finish":
                    harness.finish_oldest()
                else:
                    harness.launch(op)
                harness.check()
        finally:
            harness.close()
        count += 1
    assert count == sum(len(_E06_OPS) ** n for n in range(1, depth + 1))


@pytest.mark.stubbed_backend
def test_e06_concurrent_launches_claim_exactly_the_cap(monkeypatch):
    """Eight threads launch at once against a cap of 2: exactly two run."""

    harness = _E06Harness(monkeypatch)
    barrier = threading.Barrier(8)
    outcomes: list[bool] = []
    lock = threading.Lock()

    def launch():
        barrier.wait(5)
        try:
            harness.executor.launch("work()")
            ok = True
        except RuntimeError:
            ok = False
        with lock:
            outcomes.append(ok)

    threads = [threading.Thread(target=launch) for _ in range(8)]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        assert sorted(outcomes) == [False] * 6 + [True] * 2
        running = [j for j in harness.executor._jobs.values() if j.status == "running"]
        assert len(running) == 2
    finally:
        harness.close()


# ---------------------------------------------------------------------------
# E07 -- the watchdog's timeout from the environment
# ---------------------------------------------------------------------------


def _e07_spellings():
    for sign, mantissa, exponent, pad in itertools.product(
        ("", "-", "+"),
        ("0", "1", "0.5", "1_0", "inf", "nan", "infinity"),
        ("", "e5", "e-300", "e-400", "e309"),
        ("", " "),
    ):
        if mantissa in ("inf", "nan", "infinity") and exponent:
            continue
        yield f"{pad}{sign}{mantissa}{exponent}{pad}"
    yield from ("", " ", "abc", "1e", "--1", "0x10")


def _e07_meaning(text: str) -> Decimal | None:
    """The number the spelling denotes, exactly; None when it denotes none."""

    try:
        return Decimal(text.strip())
    except InvalidOperation:
        return None


def _e07_kept_as(meaning: Decimal) -> float:
    """The timeout a positive finite meaning is kept as: the nearest float,
    the smallest positive one where that is 0, and at most the clamp."""

    nearest = float(meaning)
    return min(nearest or math.ulp(0.0), watchdog_mod.MAX_TIMEOUT_S)


def test_e07_every_spelling_follows_its_meaning():
    """P over 144 spellings (signs, padding, underscores, exponents that
    underflow and overflow a float, inf/nan, junk): a positive finite
    timeout enables the watchdog, with the nearest float to it kept
    positive and clamped to ``MAX_TIMEOUT_S``; a non-positive or non-finite
    one disables it; text that is no number keeps 900 s."""

    checked = 0
    for text in _e07_spellings():
        policy = WatchdogPolicy.from_environment({"OPENAI4S_CELL_TIMEOUT": text})
        meaning = _e07_meaning(text)
        if meaning is None:
            assert policy.timeout_s == 900.0 and policy.enabled, text
        else:
            positive = meaning.is_finite() and meaning > 0
            assert policy.enabled == positive, text
            if positive:
                assert policy.timeout_s == _e07_kept_as(meaning), text
        checked += 1
    assert checked == 144


@pytest.mark.parametrize("text", ["1e-400", "1e309", "+0.5e-400", "1_0e309", "9" * 400])
def test_e07_a_positive_finite_timeout_enables_the_watchdog(text):
    meaning = _e07_meaning(text)
    assert meaning is not None and meaning.is_finite() and meaning > 0
    assert WatchdogPolicy.from_environment({"OPENAI4S_CELL_TIMEOUT": text}).enabled


@pytest.mark.parametrize("text", ["1e17", "1e309", "9" * 400, "31536000"])
def test_e07_an_enabled_watchdog_spends_its_budget(monkeypatch, text):
    """However large the timeout, each unpaused poll spends some of it: from
    2**54 s up a one-second poll used to round back to the same budget, so
    the watchdog never fired. The clamp keeps every budget below that."""

    policy = WatchdogPolicy.from_environment({"OPENAI4S_CELL_TIMEOUT": text})
    assert policy.enabled and policy.timeout_s <= watchdog_mod.MAX_TIMEOUT_S
    # Four unpaused one-second polls, then a cancellation ends the run.
    _run_virtual_watchdog(monkeypatch, policy, _Probe((), cancel_at=3))
    seen = _VirtualThread.remaining
    assert len(seen) == 4
    assert all(later < earlier for earlier, later in zip(seen, seen[1:]))


def test_e07_the_bounds_hold_however_the_policy_is_built(monkeypatch):
    """The clamp is the policy's, not only the environment reader's; and a
    timeout that underflowed to the smallest float reaches the interrupt
    rung after its first poll instead of being read as 'off'."""

    assert WatchdogPolicy(timeout_s=1e17).timeout_s == watchdog_mod.MAX_TIMEOUT_S
    assert not WatchdogPolicy(timeout_s=float("inf")).enabled
    tiny = WatchdogPolicy.from_environment({"OPENAI4S_CELL_TIMEOUT": "1e-400"})
    _run_virtual_watchdog(monkeypatch, tiny, _Probe((), cancel_at=None))
    assert len(_VirtualThread.joins) == 1


# ---------------------------------------------------------------------------
# C01, C02, C03 -- the session coordinator
# ---------------------------------------------------------------------------

_AGENT = ExecutionOwner("agent", "a")
_USER = ExecutionOwner("user_repl", "u")
_C_OPS = (
    "submit-agent",
    "submit-user",
    "submit-duplicate",
    "complete",
    "fail",
    "cancel-first",
    "cancel-last",
    "release-held",
    "interrupt",
    "admission-timeout",
    "close-session",
    "cleanup-session",
    "reopen-session",
)


class _CoordinatorRun:
    """One history on one session, with a model of what it may do."""

    def __init__(self) -> None:
        self.coordinator = SessionExecutionCoordinator(max_queue_depth=2)
        self.tickets: list = []
        self.next_id = 0
        # Holding the session object keeps its identity from being reused.
        self.lifetime = None
        self.lifetime_ids: set[str] = set()
        self.terminal: dict[int, TicketState] = {}

    def session(self):
        return self.coordinator._sessions.get("s")

    def _submit(self, owner, execution_id) -> None:
        current = self.session()
        same_lifetime = current is not None and current is self.lifetime
        used = self.lifetime_ids if same_lifetime else set()
        try:
            ticket = self.coordinator.submit(
                "s", owner=owner, execution_id=execution_id
            )
        except ValueError:
            assert execution_id in used  # C02: refused only as a repeat
            return
        except (CoordinatorClosed, QueueDepthExceeded):
            return
        if self.session() is not self.lifetime:
            self.lifetime, self.lifetime_ids = self.session(), set()
        assert execution_id not in self.lifetime_ids  # C02: accepted only once
        self.lifetime_ids.add(execution_id)
        self.tickets.append(ticket)

    def apply(self, op: str) -> None:
        session = self.session()
        queued = list(session.queued) if session is not None else []
        active = session.active if session is not None else None
        held_ids = set(session.held) if session is not None else set()
        held = [t for t in queued if t.execution_id in held_ids]
        if op in ("submit-agent", "submit-user"):
            self.next_id += 1
            owner = _AGENT if op == "submit-agent" else _USER
            self._submit(owner, f"e{self.next_id}")
        elif op == "submit-duplicate":
            if self.tickets:
                self._submit(_USER, self.tickets[-1].execution_id)
        elif op in ("complete", "fail"):
            if active is not None:
                if op == "complete":
                    assert self.coordinator.complete(active)
                else:
                    assert self.coordinator.fail(active, "boom")
        elif op in ("cancel-first", "cancel-last"):
            if queued:
                ticket = queued[0] if op == "cancel-first" else queued[-1]
                assert self.coordinator.cancel_queued(
                    session_id="s", execution_id=ticket.execution_id, owner=ticket.owner
                )
        elif op == "release-held":
            self.coordinator.release_held("s")
        elif op == "interrupt":
            if active is not None:
                self.coordinator.request_interrupt(
                    session_id="s", execution_id=active.execution_id, owner=active.owner
                )
        elif op == "admission-timeout":
            if queued:
                with pytest.raises(TimeoutError):
                    self.coordinator.wait_until_running(queued[0], timeout=0)
        elif op == "close-session":
            self.coordinator.close_session("s")
        elif op == "cleanup-session":
            self.coordinator.cleanup_session("s")
        else:
            closed = session is not None and session.closed
            assert self.coordinator.reopen_session("s") is closed
            assert self.session() is session  # C02: the same lifetime
            assert session is None or not session.closed
        # C03: a held ticket starts running only through release_held.
        for ticket in held:
            if ticket.state is TicketState.RUNNING:
                assert op == "release-held", op

    def check(self) -> None:
        for ticket in self.tickets:
            key = id(ticket)
            if key in self.terminal:
                assert ticket.state is self.terminal[key]  # C01: absorbing
            elif ticket.state in TERMINAL_STATES:
                self.terminal[key] = ticket.state
        running = [t for t in self.tickets if t.state is TicketState.RUNNING]
        assert len(running) <= 1
        session = self.session()
        if session is None:
            assert all(t.state in TERMINAL_STATES for t in self.tickets)
            return
        assert session.active is (running[0] if running else None)
        assert all(t.state is TicketState.QUEUED for t in session.queued)
        assert session.held <= {t.execution_id for t in session.queued}
        # C03: the queue, held tickets included, keeps submission order.
        position = {id(t): i for i, t in enumerate(self.tickets)}
        order = [position[id(t)] for t in session.queued]
        assert order == sorted(order)
        # C01: an idle open session holds back only held tickets.
        if not session.closed and session.active is None:
            assert all(t.execution_id in session.held for t in session.queued)


#: The operations a held queue needs (an agent turn failing with agent work
#: queued behind it), explored deeper than the full set can be.
_C_HELD_OPS = (
    "submit-agent",
    "submit-user",
    "complete",
    "fail",
    "cancel-last",
    "release-held",
)


@pytest.mark.parametrize(
    ("ops", "default_depth", "expected"),
    [(_C_OPS, 4, 30_940), (_C_HELD_OPS, 6, 55_986)],
    ids=["all-13-ops-depth-4", "held-6-ops-depth-6"],
)
def test_c01_c02_c03_the_coordinator_over_every_short_history(
    ops, default_depth, expected
):
    """P over every sequence of the 13 operations (agent and user submits, a
    resubmitted id, complete, fail, cancel the first and the last queued
    ticket, release_held, interrupt, an admission timeout, close, cleanup,
    reopen) on one session with queue depth 2, up to depth 4 (30,940
    sequences);
    and of the 6 operations a held queue needs, up to depth 6 (55,986).
    After every operation: at most one ticket runs and it is
    `session.active`; queued tickets are QUEUED; held ids are queued ids;
    terminal states are absorbing; an idle open session holds back only
    held tickets (C01). Within one session lifetime an id is accepted once
    and refused only as a repeat (C02). The queue keeps submission order
    and a held ticket starts only through `release_held` (C03)."""

    depth = _depth(default_depth)
    count = 0
    for history in _sequences(ops, depth):
        run = _CoordinatorRun()
        for op in history:
            run.apply(op)
            run.check()
        count += 1
    assert count == sum(len(ops) ** n for n in range(1, depth + 1))
    if depth == default_depth:
        assert count == expected


# ---------------------------------------------------------------------------
# S01 -- caller attribution round-trips
# ---------------------------------------------------------------------------


def _attribute_from(skill: str | None, args: list) -> list:
    """The real `attribute_caller`, called from a frame of Skill ``skill``'s
    sidecar module (``<skill>.kernel``), or from no sidecar at all."""

    if skill is None:
        return sdk_host.attribute_caller(args)
    namespace = {
        "__name__": f"{skill}.kernel",
        "attribute_caller": sdk_host.attribute_caller,
        "args": args,
    }
    exec(compile("result = attribute_caller(args)", "<sidecar>", "exec"), namespace)
    return namespace["result"]


_ARGS = st.lists(
    st.one_of(
        st.none(),
        st.integers(),
        st.text(max_size=6),
        st.dictionaries(
            st.text(max_size=8),
            st.one_of(st.none(), st.integers(), st.text(max_size=4)),
            max_size=3,
        ),
    ),
    max_size=4,
)
_SKILL_NAMES = st.text(
    alphabet=st.characters(exclude_characters="./\\", exclude_categories=("Cs",)),
    min_size=1,
    max_size=12,
).filter(lambda name: name == name.strip())


@given(raw=_ARGS, skill=st.none() | _SKILL_NAMES)
def test_s01_attribution_round_trips_through_the_wire(raw, skill):
    """S (a search, not a proof): for SDK arguments as `encode_args` puts
    them on the wire, and a calling Skill named without surrounding
    whitespace (or no Skill), `split_caller_skill` on the JSON the host
    receives returns those arguments and that Skill. The xfail below is the
    whitespace case."""

    wire = sdk_host.encode_args(raw)
    sent = json.loads(json.dumps(_attribute_from(skill, wire)))
    assert sdk_host.split_caller_skill(sent) == (json.loads(json.dumps(wire)), skill)


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="S01: split_caller_skill strips the marker's name, so a sidecar "
    "of a Skill named ' ' is attributed to no Skill (and ' a' to 'a'), and "
    "its manifest no longer narrows the call (sdk/host.py:147-149)",
)
def test_s01_a_whitespace_skill_name_round_trips():
    assert sdk_host.split_caller_skill(_attribute_from(" ", [1])) == ([1], " ")
