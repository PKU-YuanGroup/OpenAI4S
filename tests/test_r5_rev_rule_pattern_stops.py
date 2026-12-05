"""R5-REV-2: spellings of a network rule that R3-NET-6 and R4-LEAD-1 did not reach.

A rule for ``request_network_access`` is matched against the host a request
names, as a client dials it. R3-NET-6 stores what a person typed under that
host, and R4-LEAD-1 reads one ideographic stop at the end of a name. Typed in
these ways the rule was still kept as written and matched nothing -- as a
deny it was saved, listed, and denied nothing:

* a glob with an input method's stop at its end (``*.blocked.example。``),
  which was only lowercased;
* a name with two stops at its end, or a stop after a dot or before the name
  (``blocked.example。。``, ``blocked.example.。``, ``。blocked.example``):
  the IDNA codec refuses the empty label, and the name was kept as typed;
* a URL with a query, or with a bracketed address for its host
  (``https://blocked.example/x?y=1``, ``http://[::1]:8080/``): the ``?`` and
  the ``[`` made it a glob.

And a full-width star, which the codec spells ``*``, was read by the host
path: ``＊。`` was stored as ``*``, every host, where ``*。`` is not. Now each
is stored the way the same pattern typed in ASCII is. A dot is dropped from
the end of a glob only after a letter or digit: ``*.`` matches no host and
``*`` matches every one.

Offline: nothing here dials out.
"""

from __future__ import annotations

import itertools

import pytest

from openai4s import egress
from openai4s.storage.permissions import perm_match
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once
from tests.test_r3_net_rule_spellings import _post_rule
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = "blocked.example"
SUB = "a.blocked.example"
OTHER = "evil.example"
#: What an input method types for a full stop: ideographic, fullwidth, halfwidth.
STOPS = ["。", "．", "｡"]


def _deny(handler, typed: str) -> str:
    return _post_rule(
        handler, scope="global", tool=TOOL, pattern=typed, decision="deny"
    )


# ------------------------------------------------------------------ globs ----
@pytest.mark.parametrize("stop", [*STOPS, "."])
def test_a_glob_typed_with_a_stop_at_its_end_is_the_glob(stop):
    assert egress.rule_pattern("*.blocked.example" + stop) == "*.blocked.example"
    assert egress.rule_pattern("*.Blocked.Example" + stop) == "*.blocked.example"
    assert egress.rule_pattern("api-?.example" + stop + stop) == "api-?.example"
    # Between two labels the stop is the dot, as it is in a host name.
    assert egress.rule_pattern("*.blocked" + stop + "example") == "*.blocked.example"


@pytest.mark.parametrize(
    "typed", ["*。", "*.", "?。", "*.*。", "**。", "*?．", "[a-z]*｡", "*.example.*。"]
)
def test_a_stop_after_a_wildcard_is_kept(typed):
    # "*." matches no host (none ends in a dot); "*" matches every one. The
    # rule a person gets is never wider than the one they typed.
    stored = egress.rule_pattern(typed)

    assert stored.endswith(".")
    for host in (OTHER, HOST, "example.org", "x"):
        assert not perm_match(host, stored), (typed, stored, host)


@pytest.mark.parametrize("stop", STOPS)
def test_a_deny_glob_typed_with_a_stop_closes_what_it_names(daemon, stop):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, SUB)
    assert _reach(frame_a, SUB) == (True, True)

    rule_id = _deny(handler, "*." + HOST + stop)

    assert store.get_permission_rule(rule_id)["pattern"] == "*." + HOST
    assert _reach(frame_a, SUB) == (False, False)


# -------------------------------------------------- two stops, a leading one ----
@pytest.mark.parametrize(
    "typed",
    [
        HOST + "。。",
        HOST + "．．",
        HOST + "｡｡",
        HOST + ".。",
        HOST + "。.",
        HOST + "。．｡",
        "Blocked。Example。。",
    ],
)
def test_two_stops_at_the_end_of_a_name_are_not_part_of_it(typed):
    assert egress._norm(typed) == HOST
    assert egress.domain_of("https://" + typed + "/data.csv") == HOST
    assert egress.rule_pattern(typed) == HOST


