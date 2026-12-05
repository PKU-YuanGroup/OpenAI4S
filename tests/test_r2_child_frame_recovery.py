"""R2-19: a sub-agent's frame is offered no recovery action, and refused one cleanly.

``POST /frames/{child}/recovery/actions/{restore|retry|restart_fresh}``
answered ``500 internal error`` (the runner's ``_state`` raised
``ValueError("Web session operations require a root frame id")``), while
``GET /frames/{child}/recovery/actions`` listed ``restart_fresh`` as enabled:
a sub-agent's page offered "restart fresh", and confirming it got the 500.

The POST now answers ``404 not_a_session_root`` -- the code the other
Session-only routes use (R1-RUN-6) -- and the list offers nothing on a
sub-frame, saying why. A Session's own list and an unknown frame are as
before.
"""

from __future__ import annotations

import pytest

from openai4s.server.session_domain import SUB_FRAME_RECOVERY_REASON
from tests.test_attention_view import _Client

ACTIONS = ("restore", "retry", "restart_fresh")


@pytest.fixture
def client(tmp_path):
    node = _Client(tmp_path)
    try:
        yield node
    finally:
        node.close()


def _child(client) -> tuple[str, str]:
    root = client.session("Delegating run")
    child = client.store.new_frame(
        parent_id=root, project_id=client.project_id, kind="delegate", depth=1
    )
    return root, child


@pytest.mark.parametrize("action", ACTIONS)
def test_a_recovery_action_on_a_sub_frame_is_a_clean_404(client, action):
    _root, child = _child(client)

    status, body = client._call(
        "POST", f"/frames/{child}/recovery/actions/{action}", body={"confirm": True}
    )

    assert status == 404, body
    assert body["code"] == "not_a_session_root"
    assert "sub-frame" in body["error"]


def test_a_sub_frame_is_offered_no_recovery_action(client):
    root, child = _child(client)

    status, body = client.get(f"/frames/{child}/recovery/actions")

    assert status == 200, body
    assert [action["id"] for action in body["actions"]] == list(ACTIONS)
    assert [action["enabled"] for action in body["actions"]] == [False] * 3
    assert {action["reason"] for action in body["actions"]} == {
        SUB_FRAME_RECOVERY_REASON
    }

    # The Session's own list is as it was: a fresh restart is on offer.
    status, body = client.get(f"/frames/{root}/recovery/actions")
    assert status == 200, body
    offered = {action["id"]: action for action in body["actions"]}
    assert offered["restart_fresh"]["enabled"] is True
    assert offered["restart_fresh"]["reason"] is None


@pytest.mark.parametrize("action", ACTIONS)
def test_an_unknown_frame_is_still_session_not_found(client, action):
    status, body = client._call(
        "POST", f"/frames/f-nosuchframe0/recovery/actions/{action}", body={}
    )

    assert status == 404, body
    assert body.get("code") != "not_a_session_root"
