"""R9-REV-1: a client that guards a URL dials the address the guard checked.

``guard_url`` resolves a URL's host and refuses a private, loopback or
metadata address. Two callers then opened the URL with a client of their
own, and that client resolved the name a second time: the endpoint probe
(urllib) and the HTTP MCP connector (the deadline connection). Whoever
answers for a name answers both times, and the second answer was dialled
unchecked:

* a name with no answer when the guard asks (the guard lets that pass, so
  the request fails on its own) and an inner address when the client asks;
* a rebinding name: a public address for the guard, an inner one a moment
  later.

The probe then said whether a port at the inner address answered, and the
connector delivered its first POST there with the headers it was configured
with. ``web_fetch`` has dialled the checked addresses since R1-NET-4. These
two now do as well: ``guard_url`` hands back what it checked, and a name it
got no answer for is resolved, checked and dialled once, by the connection.

Nothing here leaves loopback. Names are answered by a patched
``getaddrinfo``; a patched ``socket.connect`` lands every address of the
scenario on a stand-in and refuses any other.
"""

from __future__ import annotations

import http.server
import ipaddress
import json
import socket
import sys
import threading

import pytest

from openai4s import webtools
from openai4s.host.endpoints import probe_ready
from openai4s.http_deadline import HTTPExchangeDeadline
from openai4s.mcp_http import MCPHTTPConnection
from openai4s.mcp_protocol import MCPError

_REAL_CONNECT = socket.socket.connect
_PUBLIC = "93.184.216.34"
_PUBLIC_V6 = "2606:2800:220:1:248:1893:25c8:1946"
#: A public address nothing answers at: the stand-in refuses the connection.
_DOWN = "93.184.216.35"
_PROXY = "10.9.9.9"
#: Cloud metadata, the shared address space, a private network.
INNER = ["169.254.169.254", "100.100.100.200", "10.0.0.5"]


def _row(address: str, port: int = 0) -> tuple:
    """One ``getaddrinfo`` row for ``address``."""
    if ":" in address:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))


class _Scene:
    """What the stand-in saw, and how the scenario's names are answered."""

    def __init__(self, port: int) -> None:
        self.port = port
        self.hits: list[tuple] = []
        self.dialled: list[tuple] = []
        self.lookups: dict[str, int] = {}
        self.inner = INNER[0]


@pytest.fixture
def scene(monkeypatch):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            state.hits.append(("GET", self.path))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_POST(self):  # noqa: N802 - stdlib name
            length = int(self.headers.get("Content-Length") or 0)
            sent = json.loads(self.rfile.read(length) or b"{}")
            state.hits.append(
                ("POST", self.path, sent.get("method"), self.headers.get("X-Key"))
            )
            if "id" not in sent:
                self.send_response(202)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": sent["id"],
                    "result": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "serverInfo": {"name": "stand-in", "version": "0"},
                    },
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self):  # noqa: N802 - stdlib name
            state.hits.append(("CONNECT", self.path))
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    state = _Scene(httpd.server_address[1])
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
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

    def resolve(host, port_, *_args, **_kwargs):
        text = str(host).lower()
        asked = state.lookups[text] = state.lookups.get(text, 0) + 1
        port_ = port_ or 0
        if text == "public.example":
            return [_row(_PUBLIC, port_)]
        if text == "six.example":
            return [_row(_PUBLIC_V6, port_)]
        if text == "both.example":
            # Two public addresses, and only the second one is up.
            return [_row(_DOWN, port_), _row(_PUBLIC, port_)]
        if text == "inner.example":
            return [_row(state.inner, port_)]
        if text == "proxy.example":
            return [_row(_PROXY, port_)]
        if text == "late.example":
            # No answer for the first to ask; an inner address after that.
            if asked == 1:
                raise socket.gaierror("test: no answer yet")
            return [_row(state.inner, port_)]
        if text == "slow.example":
            if asked == 1:
                raise socket.gaierror("test: no answer yet")
            return [_row(_PUBLIC, port_)]
        if text == "flip.example":
            # Rebinding: public for the first to ask, inner after that.
            return [_row(_PUBLIC if asked == 1 else state.inner, port_)]
        try:
            ipaddress.ip_address(text)
        except ValueError:
            raise socket.gaierror("test: no such name") from None
        return [_row(text, port_)]

    def connect(sock, address):
        state.dialled.append(tuple(address[:2]))
        if address[0] in (_PUBLIC, _PUBLIC_V6, _PROXY, "127.0.0.1", *INNER):
            if sock.family == socket.AF_INET6:
                # The stand-in listens on IPv4 only: swap the socket under it.
                raise ConnectionRefusedError("test: no IPv6 stand-in")
            return _REAL_CONNECT(sock, ("127.0.0.1", address[1]))
        raise ConnectionRefusedError("test: never dial off loopback")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket.socket, "connect", connect)
    try:
        yield state
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def _connector(scene, name: str, scheme: str = "http"):
    """An MCP connector for ``name``, or the refusal it was answered with."""
    try:
        return MCPHTTPConnection(
            f"{scheme}://{name}:{scene.port}/mcp", headers={"X-Key": "k"}, timeout=5
        )
    except MCPError as refusal:
        return refusal


