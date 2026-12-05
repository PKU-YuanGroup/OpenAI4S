"""R7-REV-3: the network card reads a rule's pattern as a host, however it is stored.

A rule written for ``request_network_access`` by name is stored the way a
network rule is read (R3-NET-6 onward): under the host it names, a bracket
that is no address as a literal one. Two kinds of rule reach the same card
with their pattern as typed:

* one written for a tool name that covers the card -- ``request_*``,
  ``*_access``, ``*``, no tool name at all -- kept as typed because for
  another tool its pattern may be a file path or a command;
* one saved before patterns were stored that way.

The gate matched that text against a host as it stood:

* an allow ``[::1]*`` was a character class and approved every host that
  begins with ``1`` or ``:``, ``10.0.0.5`` among them -- what R6-REV-4
  closed for the rule written by name;
* a deny typed the way a person types a host (``Example.ORG``, a URL, a
  name with a port or an input method's stop) denied no network request.

The text stays as it is stored. For this card the gate now reads it both
ways, as stored and as a network rule would be stored, and takes the careful
side: an allow answers only where both readings match, and a deny or an ask
where either does. So an allow is never wider than it was, and a deny is
never narrower.

Offline: the one site fetched is a stub on loopback. No one attends this
daemon (unattended approval is ``deny``), so a request is approved only when
a rule approves it.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.storage.permissions import NetworkRuleRefused, perm_match
from tests import test_r1_net_approval_scope as _scope
from tests import test_r1_net_grant_lifecycle as _lifecycle

daemon = _scope.daemon
site = _lifecycle.site
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = "listed.example"
STOP = chr(0x3002)

#: Tool names that are not this tool's and that the gate reads as covering it.
TOOL_GLOBS = ["request_*", "*_access", "*", ""]


def _rule(store, tool: str, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=tool, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row for the card by name as a release before R3-NET-6 wrote it."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (f"perm_before_{decision}", "global", "", TOOL, pattern, decision, 1, 1),
        )
        store._conn.commit()


def _decides(store, host: str, tool: str = TOOL) -> str:
    return store.resolve_permission(
        root_frame_id=None, project_id=None, tool=tool, pattern_input=host
    )


def _rule_rows(handler) -> set[tuple[str, str]]:
    return {
        (str(row["host"]), str(row.get("tool") or ""))
        for row in _rows(handler)
        if row.get("source") == "permission rule"
    }


def fullwidth(text: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)


@pytest.mark.parametrize("tool", TOOL_GLOBS)
def test_the_text_of_a_tool_glob_rule_is_kept_as_typed(daemon, tool):
    """For another tool it may be a file path or a command."""

    _config, store, _handler = daemon
    for typed in ("[::1]*", "Example.ORG", "https://example.org/Data/*"):
        _rule(store, tool, typed, "allow")
    stored = {row["pattern"] for row in store.get_permission_rules(scope="global")}

    assert {"[::1]*", "Example.ORG", "https://example.org/Data/*"} <= stored


# --------------------------------------------------------------------------- #
#  An allow: where both readings match
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool", TOOL_GLOBS)
@pytest.mark.parametrize("asked", ["1evil.example", "10.0.0.5", "1.example"])
def test_an_allow_through_a_tool_glob_is_no_character_class(daemon, tool, asked):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    assert perm_match(TOOL, tool or "*")
    _rule(store, tool, "[::1]*", "allow")

    result = a(TOOL, [{"domain": asked}])

    assert result.get("ok") is not True, result
    assert egress.granted_domains() == frozenset()
    # And the page that lists what is in effect shows no rule that is not.
    assert _rule_rows(handler) == set()


@pytest.mark.parametrize("asked", ["1evil.example", "10.0.0.5", "1.example"])
def test_an_allow_saved_before_is_no_character_class(daemon, asked):
    """A row an earlier release wrote for the card by name, never saved again."""

    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _saved_before(store, "[::1]*", "allow")

    assert a(TOOL, [{"domain": asked}]).get("ok") is not True
    assert _rule_rows(handler) == set()


@pytest.mark.parametrize("tool", TOOL_GLOBS)
def test_an_allow_through_a_tool_glob_still_answers_what_it_says(daemon, tool):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, tool, "*.listed.example", "allow")

    assert a(TOOL, [{"domain": "data.listed.example"}]).get("ok") is True
    assert a(TOOL, [{"domain": "other.example"}]).get("ok") is not True
    assert ("*.listed.example", tool or "*") in _rule_rows(handler)


@pytest.mark.parametrize("tool", TOOL_GLOBS)
def test_an_address_with_a_port_glob_still_answers_the_address(daemon, tool):
    """``[::1]:*`` is the address as read, and as typed a text ``::1`` matches."""

    _config, store, handler = daemon
    _rule(store, tool, "[::1]:*", "allow")

    assert _decides(store, "::1") == "allow"
    # As typed alone it was a class, a colon and a star, and answered these.
    for other in ("1:x", "::x", "::", "1evil.example"):
        assert _decides(store, other) == "ask", other
    assert egress.rule_matches_nothing("[::1]:*") is False
    assert ("[::1]:*", tool or "*") in _rule_rows(handler)


#: A host the way a person types one, each the host ``listed.example``.
TYPED = [
    "Listed.Example",
    "https://listed.example/a/page",
    "listed.example:443",
    "listed.example" + STOP,
    fullwidth("listed") + ".example",
    "listed.example.",
]


@pytest.mark.parametrize("tool", TOOL_GLOBS)
@pytest.mark.parametrize("typed", TYPED, ids=[ascii(t) for t in TYPED])
def test_an_allow_through_a_tool_glob_is_never_wider_than_it_was(daemon, tool, typed):
    """Typed that way it matched no host, and still approves none."""

    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, tool, typed, "allow")

    assert a(TOOL, [{"domain": HOST}]).get("ok") is not True


# --------------------------------------------------------------------------- #
#  A deny or an ask: where either reading matches
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool", TOOL_GLOBS)
@pytest.mark.parametrize("typed", TYPED, ids=[ascii(t) for t in TYPED])
def test_a_deny_through_a_tool_glob_denies_the_host_it_names(daemon, tool, typed):
    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, TOOL, "*", "allow")
    assert a(TOOL, [{"domain": "other.example"}]).get("ok") is True
    _rule(store, tool, typed, "deny")

    result = a(TOOL, [{"domain": HOST}])

    assert result.get("ok") is not True, result
    assert "deny" in str(result.get("error", "")), result
    # Another host is still answered by the allow.
    assert a(TOOL, [{"domain": "another.example"}]).get("ok") is True


@pytest.mark.parametrize("typed", TYPED, ids=[ascii(t) for t in TYPED])
def test_a_deny_saved_before_denies_the_host_it_names(daemon, typed):
    """Without being saved again: it is the person's "no", typed as a host."""

    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, TOOL, "*", "allow")
    _saved_before(store, typed, "deny")

    result = a(TOOL, [{"domain": HOST}])

    assert "deny" in str(result.get("error", "")), result
    assert a(TOOL, [{"domain": "another.example"}]).get("ok") is True


