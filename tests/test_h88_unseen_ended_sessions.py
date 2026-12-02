"""H-88: a failed or stopped session the person has not opened since is a card.

The "Needs attention" board's kinds were a closed set of things still in
flight or waiting on a decision; a session whose turn failed overnight became
an ordinary Recent row with a small badge. Now:

* every write of a terminal frame status stamps ``frames.ended_at``;
* ``POST /frames/{id}/seen`` keeps the caller's own mark (per team user);
* ``GET /attention`` lists a ``failed`` card (state ``failed`` / ``stopped``
  / ``blocked``) for a root whose ``ended_at`` is later than the caller's
  mark, opening on the ``conversation`` dock;
* migration 48 adds ``ended_at`` without a backfill, so a session that ended
  before the upgrade is never unread.

Driven through the real handler (`_route`), as `test_attention_view.py` is.
"""

from __future__ import annotations

import sqlite3

import pytest

from openai4s.config import Config
from openai4s.server import attention
from openai4s.server.team_auth import TeamAuthService
from openai4s.storage import team as team_mod
from openai4s.storage.session_seen import create_session_seen_schema
from openai4s.store import get_store
from tests.test_attention_view import _Client


@pytest.fixture
def client(tmp_path):
    node = _Client(tmp_path)
    try:
        yield node
    finally:
        node.close()


def _cards(client: _Client, **kw) -> dict[str, dict]:
    status, body = client.get("/attention", **kw)
    assert status == 200, body
    return {item["frame_id"]: item for item in body["items"]}


def _end(client: _Client, frame_id: str, status: str, *, at: int | None = None) -> None:
    client.store.update_frame(frame_id, status="processing")
    if at is None:
        client.store.update_frame(frame_id, status=status)
    else:
        client.store.update_frame(frame_id, status=status, ended_at=at)


def test_a_failed_turn_is_a_card_until_the_session_is_opened(client):
    fid = client.session("overnight fit")
    _end(client, fid, "failed")
    ended_at = client.store.get_frame(fid)["ended_at"]
    assert ended_at

    card = _cards(client)[fid]
    assert card["source_kind"] == "failed"
    assert card["source_id"] == fid
    assert (card["state"], card["severity"]) == ("failed", "high")
    assert card["target"] == {
        "surface": "session",
        "dock": "conversation",
        "frame_id": fid,
    }
    assert card["action_hint"] == "open"
    assert card["updated_at"] == ended_at
    assert card["title"] == "overnight fit"

    status, body = client._call("POST", f"/frames/{fid}/seen", body={})
    assert status == 200, body
    assert body["frame_id"] == fid and body["seen_at"] >= ended_at
    assert fid not in _cards(client)


def test_a_stop_and_a_block_say_how_the_turn_ended(client):
    stopped = client.session("stopped run")
    blocked = client.session("blocked run")
    _end(client, stopped, "cancelled")
    _end(client, blocked, "blocked_by_guardian")
    cards = _cards(client)
    assert (cards[stopped]["state"], cards[stopped]["severity"]) == (
        "stopped",
        "medium",
    )
    assert (cards[blocked]["state"], cards[blocked]["severity"]) == (
        "blocked",
        "high",
    )
    for item in cards.values():
        assert item["target"]["dock"] in attention.DOCKS
        assert item["source_kind"] in attention.SOURCE_KINDS


def test_a_later_ending_brings_the_card_back(client):
    fid = client.session("second try")
    _end(client, fid, "failed")
    client._call("POST", f"/frames/{fid}/seen", body={})
    seen = client.store.session_seen.seen_at(fid)
    assert fid not in _cards(client)
    # The person sends again; that turn fails after they last looked.
    _end(client, fid, "failed", at=seen + 1)
    assert _cards(client)[fid]["state"] == "failed"
    # A mark only moves forward: an older write does not undo a newer one.
    client.store.session_seen.mark_seen(fid)
    assert client.store.session_seen.seen_at(fid) >= seen


