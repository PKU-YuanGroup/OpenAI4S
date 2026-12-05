"""R6-REV-3, -4, -7, -8, -9: how the pattern of a network rule is read.

A rule for ``request_network_access`` is matched against the host a request
names. Four ways of typing one were still stored as something else, and one
kind of request named a host no rule is stored as:

* R6-REV-3 -- an address with one character too many. ``2001:db8::1``
  pasted with a zero-width space, a direction mark or a soft hyphen, or
  typed with a full-width digit, was no address to the reader, which then
  cut it at its first colon: the rule was stored as the host ``2001``. An
  allow opened that name; a deny closed that name and not the address.
* R6-REV-4 -- a bracketed address with text after it. It was kept as typed,
  and the commit, the test and the README row all said that "equals no
  host". Kept as typed the matcher reads the bracket group as a character
  class: ``[::1]*``, an easy slip for ``[::1]:*``, answered every host that
  begins with ``1`` or ``:``, ``10.0.0.5`` among them.
* R6-REV-7 -- a pattern typed with the input method in full-width mode, or
  pasted with an invisible character, outside the two wildcards R5-REV-2
  read. ``*.blocked.example`` with a full-width letter or a soft hyphen in
  it, or a name with a full-width colon before its port, was kept as typed
  and matched nothing: as a deny it denied nothing.
* R6-REV-9 -- a glob with a character class in it was listed in Settings ->
  Network as in effect whatever else it asked for (``data/[0-9]*.csv``).
* R6-REV-8 -- an IPv6 address with a zone id. Any text after the ``%`` was
  the zone, so a request could name ``fe80::1%a.``, a host with a dot at
  its end. A rule is never stored with one, and a glob that ends in a dot
  is judged to match nothing: ``fe80::1%*.``, written for every tool, was
  left out of the list and answered that request's card.

Now a pattern is read in its ASCII spelling; what follows a host's colon is
a port and what stands before ``://`` is a scheme, or the text names no
host; a bracket that opens no address is stored as a literal bracket, which
no host begins with; what is literal in a glob is judged with a class
beside it; and a zone id is an interface's name or index, with the dots
after an address read as the end of a sentence.

The properties are swept, not sampled by hand: the last tests draw texts
from fixed seeds and check that the stored pattern is the one its ASCII
spelling stores, that storing is idempotent, that a text with two colons is
stored as an address or not as a host at all (bare, and between the
brackets of a URL), that a pattern judged to match nothing matches no host
a rule can name, that an address a request names is one a rule can name,
and that every host a request can name has what that judgement goes by.
The same reading on every interpreter: nothing here asks ``unicodedata`` or
leaves a scheme to ``urlsplit``.

Item 14: an allow stored with such a literal bracket, and a rule of only
invisible characters, match no request and are not saved for
``request_network_access`` any more; where a test needs such a row it is
put in as the release before that saved it.

Offline: nothing here dials out.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import random

import pytest

from openai4s import egress
from openai4s.storage.permissions import NetworkRuleRefused, perm_match
from tests import test_r1_net_approval_scope as _scope
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look
from tests.test_r3_net_deny_vetoes_grant import _approve_once
from tests.test_r3_net_rule_spellings import _post_rule
from tests.test_r3_net_top_label_grant import _reach
from tests.test_r4_lead_network_list_inert_rules import _allow, _legacy

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = "blocked.example"
ADDRESS = "2001:db8::1"

ZWSP, ZWJ, LRM, RLO = chr(0x200B), chr(0x200D), chr(0x200E), chr(0x202E)
SHY, BOM, WORD_JOINER = chr(0x00AD), chr(0xFEFF), chr(0x2060)
VARIATION_SELECTOR, ARABIC_LETTER_MARK = chr(0xFE0F), chr(0x061C)
#: Characters a screen shows nothing for: a paste brings them along.
UNSEEN = [
    ZWSP,
    ZWJ,
    LRM,
    RLO,
    SHY,
    BOM,
    WORD_JOINER,
    VARIATION_SELECTOR,
    ARABIC_LETTER_MARK,
]
UNSEEN_IDS = [
    "zwsp",
    "zwj",
    "lrm",
    "rlo",
    "soft-hyphen",
    "bom",
    "word-joiner",
    "variation-selector",
    "arabic-letter-mark",
]
IDEOGRAPHIC_STOP = chr(0x3002)
#: "443" in Arabic-Indic digits, and a superscript two: digits to ``str.isdigit``.
ARABIC_INDIC_443 = chr(0x0664) * 2 + chr(0x0663)
SUPERSCRIPT_TWO = chr(0x00B2)


def fullwidth(text: str) -> str:
    """``text`` as an input method in full-width mode types it."""

    return "".join(
        chr(0x3000) if ch == " " else chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch
        for ch in text
    )


def _deny(handler, typed: str) -> str:
    return _post_rule(
        handler, scope="global", tool=TOOL, pattern=typed, decision="deny"
    )


def _listed(handler) -> list[str]:
    return [str(row["host"]) for row in _rows(handler)]


def _reach_address(frame: str, address: str) -> tuple[bool, bool]:
    """``_reach`` for an IPv6 address: in a URL it stands in brackets."""

    from openai4s.security import egress_proxy
    from openai4s.server.skill_network_admission import frame_scope

    with frame_scope(frame):
        host_side = egress.ask_host(f"https://[{address}]/") is None
    return host_side, egress_proxy.policy_decision(address, 443, frame_id=frame).allowed


# ------------------------------------------------- R6-REV-3: an address ----
@pytest.mark.parametrize("unseen", UNSEEN, ids=UNSEEN_IDS)
def test_an_address_pasted_with_an_invisible_character_is_the_address(unseen):
    for typed in (ADDRESS + unseen, unseen + ADDRESS, "2001:db8" + unseen + "::1"):
        assert egress.rule_pattern(typed) == ADDRESS, ascii(typed)
    assert egress.rule_pattern("[" + ADDRESS + unseen + "]") == ADDRESS
    assert egress.rule_pattern("f" + unseen + "e80::1%eth0") == "fe80::1%eth0"


def test_an_address_typed_in_full_width_is_the_address():
    assert egress.rule_pattern("2001:db8::" + fullwidth("1")) == ADDRESS
    assert egress.rule_pattern(fullwidth(ADDRESS)) == ADDRESS
    assert egress.rule_pattern(fullwidth("[" + ADDRESS + "]:443")) == ADDRESS


@pytest.mark.parametrize(
    "typed",
    [
        "2001:db8::1x",
        "2001:db8::1:2:3:4:5:6:7:8",
        "2001:db8::g",
        "fe80::1%",
        "12:34:56",
        "example.org:443:80",
        "example.org:abc",
        "example.org:+80",
        "example.org:99999",
        "https://2001:db8::1/",
    ],
)
def test_text_whose_colon_starts_no_port_names_no_host(typed):
    stored = egress.rule_pattern(typed)

    # Kept as typed: it was stored as what stands before the first colon.
    assert stored == typed
    assert egress.rule_matches_nothing(stored) is True
    for host in ("2001", "12", "example.org", "fe80", ADDRESS):
        assert not perm_match(host, stored), (typed, host)


def test_a_port_is_still_dropped_from_a_name():
    assert egress.rule_pattern("example.org:443") == "example.org"
    assert egress.rule_pattern("example.org:") == "example.org"
    assert egress.rule_pattern("Example.ORG:8080.") == "example.org"
    assert egress.rule_pattern("user:secret@example.org:443") == "example.org"
    assert egress.rule_pattern("https://example.org:443/x?y=[1]") == "example.org"


@pytest.mark.parametrize(
    "unseen", [ZWSP, LRM, SHY, BOM], ids=["zwsp", "lrm", "shy", "bom"]
)
def test_a_deny_typed_that_way_closes_the_address_and_not_its_first_group(
    daemon, unseen
):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, ADDRESS)
    _approve_once(a, "2001")
    assert _reach_address(frame_a, ADDRESS) == (True, True)

    rule_id = _deny(handler, ADDRESS + unseen)

    assert store.get_permission_rule(rule_id)["pattern"] == ADDRESS
    assert _reach_address(frame_a, ADDRESS) == (False, False)
    # The name its first group spells was what the deny closed. (R7-LEAD-6:
    # to the kernel's proxy a host of digits is no host, approved or not.)
    assert _reach(frame_a, "2001") == (True, False)


def test_an_allow_typed_that_way_does_not_open_the_first_group(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)

    _post_rule(
        handler, scope="global", tool=TOOL, pattern=ADDRESS + ZWSP, decision="allow"
    )

    # No one attends this daemon, so a request passes only when a rule does.
    result = a("request_network_access", [{"domain": "2001"}])
    assert result.get("ok") is not True, result
    assert _reach(frame_a, "2001") == (False, False)
    assert a("request_network_access", [{"domain": ADDRESS}]).get("ok") is True


# ------------------------------------- R6-REV-4: a bracket that is no address ----
#: The hosts the review reached through the character class.
REACHED = [
    "10.0.0.5",
    "192.168.1.1",
    "172.16.0.1",
    "1evil.example",
    "eexample.com",
    "::1",
    "b",
    "1",
    "2",
    "0",
    "8",
    ":",
    "1x",
    ":x",
]


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("[::1]*", "[[]::1]*"),
        ("[fe80::1]example.com", "[[]fe80::1]example.com"),
        ("[::1]evil.example", "[[]::1]evil.example"),
        ("[::1]X", "[[]::1]x"),
        ("[2001:db8::]/32", "[[]2001:db8::]/32"),
        ("[::1]/128", "[[]::1]/128"),
        ("[::1]:abc", "[[]::1]:abc"),
        ("[::1]:80x", "[[]::1]:80x"),
        ("[::1x]", "[[]::1x]"),
        ("[2001:db8::1:2:3:4:5:6]", "[[]2001:db8::1:2:3:4:5:6]"),
        # A group that holds a colon is read as an address, class or not.
        ("[0-9a-f:]*", "[[]0-9a-f:]*"),
        # A port is ASCII digits: ``str.isdigit`` takes these for digits too.
        ("[::1]:" + ARABIC_INDIC_443, "[[]::1]:" + ARABIC_INDIC_443),
        ("[::1]:" + SUPERSCRIPT_TWO, "[[]::1]:" + SUPERSCRIPT_TWO),
        # Digits, and not everything ``int`` reads: a sign, a space, "4_4".
        ("[::1]:+443", "[[]::1]:+443"),
        ("[::1]: 443", "[[]::1]: 443"),
        ("[::1]:4_4", "[[]::1]:4_4"),
        # And a number to 65535, as it is after a name.
        ("[::1]:65536", "[[]::1]:65536"),
        ("[::1]:99999", "[[]::1]:99999"),
        pytest.param("[::1]:" + "9" * 5000, "[[]::1]:" + "9" * 5000, id="5000-digits"),
    ],
)
def test_a_bracket_that_opens_no_address_is_stored_as_a_literal(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored
    assert egress.rule_matches_nothing(stored) is True
    assert egress.rule_names_host(stored) is False
    for host in REACHED:
        assert not perm_match(host, stored), (typed, host)


def test_the_bracketed_forms_that_name_an_address_still_do():
    for typed in ("[::1]", "[::1]:8080", "[::1]:*", "[::1]:", "[::1].", "[::1.]"):
        assert egress.rule_pattern(typed) == "::1", typed
    # A port reads the same after a bracket as after a name.
    for port in ("0", "65535", "0443"):
        assert egress.rule_pattern("[::1]:" + port) == "::1", port
        assert egress.rule_pattern("example.org:" + port) == "example.org", port
    for port in ("65536", "99999", "9" * 5000, ARABIC_INDIC_443):
        typed = "example.org:" + port
        assert egress.rule_pattern(typed) == typed, port[:8]
        assert egress.rule_matches_nothing(typed) is True, port[:8]
    assert egress.rule_pattern("[::1]" + IDEOGRAPHIC_STOP) == "::1"
    assert egress.rule_pattern("[FE80::1%eth0]:443") == "fe80::1%eth0"
    # And a group with no colon in it is the character class it always was.
    assert egress.rule_pattern("[A-C].Example.org") == "[a-c].example.org"
    assert perm_match("a.example.org", "[a-c].example.org")


@pytest.mark.parametrize(
    "typed", ["[::1]*", "[::1]evil.example", "[fe80::1]example.com"]
)
def test_an_allow_typed_that_way_answers_no_host(daemon, typed):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)

    refused = look._refused(
        handler, scope="global", tool=TOOL, pattern=typed, decision="allow"
    )
    assert refused.error_code == "network_rule_refused"
    stored = egress.rule_pattern(typed)
    assert stored.startswith("[[]")
    # Saved by the release before item 14, it is the row read here.
    _legacy(store, stored)
    for host in ("10.0.0.5", "1evil.example", "eexample.com"):
        result = a("request_network_access", [{"domain": host}])
        assert result.get("ok") is not True, (host, result)
        assert _reach(frame_a, host) == (False, False)
    # In effect for nothing, so no row of what is in effect.
    assert not {typed, stored} & set(_listed(handler))


def test_a_deny_typed_that_way_keeps_its_class(daemon):
    """R7-REV-6: stored like the allow it closed no host, ``::1`` included.

    This test said so ("closes no host"). A deny that denies nothing, with
    nothing to say so, is the worse slip: it is kept as typed, and denies
    what the class matches, as it did before R6-REV-4.
    """

    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, "10.0.0.5")
    _approve_once(a, "x.example")

    _deny(handler, "[::1]*")

    assert _reach(frame_a, "10.0.0.5") == (False, False)
    assert _reach(frame_a, "x.example") == (True, True)


# ------------------------------------------ R6-REV-7: the ASCII spelling ----
@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("*." + fullwidth("b") + "locked.example", "*.blocked.example"),
        (fullwidth("*.blocked.example"), "*.blocked.example"),
        ("*.blocked.exam" + SHY + "ple", "*.blocked.example"),
        ("*.blocked" + ZWSP + ".example", "*.blocked.example"),
        (HOST + fullwidth(":") + "443", HOST),
        (fullwidth(HOST + ":443"), HOST),
        (fullwidth("https://Blocked.Example/x?y=1"), HOST),
        ("https://" + IDEOGRAPHIC_STOP + HOST + "/", HOST),
        ("https://." + HOST + "/x", HOST),
        (fullwidth("[a-c]") + ".example.org", "[a-c].example.org"),
        (fullwidth("10.0.0.0/8"), "10.0.0.0/8"),
    ],
)
def test_a_pattern_is_stored_the_way_its_ascii_spelling_is(typed, stored):
    assert egress.rule_pattern(typed) == stored


@pytest.mark.parametrize(
    "typed",
    [
        "*." + fullwidth("b") + "locked.example",
        "*.blocked.exam" + SHY + "ple",
        HOST + fullwidth(":") + "443",
        "https://" + IDEOGRAPHIC_STOP + HOST + "/",
    ],
    ids=["full-width-letter", "soft-hyphen", "full-width-colon", "url-with-a-stop"],
)
def test_a_deny_typed_that_way_denies(daemon, typed):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    host = HOST if typed.startswith(("https", HOST)) else "a." + HOST
    _approve_once(a, host)
    assert _reach(frame_a, host) == (True, True)

    _deny(handler, typed)

    assert _reach(frame_a, host) == (False, False)


def test_only_invisible_characters_name_nothing_and_are_not_every_host():
    for typed in (ZWSP, ZWSP + BOM, " " + LRM + " ", LRM + " " + SHY):
        stored = egress.rule_pattern(typed)
        assert stored == typed.strip()
        assert not perm_match("evil.example", stored)
        # No request names it, so the rule answers none.
        assert egress.domain_of(typed) == ""
        assert egress.rule_matches_nothing(stored) is True
    # With a dot between them it is the dot, which is no host either.
    assert egress.rule_pattern(SHY + "." + ZWJ) == "."
    assert egress.domain_of(SHY + "." + ZWJ) == ""
    assert egress.rule_matches_nothing(".") is True


def test_a_rule_of_only_invisible_characters_is_no_row_and_answers_no_card(daemon):
    """Listed, it was a row with no name: what only spaces were (R3-NET-7)."""

    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _allow(store, ZWSP, tool="*")
    with pytest.raises(NetworkRuleRefused):
        _allow(store, LRM + BOM)
    _legacy(store, LRM + BOM)

    assert not {ZWSP, LRM + BOM} & set(_listed(handler))
    for asked in (ZWSP, LRM + BOM):
        result = a("request_network_access", [{"domain": asked}])
        assert result.get("ok") is not True, (ascii(asked), result)
    assert egress.granted_domains(frame_id=frame_a) == frozenset()


def test_what_is_dropped_is_what_a_screen_shows_nothing_for():
    """From a table written out: ``unicodedata`` answers for its own Python."""

    # Format characters that print: the signs set before a number or a verse.
    # Kept in the name, raw or in the label's ASCII form (R8-REV-3): the glob
    # is the one for the name a request with the sign in it is asked about.
    for printed in (chr(0x0600), chr(0x06DD), chr(0x070F)):
        stored = egress.rule_pattern("*.blocked" + printed + ".example")
        assert stored != "*." + HOST
        assert perm_match(egress.domain_of("a.blocked" + printed + ".example"), stored)
        assert not perm_match("a." + HOST, stored)
        assert egress.rule_pattern(ADDRESS + printed) != ADDRESS
    # A letter that prints blank is a letter, and a name can hold it.
    filler = chr(0x3164)
    stored = egress.rule_pattern("*.blocked" + filler + ".example")
    assert stored != "*." + HOST
    assert perm_match(egress.domain_of("a.blocked" + filler + ".example"), stored)
    assert egress.rule_pattern("blocked" + filler + ".example") != HOST
    # Code points an older Python's tables do not know: a tag character, and
    # one reserved among the invisible operators.
    for unseen in (chr(0xE0041), chr(0x2065), chr(0x180F)):
        assert egress.rule_pattern("*.blocked" + unseen + ".example") == "*." + HOST
        assert egress.rule_pattern(ADDRESS + unseen) == ADDRESS
    # R7-REV-5: a rule pasted with a Khmer inherent vowel in it is the name
    # on the screen. It was stored as the name the IDNA codec spells with the
    # vowel in it (an ``xn--`` label), which no one typed and no one sees.
    for unseen in (chr(0x17B4), chr(0x17B5)):
        assert egress.rule_pattern("blo" + unseen + "cked.example") == HOST
        assert egress.rule_pattern("*.blocked" + unseen + ".example") == "*." + HOST
        assert egress.rule_pattern(ADDRESS + unseen) == ADDRESS
        # A request that really names the other host is still that host.
        assert egress.domain_of("blo" + unseen + "cked.example").startswith("xn--")


#: The runs of code points ``egress._UNSEEN`` is written as.
UNSEEN_RUNS = [
    (0x00AD, 0x00AD),
    (0x034F, 0x034F),
    (0x061C, 0x061C),
    # R7-REV-5: the Khmer inherent vowels, which print nothing.
    (0x17B4, 0x17B5),
    (0x180B, 0x180F),
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x206F),
    (0xFE00, 0xFE0F),
    (0xFEFF, 0xFEFF),
    # R7-REV-5: reserved, and default-ignorable until they are assigned.
    (0xFFF0, 0xFFF8),
    (0x1BCA0, 0x1BCA3),
    (0x1D173, 0x1D17A),
    (0xE0000, 0xE0FFF),
]


@pytest.mark.parametrize(
    ("first", "last"), UNSEEN_RUNS, ids=[f"{a:04X}-{b:04X}" for a, b in UNSEEN_RUNS]
)
def test_the_table_of_what_is_dropped_ends_where_it_says(first, last):
    """Each run at both of its ends, and the code points one past them."""

    def typed(code: int) -> str:
        # Inside the address: at its end a space would be stripped anyway.
        return ADDRESS[:4] + chr(code) + ADDRESS[4:]

    for code in (first, last):
        assert egress.rule_pattern(typed(code)) == ADDRESS, hex(code)
    for code in (first - 1, last + 1):
        assert egress.rule_pattern(typed(code)) != ADDRESS, hex(code)
    assert sorted(egress._UNSEEN) == [
        code for a, b in UNSEEN_RUNS for code in range(a, b + 1)
    ]


def test_the_table_of_full_width_forms_ends_where_it_says():
    """Each full-width form, both ends of their run, and what stands past them.

    U+FF01..U+FF5E are the forms of ``!``..``~`` and U+3000 is the space. What
    stands beside the run is the form of no ASCII character and is kept as
    typed: U+FF00 is unassigned, U+FF5F and U+FF60 are white parentheses,
    U+FFE0 is a cent sign. A table one row short at its end kept a full-width
    tilde; one row long stored the parenthesis after it as a control character.
    """

    def stored(ch: str) -> str:
        return egress.rule_pattern("*" + ch + "x")

    for code in range(0x21, 0x7F):
        assert stored(chr(code + 0xFEE0)) == stored(chr(code)), hex(code + 0xFEE0)
    assert stored(chr(0xFF01)) == "*!x"
    assert stored(chr(0xFF5E)) == "*~x"
    assert stored(chr(0x3000)) == stored(" ") == "* x"
    for code in (0xFF00, 0xFF5F, 0xFF60, 0xFFE0):
        assert stored(chr(code)) == "*" + chr(code) + "x", hex(code)
    assert egress._FULLWIDTH_ASCII == {
        0x3000: " ",
        **{code + 0xFEE0: chr(code) for code in range(0x21, 0x7F)},
    }


@pytest.mark.parametrize(
    "typed", [".://[::1]", "1://example.org", "+://example.org", "-.://example.org"]
)
def test_what_stands_before_the_separator_is_a_scheme_or_the_text_is_no_url(typed):
    """Python 3.10's ``urlsplit`` takes each of these for a scheme, and a later
    one takes none: the rule was stored as the host by the one and kept as
    typed by the other."""

    stored = egress.rule_pattern(typed)

    assert stored not in ("::1", "example.org")
    assert egress.rule_matches_nothing(stored) is True
    assert egress.rule_pattern(stored) == stored


def test_a_url_with_a_scheme_is_still_its_host():
    for typed in (
        "HTTP://Example.org/x?y=[1]",
        "git+ssh://user@example.org:22/repo",
        "a1+-.://example.org",
    ):
        assert egress.rule_pattern(typed) == "example.org", typed


# ------------------------------------- R6-REV-9: what a glob asks for literally ----
@pytest.mark.parametrize(
    "pattern",
    [
        "data/[0-9]*.csv",
        "src/[a-z]*/x.py",
        "[a-z]*.Example.org",
        "report-[0-9].PDF",
        # No host holds a "#" or a "?": the one is typed as it is, the other
        # as the class that makes it no wildcard.
        "[a-z]*.example.org#top",
        "*.example.org#top",
        "[?]*.example.org",
        "search[?]q=*",
        "*@[a-z]*.example.org",
    ],
)
def test_a_glob_with_a_class_in_it_is_judged_by_the_rest_of_it(daemon, pattern):
    _config, store, handler = daemon
    _allow(store, pattern, tool="*")

    assert egress.rule_matches_nothing(pattern) is True
    assert pattern not in _listed(handler)


def test_a_glob_with_a_class_that_can_match_a_host_is_still_a_row(daemon):
    config, store, handler = daemon
    a, _b, _frame_a, _frame_b = _sessions(config, store)
    _allow(store, "node[0-9].example.org")

    assert "node[0-9].example.org" in _listed(handler)
    result = a("request_network_access", [{"domain": "node7.example.org"}])
    assert result.get("ok") is True, result


def test_the_pieces_a_glob_is_read_in_are_the_matchers():
    assert egress._glob_tokens("a[*]b[[]c[!x]d[]]e[") == [
        ("literal", "a"),
        ("literal", "*"),
        ("literal", "b"),
        ("literal", "["),
        ("literal", "c"),
        ("class", "!x"),
        ("literal", "d"),
        ("literal", "]"),
        ("literal", "e"),
        ("literal", "["),
    ]
    # Each escape matches the character it holds, and nothing else.
    assert perm_match("a*b", "a[*]b") and not perm_match("axb", "a[*]b")
    assert perm_match("[", "[[]") and perm_match("]", "[]]")
    # A "!" first in a class negates it, and a "]" first in one (after the
    # "!" too) is a member and does not close it.
    assert egress._glob_tokens("[!]]x[]a]y[!]") == [
        ("class", "!]"),
        ("literal", "x"),
        ("class", "]a"),
        ("literal", "y"),
        ("literal", "["),
        ("literal", "!"),
        ("literal", "]"),
    ]
    assert perm_match("ax", "[!]]x") and not perm_match("]x", "[!]]x")
    # So this glob asks for no "]" and can match a host.
    assert egress.rule_matches_nothing("[!]]*.example.org") is False


def test_sweep_a_text_spelled_from_a_globs_pieces_matches_the_glob():
    """``_glob_tokens`` against ``fnmatch`` itself.

    One character for each piece: the literal, any character for a wildcard,
    one the class takes. Read in the matcher's pieces, that text matches.
    """

    rng = random.Random(20261207)
    alphabet = "ab!]-^.x[cz019"
    checked = classes = 0
    for _ in range(20000):
        pattern = "".join(
            rng.choice("[[[]]]!!*?ab-^.") for _ in range(rng.randint(2, 10))
        )
        text = []
        for kind, value in egress._glob_tokens(pattern):
            if kind == "literal":
                text.append(value)
            elif value == "?":
                text.append(rng.choice(alphabet))
            elif kind == "wild":
                text.append(rng.choice(alphabet) if rng.random() < 0.5 else "")
            else:
                classes += 1
                takes = [ch for ch in alphabet if fnmatch.fnmatchcase(ch, f"[{value}]")]
                if not takes:
                    break  # a class that takes nothing (``[b-a]``)
                text.append(rng.choice(takes))
        else:
            checked += 1
            assert fnmatch.fnmatchcase("".join(text), pattern), (pattern, text)
    assert checked > 15000 and classes > 3000, (checked, classes)


# --------------------------------------- R6-REV-8: an address with a zone ----
@pytest.mark.parametrize(
    ("asked", "host"),
    [
        ("fe80::1%eth0", "fe80::1%eth0"),
        ("FE80::1%Eth0.100", "fe80::1%eth0.100"),
        ("fe80::1%eth0.", "fe80::1%eth0"),
        ("fe80::1%a.", "fe80::1%a"),
        ("fe80::1%a" + IDEOGRAPHIC_STOP, "fe80::1%a"),
        ("[fe80::1%25eth0.]:443", "fe80::1%25eth0"),
        # An address followed by a stop is the address, as a name is the name.
        (ADDRESS + ".", ADDRESS),
        (ADDRESS + IDEOGRAPHIC_STOP, ADDRESS),
        # R8-REV-1: in its one spelling; a mapped address is the IPv4 one.
        ("::ffff:1.2.3.4..", "1.2.3.4"),
        ("64:ff9b::1.2.3.4..", "64:ff9b::102:304"),
        ("2001:DB8:0::1.", "2001:db8::1"),
    ],
)
def test_a_request_names_an_address_without_the_dots_after_it(asked, host):
    assert egress.domain_of(asked) == host
    assert egress.domain_of(host) == host
    # And a rule typed that way is stored under the same host.
    assert egress.rule_pattern(asked) == host


@pytest.mark.parametrize(
    "zone",
    ["a b", "]", "a]b", "a+b", "eth0@if5", "a" + IDEOGRAPHIC_STOP + "]", "a]b."],
)
def test_an_address_whose_zone_is_no_interface_is_asked_for_without_it(zone):
    """``ipaddress`` takes any text for a zone id, and a client may dial what
    it takes: the request is checked as the address. Not as the name before
    its first colon (``fe80``), and not as a host with a bracket or a space
    in it, which no rule is stored as."""

    asked = "fe80::1%" + zone

    assert egress._bare_ipv6(asked) is False
    assert egress.domain_of(asked) == "fe80::1"
    assert egress.domain_of(asked.upper()) == "fe80::1"
    # A rule typed with it names no host, and is kept as typed.
    stored = egress.rule_pattern(asked)
    assert stored == asked
    assert egress.rule_matches_nothing(stored) is True
    assert not perm_match("fe80::1", stored) and not perm_match("fe80", stored)


def test_a_request_is_read_without_the_space_an_invisible_character_hid():
    """The IDNA codec drops a soft hyphen or a zero-width space. What stood
    behind one may be a space, and a host has none at either end."""

    assert egress.domain_of(SHY + " example.org") == "example.org"
    assert egress.domain_of("example.org " + ZWSP) == "example.org"
    assert egress.domain_of("example.org. " + ZWSP) == "example.org"


def test_a_grant_typed_between_brackets_is_the_grant_of_the_address():
    """What stands between the brackets is read like the address typed bare:
    a dot after it is not part of it, nor is a zone no interface has."""

    egress.reset_grants()
    try:
        for typed in (
            "[2001:db8::1.]",
            "[2001:db8::1" + IDEOGRAPHIC_STOP + "]",
            "[2001:DB8::1]:443",
        ):
            assert egress.grant_domain(typed) == ADDRESS, ascii(typed)
            assert egress.revoke_domain(ADDRESS) is True
        assert egress.grant_domain("[fe80::1%a b]") == "fe80::1"
    finally:
        egress.reset_grants()


@pytest.mark.parametrize("zone", ["", "a/b", "a%b"])
def test_text_ipaddress_refuses_is_no_address_to_a_request_either(zone):
    asked = "fe80::1%" + zone

    assert ":" not in egress.domain_of(asked)
    assert egress.rule_matches_nothing(egress.rule_pattern(asked)) is True


@pytest.mark.parametrize(
    "typed",
    [
        "http://[fe80::1%25a+b]/",
        "https://[fe80::1%25a+b]:443/x?y",
        "http://[2001:db8::1%a b]/",
        "http://[v1.a:b]/",
        "user:secret@[fe80::1%25a+b]:443",
    ],
)
def test_a_url_whose_brackets_hold_no_address_names_no_host(typed):
    """Cut at its first colon, what stood between the brackets was stored as
    a name: ``fe80``, ``2001``, ``v1.a`` (R6-REV-3, through a URL)."""

    stored = egress.rule_pattern(typed)

    assert egress.rule_matches_nothing(stored) is True
    for host in ("fe80", "2001", "v1.a", "fe80::1", "2001:db8::1"):
        assert not perm_match(host, stored), (typed, host)
    assert egress.rule_pattern(stored) == stored


def test_a_url_whose_brackets_hold_an_address_is_that_address():
    # R7-REV-1: "%25" is how a URL writes the "%" before a zone id
    # (RFC 6874), and a client dials the address with the zone "eth0".
    assert egress.rule_pattern("http://[FE80::1%25Eth0]:8080/x") == "fe80::1%eth0"
    assert egress.rule_pattern("https://user@[2001:DB8::1]/") == ADDRESS
    assert egress.rule_pattern("http://[::1]") == "::1"


def test_a_glob_that_ends_in_a_dot_does_not_answer_a_zoned_request(daemon):
    """The review's case: left out of the list, it answered the card."""

    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _allow(store, "fe80::1%*.", tool="*")
    assert egress.rule_matches_nothing("fe80::1%*.") is True
    assert "fe80::1%*." not in _listed(handler)

    result = a("request_network_access", [{"domain": "fe80::1%a."}])

    assert result.get("ok") is not True, result
    assert egress.granted_domains(frame_id=frame_a) == frozenset()


