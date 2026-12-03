"""R9-LOOK-1: changing a network rule's decision changes that rule.

Settings -> Permissions changes a rule's decision by sending the rule's text
back with the new decision (``POST /permissions``), and the Store finds the
row to change by that text. Since R3-NET-6 the text of a rule for
``request_network_access`` is stored as the host it names, and since R7-REV-6
it is stored one way for an allow and another for a deny or an ask: a deny
keeps a character class as it was typed, and an allow keeps it in lower case
where that names the same hosts.

So the text a row was found by was no longer the text that was sent. A deny
kept as ``[A-C]y.blocked.example``, changed to an allow on the page, was
looked for as ``[a-c]y.blocked.example``, not found, and stored as a second
row. The page said "Rule updated" and showed Allow; the deny was still there
and still denied every host it named. The same for any row a released build
kept as it was typed (``Example.ORG``, ``*.example.org:443``, a URL): in
1.0.2 the change was made in the row, and here it made another.

Now the row whose text is the text that was sent, under another decision, is
the rule being changed. It is stored as a rule typed with that text and the
new decision would be, in the same row, and where another row already holds
that text the two become one.

Found by trying the page on the last commit of the round: five reviews of
the code had not changed a rule's decision there.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_rule_spellings import _post_rule

daemon = _scope.daemon

TOOL = "request_network_access"
DECISIONS = ("allow", "deny", "ask")
U_UMLAUT = chr(0xFC)
SHARP_S = chr(0xDF)


def _rows(store, tool: str = TOOL) -> list[dict]:
    return [
        row for row in store.get_permission_rules(scope="global") if row["tool"] == tool
    ]


def _texts(store) -> set[tuple[str, str]]:
    return {(row["pattern"], row["decision"]) for row in _rows(store)}


def _kept_as_typed(
    store,
    pattern: str,
    decision: str,
    *,
    rule_id: str = "perm_kept",
    scope: str = "global",
    scope_id: str = "",
    tool: str = TOOL,
) -> str:
    """A row as a released build stored it: the text as it was typed."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (rule_id, scope, scope_id, tool, pattern, decision, 1, 1),
        )
        store._conn.commit()
    return rule_id


def _change(handler, row: dict, decision: str) -> str:
    """What the page sends when the decision of ``row`` is changed."""

    return _post_rule(
        handler,
        scope=row["scope"],
        scope_id=row["scope_id"],
        tool=row["tool"],
        pattern=row["pattern"],
        decision=decision,
    )


def _decides(store, host: str) -> str:
    return store.resolve_permission(
        root_frame_id=None, project_id=None, tool=TOOL, pattern_input=host
    )


def _stored_as(text: str, decision: str) -> str:
    """What a rule typed ``text`` with ``decision`` is stored as."""

    if decision == "allow":
        return egress.rule_pattern(text)
    return egress.deny_rule_pattern(text)


# -- a rule this build stored --------------------------------------------------


def test_a_deny_kept_with_its_capitals_becomes_the_allow_it_was_changed_to(daemon):
    _config, store, handler = daemon
    rule_id = _post_rule(
        handler,
        scope="global",
        tool=TOOL,
        pattern="[A-C]y.blocked.example",
        decision="deny",
    )
    (row,) = _rows(store)
    assert row["pattern"] == "[A-C]y.blocked.example"
    assert _decides(store, "ay.blocked.example") == "deny"

    changed = _change(handler, row, "allow")

    assert changed == rule_id
    assert _texts(store) == {("[a-c]y.blocked.example", "allow")}
    assert _decides(store, "ay.blocked.example") == "allow"

    # And back, by the text the page shows after it reads the rules again.
    (row,) = _rows(store)
    back = _change(handler, row, "deny")

    assert back == rule_id
    assert _texts(store) == {("[a-c]y.blocked.example", "deny")}
    assert _decides(store, "ay.blocked.example") == "deny"


def test_the_row_keeps_when_it_was_made(daemon):
    _config, store, handler = daemon
    _kept_as_typed(store, "[A-C]y.blocked.example", "deny")

    _change(handler, store.get_permission_rule("perm_kept"), "allow")

    row = store.get_permission_rule("perm_kept")
    assert row["created_at"] == 1
    assert row["updated_at"] > 1


# -- a row a released build kept as it was typed -------------------------------

