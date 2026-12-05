"""R8-REV-1: an IPv6 address is one host, however it is written.

An IPv6 address has many spellings: groups with or without their leading
zeros, ``::`` in place of any run of zero groups or none, the last 32 bits
in dotted form, upper or lower case, a zone id the address has no use for.
A resolver reads them all as one address and the client dials it. The
network rules read a request's host as the text that was typed, in lower
case, and matched a rule against that text. So with a rule that allows
every host and a rule that denies ``2606:4700:4700::1111``, a request for
``http://[2606:4700:4700:0::1111]/`` was allowed and went to the denied
address; a grant of one spelling did not answer another; and a rule typed
in one spelling was stored in it.

An IPv4-mapped address (``::ffff:1.1.1.1``) is dialled as the IPv4 address
inside it, and was a host of its own to the rules: a deny for ``1.1.1.1``
said nothing about ``http://[::ffff:1.1.1.1]/``.

Now a request, a rule and the kernel's egress proxy read an address in one
spelling: the compressed lower-case form of RFC 5952, and the IPv4 address
for a mapped one. A zone id stays only where it means something (a
link-local or multicast address). A rule stored earlier in another
spelling is read both ways by the gate (R7-REV-3): as a deny it still
denies, as an allow it answers nothing until it is saved again.

Offline: no address here is dialled. The proxy's resolver and connector are
the injected ones of ``test_h62_egress_ask``; the fetches at the end dial a
stand-in on loopback, and an address is resolved as a number only.
"""

from __future__ import annotations

import http.server
import ipaddress
import socket
import sys
import threading

import pytest

from openai4s import egress, webtools
from openai4s.security import egress_proxy
from tests import test_h62_egress_ask as _h62
from tests import test_r1_net_approval_scope as _scope
from tests import test_r1_net_grant_lifecycle as _lifecycle

daemon = _scope.daemon
world = _h62.world

TOOL = "request_network_access"
ONE = "2606:4700:4700::1111"

#: The spelling each address is read in, and ways of writing it that
#: ``ipaddress`` and a resolver read as the same address.
SPELLINGS = {
    ONE: [
        "2606:4700:4700::1111",
        "2606:4700:4700:0::1111",
        "2606:4700:4700::0:1111",
        "2606:4700:4700:0:0:0:0:1111",
        "2606:4700:4700:0000:0000:0000:0000:1111",
        "2606:4700:4700::0.0.17.17",
        "2606:4700:4700:0:0:0:0.0.17.17",
    ],
    "2001:db8:85a3::8a2e:370:7334": [
        "2001:db8:85a3::8a2e:370:7334",
        "2001:DB8:85A3::8A2E:370:7334",
        "2001:0db8:85a3:0000:0000:8a2e:0370:7334",
        "2001:db8:85a3:0:0:8a2e:370:7334",
        "2001:db8:85a3::8a2e:3.112.115.52",
    ],
    "::1": ["::1", "0:0:0:0:0:0:0:1", "0::1", "::0.0.0.1", "0000::0001"],
    # IPv4-mapped: the system dials the IPv4 address.
    "1.1.1.1": [
        "::ffff:1.1.1.1",
        "::FFFF:1.1.1.1",
        "::ffff:101:101",
        "::ffff:0101:0101",
        "0:0:0:0:0:ffff:1.1.1.1",
        "0:0:0:0:0:ffff:101:101",
    ],
    "127.0.0.1": ["::ffff:127.0.0.1", "::ffff:7f00:1", "0::ffff:7f00:0001"],
    # Not mapped: IPv4-compatible, NAT64 and 6to4 are IPv6 destinations.
    "::101:101": ["::1.1.1.1", "::101:101", "0:0:0:0:0:0:1.1.1.1"],
    "64:ff9b::101:101": ["64:ff9b::1.1.1.1", "64:FF9B:0:0:0:0:101:101"],
    "2002:101:101::": ["2002:101:101::", "2002:0101:0101:0:0:0:0:0"],
}

WRITTEN = [
    (read, written) for read, spellings in SPELLINGS.items() for written in spellings
]


