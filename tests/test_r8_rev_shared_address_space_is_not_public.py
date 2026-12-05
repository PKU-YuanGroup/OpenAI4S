"""R8-REV-5: the Host's fetch guards refuse every address the kernel's proxy refuses.

Three places decide whether an address may be dialled for a URL somebody
else chose. The kernel's egress proxy asks ``address.is_global``. The Host's
web tools (``web_fetch``, each redirect hop of it, the endpoint probe) and
``openai4s share import`` each asked six flags of their own: private,
loopback, link-local, reserved, multicast, unspecified.

``ipaddress`` sets none of the six for 100.64.0.0/10, the shared address
space of RFC 6598. It is not the public internet: it is what a carrier-grade
NAT hands out, where one large cloud keeps its metadata service
(100.100.100.200) and where the peers of a mesh VPN live. So a URL that
named such an address, resolved to one or redirected to one was fetched by
the Host and its body given to the model, while the same request from a
cell was refused by the proxy.

Now both Host guards also ask the proxy's question, so neither can be laxer
than it, and a range the proxy learns to refuse is refused by all three.

Offline: no name here is looked up and no address is dialled. Names are
answered by a patched ``getaddrinfo``, and a patched ``create_connection``
dials a stand-in on loopback for the addresses the scenario needs.
"""

from __future__ import annotations

import http.server
import ipaddress
import socket
import sys
import threading

import pytest

from openai4s import webtools
from openai4s.security import egress_proxy
from openai4s.share import fetch as share_fetch

_REAL_CREATE_CONNECTION = socket.create_connection
#: Public as far as any guard is concerned; dialled at the stand-in.
_PUBLIC = "1.1.1.1"
#: The metadata service of one cloud, and two more of the shared space.
_METADATA = "100.100.100.200"
_SHARED = (_METADATA, "100.64.0.1", "100.127.255.255")


def _info(address: str, port: int = 0) -> tuple:
    """One ``getaddrinfo`` row for ``address``."""
    if ":" in address:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))


# What each address is, written by hand from the IANA special-purpose
# registries and not read back from either guard.
OFF_THE_PUBLIC_INTERNET = [
    "0.0.0.0",
    "0.1.2.3",
    "10.0.0.1",
    "10.255.255.255",
    "100.64.0.0",
    "100.64.0.1",
    "100.100.100.200",
    "100.127.255.255",
    "127.0.0.1",
    "127.255.255.254",
    "169.254.0.1",
    "169.254.169.254",
    "172.16.0.1",
    "172.31.255.255",
    "192.0.0.1",
    "192.0.2.1",
    "192.168.0.1",
    "198.18.0.1",
    "198.19.255.255",
    "198.51.100.1",
    "203.0.113.1",
    "224.0.0.1",
    "239.255.255.255",
    "240.0.0.1",
    "255.255.255.255",
    "::",
    "::1",
    "::ffff:127.0.0.1",
    "::ffff:10.0.0.1",
    "::ffff:100.64.0.1",
    "::ffff:100.100.100.200",
    "::ffff:169.254.169.254",
    "64:ff9b::7f00:1",
    "64:ff9b:1::1",
    "100::1",
    "2001::1",
    "2001:db8::1",
    "2002:7f00:1::",
    "2002:a00:1::",
    "2002:6440:1::",
    "fc00::1",
    "fdff::1",
    "fe80::1",
    "febf::1",
    "ff02::1",
]

ON_THE_PUBLIC_INTERNET = [
    "1.1.1.1",
    "8.8.8.8",
    "9.255.255.255",
    "11.0.0.0",
    "100.63.255.255",
    "100.128.0.0",
    "126.255.255.255",
    "128.0.0.0",
    "169.253.255.255",
    "169.255.0.0",
    "172.15.255.255",
    "172.32.0.0",
    "192.167.255.255",
    "192.169.0.0",
    "198.17.255.255",
    "198.20.0.0",
    "223.255.255.255",
    "2606:4700:4700::1111",
    "2001:4860:4860::8888",
    "2a00:1450:4001::1",
]


@pytest.mark.parametrize("address", OFF_THE_PUBLIC_INTERNET)
def test_the_web_tools_refuse_an_address_off_the_public_internet(address):
    assert webtools._public_addresses("name.example", [_info(address)]) is None


@pytest.mark.parametrize("address", ON_THE_PUBLIC_INTERNET)
def test_the_web_tools_keep_a_public_address(address):
    kept = webtools._public_addresses("name.example", [_info(address)])

    assert kept == (address,)


def test_one_answer_in_the_shared_space_refuses_the_whole_lookup():
    """A name with a public answer and a shared one is dialled at neither."""
    answers = [_info(_PUBLIC), _info("100.64.0.1")]

    assert webtools._public_addresses("name.example", answers) is None
    assert webtools._public_addresses("name.example", answers[::-1]) is None


# -- neither Host guard is laxer than the proxy -------------------------------