# -- the scenario itself -------------------------------------------------------


def test_the_stand_in_answers_both_clients_for_a_public_name(scene):
    """So a refusal below is the guard's, and a hit is a request that went out."""

    assert probe_ready(f"http://public.example:{scene.port}", "/health", 3) is True
    assert scene.hits == [("GET", "/health")]
    assert scene.dialled == [(_PUBLIC, scene.port)]

    scene.hits.clear(), scene.dialled.clear()
    connector = _connector(scene, "public.example")

    assert isinstance(connector, MCPHTTPConnection), connector
    assert scene.hits == [
        ("POST", "/mcp", "initialize", "k"),
        ("POST", "/mcp", "notifications/initialized", "k"),
    ]
    assert scene.dialled == [(_PUBLIC, scene.port)] * 2


@pytest.mark.parametrize("inner", INNER)
def test_the_guard_refuses_a_name_that_answers_an_inner_address(scene, inner):
    """The control: with one honest answer the guard was already enough."""
    scene.inner = inner

    assert probe_ready(f"http://inner.example:{scene.port}", "/health", 3) is False
    assert isinstance(_connector(scene, "inner.example"), MCPError)

    assert scene.hits == []
    assert scene.dialled == []


# -- the endpoint probe --------------------------------------------------------


@pytest.mark.parametrize("inner", INNER)
def test_a_probe_does_not_dial_a_name_answered_late_with_an_inner_address(scene, inner):
    scene.inner = inner

    ready = probe_ready(f"http://late.example:{scene.port}", "/latest/meta-data/", 3)

    assert ready is False
    assert scene.hits == []
    assert scene.dialled == []


@pytest.mark.parametrize("inner", INNER)
def test_a_probe_dials_the_address_that_was_checked_for_a_rebinding_name(scene, inner):
    scene.inner = inner

    ready = probe_ready(f"http://flip.example:{scene.port}", "/health", 3)

    # What the guard checked is public, and that is where the probe went.
    assert ready is True
    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.lookups["flip.example"] == 1


def test_a_probe_still_reaches_a_name_answered_late_with_a_public_address(scene):
    """The connection resolves it, checks the answer and dials that answer."""

    assert probe_ready(f"http://slow.example:{scene.port}", "/health", 3) is True

    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.lookups["slow.example"] == 2


def test_a_probe_tries_each_address_that_was_checked(scene):
    """The first one refuses the connection; the name is not asked again."""

    assert probe_ready(f"http://both.example:{scene.port}", "/health", 3) is True

    assert scene.dialled == [(_DOWN, scene.port), (_PUBLIC, scene.port)]
    assert scene.lookups["both.example"] == 1