@pytest.mark.parametrize("read, written", WRITTEN)
def test_a_request_reads_every_spelling_as_one_host(read, written):
    assert egress.domain_of(written) == read
    assert egress.domain_of(f"[{written}]") == read
    assert egress.domain_of(f"[{written}]:8443") == read
    assert egress.domain_of(f"https://[{written}]/x") == read
    assert egress.domain_of(f"http://[{written}]:8443/x?y=1") == read
    assert egress._checked_as(written) == read


@pytest.mark.parametrize("read, written", WRITTEN)
def test_a_rule_is_stored_under_that_one_spelling(read, written):
    for typed in (
        written,
        f"[{written}]",
        f"[{written}]:443",
        f"[{written}]:*",
        f"https://[{written}]/x",
        f"  [{written}]" + chr(0x3002),
    ):
        assert egress.rule_pattern(typed) == read, typed
        assert egress.deny_rule_pattern(typed) == read, typed
    assert egress.rule_pattern(read) == read
    assert egress.rule_names_host(read)
    assert not egress.rule_matches_nothing(read)


@pytest.mark.parametrize("read, written", WRITTEN)
def test_the_spelling_read_is_the_address_that_is_dialled(read, written):
    """The reading names the address a resolver hands the client."""
    typed = ipaddress.IPv6Address(written)
    dialled = typed.ipv4_mapped if typed.ipv4_mapped is not None else typed

    assert ipaddress.ip_address(read) == dialled


@pytest.mark.parametrize("read, written", WRITTEN)
def test_the_guard_and_the_rules_read_one_host_in_the_url(read, written):
    """The address check does not take a second spelling for a second host."""
    url = f"http://[{written}]:8443/x"

    assert egress.reads_as(url, webtools._dialled_host(url))


@pytest.mark.parametrize(
    "written, read",
    [
        # A zone id on an address that has no use for one is not part of it.
        ("2606:4700:4700::1111%lo0", ONE),
        ("2606:4700:4700:0::1111%lo0", ONE),
        ("::ffff:1.1.1.1%en0", "1.1.1.1"),
        ("::1%lo0", "::1"),
        # A link-local or multicast address is a host on one link.
        ("fe80::1%eth0", "fe80::1%eth0"),
        ("fe80:0:0:0:0:0:0:1%eth0", "fe80::1%eth0"),
        ("FE80:0::1%ETH0", "fe80::1%eth0"),
        ("ff02:0::1%eth0", "ff02::1%eth0"),
        ("fe80:0::1", "fe80::1"),
    ],
)
def test_a_zone_id_stays_only_where_it_names_a_link(written, read):
    url = "http://[%s]/x" % written.replace("%", "%25")

    assert egress.domain_of(written) == read
    assert egress.domain_of(url) == read
    assert egress.rule_pattern(written) == read
    assert egress.rule_pattern(f"[{written}]:443") == read
    assert egress.reads_as(url, webtools._dialled_host(url))


# -- every spelling of a sweep of addresses -----------------------------------

_SWEPT = [
    "2606:4700:4700::1111",
    "2001:db8:85a3::8a2e:370:7334",
    "::",
    "::1",
    "2001:db8::",
    "fe80::1",
    "ff02::1:ff00:1",
    "2001:0:0:1::1",
    "1:0:0:2:0:0:0:3",
    "1::2:0:0:3:0",
    "abcd:ef01:2345:6789:abcd:ef01:2345:6789",
    "::ffff:1.1.1.1",
    "::ffff:255.255.255.255",
    "::ffff:0.0.0.0",
    "64:ff9b::101:101",
    "2002:101:101::",
    "::1.1.1.1",
]