_RANGES = [
    "0.0.0.0/8",
    "10.0.0.0/8",
    "100.64.0.0/10",
    "127.0.0.0/8",
    "169.254.0.0/16",
    "172.16.0.0/12",
    "192.0.0.0/24",
    "192.0.2.0/24",
    "192.88.99.0/24",
    "192.168.0.0/16",
    "198.18.0.0/15",
    "198.51.100.0/24",
    "203.0.113.0/24",
    "224.0.0.0/4",
    "240.0.0.0/4",
    "::/128",
    "::1/128",
    "::ffff:0:0/96",
    "64:ff9b::/96",
    "64:ff9b:1::/48",
    "100::/64",
    "2001::/23",
    "2001::/32",
    "2001:db8::/32",
    "2002::/16",
    "3fff::/20",
    "fc00::/7",
    "fe80::/10",
    "ff00::/8",
]


def _edges(text: str) -> list[str]:
    """Both ends of a range, and the address on the far side of each end."""
    network = ipaddress.ip_network(text)
    first, last = network.network_address, network.broadcast_address
    top = (1 << network.max_prefixlen) - 1
    found = [first, last]
    if int(first) > 0:
        found.append(first - 1)
    if int(last) < top:
        found.append(last + 1)
    return [str(address) for address in found]


def _carried_in_ipv6(address: str) -> list[str]:
    """An IPv4 address the three ways IPv6 carries one: mapped, NAT64, 6to4."""
    number = int(ipaddress.IPv4Address(address))
    return [
        str(ipaddress.IPv6Address((0xFFFF << 32) | number)),
        str(ipaddress.IPv6Address((0x0064_FF9B << 96) | number)),
        str(ipaddress.IPv6Address((0x2002 << 112) | (number << 80))),
    ]


def _sweep() -> list[str]:
    plain = [address for text in _RANGES for address in _edges(text)]
    plain += OFF_THE_PUBLIC_INTERNET + ON_THE_PUBLIC_INTERNET
    carried = [
        wrapped
        for address in plain
        if ":" not in address
        for wrapped in _carried_in_ipv6(address)
    ]
    return list(dict.fromkeys(plain + carried))


def test_the_sweep_holds_both_kinds_of_address():
    """The two tests below say nothing if the proxy refused all or none."""
    sweep = _sweep()
    refused = [a for a in sweep if not egress_proxy.address_is_public(a)]

    assert len(sweep) > 300
    assert len(refused) > 100
    assert len(sweep) - len(refused) > 50
    for address in _SHARED:
        assert address in refused


def test_the_web_tools_refuse_whatever_the_proxy_refuses():
    laxer = [
        address
        for address in _sweep()
        if not egress_proxy.address_is_public(address)
        and webtools._public_addresses("name.example", [_info(address)]) is not None
    ]

    assert laxer == []


def test_share_import_refuses_whatever_the_proxy_refuses(monkeypatch):
    answer: list[tuple] = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: list(answer))
    laxer = []
    for address in _sweep():
        if egress_proxy.address_is_public(address):
            continue
        answer[:] = [_info(address)]
        try:
            share_fetch._reject_private("name.example")
        except share_fetch.BundleFetchError:
            continue
        laxer.append(address)

    assert laxer == []


@pytest.mark.parametrize(
    "inner",
    ["127.0.0.1", "10.0.0.1", "100.100.100.200", "169.254.169.254", "192.168.0.1"],
)
def test_address_is_public_refuses_an_inner_address_however_ipv6_carries_it(inner):
    """Asked of the function itself, as the kernel's egress proxy asks it alone.

    Both Host guards refuse a NAT64 address on a flag before they ask it
    (64:ff9b::/96 lies in ::/8, which is reserved), so the tests above pass
    whatever it answers for one. With the inner address of a NAT64 form not
    read, it answered that 64:ff9b::7f00:1 is public, and nothing failed.
    """

    for carried in _carried_in_ipv6(inner):
        assert egress_proxy.address_is_public(carried) is False, carried


@pytest.mark.parametrize("address", ON_THE_PUBLIC_INTERNET)
def test_share_import_keeps_a_public_address(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [_info(address)])

    assert share_fetch._reject_private("name.example") == (address,)


def test_share_import_opens_nothing_for_a_name_in_the_shared_space(monkeypatch):
    opened: list[str] = []
    dialled: list[tuple] = []

    def opener(request, *_args, **_kwargs):
        opened.append(request.full_url)
        raise OSError("test: nothing is opened")

    def dial(address, *_args, **_kwargs):
        dialled.append(tuple(address[:2]))
        raise ConnectionRefusedError("test: nothing is dialled")

    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [_info(_METADATA)])
    monkeypatch.setattr(socket, "create_connection", dial)
    monkeypatch.setattr(share_fetch, "_open", opener)

    with pytest.raises(share_fetch.BundleFetchError) as refusal:
        share_fetch.fetch_bundle("https://shared.example/bundle")

    assert opened == []
    assert dialled == []
    assert "private address" in str(refusal.value)


