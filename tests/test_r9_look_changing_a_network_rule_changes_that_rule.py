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
the rule being changed, and no other rule is. It is stored as a rule typed
with that text and the new decision would be, in the same row.

Found by trying the page on the last commit of the round: five reviews of
the code had not changed a rule's decision there.

A review of that fix found what it got wrong, and this file holds both. The
fix made two rows one where another row already held the text the changed
rule would be stored as: the other row took the new decision, a deny it held
included, and the row that was changed was removed. And it stored a deny
typed with a character class as an allow stores it, which is another rule:
``[!A-Z]*.Example.ORG`` denies every host of example.org, the allow it
became opened ``1.example.org``, and changed back it denied that host alone.
Either change is refused now (409 ``rule_change_refused``): nothing is
written, and the answer says what stands in the way. A change is made in the
row only where the decision the rule has reads the same rule in the new text
as in the old one, so a deny or an ask is never narrower for having been an
allow in between. The way back is a change like any other and may be refused:
an allow an older build kept with a class can be made a deny, and not an
allow again.

The route also takes its fields as text and a decision as one of three: a
number for a pattern found a row by the text SQLite reads it as.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress
from openai4s.server.errors import GatewayError
from openai4s.storage.permissions import network_rule_refusal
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


def _refused(handler, **body) -> GatewayError:
    """``POST /permissions`` answered with an error, and nothing else."""

    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: dict(body)
    handler._json = lambda value, code=200: replies.append((code, value))
    with pytest.raises(GatewayError) as refused:
        handler._api("POST", "/permissions")
    assert replies == []
    return refused.value


def _refused_change(handler, row: dict, decision: str) -> GatewayError:
    refused = _refused(
        handler,
        scope=row["scope"],
        scope_id=row["scope_id"],
        tool=row["tool"],
        pattern=row["pattern"],
        decision=decision,
    )
    assert (refused.code, refused.error_code) == (409, "rule_change_refused")
    return refused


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


def test_a_deny_stored_as_it_was_typed_is_changed_where_it_is(daemon):
    """A text every decision stores alike: the row was always found."""

    _config, store, handler = daemon
    rule_id = _post_rule(
        handler, scope="global", tool=TOOL, pattern="*.Example.ORG", decision="deny"
    )
    (row,) = _rows(store)
    assert row["pattern"] == "*.example.org"

    assert _change(handler, row, "allow") == rule_id
    assert _texts(store) == {("*.example.org", "allow")}
    assert _decides(store, "a.example.org") == "allow"

    (row,) = _rows(store)
    assert _change(handler, row, "deny") == rule_id
    assert _texts(store) == {("*.example.org", "deny")}
    assert _decides(store, "a.example.org") == "deny"


#: A deny as it is typed, hosts it denies, and a host its allow form opens
#: or one it denies no longer. The allow form is another rule each time.
CLASSES = [
    ("[A-C]y.blocked.example", ["ay.blocked.example"], "[a-c]y.blocked.example"),
    (
        "[!A-Z]*.Example.ORG",
        ["x.example.org", "a.example.org", "b1.example.org"],
        "[!a-z]*.example.org",
    ),
    ("[a:b]*.example.org", ["a.example.org", "b1.example.org"], "[[]a:b]*.example.org"),
    ("[!:]*", ["example.org", "evil.test"], "[[]!:]*"),
    ("[::1]*", ["1.example"], "[[]::1]*"),
]


@pytest.mark.parametrize("typed, denied, as_an_allow", CLASSES, ids=ascii)
def test_a_deny_an_allow_stores_another_way_is_not_changed_in_place(
    daemon, typed, denied, as_an_allow
):
    """Changed and changed back, such a deny denied less than it had.

    The page shows Deny before and after; what was stored between the two
    was the allow's text, and a deny of that text is another rule.
    """

    _config, store, handler = daemon
    _post_rule(handler, scope="global", tool=TOOL, pattern="*", decision="ask")
    _post_rule(handler, scope="global", tool=TOOL, pattern=typed, decision="deny")
    before = _rows(store)
    (row,) = [r for r in before if r["pattern"] != "*"]
    assert egress.rule_pattern(row["pattern"]) == as_an_allow != row["pattern"]
    assert [_decides(store, host) for host in denied] == ["deny"] * len(denied)

    refused = _refused_change(handler, row, "allow")

    assert as_an_allow in refused.message
    assert "(deny)" in refused.message and "to allow" in refused.message
    assert _rows(store) == before
    assert [_decides(store, host) for host in denied] == ["deny"] * len(denied)