def _spellings(address: ipaddress.IPv6Address) -> list[str]:
    """Ways of writing ``address``: every place a ``::`` may stand, and more."""
    # From the number, not from ``exploded``: that writes a mapped address's
    # last 32 bits in dotted form (on each of 3.10.21 to 3.14.7), and a
    # spelling made by splitting it at its colons is then no address.
    number = int(address)
    groups = ["%04x" % ((number >> (16 * (7 - i))) & 0xFFFF) for i in range(8)]
    short = [group.lstrip("0") or "0" for group in groups]
    dotted = str(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    found = [
        ":".join(groups),
        ":".join(short),
        ":".join(groups[:6] + [dotted]),
        ":".join(short[:6] + [dotted]),
    ]
    for start in range(8):
        for end in range(start + 1, 9):
            if all(group == "0" for group in short[start:end]):
                found.append(":".join(short[:start]) + "::" + ":".join(short[end:]))
                if end <= 6:
                    found.append(
                        ":".join(short[:start])
                        + "::"
                        + ":".join(short[end:6] + [dotted])
                    )
    found += [text.upper() for text in found]
    return list(dict.fromkeys(found))


def test_every_spelling_in_a_sweep_reads_as_the_one():
    checked = 0
    for text in _SWEPT:
        address = ipaddress.IPv6Address(text)
        mapped = address.ipv4_mapped
        dialled = mapped if mapped is not None else address
        reads = set()
        for written in _spellings(address):
            assert ipaddress.IPv6Address(written) == address, written
            read = egress.domain_of(f"http://[{written}]/")
            reads.add(read)
            assert ipaddress.ip_address(read) == dialled, written
            assert egress.domain_of(written) == read, written
            assert egress.rule_pattern(written) == read, written
            assert egress.rule_pattern(f"[{written}]:443") == read, written
            assert egress.deny_rule_pattern(written) == read, written
            assert egress_proxy.normalize_host(f"[{written}]") == read, written
            checked += 1
        assert len(reads) == 1, (text, sorted(reads))
        (read,) = reads
        assert read == read.lower() and "%" not in read
        assert egress.rule_pattern(read) == read
        assert egress.domain_of(read) == read

    assert checked > 250


# -- the gate ----------------------------------------------------------------


def _rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=pattern, decision=decision
    )


