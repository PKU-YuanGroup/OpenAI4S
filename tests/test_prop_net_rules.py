"""Property tests: how a network rule is stored, read and migrated.

Each property states a rule that a run of fixes established for one input
and that holds for every input of its kind. The fixes it generalises are
named in its docstring.

| Bug class | Property | Fixes |
|---|---|---|
| a network rule stored once is stored differently the second time | `test_a_network_rule_is_stored_as_it_would_be_stored_again` | 1f4259340, bae346599 |
| a rule typed as a host is stored as another host, or as `*` | `test_an_allow_typed_as_a_host_is_that_host_or_refused` | 298e2e78f, 70cb49e63, a7f253738, 134256e4b, 9466f5adc |
| a deny or an ask typed in one spelling misses another spelling of its host | `test_a_deny_or_an_ask_answers_for_every_spelling_of_its_host` | 298e2e78f, 70cb49e63, a7f253738, 97651ea0c, d1f2db843, 3ceb91f95, cb6fdf3bf, dea0384de, 102046768, 35d9eca9e |
| a rule kept as typed under a tool glob reads otherwise than the card's own | `test_a_rule_under_a_tool_glob_answers_as_the_cards_own_rule_does` | 85033e821 |
| lower case widens an allow's character class | `test_an_allow_glob_opens_no_host_its_text_does_not_name` | 35d9eca9e |
| a rule stored as a glob, or as `*`, that was typed with no wildcard | `test_a_rule_is_a_glob_only_where_a_wildcard_was_typed` | 333176bc5 |
| the Network page hides a rule that opens a host, or lists one that opens none | `test_the_network_page_lists_an_allow_exactly_where_it_can_open_a_host` | 18c9fff4a |
| a wildcard rule is narrowed for a chain of commands where it should not be | `test_chaining_a_bash_command_never_loosens_its_answer` | 18bc95cfe |
| the install detector backtracks on a crafted command | `test_installs_packages_answers_as_its_old_pattern_did_in_linear_time` | b83b270c2 |
| migration 52 rewrites a rule so that a request is answered more loosely | `test_migration_52_answers_no_request_more_loosely` | 0e40865f9 |
| migration 52's report keeps what a rule's text should not | `test_migration_52_report_keeps_no_secret_and_no_scope_id` | 7f91f1ba4, 67a157828, c8633d0f3, 3341f0ebc |
| a deny for a fetch misses a URL of its host written another way | `test_a_deny_for_a_fetch_answers_for_every_url_of_its_host` | 10126ad83, 28f716406 |
| an allow remembered from a fetch card answers other targets | `test_an_allow_remembered_from_a_fetch_card_answers_that_target_alone` | fdfd0823e, eaec61b12 |
| an overlong host is kept in the cache of spellings | `test_an_overlong_host_is_never_kept_in_the_cache_of_spellings` | 5a9373b46, 58f31457b |

Offline and hermetic: rules live in an in-memory SQLite table per example;
nothing is resolved or dialled.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import itertools
import json
import re
import sqlite3
import threading
import time
import unicodedata
from pathlib import Path

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from openai4s import egress, webtools
from openai4s.storage import permissions as perms
from openai4s.storage.permissions import (
    NetworkRuleRefused,
    PermissionRuleRepository,
    installs_packages,
    keep_network_rules_report,
    normalise_network_rules,
)

NET = "request_network_access"

_SCHEMA = """
CREATE TABLE permission_rules (
    rule_id TEXT PRIMARY KEY, scope TEXT NOT NULL,
    scope_id TEXT NOT NULL DEFAULT '', tool TEXT NOT NULL,
    pattern TEXT NOT NULL DEFAULT '*', decision TEXT NOT NULL,
    created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE UNIQUE INDEX ux_perm ON permission_rules(scope, scope_id, tool, pattern);
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER);
"""


def repository() -> tuple[sqlite3.Connection, PermissionRuleRepository]:
    """A rule table of its own, as the Store holds one, for one example."""
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(_SCHEMA)
    ticks = itertools.count(1000)
    settings: dict[str, str] = {}
    return conn, PermissionRuleRepository(
        conn,
        threading.RLock(),
        clock_ms=lambda: next(ticks),
        get_setting=lambda key, default=None: settings.get(key, default),
        set_setting=settings.__setitem__,
    )


# --------------------------------------------------------------------------- #
# hosts, and the ways a person writes one for a rule
# --------------------------------------------------------------------------- #

#: Unicode's Default_Ignorable_Code_Point ranges, less the Hangul fillers (which
#: print blank), each given by its ends: characters a screen shows nothing for.
_INVISIBLE = [
    0x00AD, 0x034F, 0x061C, 0x17B4, 0x17B5, 0x180B, 0x180F, 0x200B, 0x200F,
    0x202A, 0x202E, 0x2060, 0x206F, 0xFE00, 0xFE0F, 0xFEFF, 0xFFF0, 0xFFF8,
    0x1BCA0, 0x1BCA3, 0x1D173, 0x1D17A, 0xE0000, 0xE0FFF,
]  # fmt: skip
#: What an input method types for a full stop.
_STOPS = [".", "\u3002", "\uff0e", "\uff61"]
_FULLWIDTH = {chr(code): chr(code + 0xFEE0) for code in range(0x21, 0x7F)}
_LDH = "abcdefghijklmnopqrstuvwxyz0123456789"
#: Lower-case letters every IDNA standard spells alike.
_UNICODE = "üöéжαñ"
#: Spelled ``ss`` / ``σ`` by IDNA 2003 and kept by IDNA 2008.
_TWO_WAYS = "ßς"


@st.composite
def _label(draw, *, international: bool) -> str:
    body = draw(
        st.text(
            _LDH + (_UNICODE + _TWO_WAYS if international else ""),
            min_size=1,
            max_size=8,
        )
    )
    if len(body) > 2 and draw(st.booleans()):
        cut = draw(st.integers(1, len(body) - 1))
        body = body[:cut] + "-" + body[cut:]
    return body


@st.composite
def dns_names(draw) -> str:
    """A name in lower case, international or not."""
    international = draw(st.booleans())
    labels = draw(st.lists(_label(international=international), min_size=1, max_size=3))
    return ".".join(
        [*labels, draw(st.text("abcdefghijklmnopqrstuvwxyz", min_size=2, max_size=5))]
    )


def idna_2003(name: str) -> str:
    """The ASCII name Python's codec (IDNA 2003) gives a lower-case name."""
    return name.encode("idna").decode("ascii")