@pytest.mark.parametrize("tool", TOOL_GLOBS)
def test_an_ask_through_a_tool_glob_is_read_like_a_deny(daemon, tool):
    """The careful side: a card, where a wider allow would have answered."""

    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    # Under one tool name, so that the narrower pattern is what decides.
    _rule(store, tool, "*", "allow")
    _rule(store, tool, "Listed.Example", "ask")

    assert a(TOOL, [{"domain": HOST}]).get("ok") is not True
    assert a(TOOL, [{"domain": "another.example"}]).get("ok") is True


@pytest.mark.parametrize("tool", ["request_*", "*"])
@pytest.mark.parametrize(
    "typed", ["Granted.Example", "https://granted.example/any/page"]
)
def test_a_deny_for_every_tool_stops_the_fetch(daemon, site, tool, typed):
    """End to end: the page is not fetched again once the deny is saved."""

    config, store, _handler = daemon
    url, hits = site
    _rule(store, TOOL, "*", "allow")
    disp = _lifecycle._dispatcher(config, "root-tool-glob")
    first = disp("web_fetch", [{"url": url}])
    assert hits == ["/data"], first

    _rule(store, tool, typed, "deny")
    again = disp("web_fetch", [{"url": url}])

    assert hits == ["/data"], again
    assert "deny" in str(again.get("error", "")), again


# --------------------------------------------------------------------------- #
#  What is read one way, as before
# --------------------------------------------------------------------------- #


def test_a_rule_for_the_tool_by_name_is_read_as_before(daemon):
    """Stored under the host it names, and matched as stored."""

    config, store, _handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _rule(store, TOOL, "Listed.Example", "allow")
    # Item 14: stored as ``[[]::1]*``, which no host begins with, it is not
    # saved at all.
    with pytest.raises(NetworkRuleRefused):
        _rule(store, TOOL, "[::1]*", "allow")

    assert a(TOOL, [{"domain": HOST}]).get("ok") is True
    assert a(TOOL, [{"domain": "1evil.example"}]).get("ok") is not True