# -- end to end: nothing in the shared space is fetched -----------------------


@pytest.fixture
def stand_in(monkeypatch):
    """A loopback service standing where the scenario's addresses would be."""

    hits: list[str] = []
    dialled: list[tuple] = []
    lookups: dict[str, int] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            hits.append(self.path)
            if self.path == "/to-metadata":
                port = self.server.server_address[1]
                self.send_response(302)
                self.send_header(
                    "Location", f"http://{_METADATA}:{port}/latest/meta-data/"
                )
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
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
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.delenv("OPENAI4S_ALLOW_FAKE_IP_DNS", raising=False)
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setitem(sys.modules, "requests", None)

    names = {
        "public.example": _PUBLIC,
        "shared.example": _METADATA,
        "mesh.example": "100.64.0.1",
    }

    def resolve(host, port_, *_args, **_kwargs):
        text = str(host).lower()
        lookups[text] = lookups.get(text, 0) + 1
        if text == "late.example":
            # No answer when the guard asks; a shared one when the client dials.
            if lookups[text] == 1:
                raise socket.gaierror("test: no answer yet")
            return [_info("100.64.0.1", port_ or 0)]
        if text in names:
            return [_info(names[text], port_ or 0)]
        try:
            ipaddress.ip_address(text.split("%", 1)[0])
        except ValueError:
            raise socket.gaierror("test: no such name") from None
        return [_info(text, port_ or 0)]

    def dial(address, *args, **kwargs):
        dialled.append(tuple(address[:2]))
        if address[0] in (_PUBLIC, *_SHARED, "::ffff:100.64.0.1", "::ffff:6440:1"):
            return _REAL_CREATE_CONNECTION(("127.0.0.1", address[1]), *args, **kwargs)
        raise ConnectionRefusedError("test: never dial off loopback")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    try:
        yield port, hits, dialled
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def _fetched(url: str):
    try:
        return webtools._http_get(url, timeout=5)
    except (
        Exception
    ) as refusal:  # noqa: BLE001 - which refusal is asserted by the caller
        return refusal


def test_the_stand_in_answers_for_a_public_name(stand_in):
    """The scenario can reach the stand-in, so a refusal below is the guard's."""
    port, hits, dialled = stand_in

    body, _final, _kind = webtools._http_get(f"http://public.example:{port}/x")

    assert body == b"stand-in-body"
    assert hits == ["/x"]
    assert dialled == [(_PUBLIC, port)]


@pytest.mark.parametrize(
    "spelling",
    [
        "http://100.100.100.200:{port}/latest/meta-data/",
        "http://100.64.0.1:{port}/x",
        "http://100.127.255.255:{port}/x",
        "http://[::ffff:100.64.0.1]:{port}/x",
        "http://shared.example:{port}/latest/meta-data/",
        "http://mesh.example:{port}/x",
    ],
)
def test_nothing_in_the_shared_space_is_fetched(stand_in, spelling):
    port, hits, dialled = stand_in
    url = spelling.format(port=port)

    answer = _fetched(url)

    assert hits == [], (url, answer)
    assert dialled == [], (url, answer)
    assert isinstance(answer, webtools.SSRFBlocked), (url, answer)


def test_a_redirect_into_the_shared_space_is_not_followed(stand_in):
    port, hits, dialled = stand_in

    answer = _fetched(f"http://public.example:{port}/to-metadata")

    assert hits == ["/to-metadata"], answer
    assert dialled == [(_PUBLIC, port)], answer
    assert isinstance(answer, webtools.SSRFBlocked), answer


def test_a_name_answered_late_with_a_shared_address_is_not_dialled(stand_in):
    """The check a connection makes for a name the guard got no answer for."""
    port, hits, dialled = stand_in

    answer = _fetched(f"http://late.example:{port}/x")

    assert hits == [], answer
    assert dialled == [], answer
    assert isinstance(answer, webtools.SSRFBlocked), answer


def test_the_guard_other_modules_call_refuses_the_shared_space(stand_in):
    port, _hits, _dialled = stand_in

    for url in (
        f"http://{_METADATA}:{port}/v1",
        f"http://shared.example:{port}/v1",
    ):
        with pytest.raises(webtools.SSRFBlocked):
            webtools.guard_url(url)
    webtools.guard_url(f"http://public.example:{port}/v1")


def test_a_fake_ip_answer_for_an_allowed_name_is_still_dialled(monkeypatch):
    """The one exception the web tools make is theirs to make, as before."""
    from openai4s import egress

    monkeypatch.setenv("OPENAI4S_ALLOW_FAKE_IP_DNS", "1")
    monkeypatch.setattr(egress, "domain_in_allowlist", lambda *_a, **_k: True)

    kept = webtools._public_addresses("name.example", [_info("198.18.0.5")])
    literal = webtools._public_addresses("198.18.0.5", [_info("198.18.0.5")])

    assert kept == ("198.18.0.5",)
    assert literal is None
