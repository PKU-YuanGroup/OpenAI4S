"""R7-REV-6: a deny typed with a character class denies what the class matches.

A pattern typed for ``request_network_access`` is stored the way a network
rule is read. For a pattern with a character class that reading is made for
an allow, which must never be wider than what was typed:

* a bracket group that begins the pattern and holds a colon is read as an
  address, and where it is none its bracket is stored as a literal one
  (R6-REV-4), so the rule matches no host;
* a glob is stored in lower case, and a class with it.

Stored that way a deny was narrower than the one typed, and nothing said so.
``[!:]*`` denied every host name; as ``[[]!:]*`` it denied none.
``[!A-Z]*`` denied every host too; as ``[!a-z]*`` it denied only those that
begin with something other than a letter.

A deny or an ask typed with a class, and stored as a glob, now keeps its
ASCII spelling as typed. The gate reads a pattern both as stored and as a
network rule is stored (R7-REV-3), so the rule denies what either reading
matches. An allow is stored as before.

Offline: nothing here dials out. No one attends this daemon (unattended
approval is ``deny``), so a request is approved only when a rule approves it.

Item 14: a rule that would match no request is not saved. Stored the
allow's way, most of the classes here begin with a literal bracket and match
no host, so the allow of them is refused; a deny or an ask of them is kept
as typed, as before, and a deny that matches nothing in any reading is
refused too.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.storage.permissions import NetworkRuleRefused, perm_match
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon
_sessions = _scope._sessions

TOOL = "request_network_access"


def _rule(store, pattern: str, decision: str, tool: str = TOOL) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern=pattern, decision=decision
    )


def _stored(store, rule_id: str) -> str:
    return str(store.get_permission_rule(rule_id)["pattern"])


def _decides(store, host: str) -> str:
    return store.resolve_permission(
        root_frame_id=None, project_id=None, tool=TOOL, pattern_input=host
    )


def fullwidth(text: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)


#: ``(typed, a host it denied as typed, a host it does not match)``.
CLASSES = [
    ("[!:]*", "listed.example", "::1"),
    ("[0-9a-f:]*", "1.example", "x.example"),
    ("[0-9a-f:]*", "a.example", "listed.example"),
    ("[::1]*", "10.0.0.5", "x.example"),
    ("[::1]*", "::1", "listed.example"),
    ("[a:b]", "a", "c"),
    ("[!A-Z]*", "listed.example", ""),
    (" [!:]* ", "listed.example", "::1"),
    (fullwidth("[!:]*"), "listed.example", "::1"),
]


@pytest.mark.parametrize(
    "typed, denied, other", CLASSES, ids=[ascii(row[:2]) for row in CLASSES]
)
def test_a_deny_typed_with_a_class_denies_what_the_class_matches(
    daemon, typed, denied, other
):
    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, "*", "allow")
    assert a(TOOL, [{"domain": denied}]).get("ok") is True
    _rule(store, typed, "deny")

    result = a(TOOL, [{"domain": denied}])

    assert result.get("ok") is not True, result
    assert "deny" in str(result.get("error", "")), result
    if other:
        assert _decides(store, other) == "allow", other


@pytest.mark.parametrize("typed", ["[!:]*", "[0-9a-f:]*", fullwidth("[!:]*")])
def test_an_ask_typed_with_a_class_asks_for_what_the_class_matches(daemon, typed):
    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, "*", "allow")
    _rule(store, typed, "ask")

    assert _decides(store, "1.example") == "ask"
    assert a(TOOL, [{"domain": "1.example"}]).get("ok") is not True


@pytest.mark.parametrize(
    "typed, kept",
    [
        ("[!:]*", "[!:]*"),
        ("[0-9a-f:]*", "[0-9a-f:]*"),
        ("[::1]*", "[::1]*"),
        ("[a:b]", "[a:b]"),
        ("[!A-Z]*", "[!A-Z]*"),
        ("[A-C]*.Example.ORG", "[A-C]*.Example.ORG"),
        # Its ASCII spelling: what a screen showed when it was typed.
        (" [!:]* ", "[!:]*"),
        (fullwidth("[!:]*"), "[!:]*"),
        ("[!:]*" + chr(0x200B), "[!:]*"),
    ],
)
def test_such_a_deny_is_kept_as_typed_and_an_allow_is_stored_as_before(
    daemon, typed, kept
):
    _config, store, _handler = daemon

    for decision in ("deny", "ask"):
        rule_id = _rule(store, typed, decision)
        assert _stored(store, rule_id) == kept
        assert egress.deny_rule_pattern(typed) == kept
    # An allow is never wider than what was typed (R6-REV-4, R3-NET-6). Typed
    # where no rule holds the text: beside the ask above it would be a change
    # to that rule, and one that is refused (R9-LOOK-2).
    store.delete_permission_rule(rule_id)
    assert egress.rule_pattern(typed) != kept
    if kept in _NO_HOST_AS_AN_ALLOW:
        # Item 14: the allow's text begins with a literal bracket, which no
        # host does, so it is not saved.
        assert egress.rule_pattern(typed).startswith("[[]")
        with pytest.raises(NetworkRuleRefused):
            _rule(store, typed, "allow")
        return
    assert _stored(store, _rule(store, typed, "allow")) == egress.rule_pattern(typed)


#: Of the kept texts above, those an allow stores with a literal bracket.
_NO_HOST_AS_AN_ALLOW = {"[!:]*", "[0-9a-f:]*", "[::1]*", "[a:b]"}


@pytest.mark.parametrize(
    "typed, stored",
    [
        # A bracketed address is the address, for a deny as for an allow.
        ("[::1]", "::1"),
        ("[::1]:443", "::1"),
        ("[::1]:*", "::1"),
        ("[2001:DB8::1]", "2001:db8::1"),
        ("[::1]" + chr(0x3002), "::1"),
        # No class: stored as a network rule is.
        ("Example.ORG", "example.org"),
        ("https://example.org/a/page", "example.org"),
        ("example.org:443", "example.org"),
        ("*.Example.ORG", "*.example.org"),
        ("*.example.org.", "*.example.org"),
        ("*", "*"),
        ("", "*"),
        # A class of one character is that character, no class.
        ("[*].example.org", "[*].example.org"),
        ("[[]::1]*", "[[]::1]*"),
        # A class that reads the same both ways.
        ("[a-c]*.example.org", "[a-c]*.example.org"),
    ],
)
def test_a_deny_with_no_class_to_keep_is_stored_as_before(daemon, typed, stored):
    _config, store, _handler = daemon

    assert egress.deny_rule_pattern(typed) == stored
    assert egress.rule_pattern(typed) == stored
    if stored.startswith("[[]"):
        # Item 14: a literal bracket begins no host, so the deny matches
        # none and is not saved.
        with pytest.raises(NetworkRuleRefused):
            _rule(store, typed, "deny")
        return
    assert _stored(store, _rule(store, typed, "deny")) == stored


def test_a_deny_kept_as_typed_still_denies_what_a_network_rule_names(daemon):
    """Both readings: the class as typed, and the glob in lower case."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "[A-C]*.Example.ORG", "deny")

    assert _decides(store, "a1.example.org") == "deny"
    assert _decides(store, "d1.example.org") == "allow"


