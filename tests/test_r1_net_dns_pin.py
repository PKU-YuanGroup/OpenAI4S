"""R1-NET-4: a Host fetch connects to the address the SSRF guard checked.

``webtools._guard_url`` resolved a URL's host, refused it when any answer was
private, loopback or link-local, and then let the HTTP client resolve the
same name again to connect. A name whose first answer is public and whose
second is 127.0.0.1 (DNS rebinding) passed the check and was dialled at the
loopback address: the guard checked one address and the request went to
another.

Pinned here with a resolver stub, never a real lookup or an outside
connection: the first answer for ``rebind.example`` is a public address, every
later one is loopback. The fetch must dial only the checked address (the
test's own ``create_connection`` refuses to dial anything but loopback, so
nothing leaves the machine) and the loopback server must see no request.
An HTTPS connection keeps the original host name for SNI and certificate
verification while dialling the pinned address. A name that did not resolve
at check time is checked again when it is dialled, so "fail first, loopback
second" is refused too.
"""

from __future__ import annotations

import http.server
import socket
import ssl
import sys
import threading
import types
import urllib.error
import urllib.parse

import pytest

from openai4s import webtools

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
#: A public address as far as `ipaddress` is concerned; never dialled here.
_PUBLIC = "1.1.1.1"


class _Loopback:
    def __init__(self) -> None:
        self.hits: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib name
                outer.hits.append(self.path)
                body = b"INTERNAL"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                return

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def rebinding(monkeypatch):
    """`rebind.example`: public on the first lookup, loopback afterwards."""

    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    # The stdlib branch: the one a core install takes, and the one that pins.
    monkeypatch.setitem(__import__("sys").modules, "requests", None)
    state = {"lookups": 0, "first": _PUBLIC, "dialled": []}

    def resolve(host, *args, **kwargs):
        if host == "rebind.example":
            state["lookups"] += 1
            answer = state["first"] if state["lookups"] == 1 else "127.0.0.1"
            if answer is None:
                raise socket.gaierror(socket.EAI_NONAME, "stub: no answer yet")
            return _REAL_GETADDRINFO(answer, *args, **kwargs)
        return _REAL_GETADDRINFO(host, *args, **kwargs)

    def dial(address, *args, **kwargs):
        state["dialled"].append(address[0])
        if address[0] not in ("127.0.0.1", "rebind.example"):
            raise ConnectionRefusedError("test: never dial a non-loopback address")
        return _REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    server = _Loopback()
    try:
        yield state, server
    finally:
        server.close()


def test_the_fetch_dials_the_checked_address_not_a_second_answer(rebinding):
    state, server = rebinding
    url = f"http://rebind.example:{server.port}/admin"
    with pytest.raises((OSError, urllib.error.URLError, webtools.SSRFBlocked)):
        webtools._http_get(url, timeout=5)
    assert server.hits == [], "the request reached the loopback answer"
    assert state["lookups"] == 1, "the name was resolved again after the check"
    assert state["dialled"] == [_PUBLIC]


def test_a_name_that_did_not_resolve_at_check_time_is_checked_when_dialled(
    rebinding,
):
    state, server = rebinding
    state["first"] = None  # the guard's lookup fails; the next says loopback
    url = f"http://rebind.example:{server.port}/admin"
    with pytest.raises(webtools.SSRFBlocked):
        webtools._http_get(url, timeout=5)
    assert server.hits == []


def test_a_pinned_request_completes_at_the_pinned_address_with_its_own_host_header(
    rebinding,
):
    """The positive half: the pinned opener really serves a request, at the
    checked address, with the original name in the Host header."""

    state, server = rebinding
    seen_hosts: list[str] = []
    handler_cls = server.httpd.RequestHandlerClass
    real_get = handler_cls.do_GET

    def do_get(self):  # noqa: ANN001
        seen_hosts.append(self.headers.get("Host"))
        return real_get(self)

    handler_cls.do_GET = do_get
    with webtools._pinned(("pinned.example", ("127.0.0.1",))):
        opener = webtools._no_redirect_opener()
    with opener.open(f"http://pinned.example:{server.port}/ok", timeout=5) as resp:
        assert resp.read() == b"INTERNAL"
    assert server.hits == ["/ok"]
    assert seen_hosts == [f"pinned.example:{server.port}"]
    assert state["dialled"] == ["127.0.0.1"]
    assert state["lookups"] == 0


def test_https_keeps_the_original_name_for_sni_and_verification(monkeypatch):
    """The pinned HTTPS connection dials the checked address and still hands
    the original host name to TLS, so the certificate is verified against it."""

    seen: dict = {}

    class _Context:
        # `HTTPSConnection.__init__` reads these two up to Python 3.11.
        verify_mode = ssl.CERT_REQUIRED
        check_hostname = True

        def wrap_socket(self, sock, server_hostname=None, **_kwargs):
            seen["server_hostname"] = server_hostname
            seen["peer"] = sock.getpeername()[0]
            sock.close()
            raise ssl.SSLError("test: stop after the handshake would start")

    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    try:
        conn = webtools._PinnedHTTPSConnection(
            "secure.example",
            port,
            timeout=5,
            context=_Context(),
            pin=("secure.example", ("127.0.0.1",)),
        )
        with pytest.raises(ssl.SSLError):
            conn.connect()
    finally:
        listener.close()
    assert seen == {"server_hostname": "secure.example", "peer": "127.0.0.1"}


# --------------------------------------------------------------------------
# where `requests` is installed
# --------------------------------------------------------------------------


def test_a_checked_hop_is_not_handed_to_requests(rebinding, monkeypatch):
    """``requests`` looks a name up again to connect, as the standard
    library's client did. Where it is installed it carried every hop, and a
    hop whose address was checked is the one it must not carry. Every test
    above runs without it, and none failed with that hop handed to it.

    A stand-in here, which does what the library does first: it asks for the
    name.
    """

    state, server = rebinding
    handed: list[str] = []

    def request(_method, url, **_kwargs):
        handed.append(url)
        socket.getaddrinfo(urllib.parse.urlsplit(url).hostname, None)
        raise ConnectionError("test: the stand-in sends nothing")

    monkeypatch.setitem(sys.modules, "requests", types.SimpleNamespace(request=request))
    url = f"http://rebind.example:{server.port}/admin"

    with pytest.raises((OSError, urllib.error.URLError, webtools.SSRFBlocked)):
        webtools._http_get(url, timeout=5)

    assert handed == []
    assert state["lookups"] == 1, "the name was resolved again after the check"
    assert state["dialled"] == [_PUBLIC]


def test_nor_does_the_library_itself_reach_the_second_answer(rebinding, monkeypatch):
    """The same with ``requests`` as it is installed: handed the hop, it is
    answered with this machine, and its request arrives there."""

    state, server = rebinding
    # The fixture put ``None`` there, which is "not installed" to an import.
    monkeypatch.delitem(sys.modules, "requests")
    pytest.importorskip("requests")
    url = f"http://rebind.example:{server.port}/admin"

    with pytest.raises((OSError, urllib.error.URLError, webtools.SSRFBlocked)):
        webtools._http_get(url, timeout=5)

    assert server.hits == [], "the request reached the loopback answer"
    assert state["lookups"] == 1, "the name was resolved again after the check"
    assert state["dialled"] == [_PUBLIC]
