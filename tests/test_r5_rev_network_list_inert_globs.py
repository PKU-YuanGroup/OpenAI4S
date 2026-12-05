"""R5-REV-7: a glob that can match no host is not listed as in effect.

R4-LEAD-2 took the saved rules no request can match out of Settings ->
Network's list of "what is in effect now", and judged only a pattern that
names a host: a glob stayed a row "whatever it can or cannot match". So the
list still showed, as rules that answer the network card:

* a rule written for every tool whose pattern is a path glob
  (``data/*.csv``, ``/Users/me/project/*``) -- the commonest rule of that
  kind, and nothing a network request ever names;
* a glob saved before R3-NET-6 with a capital letter in it
  (``*.Example.ORG``), or before R5-REV-2 with an input method's stop
  (``*.blocked.example。``), and a glob that ends in a dot (``*.``);
* a name kept as typed because it is no host (``。``, ``﹡``, ``:``).

A request names a host in lower case, with no ``/`` and no such stop in it
and no dot at its end. A glob that asks for one of those literally matches no
host, and is judged where that is certain: what stands in a character class
of two characters or more is not literal, and is not judged. (R6-REV-9: the
rest of a pattern with a class in it is judged like any other; only the dot
at its end used to be.) Settings -> Permissions still shows every rule, and
removes it.

Item 14: a name that is no host is not saved for ``request_network_access``
any more (``NetworkRuleRefused``); the text it was stored as before is put
in here as that release saved it, and is still no row.

Offline: nothing here dials out.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.storage.permissions import NetworkRuleRefused
from tests import test_r1_net_approval_scope as _scope
from tests.test_r4_lead_network_list_inert_rules import _allow, _legacy

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"


def _listed(handler) -> list[str]:
    return [str(row["host"]) for row in _rows(handler)]


@pytest.mark.parametrize(
    "pattern",
    [
        "data/*.csv",
        "/Users/me/project/*",
        "src/**/*.py",
        "*.PDF",
        "Report-?.txt",
        "https://example.org/*",
    ],
)
def test_a_path_glob_written_for_every_tool_is_not_a_row(daemon, pattern):
    _config, store, handler = daemon
    _allow(store, pattern, tool="*")

    assert pattern not in _listed(handler)


@pytest.mark.parametrize(
    ("saved", "looks_like"),
    [
        ("*.Example.ORG", "a.example.org"),
        ("*.blocked.example。", "a.blocked.example"),
        ("*.blocked.example．", "a.blocked.example"),
        ("*.blocked.example.", "a.blocked.example"),
        ("*.example.org/data", "a.example.org"),
        ("*/8", "10.1.2.3"),
        ("*.", "a.example.org"),
    ],
)
def test_a_glob_saved_in_a_spelling_no_request_carries_is_not_a_row(
    daemon, saved, looks_like
):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _legacy(store, saved)

    # It answers no request: no one attends this daemon (unattended approval
    # is `deny`), so a request passes only when a rule does.
    result = a("request_network_access", [{"domain": looks_like}])
    assert result.get("ok") is not True, result
    # So the list of what is in effect does not show it.
    assert saved not in _listed(handler)


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("。", "。"),
        ("﹡", "﹡"),
        (":", ":"),
        # R6-REV-7: a full-width form is stored as the ASCII character it is.
        ("．．", ".."),
        # R6-REV-4: a bracket that opens no address is stored as a literal.
        ("[::1]。x。", "[[]::1].x"),
    ],
)
def test_a_name_that_is_no_host_is_not_a_row(daemon, typed, stored):
    _config, store, handler = daemon
    with pytest.raises(NetworkRuleRefused):
        _allow(store, typed)
    assert store.get_permission_rules_for_tool(TOOL) == []

    assert egress.rule_pattern(typed) == stored
    _legacy(store, stored)
    assert not {typed, stored} & set(_listed(handler))


@pytest.mark.parametrize("tool", [TOOL, "*"])
@pytest.mark.parametrize(
    "glob", ["*", "*.example.org", "data-??.example.org", "[a-z]*.example.org"]
)
def test_a_glob_that_can_match_a_host_is_still_a_row(daemon, tool, glob):
    _config, store, handler = daemon
    _allow(store, glob, tool=tool)

    assert (glob, "auto_approve", tool) in {
        (row["host"], row["effect"], row["tool"]) for row in _rows(handler)
    }


def test_a_glob_that_is_a_row_answers_the_card(daemon):
    # The control for the test above: listed, because it does something.
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _allow(store, "data-??.example.org")

    result = a("request_network_access", [{"domain": "data-01.example.org"}])

    assert result.get("ok") is True, result


@pytest.mark.parametrize(
    "pattern",
    [
        "*.",
        "a*.",
        "[a-z].",  # a dot at the end is literal even after a class
        "*/x",
        "/*",
        "*.Example.org",
        "*。x",
        "?｡",
        "。",
        "﹡",
        ":",
        "::1。",
        # R6-REV-9: a class of one character is that character, literally.
        "[/]*",
        "x[.]",
        "[[]::1]x",
        # And what stands beside a class is judged like any other text.
        "data/[0-9]*.csv",
        "[a-z]*.Example.org",
        "[a-z]*。x",
        # A bracket nothing closes is a literal to the matcher.
        "[::1",
        "a]b*",
    ],
)
def test_what_is_judged_to_match_nothing(pattern):
    assert egress.rule_matches_nothing(pattern) is True


@pytest.mark.parametrize(
    "pattern",
    [
        "*",
        "?",
        "*.example.org",
        "data-??.example.org",
        "example.org *",  # a prefix rule: its stem is the host (G-90)
        # A character class: what stands in it is not literal, so not judged.
        "[A-Z]*",
        "[/x]*",
        "*[.。]x",
        # Hosts.
        "example.org",
        "::1",
        "10.1.2.3",
        "xn--bcher-kva.example",
    ],
)
def test_what_is_not_judged_or_matches_something(pattern):
    assert egress.rule_matches_nothing(pattern) is False