def test_the_row_keeps_when_it_was_made(daemon):
    _config, store, handler = daemon
    _kept_as_typed(store, "Example.ORG", "deny")

    _change(handler, store.get_permission_rule("perm_kept"), "allow")

    row = store.get_permission_rule("perm_kept")
    assert (row["pattern"], row["decision"]) == ("example.org", "allow")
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


#: An allow an older build kept as typed, with a class a deny stores another
#: way than an allow does, and a port or a space no decision keeps: ``(as it
#: was kept, what a deny typed so is stored as, a host that deny closes, what
#: an allow typed with the deny's text is stored as)``.
KEPT_ALLOWS = [
    (
        "[!A-Z]*.Example.ORG:443",
        "[!A-Z]*.Example.ORG",
        "x.example.org",
        "[!a-z]*.example.org",
    ),
    (
        "[A-C]x.Example.ORG:8443",
        "[A-C]x.Example.ORG",
        "ax.example.org",
        "[a-c]x.example.org",
    ),
    (
        "  [A-C]x.example.org  ",
        "[A-C]x.example.org",
        "bx.example.org",
        "[a-c]x.example.org",
    ),
]


@pytest.mark.parametrize("kept, as_a_deny, host, as_an_allow", KEPT_ALLOWS, ids=ascii)
@pytest.mark.parametrize("to", ["deny", "ask"])
def test_a_kept_allow_with_a_class_is_tightened_where_it_is(
    daemon, kept, as_a_deny, host, as_an_allow, to
):
    """The old decision is asked, not the new one.

    The two decisions store this text two ways, so a rule that asked only
    whether they agree would refuse it. What is asked is whether the allow
    reads the same rule in the new text as in the old, and it does: the row
    becomes the deny a deny typed with that text is. The way back is another
    change, judged the same way, and is refused: an allow of that text is
    another rule.
    """

    _config, store, handler = daemon
    _post_rule(handler, scope="global", tool=TOOL, pattern="*", decision="allow")
    _kept_as_typed(store, kept, "allow")
    assert _stored_as(kept, to) == as_a_deny != kept
    assert _stored_as(kept, "allow") == _stored_as(as_a_deny, "allow") == as_an_allow

    changed = _change(handler, store.get_permission_rule("perm_kept"), to)

    assert changed == "perm_kept"
    assert _texts(store) == {("*", "allow"), (as_a_deny, to)}
    assert _decides(store, host) == to

    refused = _refused_change(handler, store.get_permission_rule("perm_kept"), "allow")

    assert repr(as_an_allow) in refused.message
    assert _texts(store) == {("*", "allow"), (as_a_deny, to)}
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


# -- another rule already holds the text ---------------------------------------


@pytest.mark.parametrize("held", ["ask", "deny", "allow"])
@pytest.mark.parametrize("was, to", [("deny", "allow"), ("ask", "allow")])
def test_a_change_that_would_take_another_rules_text_is_refused(daemon, held, was, to):
    """The other rule is not the one that was changed, and stays as it is.

    R9-LOOK-1 gave it the new decision and removed the rule that was
    changed: with a deny held under ``example.org``, changing the ask kept
    as ``Example.ORG`` to an allow left one rule, an allow, and the host the
    deny had closed was open.
    """

    _config, store, handler = daemon
    _kept_as_typed(store, "Example.ORG", was)
    other = _post_rule(
        handler, scope="global", tool=TOOL, pattern="example.org", decision=held
    )
    before = _rows(store)
    decided = _decides(store, "example.org")

    refused = _refused_change(handler, store.get_permission_rule("perm_kept"), to)

    assert "'example.org'" in refused.message
    assert f"already ({was})" in refused.message
    assert f"another rule ({held})" in refused.message
    assert _rows(store) == before
    assert store.get_permission_rule(other)["decision"] == held
    assert _decides(store, "example.org") == decided


