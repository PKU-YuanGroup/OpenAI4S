"""R1-MEM: deleting a session takes its sub-agents' action ledger with it.

A delegated child runs its own Agent under its own frame, so its Action
Ledger rows (the model's text in ``action_groups``, tool arguments and
results in ``action_events``, ``execution_attempts``) and its kernel
generations are keyed by the *child's* frame id. Session deletion removed
these rows only for the root id: after a person deleted a session, everything
its sub-agents had said and done stayed in the database, and ``/usage`` listed
a nameless session carrying the children's calls.
"""

from __future__ import annotations

import sys
import time
from types import SimpleNamespace

from openai4s.agent.runtime import KernelGenerationRecorder
from openai4s.config import Config
from openai4s.store import get_store

DAY = 86_400_000


def _child_turn(store, frame, turn, text, now):
    group = store.append_action_group(
        root_frame_id=frame,
        turn_id=turn,
        kind="native_tools",
        model="model-a",
        provider="chatgpt",
        assistant_content=text,
        usage={"input_tokens": 200, "output_tokens": 20},
        created_at=now,
    )
    store.append_action_event(
        group_id=group["group_id"],
        type="proposed",
        raw_arguments={"query": text},
        result={"ok": True, "text": text},
    )
    with store._lock:
        store._conn.execute(
            "INSERT INTO execution_attempts(attempt_id,group_id,producing_cell_id,"
            "attempt_ordinal,allocated_at) VALUES(?,?,?,0,?)",
            (f"attempt-{turn}", group["group_id"], f"cell-{turn}", now),
        )
        store._conn.commit()
    kernel = SimpleNamespace(
        generation=1, authorization_generation=f"auth-{turn}", python=sys.executable
    )
    assert KernelGenerationRecorder(store, frame).observe(kernel) is not None
    return group["group_id"]


def _count(store, sql, params):
    with store._lock:
        return store._conn.execute(sql, params).fetchone()[0]


def test_deleting_a_session_deletes_what_its_sub_agents_recorded(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    now = int(time.time() * 1000)
    gone = store.new_frame(kind="turn", project_id="default", status="done")
    gone_child = store.new_frame(kind="delegate", project_id="default", parent_id=gone)
    kept = store.new_frame(kind="turn", project_id="default", status="done")
    kept_child = store.new_frame(kind="delegate", project_id="default", parent_id=kept)

    gone_group = _child_turn(store, gone_child, "t-gone", "patient cohort B", now)
    kept_group = _child_turn(store, kept_child, "t-kept", "zebrafish run", now)

    store.delete_frame(gone)

    for table, column, deleted, other in (
        ("action_groups", "root_frame_id", gone_child, kept_child),
        ("action_events", "group_id", gone_group, kept_group),
        ("execution_attempts", "group_id", gone_group, kept_group),
        ("kernel_generations", "root_frame_id", gone_child, kept_child),
    ):
        sql = f"SELECT COUNT(*) FROM {table} WHERE {column}=?"
        assert _count(store, sql, (deleted,)) == 0, table
        assert _count(store, sql, (other,)) >= 1, table

    # The Usage page no longer lists the deleted session's children.
    data = store.governance.personal_usage(since_ms=now - DAY, until_ms=now + 1000)
    assert [row["session_id"] for row in data["sessions"]] == [kept]
