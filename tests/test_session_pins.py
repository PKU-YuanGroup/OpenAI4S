"""G-37: pin a session; pinned sessions sit in their own group atop the sidebar.

Through the real gateway: pins are per person, stored in the settings table,
listed across projects with what a sidebar row needs, and refused for an
unknown frame or a sub-frame.
"""

from __future__ import annotations

import types

import pytest

from openai4s.server import session_pin_routes
from openai4s.server.errors import GatewayError
from tests.test_attention_view import _Client


@pytest.fixture
def client(tmp_path):
    node = _Client(tmp_path)
    try:
        yield node
    finally:
        node.close()


def _ids(body: dict) -> list[str]:
    return [row["id"] for row in body["pinned"]]


def test_pin_list_and_unpin(client):
    first = client.session("Titration run")
    second = client.session("Plate reader")
    status, body = client.get("/session-pins")
    assert status == 200, body
    assert body["pinned"] == []

    status, body = client._call("PUT", f"/session-pins/{first}")
    assert status == 200, body
    client._call("PUT", f"/session-pins/{second}")
    status, body = client.get("/session-pins")
    # Newest pin first, with what the sidebar row shows.
    assert _ids(body) == [second, first]
    row = body["pinned"][1]
    assert row["name"] == "Titration run"
    assert row["project_id"] == client.project_id
    assert row["updated_at"].endswith("Z")

    # Pinning again moves it to the top rather than listing it twice.
    client._call("PUT", f"/session-pins/{first}")
    assert _ids(client.get("/session-pins")[1]) == [first, second]

    status, body = client._call("DELETE", f"/session-pins/{first}")
    assert status == 200, body
    assert _ids(body) == [second]


def test_a_pin_must_name_a_visible_session_root(client):
    status, body = client._call("PUT", "/session-pins/no-such-frame")
    assert status == 404, body
    assert body["code"] == "frame_not_found"

    root = client.session("Root")
    child = client.store.new_frame(
        parent_id=root, project_id=client.project_id, kind="delegate", depth=1
    )
    status, body = client._call("PUT", f"/session-pins/{child}")
    assert status == 400, body
    assert body["code"] == "not_a_session_root"


def test_a_deleted_session_drops_out_of_the_list(client):
    keep = client.session("Keep")
    gone = client.session("Gone")
    client._call("PUT", f"/session-pins/{keep}")
    client._call("PUT", f"/session-pins/{gone}")
    client.store.delete_frame(gone)
    status, body = client.get("/session-pins")
    assert status == 200, body
    assert _ids(body) == [keep]


def test_pins_are_capped(client, monkeypatch):
    monkeypatch.setattr(session_pin_routes, "MAX_PINS", 3)
    ids = [client.session(f"s{i}") for i in range(5)]
    for fid in ids:
        client._call("PUT", f"/session-pins/{fid}")
    assert _ids(client.get("/session-pins")[1]) == [ids[4], ids[3], ids[2]]


@pytest.mark.stubbed_backend
def test_pins_are_per_person_and_follow_visibility(client, monkeypatch):
    fid = client.session("Shared")
    alice = types.SimpleNamespace(user_id="u-alice", is_admin=False)
    bob = types.SimpleNamespace(user_id="u-bob", is_admin=False)
    visible = {"u-alice": True, "u-bob": True}
    monkeypatch.setattr(
        session_pin_routes.team_policy,
        "may_use_session",
        lambda store, identity, session_id: visible[identity.user_id],
    )
    session_pin_routes.set_pinned(client.store, alice, fid, True)
    assert [r["id"] for r in session_pin_routes.pinned_rows(client.store, alice)] == [
        fid
    ]
    assert session_pin_routes.pinned_rows(client.store, bob) == []
    assert session_pin_routes.pins_key(alice) != session_pin_routes.pins_key(None)

    # A session alice may no longer see is left out, and cannot be pinned anew.
    visible["u-alice"] = False
    assert session_pin_routes.pinned_rows(client.store, alice) == []
    with pytest.raises(GatewayError) as caught:
        session_pin_routes.set_pinned(client.store, bob, "missing", True)
    assert caught.value.error_code == "frame_not_found"
