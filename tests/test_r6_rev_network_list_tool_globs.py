"""R6-REV-6: a rule that answers the network card through its tool's glob is listed.

A saved permission rule names a tool, and the gate matches that name the way
it matches a rule's pattern: ``request_*`` is a rule for
``request_network_access``, and so are ``*_access``,
``request_network_acces?`` and ``[r]equest_network_access``. Written with
``*`` for its pattern, such a rule approves every network request without a
card.

Settings -> Network lists "what is in effect now". It looked the rules up
under two tool names, ``request_network_access`` and the literal ``*``
(R3-NET-2). A rule that reached this tool through any other spelling was no
row: every request was approved, and the page showed nothing that approved
them.

Now the list takes the rules the gate takes for this tool
(``PermissionRepository.rules_for_tool``), and judges each one as before:
its scope, who may read it, whether its pattern can match a host at all.
Like a rule for every tool it is listed as ``auto_approve``: only a rule
written for ``request_network_access`` by name, with a host for its pattern,
is a grant in itself (R2-13).

Offline: nothing here dials out. No one attends this daemon (unattended
approval is ``deny``), so a request is approved only when a rule approves it.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.storage.permissions import perm_match
from tests import test_r1_net_approval_scope as _scope
from tests.test_r4_lead_network_list_inert_rules import _allow

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = "listed.example"

#: Tool names that are not this tool's and that the gate reads as covering it.
TOOL_GLOBS = [
    "request_*",
    "*_access",
    "request_network_acces?",
    "[r]equest_network_access",
    "*network*",
    # A prefix rule's stem is the bare name (G-90).
    "request_network_access *",
]


def _rule_rows(handler) -> set[tuple[str, str, str]]:
    return {
        (str(row["host"]), str(row["effect"]), str(row.get("tool") or ""))
        for row in _rows(handler)
        if row.get("source") == "permission rule"
    }


@pytest.mark.parametrize("tool", TOOL_GLOBS)
def test_a_rule_for_a_tool_glob_answers_the_card_and_is_a_row(daemon, tool):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    assert tool != TOOL and perm_match(TOOL, tool)
    _allow(store, "*", tool=tool)

    result = a(TOOL, [{"domain": HOST}])

    # The rule approved the request ...
    assert result.get("ok") is True, result
    # ... and the page that lists what is in effect shows the rule.
    assert ("*", "auto_approve", tool) in _rule_rows(handler)


@pytest.mark.parametrize("tool", ["request_*", "*_access"])
def test_the_row_revokes_the_rule_that_answered(daemon, tool):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _allow(store, "*", tool=tool)
    (row,) = [
        row
        for row in _rows(handler)
        if row.get("source") == "permission rule" and row.get("tool") == tool
    ]

    code, _body = _scope._call(handler, row["revoke"]["method"], row["revoke"]["path"])

    assert code == 200
    assert _rule_rows(handler) == set()
    assert a(TOOL, [{"domain": HOST}]).get("ok") is not True


def test_a_tool_glob_with_a_host_for_its_pattern_opens_nothing_by_itself(daemon):
    """Only a rule for the tool by name is a grant in itself (R2-13)."""

    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _allow(store, HOST, tool="request_*")

    assert (HOST, "auto_approve", "request_*") in _rule_rows(handler)
    from openai4s.security import egress_proxy
    from openai4s.server.skill_network_admission import frame_scope

    with frame_scope(frame_a):
        assert egress.ask_host(f"https://{HOST}/") is not None
    assert not egress_proxy.policy_decision(HOST, 443, frame_id=frame_a).allowed


@pytest.mark.parametrize("tool", ["request_env*", "bash", "web_*", "request_network"])
def test_a_rule_for_other_tools_is_no_row_and_answers_no_card(daemon, tool):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    assert not perm_match(TOOL, tool)
    _allow(store, "*", tool=tool)

    assert a(TOOL, [{"domain": HOST}]).get("ok") is not True
    assert _rule_rows(handler) == set()


@pytest.mark.parametrize("pattern", ["data/*.csv", "*.Example.ORG", "   ", "*."])
def test_a_tool_glob_rule_that_can_match_no_host_is_still_no_row(daemon, pattern):
    """The rows that are new are judged like the others (R4-LEAD-2, R5-REV-7)."""

    _config, store, handler = daemon
    _allow(store, pattern, tool="request_*")

    assert _rule_rows(handler) == set()


def test_a_rule_saved_with_no_tool_name_is_read_as_one_for_every_tool(daemon):
    """The gate reads an empty tool name as ``*``; so does the list."""

    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            ("perm_no_tool", "global", "", "", "*", "allow", 1, 1),
        )
        store._conn.commit()

    assert a(TOOL, [{"domain": HOST}]).get("ok") is True
    # Listed, and as a rule for every tool: the page says of such a row that
    # revoking it makes the other tools ask again.
    assert [
        (row["rule_id"], row["tool"])
        for row in _rows(handler)
        if row.get("source") == "permission rule"
    ] == [("perm_no_tool", "*")]


def test_the_rules_for_the_tool_by_name_are_listed_first(daemon):
    """As they were when the list read two names: its own, then ``*``."""

    _config, store, handler = daemon
    _allow(store, "*", tool="*")
    _allow(store, "*.b.example", tool="request_*")
    _allow(store, "*.a.example", tool=TOOL)

    assert [
        (row["host"], row["tool"])
        for row in _rows(handler)
        if row.get("source") == "permission rule"
    ] == [("*.a.example", TOOL), ("*", "*"), ("*.b.example", "request_*")]


def test_the_store_hands_out_the_rules_the_gate_reads_for_a_tool(daemon):
    _config, store, _handler = daemon
    for tool in ("request_*", "bash", TOOL, "*", "web_*"):
        _allow(store, "*", tool=tool)
    store.set_permission_rule(
        scope="conversation",
        scope_id="frame-1",
        tool="*_access",
        pattern="*",
        decision="deny",
    )

    answering = store.get_permission_rules_for_tool(TOOL)

    # The tool's own first; then by scope, and in the order they were saved.
    assert [(rule["tool"], rule["scope"], rule["decision"]) for rule in answering] == [
        (TOOL, "global", "allow"),
        ("*_access", "conversation", "deny"),
        ("request_*", "global", "allow"),
        ("*", "global", "allow"),
    ]
