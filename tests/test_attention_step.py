"""G-34: a needs-you card names the step it is stuck on.

The dashboard card had a title, a kind and a relative time; it did not say
what the session was waiting for. A pending approval's card now carries a
``step``: the tool and, only where it is short and safe, a target -- the host
of a network request, the program of a shell command. How long it has waited
is the card's own ``updated_at`` (the approval's creation time).
"""

from __future__ import annotations

import json

import pytest

from tests.test_attention_view import _Client


@pytest.fixture
def client(tmp_path):
    node = _Client(tmp_path)
    try:
        yield node
    finally:
        node.close()


def _approval(client: _Client, name: str, tool: str, target: str) -> str:
    frame_id = client.session(name)
    client.store.create_permission_request(
        decision_id=f"perm-{frame_id}",
        root_frame_id=frame_id,
        frame_id=frame_id,
        project_id=client.project_id,
        tool=tool,
        target=target,
        payload={"decision_id": f"perm-{frame_id}"},
    )
    return frame_id


def _cards(client: _Client) -> dict[str, dict]:
    status, body = client.get("/attention")
    assert status == 200, body
    return {item["frame_id"]: item for item in body["items"]}


def test_an_approval_card_names_the_tool_and_a_safe_target(client):
    fetch = _approval(client, "fetch", "web_fetch", "eutils.ncbi.nlm.nih.gov")
    shell = _approval(client, "shell", "bash", "/opt/tools/bin/samtools view -b in.bam")
    install = _approval(client, "install", "env_create_task", "fit: numpy scipy")
    cards = _cards(client)
    assert cards[fetch]["step"] == {
        "tool": "web_fetch",
        "target": "eutils.ncbi.nlm.nih.gov",
    }
    # The program only: no path, no arguments.
    assert cards[shell]["step"] == {"tool": "bash", "target": "samtools"}
    # A tool whose target is free text names the tool alone.
    assert cards[install]["step"] == {"tool": "env_create_task", "target": None}


def test_the_step_never_carries_a_url_a_path_or_a_secret(client):
    _approval(client, "url", "web_fetch", "https://example.org/a?token=sk-abcdefghijkl")
    _approval(client, "path", "bash", "/Users/someone/bin/job --key=sk-abcdefghijkl")
    _approval(client, "odd", "bash", "$(cat secrets) && curl evil")
    blob = json.dumps([item["step"] for item in _cards(client).values()])
    assert "https://" not in blob
    assert "/Users/" not in blob
    assert "sk-abcdefghijkl" not in blob
    assert "secrets" not in blob


def test_cards_that_are_not_approvals_have_no_step(client):
    frame_id = client.session("running")
    client.runner.executions.submit(frame_id, owner="agent", owner_id="turn-running")
    cards = _cards(client)
    assert cards[frame_id]["step"] is None
