"""R3-NET-2: a rule written for every tool is listed on Settings -> Network.

A saved allow rule whose tool is ``*`` ("allow every tool", which is also
what Settings -> Permissions saves when the tool field is left empty)
answers the card of ``request_network_access`` like any other tool's: under
egress mode ``ask`` every host a page, a download or a Cell asks for is
approved with no one asked, and an explicit request leaves a grant for the
session. ``GET /network/settings`` read the rules of
``request_network_access`` only, so with such a rule the page said "Nothing
is allowed beyond the saved setting above".

Now each allow rule for every tool is a row with ``effect: "auto_approve"``
(since R2-13 such a rule opens no host by itself, whatever its pattern),
``tool: "*"`` and its own rule's revoke; every rule row names its ``tool``.

Offline: nothing here dials out.
"""

from __future__ import annotations

from openai4s.server import network_routes, team_policy
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions
_covered = _scope._covered

HOST = _scope.HOST


def test_a_rule_for_every_tool_is_listed_as_what_it_does(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    assert _rows(handler) == []
    rule = store.set_permission_rule(
        scope="global", scope_id="", tool="*", pattern="*", decision="allow"
    )
    # What it does: a network request passes with no one asked (unattended
    # approval is `deny` in this daemon), and leaves the session a grant.
    result = a("request_network_access", [{"domain": HOST}])
    assert result.get("ok") is True, result
    assert _covered(frame_a)

    every = [g for g in _rows(handler) if g.get("rule_id") == rule]
    assert every == [
        {
            "host": "*",
            "scope": "saved_rule",
            "rule_scope": "global",
            "tool": "*",
            "source": "permission rule",
            "effect": "auto_approve",
            "rule_id": rule,
            "revoke": {"method": "DELETE", "path": f"/permissions/{rule}"},
        }
    ]


def test_a_host_pattern_for_every_tool_approves_and_opens_nothing(daemon):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    rule = store.set_permission_rule(
        scope="conversation",
        scope_id=frame_a,
        tool="*",
        pattern=HOST,
        decision="allow",
    )
    rows = [g for g in _rows(handler) if g.get("rule_id") == rule]
    assert [(g["host"], g["scope"], g["tool"], g["effect"]) for g in rows] == [
        (HOST, "session", "*", "auto_approve")
    ]
    assert rows[0]["root_frame_id"] == frame_a
    assert not _covered(frame_a)  # R2-13: it opens nothing by itself


def test_only_allow_rules_for_every_tool_are_listed(daemon):
    _config, store, handler = daemon
    for decision in ("ask", "deny"):
        store.set_permission_rule(
            scope="global",
            scope_id="",
            tool="*",
            pattern=f"{decision}.example",
            decision=decision,
        )
    assert _rows(handler) == []


def test_a_named_rule_row_names_its_tool(daemon):
    _config, store, handler = daemon
    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern=HOST,
        decision="allow",
    )
    assert [(g["host"], g["tool"], g["effect"]) for g in _rows(handler)] == [
        (HOST, "request_network_access", "grant")
    ]


def test_a_team_member_sees_every_tool_rules_of_their_own_sessions_only(
    daemon, monkeypatch
):
    config, store, _handler = daemon
    _a, _b, frame_a, frame_b = _sessions(config, store)
    for frame in (frame_a, frame_b):
        store.set_permission_rule(
            scope="conversation",
            scope_id=frame,
            tool="*",
            pattern="*",
            decision="allow",
        )
    member = type("Identity", (), {"is_admin": False})()
    monkeypatch.setattr(
        team_policy,
        "may_use_session",
        lambda _store, _identity, session: session == frame_a,
    )
    rows = network_routes.grants_in_effect(store, member)
    assert [(g["tool"], g.get("root_frame_id")) for g in rows] == [("*", frame_a)]