# --------------------------------------------------------------- the sweeps ----
ASCII_PIECES = [
    "*", "?", ".", "[", "]", ":", "/", "@", "%", "-", " ",
    "a", "f", "x", "A", "1", "0", "::1", "2001:db8::", "example.org", "http", "://",
    "[::1]", "443",
]  # fmt: skip
OTHER_PIECES = [IDEOGRAPHIC_STOP, chr(0xFF0E), chr(0xFF61), ZWSP, LRM, SHY, BOM]


def _draw(rng: random.Random, pieces: list[str], most: int = 5) -> str:
    return "".join(rng.choice(pieces) for _ in range(rng.randint(1, most)))


def _sprinkle(rng: random.Random, text: str) -> str:
    out = []
    for ch in text:
        if rng.random() < 0.3:
            out.append(rng.choice(UNSEEN))
        out.append(ch)
    return "".join(out) + rng.choice(UNSEEN)


def test_sweep_full_width_and_invisible_characters_change_nothing():
    rng = random.Random(20261203)
    wrong = []
    for _ in range(6000):
        typed = _draw(rng, ASCII_PIECES)
        if not typed.strip():
            continue  # only spaces: kept as typed (R3-NET-7)
        stored = egress.rule_pattern(typed)
        for spelled in (fullwidth(typed), _sprinkle(rng, typed)):
            if egress.rule_pattern(spelled) != stored:
                wrong.append(
                    (typed, ascii(spelled), stored, egress.rule_pattern(spelled))
                )

    assert wrong[:5] == [] and len(wrong) == 0