@pytest.mark.parametrize("dot", [*STOPS, "."])
def test_a_stop_before_a_name_is_the_leading_dot(dot):
    # ".example.org", the no_proxy way of saying "and below", is the name.
    assert egress.rule_pattern(dot + HOST) == HOST
    assert egress.rule_pattern(dot + "Blocked。Example" + dot) == HOST


@pytest.mark.parametrize("stop", [*STOPS, ".", "。。"])
def test_a_bare_address_typed_with_a_stop_after_it_is_the_address(stop):
    # As "[::1]。" is (R5-REV-1): the stop is no part of the address.
    assert egress.rule_pattern("::1" + stop) == "::1"
    assert egress.rule_pattern("2001:DB8::1" + stop) == "2001:db8::1"


def test_an_international_name_with_two_stops_is_its_ascii_form():
    assert egress._norm("bücher.example。。") == "xn--bcher-kva.example"
    assert egress._norm("bücher。example．") == "xn--bcher-kva.example"
    # The controls: what R4-LEAD-1 and R1-NET-12 already read.
    assert egress._norm("bücher.example。") == "xn--bcher-kva.example"
    assert egress._norm("blocked.example..") == HOST
    assert egress._norm("Blocked.Example:443") == HOST


@pytest.mark.parametrize(
    "typed", [HOST + "。。", HOST + ".。", HOST + "．．", "。" + HOST]
)
def test_a_deny_typed_with_such_stops_closes_the_host(daemon, typed):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    assert _reach(frame_a, HOST) == (True, True)

    rule_id = _deny(handler, typed)

    assert store.get_permission_rule(rule_id)["pattern"] == HOST
    assert _reach(frame_a, HOST) == (False, False)
    (row,) = [grant for grant in _rows(handler) if grant["host"] == HOST]
    assert row["closed_by_deny"] is True


@pytest.mark.parametrize("stops", ["。。", ".。", "．．"])
def test_a_request_named_with_two_stops_is_a_request_for_the_host(daemon, stops):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _post_rule(handler, scope="global", tool=TOOL, pattern=HOST, decision="allow")

    # No one attends this daemon, so only the rule can answer: it does, for
    # the host it names, which is the host this request names.
    result = a("request_network_access", [{"domain": HOST + stops}])

    assert result.get("ok") is True, result
    assert result["domain"] == HOST
    assert _reach(frame_a, HOST) == (True, True)


def test_a_deny_answers_a_request_named_with_two_stops(daemon, monkeypatch):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _deny(handler, HOST)
    # Whoever attends would say yes; the deny rule is what refuses.
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "allow")

    result = a("request_network_access", [{"domain": HOST + "。。"}])

    assert result.get("ok") is not True, result
    assert not egress.granted_domains(frame_id=frame_a)


# ------------------------------------------------------------------- URLs ----
@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("https://Blocked.Example/x?y=1", HOST),
        ("https://blocked.example/a[1].csv", HOST),
        ("https://blocked.example/*", HOST),
        ("https://blocked.example:8443/path?a=1&b=[2]#frag", HOST),
        ("http://[::1]:8080/", "::1"),
        ("http://[2001:DB8::1]/x?y", "2001:db8::1"),
        ("https://bücher.example/?q=1", "xn--bcher-kva.example"),
    ],
)
def test_a_url_is_stored_as_its_host_whatever_follows_it(typed, stored):
    assert egress.rule_pattern(typed) == stored


@pytest.mark.parametrize(
    "typed", ["https://*.blocked.example/x", "https://*/", "http://?/", "HTTPS://*"]
)
def test_a_url_whose_host_is_a_glob_is_kept_whole(typed):
    # Not read as its host: "https://*/" would be every host. Kept, in lower
    # case as any glob is, it matches none.
    stored = egress.rule_pattern(typed)

    assert stored == typed.lower()
    assert not perm_match(OTHER, stored) and not perm_match(SUB, stored)


