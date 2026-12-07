"""Invariants of the egress guard and the kernel egress proxy, settled on
stated domains.

P is a proof by exhaustive enumeration of the real code over the whole stated
finite domain; S is a Hypothesis search, which proves nothing; C pins a
counterexample under a strict xfail. ``OPENAI4S_INV_DEPTH=<n>`` raises the
P bounds by ``n`` for a longer run than the gate's. Nothing here resolves a
name or opens a connection.

| id | class | domain |
|---|---|---|
| EGR-RULE-PATTERN-IDEMPOTENT | P | every text of length <= 4 over a 16-letter alphabet (69 905 texts), both decisions |
| EGR-RULE-PATTERN-IDEMPOTENT | S | Hypothesis: texts over host, URL, glob and full-width letters |
| EGR-GUARD-CLIENT-HOST | P | URL grammar: 3 schemes x 4 user parts x 25 hosts x 10 ports x 4 tails (12 000 URLs) |
| EGR-EMPTY-HOST | P | the same URLs, through the fetch guard |
| EGR-DENY-BEATS-GRANT | P | 4 kinds of grant x 2 granted names x 6 denies x 2 scopes x 4 hosts (384 answers) |
| EGR-PROXY-AUTHORITY | P | host grammar x 16 ports (18 272) and every text of length <= 4 over 14 letters (41 371) |
| EGR-PROXY-AUTHORITY | S | Hypothesis: authorities from host, bracket and port pieces |
| EGR-PROXY-PUBLIC-ADDR | P | the whole IPv4 space by elementary intervals; IPv6 block edges +-1; 4 embeddings of every non-public IPv4 interval end |
| EGR-SUFFIX-BOUNDARY | P | every catalog entry x every prefix of length <= 3 over `x . -` (40) |
| EGR-GRANT-SESSION-SCOPE | P | every sequence of 3 grant operations over 10 (1 000), x 3 frames x 2 hosts |
| EGR-SHARED-SUFFIX | P | every shared suffix (54) x 2 kinds of grant x the name and two names below it |
| EGR-NUMERIC-HOST | P | 1..4 parts over 15 numeric tokens, with and without a final dot (108 480 hosts) |
| EGR-IPV6-ONE-SPELLING | P | 14 addresses x every spelling (zero runs, leading zeros, case, dotted tail, brackets, zone) x 3 readers |
| EGR-LOOPBACK-NEVER-ASKED | P | loopback hosts (13) x 2 schemes x 2 ports x 2 tails, and bare |
| EGR-LOOPBACK-NEVER-ASKED | C | `127.1`, a loopback address in numbers |
"""

from __future__ import annotations

import http.client
import ipaddress
import itertools
import os
import re
import socket
import urllib.request

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s import egress, webtools
from openai4s.security import egress_proxy
from openai4s.storage.permissions import network_rule_text
from openai4s.store import Store

#: Added to every P bound for a longer run than the gate's.
DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0)

NET = "request_network_access"