def test_a_deny_beside_the_ask_that_is_changed_goes_on_denying(daemon):
    """Both rules typed on the page, as the review reproduced it."""

    _config, store, handler = daemon
    _post_rule(
        handler,
        scope="global",
        tool=TOOL,
        pattern="[A-C]y.blocked.example",
        decision="ask",
    )
    _post_rule(
        handler,
        scope="global",
        tool=TOOL,
        pattern="[a-c]y.blocked.example",
        decision="deny",
    )
    before = _rows(store)
    (asked,) = [row for row in before if row["decision"] == "ask"]
    assert _decides(store, "ay.blocked.example") == "deny"

    _refused_change(handler, asked, "allow")

    assert _rows(store) == before
    assert _decides(store, "ay.blocked.example") == "deny"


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
    # A change made in a project is not one to the rule every project reads.
    "the_global_scope": {"scope": "global", "scope_id": "", "tool": TOOL},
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


#: Hosts those texts name or come near, asked about before and after.
HOSTS = [
    "example.org",
    "a.example.org",
    "x.example.org",
    "ax.example.org",
    "b1.example.org",
    "1.example.org",
    "0x.example.org",
    "_x.example.org",
    "zx.example.org",
    "api-1.example.org",
    "exemple.org",
    "example.de",
    "evil.test",
    "1.example",
    "xn--bcher-kva.example",
    "shop.xn--bcher-kva.example",
    "strasse.de",
    "xn--strae-oqa.de",
    "xn--f9aa.example",
    "192.0.2.7",
    "2001:db8::1",
    "::1",
]


def _answers(store) -> list[str]:
    return [_decides(store, host) for host in HOSTS]


def _set(store, pattern: str, decision: str) -> str | None:
    """The rule's id, or ``None`` where the change is refused."""

    try:
        return store.set_permission_rule(
            scope="global", tool=TOOL, pattern=pattern, decision=decision
        )
    except ValueError:
        return None


def _names_no_host(text: str, decision: str) -> bool:
    """Item 14: whether a rule typed ``text`` with ``decision`` is refused
    for matching no request (``tests/test_net_item_14_*`` holds its cases)."""

    return network_rule_refusal(text, decision) is not None


def test_a_stored_rule_is_changed_where_it_is_or_not_at_all(daemon):
    """And changed back, it is the rule it was: the same text, the same answers."""

    _config, store, _handler = daemon
    changed = refused = not_saved = 0
    for typed, (was, to) in itertools.product(
        TYPED + [text for text, _denied, _allow in CLASSES],
        itertools.permutations(DECISIONS, 2),
    ):
        case = ascii((typed, was, to))
        if _names_no_host(typed, was):
            # Item 14: no rule is saved to be changed.
            assert _set(store, typed, was) is None, case
            assert _rows(store) == [], case
            not_saved += 1
            continue
        rule_id = store.set_permission_rule(
            scope="global", tool=TOOL, pattern=typed, decision=was
        )
        (row,) = _rows(store)
        sent, answers = row["pattern"], _answers(store)

        again = _set(store, sent, to)

        if again is None:
            # Nothing is written, and only where the text is stored another
            # way under the new decision and would not come back from it.
            assert _rows(store) == [row], case
            assert _stored_as(sent, to) != sent, case
            assert _stored_as(_stored_as(sent, to), was) != sent, case
            refused += 1
        else:
            assert again == rule_id, case
            assert _texts(store) == {(_stored_as(sent, to), to)}, case
            (now,) = _rows(store)
            assert _set(store, now["pattern"], was) == rule_id, case
            assert _texts(store) == {(sent, was)}, case
            assert _answers(store) == answers, case
            changed += 1
        store.delete_permission_rule(rule_id)
        assert _rows(store) == []

    # Both are tried. A refusal is a deny or an ask typed with a class that
    # is made an allow; every other change is made. Item 14: no rule is
    # saved to be changed for an allow of the four texts that begin with a
    # class holding a colon, nor for the URL with a wildcard host and a path
    # under any decision: 4 * 2 + 1 * 3 * 2 cases.
    assert changed > 150 and refused >= 8, (changed, refused)
    assert not_saved == 14, not_saved