def _saved_before(store, pattern: str, decision: str) -> None:
    """A row as a build before this one stored it: the spelling that was typed."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (f"perm_before_{decision}", "global", "", TOOL, pattern, decision, 1, 1),
        )
        store._conn.commit()


def _decides(store, url: str) -> str:
    return store.resolve_permission(
        root_frame_id=None,
        project_id=None,
        tool=TOOL,
        pattern_input=egress.domain_of(url),
    )


@pytest.mark.parametrize("typed", SPELLINGS[ONE])
def test_a_deny_for_an_address_covers_every_spelling_of_it(daemon, typed):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, f"[{typed}]", "deny")

    for written in SPELLINGS[ONE]:
        assert _decides(store, f"https://[{written}]/") == "deny", written
    assert _decides(store, "https://[2606:4700:4700::1001]/") == "allow"


@pytest.mark.parametrize("typed", ["1.1.1.1", "[::ffff:1.1.1.1]", "::ffff:101:101"])
def test_a_deny_for_an_ipv4_address_covers_its_mapped_form(daemon, typed):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _rule(store, typed, "deny")

    assert _decides(store, "http://1.1.1.1/") == "deny"
    for written in SPELLINGS["1.1.1.1"]:
        assert _decides(store, f"http://[{written}]/") == "deny", written
    assert _decides(store, "http://1.1.1.2/") == "allow"
    assert _decides(store, "http://[::ffff:1.1.1.2]/") == "allow"


@pytest.mark.parametrize("typed", SPELLINGS[ONE])
def test_an_allow_for_an_address_answers_every_spelling_of_it(daemon, typed):
    _config, store, _handler = daemon
    _rule(store, f"[{typed}]:443", "allow")

    for written in SPELLINGS[ONE]:
        assert _decides(store, f"https://[{written}]/") == "allow", written
    assert _decides(store, "https://[2606:4700:4700::1001]/") != "allow"


def test_a_deny_saved_in_another_spelling_still_denies(daemon):
    _config, store, _handler = daemon
    _rule(store, "*", "allow")
    _saved_before(store, "2606:4700:4700:0::1111", "deny")

    for written in SPELLINGS[ONE]:
        assert _decides(store, f"https://[{written}]/") == "deny", written


def test_an_allow_saved_in_another_spelling_answers_nothing_until_saved_again(
    daemon,
):
    """The careful side of R7-REV-3: an allow answers where both readings do."""
    _config, store, _handler = daemon
    _saved_before(store, "2606:4700:4700:0::1111", "allow")

    for written in SPELLINGS[ONE]:
        assert _decides(store, f"https://[{written}]/") != "allow", written
    assert egress.rule_matches_nothing("2606:4700:4700:0::1111")

    _rule(store, "2606:4700:4700:0::1111", "allow")
    assert _decides(store, f"https://[{ONE}]/") == "allow"


# -- the kernel's egress proxy ------------------------------------------------


@pytest.mark.parametrize("read, written", WRITTEN)
def test_the_proxy_reads_the_same_host(read, written):
    assert egress_proxy.normalize_host(f"[{written}]") == read
    assert egress_proxy.normalize_host(written) == read
    assert egress_proxy.parse_authority(f"[{written}]:443") == (read, 443)


def test_the_proxy_leaves_a_name_and_an_ipv4_address_as_they_were():
    assert egress_proxy.normalize_host("PyPI.ORG.") == "pypi.org"
    assert egress_proxy.normalize_host("93.184.216.34") == "93.184.216.34"
    assert egress_proxy.normalize_host("[not-an-address]") == "not-an-address"
    assert egress_proxy.normalize_host("") == ""


@pytest.mark.parametrize(
    "inside",
    ["a:b", "example.org:80", "2001:db8::1x", "1.2.3.4:80", "2001:db8::1:example.org"],
)
def test_brackets_that_hold_no_address_are_no_host_to_the_proxy(inside):
    """Only an address is read the way the rules read one. Text with a colon
    that is no address is left as it is, and is no host: read by the rules
    it would be the name before its first colon, a host nobody asked for."""
    assert egress.domain_of(inside) not in ("", inside)  # why it matters
    assert egress_proxy.normalize_host(f"[{inside}]") == inside
    assert not egress_proxy.valid_host(egress_proxy.normalize_host(inside))
    with pytest.raises(egress_proxy.ProxyRequestError):
        egress_proxy.parse_authority(f"[{inside}]:443")


@pytest.mark.parametrize("inside", ["::1:", ":", "::1::", "1:2:3:4:5:6:7:8:9"])
def test_colons_that_spell_no_address_are_no_host_to_the_proxy(inside):
    assert not egress_proxy.valid_host(egress_proxy.normalize_host(inside))
    with pytest.raises(egress_proxy.ProxyRequestError):
        egress_proxy.parse_authority(f"[{inside}]:443")


def test_a_grant_of_an_address_answers_the_proxy_in_every_spelling(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    egress.attach_settings_store(None)
    egress.reset_grants()
    try:
        egress.grant_domain(f"[{SPELLINGS[ONE][1]}]")
        egress.grant_domain("1.1.1.1")
        for written in SPELLINGS[ONE]:
            decision = egress_proxy.policy_decision(written, 443)
            assert (decision.allowed, decision.host) == (True, ONE), written
        for written in SPELLINGS["1.1.1.1"]:
            decision = egress_proxy.policy_decision(written, 443)
            assert (decision.allowed, decision.host) == (True, "1.1.1.1"), written
            dialled = egress_proxy.resolve_decision(decision, 443)
            assert dialled.addresses == ("1.1.1.1",), written
        other = egress_proxy.policy_decision("2606:4700:4700::1001", 443)
        assert other.code == "not_allowlisted"
    finally:
        egress.reset_grants()


def _connect(world, root: str, target: str) -> str:
    lease = world["lease_for"](_h62._Kernel(root, world["store"]))
    with _h62._open(lease, target) as sock:
        return _h62._status(sock)


def test_a_cell_reaches_an_allowed_address_at_its_one_spelling(world):
    """The scenario below is live: with no deny the connection is made."""
    _rule(world["store"], "*", "allow")
    world["attend"]("root-v6-open")

    status = _connect(world, "root-v6-open", "[2606:4700:4700:0::1111]:443")
    mapped = _connect(world, "root-v6-open", "[::ffff:1.1.1.1]:443")

    assert status.startswith("HTTP/1.1 200"), status
    assert mapped.startswith("HTTP/1.1 200"), mapped
    assert world["dialled"] == [(ONE, 443), ("1.1.1.1", 443)]


@pytest.mark.parametrize("written", SPELLINGS[ONE])
def test_a_cell_cannot_reach_a_denied_address_in_another_spelling(world, written):
    _rule(world["store"], "*", "allow")
    _rule(world["store"], ONE, "deny")
    world["attend"]("root-v6-denied")

    status = _connect(world, "root-v6-denied", f"[{written}]:443")

    assert status.startswith("HTTP/1.1 403 "), (written, status)
    assert world["dialled"] == []


@pytest.mark.parametrize("written", SPELLINGS["1.1.1.1"])
def test_a_cell_cannot_reach_a_denied_ipv4_address_as_a_mapped_one(world, written):
    _rule(world["store"], "*", "allow")
    _rule(world["store"], "1.1.1.1", "deny")
    world["attend"]("root-v6-mapped")

    status = _connect(world, "root-v6-mapped", f"[{written}]:443")

    assert status.startswith("HTTP/1.1 403 "), (written, status)
    assert world["dialled"] == []


# -- a web_fetch of an address with a zone id ---------------------------------
#
# The scene of the 1.0.x hotfix's tests of a fetch's deny: the Host, egress
# `off` so that a `web_fetch` rule is what allows or denies, a stand-in on
# loopback dialled for ``ONE``, and an address resolved as a number only.

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection


@pytest.fixture
def fetching(daemon, monkeypatch):
    config, store, _handler = daemon
    hits: list[str] = []
    dialled: list[tuple[str, int]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            hits.append(self.path)
            body = b"stand-in-body"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args):
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setitem(sys.modules, "requests", None)

    def resolve(host, port_, family=0, type_=0, proto=0, flags=0):
        # An address only: no name server is asked about anything here.
        return _REAL_GETADDRINFO(
            host, port_, family, type_, proto, flags | socket.AI_NUMERICHOST
        )

    def dial(address, *args, **kwargs):
        dialled.append((str(address[0]), address[1]))
        stood_in = ipaddress.ip_address(str(address[0]).split("%", 1)[0])
        if address[1] == port and stood_in == ipaddress.ip_address(ONE):
            return _REAL_CREATE_CONNECTION(("127.0.0.1", port), *args, **kwargs)
        raise ConnectionRefusedError("test: never dial off loopback")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    try:
        yield {"config": config, "store": store, "port": port, "hits": hits}, dialled
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def _fetch_rule(store, pattern: str, decision: str) -> str:
    return store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="web_fetch",
        pattern=pattern,
        decision=decision,
    )


def _fetch(scene, root: str, target: str) -> dict:
    """``web_fetch`` of ``http://<target>/x`` by the session ``root``."""
    disp = _lifecycle._dispatcher(scene["config"], root)
    return disp("web_fetch", [{"url": f"http://{target}/x", "format": "text"}])