@pytest.fixture(autouse=True)
def _clean_egress_state(monkeypatch):
    monkeypatch.delenv("OPENAI4S_ALLOW_FAKE_IP_DNS", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    yield
    egress.reset_grants()
    egress.attach_settings_store(None)


def _strings(alphabet, longest, shortest=0):
    for length in range(shortest, longest + 1):
        for letters in itertools.product(alphabet, repeat=length):
            yield "".join(letters)


# ---------------------------------------------------------------------------
# EGR-RULE-PATTERN-IDEMPOTENT
# ---------------------------------------------------------------------------

_RULE_LETTERS = (
    "a",
    "A",
    ".",
    "*",
    "?",
    "[",
    "]",
    ":",
    "/",
    "@",
    "%",
    "1",
    " ",
    "!",
    "ü",
    "。",
)


def test_egr_a_stored_rule_text_is_stored_the_same_again():
    """EGR-RULE-PATTERN-IDEMPOTENT, P: every text of length <= ``4 + DEPTH``
    over ``_RULE_LETTERS`` (a letter in both cases, the glob characters, a
    colon, a slash, ``@``, ``%``, a digit, a space, ``!``, an international
    letter, the ideographic full stop): 69 905 texts.

    ``rule_pattern`` and ``deny_rule_pattern`` are idempotent on each, so
    ``network_rule_text`` stores what it stored the same again, for an
    allow and for a deny.
    """

    for text in _strings(_RULE_LETTERS, 4 + DEPTH):
        for store in (egress.rule_pattern, egress.deny_rule_pattern):
            once = store(text)
            assert store(once) == once, (store.__name__, text, once)
        for decision in ("allow", "deny"):
            once = network_rule_text(text, decision)
            assert network_rule_text(once, decision) == once, (decision, text)


_RULE_PIECES = st.sampled_from(
    [
        "example",
        "Example",
        "ORG",
        ".",
        "。",
        "．",
        "*",
        "?",
        "[",
        "]",
        "[!a-z]",
        "[A-Z]",
        "!",
        ":",
        ":443",
        "/",
        "//",
        "https://",
        "@",
        "%2e",
        "%",
        "1",
        "::1",
        "[::1]",
        "2001:db8::1",
        "xn--",
        "bücher",
        "straße",
        "-",
        "_",
        "?q=1",
        "#f",
        "ｂ",
        "＊",
    ]
)


@given(st.lists(_RULE_PIECES, max_size=8).map("".join))
def test_egr_a_stored_rule_text_is_stored_the_same_again_search(text):
    """EGR-RULE-PATTERN-IDEMPOTENT, S (a search, not a proof): texts joined
    from host, URL, glob, address and full-width pieces. Both readings are
    idempotent."""

    for store in (egress.rule_pattern, egress.deny_rule_pattern):
        once = store(text)
        assert store(once) == once, (store.__name__, text, once)


# ---------------------------------------------------------------------------
# EGR-GUARD-CLIENT-HOST, EGR-EMPTY-HOST
# ---------------------------------------------------------------------------

_URL_SCHEMES = ("http", "https", "HTTP")
_URL_USERS = ("", "a@", "a:b@", "a%40b@")
_URL_HOSTS = (
    "example.org",
    "Example.ORG",
    "a-b.c",
    "example.org.",
    "a..b",
    ".a",
    "-a.b",
    "a_b.c",
    "127.0.0.1",
    "1.1.257",
    "16843009",
    "[::1]",
    "[2001:DB8::1]",
    "[::ffff:1.2.3.4]",
    "[fe80::1%25eth0]",
    "[v1.x]",
    "xn--bcher-kva.example",
    "ex%61mple.org",
    "a%2eb",
    "a%2Fb",
    "a%40b",
    "a%00b",
    "*.a",
    "a%2A",
    "",
)
_URL_PORTS = ("", ":", ":80", ":0", ":443", ":65535", ":65536", ":+1", ":%38", ":a")
_URL_TAILS = ("", "/", "/x?q=1#f", "?a@b")


def _client_host(url):
    """The host urllib's client connects to for ``url``: what it is asked."""

    authority = urllib.request.Request(url).host or ""
    return str(http.client.HTTPConnection(authority).host or "")


def _same_host(dialled, read):
    """Whether the client's host and the rules' host name one destination."""

    try:
        one = ipaddress.ip_address(dialled.partition("%")[0])
        other = ipaddress.ip_address(read.partition("%")[0])
    except ValueError:
        return dialled.lower().rstrip(".") == read
    if isinstance(one, ipaddress.IPv6Address) and one.ipv4_mapped is not None:
        one = one.ipv4_mapped
    return one == other


def test_egr_the_rules_read_the_host_the_client_dials():
    """EGR-GUARD-CLIENT-HOST and EGR-EMPTY-HOST, P on the URL grammar
    ``scheme://[user@]host[:port][tail]`` (12 000 URLs): the schemes, user
    parts, hosts (names, escapes, addresses in and out of brackets, numbers,
    a glob, an empty host), ports and tails above.

    For every URL the fetch guard lets out (``webtools.refuse_as_written``),
    the request it sends (``webtools.first_request``) is read by the rules
    as a host that is not empty, and urllib's client connects to that same
    host.
    """

    admitted = 0
    for scheme, user, host, port, tail in itertools.product(
        _URL_SCHEMES, _URL_USERS, _URL_HOSTS, _URL_PORTS, _URL_TAILS
    ):
        url = f"{scheme}://{user}{host}{port}{tail}"
        try:
            webtools.refuse_as_written(url)
        except (ValueError, webtools.SSRFBlocked):
            continue
        sent = webtools.first_request(url)
        read = egress.domain_of(sent)
        assert read, url
        assert _same_host(_client_host(sent), read), (url, read)
        admitted += 1
    assert admitted > 500


# ---------------------------------------------------------------------------
# EGR-DENY-BEATS-GRANT
# ---------------------------------------------------------------------------

_CHAIN_HOSTS = ("b.a.zz.test", "a.zz.test", "zz.test", "c.zz.test")
_GRANTED = ("zz.test", "a.zz.test")
_DENIES = (
    "zz.test",
    "a.zz.test",
    "b.a.zz.test",
    "*.zz.test",
    "*.a.zz.test",
    "c.zz.test",
)


def _grant(store, kind, name):
    if kind == "session":
        egress.grant_domain(name, origin={"root_frame_id": "r1", "frame_id": "r1"})
    elif kind == "process":
        egress.grant_domain(name)
    else:
        store.set_permission_rule(
            scope="global" if kind == "rule-global" else "conversation",
            scope_id="" if kind == "rule-global" else "r1",
            tool=NET,
            pattern=name,
            decision="allow",
        )


def test_egr_a_saved_deny_beats_every_grant_on_the_way_down(tmp_path):
    """EGR-DENY-BEATS-GRANT, P: every grant of ``_GRANTED`` made four ways
    (a runtime grant to the session, a process-wide one, a saved allow rule
    in the global scope and in the session's), x every deny of ``_DENIES``
    saved globally or for the session, x every host of ``_CHAIN_HOSTS``
    (names under ``.test``, which no catalog entry answers), through a real
    Store.

    With ``between`` the names from the host up to the granted one: where
    the grant reaches the host and the resolver denies none of ``between``
    (asked one by one), the host is in the allowlist for the session; where
    it denies any, the host is not; where the grant does not reach the
    host, the host is not.
    """

    store = Store(tmp_path / "inv.db")
    egress.attach_settings_store(store)
    answers = 0
    for kind, granted, deny, scope in itertools.product(
        ("session", "process", "rule-global", "rule-conversation"),
        _GRANTED,
        _DENIES,
        ("global", "conversation"),
    ):
        egress.reset_grants()
        for rule in store.get_permission_rules_for_tool(NET):
            store.delete_permission_rule(rule["rule_id"])
        store.set_permission_rule(
            scope=scope,
            scope_id="r1" if scope == "conversation" else "",
            tool=NET,
            pattern=deny,
            decision="deny",
        )
        _grant(store, kind, granted)
        for host in _CHAIN_HOSTS:
            reached = host == granted or host.endswith("." + granted)
            labels = host.split(".")
            between = [
                ".".join(labels[i:])
                for i in range(len(labels))
                if reached and len(labels) - i >= len(granted.split("."))
            ]
            denied = any(
                store.resolve_permission(
                    root_frame_id="r1",
                    project_id="default",
                    tool=NET,
                    pattern_input=name,
                )
                == "deny"
                for name in between
            )
            expected = reached and not denied
            assert egress.domain_in_allowlist(host, frame_id="r1") == expected, (
                kind,
                granted,
                deny,
                scope,
                host,
            )
            answers += 1
    assert answers == 384
    store.close()


# ---------------------------------------------------------------------------
# EGR-PROXY-AUTHORITY
# ---------------------------------------------------------------------------

_STRICT_NAME = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)*[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
)
_HOST_LETTERS = ("a", "A", "1", "0", ".", "-", "ü", " ", "_", ":")
_BRACKETED = (
    "::1",
    "::FFFF:1.2.3.4",
    "2001:db8::1",
    "2001:DB8:0:0:0:0:0:1",
    "fe80::1",
    "1.2.3.4",
    "a",
    "",
    "::1%eth0",
    "[::1]",
    "::1]",
    "x::1",
)
_PORTS = (
    "",
    "0",
    "1",
    "80",
    "080",
    "65535",
    "65536",
    "99999",
    "100000",
    "-1",
    "+1",
    " 1",
    "1 ",
    "١",
    "8_0",
    "0x50",
)