def test_sweep_storing_a_stored_pattern_changes_nothing():
    rng = random.Random(20261204)
    wrong = []
    for _ in range(8000):
        typed = _draw(
            rng, ASCII_PIECES + OTHER_PIECES + [fullwidth("*"), fullwidth("[")]
        )
        stored = egress.rule_pattern(typed)
        if egress.rule_pattern(stored) != stored:
            wrong.append(
                (ascii(typed), ascii(stored), ascii(egress.rule_pattern(stored)))
            )

    assert wrong[:5] == [] and len(wrong) == 0


def _is_address(text: str) -> bool:
    try:
        return ipaddress.ip_address(text).version == 6
    except ValueError:
        return False


def test_sweep_text_with_two_colons_is_an_address_or_no_host():
    """Never the text before its first colon (R6-REV-3)."""

    rng = random.Random(20261205)
    pieces = list("0123456789abcdefx.:%") + ["::", ZWSP, SHY, fullwidth("1"), "eth0"]
    wrong = []
    for _ in range(8000):
        typed = _draw(rng, pieces, most=9)
        seen = "".join(ch for ch in typed if ch not in UNSEEN)
        if seen.count(":") < 2 or not seen.strip(". "):
            continue
        stored = egress.rule_pattern(typed)
        named = egress.rule_names_host(stored) and not egress.rule_matches_nothing(
            stored
        )
        if named and not _is_address(stored):
            wrong.append((ascii(typed), stored))

    assert wrong[:5] == [] and len(wrong) == 0