#: ``(as it was kept, its decision, the decision it is changed to, what it
#: is stored as then, a host it names)``.
KEPT = [
    ("Example.ORG", "deny", "allow", "example.org", "example.org"),
    ("Example.ORG", "allow", "deny", "example.org", "example.org"),
    ("Example.ORG", "deny", "ask", "example.org", "example.org"),
    ("Example.ORG", "ask", "allow", "example.org", "example.org"),
    ("*.example.org:443", "allow", "deny", "*.example.org", "a.example.org"),
    ("*.example.org:443", "deny", "allow", "*.example.org", "a.example.org"),
    ("https://example.org/a/page", "deny", "allow", "example.org", "example.org"),
    ("XN--STRAE-OQA.de", "deny", "allow", "xn--strae-oqa.de", "xn--strae-oqa.de"),
    (
        "b" + U_UMLAUT + "cher.example",
        "ask",
        "deny",
        "xn--bcher-kva.example",
        "xn--bcher-kva.example",
    ),
    ("[A-C]x.Example.ORG", "deny", "allow", "[a-c]x.example.org", "ax.example.org"),
]


@pytest.mark.parametrize("kept, was, to, stored, host", KEPT, ids=ascii)
def test_a_row_kept_as_typed_is_changed_where_it_is(
    daemon, kept, was, to, stored, host
):
    _config, store, handler = daemon
    _kept_as_typed(store, kept, was)
    assert stored == _stored_as(kept, to) != kept

    changed = _change(handler, store.get_permission_rule("perm_kept"), to)

    assert changed == "perm_kept"
    assert _texts(store) == {(stored, to)}
    assert _decides(store, host) == to


def test_a_deny_left_behind_no_longer_denies_what_was_allowed(daemon):
    """What the second row did: the page showed Allow and the host stayed denied."""

    _config, store, handler = daemon
    _post_rule(handler, scope="global", tool=TOOL, pattern="*", decision="ask")
    _kept_as_typed(store, "Example.ORG", "deny")
    assert _decides(store, "example.org") == "deny"

    _change(handler, store.get_permission_rule("perm_kept"), "allow")

    assert _decides(store, "example.org") == "allow"
    assert _decides(store, "other.example") == "ask"
    assert _texts(store) == {("*", "ask"), ("example.org", "allow")}


# -- two rows that are one rule once it is changed -----------------------------


@pytest.mark.parametrize("held", ["ask", "deny", "allow"])
def test_where_another_row_holds_that_text_the_two_become_one(daemon, held):
    _config, store, handler = daemon
    _kept_as_typed(store, "Example.ORG", "deny")
    other = _post_rule(
        handler, scope="global", tool=TOOL, pattern="example.org", decision=held
    )
    assert len(_rows(store)) == 2

    changed = _change(handler, store.get_permission_rule("perm_kept"), "allow")

    assert changed == other
    assert _texts(store) == {("example.org", "allow")}
    assert store.get_permission_rule("perm_kept") is None
    assert _decides(store, "example.org") == "allow"


# -- what is left as it was ----------------------------------------------------


def test_the_same_decision_sent_again_leaves_a_kept_row(daemon):
    """Typed again with its own decision, a kept deny is not rewritten."""

    _config, store, handler = daemon
    _kept_as_typed(store, "Example.ORG", "deny")

    typed = _post_rule(
        handler, scope="global", tool=TOOL, pattern="Example.ORG", decision="deny"
    )

    assert typed != "perm_kept"
    assert _texts(store) == {("Example.ORG", "deny"), ("example.org", "deny")}


def test_a_row_of_that_text_elsewhere_is_left(daemon):
    _config, store, handler = daemon
    _kept_as_typed(store, "Example.ORG", "deny", rule_id="perm_global")
    _kept_as_typed(
        store,
        "Example.ORG",
        "deny",
        rule_id="perm_project",
        scope="project",
        scope_id="p1",
    )
    _kept_as_typed(store, "Example.ORG", "deny", rule_id="perm_tool", tool="web_fetch")

    _change(handler, store.get_permission_rule("perm_global"), "allow")

    def read(rule_id: str) -> tuple[str, str]:
        row = store.get_permission_rule(rule_id)
        return row["pattern"], row["decision"]

    assert read("perm_global") == ("example.org", "allow")
    assert read("perm_project") == ("Example.ORG", "deny")
    assert read("perm_tool") == ("Example.ORG", "deny")


#: Where a row holding the text is not the rule a change made here is about.
ELSEWHERE = {
    "another_tool": {"scope": "project", "scope_id": "p1", "tool": "web_fetch"},
    "another_scope_id": {"scope": "project", "scope_id": "p2", "tool": TOOL},
    "another_scope": {"scope": "conversation", "scope_id": "p1", "tool": TOOL},
}


