"""H-89: a session that finished and has not been opened since is a card.

A session that finished in the background dropped out of Running and became
an ordinary Recent row among hours-old ones. Now a root whose last turn ended
``done`` after the viewer's seen mark is a ``finished`` attention item (state
``done``, severity low, the ``conversation`` dock, hint ``open``) until
``POST /frames/{id}/seen``. A session package import writes ``done`` on the
new root but is not a turn that ended here, so it is not unread.

Shares H-88's machinery (``frames.ended_at``, ``session_seen_marks``) and
drives the real handler the same way.
"""

from __future__ import annotations

from openai4s.server import attention
from tests.test_attention_view import _Client, _seed_approval
from tests.test_h88_unseen_ended_sessions import _cards, _end
from tests.test_session_package import _source


def test_a_finished_turn_is_a_card_until_the_session_is_opened(tmp_path):
    client = _Client(tmp_path)
    try:
        fid = client.session("overnight DE run")
        _end(client, fid, "done")
        ended_at = client.store.get_frame(fid)["ended_at"]

        card = _cards(client)[fid]
        assert card["source_kind"] == "finished"
        assert card["source_id"] == fid
        assert (card["state"], card["severity"]) == ("done", "low")
        assert card["target"] == {
            "surface": "session",
            "dock": "conversation",
            "frame_id": fid,
        }
        assert card["action_hint"] == "open"
        assert card["updated_at"] == ended_at
        assert card["source_kind"] in attention.SOURCE_KINDS

        status, body = client._call("POST", f"/frames/{fid}/seen", body={})
        assert status == 200, body
        assert fid not in _cards(client)
    finally:
        client.close()


def test_a_finished_card_sits_beside_a_decision_without_replacing_it(tmp_path):
    """Both are listed, newest first (the keyset order the cursor needs);
    the board itself puts the decision above the ending."""
    client = _Client(tmp_path)
    try:
        approval = _seed_approval(client, name="needs a yes")
        done = client.session("finished later")
        _end(client, done, "done")
        status, body = client.get("/attention")
        assert status == 200, body
        kinds = {item["frame_id"]: item["source_kind"] for item in body["items"]}
        assert kinds == {approval: "approval", done: "finished"}
        stamps = [(item["updated_at"], item["id"]) for item in body["items"]]
        assert stamps == sorted(stamps, reverse=True)
    finally:
        client.close()


def test_an_imported_session_is_not_unread(tmp_path):
    store, domain, _project, root, _artifact, _checkpoint, _workspace = _source(
        tmp_path
    )
    try:
        imported = domain.session_import(domain.session_export(root)["data"])
        new_root = imported["root_frame_id"]
        frame = store.get_frame(new_root)
        assert frame["status"] == "done"
        assert frame["ended_at"] is None
        assert store.session_seen.unseen_endings([new_root]) == {}
    finally:
        store.close()
