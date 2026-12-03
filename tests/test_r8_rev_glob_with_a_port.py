"""R8-REV-2: a glob typed with a port is the glob, as a name typed with one is the name.

``example.org:443`` typed for a network rule is stored as ``example.org``
(R3-NET-6): a rule is matched against a host, and a host has no port. A
glob typed the same way was kept whole. ``*.blocked.example:443`` and
``blocked.example:*`` then asked for a colon after a name, and no request's
host has one there: as a deny each denied nothing, and as an allow each was
listed on Settings -> Network as a rule in effect and opened nothing.

A colon stands in a request's host only inside an IPv6 address, where
everything before the last colon is a hex digit or a colon. So:

* a glob typed with a port after text that no address holds (a dot, a
  letter past ``f``, a hyphen) is stored without the port;
* a glob that may be an address's (``2001:*``, ``*:443``, ``fe80*:1``) is
  kept as typed: read as a port, ``*:443`` would be stored as ``*``;
* a glob kept from an earlier build that asks for a colon after such text
  matches no request, and the list leaves it out. The gate reads it both
  ways (R7-REV-3), so as a deny it now denies.

Offline: nothing here is fetched.
"""

from __future__ import annotations

import itertools
import random

import pytest

from openai4s import egress
from openai4s.storage.permissions import perm_match
from tests import test_r1_net_approval_scope as _scope
from tests import test_r6_rev_network_rule_reading as _r6

daemon = _scope.daemon

TOOL = "request_network_access"


def fullwidth(text: str) -> str:
    return "".join(chr(ord(ch) + 0xFEE0) if "!" <= ch <= "~" else ch for ch in text)


WITH_A_PORT = [
    ("*.blocked.example:443", "*.blocked.example"),
    ("*.blocked.example:*", "*.blocked.example"),
    ("*.blocked.example:", "*.blocked.example"),
    ("*.Blocked.Example:8443", "*.blocked.example"),
    ("blocked.example:*", "blocked.example"),
    ("Blocked.Example:*", "blocked.example"),
    ("10.0.0.*:8080", "10.0.0.*"),
    ("api-?.example.org:443", "api-?.example.org"),
    ("*-cdn.example.org:65535", "*-cdn.example.org"),
    ("*.blocked.example:443" + chr(0x3002), "*.blocked.example"),
    ("*.blocked.example" + chr(0x3002) + ":443", "*.blocked.example"),
    (fullwidth("*.blocked.example:443"), "*.blocked.example"),
    ("  *.blocked.example:443  ", "*.blocked.example"),
]

#: A glob that an IPv6 address may match: kept as it was typed.
AN_ADDRESS_S = [
    "*:443",
    "*:*",
    "?:443",
    "2001:*",
    "2001:db8::*",
    "2001:db8:*:1",
    "fe80*:1",
    "a*:443",
    "*f:443",
    "[0-9a-f]*:443",
]

#: A name's glob with something after it that is no port, a second colon, a
#: space before the colon, or a colon in a character class: kept as typed
#: too. It matched no host as typed, and the list says so.
NO_PORT = [
    "*.example.org:44x",
    "*.example.org:99999",
    "*.example.org:443/x",
    "*.example.org:4?3",
    "*.example.org:[0-9]*",
    "*.example.org:443:443",
    "*.a:b:443",
    "*.example.org :443",
    "*.example.org[:]443",
    "*.example.org:*.",
]

KEPT = AN_ADDRESS_S + NO_PORT


@pytest.mark.parametrize("typed, stored", WITH_A_PORT)
def test_a_glob_is_stored_without_its_port(typed, stored):
    assert egress.rule_pattern(typed) == stored
    assert egress.deny_rule_pattern(typed) == stored
    assert egress.rule_pattern(stored) == stored
    assert not egress.rule_matches_nothing(stored)


@pytest.mark.parametrize("typed", KEPT)
def test_a_glob_an_address_may_match_is_kept_as_typed(typed):
    assert egress.rule_pattern(typed) == typed
    assert egress.deny_rule_pattern(typed) == typed


def test_a_port_never_turns_a_glob_into_every_host():
    """Read as a port, ``*:443`` would be stored as ``*``: a rule for every host."""
    stars = ["*", "**", "?", "*?", "?*"]
    between = ["", " ", "\t", chr(0x3000), chr(0x200B), ".", chr(0x3002)]
    for star, gap, port in itertools.product(stars, between, ["443", "*", ""]):
        for typed in (f"{star}{gap}:{port}", fullwidth(f"{star}{gap}:{port}")):
            stored = egress.rule_pattern(typed)
            assert stored != "*", ascii(typed)
            assert egress.deny_rule_pattern(typed) != "*", ascii(typed)
            # And it opens no name: nothing a host is written with stands
            # in it but a dot after a wildcard, which no host ends with.
            assert not perm_match("example.org", stored), ascii(typed)


