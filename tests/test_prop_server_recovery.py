"""Property tests for what a daemon start settles in the recovery journal.

Only the process that runs a kernel recovery appends to its journal, so an
attempt a dead daemon left mid-flight, or a finished attempt whose kernel
went with that daemon, stays as it was unless the next start settles it.
The property seeds journals of any shape into a real store and runs the
start-up settle on them.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A recovery the daemon died under read "running" forever; one that finished read "active" with no kernel | ``test_after_a_start_no_recovery_reads_running_or_active_and_ended_ones_are_untouched`` | 3184ce695, 5eba609e3 |
"""

from __future__ import annotations

import itertools
from collections.abc import Iterator
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.server.recovery_control import RUNNING_STATES, journal_state
from openai4s.server.session_recovery import SessionRecoveryService
from openai4s.store import Store

_STATE: dict[str, Any] = {}
_IDS = itertools.count()


@pytest.fixture(autouse=True)
def _store(tmp_path) -> Iterator[None]:
    store = Store(tmp_path / "openai4s.db")
    _STATE["store"] = store
    _STATE["service"] = SessionRecoveryService(
        store=store,
        sessions=lambda: [],
        turn_active=lambda root: False,
        approval_pending=lambda root: False,
        background_active=lambda session: False,
        release_idle=lambda session, reason: False,
    )
    yield
    _STATE.clear()
    store.close()


_PHASES = (
    "restore",
    "build",
    "bootstrap",
    "hydrate_workspace",
    "hydrate_artifact",
    "replay",
    "validate",
    "publish",
    "session",
    "release",
    "revert_workspace",
)
_STATUSES = ("started", "completed", "partial", "failed", "cancelled")
_EVENT = st.tuples(st.sampled_from(_PHASES), st.sampled_from(_STATUSES))


@given(
    attempts=st.lists(st.lists(_EVENT, min_size=1, max_size=4), min_size=1, max_size=4)
)
@example(attempts=[[("restore", "started"), ("replay", "completed")]])
@example(attempts=[[("restore", "started"), ("publish", "completed")]])
@example(attempts=[[("revert_workspace", "started")], [("validate", "partial")]])
def test_after_a_start_no_recovery_reads_running_or_active_and_ended_ones_are_untouched(
    attempts,
):
    """After a daemon start no recovery attempt but a workspace revert reads as
    running or active -- the process that ran it, and the kernel it published,
    are gone -- and an attempt that had already ended keeps exactly its events.

    Generalises: 3184ce695, 5eba609e3
    """

    store: Store = _STATE["store"]
    n = next(_IDS)
    frame = store.new_frame(kind="turn", project_id="default", status="ready")
    before: dict[str, list[tuple[str, str]]] = {}
    for index, events in enumerate(attempts):
        recovery_id = f"rec-{n}-{index}"
        before[recovery_id] = events
        for phase, status in events:
            store.append_recovery_event(
                recovery_id=recovery_id,
                root_frame_id=frame,
                branch_id=frame,
                phase=phase,
                status=status,
                detail={},
            )
    states = {
        recovery_id: journal_state(
            [{"phase": phase, "status": status} for phase, status in events]
        )
        for recovery_id, events in before.items()
    }

    _STATE["service"]._settle_recovery_journal(_STATE["service"].now_ms())

    for recovery_id, events in before.items():
        rows = store.list_recovery_events(recovery_id=recovery_id)
        after = [(row["phase"], row["status"]) for row in rows]
        state = journal_state(rows)
        if events[-1][0] == "revert_workspace":
            assert after == events, recovery_id
        elif states[recovery_id] in RUNNING_STATES or states[recovery_id] == "active":
            assert after[: len(events)] == events
            assert state not in RUNNING_STATES and state != "active", (events, after)
            assert rows[-1]["detail"].get("reason") == "daemon_restart"
        else:
            assert after == events, (events, after)