def test_a_rule_for_another_tool_is_stored_as_typed(daemon):
    _config, store, _handler = daemon

    for decision in ("allow", "ask", "deny"):
        assert _stored(store, _rule(store, " [!:]* ", decision, tool="*")) == " [!:]* "


#: Text a person may type for a deny, from the pieces a class is read through.
_BEFORE = ["", "*.", "[::1]", "[ab]", "[!:]", "[!A-Z]", "[0-9a-f:]", "[", "*"]
_NAME = ["listed.example", "Listed.Example", "::1", "1", "?", ""]
_AFTER = ["", "*", ":443", ".", "/x", ":*", "]", "[x-z]"]
SWEPT = sorted({b + n + a for b in _BEFORE for n in _NAME for a in _AFTER} - {""})

#: Hosts as a request names them.
ASKED = [
    "listed.example",
    "data.listed.example",
    "alisted.example",
    "blisted.example",
    "1listed.example",
    "1evil.example",
    "10.0.0.5",
    "::1",
    "1",
    "a",
    "b",
    "ax",
    "1y",
    "listed.examplez",
]


def test_no_deny_is_narrower_than_the_text_typed_for_it(daemon):
    """Each swept text saved as a deny for the card, alone."""

    _config, store, _handler = daemon
    by_class_alone = not_saved = 0
    for typed in SWEPT:
        try:
            rule_id = _rule(store, typed, "deny")
        except NetworkRuleRefused:
            # Item 14: refused only where no reading of it matches a host;
            # as typed it denied none of these either.
            readings = (typed, *egress.deny_readings(typed))
            assert not [
                host
                for host in ASKED
                if any(perm_match(host, read) for read in readings)
            ], typed
            not_saved += 1
            continue
        denied = {host for host in ASKED if _decides(store, host) == "deny"}
        store.delete_permission_rule(rule_id)
        read = egress.rule_pattern(typed)
        as_typed = {host for host in ASKED if perm_match(host, typed)}
        as_read = {host for host in ASKED if perm_match(host, read)}

        if egress.rule_names_host(read):
            # A name, or a bracketed address: the host it names and no more,
            # for a deny as for an allow.
            assert denied == as_read, (typed, sorted(denied))
            continue
        assert as_typed <= denied, (typed, sorted(as_typed - denied))
        # And no wider than the readings of it together (R9-REV-6, R9-REV-5:
        # ``egress.deny_readings``, each pinned by its own tests).
        in_a_reading = {
            host
            for host in ASKED
            if any(perm_match(host, read) for read in egress.deny_readings(typed))
        }
        assert as_read <= in_a_reading, typed
        assert denied <= as_typed | in_a_reading, (typed, sorted(denied))
        by_class_alone += bool(as_typed - as_read)

    assert by_class_alone > 20, by_class_alone
    # 158 of the 428 texts swept: with a "/", a "]" that closes no class, a
    # colon after a name or a dot at its end, no reading matches a host.
    assert 150 < not_saved < len(SWEPT) - 200, not_saved