def _authorities():
    for host, port in itertools.product(_strings(_HOST_LETTERS, 3 + DEPTH), _PORTS):
        yield f"{host}:{port}"
    for host, port in itertools.product(
        ("1.2.3.4", "127.0.0.1", "01.2.3.4", "1.1.257", "0x7f.1", "16843009", "::1"),
        _PORTS,
    ):
        yield f"{host}:{port}"
    for inner, port in itertools.product(_BRACKETED, _PORTS):
        yield f"[{inner}]:{port}"
        yield f"[{inner}]{port}"
    yield from _strings(
        ("a", "A", "1", ".", ":", "[", "]", "%", "@", " ", "/", "-", "ü", "0"),
        4 + DEPTH,
    )


def _check_authority(text):
    try:
        host, port = egress_proxy.parse_authority(text)
    except egress_proxy.ProxyRequestError:
        return False
    assert isinstance(port, int) and 0 < port < 65536, (text, port)
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        assert _STRICT_NAME.fullmatch(host) and len(host) <= 253, (text, host)
        assert not all(label.isdigit() for label in host.split(".")), (text, host)
    else:
        assert str(address) == host, (text, host)
    # The host dialled is the host checked: each reader keeps it as it is.
    assert egress_proxy.normalize_host(host) == host, (text, host)
    assert egress.domain_of(host) == host, (text, host)
    return True