def _fill(rng: random.Random, pattern: str) -> str:
    """A text the glob ``pattern`` may match: its wildcards filled in."""

    alphabet = "abcxyz0189.-:%_ " + IDEOGRAPHIC_STOP + "A/[]"
    out = []
    for kind, value in egress._glob_tokens(pattern):
        if kind == "literal":
            out.append(value)
        elif value == "?":
            out.append(rng.choice(alphabet))
        elif value == "*":
            out.append(_draw(rng, list(alphabet), most=4) if rng.random() < 0.8 else "")
        else:
            members = [ch for ch in value if ch not in "!-"] or ["x"]
            out.append(
                rng.choice(alphabet) if value[:1] == "!" else rng.choice(members)
            )
    return "".join(out)


def _a_rule_can_name(host: str) -> bool:
    """A host as a rule names it: what a request for it is matched as."""

    return (
        bool(host)
        and egress.rule_names_host(host)
        and egress.domain_of(host) == host
        and egress.rule_pattern(host) == host
    )


def test_sweep_a_pattern_judged_to_match_nothing_matches_no_host():
    """R6-REV-9, R5-REV-7, R4-LEAD-2: against the matcher, with the wildcards
    of each pattern filled in so that it does match."""

    rng = random.Random(20261206)
    pieces = (
        ASCII_PIECES
        + OTHER_PIECES
        + ["[a-z]", "[/]", "[[]", "[!x]", "[.]", "*.", "data/"]
    )
    judged = matched = 0
    wrong = []
    for _ in range(12000):
        typed = _draw(rng, pieces)
        # As it is stored today, and as an older release left it: as typed.
        for pattern in {egress.rule_pattern(typed), typed}:
            if not egress.rule_matches_nothing(pattern):
                continue
            judged += 1
            for _try in range(6):
                host = _fill(rng, pattern)
                if perm_match(host, pattern):
                    matched += 1
                    # R7-REV-3: what an allow answers is a host that the
                    # pattern matches as stored and as a network rule reads it.
                    if _a_rule_can_name(host) and perm_match(
                        host, egress.rule_pattern(pattern)
                    ):
                        wrong.append((ascii(pattern), ascii(host)))

    assert wrong[:5] == [] and len(wrong) == 0
    # The sweep did judge patterns, and did fill them so that they match.
    assert judged > 2000 and matched > 2000, (judged, matched)