@pytest.mark.parametrize(
    "typed, matches",
    [
        ("*:443", "2001:db8::443"),
        ("2001:*", "2001:db8::1"),
        ("fe80*:1", "fe80::1"),
        ("a*:443", "a::443"),
        ("*f:443", "2001:db8::f:443"),
        ("*:*", "::1"),
    ],
)
def test_a_kept_glob_does_match_an_address(typed, matches):
    """Why these are kept: each has a host a request can name that it matches."""
    assert egress.domain_of(f"https://[{matches}]/") == matches
    assert perm_match(matches, egress.rule_pattern(typed))
    assert not egress.rule_matches_nothing(typed)


@pytest.mark.parametrize(
    "stored",
    [
        "*.blocked.example:443",
        "*.blocked.example:*",
        "blocked.example:*",
        "10.0.0.*:8080",
        "*-cdn.example.org:443",
        "g*:443",
        "*%eth0:443",
        "*_:1",
        # Judged by what stands before the last colon, not the first.
        "2001:*.example:443",
        "fe80:x*:1",
        "2001:db8:*g:1",
        *NO_PORT,
    ],
)
def test_a_glob_asking_for_a_colon_after_a_name_matches_nothing(stored):
    assert egress.rule_matches_nothing(stored)


@pytest.mark.parametrize(
    "stored", AN_ADDRESS_S + ["fe80::*%eth0", "*%eth0", "*[.:]*:1"]
)
def test_a_glob_an_address_may_match_is_taken_to_match_something(stored):
    assert not egress.rule_matches_nothing(stored)


@pytest.mark.parametrize(
    "typed, stored",
    [("FE80*:1", "fe80*:1"), ("2001:DB8::*", "2001:db8::*"), ("A*:443", "a*:443")],
)
def test_an_addresss_glob_typed_in_capitals_is_an_addresss_still(typed, stored):
    """``F`` is the hex digit ``f`` is: the last group is no port to drop."""
    assert egress.rule_pattern(typed) == stored
    assert egress.rule_pattern(fullwidth(typed)) == stored


def test_a_class_before_the_port_is_kept_and_the_port_dropped():
    assert egress.rule_pattern("[a-c].blocked.example:443") == "[a-c].blocked.example"
    assert egress.rule_pattern("*.[a-c]x.example:*") == "*.[a-c]x.example"
    # A colon in a class is no colon of the name: the last one starts the port.
    assert egress.rule_pattern("*.[a:b]x.example:443") == "*.[a:b]x.example"
    # A class may hold what an address does, so what else stands there decides.
    assert egress.rule_pattern("[0-9a-f]*.example:443") == "[0-9a-f]*.example"
    assert egress.rule_pattern("[0-9a-f]*:443") == "[0-9a-f]*:443"


# ------------------------------------------------------------- the sweeps ----

#: Hosts with a colon in them, as a request names them: addresses in their
#: one spelling (R8-REV-1), two of them with a zone id.
ADDRESSES = [
    "2001:db8::1",
    "2606:4700:4700::1111",
    "2001:db8:85a3::8a2e:370:7334",
    "fd00::abcd:ef01",
    "64:ff9b::102:304",
    "a::443",
    "2001:db8::f:443",
    "::1",
    "fe80::1%eth0",
    "ff02::1%en0.100",
]


def _a_glob_over(rng: random.Random, host: str) -> str:
    """``host`` with wildcards written over parts of it: a glob it matches."""
    chars = list(host)
    for _ in range(rng.randint(1, 3)):
        i = rng.randrange(len(chars) + 1)
        if rng.random() < 0.3 and i < len(chars) and chars[i] != "*":
            chars[i] = "?"  # over one character of the host, or over a "?"
        else:
            chars[i : i + rng.randint(0, 7)] = ["*"]
    return "".join(chars)


def test_sweep_a_glob_that_matches_an_address_is_kept_and_still_matches_it():
    """The other side of dropping a port: no glob an address answers to loses
    its last group as one, and none is said to match nothing."""
    rng = random.Random(20261210)
    seen = set()
    for host in ADDRESSES:
        assert egress.domain_of(f"[{host}]") == host
        for _ in range(400):
            glob = _a_glob_over(rng, host)
            assert perm_match(host, glob), (host, glob)
            seen.add(glob)
            for stored in (egress.rule_pattern(glob), egress.deny_rule_pattern(glob)):
                assert perm_match(host, stored), (host, glob, stored)
                assert not egress.rule_matches_nothing(stored), (host, glob, stored)
            assert not egress.rule_matches_nothing(glob), (host, glob)

    with_a_colon = [glob for glob in seen if ":" in glob]
    ending_as_a_port = [
        glob for glob in with_a_colon if egress._is_port(":" + glob.rpartition(":")[2])
    ]
    # Measured: 2364 globs with a colon, 765 of them ending as a port would.
    assert len(with_a_colon) > 1600 and len(ending_as_a_port) > 500, (
        len(with_a_colon),
        len(ending_as_a_port),
    )