def test_egr_a_proxy_authority_is_a_strict_host_and_a_port():
    """EGR-PROXY-AUTHORITY, P: every authority of ``_authorities``: a host of
    length <= ``3 + DEPTH`` over ``_HOST_LETTERS`` (a letter in both cases,
    digits, a dot, a hyphen, an international letter, a space, an
    underscore, a colon), an address, or a bracketed text, each with every
    port of ``_PORTS`` (18 272); and every text of length <= ``4 + DEPTH``
    over 14 letters (41 371).

    ``parse_authority`` returns ``(host, port)`` only for a port in
    1..65535 and a host that is an IP address in its own spelling or a
    strict name (lower-case letters, digits and hyphens in labels of at most
    63, not numbers alone), which the proxy's and the rules' readers both
    leave as it is.
    """

    accepted = sum(_check_authority(text) for text in _authorities())
    assert accepted > 500


@given(
    st.tuples(
        st.sampled_from(["", "["]),
        st.text(alphabet="aAzZ09.-:_%@ü/ ", max_size=12),
        st.sampled_from(["", "]"]),
        st.sampled_from(["", ":"]),
        st.text(alphabet="0123456789+- ", max_size=6),
    ).map("".join)
)
def test_egr_a_proxy_authority_is_a_strict_host_and_a_port_search(text):
    """EGR-PROXY-AUTHORITY, S (a search, not a proof): authorities joined
    from a bracket, host text, a bracket, a colon and port text."""

    _check_authority(text)


# ---------------------------------------------------------------------------
# EGR-PROXY-PUBLIC-ADDR
# ---------------------------------------------------------------------------

#: IPv4 blocks no request may be dialled to (IANA special-purpose registry,
#: not globally reachable; multicast, reserved, broadcast; the Fake-IP range).
_NOT_PUBLIC_V4 = tuple(
    ipaddress.ip_network(block)
    for block in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",
        "127.0.0.0/8",
        "169.254.0.0/16",
        "172.16.0.0/12",
        "192.0.0.0/29",
        "192.0.0.170/31",
        "192.0.2.0/24",
        "192.168.0.0/16",
        "198.18.0.0/15",
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
    )
)
#: IPv6 blocks no request may be dialled to.
_NOT_PUBLIC_V6 = tuple(
    ipaddress.ip_network(block)
    for block in (
        "::/128",
        "::1/128",
        "64:ff9b:1::/48",
        "100::/64",
        "2001::/32",
        "2001:2::/48",
        "2001:10::/28",
        "2001:db8::/32",
        "fc00::/7",
        "fe80::/10",
        "fec0::/10",
        "ff00::/8",
    )
)
_PUBLIC_V4 = ("1.1.1.1", "8.8.8.8", "93.184.216.34")


