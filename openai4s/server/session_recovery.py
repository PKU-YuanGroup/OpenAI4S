"""Session lifecycle reconciliation and deterministic idle-kernel sweeping.

This is intentionally a lifecycle foundation, not namespace recovery.  A
generation left live by an older daemon is marked ``abandoned`` and remains
auditable; no code here deserializes objects or claims that memory survived.
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterable, Iterator, Mapping

from openai4s.execution.dependencies import cell_never_ran
from openai4s.process_instance import PROCESS_INSTANCE_ID

#: R1-RUN-8: what a turn the daemon died under says, and each step of it that
#: was still running. Nothing resumes either: the process that ran them is gone.
#: The reason a turn, a step or a card the daemon's restart ended carries.
RESTART_REASON = "daemon_restart"


def interruption_reason(store: Any, root_frame_id: str) -> str | None:
    """Why a failed session's last turn ended, when it was not a failure (R2-21).

    A turn the daemon died under ends ``failed``, as a crashed turn does
    (R1-RUN-8), so a session list showed the red "Failed" of a real error for
    a session that was only interrupted. Its closing line carries
    ``metadata.interrupted``; while that line is the session's newest message
    the row says ``daemon_restart``. A later turn adds its own messages, so
    the mark does not outlive the turn it describes.
    """

    try:
        # R3-RUN-1: one row through an index, not a sort of the session's
        # messages -- the session list asks this of every failed row.
        newest = store.newest_message_head(root_frame_id)
    except Exception:  # noqa: BLE001 - a row is never refused over this mark
        return None
    if not newest or newest.get("role") != "assistant":
        return None
    metadata = newest.get("metadata")
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except ValueError:
            return None
    mark = metadata.get("interrupted") if isinstance(metadata, dict) else None
    reason = mark.get("reason") if isinstance(mark, dict) else None
    return reason if reason == RESTART_REASON else None


RESTART_TURN_TEXT = {
    "en": "The app restarted while this turn was running, so it did not finish.",
    "zh": "本轮运行期间应用重启了，所以本轮没有完成。",
}
RESTART_STEP_TEXT = {
    "en": "The app restarted while this was running; it did not finish.",
    "zh": "运行期间应用重启了；这一步没有完成。",
}
KERNEL_STOPPED_STEP_TEXT = {
    "en": "The kernel was stopped while this was running; it did not finish.",
    "zh": "运行期间内核被停止了；这一步没有完成。",
}
RESTART_STEP_SUMMARY = {
    "en": "Not finished: the app restarted",
    "zh": "未完成：应用已重启",
}
#: R1-RUN-12: the error a recovery attempt the daemon died under ends with.
RESTART_RECOVERY_ERROR = "the app restarted while this recovery was running"


def kernel_idle_ttl(
    environ: Mapping[str, str] | None = None,
    *,
    default: float = 0.0,
) -> float:
    """Return the configured TTL in seconds; zero disables automatic release."""

    source = os.environ if environ is None else environ
    raw = source.get("OPENAI4S_KERNEL_IDLE_TTL")

    def normalize(value: Any) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.0
        return number if math.isfinite(number) and number > 0 else 0.0

    fallback = normalize(default)
    if raw is None or not str(raw).strip():
        return fallback
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return fallback
    return value if math.isfinite(value) and value > 0 else 0.0


class SessionRecoveryService:
    """Own daemon reconciliation, recovery occupancy, and the idle sweeper.

    Every external fact is injected so ``sweep_once`` can be tested without a
    thread, a real kernel, wall-clock sleeps, or a Web server.
    """

    def __init__(
        self,
        *,
        store: Any,
        sessions: Callable[[], Iterable[Any]],
        turn_active: Callable[[str], bool],
        approval_pending: Callable[[str], bool],
        background_active: Callable[[Any], bool],
        release_idle: Callable[[Any, str], bool],
        background_last_activity_ms: Callable[[Any], int | None] | None = None,
        owner_instance_id: str = PROCESS_INSTANCE_ID,
        ttl_s: float | None = None,
        sweep_interval_s: float | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.store = store
        self._sessions = sessions
        self._turn_active = turn_active
        self._approval_pending = approval_pending
        self._background_active = background_active
        self._background_last_activity_ms = background_last_activity_ms or (
            lambda _session: None
        )
        self._release_idle = release_idle
        self.owner_instance_id = owner_instance_id
        self.ttl_s = (
            kernel_idle_ttl()
            if ttl_s is None
            else kernel_idle_ttl({"OPENAI4S_KERNEL_IDLE_TTL": str(ttl_s)})
        )
        self.sweep_interval_s = (
            self._default_interval(self.ttl_s)
            if sweep_interval_s is None
            else max(0.01, sweep_interval_s)
        )
        self._clock = clock or time.time
        self._recovering: set[str] = set()
        # What `reconcile_startup` did to Auto Mode, kept for diagnostics: one
        # entry per orphaned run, naming the terminal it reached.
        self.reconciled_auto_mode_runs: list[dict[str, Any]] = []
        # A candidate can commit one transaction before its Auto Mode run. A
        # process death in that gap has no run for the ledger sweep to find, so
        # the exact message/delivery recovery is projected separately.
        self.reconciled_auto_mode_candidates: list[dict[str, Any]] = []
        # R1-REV-6: how many review/question cards start-up settled.
        self.settled_waits = 0
        # R1-RUN-12: the recovery attempts start-up ended, one entry each.
        self.settled_recoveries: list[dict[str, Any]] = []
        # R1-RUN-15: old workers whose pid still answered, listed, not stopped.
        self.leftover_workers: list[dict[str, Any]] = []
        # R1-RUN-18: the Cells the restart killed, now in the execution log.
        self.restart_logged_cells: list[str] = []
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @staticmethod
    def _default_interval(ttl_s: float) -> float:
        return min(60.0, max(1.0, ttl_s / 4.0 if ttl_s else 60.0))

    def reconcile_startup(self) -> int:
        """Mark only older-daemon live rows abandoned, never recovered."""

        now = self.now_ms()
        try:
            left_live = list(
                self.store.live_kernel_generations_elsewhere(
                    owner_instance_id=self.owner_instance_id
                )
            )
        except Exception:  # noqa: BLE001 — boot must not fail on this
            left_live = []
        generations = self.store.abandon_live_kernel_generations(
            owner_instance_id=self.owner_instance_id,
            reason="daemon_restart",
            ended_at=now,
        )
        abandon_attempts = getattr(
            self.store, "abandon_incomplete_execution_attempts", None
        )
        if callable(abandon_attempts):
            abandon_attempts(
                owner_instance_id=self.owner_instance_id,
                finished_at=now,
            )
        try:
            self.restart_logged_cells = self._log_restart_killed_cells()
        except Exception:  # noqa: BLE001 — boot must not fail on this
            self.restart_logged_cells = []
        # Same reasoning as the kernel generations above: a turn cannot outlive
        # the daemon that started it, so anything still `executing` here was
        # left behind by a previous process and nothing is going to finish it.
        pause_plans = getattr(self.store, "pause_orphaned_executing_plans", None)
        if callable(pause_plans):
            pause_plans()
        # And the same again for Auto Mode. A run left in `running`,
        # `candidate`, `reviewing` or `repairing` is not terminal, so
        # `start_run` refuses every later turn on that branch with "already has
        # a recovery-required active run" -- which the shadow caller swallows,
        # leaving Auto Mode silently dead for the session with nothing that
        # would ever clear the row. The repository closes each stranded phase
        # through its own completion method and seals a `review_unavailable` /
        # `daemon_restart` terminal, so nothing already committed is re-run.
        reconcile_auto_mode = getattr(
            self.store, "reconcile_orphaned_auto_mode_runs", None
        )
        if callable(reconcile_auto_mode):
            # Per-run failures are already absorbed into the returned outcomes,
            # so what is left here is a store-level fault. Boot must survive it
            # rather than take the whole daemon down with Auto Mode.
            try:
                self.reconciled_auto_mode_runs = list(
                    reconcile_auto_mode(
                        owner_instance_id=self.owner_instance_id, now=now
                    )
                )
            except Exception:  # noqa: BLE001 — boot must not fail on this
                self.reconciled_auto_mode_runs = []
        reconcile_candidates = getattr(
            self.store, "reconcile_orphaned_auto_mode_candidates", None
        )
        if callable(reconcile_candidates):
            try:
                self.reconciled_auto_mode_candidates = list(
                    reconcile_candidates(now=now)
                )
            except Exception:  # noqa: BLE001 — isolate optional boot recovery
                self.reconciled_auto_mode_candidates = []
        # R1-REV-6: and the waits a turn left on screen. A review, a question
        # or findings handed back to a follow-up were held by this process
        # alone, so nothing would ever settle their cards.
        try:
            self.settled_waits = self._settle_interrupted_waits()
        except Exception:  # noqa: BLE001 — boot must not fail on this
            self.settled_waits = 0
        try:
            self.settled_recoveries = self._settle_recovery_journal(now)
        except Exception:  # noqa: BLE001 — boot must not fail on this
            self.settled_recoveries = []
        try:
            self.leftover_workers = self._record_leftover_workers(left_live)
        except Exception:  # noqa: BLE001 — boot must not fail on this
            self.leftover_workers = []
        return generations

    @staticmethod
    def _record_leftover_workers(rows: list[Any]) -> list[dict[str, Any]]:
        """R1-RUN-15: name the old workers that may still run. Stop none.

        A Python worker exits by itself once its manager is gone
        (kernel/worker.py `_watch_manager`). A single-threaded R worker runs
        its Cell to the end first, and a Cell may never end. The generation
        row keeps only a pid and the daemon's own clock, and a pid can be
        reused, so nothing here proves the process is the old worker:
        signalling it could stop an unrelated program. A pid that answers is
        listed here and on stderr (the daemon log the support bundle reads),
        for the operator to check.
        """

        if os.name != "posix":  # os.kill(pid, 0) terminates on Windows
            return []
        found: list[dict[str, Any]] = []
        for row in rows:
            pid = row.get("worker_pid")
            if type(pid) is not int or pid <= 1:
                continue
            try:
                os.kill(pid, 0)
            except OSError:  # gone, or another user's: not this daemon's worker
                continue
            entry = {
                "generation_id": row.get("generation_id"),
                "root_frame_id": row.get("root_frame_id"),
                "language": row.get("language"),
                "worker_pid": pid,
                "stopped": False,
                "reason": "identity_unproven",
            }
            found.append(entry)
            print(
                f"[openai4s] a {entry['language']} kernel worker from before the "
                f"restart may still be running: pid {pid}, session "
                f"{entry['root_frame_id']}. It was not stopped, because a pid "
                "alone does not prove it is the same process.",
                file=sys.stderr,
                flush=True,
            )
        return found

    def _settle_recovery_journal(self, now: int) -> list[dict[str, Any]]:
        """R1-RUN-12: end the recovery attempts no process is running any more.

        The journal is the only record of a recovery, and only the process
        that ran it appends to it. An attempt whose newest event is a running
        phase (replaying, validating, ...) was the dead daemon's: left as it
        is, the card says it is still running and every recovery action stays
        disabled for good. It ends with a terminal ``restore: failed`` event
        whose detail names ``reason: daemon_restart``, so retry and a fresh
        restart are offered. A workspace revert is left alone: its own
        barrier setting already reports it as recoverable work.

        R1-RUN-13: an attempt that finished (``active``) published a kernel
        that went with the old process. It gets ``release: completed``
        (``reason: daemon_restart``) and reads ``ended``: restore and a
        fresh restart are offered, and the next Cell starts a fresh kernel.
        """

        from openai4s.server.recovery_control import RUNNING_STATES, journal_state

        latest = getattr(self.store, "latest_recovery_events", None)
        if not callable(latest):
            return []
        settled: list[dict[str, Any]] = []
        for row in latest():
            state = journal_state([row])
            if row.get("phase") == "revert_workspace":
                continue
            if state in RUNNING_STATES:
                phase, status, settled_as = "restore", "failed", "failed"
                detail = {"reason": "daemon_restart", "error": RESTART_RECOVERY_ERROR}
            elif state == "active":
                phase, status, settled_as = "release", "completed", "ended"
                detail = {"reason": "daemon_restart"}
            else:
                continue
            self.store.append_recovery_event(
                recovery_id=str(row["recovery_id"]),
                root_frame_id=str(row["root_frame_id"]),
                branch_id=str(row["branch_id"]),
                source_generation_id=row.get("source_generation_id"),
                candidate_generation_id=row.get("candidate_generation_id"),
                phase=phase,
                status=status,
                detail=detail,
                created_at=now,
            )
            settled.append(
                {
                    "recovery_id": str(row["recovery_id"]),
                    "root_frame_id": str(row["root_frame_id"]),
                    "branch_id": str(row["branch_id"]),
                    "state": state,
                    "settled_as": settled_as,
                    "reason": "daemon_restart",
                }
            )
        return settled

    def ended_with_kernel(
        self, result: Mapping[str, Any] | None, root_frame_id: str, *, app: bool
    ) -> Mapping[str, Any] | None:
        """How a Cell is logged while its kernel is being stopped with it.

        An interrupt alone says that the kernel went on, with whatever the Cell had
        done by then in its variables. The recovery recipe tells the two apart by
        these words. One that had not started keeps the words that say so.
        """

        ended = {**(result or {}), "status": "interrupted"}
        if not ended.get("interrupted") or cell_never_ran(ended):
            return result
        from openai4s.host.contact_ask import session_language

        lang = "zh" if session_language(self.store, root_frame_id) == "zh" else "en"
        text = RESTART_STEP_TEXT if app else KERNEL_STOPPED_STEP_TEXT
        return {**(result or {}), "error": text[lang]}

    def _log_restart_killed_cells(self) -> list[str]:
        """R1-RUN-18: log each Cell the dead daemon was still running.

        A Cell gets its execution-log row only when its kernel returns, so one
        still running at the kill -- a long computation, or one blocked on an
        approval card -- had none, and the conversation, the Notebook and the
        execution log, all drawn from that log, showed nothing of it; only the
        Action Ledger kept its code. Each is logged ``interrupted`` at the
        revision it reserved, with R1-RUN-8's words in the session's language.
        """

        from openai4s.host.contact_ask import session_language

        restart_cells = getattr(self.store, "restart_abandoned_cells", None)
        if not callable(restart_cells):
            return []
        logged: list[str] = []
        for cell in restart_cells(owner_instance_id=self.owner_instance_id):
            root = cell["root_frame_id"]
            frame = self.store.get_frame(root) or {}
            lang = "zh" if session_language(self.store, root) == "zh" else "en"
            revision = cell["state_revision"]
            try:
                self.store.log_cell(
                    frame_id=root,
                    root_frame_id=root,
                    code=cell["code"],
                    result={
                        "id": cell["producing_cell_id"],
                        "error": RESTART_STEP_TEXT[lang],
                        "interrupted": True,
                    },
                    origin=cell["origin"],
                    cell_seq=revision,
                    cell_index=revision,
                    state_revision=revision,
                    project_id=str(frame.get("project_id") or "default"),
                    kernel_id=cell["language"],
                    language=cell["language"],
                    generation_id=cell["generation_id"],
                )
            except Exception:  # noqa: BLE001 — one bad row must not stop the rest
                continue
            logged.append(cell["producing_cell_id"])
        return logged

    def _settle_interrupted_waits(self) -> int:
        """Settle the review and question cards of turns no process runs now.

        Only sessions still marked as working or waiting are read; a session
        that was waiting on its user is marked ``cancelled``, which is what a
        graceful stop leaves.

        R1-RUN-8: and a session still marked working whose newest turn never
        ended in its Action Ledger had a turn the dead process was running.
        It ends ``failed``, as a crashed turn does --
        never ``done`` -- with a closing line saying the app restarted; its
        sub-agents' frames end ``stopped`` (the delegation record's own word
        for a restart); every step still running in any of them is closed
        with the same reason. A paused plan, an approval a person can still
        decide, and the kernel's own recovery state are not touched: each of
        those resumes through its own control.
        """

        from openai4s.host.contact_ask import session_language
        from openai4s.host.questions import AWAITING_USER_RESPONSE
        from openai4s.host.questions import settle_after_restart as settle_question
        from openai4s.server.reviews import settle_after_restart as settle_review
        from openai4s.server.reviews import settle_background_reviews

        # A review finished after its turn holds its card open in a session
        # marked done, which the sweep below never reads.
        settled = settle_background_reviews(
            self.store, lambda frame_id: session_language(self.store, frame_id)
        )
        browse = getattr(self.store, "browse_frames", None)
        if not callable(browse):
            return settled
        for status in ("processing", AWAITING_USER_RESPONSE):
            before = None
            while True:
                frames = browse(
                    project_id="all", status=status, limit=200, before=before
                )
                for frame in frames:
                    frame_id = str(frame["frame_id"])
                    language = session_language(self.store, frame_id)
                    lang = "zh" if language == "zh" else "en"
                    branch = (
                        self._open_turn_branch(frame_id)
                        if status == "processing"
                        else None
                    )
                    turn_left = branch is not None
                    members = [frame_id]
                    if turn_left:
                        members += [
                            str(row["frame_id"])
                            for row in self.store.list_session_frames(frame_id)
                            if row["frame_id"] != frame_id
                            and row.get("status") == "processing"
                        ]
                    ended = turn_left or status == AWAITING_USER_RESPONSE
                    for member in members:
                        start = 0
                        while True:
                            steps = self.store.list_steps(member, start=start)
                            for step in steps:
                                if step.get("kind") == "review":
                                    settled += settle_review(self.store, step, language)
                                elif step.get("kind") == "question":
                                    settled += settle_question(
                                        self.store, step, language
                                    )
                                elif ended and step.get("status") == "running":
                                    self.store.update_step(
                                        str(step["step_id"]),
                                        status="cancelled",
                                        output={
                                            "error": RESTART_STEP_TEXT[lang],
                                            "reason": "daemon_restart",
                                        },
                                        summary=RESTART_STEP_SUMMARY[lang],
                                    )
                                    settled += 1
                            if len(steps) < 800:
                                break
                            start += len(steps)
                    if status == AWAITING_USER_RESPONSE:
                        self.store.update_frame(frame_id, status="cancelled")
                    elif turn_left:
                        for child in members[1:]:
                            self.store.update_frame(child, status="stopped")
                        self.store.add_message(
                            root_frame_id=frame_id,
                            branch_id=branch,
                            role="assistant",
                            content=RESTART_TURN_TEXT[lang],
                            frame_id=frame_id,
                            # R2-21: what the session's row is told apart by.
                            metadata={"interrupted": {"reason": RESTART_REASON}},
                        )
                        self.store.update_frame(frame_id, status="failed")
                if len(frames) < 200:
                    break
                before = (int(frames[-1]["created_at"] or 0), frames[-1]["frame_id"])
        return settled

    def _open_turn_branch(self, root_frame_id: str) -> str | None:
        """R1-RUN-8: the active branch, when its newest turn never ended.

        Every turn's Action Ledger ends with a ``terminal`` group (completed,
        failed or cancelled); the turn a killed daemon was running has none.
        A frame marked ``processing`` without that evidence -- ``new_frame``'s
        default status, a ledger-less import -- is not taken for one.
        """

        branch = self.store.active_session_branch(root_frame_id) or root_frame_id
        ordinal = self.store.latest_action_group_ordinal(
            root_frame_id, branch_id=branch
        )
        if ordinal is None:
            return None
        newest = self.store.list_action_groups(
            root_frame_id,
            branch_id=branch,
            after_ordinal=ordinal - 1,
            limit=1,
            include_events=False,
        )
        if not newest or not newest[0].get("turn_id"):
            return None
        ended = self.store.list_action_groups(
            root_frame_id,
            branch_id=branch,
            turn_id=str(newest[0]["turn_id"]),
            kind="terminal",
            limit=1,
            include_events=False,
        )
        return None if ended else branch

    def start(self) -> bool:
        """Start one explicit sweeper thread when TTL release is enabled."""

        with self._lock:
            if self.ttl_s <= 0 or (
                self._thread is not None and self._thread.is_alive()
            ):
                return False
            self._stop.clear()
            thread = threading.Thread(
                target=self._run,
                name="openai4s-kernel-idle-sweeper",
                daemon=True,
            )
            self._thread = thread
            thread.start()
            return True

    def stop(self, timeout: float = 5.0) -> None:
        """Stop the sweeper explicitly; safe before start and after stop."""

        self._stop.set()
        with self._lock:
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, timeout))
        with self._lock:
            if self._thread is thread and (thread is None or not thread.is_alive()):
                self._thread = None

    close = stop

    @property
    def running(self) -> bool:
        with self._lock:
            return bool(self._thread and self._thread.is_alive())

    def now_ms(self) -> int:
        return int(self._clock() * 1000)

    def touch(
        self,
        session: Any,
        language: str | None = None,
        *,
        state: str | None = None,
        at_ms: int | None = None,
    ) -> int:
        return int(
            session.kernels.touch(
                language,
                state=state,
                at_ms=self.now_ms() if at_ms is None else at_ms,
            )
        )

    def begin_recovery(self, session: Any) -> None:
        root_frame_id = str(session.root_frame_id)
        with self._lock:
            self._recovering.add(root_frame_id)
        self.touch(session, state="recovering")

    def end_recovery(self, session: Any) -> None:
        root_frame_id = str(session.root_frame_id)
        self.touch(session, state="active")
        with self._lock:
            self._recovering.discard(root_frame_id)

    @contextmanager
    def recovery_scope(self, session: Any) -> Iterator[None]:
        self.begin_recovery(session)
        try:
            yield
        finally:
            self.end_recovery(session)

    def is_recovering(self, root_frame_id: str) -> bool:
        with self._lock:
            return root_frame_id in self._recovering

    def blocked(self, session: Any) -> bool:
        root_frame_id = str(session.root_frame_id)
        return bool(
            self._turn_active(root_frame_id)
            or self._approval_pending(root_frame_id)
            or self._background_active(session)
            or self.is_recovering(root_frame_id)
        )

    def idle_expired(self, session: Any, *, now_ms: int | None = None) -> bool:
        """Re-evaluate TTL against the latest activity for barrier race checks."""

        if self.ttl_s <= 0:
            return False
        now = self.now_ms() if now_ms is None else int(now_ms)
        live = [
            state for state in session.kernels.status().values() if state.get("alive")
        ]
        if not live:
            return False
        background_at = self._background_last_activity_ms(session)
        if background_at is not None:
            recorded = max(int(state.get("last_activity_at") or 0) for state in live)
            if background_at > recorded:
                self.touch(session, at_ms=background_at)
                live = [
                    state
                    for state in session.kernels.status().values()
                    if state.get("alive")
                ]
        observed: list[int] = []
        for state in live:
            value = state.get("last_activity_at")
            if value is None:
                value = state.get("started_at")
            observed.append(now if value is None else int(value))
        last_activity = max(observed)
        return last_activity < now - int(self.ttl_s * 1000)

    def sweep_once(self) -> list[str]:
        """Release eligible sessions once and return their root frame IDs."""

        if self.ttl_s <= 0:
            return []
        now = self.now_ms()
        released: list[str] = []
        for session in list(self._sessions()):
            if not self.idle_expired(session, now_ms=now) or self.blocked(session):
                continue
            if self._release_idle(session, "idle_ttl"):
                released.append(str(session.root_frame_id))
        return released

    def _run(self) -> None:
        while not self._stop.wait(self.sweep_interval_s):
            try:
                self.sweep_once()
            except Exception:  # noqa: BLE001 — one sweep cannot kill the daemon
                continue


__all__ = [
    "PROCESS_INSTANCE_ID",
    "SessionRecoveryService",
    "kernel_idle_ttl",
]
