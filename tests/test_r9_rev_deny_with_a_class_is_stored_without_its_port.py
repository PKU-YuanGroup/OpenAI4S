"""R9-REV-6: a deny typed with a character class and a port is stored without the port.

A glob typed with a port is stored as the glob (R8-REV-2), and a deny typed
with a character class is kept as typed (R7-REV-6), so that its class is
read as the class it is. The two did not meet: such a deny was kept with its
port. The gate reads a kept text both ways (R7-REV-3), and the second
reading, the one a network rule is stored by, dropped the port, so
``[a-c].blocked.example:443`` denied all the same.

Not when the class stands first and holds a colon. That text is read as a
bracketed address that is none (R6-REV-4), its bracket is stored as a
literal, and the port stays on it: ``[a:b]*.example:443`` and
``[!:]*.evil.example:443`` matched nothing in either reading. With a rule
allowing every host, each denied nothing, and the same text without its
port denied.

Now a deny kept for its class is kept without the port, in the spelling it
was typed in. A row kept with its port by an earlier build is not rewritten:
the gate reads a deny a third way, as it would be stored today, so that row
denies what the same text saved again denies. The fifth independent review
found it.

Item 14: a text that, saved, would match no request is refused; the allow
of a class with a colon in it is one.

Offline: nothing here is fetched.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.storage.permissions import NetworkRuleRefused
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon

TOOL = "request_network_access"
IDEOGRAPHIC = chr(0x3002)


def fullwidth(text: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)


#: ``(typed, stored)``: a deny with a class and a port.
WITH_A_PORT = [
    ("[a:b]*.example:443", "[a:b]*.example"),
    ("[!:]*.evil.example:443", "[!:]*.evil.example"),
    ("[a:b]*.example:*", "[a:b]*.example"),
    ("[a:b]*.example:", "[a:b]*.example"),
    ("[a:b]*.example:8443", "[a:b]*.example"),
    ("[a:b]*.example:443.", "[a:b]*.example"),
    ("[a:b]*.example:443" + IDEOGRAPHIC, "[a:b]*.example"),
    (fullwidth("[a:b]*.example:443"), "[a:b]*.example"),
    ("  [a:b]*.example:443  ", "[a:b]*.example"),
    # A class that does not stand first was read past its port already; it
    # is stored without the port now, as an allow is.
    ("[a-c].blocked.example:443", "[a-c].blocked.example"),
    ("*.[a:b]x.example:443", "*.[a:b]x.example"),
    ("api-[0-9].example.org:*", "api-[0-9].example.org"),
    # A deny keeps the spelling it was typed in (R7-REV-6), capitals too.
    ("[!A-Z]*.Example.ORG:443", "[!A-Z]*.Example.ORG"),
    ("[A:B]*.Example:443", "[A:B]*.Example"),
]


@pytest.mark.parametrize(
    "typed, stored", WITH_A_PORT, ids=[ascii(typed) for typed, _s in WITH_A_PORT]
)
def test_a_deny_with_a_class_is_stored_without_its_port(typed, stored):
    assert egress.deny_rule_pattern(typed) == stored
    # Stored once: it is the text it would be stored as again.
    assert egress.deny_rule_pattern(stored) == stored


#: Kept as typed, as before: what stands before the colon may be an
#: address's, or is no host's, so the last group is no port to drop.
KEPT = [
    "[0-9a-f]*:443",
    "[0-9A-F]*:443",
    "[!x]FE80*:1",
    "[a:b]:443",
    "[a:b]*:443",
    "[!x]*/data:443",
    "[a:b]*.example:99999",
    "[a:b]*.example:4a",
    "[a:b] *.example:443",
]


@pytest.mark.parametrize("typed", KEPT, ids=ascii)
def test_a_deny_whose_last_group_is_no_port_is_kept_as_typed(typed):
    assert egress.deny_rule_pattern(typed) == typed


#: ``(typed, stored)``: read as before by a deny.
AS_BEFORE = [
    ("*.blocked.example:443", "*.blocked.example"),
    ("blocked.example:*", "blocked.example"),
    ("[::1]:443", "::1"),
    ("[2606:4700:4700::1111]:443.", "2606:4700:4700::1111"),
    ("[a:b]*.example", "[a:b]*.example"),
    ("[!:]*.evil.example", "[!:]*.evil.example"),
    ("[!A-Z]*", "[!A-Z]*"),
    ("[!a]*.example" + IDEOGRAPHIC, "[!a]*.example" + IDEOGRAPHIC),
]


@pytest.mark.parametrize(
    "typed, stored", AS_BEFORE, ids=[ascii(typed) for typed, _s in AS_BEFORE]
)
def test_what_a_deny_stored_before_it_stores_the_same(typed, stored):
    assert egress.deny_rule_pattern(typed) == stored


#: ``(typed, stored)``: what stands before the port is stored as it would be
#: typed alone. An address in its brackets with a stop after it is the
#: address (R3-NET-6), and was kept whole with a port after that.
ALONE = [
    ("[::1].:", "::1"),
    ("[::1]" + chr(0xFF0E) + ":", "::1"),
    ("[::1]..:443", "::1"),
    ("[2606:4700:4700::1111].:443", "2606:4700:4700::1111"),
    # An input method's stops are dots in what is kept before a port.
    ("[a:b]*.example" + IDEOGRAPHIC + "com:443", "[a:b]*.example.com"),
    ("[!a]*.example" + IDEOGRAPHIC + ":443", "[!a]*.example."),
]


@pytest.mark.parametrize(
    "typed, stored", ALONE, ids=[ascii(typed) for typed, _s in ALONE]
)
def test_what_stands_before_the_port_is_stored_as_it_would_be_alone(typed, stored):
    alone = typed.translate(egress._IDEOGRAPHIC_STOPS).rpartition(":")[0]

    assert egress.deny_rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(alone) == stored
    assert egress.deny_rule_pattern(stored) == stored


#: ``(typed, stored)``: an allow is stored as it was (R6-REV-4, R8-REV-2).
AN_ALLOW = [
    ("[a:b]*.example:443", "[[]a:b]*.example:443"),
    ("[!:]*.evil.example:443", "[[]!:]*.evil.example:443"),
    ("[a-c].blocked.example:443", "[a-c].blocked.example"),
    ("*.[a:b]x.example:443", "*.[a:b]x.example"),
    ("*.Blocked.Example:8443", "*.blocked.example"),
    ("FE80*:1", "fe80*:1"),
    ("A*:443", "a*:443"),
    ("[::1].:", "[[]::1].:"),
    ("[A-C].Example.ORG:443", "[a-c].example.org"),
]


@pytest.mark.parametrize(
    "typed, stored", AN_ALLOW, ids=[ascii(typed) for typed, _s in AN_ALLOW]
)
def test_an_allow_is_stored_as_it_was(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored


# -- the gate ------------------------------------------------------------------


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as a build before this one stored it: the class with its port."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (f"perm_before_{decision}", "global", "", TOOL, pattern, decision, 1, 1),
        )
        store._conn.commit()


def _decides(store, host: str) -> str:
    return store.resolve_permission(
        root_frame_id=None, project_id=None, tool=TOOL, pattern_input=host
    )


def _stored(store) -> set[tuple[str, str]]:
    return {
        (row["pattern"], row["decision"])
        for row in store.get_permission_rules(scope="global")
        if row["tool"] == TOOL
    }


@pytest.mark.parametrize(
    "typed, stored, denied, open_",
    [
        (
            "[a:b]*.example:443",
            "[a:b]*.example",
            ["a.example", "bc.example"],
            "c.example",
        ),
        (
            "[!:]*.evil.example:443",
            "[!:]*.evil.example",
            ["x.evil.example", "a.b.evil.example"],
            "evil.example",
        ),
        ("[a:b]*.example:*", "[a:b]*.example", ["a.example"], "c.example"),
        (
            "[a-c].blocked.example:443",
            "[a-c].blocked.example",
            ["b.blocked.example"],
            "d.blocked.example",
        ),
        ("[::1].:", "::1", ["::1"], "::2"),
    ],
    ids=[
        "a_colon_in_the_class",
        "not_a_colon",
        "any_port",
        "no_colon_in_the_class",
        "an_address_and_a_stop",
    ],
)
def test_a_deny_typed_with_a_class_and_a_port_denies(
    daemon, typed, stored, denied, open_
):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    for host in denied:
        assert _decides(store, host) == "deny", host
    assert _decides(store, open_) == "allow"
    assert _stored(store) == {("*", "allow"), (stored, "deny")}


@pytest.mark.parametrize(
    "typed, host",
    [("[a:b]*.example", "a.example"), ("[!:]*.evil.example", "x.evil.example")],
)
def test_with_its_port_it_denies_what_it_denies_without(daemon, typed, host):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")
    without = _decides(store, host)
    for row in store.get_permission_rules(scope="global"):
        if row["decision"] == "deny":
            store.delete_permission_rule(row["rule_id"])
    assert _decides(store, host) == "allow"

    _rule(store, typed + ":443", "deny")

    assert without == "deny"
    assert _decides(store, host) == "deny"


def test_an_allow_typed_that_way_still_opens_nothing(daemon):
    """R6-REV-4: a bracket group with a colon that is no address is no class to an allow."""

    _config, store, _handler = daemon
    # Item 14: stored that way it would match no request, so it is not saved.
    with pytest.raises(NetworkRuleRefused):
        _rule(store, "[a:b]*.example:443", "allow")

    assert _stored(store) == set()
    assert egress.rule_pattern("[a:b]*.example:443") == "[[]a:b]*.example:443"
    assert _decides(store, "a.example") != "allow"
    assert egress.rule_matches_nothing("[[]a:b]*.example:443")


@pytest.mark.parametrize(
    "kept, decision, host, open_",
    [
        ("[a-c].blocked.example:443", "deny", "b.blocked.example", "d.blocked.example"),
        ("[a:b]*.example:443", "deny", "a.example", "c.example"),
        ("[!:]*.evil.example:443", "deny", "x.evil.example", "evil.example"),
        ("[a:b]*.example:443", "ask", "a.example", "c.example"),
        ("[::1].:", "deny", "::1", "::2"),
        # R9-REV-5: in capitals, which a host is not asked about in.
        ("[A:B]*.Example:443.", "deny", "a.example", "c.example"),
    ],
    ids=[
        "no_colon_in_the_class",
        "a_colon_in_the_class",
        "not_a_colon",
        "an_ask",
        "an_address_and_a_stop",
        "in_capitals",
    ],
)
def test_a_rule_kept_with_its_port_by_an_earlier_build_decides_now(
    daemon, kept, decision, host, open_
):
    """The gate reads a kept deny as it would be stored today as well.

    Every release kept such a text whole, and the row is not rewritten.
    """

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _saved_before(store, kept, decision)

    assert _decides(store, host) == decision
    assert _decides(store, open_) == "allow"
    assert (kept, decision) in _stored(store)


def test_an_allow_kept_that_way_by_an_earlier_build_opens_nothing(daemon):
    """An allow answers where its readings agree, and no reading of it is added."""

    _config, store, _handler = daemon
    for kept in ("[a:b]*.example:443", "[a-c].open.example:443"):
        with store._lock:
            store._conn.execute(
                "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
                "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (f"perm_{len(kept)}", "global", "", TOOL, kept, "allow", 1, 1),
            )
            store._conn.commit()

    assert _decides(store, "a.example") != "allow"
    assert _decides(store, "b.open.example") != "allow"


#: Hosts asked about for each text below.
ASKED = [
    "a.example", "b.example", "c.example", "bc.example", "x.evil.example",
    "evil.example", "b.blocked.example", "d.blocked.example", "::1", "::2",
    "a.example.com", "1", "a", "x", "example.org", "api-1.example.org",
]  # fmt: skip


def test_a_kept_deny_denies_what_it_denies_saved_again(daemon):
    """For each text of the tables: the row as typed, then the same text saved."""

    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    more = 0
    for typed in [t for t, _s in WITH_A_PORT + ALONE] + KEPT:
        _saved_before(store, typed, "deny")
        kept = {host for host in ASKED if _decides(store, host) == "deny"}
        with store._lock:
            store._conn.execute("DELETE FROM permission_rules WHERE decision='deny'")
            store._conn.commit()
        try:
            rule_id = _rule(store, typed, "deny")
        except NetworkRuleRefused:
            # Item 14: refused only for a text that denies nothing; kept as
            # typed by an earlier build it denied none of these either.
            assert kept == set(), (typed, sorted(kept))
            continue
        saved = {host for host in ASKED if _decides(store, host) == "deny"}
        store.delete_permission_rule(rule_id)

        assert saved <= kept, (typed, sorted(saved - kept))
        more += bool(saved)

    assert more >= len(WITH_A_PORT), more