def _networks_of(constants, version):
    """Every network the ``ipaddress`` classification of ``version`` reads."""

    found = []
    for value in vars(constants).values():
        values = value if isinstance(value, (list, tuple)) else [value]
        for item in values:
            if isinstance(item, (ipaddress.IPv4Network, ipaddress.IPv6Network)):
                found.append(item)
            elif isinstance(item, (ipaddress.IPv4Address, ipaddress.IPv6Address)):
                found.append(ipaddress.ip_network(item))
    return [network for network in found if network.version == version]


def _elementary_intervals_v4():
    """The IPv4 space cut at every edge of every network the answer reads.

    Inside one interval every such network holds all of it or none of it, so
    any answer made of those memberships is the same at each address of it.
    """

    networks = [
        *_networks_of(ipaddress._IPv4Constants, 4),
        *_NOT_PUBLIC_V4,
        egress_proxy._FAKE_IP_NETWORK,
    ]
    assert len(networks) > len(_NOT_PUBLIC_V4) + 5
    cuts = {0, 2**32}
    for network in networks:
        cuts.add(int(network.network_address))
        cuts.add(int(network.broadcast_address) + 1)
    edges = sorted(cuts)
    return list(zip(edges, [edge - 1 for edge in edges[1:]]))


def _embeddings(address):
    """The IPv6 addresses that carry the IPv4 ``address`` inside them."""

    value = int(address)
    return (
        ipaddress.IPv6Address((0xFFFF << 32) | value),  # mapped
        ipaddress.IPv6Address((0x0064FF9B << 96) | value),  # NAT64, well-known
        ipaddress.IPv6Address((0x2002 << 112) | (value << 80) | 1),  # 6to4
        ipaddress.IPv6Address(  # Teredo, whatever it carries
            (0x20010000 << 96) | (value << 64) | (0xFFFF << 32) | (value ^ 0xFFFFFFFF)
        ),
    )


def test_egr_no_address_that_is_not_public_is_dialled():
    """EGR-PROXY-PUBLIC-ADDR, P.

    IPv4, the whole space: it is cut at every edge of the blocks of
    ``_NOT_PUBLIC_V4`` and of every network ``ipaddress`` classifies by and
    the proxy reads (the Fake-IP range), and ``address_is_public`` is asked
    at both ends of every interval; within one, it gives one answer. Every
    interval inside a block of ``_NOT_PUBLIC_V4`` is refused at both ends.

    IPv6: the first and last address of each block of ``_NOT_PUBLIC_V6``
    and one past each end; inside, refused. Each end of every refused IPv4
    interval carried inside IPv6 (mapped, NAT64, 6to4, Teredo): refused.
    And ``_PUBLIC_V4`` and their NAT64 and mapped forms are dialled, so the
    answer is not refusal of everything.
    """

    public = egress_proxy.address_is_public
    refused_ends = []
    for first, last in _elementary_intervals_v4():
        ends = (ipaddress.IPv4Address(first), ipaddress.IPv4Address(last))
        assert public(str(ends[0])) == public(str(ends[1])), (
            str(ends[0]),
            str(ends[1]),
        )
        inside = any(ends[0] in block for block in _NOT_PUBLIC_V4)
        assert inside == any(ends[1] in block for block in _NOT_PUBLIC_V4)
        if inside:
            for end in ends:
                assert not public(str(end)), str(end)
                refused_ends.append(end)
    assert len(refused_ends) > 20
    for block in _NOT_PUBLIC_V6:
        first, last = int(block.network_address), int(block.broadcast_address)
        for value in (first - 1, first, last, last + 1):
            if not 0 <= value < 2**128:
                continue
            address = ipaddress.IPv6Address(value)
            if any(address in other for other in _NOT_PUBLIC_V6):
                assert not public(str(address)), str(address)
    for end in refused_ends:
        for carried in _embeddings(end):
            assert not public(str(carried)), (str(end), str(carried))
    for text in _PUBLIC_V4:
        address = ipaddress.IPv4Address(text)
        assert public(text)
        assert public(str(_embeddings(address)[0]))
        assert public(str(_embeddings(address)[1]))