def test_another_tools_rule_is_matched_as_typed(daemon):
    """Only the network card reads a pattern as a host."""

    _config, store, _handler = daemon
    _rule(store, "*", "Example.ORG", "deny")
    _rule(store, "*", "[ab]*", "allow")

    # A file tool: the deny is for the text as typed, the allow a class.
    assert _decides(store, "example.org", "read_file") == "ask"
    assert _decides(store, "Example.ORG", "read_file") == "deny"
    assert _decides(store, "b.txt", "read_file") == "allow"
    # The network card: the deny names the host too.
    assert _decides(store, "example.org") == "deny"
    assert _decides(store, "b.example") == "allow"


# --------------------------------------------------------------------------- #
#  Settings -> Network lists what is in effect
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool", ["request_*", "*"])
@pytest.mark.parametrize(
    "typed",
    [
        # Read as a bracket no host begins with.
        "[::1]*",
        "[::1]x",
        # A class of one character as typed, an address as read: no host is both.
        "[::1]",
        "[::1]:443",
        "[2001:db8::1]",
        # A host typed in a spelling no request carries.
        "Example.ORG",
        "https://example.org/Data/*",
        "example.org:443",
        "*.Example.ORG",
    ],
)
def test_the_network_page_lists_no_allow_that_answers_no_request(daemon, tool, typed):
    _config, store, handler = daemon
    _rule(store, tool, typed, "allow")

    assert egress.rule_matches_nothing(typed) is True
    assert _rule_rows(handler) == set()


@pytest.mark.parametrize("tool", ["request_*", "*"])
@pytest.mark.parametrize(
    "typed", ["*", "*.listed.example", "listed.example", "[ab]*.example", "::1"]
)
def test_the_network_page_lists_an_allow_that_answers_one(daemon, tool, typed):
    _config, store, handler = daemon
    _rule(store, tool, typed, "allow")

    assert egress.rule_matches_nothing(typed) is False
    assert (typed, tool) in _rule_rows(handler)


#: Text a person may type for a rule, from the pieces that are read two ways.
_BEFORE = ["", "*.", "[::1]", "[ab]", "[!:]", "https://", "*", "[", fullwidth("*.")]
_NAME = ["listed.example", "Listed.Example", "::1", "1", "?"]
_AFTER = ["", "*", ":443", ".", STOP, "/x", ":*", "]", " "]
SWEPT = sorted({b + n + a for b in _BEFORE for n in _NAME for a in _AFTER})

#: Hosts as a request names them.
ASKED = [
    "listed.example",
    "data.listed.example",
    "alisted.example",
    "blisted.example",
    "xlisted.example",
    "1listed.example",
    "1evil.example",
    "10.0.0.5",
    "::1",
    "1",
    "a",
    "b",
    "x",
]


def test_an_allow_is_never_wider_and_what_the_page_leaves_out_answers_nothing(daemon):
    """Each swept text saved for every tool as an allow, alone."""

    _config, store, _handler = daemon
    answered = left_out = 0
    for typed in SWEPT:
        rule_id = _rule(store, "*", typed, "allow")
        hosts = [host for host in ASKED if _decides(store, host) == "allow"]
        store.delete_permission_rule(rule_id)
        answered += bool(hosts)
        for host in hosts:
            # As typed, which is all it approved before; and as a rule
            # written for the card by name would have been stored.
            assert perm_match(host, typed), (typed, host)
            assert perm_match(host, egress.rule_pattern(typed)), (typed, host)
        if egress.rule_matches_nothing(typed):
            left_out += 1
            assert hosts == [], (typed, hosts)

    assert answered > 10 and left_out > 100, (answered, left_out)


def test_a_deny_is_never_narrower_and_names_what_a_network_rule_would(daemon):
    """Each swept text saved for every tool as a deny, alone."""

    _config, store, _handler = daemon
    by_reading_alone = by_keeping_alone = 0
    for typed in SWEPT:
        rule_id = _rule(store, "*", typed, "deny")
        denied = {host for host in ASKED if _decides(store, host) == "deny"}
        store.delete_permission_rule(rule_id)
        as_typed = {host for host in ASKED if perm_match(host, typed)}
        as_read = {
            host for host in ASKED if perm_match(host, egress.rule_pattern(typed))
        }
        # R9-REV-6: and as a deny typed for the card with that text is stored.
        as_kept = {
            host for host in ASKED if perm_match(host, egress.deny_rule_pattern(typed))
        }
        # R9-REV-5: and with its classes in lower case, and as typed with the
        # text around them in lower case.
        in_a_reading = {
            host
            for host in ASKED
            if any(perm_match(host, read) for read in egress.deny_readings(typed))
        }

        assert as_read | as_kept <= in_a_reading, typed
        assert denied == as_typed | in_a_reading, typed
        by_reading_alone += bool(as_read - as_typed)
        by_keeping_alone += bool(as_kept - as_typed - as_read)

    assert by_reading_alone > 20, by_reading_alone
    assert by_keeping_alone, "no swept text is denied by the third reading alone"