def idna_2008(name: str) -> str:
    """The ASCII name an IDNA 2008 client dials for a lower-case name of our letters."""
    return ".".join(
        label if label.isascii() else "xn--" + label.encode("punycode").decode()
        for label in name.split(".")
    )


@st.composite
def ipv6_addresses(draw) -> ipaddress.IPv6Address:
    groups = draw(st.lists(st.integers(0, 0xFFFF), min_size=8, max_size=8))
    zeros = draw(st.integers(0, 8))
    start = draw(st.integers(0, 8 - zeros))
    groups[start : start + zeros] = [0] * zeros
    if draw(st.integers(0, 5)) == 0:  # an IPv4-mapped address
        groups[:6] = [0, 0, 0, 0, 0, 0xFFFF]
    return ipaddress.IPv6Address(":".join(f"{g:x}" for g in groups))


def _ipv6_spellings(address: ipaddress.IPv6Address) -> list[str]:
    # The groups worked out here: an interpreter may write a mapped address's
    # last two in dotted form.
    groups = [f"{(int(address) >> (16 * (7 - i))) & 0xFFFF:04x}" for i in range(8)]
    tail = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return [
        address.compressed,
        ":".join(groups),
        ":".join(g.lstrip("0") or "0" for g in groups),
        address.compressed.upper(),
        ":".join(groups[:6]) + ":" + str(tail),
    ]


@st.composite
def hosts(draw) -> tuple[str, str, str, frozenset[str]]:
    """``(kind, host, typed, requested)``: a host as a request names it, the
    name as a person types it, and every name a client may dial for it."""
    kind = draw(st.sampled_from(["dns", "dns", "ipv4", "ipv6"]))
    if kind == "dns":
        name = draw(dns_names())
        typed = "".join(
            ch.upper() if ch not in _TWO_WAYS and draw(st.booleans()) else ch
            for ch in name
        )
        return (
            kind,
            idna_2003(name),
            typed,
            frozenset({idna_2003(name), idna_2008(name)}),
        )
    if kind == "ipv4":
        host = ".".join(str(draw(st.integers(0, 255))) for _ in range(4))
        return kind, host, host, frozenset({host})
    address = draw(ipv6_addresses())
    mapped = address.ipv4_mapped
    host = str(mapped) if mapped is not None else address.compressed
    return (
        kind,
        host,
        draw(st.sampled_from(_ipv6_spellings(address))),
        frozenset({host}),
    )


_PORTS = ["", "", ":443", ":8080", ":", ":65535", ":0", ":80", ":*"]


@st.composite
def presented(
    draw, kind: str, typed: str, *, glob: bool, ports: list[str] = _PORTS
) -> str:
    """``typed`` as a person types or pastes it for a rule: with a port, as a
    URL, with a sentence's stop, in full width, with characters a screen does
    not show, between spaces."""
    text = typed
    bracketed = kind == "ipv6"
    port = draw(st.sampled_from(ports))
    as_url = not glob and draw(st.booleans())
    if as_url:
        scheme = draw(st.sampled_from(["https", "http", "HTTPS", "Http", "ftp", "wss"]))
        user = draw(st.sampled_from(["", "", "user@", "user:pw@"]))
        authority = f"[{text}]" if bracketed else text
        letters = [i for i, ch in enumerate(authority) if ch.isascii() and ch.isalpha()]
        if not bracketed and letters and draw(st.booleans()):
            at = draw(
                st.sampled_from(letters)
            )  # an escaped letter, as an address bar writes one
            authority = (
                authority[:at] + "%%%02X" % ord(authority[at]) + authority[at + 1 :]
            )
        tail = draw(
            st.sampled_from(["", "/", "/data/x.csv", "/?q=1", "#top", "/a?b#c"])
        )
        text = f"{scheme}://{user}{authority}{port}{tail}"
    elif bracketed and (port or draw(st.booleans())):
        text = f"[{text}]{port}"
    elif not bracketed:
        text += port
    if draw(st.booleans()):
        text += draw(st.sampled_from(_STOPS))
    if not (as_url or bracketed or glob) and draw(st.booleans()):
        text = "." + text  # "this name and below"
    if draw(st.booleans()):
        text = "".join(
            _FULLWIDTH.get(ch, ch) if draw(st.integers(0, 3)) == 0 else ch
            for ch in text
        )
    for _ in range(draw(st.integers(0, 2))):
        at = draw(st.integers(0, len(text)))
        text = text[:at] + chr(draw(st.sampled_from(_INVISIBLE))) + text[at:]
    before = draw(st.sampled_from(["", " ", "\t", "\u3000"]))
    return before + text + draw(st.sampled_from(["", " ", "\u3000"]))