def test_sweep_every_address_a_request_names_is_one_a_rule_can_name():
    """R6-REV-8: with a zone id or without, and whatever stands after it."""

    rng = random.Random(20261207)
    pieces = list("0123456789abcdef:%.-_~x ]/[") + [
        "::",
        "fe80::1",
        "%eth0",
        "[fe80::1",
        "[v1.",
        "+",
        "@",
        IDEOGRAPHIC_STOP,
        "A",
        "*",
        "::ffff:1.2.3.4",
        "fe80::2%en0",
    ]
    addresses = zoned = mapped = 0
    wrong = []
    for _ in range(20000):
        asked = _draw(rng, pieces, most=8)
        host = egress.domain_of(asked)
        if _is_address(asked.strip()):
            # What a client may dial as an address is checked as one: that
            # address, or the IPv4 one a mapped address is dialled as
            # (R8-REV-1).
            typed = ipaddress.IPv6Address(asked.strip().partition("%")[0])
            dialled = typed.ipv4_mapped or typed
            mapped += typed.ipv4_mapped is not None
            if ipaddress.ip_address(host.partition("%")[0]) != dialled:
                wrong.append((ascii(asked), ascii(host)))
        if ":" not in host:
            continue  # a name: the text before the first colon
        addresses += 1
        zoned += "%" in host
        if not _a_rule_can_name(host) or not _is_address(host):
            wrong.append((ascii(asked), ascii(host)))
        if set(host.rpartition(":")[0]) - set("0123456789abcdef:"):
            # R8-REV-2: what a glob with a colon in it is judged by.
            wrong.append((ascii(asked), ascii(host)))

    assert wrong[:5] == [] and len(wrong) == 0
    # The sweep did name addresses, with a zone id and mapped ones.
    assert addresses > 300 and zoned > 15 and mapped > 15, (addresses, zoned, mapped)