def test_a_deny_typed_as_a_url_with_a_query_closes_the_host(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    assert _reach(frame_a, HOST) == (True, True)

    rule_id = _deny(handler, "https://" + HOST + "/collect?id=1")

    assert store.get_permission_rule(rule_id)["pattern"] == HOST
    assert _reach(frame_a, HOST) == (False, False)


# ------------------------------------------------- a rule for every tool ----
@pytest.mark.parametrize(
    "typed", ["Blocked.Example", "https://blocked.example/x", "blocked.example:443"]
)
def test_a_rule_written_for_every_tool_is_kept_as_typed(daemon, typed):
    # Its pattern may be a file path or a command, so it is not read as a
    # host (docs/security.md says so): typed otherwise than a client dials
    # the host, it answers no network request, and is no row of the list.
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)

    rule_id = _post_rule(
        handler, scope="global", tool="*", pattern=typed, decision="allow"
    )

    assert store.get_permission_rule(rule_id)["pattern"] == typed
    result = a("request_network_access", [{"domain": HOST}])
    assert result.get("ok") is not True, result
    assert typed not in [grant["host"] for grant in _rows(handler)]


def test_a_rule_written_for_every_tool_answers_in_the_dialled_spelling(daemon):
    # The control: the same rule, typed as the host is dialled, does answer.
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)

    _post_rule(handler, scope="global", tool="*", pattern=HOST, decision="allow")

    result = a("request_network_access", [{"domain": HOST}])
    assert result.get("ok") is True, result


# ------------------------------------------------------- full-width wildcards ----
@pytest.mark.parametrize(
    ("typed", "ascii_form"),
    [
        ("＊.Blocked.Example", "*.blocked.example"),
        ("＊。blocked。example。", "*.blocked.example"),
        ("api-？.example", "api-?.example"),
        ("＊", "*"),
        ("＊＊", "**"),
        ("＊。", "*."),
        (".＊＊", ".**"),
        ("http://＊/", "http://*/"),
        ("＊:443", "*:443"),
        # R6-REV-7: and so is every other full-width form of an ASCII
        # character, the bracket of a character class included.
        ("［a-z］.example.org", "[a-z].example.org"),
    ],
)
def test_a_full_width_wildcard_is_stored_as_the_ascii_one_is(typed, ascii_form):
    assert egress.rule_pattern(typed) == ascii_form
    assert egress.rule_pattern(ascii_form) == ascii_form


@pytest.mark.parametrize("typed", ["﹡", "﹡﹡", "﹡.example.org", "﹖.example.org"])
def test_a_name_is_never_stored_as_a_glob(typed):
    # Small forms the IDNA codec would spell "*" and "?": no input method
    # types them for a wildcard, and the name is kept as typed. (A full-width
    # form is what one types in full-width mode, and is read: R6-REV-7.)
    stored = egress.rule_pattern(typed)

    assert stored == typed
    assert not perm_match(OTHER, stored) and not perm_match("a.example.org", stored)


#: Pieces a pattern box can be handed.
PIECES = [
    "*",
    "?",
    ".",
    "。",
    "．",
    "｡",
    "[",
    "]",
    ":",
    "/",
    "@",
    "::1",
    "[::1]",
    "a",
    "A",
    "example.org",
    "＊",
    "？",
    "﹡",
    "［",
    "\u3000",
    "\u200b",
    "://",
    "http",
    "-",
    "1",
]
WILDCARDS = set("*?[＊？［")
#: R6-REV-7: every full-width form of an ASCII character, and the wide space.
ASCII_SPELLING = {
    0x3000: " ",
    **{code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)},
}
#: A character with no visible form: dropped, so not part of what was typed.
UNSEEN = {0x200B: None}


def test_what_is_stored_is_as_wide_as_what_was_typed_and_no_wider():
    typed_patterns = [
        "".join(parts)
        for n in (1, 2, 3)
        for parts in itertools.product(PIECES, repeat=n)
    ]
    wrong = []
    for typed in typed_patterns:
        text = typed.strip()
        if not text:
            continue  # only spaces: R3-NET-7 keeps it as typed
        stored = egress.rule_pattern(typed)
        if not stored:
            wrong.append(("empty", typed, stored))
        seen = typed.translate(ASCII_SPELLING).translate(UNSEEN).strip()
        if stored == "*" and seen != "*":
            wrong.append(("every host", typed, stored))
        if not egress.rule_names_host(stored) and not WILDCARDS & set(typed):
            wrong.append(("a glob from no wildcard", typed, stored))
        if seen and egress.rule_pattern(seen) != stored:
            wrong.append(("differs from its ASCII spelling", typed, stored))

    assert wrong == []