#: The class bodies a glob may hold, some in capitals; a range from a digit
#: to a capital puts ``_`` in it when read in lower case.
_CLASS_BODIES = [
    "a-z",
    "A-Z",
    "0-9",
    "0-Z",
    "0-Z",
    "0-Z",
    "a-f",
    "A-F",
    "a-zA-Z",
    "0-9a-z",
    "_-a",
    "x-zA-C",
]


@st.composite
def globs(draw) -> tuple[list[tuple], str, frozenset[str]]:
    """``(tokens, typed, requested)``: a glob, as tokens and as a person types
    it, and every name a client may dial for a host it matches.

    Each class matches its character one way for the whole glob: as typed,
    or read in lower case -- the two readings a deny is held to.
    """
    name = draw(dns_names())
    labels = name.split(".")
    mode = draw(st.sampled_from(["typed", "lower"]))
    tokens: list[tuple] = []
    first = 0
    if len(labels) > 1 and draw(st.booleans()):
        first = draw(st.integers(1, len(labels) - 1))
        tokens += [("star",), ("lit", ".")]
    for index in range(first, len(labels)):
        label = labels[index]
        if index > first:
            tokens.append(("lit", "."))
        if not label.isascii():
            tokens.append(("lit", label))
            continue
        at = 0
        while at < len(label):
            ch, roll = label[at], draw(st.integers(0, 9))
            if roll == 0:
                tokens.append(("q",))
            elif roll == 1 and ch != "-":
                body = draw(
                    st.sampled_from([*_CLASS_BODIES, ch.upper() + ch, ch.upper() + "x"])
                )
                negated = draw(st.integers(0, 3)) == 0
                shown = body if mode == "typed" else body.lower()
                if fnmatch.fnmatchcase(ch, "[" + "!" * negated + shown + "]"):
                    tokens.append(("cls", body, negated))
                else:
                    tokens.append(("lit", ch))
            elif roll == 2:
                tokens.append(("star",))
                at = max(draw(st.integers(at, len(label))), at + 1)
                continue
            else:
                tokens.append(("lit", ch))
            at += 1
    text = "".join(
        (
            "".join(
                c.upper() if c.isascii() and draw(st.booleans()) else c
                for c in token[1]
            )
            if token[0] == "lit"
            else _glob_text([token])
        )
        for token in tokens
    )
    typed = draw(presented("dns", text, glob=True))
    return tokens, typed, frozenset({idna_2003(name), idna_2008(name)})


def _glob_text(tokens: list[tuple]) -> str:
    out = []
    for token in tokens:
        if token[0] == "cls":
            out.append("[" + "!" * token[2] + token[1] + "]")
        else:
            out.append({"star": "*", "q": "?"}.get(token[0]) or token[1])
    return "".join(out)


#: The characters a request's host is written in, and a few it is not.
_HOST_CHARS = "abcdefghijklmnopqrstuvwxyz0123456789-._`^!~"


def _class_names(body: str, negated: bool) -> set[str]:
    """What a class typed ``[body]`` names: a character it matches as typed,
    or, not negated, one it matches written as a capital."""
    group = "[" + "!" * negated + body + "]"
    return {
        ch
        for ch in _HOST_CHARS
        if fnmatch.fnmatchcase(ch, group)
        or (not negated and fnmatch.fnmatchcase(ch.upper(), group))
    }


def _named_by(tokens: list[tuple]) -> re.Pattern[str]:
    """The hosts a glob's text names, at its widest: letters in either case, a
    class as typed or written as a capital, an international label in either
    standard's spelling."""
    out = []
    for token in tokens:
        if token[0] == "star":
            out.append(".*")
        elif token[0] == "q":
            out.append(".")
        elif token[0] == "cls":
            names = sorted(_class_names(token[1], token[2]))
            out.append("[" + "".join(map(re.escape, names)) + "]" if names else "(?!)")
        elif token[1].isascii():
            out.append(re.escape(token[1]))
        else:
            spelled = {idna_2003(token[1]), idna_2008(token[1])}
            out.append("(?:" + "|".join(map(re.escape, spelled)) + ")")
    return re.compile("".join(out), re.S)


@st.composite
def near(draw, around: frozenset[str]) -> set[str]:
    """Hosts one character away from those in ``around``, and a few more."""
    base = draw(st.sampled_from(sorted(around)))
    out = {"x" + base, "_" + base, "a.b", "1", "::1"}
    # An underscore in each place: lower case puts one in a class of capitals.
    out |= {base[:at] + "_" + base[at + 1 :] for at in range(len(base))}
    for _ in range(16):
        at = draw(st.integers(0, len(base) - 1))
        ch = draw(st.sampled_from(_HOST_CHARS) | st.sampled_from("_`^"))
        out.add(base[:at] + ch + base[at + 1 :])
    return out


def _decide(
    tool: str, text: str, decision: str, asked: set[str] | frozenset[str]
) -> dict[str, str] | None:
    """What a rule saved as ``tool`` / ``text`` / ``decision`` answers for each
    host, beside a rule of the other kind for every tool; None where the rule
    is refused."""
    _conn, repo = repository()
    other = "ask" if decision == "allow" else "allow"
    repo.set_rule(scope="global", tool="*", pattern="*", decision=other)
    try:
        repo.set_rule(scope="global", tool=tool, pattern=text, decision=decision)
    except NetworkRuleRefused:
        return None
    return {host: repo.resolve(tool=NET, pattern_input=host) for host in asked}


