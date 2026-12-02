"""R1-MEM: a team member's memory review queue holds only what they may decide.

``GET /memory/pending?project_id=<P>`` reads P plus the global tier, as the
other memory reads do. In team mode the global tier is the operator's
(``team_policy.may_use_memory_scope``): a member can neither keep nor dismiss
a global row -- the decision routes answer 404. The queue still listed the
global tier's undecided proposals to every member: cards with Keep and
Dismiss buttons that could only fail, carrying the operator's unconfirmed
claims about themselves (H-42 ``held`` rows, from before team mode).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _get,
    _login,
    _post,
    _TeamDaemon,
)


@pytest.fixture()
def daemon(tmp_path: Path):
    node = _TeamDaemon(tmp_path)
    node.seed_user("root", "fake-pw-r", role="admin")
    node.seed_user("alice", "fake-pw-a")
    try:
        yield node
    finally:
        node.close()


def _body(raw: bytes) -> dict:
    return json.loads(raw.split(b"\r\n\r\n", 1)[1].decode("utf-8"))


def _propose(store, scope, text, status="pending", block="project"):
    return store.add_memory(
        content=text,
        block=block,
        project_id=scope,
        source="auto",
        status=status,
        evidence=["f-1"],
    )


def test_a_member_is_not_shown_the_operators_global_proposals(daemon):
    alice = _login(daemon, "alice", "fake-pw-a")
    status, raw = _post(
        daemon.port, "/api/v1/projects", {"name": "alice-lab"}, cookie=alice
    )
    assert status == 200, raw[:300]
    pid = str(_body(raw)["project_id"])
    own = _propose(daemon.store, pid, "Counts are in counts.csv")
    held = _propose(
        daemon.store, "global", "Has a hearing impairment", "held", block="user"
    )

    status, raw = _get(
        daemon.port, f"/api/v1/memory/pending?project_id={pid}", cookie=alice
    )
    assert status == 200, raw[:300]
    queue = _body(raw)
    listed = [
        row["memory_id"] for rows in (queue["pending"], queue["held"]) for row in rows
    ]
    assert listed == [own["memory_id"]]

    # The member could not have decided it anyway.
    status, _ = _post(
        daemon.port,
        f"/api/v1/memory/{held['memory_id']}/dismiss?project_id=global",
        {},
        cookie=alice,
    )
    assert status == 404

    # The operator still sees it in the same project's queue.
    root = _login(daemon, "root", "fake-pw-r")
    status, raw = _get(
        daemon.port, f"/api/v1/memory/pending?project_id={pid}", cookie=root
    )
    assert status == 200, raw[:300]
    held_ids = [row["memory_id"] for row in _body(raw)["held"]]
    assert held_ids == [held["memory_id"]]
