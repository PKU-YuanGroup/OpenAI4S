"""R2-21: a session a restart interrupted says so on its row, apart from a failure.

A turn the daemon died under ends ``failed``, as a crashed turn does
(R1-RUN-8). The session list had only that word to go by, so after every
restart -- an upgrade is one -- each session that was mid-turn showed the
red "Failed" of a real error, though nothing had gone wrong in it.

The restart's closing line now carries ``metadata.interrupted``
(``reason: daemon_restart``), and while that line is the session's newest
message its row carries ``status_reason: "daemon_restart"`` -- in the list
and in the single-frame read alike. A session that really failed, and one
whose next turn has started, carry no such field.
"""

from __future__ import annotations

import json

from openai4s.server import gateway as gateway_mod
from openai4s.server.session_recovery import RESTART_REASON, interruption_reason
from openai4s.store import get_store
from tests.test_r1_run_restart_settles_turn import _restart, _turn_left_running
from tests.test_review import _cfg


def _row(store, frame_id):
    return gateway_mod._frame_json(store.get_frame(frame_id), store)


def test_the_closing_line_is_marked_and_the_row_says_interrupted(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    _restart(tmp_path)

    last = store.list_messages(fid, limit=1, newest_first=True)[0]
    # The store hands the metadata back as the JSON it keeps.
    assert json.loads(last["metadata"]) == {"interrupted": {"reason": RESTART_REASON}}
    row = _row(store, fid)
    assert (row["status"], row["status_reason"]) == ("failed", "daemon_restart")


def test_a_real_failure_carries_no_reason(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.add_message(root_frame_id=fid, role="user", content="Fit the curve")
    store.add_message(
        root_frame_id=fid,
        role="assistant",
        content="The turn failed: the provider rejected the key.",
        metadata={"failure": {"request_id": "req-1"}},
    )
    store.update_frame(fid, status="failed")

    assert "status_reason" not in _row(store, fid)
    assert interruption_reason(store, fid) is None


def test_the_mark_does_not_outlive_the_turn_it_describes(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    _restart(tmp_path)
    assert _row(store, fid)["status_reason"] == "daemon_restart"

    # The person asks again; that turn then fails for a reason of its own.
    store.add_message(root_frame_id=fid, role="user", content="Try again")
    store.update_frame(fid, status="processing")
    assert "status_reason" not in _row(store, fid)
    store.add_message(
        root_frame_id=fid, role="assistant", content="The turn failed: no credit."
    )
    store.update_frame(fid, status="failed")
    assert "status_reason" not in _row(store, fid)


def test_a_finished_session_and_a_sub_frame_are_not_read(tmp_path, monkeypatch):
    store = get_store(_cfg(tmp_path).db_path)
    done = store.new_frame(kind="turn", project_id="default", status="done")
    child = store.new_frame(parent_id=done, kind="delegate", status="failed")
    read: list[str] = []
    # R3-RUN-1: the mark is read through `newest_message_head`.
    original = store.newest_message_head

    def spy(root_frame_id, **kwargs):
        read.append(root_frame_id)
        return original(root_frame_id, **kwargs)

    monkeypatch.setattr(store, "newest_message_head", spy)

    assert "status_reason" not in _row(store, done)
    assert read == [], "a session that did not fail paid for the read"
    # A failed sub-frame has no messages of its own: no reason, and no error.
    assert "status_reason" not in _row(store, child)


def test_an_interrupted_turns_files_belong_to_the_next_answer(tmp_path):
    """M-59 again: the restart's closing line (R1-RUN-8) answered the turn, so
    the turn read as finished and the files it had written dropped out of the
    next answer's list. Its mark makes it an unfinished turn, like a failed or
    a stopped one."""

    from openai4s.server.completions import unfinished_turns_since

    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    _restart(tmp_path)

    rows = store.list_messages(fid)
    asked_at = next(row["created_at"] for row in rows if row["role"] == "user")
    assert unfinished_turns_since(rows) == asked_at
    # Without the mark the same closing line would have closed the turn.
    for row in rows:
        row["metadata"] = None
    assert unfinished_turns_since(rows) is None


def test_both_frame_routes_answer_it(tmp_path):
    """Through the routed handler: the list a sidebar reads and the single
    frame a page reads are the two answers a client gets the row from."""

    from tests.test_attention_view import _Client

    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    client = _Client(tmp_path)  # a daemon starting on that data dir
    try:
        status, frame = client.get(f"/frames/{fid}")
        assert status == 200, frame
        assert (frame["status"], frame["status_reason"]) == ("failed", "daemon_restart")

        status, listed = client.get("/frames?limit=50")
        assert status == 200, listed
        row = next(row for row in listed["frames"] if row["id"] == fid)
        assert (row["status"], row["status_reason"]) == ("failed", "daemon_restart")
    finally:
        client.close()