# --------------------------------------------------------------------------- #
# arbitrary text, for what must hold whatever is typed
# --------------------------------------------------------------------------- #

_PIECES = [
    "https://", "http://", "HTTPS://", "x\u3002y://", "\u212ahttps://", "//", "://",
    "example.org", "Example.ORG", "a", "b\u00fccher", "stra\u00dfe", "xn--bcher-kva", "xn--",
    "[::1]", "[2001:db8::1]", "2001:db8::1", "::ffff:1.1.1.1", "fe80::1%eth0", "1.2.3.4",
    ":443", ":*", ":", ":99999", ".", " ", "\u3000", "\u3002", "\uff0e", "\u2024", "\u2026",
    "\ufe52", "*", "?", "[", "]", "[!:]", "[A-Z]", "[0-Z]", "\uff0a", "\ufe61", "\ufe56", "@", "user:pw@",
    "/", "/x", "?q=1", "#f", "%2e", "%41", "%E2%80%8B", "\u200b", "\u00ad", "\u200e", "-", "_",
    "\u00e9-", "\u0130", "\t", "\n",
]  # fmt: skip


#: What the IDNA codec reads a dot in, and a sign that is a letter in lower case.
_DOTS_TO_THE_CODEC = ["\u2024", "\u2025", "\u2026", "\ufe52", "\u3002", ".", ""]
_CASED_SIGNS = ["\u212a", "\u0130", "\u2126", ""]


@st.composite
def rule_texts(draw) -> str:
    """Text typed for a rule: well formed or not, in any spelling."""
    roll = draw(st.integers(0, 5))
    if roll == 0:
        return "".join(draw(st.lists(st.sampled_from(_PIECES), max_size=6)))
    if roll == 1:
        return draw(
            st.text(st.sampled_from(sorted(set("".join(_PIECES)))), max_size=16)
        )
    if roll == 2:  # nothing a screen shows
        return draw(
            st.text(st.sampled_from(" \t\n\u3000\u200b\u00ad\ufeff"), max_size=4)
        )
    # A name with what the codec reads as a dot beside a space around it, or
    # a URL with a sign in its scheme.
    around = [
        draw(st.sampled_from(_DOTS_TO_THE_CODEC))
        + draw(st.sampled_from(["", " ", " ", "\u3000"]))
        for _ in "ab"
    ]
    name = draw(
        st.sampled_from(
            ["a", "example.org", "a", "b\u00fccher.example", "*.example.org", "::1"]
        )
    )
    if roll > 3:
        scheme = draw(st.sampled_from(_CASED_SIGNS)) + draw(
            st.sampled_from(["https://", "http://"])
        )
        lead = draw(
            st.sampled_from([".", "%2e", "\u3002", "%E2%80%8B.", "%E2%80%8E", ""])
        )
        name = draw(
            st.sampled_from(["b\u00fccher.example", "a", "\u00fc.example", name])
        )
        return scheme + lead + name + draw(st.sampled_from(["", "/x?y", "/*"]))
    return around[0] + name + around[1][::-1]


# --------------------------------------------------------------------------- #
# properties: how a rule is stored
# --------------------------------------------------------------------------- #


@example(
    "https://.b\u00fccher.example/"
)  # R7-LEAD-8: a dot before an international name
@given(rule_texts() | hosts().flatmap(lambda h: presented(h[0], h[2], glob=False)))
def test_a_network_rule_is_stored_as_it_would_be_stored_again(typed: str) -> None:
    """What a network rule is stored as is stored as itself when typed again.

    Generalises: 1f4259340, bae346599.
    """
    for decision in ("allow", "deny", "ask"):
        stored = perms.network_rule_text(typed, decision)
        assert perms.network_rule_text(stored, decision) == stored, (typed, decision)


#: What may follow a host and leaves the text naming no host: no port, or a
#: port no socket has, or text after an address's bracket.
_NO_PORT = [":1x", ":99999", ":+80", ": 80", "]", ":8_0"]
_NOT_AN_ADDRESS = ["x", "]", "%", ":", ":::"]
_AFTER_A_BRACKET = ["x", "]", "@evil.example", ":99999", ":1x", "\u3002x", "/32"]


@st.composite
def _hosts_typed(draw) -> tuple[str, str, bool]:
    """``(typed, host, spelled)``: a host typed some way for a rule, or the
    host followed by text that leaves it naming none (``spelled`` False)."""
    kind, host, typed, _requested = draw(hosts())
    if draw(st.booleans()):
        return draw(presented(kind, typed, glob=False)), host, True
    if kind != "ipv6":
        return typed + draw(st.sampled_from(_NO_PORT)), host, False
    if draw(st.booleans()):
        return typed + draw(st.sampled_from(_NOT_AN_ADDRESS)), host, False
    return f"[{typed}]" + draw(st.sampled_from(_AFTER_A_BRACKET)), host, False


@given(_hosts_typed())
def test_an_allow_typed_as_a_host_is_that_host_or_refused(
    case: tuple[str, str, bool],
) -> None:
    """An allow typed as a host is stored as that host, or refused; one whose
    text names no host is refused -- never stored as another host or as
    ``*``.

    Generalises: 298e2e78f, 70cb49e63, a7f253738, 134256e4b, 9466f5adc.
    """
    typed, host, spelled = case
    refused = perms.network_rule_refusal(typed, "allow") is not None
    stored = perms.network_rule_text(typed, "allow")
    if spelled:
        assert refused or stored == host, (typed, stored, host)
    else:
        assert refused, (typed, stored)