def test_a_probe_follows_a_redirect_within_its_origin_at_the_checked_address(
    scene, monkeypatch
):
    """A second request of one probe is a second connection: pinned as well."""
    from openai4s.host import endpoints

    opened: list[str] = []
    real_opener = endpoints._probe_opener

    def opener(*args, **kwargs):
        built = real_opener(*args, **kwargs)
        real_open = built.open

        def spy(url, *a, **k):
            opened.append(url)
            # Ask a second time, as a redirect to the same origin would.
            real_open(url, *a, **k).close()
            return real_open(url, *a, **k)

        built.open = spy
        return built

    monkeypatch.setattr(endpoints, "_probe_opener", opener)

    assert probe_ready(f"http://flip.example:{scene.port}", "/health", 3) is True

    assert len(opened) == 1
    assert scene.dialled == [(_PUBLIC, scene.port)] * 2


def test_the_daemons_own_endpoint_is_probed_as_before(scene):
    """It is loopback by design and not guarded: nothing is pinned for it."""
    port = scene.port

    assert probe_ready(f"http://127.0.0.1:{port}", "/health", 3, own_port=port) is True
    assert scene.dialled == [("127.0.0.1", port)]


def test_a_probe_through_a_proxy_dials_the_proxy(scene, monkeypatch):
    """A proxy resolves the name itself. Its own address may be a private one."""
    monkeypatch.setenv("HTTP_PROXY", f"http://proxy.example:{scene.port}")
    monkeypatch.delenv("NO_PROXY")

    assert probe_ready("http://public.example:8080", "/health", 3) is True

    assert scene.hits == [("GET", "http://public.example:8080/health")]
    assert scene.dialled == [(_PROXY, scene.port)]