def test_sweep_a_request_names_a_host_the_way_the_list_takes_it_to():
    """What :func:`egress.rule_matches_nothing` judges a glob by, of every
    host a request can name, a rule's or not: lower case, no bracket at its
    start, none of ``/`` ``]`` ``@`` ``#`` ``?``, no input method's stop,
    no dot at its end. And a colon only as an address has one (R8-REV-2):
    nothing but hex digits and colons before the last."""

    rng = random.Random(20261209)
    pieces = (
        ASCII_PIECES
        + OTHER_PIECES
        + list("#?\\+~_\t")
        + ["[v1.", "[fe80::1", "%eth0", "%25", "xn--", "//", chr(0xFC), chr(0x4E2D)]
        + [chr(0x130), chr(0xDF), chr(0x3000), chr(0x0660), chr(0x1F), "E", "Z"]
    )
    named = with_a_colon = 0
    wrong = []
    for _ in range(40000):
        asked = _draw(rng, pieces, most=7)
        host = egress.domain_of(asked)
        if not host:
            continue
        named += 1
        with_a_colon += ":" in host
        if (
            host[0] == "["
            or any(ch in host for ch in "/]@#?")
            or host.lower() != host
            or host.translate(egress._IDEOGRAPHIC_STOPS) != host
            or host[-1] == "."
            or set(host.rpartition(":")[0]) - set("0123456789abcdef:")
        ):
            wrong.append((ascii(asked), ascii(host)))

    assert wrong[:5] == [] and len(wrong) == 0
    # Measured: 19655 hosts named, 671 of them with a colon.
    assert named > 15000 and with_a_colon > 450, (named, with_a_colon)


def test_sweep_what_stands_between_brackets_is_its_address_or_no_host():
    """R6-REV-3 through a URL, a port, a path: never the first group."""

    rng = random.Random(20261208)
    inside = list("0123456789abcdef:%.+ x") + [
        "::",
        "fe80::1",
        "2001:db8::",
        "%25eth0",
        "%eth0",
        "v1.",
        ZWSP,
    ]
    before = ["", "http://", "https://user@", "HTTP://", "user:secret@"]
    after = ["", ":443", "/x", ":443/x?y", ".", ":"]
    named = 0
    wrong = []
    for _ in range(12000):
        inner = _draw(rng, inside, most=7)
        if inner.count(":") < 2:
            continue
        typed = rng.choice(before) + "[" + inner + "]" + rng.choice(after)
        stored = egress.rule_pattern(typed)
        if not egress.rule_names_host(stored) or egress.rule_matches_nothing(stored):
            continue
        named += 1
        if not _is_address(stored) or not _a_rule_can_name(stored):
            wrong.append((ascii(typed), ascii(stored)))

    assert wrong[:5] == [] and len(wrong) == 0
    assert named > 200, named