def test_running_ready_and_waiting_sessions_are_not_ended(client):
    ready = client.session("never ran")
    asking = client.session("asking")
    client.store.update_frame(asking, status="awaiting_user_response")
    working = client.session("working")
    client.store.update_frame(working, status="processing")
    for fid in (ready, asking, working):
        assert client.store.get_frame(fid).get("ended_at") is None
    assert {item["source_kind"] for item in _cards(client).values()}.isdisjoint(
        {"failed"}
    )


def test_one_card_per_session(client):
    """A failed session that also has a failed restore keeps only that card."""
    fid = client.session("restore failed too")
    _end(client, fid, "failed")
    client.store.append_recovery_event(
        recovery_id=f"recovery-{fid}",
        root_frame_id=fid,
        branch_id=fid,
        phase="validate",
        status="failed",
        detail={"missing": ["model"]},
    )
    status, body = client.get("/attention")
    assert status == 200, body
    kinds = [item["source_kind"] for item in body["items"] if item["frame_id"] == fid]
    assert kinds == ["recovery"]


def test_seen_on_an_unknown_session_is_404_and_on_a_child_marks_the_root(client):
    status, body = client._call("POST", "/frames/f-missing/seen", body={})
    assert status == 404 and body["code"] == "session_not_found"
    root = client.session("parent")
    child = client.store.new_frame(
        kind="turn", project_id=client.project_id, parent_id=root, depth=1
    )
    assert client.store.get_frame(child)["root_frame_id"] == root
    status, body = client._call("POST", f"/frames/{child}/seen", body={})
    assert status == 200, body
    assert body["frame_id"] == root
    assert client.store.session_seen.seen_at(root) == body["seen_at"]


def test_a_session_that_ended_before_the_upgrade_is_not_unread(tmp_path):
    """Decision: the cut-off is the upgrade. Migration 48 adds a NULL
    ``ended_at`` and backfills nothing, so a session whose turn ended under
    schema 47 has no ending to be unread; one that ends afterwards does."""
    node = _Client(tmp_path)
    try:
        old_failed = node.session("failed last month")
        old_done = node.session("finished last month")
        _end(node, old_failed, "failed")
        _end(node, old_done, "done")
        node.runner.close()
        node.store.close()
        db = Config(data_dir=tmp_path).db_path
        # Back to a schema-47 database: no marks table, no ending recorded.
        with sqlite3.connect(str(db)) as connection:
            connection.execute("UPDATE frames SET ended_at=NULL")
            connection.execute("DROP TABLE session_seen_marks")
            connection.execute("DELETE FROM schema_migrations WHERE version=48")
            connection.execute("PRAGMA user_version = 47")
    finally:
        node.close()

    upgraded = _Client(tmp_path)
    try:
        names = [row["name"] for row in upgraded.store.schema_state()["applied"]]
        # 48 ran again on the rewound database; later migrations sit above it.
        assert names.index("memory_review_state") < names.index("session_seen_marks")
        assert {
            row[0]
            for row in upgraded.store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        } >= {"session_seen_marks"}
        assert (
            upgraded.store._conn.execute(
                "SELECT COUNT(*) FROM frames WHERE ended_at IS NOT NULL"
            ).fetchone()[0]
            == 0
        )
        assert upgraded.store.get_frame(old_failed)["status"] == "failed"
        cards = _cards(upgraded)
        assert old_failed not in cards and old_done not in cards
        # A turn that ends after the upgrade is unread as usual.
        _end(upgraded, old_failed, "failed")
        assert _cards(upgraded)[old_failed]["source_kind"] == "failed"
    finally:
        upgraded.close()


