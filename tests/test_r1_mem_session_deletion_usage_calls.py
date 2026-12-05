"""R1-MEM: deleting a session takes its per-call usage records with it.

H-57 records every metered model call that is not an agent call
(``llm_usage_calls``: title, review, memory capture, side questions,
screeners...) and the purpose of each agent turn (``llm_turn_purposes``).
Session deletion removed the session's agent calls but not these rows, so the
Usage page went on listing the deleted session -- with no name, and with only
its side calls, while its agent calls had gone.
"""

from __future__ import annotations

import time

from openai4s.config import Config
from openai4s.llm.usage import UsageMetrics, usage_evidence
from openai4s.storage.governance import record_session_llm_usage
from openai4s.store import get_store

DAY = 86_400_000


def _usage(inp, out):
    counters = {"input_tokens": inp, "output_tokens": out}
    return UsageMetrics(counters, usage_evidence(counters, counters))


def _session_with_calls(store, now):
    root = store.new_frame(kind="turn", project_id="default", status="done")
    child = store.new_frame(kind="delegate", project_id="default", parent_id=root)
    for frame, turn in ((root, "t-root"), (child, "t-child")):
        store.append_action_group(
            root_frame_id=frame,
            turn_id=turn,
            kind="native_tools",
            model="model-a",
            provider="chatgpt",
            usage={"input_tokens": 100, "output_tokens": 10},
            created_at=now - 5000,
        )
        record_session_llm_usage(
            store, frame, _usage(100, 10), purpose="agent", turn_id=turn
        )
    record_session_llm_usage(store, root, _usage(40, 4), purpose="title")
    record_session_llm_usage(store, root, _usage(500, 50), purpose="memory")
    record_session_llm_usage(store, child, _usage(10, 1), purpose="screening")
    return root, child


def _rows(store, table, frames):
    marks = ",".join("?" for _ in frames)
    with store._lock:
        return store._conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE root_frame_id IN ({marks})",
            tuple(frames),
        ).fetchone()[0]


def test_deleting_a_session_deletes_its_usage_calls_and_turn_purposes(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    now = int(time.time() * 1000)
    gone, gone_child = _session_with_calls(store, now)
    kept, kept_child = _session_with_calls(store, now)

    store.delete_frame(gone)

    assert _rows(store, "llm_usage_calls", (gone, gone_child)) == 0
    assert _rows(store, "llm_turn_purposes", (gone, gone_child)) == 0
    assert _rows(store, "llm_usage_calls", (kept, kept_child)) == 3
    assert _rows(store, "llm_turn_purposes", (kept, kept_child)) == 2

    data = store.governance.personal_usage(since_ms=now - DAY, until_ms=now + 1000)
    assert [row["session_id"] for row in data["sessions"]] == [kept]
    assert data["total"]["calls"] == 5  # kept: two agent turns, three side calls