def test_a_fetch_reaches_an_allowed_address_at_another_spelling(fetching):
    """The scene below is live: with no deny the request is made."""
    scene, dialled = fetching
    _fetch_rule(scene["store"], "*", "allow")

    answer = _fetch(scene, "root-v6-open", f"[2606:4700:4700:0::1111]:{scene['port']}")

    assert "error" not in answer, answer
    assert scene["hits"] == ["/x"]
    assert dialled == [(ONE, scene["port"])]


@pytest.mark.parametrize(
    "zone", ["1", "lo0", "en0", "eth0", "x!y", "x.y", "~", "x%21y"]
)
def test_a_fetch_cannot_reach_a_denied_address_written_with_a_zone_id(fetching, zone):
    """One platform's parser takes a zone id of any text on an address that
    has no use for one, and dials the address. The rules read the address
    without it, so a deny for the address answers for each."""
    scene, dialled = fetching
    _fetch_rule(scene["store"], "*", "allow")
    _fetch_rule(scene["store"], ONE, "deny")
    port = scene["port"]

    answer = _fetch(scene, "root-v6-zone", f"[{ONE}%25{zone}]:{port}")

    assert "error" in answer, answer
    assert scene["hits"] == []
    assert dialled == []


@pytest.mark.parametrize("address", [ONE, "::1", "fe80::1", "fd00::5"])
def test_a_zone_id_written_with_an_escape_names_no_host_to_request(fetching, address):
    """``[...%25x%21y]``: the rules read no host in it, so no rule is asked
    and the allowlist has nothing to refuse. Nor is there a host to dial: the
    URL is refused, whatever is allowed."""
    scene, dialled = fetching
    _fetch_rule(scene["store"], "*", "allow")
    port = scene["port"]
    url = f"http://[{address}%25x%21y]:{port}/x"

    answer = _fetch(scene, "root-v6-zone", f"[{address}%25x%21y]:{port}")

    assert egress.domain_of(url) == "" and webtools._dialled_host(url) == ""
    assert "error" in answer, answer
    assert scene["hits"] == []
    assert dialled == []