# ---------------------------------------------------------------------------
# EGR-SUFFIX-BOUNDARY
# ---------------------------------------------------------------------------


def test_egr_the_catalog_answers_a_name_and_the_names_below_it_only():
    """EGR-SUFFIX-BOUNDARY, P: every catalog entry e of the categories that
    are on x every prefix p of length <= ``3 + DEPTH`` over ``x``, ``.``
    and ``-``, the host ``p + e``.

    With no grant and no rule, the host is in the allowlist exactly when
    its labels end with the labels of an entry (one that extends to the
    names below it), or it is an exact entry.
    """

    exact = egress.exact_builtin_domains()
    entries = sorted(egress.builtin_domains())
    assert len(entries) > 20
    suffixed = [entry.split(".") for entry in entries if entry not in exact]
    for entry, prefix in itertools.product(
        entries, _strings(("x", ".", "-"), 3 + DEPTH)
    ):
        host = egress.domain_of(prefix + entry)
        labels = host.split(".")
        expected = host in exact or any(
            labels[-len(other) :] == other and len(labels) >= len(other)
            for other in suffixed
        )
        assert egress.domain_in_allowlist(host, frame_id="") == expected, (
            prefix,
            entry,
        )


# ---------------------------------------------------------------------------
# EGR-GRANT-SESSION-SCOPE
# ---------------------------------------------------------------------------

_SESSION_OPS = (
    ("grant", "a.zz.test", None),
    ("grant", "a.zz.test", "r1"),
    ("grant", "a.zz.test", "r2"),
    ("grant", "b.a.zz.test", None),
    ("grant", "b.a.zz.test", "r1"),
    ("grant", "b.a.zz.test", "r2"),
    ("revoke", "a.zz.test", None),
    ("revoke_session", "a.zz.test", "r1"),
    ("revoke_session", "b.a.zz.test", "r2"),
    ("forget", None, "r1"),
)


def _replay(ops):
    egress.reset_grants()
    for kind, host, root in ops:
        if kind == "grant":
            origin = {"root_frame_id": root, "frame_id": root} if root else None
            egress.grant_domain(host, origin=origin)
        elif kind == "revoke":
            egress.revoke_domain(host)
        elif kind == "revoke_session":
            egress.revoke_session_grant(root, host)
        else:
            egress.forget_session(root)


def test_egr_a_session_grant_answers_its_own_session_only():
    """EGR-GRANT-SESSION-SCOPE, P: every sequence of ``3 + DEPTH`` grant
    operations over ``_SESSION_OPS`` (grants to the process, to r1 and to
    r2, a revocation everywhere, a revocation in one session, forgetting a
    session), asked for frames r1, r2 and none, about two hosts.

    Non-interference: a frame's answers after the sequence are its answers
    after the same sequence with every operation that names another
    session left out.
    """

    for ops in itertools.product(_SESSION_OPS, repeat=3 + DEPTH):
        _replay(ops)
        full = {
            (frame, host): egress.domain_in_allowlist(host, frame_id=frame)
            for frame in ("r1", "r2", "")
            for host in ("a.zz.test", "b.a.zz.test")
        }
        for frame in ("r1", "r2", ""):
            _replay([op for op in ops if op[2] in (None, frame) or op[0] == "revoke"])
            for host in ("a.zz.test", "b.a.zz.test"):
                assert (
                    egress.domain_in_allowlist(host, frame_id=frame)
                    == full[(frame, host)]
                ), (ops, frame, host)


# ---------------------------------------------------------------------------
# EGR-SHARED-SUFFIX
# ---------------------------------------------------------------------------


