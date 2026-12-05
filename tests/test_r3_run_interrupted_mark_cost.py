"""R3-RUN-1: the session list's "interrupted" mark reads one row, not a session.

R2-21 marks a ``failed`` session whose newest message is the restart's
closing line. Its read was ``list_messages(fid, limit=1, newest_first=True)``,
which SQLite answers by reading every message row of the session (content
included) into a temporary B-tree to sort by ``seq``: no index orders a
session's messages by ``seq`` alone. ``GET /frames`` asks it of every failed
row on the page, and the sidebar re-reads that page after every turn event.
Measured over 100 failed sessions of 600 messages (2 kB each): the page took
81.7 ms with the mark and 2.1 ms without it, and issued three statements per
row instead of one.

The mark is now read through the covering ``(root_frame_id, branch_id, seq)``
index and one row by rowid -- one statement per failed row -- with the same
answer for every shape of newest message.
"""

from __future__ import annotations

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server.session_recovery import RESTART_REASON, interruption_reason
from openai4s.store import get_store
from tests.test_review import _cfg

_MARK = {"interrupted": {"reason": RESTART_REASON}}


def _failed(store, *, messages):
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    for role, metadata in messages:
        store.add_message(
            root_frame_id=fid, role=role, content="x" * 3000, metadata=metadata
        )
    store.update_frame(fid, status="failed")
    return fid


def _traced(store, action):
    statements: list[str] = []
    connection = store._conn
    connection.set_trace_callback(statements.append)
    try:
        action()
    finally:
        connection.set_trace_callback(None)
    return statements


def _plan(store, statement: str) -> list[str]:
    connection = store._conn
    return [
        str(row[3])
        for row in connection.execute(
            "EXPLAIN QUERY PLAN " + statement, (None,) * statement.count("?")
        ).fetchall()
    ]


def test_the_mark_never_sorts_a_whole_sessions_messages(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _failed(
        store,
        messages=[("user", None), ("assistant", None)] * 40
        + [("user", None), ("assistant", _MARK)],
    )

    statements = _traced(
        store, lambda: gateway_mod._frame_json(store.get_frame(fid), store)
    )
    mark_reads = [
        s for s in statements if "FROM messages" in s and "COUNT(*)" not in s.upper()
    ]
    assert len(mark_reads) == 1, mark_reads
    plan = _plan(store, mark_reads[0])
    # Every access to the table is by the covering index or by rowid: no row
    # of the session is read (or sorted) to find the newest one.
    for step in plan:
        if "messages" in step:
            assert "COVERING INDEX" in step or "PRIMARY KEY" in step, plan
    assert interruption_reason(store, fid) == RESTART_REASON


def test_a_page_of_failed_sessions_pays_one_statement_per_row(tmp_path):
    from tests.test_attention_view import _Client

    client = _Client(tmp_path)
    try:
        store = client.store
        for index in range(12):
            fid = client.session(f"s{index}")
            store.add_message(root_frame_id=fid, role="user", content="q")
            store.add_message(
                root_frame_id=fid,
                role="assistant",
                content="cut",
                metadata=_MARK if index % 2 else {"failure": {"code": "x"}},
            )
            store.update_frame(fid, status="failed")
        listed: dict = {}

        def read():
            listed["page"] = client.get("/frames?limit=50")

        statements = _traced(store, read)
        status, page = listed["page"]
        assert status == 200, page
        marked = [row for row in page["frames"] if row.get("status_reason")]
        assert len(marked) == 6
        # Every statement that touches the messages table, past the count each
        # row already had: one per failed row (it was two -- the read, and a
        # completion-delivery check of a row the mark never shows).
        mark_reads = [
            s for s in statements if "messages" in s and "COUNT(*)" not in s.upper()
        ]
        assert len(mark_reads) == 12, mark_reads[:3]
    finally:
        client.close()


@pytest.mark.parametrize(
    ("messages", "expected"),
    [
        ([("user", None), ("assistant", _MARK)], RESTART_REASON),
        (
            [
                ("user", None),
                ("assistant", '{"interrupted": {"reason": "daemon_restart"}}'),
            ],
            RESTART_REASON,
        ),
        ([("assistant", _MARK), ("user", None)], None),
        ([("user", None), ("assistant", None)], None),
        ([("user", None), ("assistant", "not json")], None),
        ([("user", None), ("assistant", "[1, 2]")], None),
        ([("user", None), ("assistant", "null")], None),
        ([("user", None), ("assistant", {"interrupted": True})], None),
        ([("user", None), ("assistant", {"interrupted": {"reason": "other"}})], None),
        ([("user", None), ("tool", _MARK)], None),
        ([], None),
    ],
)
def test_the_mark_answers_as_before_for_every_newest_message(
    tmp_path, messages, expected
):
    store = get_store(_cfg(tmp_path).db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    for role, metadata in messages:
        store.add_message(root_frame_id=fid, role=role, content="x")
        if metadata is not None:
            newest = store.list_messages(fid, limit=1, newest_first=True)[0]
            with store._lock:
                store._conn.execute(
                    "UPDATE messages SET metadata=? WHERE root_frame_id=? AND seq=?",
                    (
                        (
                            metadata
                            if isinstance(metadata, str)
                            else __import__("json").dumps(metadata)
                        ),
                        fid,
                        newest["seq"],
                    ),
                )
    store.update_frame(fid, status="failed")

    assert interruption_reason(store, fid) == expected
    assert (
        gateway_mod._frame_json(store.get_frame(fid), store).get("status_reason")
        == expected
    )


def test_the_newest_message_is_the_newest_of_every_branch(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.add_message(root_frame_id=fid, role="user", content="q")
    store.add_message(
        root_frame_id=fid, role="assistant", content="cut", metadata=_MARK
    )
    # A later message on another branch is the newest one.
    store.add_message(
        root_frame_id=fid, branch_id="b-other", role="assistant", content="later"
    )
    store.update_frame(fid, status="failed")

    assert interruption_reason(store, fid) is None