def test_a_kept_row_is_changed_where_it_is_or_not_at_all(daemon):
    """A row a released build kept as typed, changed here for the first time.

    Changed back, a deny or an ask answers as it did before either change:
    it is never narrower for having been an allow in between.
    """

    _config, store, _handler = daemon
    moved = refused = back_again = not_saved = 0
    for typed, (was, to) in itertools.product(
        TYPED + [text for text, _denied, _allow in CLASSES],
        itertools.permutations(DECISIONS, 2),
    ):
        case = ascii((typed, was, to))
        _kept_as_typed(store, typed, was)
        (row,) = _rows(store)
        answers = _answers(store)

        again = _set(store, typed, to)

        if again is None:
            assert _rows(store) == [row], case
            if _stored_as(typed, to) == typed:
                # Item 14: refused only for matching no request.
                assert _names_no_host(typed, to), case
                not_saved += 1
            refused += 1
        else:
            assert again == "perm_kept", case
            assert _texts(store) == {(_stored_as(typed, to), to)}, case
            moved += _stored_as(typed, to) != typed
            (now,) = _rows(store)
            if _set(store, now["pattern"], was) is None:
                assert _rows(store) == [now], case
            else:
                assert _texts(store) == {(_stored_as(typed, was), was)}, case
                if was != "allow":
                    assert _answers(store) == answers, case
                back_again += 1
        store.delete_permission_rule("perm_kept")
        assert _rows(store) == []

    assert moved > 100 and refused >= 8 and back_again > 150, (
        moved,
        refused,
        back_again,
    )
    # Item 14: the URL with a wildcard host and a path, which every decision
    # stores as typed and which matches no request, changed to each other
    # decision.
    assert not_saved == 6, not_saved


# -- what the route takes for a rule --------------------------------------------

#: Not text. The last three are also what ``or`` takes for nothing: read
#: that way, a pattern of ``0`` was the pattern ``*``.
NOT_TEXT = [5, 1.5, True, ["a"], {"a": 1}, 0, False, []]


def _every_row(store) -> list[dict]:
    with store._lock:
        rows = store._conn.execute(
            "SELECT * FROM permission_rules ORDER BY rule_id"
        ).fetchall()
    return [dict(row) for row in rows]


@pytest.mark.parametrize(
    "field", ["pattern", "tool", "decision", "scope", "scope_id", "frame_id"]
)
@pytest.mark.parametrize("value", NOT_TEXT, ids=repr)
def test_a_field_that_is_not_text_is_refused(daemon, field, value):
    """A number for a pattern found the row SQLite reads it as.

    ``5`` is not ``"5"`` to Python and is to a TEXT column, so the row that
    held the text was taken both for the rule being changed and for the one
    in its way: it was changed and then removed. ``true`` found the row
    ``1``. A list was a 500.
    """

    _config, store, handler = daemon
    for pattern in ("5", "1", "1.5", "0"):
        _post_rule(handler, scope="global", tool=TOOL, pattern=pattern, decision="deny")
    before = _every_row(store)
    body = {"scope": "global", "tool": TOOL, "pattern": "5", "decision": "allow"}
    body[field] = value

    refused = _refused(handler, **body)

    assert (refused.code, refused.error_code) == (400, "bad_request")
    assert field in refused.message
    assert _every_row(store) == before


@pytest.mark.parametrize(
    "decision", ["Allow", "ALLOW", "permit", "allow ", "yes", "deny,allow"]
)
def test_a_decision_that_is_none_of_the_three_is_refused(daemon, decision):
    """``Allow`` was stored as it came, and a rule so decided denies nothing."""

    _config, store, handler = daemon
    _kept_as_typed(store, "Example.ORG", "deny")
    before = _every_row(store)

    refused = _refused(
        handler, scope="global", tool=TOOL, pattern="Example.ORG", decision=decision
    )

    assert (refused.code, refused.error_code) == (400, "bad_request")
    assert "decision" in refused.message
    assert _every_row(store) == before
    assert _decides(store, "example.org") == "deny"


def test_a_rule_sent_without_a_decision_asks_as_before(daemon):
    _config, store, handler = daemon

    rule_id = _post_rule(handler, scope="global", tool=TOOL, pattern="example.org")

    row = store.get_permission_rule(rule_id)
    assert (row["pattern"], row["decision"]) == ("example.org", "ask")


def test_a_number_handed_to_the_store_is_read_as_its_text(daemon):
    """What the route refuses, another caller may still hand over."""

    _config, store, _handler = daemon
    five = store.set_permission_rule(
        scope="global", tool=TOOL, pattern="5", decision="deny"
    )
    one = store.set_permission_rule(
        scope="global", tool=TOOL, pattern="1", decision="deny"
    )

    assert (
        store.set_permission_rule(
            scope="global", tool=TOOL, pattern=5, decision="allow"
        )
        == five
    )
    other = store.set_permission_rule(
        scope="global", tool=TOOL, pattern=True, decision="allow"
    )

    assert other not in (five, one)
    assert _texts(store) == {("5", "allow"), ("1", "deny"), ("true", "allow")}