@st.composite
def _rules_for_a_host(draw) -> tuple[str, frozenset[str]]:
    if draw(st.booleans()):
        kind, host, typed, requested = draw(hosts())
        return draw(presented(kind, typed, glob=False)), requested | {host}
    _tokens, typed, requested = draw(globs())
    return typed, requested


@given(_rules_for_a_host(), st.sampled_from(["deny", "ask"]))
def test_a_deny_or_an_ask_answers_for_every_spelling_of_its_host(
    case: tuple[str, frozenset[str]], decision: str
) -> None:
    """A deny or an ask typed for a host, or for a glob of hosts, in any of
    the ways a person writes one, is refused, or answers for that host in
    every name a client dials for it -- beside an allow for every request.

    Generalises: 298e2e78f, 70cb49e63, a7f253738, 97651ea0c, d1f2db843,
    3ceb91f95, cb6fdf3bf, dea0384de, 102046768, 35d9eca9e.
    """
    typed, requested = case
    answered = _decide(NET, typed, decision, requested)
    if answered is not None:
        assert set(answered.values()) == {decision}, (typed, answered)


@given(
    _rules_for_a_host(),
    st.sampled_from(["*", "request_*", "request_network_*", ""]),
    st.sampled_from(["allow", "deny", "ask"]),
)
def test_a_rule_under_a_tool_glob_answers_as_the_cards_own_rule_does(
    case: tuple[str, frozenset[str]], tool: str, decision: str
) -> None:
    """A rule saved for a tool glob that covers the network card (kept as
    typed) denies or asks wherever the same text saved for the card does, and
    allows nowhere it does not.

    Generalises: 85033e821.
    """
    typed, requested = case
    own = _decide(NET, typed, decision, requested)
    assume(own is not None)
    under_glob = _decide(tool, typed, decision, requested)
    assert under_glob is not None
    for host in requested:
        if decision == "allow":
            assert under_glob[host] != "allow" or own[host] == "allow", (typed, host)
        else:
            assert own[host] != decision or under_glob[host] == decision, (typed, host)


@given(globs(), st.data())
def test_an_allow_glob_opens_no_host_its_text_does_not_name(
    case: tuple[list[tuple], str, frozenset[str]], data: st.DataObject
) -> None:
    """An allow typed as a glob opens only hosts its text names, letters read
    in either case and a class as typed or written as a capital: storing it
    in lower case never widens it.

    Generalises: 35d9eca9e.
    """
    tokens, typed, requested = case
    asked = data.draw(near(requested)) | requested
    answered = _decide(NET, typed, "allow", asked)
    assume(answered is not None)
    named = _named_by(tokens)
    for host, answer in answered.items():
        assert answer != "allow" or named.fullmatch(host), (typed, host)


def _shown(text: str) -> str:
    """``text`` as a screen shows it: full-width forms as ASCII, and nothing
    for a character with no visible form."""
    out = []
    for ch in text:
        code = ord(ch)
        if code == 0x3000 or 0xFF01 <= code <= 0xFF5E:
            ch = " " if code == 0x3000 else chr(code - 0xFEE0)
        if unicodedata.category(ch) == "Cf" or any(
            lo <= ord(ch) <= hi for lo, hi in zip(_INVISIBLE[::2], _INVISIBLE[1::2])
        ):
            continue
        out.append(ch)
    return "".join(out)


@given(rule_texts())
def test_a_rule_is_a_glob_only_where_a_wildcard_was_typed(typed: str) -> None:
    """A network rule is stored as a glob -- or as the empty text, which
    matches every host -- only where a wildcard was typed, and as ``*``
    only where a star alone or nothing was typed.

    Generalises: 333176bc5.
    """
    shown = _shown(typed)
    for decision in ("allow", "deny"):
        stored = perms.network_rule_text(typed, decision)
        if stored in ("", "*"):
            assert typed == "" or shown.strip() == "*", (typed, decision, stored)
        if typed and any(ch in stored for ch in "*?["):
            assert any(ch in shown for ch in "*?["), (typed, decision, stored)


# --------------------------------------------------------------------------- #
# properties: what the Network page lists
# --------------------------------------------------------------------------- #