def test_egr_a_shared_suffix_is_granted_for_itself_alone(tmp_path):
    """EGR-SHARED-SUFFIX, P: every name of ``SHARED_SUFFIXES``, granted at
    runtime to every caller and saved as an allow rule for a session: the
    name is in the allowlist, a name one label below it and one two labels
    below it are not (none is a catalog host).
    """

    store = Store(tmp_path / "inv.db")
    egress.attach_settings_store(store)
    for suffix in sorted(egress.SHARED_SUFFIXES):
        below = (f"x.{suffix}", f"y.x.{suffix}")
        assert not any(
            egress.domain_in_allowlist(name, frame_id="r1") for name in below
        )
        for kind in ("process", "rule-conversation"):
            egress.reset_grants()
            for rule in store.get_permission_rules_for_tool(NET):
                store.delete_permission_rule(rule["rule_id"])
            _grant(store, kind, suffix)
            assert egress.domain_in_allowlist(suffix, frame_id="r1"), (kind, suffix)
            for name in below:
                assert not egress.domain_in_allowlist(name, frame_id="r1"), (kind, name)
    store.close()


# ---------------------------------------------------------------------------
# EGR-NUMERIC-HOST
# ---------------------------------------------------------------------------

_NUMERIC_TOKENS = (
    "",
    "0",
    "1",
    "01",
    "08",
    "010",
    "0x",
    "0x1",
    "0xff",
    "0X1f",
    "0x100",
    "255",
    "256",
    "4294967295",
    "4294967296",
)


def test_egr_numbers_a_resolver_reads_as_an_address_are_dotted_or_refused():
    """EGR-NUMERIC-HOST, P: every host of 1 to ``4 + DEPTH`` parts over
    ``_NUMERIC_TOKENS`` (decimal, octal, hex in both cases, out of range,
    empty), with and without a final dot: 108 480 hosts.

    Where this platform's ``inet_aton`` reads a host as an IPv4 address,
    either ``numbers_for_an_address`` refuses it, or it is that address in
    dotted form (``a.b.c.d``, a final dot aside). And no address in dotted
    form is refused.
    """

    for parts in range(1, 5 + DEPTH):
        for tokens in itertools.product(_NUMERIC_TOKENS, repeat=parts):
            for host in (".".join(tokens), ".".join(tokens) + "."):
                try:
                    dotted = ipaddress.IPv4Address(host.rstrip(".")).packed
                except ValueError:
                    dotted = None
                refused = egress.numbers_for_an_address(host)
                if dotted is not None:
                    assert not refused, host
                try:
                    read = socket.inet_aton(host)
                except OSError:
                    continue
                assert refused or read == dotted, host


# ---------------------------------------------------------------------------
# EGR-IPV6-ONE-SPELLING
# ---------------------------------------------------------------------------

_V6_ADDRESSES = (
    "::",
    "::1",
    "2001:db8::1",
    "2001:db8:0:0:1:0:0:1",
    "2606:4700:4700::1111",
    "1:2:3:4:5:6:7:8",
    "1::8",
    "1:0:0:4:0:0:0:8",
    "fe80::1",
    "ff02::1",
    "::ffff:1.1.1.1",
    "::ffff:127.0.0.1",
    "64:ff9b::808:808",
    "2002:c000:204::1",
)


def _spellings(address):
    """Every spelling of ``address``: each run of zero groups written as
    ``::`` or not, each group with and without leading zeros, in either
    case, the last 32 bits dotted or not."""

    groups = [(int(address) >> (16 * (7 - i))) & 0xFFFF for i in range(8)]
    runs = [(None, None)]
    for start in range(8):
        for end in range(start + 1, 9):
            if all(group == 0 for group in groups[start:end]):
                runs.append((start, end))
    out = set()
    for (start, end), padded, dotted in itertools.product(
        runs, (False, True), (False, True)
    ):
        written = [f"{g:04x}" if padded else f"{g:x}" for g in groups]
        if dotted:
            if end is not None and end > 6:
                continue  # the dotted tail carries the last two groups
            tail = ".".join(str(b) for b in address.packed[12:])
            written = [*written[:6], tail]
        if start is None:
            text = ":".join(written)
        else:
            text = ":".join(written[:start]) + "::" + ":".join(written[end:])
        out.add(text)
        out.add(text.upper())
    return sorted(out)


