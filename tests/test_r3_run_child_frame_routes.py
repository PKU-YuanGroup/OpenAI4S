"""R3-RUN-4: every Session-only route answers a sub-agent's frame id with a 404.

R2-19 made ``POST /frames/{child}/recovery/actions/{action}`` answer
``404 not_a_session_root`` instead of ``500 internal error``. The 500 came
from ``SessionRunner._state``, which raised a bare
``ValueError("Web session operations require a root frame id")`` for a
sub-frame, and that guard was wired to the one route. Asked with a child
frame's id through the routed handler, eight more answered 500: creating a
checkpoint (both spellings), activating a branch, refreshing a compute task,
installing a package, sending a message, revising a plan, and deleting the
"session".

``_state`` now raises the same ``404 not_a_session_root`` (still a
``ValueError`` for in-process callers), and deleting a sub-frame is refused
the same way. Nothing is written for the child: no checkpoint, no message,
and the frame is still there.
"""

from __future__ import annotations

import pytest

from tests.test_attention_view import _Client

ROUTES = [
    ("POST", "/frames/{c}/checkpoints", {}),
    ("POST", "/frames/{c}/branches/checkpoints", {}),
    ("POST", "/frames/{c}/branches/b-any/activate", {}),
    ("POST", "/frames/{c}/compute/tasks/job-any/refresh", {}),
    ("POST", "/frames/{c}/kernel/install", {"packages": []}),
    ("POST", "/frames/{c}/message", {"text": "hi", "wait": False}),
    ("POST", "/frames/{c}/plan/revise", {"feedback": "shorter"}),
    ("DELETE", "/frames/{c}", None),
]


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


@pytest.mark.parametrize(("method", "route", "body"), ROUTES)
def test_a_session_only_route_refuses_a_sub_frame_with_404(client, method, route, body):
    root, child = _child(client)

    status, payload = client._call(method, route.format(c=child), body=body)

    assert status == 404, payload
    assert payload["code"] == "not_a_session_root"
    # Nothing was written for, or taken from, the sub-agent's frame.
    assert client.store.get_frame(child) is not None
    assert client.store.list_messages(child) == []
    assert client.store.list_messages(root) == []


def test_the_session_itself_is_still_served(client):
    root, _child_id = _child(client)

    status, body = client._call("POST", f"/frames/{root}/checkpoints", body={})
    assert status == 200, body


def test_the_runner_still_refuses_a_sub_frame_as_a_value_error(client):
    _root, child = _child(client)

    with pytest.raises(ValueError, match="require a root frame id"):
        client.runner._state(child, client.project_id)