def _insert(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    """Rows as an earlier release saved them: no rewrite on the way in."""
    for at, (
        rule_id,
        scope,
        scope_id,
        tool,
        pattern,
        decision,
        updated_at,
    ) in enumerate(rows):
        conn.execute(
            "INSERT OR IGNORE INTO permission_rules(rule_id, scope, scope_id, tool, pattern,"
            " decision, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
            (rule_id, scope, scope_id, tool, pattern, decision, at, updated_at),
        )


def _is_a_requests_host(text: str) -> bool:
    return bool(text) and egress.domain_of(text) == text


@given(
    _rules_for_a_host() | rule_texts().map(lambda text: (text, frozenset())),
    st.sampled_from([NET, "request_*", "*", ""]),
    st.data(),
)
# A dot and a full-width star: the rule equals itself, but it is no host.
@example(case=(".\uff0a", frozenset()), tool=NET, data=None)
def test_the_network_page_lists_an_allow_exactly_where_it_can_open_a_host(
    case: tuple[str, frozenset[str]], tool: str, data: st.DataObject
) -> None:
    """An allow kept as typed -- saved for a tool glob, or before rules were
    stored by host -- is left off the Network page only where it opens no
    host a client can dial; and one with no wildcard is listed only where
    it opens the host it spells.

    Generalises: 18c9fff4a.
    """
    text, requested = case
    conn, repo = repository()
    _insert(conn, [("r", "global", "", tool, text, "allow", 1)])
    asked = {
        text,
        text.strip(),
        text.lower(),
        egress.domain_of(text),
        egress.rule_pattern(text),
    }
    if requested:
        asked |= requested | data.draw(near(requested))
    opened = {
        host
        for host in asked
        if _is_a_requests_host(host)
        and repo.resolve(tool=NET, pattern_input=host) == "allow"
    }
    if egress.rule_matches_nothing(text):
        # `domain_of` gives a request's host in ASCII. Other characters stay
        # only in a name with no ASCII form that is a host, and a client
        # cannot dial that one either.
        dialled = {host for host in opened if host.isascii()}
        assert not dialled, (text, tool, dialled)
    elif text and not any(ch in text for ch in "*?["):
        assert opened == {text}, (text, tool, opened)


# --------------------------------------------------------------------------- #
# properties: bash commands
# --------------------------------------------------------------------------- #

_WORDS = ["rm", "git", "echo"]
_STRICTNESS = {"allow": 0, "ask": 1, "maybe": 1, "deny": 2}


@given(
    st.lists(
        st.tuples(
            st.sampled_from([*_WORDS, "*"]),
            st.sampled_from(["bash", "*"]),
            st.sampled_from(["allow", "ask", "deny"]),
        ),
        min_size=1,
        max_size=5,
        unique_by=lambda rule: rule[:2],
    ),
    st.sampled_from(_WORDS),
    st.sampled_from(["-rf x", "status", "-c 'a; b'", "x"]),
    st.sampled_from(["; ", " && ", " | ", " || ", " & ", "\n", " > ", " $(", " `"]),
    st.sampled_from(_WORDS),
)
def test_chaining_a_bash_command_never_loosens_its_answer(
    rules: list[tuple[str, str, str]], word: str, argument: str, joint: str, then: str
) -> None:
    """Under rules of the form ``<word> *`` and ``*``, a command followed by
    another is answered at least as strictly as the first command alone.

    Generalises: 18bc95cfe.
    """
    _conn, repo = repository()
    for head, tool, decision in rules:
        pattern = "*" if head == "*" else head + " *"
        repo.set_rule(scope="global", tool=tool, pattern=pattern, decision=decision)
    first = f"{word} {argument}"
    alone = repo.resolve(tool="bash", pattern_input=first)
    chained = repo.resolve(tool="bash", pattern_input=f"{first}{joint}{then} y")
    assert _STRICTNESS[chained] >= _STRICTNESS[alone], (
        rules,
        first,
        joint,
        alone,
        chained,
    )


#: The install detector's pattern before b83b270c2: the oracle for its answers.
#: Read as data from the fixture that fix left (tests/test_permissions.py reads
#: it too): it backtracks, and only the short commands generated below are
#: searched with it.
_PACKAGE_INSTALL_BEFORE = re.compile(
    json.loads(
        (Path(__file__).parent / "fixtures" / "package_install_pattern.json").read_text(
            "utf-8"
        )
    )["pattern"]
)
_COMMAND_PIECES = [
    "pip", "pip3.11", "pipx", "uv", "python", "python3", "-m", "conda", "mamba", "npm",
    "apt-get", "brew", "cargo", "install", "i", "add", "sync", "create", "ci", "env", "tool",
    "-U", "-q", "--user", "-", "/usr/bin/", "./", ";", "&&", "|", "(", ")", "`", "x", "pkg",
    "install.packages(", "BiocManager::install(", "remotes::install_github", " ", " ", "\t",
    "\n", "\u3000", "a;", "-x/pip", "env=1",
]  # fmt: skip
_RUNS = [";", "(", ";/", "a;", " -x/pip", "`", "|/", "&&", " pip -x"]


@given(
    st.lists(st.sampled_from(_COMMAND_PIECES), max_size=10).map("".join),
    st.sampled_from(_RUNS),
    st.sampled_from(_COMMAND_PIECES),
)
def test_installs_packages_answers_as_its_old_pattern_did_in_linear_time(
    command: str, run: str, tail: str
) -> None:
    """A rule's pattern is read as a package install exactly where the old
    pattern found one, and a call wherever it found one -- a call is one in
    more spellings too, those the shell makes into an install
    (tests/test_sec_install_verb.py), compared with the widened pattern in
    tests/test_permissions.py -- and one of 48 000 characters is read in
    under a second whatever it repeats.

    Generalises: b83b270c2.
    """
    expected = _PACKAGE_INSTALL_BEFORE.search(command) is not None
    assert installs_packages("bash", command, rule_pattern=True) == expected, command
    if expected:
        assert installs_packages("bash", command), command
    long = run * (48_000 // len(run)) + tail
    # The fastest of up to three calls: on a busy CI runner one call that
    # takes 0.015 s on a laptop once took 0.55 s. On a laptop the slowest run
    # here takes 0.1 s, and the pattern this replaced takes 1.1 s to 8 s.
    times: list[float] = []
    while len(times) < 3 and (not times or times[-1] >= 1.0):
        started = time.perf_counter()
        installs_packages("bash", long)
        times.append(time.perf_counter() - started)
    assert min(times) < 1.0, (run, tail, times)


# --------------------------------------------------------------------------- #
# properties: migration 52
# --------------------------------------------------------------------------- #

_SCOPES = [("global", ""), ("project", "p"), ("conversation", "c")]
_ODD_TEXTS = ["*", "\uff0a", "* ", "*.*:*", "*.*", "", "\u3002", ":", "?*", "[a-z]*"]


@st.composite
def _saved_rows(draw) -> tuple[list[tuple], set[str]]:
    """Rows an earlier release saved for the card, mostly around one host,
    and the hosts to ask about."""
    kind, host, typed, requested = draw(hosts())
    asked = set(requested) | {host}
    rows = []
    texts: list[str] = []
    for index in range(draw(st.integers(1, 5))):
        roll = draw(st.integers(0, 7))
        if roll <= 1:
            text = draw(presented(kind, typed, glob=False))
        elif roll == 2:
            text = host
        elif roll == 3:
            text = draw(st.sampled_from(_ODD_TEXTS))
        elif roll == 4:  # a glob around the end of a name the host is dialled by
            spelled = draw(st.sampled_from(sorted(requested)))
            text = "*" + spelled[draw(st.integers(0, len(spelled) - 1)) :]
        elif roll == 7 and texts:  # a text another row holds
            text = draw(st.sampled_from(texts))
        elif roll == 5:
            _tokens, text, globbed = draw(globs())
            asked |= globbed
        else:
            text = draw(rule_texts())
        scope, scope_id = draw(st.sampled_from(_SCOPES))
        tool = draw(st.sampled_from([NET, NET, NET, "request_*", "*"]))
        decision = draw(
            st.sampled_from(["allow", "ask", "deny", "allow", "ask", "maybe"])
        )
        rows.append(
            (
                f"r{index}",
                scope,
                scope_id,
                tool,
                text,
                decision,
                draw(st.integers(1, 4)),
            )
        )
        texts.append(text)
    return rows, asked | draw(near(frozenset(asked)))


def _answers(repo: PermissionRuleRepository, asked: set[str]) -> dict[str, str]:
    return {
        host: repo.resolve(
            tool=NET, pattern_input=host, root_frame_id="c", project_id="p"
        )
        for host in asked
    }


@given(_saved_rows())
def test_migration_52_answers_no_request_more_loosely(
    case: tuple[list[tuple], set[str]],
) -> None:
    """Migration 52 completes, and answers no request more loosely than the
    rows it rewrote did -- except where an allow that did not match the host
    as typed now matches it, and names some part of a host's name.

    Generalises: 0e40865f9.
    """
    rows, asked = case
    conn, repo = repository()
    _insert(conn, rows)
    before = _answers(repo, asked)
    normalise_network_rules(conn)
    after = _answers(repo, asked)
    stored = {
        row["rule_id"]: row["pattern"]
        for row in conn.execute(
            "SELECT rule_id, pattern FROM permission_rules WHERE decision='allow'"
        )
    }
    for host in asked:
        if _STRICTNESS[after[host]] >= _STRICTNESS[before[host]]:
            continue
        assert after[host] == "allow" and before[host] != "deny", (
            rows,
            host,
            before,
            after,
        )
        newly = [
            stored[rule_id]
            for rule_id, _scope, _id, tool, text, _decision, _at in rows
            if tool == NET
            and rule_id in stored
            and not perms._target_matches(NET, "allow", host, text)
            and perms._target_matches(NET, "allow", host, stored[rule_id])
        ]
        assert any(not egress.names_no_part_of_a_name(text) for text in newly), (
            rows,
            host,
            newly,
        )


_MARK = "s3cret"


@st.composite
def _rows_with_secrets(draw) -> list[tuple]:
    """Rows whose texts hold a secret beside the host, or are a project's or
    a session's."""
    rows = []
    for index in range(draw(st.integers(1, 4))):
        scope, scope_id = draw(
            st.sampled_from(
                [
                    ("global", ""),
                    ("project", "proj-" + _MARK),
                    ("conversation", "sess-" + _MARK),
                ]
            )
        )
        kind, _host, typed, _requested = draw(hosts())
        written = f"[{typed}]" if kind == "ipv6" else typed
        if scope != "global" and kind == "dns":
            written = _MARK + "." + written
        at, slash, query, hash_ = (
            draw(st.sampled_from(pair))
            for pair in (
                ("@", "\uff20"),
                ("/", "\uff0f"),
                ("?", "\uff1f"),
                ("#", "\uff03"),
            )
        )
        user = draw(
            st.sampled_from(
                ["", f"u:{_MARK}{at}", f"{_MARK}{at}", f"u:p{at}x:{_MARK}{at}"]
            )
        )
        tail = draw(
            st.sampled_from(
                [
                    "",
                    f"{slash}{_MARK}",
                    f"{query}token={_MARK}",
                    f"{hash_}{_MARK}",
                    f"{slash}x{query}k={_MARK}{hash_}{_MARK}",
                ]
            )
        )
        scheme = draw(st.sampled_from(["", "https://", "HTTP://"]))
        port = draw(st.sampled_from(["", ":443", ":8080"]))
        text = f"{scheme}{user}{written}{port}{tail}"
        tool = draw(st.sampled_from([NET, NET, "request_*"]))
        decision = draw(st.sampled_from(["allow", "ask", "deny", "maybe"]))
        rows.append((f"r{index}", scope, scope_id, tool, text, decision, index))
    return rows


@given(_rows_with_secrets())
def test_migration_52_report_keeps_no_secret_and_no_scope_id(rows: list[tuple]) -> None:
    """Migration 52's report keeps a global rule's host and port alone, and
    of a project's or a session's rule neither its text nor the scope's id.

    Generalises: 7f91f1ba4, 67a157828, c8633d0f3, 3341f0ebc.
    """
    conn, _repo = repository()
    _insert(conn, rows)
    report = normalise_network_rules(conn)
    keep_network_rules_report(conn, report, now_ms=1)
    kept = " ".join(
        str(value) for (value,) in conn.execute("SELECT value FROM settings")
    )
    assert _MARK not in kept.lower(), (rows, kept)


# --------------------------------------------------------------------------- #
# properties: rules for a fetch
# --------------------------------------------------------------------------- #


@st.composite
def _fetch_urls(
    draw, kind: str, typed: str, ports: tuple[str, ...] = ("", ":443", ":80", ":8443")
) -> str:
    """A URL for the host ``typed``, as a person or a page writes one."""
    scheme = draw(st.sampled_from(["http", "https", "HTTPS", "Http"]))
    written = f"[{typed}]" if kind == "ipv6" else typed
    if kind == "dns":
        written = draw(st.sampled_from(["", "", "www.", "WWW."])) + written
        letters = [i for i, ch in enumerate(written) if ch.isascii() and ch.isalpha()]
        if letters and draw(st.booleans()):
            at = draw(st.sampled_from(letters))
            written = written[:at] + "%%%02X" % ord(written[at]) + written[at + 1 :]
        if draw(st.booleans()):
            written += "."
    port = draw(st.sampled_from(ports))
    tail = draw(st.sampled_from(["", "/", "/x/y", "?x", "#f", "/?q=1"]))
    return f"{scheme}://{written}{port}{tail}"


def _refused(url: str) -> bool:
    try:
        webtools.refuse_as_written(url)
    except Exception:  # noqa: BLE001 - every refusal: no request is made
        return True
    return False


def _fetch_answer(
    repo: PermissionRuleRepository, url: str, tool: str = "web_fetch"
) -> str:
    return repo.resolve(
        tool=tool,
        pattern_input=webtools.rule_target(url),
        also_asked=webtools.also_asked(url),
    )


@st.composite
def _denies_and_urls(draw) -> tuple[str, str]:
    kind, _host, typed, _requested = draw(hosts())
    return draw(presented(kind, typed, glob=False, ports=[""])), draw(
        _fetch_urls(kind, typed)
    )


@given(_denies_and_urls(), st.sampled_from(["web_fetch", "web_download"]))
def test_a_deny_for_a_fetch_answers_for_every_url_of_its_host(
    case: tuple[str, str], tool: str
) -> None:
    """A deny for a fetch, typed for a host the network card would keep it
    for, denies every URL of that host however it is written; and one
    stored from an earlier card's text for a URL still denies that URL.

    Generalises: 10126ad83, 28f716406.
    """
    deny, url = case
    if _refused(url):
        return
    old_target = re.sub(r"^https?://(www\.)?", "", url).split("/")[0]
    texts = [old_target]
    if perms.network_rule_refusal(deny, "deny") is None:
        texts.append(deny)
    for text in texts:
        _conn, repo = repository()
        repo.set_rule(scope="global", tool="*", pattern="*", decision="allow")
        repo.set_rule(scope="global", tool=tool, pattern=text, decision="deny")
        assert _fetch_answer(repo, url, tool) == "deny", (text, url)


@st.composite
def _remembered_and_other(draw) -> tuple[str, list[str]]:
    kind, host, typed, _requested = draw(hosts())
    if kind == "dns" and draw(st.integers(0, 3)) == 0:
        labels = typed.split(".")
        labels[draw(st.integers(0, len(labels) - 1))] = "*"
        typed = ".".join(labels)
    url = draw(_fetch_urls(kind, typed, ports=(":8443", ":8443", "", ":443")))
    others = [draw(_fetch_urls(kind, typed)) for _ in range(3)]
    for port in (":8443", ":443", ""):
        others += [
            f"http://{ch}{port}/" for ch in sorted(set(typed + host) - set(":.[]*"))[:8]
        ]
        others += [f"http://x.{host}{port}/", f"http://{host}{port}/"]
    return url, others


@given(_remembered_and_other())
def test_an_allow_remembered_from_a_fetch_card_answers_that_target_alone(
    case: tuple[str, list[str]],
) -> None:
    """An allow remembered from the card of a fetch answers a fetch whose
    target is the one it was remembered for, and no other.

    Generalises: fdfd0823e, eaec61b12.
    """
    url, others = case
    if _refused(url):
        return
    remembered = webtools.rule_target(url)
    _conn, repo = repository()
    repo.set_rule(
        scope="global", tool="web_fetch", pattern=remembered, decision="allow"
    )
    for other in others:
        if not _refused(other) and _fetch_answer(repo, other) == "allow":
            assert webtools.rule_target(other) == remembered, (url, other)


@given(
    st.lists(st.text(_LDH + "-", min_size=40, max_size=63), min_size=4, max_size=6).map(
        ".".join
    ),
    st.sampled_from(
        [(NET, "deny"), (NET, "ask"), ("web_fetch", "deny"), ("web_download", "ask")]
    ),
)
def test_an_overlong_host_is_never_kept_in_the_cache_of_spellings(
    host: str, rule: tuple[str, str]
) -> None:
    """A host longer than any name a request can carry is asked about as it
    is written: none of its spellings is kept in the cache.

    Generalises: 5a9373b46, 58f31457b.
    """
    assume(len(host) > egress.LONGEST_HOST_NAME)
    tool, decision = rule
    _conn, repo = repository()
    repo.set_rule(scope="global", tool=tool, pattern="*.example", decision=decision)
    egress.asked_readings.cache_clear()
    repo.resolve(tool=tool, pattern_input=host)
    assert egress.asked_readings.cache_info().currsize == 0, len(host)
