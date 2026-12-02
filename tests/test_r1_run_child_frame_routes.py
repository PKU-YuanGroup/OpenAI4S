"""R1-RUN-6: a sub-agent's frame id on a Session-only read is a 404, not a 500.

A delegated child's page is open in the workbench and asks the same reads a
Session page does. Six of them answered ``500 internal error`` for a child
frame (the services raised ``ValueError("... require a root frame")``):
``context``, ``security``, ``delegations``, ``branches``, ``session/export``
and ``session/export-html``. Each now answers ``404 not_a_session_root`` with
a GatewayError body, the code the codebase already uses for Session-only
routes; an unknown id is still ``404 session not found``.
"""

from __future__ import annotations

import pytest

from tests.test_attention_view import _Client

ROUTES = (
    "context",
    "security",
    "delegations",
    "branches",
    "session/export",
    "session/export-html",
)


@pytest.fixture
def client(tmp_path):
    node = _Client(tmp_path)
    try:
        yield node
    finally:
        node.close()


@pytest.mark.parametrize("route", ROUTES)
def test_a_sub_frame_gets_a_clean_404(client, route):
    root = client.session("Delegating run")
    child = client.store.new_frame(
        parent_id=root, project_id=client.project_id, kind="delegate", depth=1
    )

    status, body = client.get(f"/frames/{child}/{route}")

    assert status == 404, body
    assert body["code"] == "not_a_session_root"
    assert "sub-frame" in body["error"]


@pytest.mark.parametrize("route", ROUTES)
def test_an_unknown_frame_is_still_session_not_found(client, route):
    status, body = client.get(f"/frames/f-nosuchframe0/{route}")

    assert status == 404, body
    assert body["code"] != "not_a_session_root"