def test_the_migration_adds_ended_at_to_a_frames_table_without_it():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE frames (frame_id TEXT PRIMARY KEY, status TEXT)")
    connection.execute("INSERT INTO frames VALUES ('f-old', 'failed')")
    create_session_seen_schema(connection)
    create_session_seen_schema(connection)  # a re-run is a no-op
    columns = [row[1] for row in connection.execute("PRAGMA table_info(frames)")]
    assert "ended_at" in columns
    assert connection.execute("SELECT ended_at FROM frames").fetchone() == (None,)
    assert connection.execute("SELECT COUNT(*) FROM session_seen_marks").fetchone() == (
        0,
    )


def test_marks_are_per_person_and_cards_cover_only_your_own_sessions(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(team_mod, "PBKDF2_ITERATIONS", 1200)
    node = _Client(tmp_path, team_mode=True)
    try:
        alice = node.store.team.create_user(
            username="alice", password="fake-pw-a", role="member"
        )
        bob = node.store.team.create_user(
            username="bob", password="fake-pw-b", role="member"
        )
        admin = node.store.team.create_user(
            username="root", password="fake-pw-r", role="admin"
        )
        alice_fid = node.runner.create_session(
            node.project_id, owner_user_id=alice["id"]
        )
        node.store.update_frame(alice_fid, name="alice failed")
        _end(node, alice_fid, "failed")
        auth = TeamAuthService(node.store)
        alice_token, _ = auth.login("alice", "fake-pw-a", "127.0.0.1")
        bob_token, _ = auth.login("bob", "fake-pw-b", "127.0.0.1")
        admin_token, _ = auth.login("root", "fake-pw-r", "127.0.0.1")

        assert alice_fid in _cards(node, cookie=alice_token)
        assert alice_fid not in _cards(node, cookie=bob_token)
        # An admin sees every session but is not told a colleague's is unread.
        assert alice_fid not in _cards(node, cookie=admin_token)

        # Bob cannot see Alice's private session: the route says it is not
        # there, as every frame route does in team mode.
        status, _body = node._call(
            "POST", f"/frames/{alice_fid}/seen", cookie=bob_token, body={}
        )
        assert status == 404
        # Shared with the project he can read it, but marking is a session
        # mutation like any other: refused for a non-owner.
        node.store.team.set_session_visibility(
            alice_fid, "project", user_id=alice["id"]
        )
        node.store.governance.set_member(node.project_id, bob["id"])
        assert node.get(f"/frames/{alice_fid}/status", cookie=bob_token)[0] == 200
        status, _body = node._call(
            "POST", f"/frames/{alice_fid}/seen", cookie=bob_token, body={}
        )
        assert status == 403
        assert node.store.session_seen.seen_at(alice_fid, bob["id"]) is None
        assert alice_fid in _cards(node, cookie=alice_token)

        status, body = node._call(
            "POST", f"/frames/{alice_fid}/seen", cookie=alice_token, body={}
        )
        assert status == 200, body
        assert (
            node.store.session_seen.seen_at(alice_fid, alice["id"]) == body["seen_at"]
        )
        assert node.store.session_seen.seen_at(alice_fid, "") is None
        assert node.store.session_seen.seen_at(alice_fid, bob["id"]) is None
        assert alice_fid not in _cards(node, cookie=alice_token)
        # Another person's mark is theirs alone.
        assert node.store.session_seen.unseen_endings([alice_fid], admin["id"]) == {
            alice_fid: node.store.get_frame(alice_fid)["ended_at"]
        }
    finally:
        node.close()


def test_marks_and_endings_survive_a_restart(tmp_path):
    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.update_frame(fid, status="cancelled")
    ended = store.get_frame(fid)["ended_at"]
    store.session_seen.mark_seen(fid, "u-1")
    seen = store.session_seen.seen_at(fid, "u-1")
    store.close()
    reopened = get_store(db)
    try:
        assert reopened.get_frame(fid)["ended_at"] == ended
        assert reopened.session_seen.seen_at(fid, "u-1") == seen
        assert reopened.session_seen.unseen_endings([fid], "u-2") == {fid: ended}
    finally:
        reopened.close()
