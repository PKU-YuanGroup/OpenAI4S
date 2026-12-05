"""R3-NET-3: a session's network approval is revoked for that session alone.

Since R1-NET-13 an approval with no rule behind it (given "once", unattended
or by the Guardian) is a grant bound to the session that asked, listed on
Settings -> Network as one row per session. Each such row's revoke was still
R1-NET-5's ``DELETE /network/grants/{host}``, written when every grant was
process-wide:

* it took the host back from *every* session, so revoking session A's row
  also revoked session B's grant of the same host -- in team mode, another
  member's;
* it is an administrator's route in team mode (``team_policy``), so a member
  could not take back what their own session was approved: the page answered
  "You may not revoke this grant. Ask an administrator."

Now a session's grant is revoked through
``DELETE /frames/{session}/network-grants/{host}``, behind the gateway's
frame scope guard like every frame-addressed route: whoever controls the
session may revoke its grants, another session's grant of the host stays,
and a member who may not see the session is answered 404. The process-wide
route is unchanged (an operator's grant, or a host taken back from every
session at once, by an administrator).

Offline: the team daemon listens on loopback; nothing dials out.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r1_net_team_guard_methods import _send
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _login,
    _post,
    _TeamDaemon,
)

daemon = _scope.daemon
_call = _scope._call
_rows = _scope._rows
_sessions = _scope._sessions
_covered = _scope._covered

HOST = _scope.HOST


def _bind(root: str, host: str = HOST) -> None:
    """What an approval given once leaves: a grant bound to ``root``."""

    egress.grant_domain(
        host,
        origin={
            "source": "request_network_access",
            "frame_id": root,
            "root_frame_id": root,
        },
    )


def test_revoking_one_sessions_row_leaves_another_sessions_grant(daemon):
    config, store, handler = daemon
    _a, _b, frame_a, frame_b = _sessions(config, store)
    _bind(frame_a)
    _bind(frame_b)
    rows = {g["root_frame_id"]: g for g in _rows(handler) if g["host"] == HOST}
    assert set(rows) == {frame_a, frame_b}
    assert rows[frame_a]["revoke"] == {
        "method": "DELETE",
        "path": f"/frames/{frame_a}/network-grants/{HOST}",
    }

    code, body = _call(handler, "DELETE", rows[frame_a]["revoke"]["path"])
    assert code == 200
    assert [g["root_frame_id"] for g in body["grants"] if g["host"] == HOST] == [
        frame_b
    ]
    assert not _covered(frame_a)
    assert _covered(frame_b)


def test_a_session_grant_not_there_is_a_404(daemon):
    from openai4s.server.errors import GatewayError

    config, store, handler = daemon
    _a, _b, frame_a, frame_b = _sessions(config, store)
    _bind(frame_b)
    with pytest.raises(GatewayError) as missing:
        _call(handler, "DELETE", f"/frames/{frame_a}/network-grants/{HOST}")
    assert missing.value.code == 404
    assert missing.value.error_code == "grant_not_found"
    assert _covered(frame_b)


def test_an_operator_grant_keeps_the_process_wide_revoke(daemon):
    _config, _store, handler = daemon
    egress.grant_domain("operator.example")
    (row,) = _rows(handler)
    assert row["scope"] == "process"
    assert row["revoke"]["path"] == "/network/grants/operator.example"


@pytest.fixture()
def team(tmp_path: Path):
    node = _TeamDaemon(tmp_path)
    try:
        node.seed_user("root", "fake-pw-r", role="admin")
        node.users = {
            name: node.seed_user(name, f"fake-pw-{name[0]}")
            for name in ("alice", "bob")
        }
        yield node
    finally:
        egress.reset_grants()
        node.close()


def _session_of(team, name: str, cookie: str) -> str:
    """A session ``name`` creates in a project of their own."""

    project = team.store.create_project(name=f"{name}-proj", description="", context="")
    pid = str(project["project_id"] if isinstance(project, dict) else project)
    team.store.governance.set_member(pid, team.users[name]["id"])
    status, raw = _post(team.port, "/api/v1/frames", {"project_id": pid}, cookie=cookie)
    assert status == 200, raw[-300:]
    made = json.loads(raw.split(b"\r\n\r\n", 1)[1])
    return str(made.get("frame_id") or made.get("id"))


def _grants(team, cookie: str) -> list[dict]:
    status, raw = _send(team.port, "GET", "/api/v1/network/settings", cookie=cookie)
    assert status == 200, raw[:300]
    return [g for g in json.loads(raw)["grants"] if g["scope"] != "once"]


def test_a_member_revokes_their_own_sessions_approval(team):
    alice = _login(team, "alice", "fake-pw-a")
    bob = _login(team, "bob", "fake-pw-b")
    mine = _session_of(team, "alice", alice)
    theirs = _session_of(team, "bob", bob)
    _bind(mine)
    _bind(theirs)
    (row,) = _grants(team, alice)
    assert row["root_frame_id"] == mine

    # Another member may not take it back, nor learn the session exists.
    path = f"/api/v1/frames/{mine}/network-grants/{HOST}"
    status, _raw = _send(team.port, "DELETE", path, cookie=bob)
    assert status == 404
    assert HOST in egress.granted_domains(frame_id=mine)

    # Its owner revokes it through the route the page lists for it.
    method, route = row["revoke"]["method"], row["revoke"]["path"]
    status, raw = _send(team.port, method, "/api/v1" + route, cookie=alice)
    assert status == 200, (route, raw[-300:])
    assert _grants(team, alice) == []
    assert HOST not in egress.granted_domains(frame_id=mine)
    # Bob's own approval of the same host is his, and stays.
    assert HOST in egress.granted_domains(frame_id=theirs)
    assert [g["root_frame_id"] for g in _grants(team, bob)] == [theirs]


def test_a_member_who_may_only_read_the_session_is_told_whose_it_is(team):
    """R3-NET-9: the refusal the page words as "only this session's owner"."""

    alice = _login(team, "alice", "fake-pw-a")
    bob = _login(team, "bob", "fake-pw-b")
    project = team.store.create_project(name="shared", description="", context="")
    pid = str(project["project_id"] if isinstance(project, dict) else project)
    for name in ("alice", "bob"):
        team.store.governance.set_member(pid, team.users[name]["id"])
    status, raw = _post(team.port, "/api/v1/frames", {"project_id": pid}, cookie=alice)
    assert status == 200, raw[-300:]
    made = json.loads(raw.split(b"\r\n\r\n", 1)[1])
    shared = str(made.get("frame_id") or made.get("id"))
    _bind(shared)

    # Bob may read the session, so he sees its row ...
    (row,) = _grants(team, bob)
    assert row["root_frame_id"] == shared
    # ... and its revoke is refused by session control, not by role.
    method, route = row["revoke"]["method"], row["revoke"]["path"]
    status, raw = _send(team.port, method, "/api/v1" + route, cookie=bob)
    assert status == 403, raw[:300]
    assert json.loads(raw)["code"] == "owner_only"
    assert HOST in egress.granted_domains(frame_id=shared)