@pytest.mark.parametrize("where", list(ELSEWHERE.values()), ids=list(ELSEWHERE))
def test_a_row_elsewhere_alone_is_not_the_rule_being_changed(daemon, where):
    """No row holds the text here, so what is sent is a rule typed anew.

    Beside a row of this scope and tool the one elsewhere is not looked at
    (the test above); alone, it is the only row a lookup that left out the
    tool, the scope or the scope's id could find.
    """

    _config, store, _handler = daemon
    _kept_as_typed(store, "Example.ORG", "deny", rule_id="perm_elsewhere", **where)

    typed = store.set_permission_rule(
        scope="project",
        scope_id="p1",
        tool=TOOL,
        pattern="Example.ORG",
        decision="allow",
    )

    def read(rule_id: str) -> tuple[str, str, str, str, str]:
        row = store.get_permission_rule(rule_id)
        return (
            row["scope"],
            row["scope_id"],
            row["tool"],
            row["pattern"],
            row["decision"],
        )

    assert typed != "perm_elsewhere"
    assert read("perm_elsewhere") == (
        where["scope"],
        where["scope_id"],
        where["tool"],
        "Example.ORG",
        "deny",
    )
    assert read(typed) == ("project", "p1", TOOL, "example.org", "allow")


def test_a_rule_for_another_tool_is_changed_where_it_is_as_before(daemon):
    _config, store, handler = daemon
    rule_id = _post_rule(
        handler,
        scope="global",
        tool="read_file",
        pattern="Data/X.csv",
        decision="allow",
    )

    again = _post_rule(
        handler,
        scope="global",
        tool="read_file",
        pattern="Data/X.csv",
        decision="deny",
    )

    assert again == rule_id
    row = store.get_permission_rule(rule_id)
    assert (row["pattern"], row["decision"]) == ("Data/X.csv", "deny")


def test_a_rule_typed_anew_is_another_row_as_before(daemon):
    _config, store, handler = daemon
    first = _post_rule(
        handler, scope="global", tool=TOOL, pattern="*", decision="allow"
    )

    second = _post_rule(
        handler, scope="global", tool=TOOL, pattern="Example.ORG", decision="deny"
    )

    assert first != second
    assert _texts(store) == {("*", "allow"), ("example.org", "deny")}
    assert _decides(store, "example.org") == "deny"


# -- sweep ---------------------------------------------------------------------

#: Texts as they are typed for a rule: a host, a glob, a class, a port, a
#: URL, an international name, an address.
TYPED = [
    "example.org",
    "Example.ORG",
    ".example.org",
    "example.org.",
    "  example.org  ",
    "example.org" + chr(0x3002),
    "example.org:443",
    "*.example.org",
    "*.Example.org:443",
    "*.de",
    "*",
    "ex?mple.org",
    "[A-C]x.example.org",
    "[a-c]x.example.org:8443",
    "[!A-Z]*.Example.ORG",
    "[0-Z]x.example.org",
    "api-[0-9].example.org:*",
    "[a:b]*.example.org:443",
    "https://Example.org/a?b",
    "https://*.example.org:8443/a",
    "b" + U_UMLAUT + "cher.example",
    "*.B" + chr(0xDC) + "CHER.example",
    "stra" + SHARP_S + "e.de",
    "STRA" + chr(0x1E9E) + "E.DE",
    "xn--strae-oqa.de",
    chr(0x13A0) + chr(0x13A1) + ".example",
    "192.0.2.7",
    "192.0.2.7:8080",
    "[2001:db8::1]",
    "[2001:DB8::1]:443",
    "2001:db8::1",
]


def test_a_stored_rule_changed_to_another_decision_is_one_row(daemon):
    _config, store, _handler = daemon
    moved = kept = 0
    for typed, (was, to) in itertools.product(
        TYPED, itertools.permutations(DECISIONS, 2)
    ):
        rule_id = store.set_permission_rule(
            scope="global", tool=TOOL, pattern=typed, decision=was
        )
        (row,) = _rows(store)
        sent = row["pattern"]

        again = store.set_permission_rule(
            scope="global", tool=TOOL, pattern=sent, decision=to
        )

        case = ascii((typed, was, to))
        assert again == rule_id, case
        assert _texts(store) == {(_stored_as(sent, to), to)}, case
        if _stored_as(sent, to) == sent:
            kept += 1
        else:
            moved += 1
        store.delete_permission_rule(rule_id)
        assert _rows(store) == []

    # Both halves are tried: a text the new decision stores as it is, where
    # the row was always found, and one it stores another way.
    assert kept > 150 and moved >= 4, (kept, moved)


def test_a_kept_row_changed_to_another_decision_is_one_row(daemon):
    _config, store, _handler = daemon
    moved = 0
    for typed, (was, to) in itertools.product(
        TYPED, itertools.permutations(DECISIONS, 2)
    ):
        _kept_as_typed(store, typed, was)

        again = store.set_permission_rule(
            scope="global", tool=TOOL, pattern=typed, decision=to
        )

        case = ascii((typed, was, to))
        assert again == "perm_kept", case
        assert _texts(store) == {(_stored_as(typed, to), to)}, case
        moved += _stored_as(typed, to) != typed
        store.delete_permission_rule("perm_kept")
        assert _rows(store) == []

    assert moved > 100, moved
