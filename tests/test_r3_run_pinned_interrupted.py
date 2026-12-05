"""R3-RUN-2: a pinned session a restart interrupted says so in the Pinned group.

R2-21 gave ``GET /frames`` rows a ``status_reason: "daemon_restart"`` so a
session whose turn a restart ended reads "Interrupted", not the red "Failed"
of a real error. The sidebar's Pinned group lists pinned sessions of every
project; a pinned session outside the open project is drawn from the
``GET /session-pins`` row, which carried ``status: "failed"`` and no reason.
After a restart the same session read "Interrupted" in its own project's list
and "Failed" in the Pinned group above it.

The pin row now carries the reason the frame rows carry.
"""

from __future__ import annotations

from openai4s.server.session_recovery import RESTART_REASON
from openai4s.store import get_store
from tests.test_attention_view import _Client
from tests.test_r1_run_restart_settles_turn import _turn_left_running
from tests.test_review import _cfg


def _pinned(client, fid):
    status, body = client._call("PUT", f"/session-pins/{fid}")
    assert status == 200, body
    status, body = client.get("/session-pins")
    assert status == 200, body
    return next(row for row in body["pinned"] if row["id"] == fid)


def test_a_pinned_interrupted_session_carries_the_reason(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    client = _Client(tmp_path)  # a daemon starting on that data dir
    try:
        status, frame = client.get(f"/frames/{fid}")
        assert status == 200, frame
        assert frame["status_reason"] == RESTART_REASON

        row = _pinned(client, fid)
        assert (row["status"], row.get("status_reason")) == ("failed", RESTART_REASON)
    finally:
        client.close()


def test_a_pinned_session_that_really_failed_carries_none(tmp_path):
    client = _Client(tmp_path)
    try:
        fid = client.session("Broken fit")
        client.store.add_message(root_frame_id=fid, role="user", content="Fit it")
        client.store.add_message(
            root_frame_id=fid,
            role="assistant",
            content="The turn failed: the provider rejected the key.",
            metadata={"failure": {"request_id": "req-1"}},
        )
        client.store.update_frame(fid, status="failed")
        done = client.session("Finished fit")
        client.store.update_frame(done, status="done")

        row = _pinned(client, fid)
        assert row["status"] == "failed"
        assert "status_reason" not in row
        assert "status_reason" not in _pinned(client, done)
    finally:
        client.close()