def test_egr_every_spelling_of_an_ipv6_address_reads_as_one_host():
    """EGR-IPV6-ONE-SPELLING, P: every spelling (``_spellings``) of each
    address of ``_V6_ADDRESSES``, bare and in brackets, with a port, and
    with a zone id.

    The rules' reader (``egress._norm``, ``domain_of`` of a URL), the
    proxy's (``egress_proxy.normalize_host``) and a rule's stored text
    (``rule_pattern``) all give one string: the compressed form, the IPv4
    address for a mapped one, and the zone kept only on a link-local or a
    multicast address.
    """

    for text in _V6_ADDRESSES:
        address = ipaddress.IPv6Address(text)
        canonical = str(address.ipv4_mapped or address)
        zone_kept = address.is_link_local or address.is_multicast
        for spelled in _spellings(address):
            assert ipaddress.IPv6Address(spelled) == address, spelled
            for zone in ("", "%eth0"):
                expected = canonical + (zone if zone_kept else "")
                readings = {
                    "_norm": egress._norm(spelled + zone),
                    "_norm[]": egress._norm(f"[{spelled}{zone}]"),
                    "_norm[]:443": egress._norm(f"[{spelled}{zone}]:443"),
                    "normalize_host": egress_proxy.normalize_host(spelled + zone),
                    "normalize_host[]": egress_proxy.normalize_host(
                        f"[{spelled}{zone}]"
                    ),
                    "domain_of": egress.domain_of(
                        f"http://[{spelled}{zone.replace('%', '%25')}]:8080/x"
                    ),
                }
                if not zone:
                    readings["rule_pattern"] = egress.rule_pattern(spelled)
                    readings["rule_pattern[]:443"] = egress.rule_pattern(
                        f"[{spelled}]:443"
                    )
                assert set(readings.values()) == {expected}, (spelled, zone, readings)


# ---------------------------------------------------------------------------
# EGR-LOOPBACK-NEVER-ASKED
# ---------------------------------------------------------------------------

_LOOPBACK_HOSTS = (
    "127.0.0.0",
    "127.0.0.1",
    "127.1.2.3",
    "127.255.255.255",
    "[::1]",
    "[0:0:0:0:0:0:0:1]",
    "[::0001]",
    "[::ffff:127.0.0.1]",
    "localhost",
    "LOCALHOST",
    "localhost.",
    "a.localhost",
    "A.B.LOCALHOST",
)


def test_egr_a_loopback_destination_is_never_asked_about(monkeypatch):
    """EGR-LOOPBACK-NEVER-ASKED, P: every host of ``_LOOPBACK_HOSTS`` (the
    edges of 127.0.0.0/8 and an address inside, ``::1`` in three spellings
    and mapped, ``localhost`` and names below it in either case), bare and
    in URLs with each scheme, port and tail, in ``ask`` mode: ``ask_host``
    asks nothing, and the kernel egress proxy holds none of them for a card
    (``_never_asked`` of the host as the proxy reads it). That the proxy
    holds no other address that is not public for one rests on
    EGR-PROXY-PUBLIC-ADDR: for an address, ``_never_asked`` is ``not
    address_is_public``.
    """

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    assert egress.ask_host("https://zz.test/") == "zz.test"
    assert not egress_proxy._never_asked("zz.test")
    for host in _LOOPBACK_HOSTS:
        assert egress_proxy._never_asked(egress_proxy.normalize_host(host)), host
        assert egress.ask_host(host) is None, host
        for scheme, port, tail in itertools.product(
            ("http", "https"), ("", ":8760"), ("", "/x?q=1")
        ):
            url = f"{scheme}://{host}{port}{tail}"
            assert egress.ask_host(url) is None, url


@pytest.mark.xfail(
    strict=True,
    reason=(
        "EGR-LOOPBACK-NEVER-ASKED counterexample: ask_host asks about "
        "'127.1', which a resolver dials as 127.0.0.1; the fetch refuses the "
        "host as written before any card is raised (refuse_as_written)"
    ),
)
def test_egr_a_loopback_address_in_numbers_is_never_asked_about(monkeypatch):
    """EGR-LOOPBACK-NEVER-ASKED, C: pinned ``http://127.1/``."""

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    assert egress.ask_host("http://127.1/") is None