def _shape(glob: str) -> tuple[str, list[tuple[str, str]]]:
    """What a glob asks for: its literal text without the dots around it,
    and its wildcards and classes in order."""
    tokens = egress._glob_tokens(glob)
    literal = "".join(value for kind, value in tokens if kind == "literal")
    return literal.strip("."), [token for token in tokens if token[0] != "literal"]


def test_sweep_a_glob_stored_without_its_port_matched_no_host_with_it():
    """Only what answered nothing is changed: with its port, as an earlier
    build stored it, the glob matched no host a request names. And what is
    stored is what stood before the port: nothing more is dropped from it."""
    rng = random.Random(20261211)
    pieces = [
        "*", "?", ".", ":", "-", "_", "%", " ", "a", "f", "x", "z", "0", "1",
        "example", "2001", "db8", "::", "[a-c]", "[:]", "[*]",
    ]  # fmt: skip
    ports = ["443", "*", "", "0", "65535", "65536", "44x", "4?3", "*.", "443."]
    dropped = filled = kept = 0
    for _ in range(20000):
        typed = _r6._draw(rng, pieces, most=5) + ":" + rng.choice(ports)
        typed = typed.strip()
        if typed[0] == "[" or egress.rule_names_host(typed):
            continue
        stored = egress.rule_pattern(typed)
        before = egress._glob_pattern(typed)  # how an earlier build stored it
        assert egress.rule_pattern(stored) == stored, (typed, stored)
        assert stored != "*" or typed.strip("*") == "", typed
        if stored == before:
            kept += 1
            continue
        dropped += 1
        assert _shape(stored) == _shape(before.rpartition(":")[0]), (typed, stored)
        assert egress.rule_matches_nothing(before), (typed, stored)
        assert ("literal", ":") not in egress._glob_tokens(stored), (typed, stored)
        for _try in range(6):
            host = _r6._fill(rng, before)
            if perm_match(host, before):
                filled += 1
                assert not _r6._a_rule_can_name(host), (typed, host)

    # Measured: 2206 stored without a port, 13236 texts their earlier form
    # matched, 8185 kept as typed.
    assert dropped > 1500 and filled > 9000 and kept > 5500, (dropped, filled, kept)


# -- the gate ----------------------------------------------------------------


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as a build before this one stored it: the glob with its port."""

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


@pytest.mark.parametrize(
    "typed, denied, open_",
    [
        ("*.blocked.example:443", "a.blocked.example", "a.other.example"),
        ("*.blocked.example:*", "a.b.blocked.example", "blocked.example.org"),
        ("blocked.example:*", "blocked.example", "other.example"),
        ("10.0.0.*:8080", "10.0.0.7", "10.0.1.7"),
    ],
)
def test_a_deny_typed_with_a_port_denies(daemon, typed, denied, open_):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _decides(store, denied) == "deny"
    assert _decides(store, open_) == "allow"


def test_an_allow_typed_with_a_port_answers(daemon):
    _config, store, _handler = daemon
    _rule(store, "*.listed.example:443", "allow")

    assert _decides(store, "a.listed.example") == "allow"
    assert _decides(store, "a.other.example") != "allow"


def test_a_deny_saved_with_its_port_denies_now(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _saved_before(store, "*.blocked.example:443", "deny")

    assert _decides(store, "a.blocked.example") == "deny"
    assert _decides(store, "a.other.example") == "allow"


def test_an_allow_saved_with_its_port_answers_nothing_and_is_not_listed(daemon):
    _config, store, _handler = daemon
    _saved_before(store, "*.listed.example:443", "allow")

    assert _decides(store, "a.listed.example") != "allow"
    assert egress.rule_matches_nothing("*.listed.example:443")

    _rule(store, "*.listed.example:443", "allow")
    assert _decides(store, "a.listed.example") == "allow"


def test_a_deny_typed_with_a_class_and_a_port_is_stored_without_it_and_denies(daemon):
    """R7-REV-6 keeps a deny's class as typed, and R9-REV-6 not its port."""
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "[a-c].blocked.example:443", "deny")
    stored = {row["pattern"] for row in store.get_permission_rules(scope="global")}

    assert stored == {"*", "[a-c].blocked.example"}
    assert _decides(store, "b.blocked.example") == "deny"
    assert _decides(store, "d.blocked.example") == "allow"


def test_a_deny_for_an_addresss_glob_still_denies_the_address(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, "2001:db8::*", "deny")
    _rule(store, "*:443", "deny")

    assert _decides(store, "2001:db8::1") == "deny"
    assert _decides(store, "2606:4700:4700::443") == "deny"
    assert _decides(store, "2606:4700:4700::1111") == "allow"
    assert _decides(store, "example.org") == "allow"