def test_a_probe_through_a_proxy_is_still_guarded(scene, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", f"http://proxy.example:{scene.port}")
    monkeypatch.delenv("NO_PROXY")

    assert probe_ready("http://inner.example:8080", "/health", 3) is False

    assert scene.hits == []
    assert scene.dialled == []


# -- the HTTP MCP connector ----------------------------------------------------


@pytest.mark.parametrize("inner", INNER)
def test_a_connector_does_not_dial_a_name_answered_late_with_an_inner_address(
    scene, inner
):
    scene.inner = inner

    refusal = _connector(scene, "late.example")

    assert isinstance(refusal, MCPError), refusal
    assert scene.hits == []
    assert scene.dialled == []
    # The words of a refusal before the POST: its kind, and neither the host
    # nor the address.
    assert str(refusal) == (
        "MCP HTTP request was blocked by network policy (SSRFBlocked)"
    )


@pytest.mark.parametrize("inner", INNER)
def test_a_connector_dials_the_address_that_was_checked_for_a_rebinding_name(
    scene, inner
):
    scene.inner = inner

    _connector(scene, "flip.example")

    # The first POST went where the guard looked. By the second the name
    # answers an inner address, and the guard refuses that one itself.
    assert scene.hits == [("POST", "/mcp", "initialize", "k")]
    assert scene.dialled == [(_PUBLIC, scene.port)]


def test_a_connector_still_reaches_a_name_answered_late_with_a_public_address(scene):
    connector = _connector(scene, "slow.example")

    assert isinstance(connector, MCPHTTPConnection), connector
    assert scene.dialled == [(_PUBLIC, scene.port)] * 2
    assert len(scene.hits) == 2


def test_a_connector_tries_each_address_that_was_checked(scene):
    connector = _connector(scene, "both.example")

    assert isinstance(connector, MCPHTTPConnection), connector
    assert scene.dialled == [(_DOWN, scene.port), (_PUBLIC, scene.port)] * 2
    assert len(scene.hits) == 2


def test_a_connector_through_a_proxy_dials_the_proxy(scene, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", f"http://proxy.example:{scene.port}")
    monkeypatch.delenv("NO_PROXY")

    connector = MCPHTTPConnection("http://public.example:8080/mcp", timeout=5)

    assert isinstance(connector, MCPHTTPConnection)
    assert [hit[:3] for hit in scene.hits] == [
        ("POST", "http://public.example:8080/mcp", "initialize"),
        ("POST", "http://public.example:8080/mcp", "notifications/initialized"),
    ]
    assert scene.dialled == [(_PROXY, scene.port)] * 2


def test_a_connector_through_a_proxy_is_still_guarded(scene, monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", f"http://proxy.example:{scene.port}")
    monkeypatch.delenv("NO_PROXY")

    with pytest.raises(MCPError, match="SSRFBlocked"):
        MCPHTTPConnection("http://inner.example:8080/mcp", timeout=5)

    assert scene.hits == []
    assert scene.dialled == []


def test_a_connector_tunnelling_through_a_proxy_dials_the_proxy(scene, monkeypatch):
    """HTTPS through a proxy is a CONNECT to the proxy; it resolves the name.

    The stand-in refuses the tunnel, so no TLS is needed to see where the
    connection went and what it asked for.
    """
    monkeypatch.setenv("HTTPS_PROXY", f"http://proxy.example:{scene.port}")
    monkeypatch.delenv("NO_PROXY")

    with pytest.raises(MCPError) as refused:
        MCPHTTPConnection("https://public.example/mcp", timeout=5)

    assert "SSRFBlocked" not in str(refused.value)
    assert scene.hits == [("CONNECT", "public.example:443")]
    assert scene.dialled == [(_PROXY, scene.port)]


def test_a_connector_with_the_guard_stubbed_out_dials_as_it_did(scene, monkeypatch):
    """What the suite's own stand-ins rely on: no check, so nothing to pin."""
    monkeypatch.setattr(webtools, "guard_url", lambda _url: None)

    connector = MCPHTTPConnection(f"http://127.0.0.1:{scene.port}/mcp", timeout=5)

    assert isinstance(connector, MCPHTTPConnection)
    assert scene.dialled == [("127.0.0.1", scene.port)] * 2


def test_with_the_guard_opted_out_both_clients_dial_as_they_did(scene, monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "1")
    scene.inner = "10.0.0.5"

    assert webtools.guard_url(f"http://inner.example:{scene.port}/x") is None
    assert probe_ready(f"http://inner.example:{scene.port}", "/health", 3) is True
    assert isinstance(_connector(scene, "inner.example"), MCPHTTPConnection)
    assert set(scene.dialled) == {("10.0.0.5", scene.port)}


# -- the same over https, and for a keyed search --------------------------------


@pytest.mark.parametrize("inner", INNER)
def test_a_connector_over_https_dials_the_address_that_was_checked(scene, inner):
    """Each test of the connector above is over http, and https has a
    handler of its own. The stand-in speaks no TLS, so the connection ends
    at the handshake: what is asked here is where it went."""
    scene.inner = inner

    refusal = _connector(scene, "flip.example", scheme="https")

    assert isinstance(refusal, MCPError), refusal
    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.lookups["flip.example"] == 1
    assert scene.hits == []


@pytest.mark.parametrize("inner", INNER)
def test_a_keyed_search_dials_the_address_that_was_checked(scene, inner):
    """``_post_json`` carries a search provider's key in a header. Resolved
    again by its client, a rebinding name took the key to an inner address."""
    scene.inner = inner

    webtools._post_json(
        f"http://flip.example:{scene.port}/search",
        {"query": "x"},
        headers={"X-Key": "k"},
        timeout=5,
    )

    assert scene.dialled == [(_PUBLIC, scene.port)]
    assert scene.lookups["flip.example"] == 1
    assert scene.hits == [("POST", "/search", None, "k")]


@pytest.mark.parametrize("inner", INNER)
def test_a_keyed_search_does_not_dial_a_name_answered_late_with_an_inner_address(
    scene, inner
):
    scene.inner = inner

    with pytest.raises(webtools.SSRFBlocked):
        webtools._post_json(
            f"http://late.example:{scene.port}/search",
            {"query": "x"},
            headers={"X-Key": "k"},
            timeout=5,
        )

    assert scene.hits == []
    assert scene.dialled == []


# -- what the guard hands back -------------------------------------------------


def test_the_guard_hands_back_the_host_and_the_addresses_it_checked(scene):
    assert webtools.guard_url(f"http://Public.Example:{scene.port}/x") == (
        "public.example",
        (_PUBLIC,),
    )
    assert webtools.guard_url("http://late.example/x") == ("late.example", ())
    with pytest.raises(webtools.SSRFBlocked):
        webtools.guard_url("http://inner.example/x")


def test_the_rows_of_a_pin_are_the_checked_addresses_at_the_asked_port(scene):
    four = webtools.guard_url("http://public.example/x")
    six = webtools.guard_url("http://six.example/x")

    assert webtools.pinned_records(four, "public.example", 8443) == [
        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (_PUBLIC, 8443))
    ]
    assert webtools.pinned_records(six, "SIX.example", 443) == [
        (
            socket.AF_INET6,
            socket.SOCK_STREAM,
            socket.IPPROTO_TCP,
            "",
            (_PUBLIC_V6, 443, 0, 0),
        )
    ]
    both = webtools.guard_url("http://both.example/x")
    assert both == ("both.example", (_DOWN, _PUBLIC))
    assert [row[4] for row in webtools.pinned_records(both, "both.example", 80)] == [
        (_DOWN, 80),
        (_PUBLIC, 80),
    ]
    assert scene.lookups == {"public.example": 1, "six.example": 1, "both.example": 1}


def test_a_pin_gives_no_rows_for_another_host(scene):
    pin = webtools.guard_url("http://public.example/x")

    with pytest.raises(webtools.SSRFBlocked):
        webtools.pinned_records(pin, "other.example", 80)
    with pytest.raises(webtools.SSRFBlocked):
        webtools.pinned_records(pin, "127.0.0.1", 80)


@pytest.mark.parametrize("inner", INNER)
def test_a_pin_with_no_answer_checks_the_answer_it_then_gets(scene, inner):
    scene.inner = inner
    pin = webtools.guard_url("http://late.example/x")

    with pytest.raises(webtools.SSRFBlocked):
        webtools.pinned_records(pin, "late.example", 80)


def test_the_handlers_of_a_pin_are_one_for_each_scheme():
    pinned = webtools.pinned_handlers(("public.example", (_PUBLIC,)))

    assert [type(handler).__name__ for handler in pinned] == [
        "_PinnedHTTPHandler",
        "_PinnedHTTPSHandler",
    ]


# -- the deadline connection ---------------------------------------------------


def test_an_exchange_with_checked_addresses_asks_no_resolver_for_its_own_host(scene):
    asked: list[tuple] = []

    def checked(host, port):
        asked.append((host, port))
        return [_row(_PUBLIC, port)]

    with HTTPExchangeDeadline(5) as exchange:
        exchange.checked_addresses = checked
        direct = exchange.create_connection(("anything.example", scene.port))
        direct.close()
        through = exchange.create_connection(
            ("proxy.example", scene.port), proxied=True
        )
        through.close()

    assert asked == [("anything.example", scene.port)]
    assert scene.lookups == {"proxy.example": 1}
    assert scene.dialled == [(_PUBLIC, scene.port), (_PROXY, scene.port)]


def test_an_exchange_with_nothing_checked_resolves_as_it_did(scene):
    with HTTPExchangeDeadline(5) as exchange:
        exchange.create_connection(("public.example", scene.port)).close()

    assert scene.lookups == {"public.example": 1}
    assert scene.dialled == [(_PUBLIC, scene.port)]
