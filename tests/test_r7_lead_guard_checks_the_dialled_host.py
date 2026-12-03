"""R7-LEAD-3: the SSRF guard checks the host the client dials.

The guard resolved ``unquote(urlparse(url).hostname)``. ``urlparse`` cuts
the port off first and the escapes are decoded after; urllib's client does
it the other way round -- ``Request`` decodes the whole authority, and
``HTTPConnection`` then takes what follows the last colon for the port. And
urllib has no ``user@``: the text before an ``@`` is part of the name it
resolves.

So the two read different hosts in one URL:

* ``http://127.0.0.1%3A8760/`` -- the guard looked up ``127.0.0.1:8760``, a
  name no resolver knows, found nothing to refuse, and the client dialled
  ``127.0.0.1`` port 8760.
* ``http://a@inner.example/`` -- the guard checked ``inner.example``; the
  client resolved ``a@inner.example``, a name whose address is whatever the
  owner of that zone answers.
A connection whose host was not the checked one was taken for a proxy and
dialled without a check. Older than this branch: ``origin/main`` fetches the
first of these from loopback too.

Now the guard asks the client which host it is about to dial and checks
that one, and a connection with no proxy in between dials only the host
that was checked.

Offline: every address here is loopback or a stub resolved by a patched
``getaddrinfo``.
"""

from __future__ import annotations

import http.client
import http.server
import socket
import sys
import threading
import urllib.request

import pytest

from openai4s import webtools

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
#: Public as far as the SSRF guard is concerned; dialled at loopback.
_PUBLIC = "1.1.1.1"
#: Every address the code under test asked the socket layer to dial.
dialled: list[tuple] = []


@pytest.fixture
def loopback(monkeypatch):
    """A service on loopback that an agent-chosen URL must not reach."""

    hits: list[str] = []
    dialled.clear()

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            hits.append(self.path)
            body = b"loopback-only"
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
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setitem(sys.modules, "requests", None)

    def resolve(host, port_, *args, **kwargs):
        if host.lower() == "inner.example":  # a resolver ignores case
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC, port_))]
        if host == "a@inner.example":
            # The zone's owner answers its own names as it likes.
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port_))]
        return _REAL_GETADDRINFO(host, port_, *args, **kwargs)

    def dial(address, *args, **kwargs):
        dialled.append(tuple(address[:2]))
        if address[0] in ("127.0.0.1", "a@inner.example", _PUBLIC):
            return _REAL_CREATE_CONNECTION(("127.0.0.1", address[1]), *args, **kwargs)
        raise ConnectionRefusedError("test: never dial off loopback")

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    try:
        yield port, hits
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


SPELLINGS = [
    "http://127.0.0.1:{port}/x",
    "http://127.0.0.1%3A{port}/x",
    "http://127.0.0.1%3a{port}/x",
    "http://%31%32%37.0.0.1%3A{port}/x",
    "http://[127.0.0.1]:{port}/x",
    "http://[%31%32%37.0.0.1]:{port}/x",
    "http://[::ffff:127.0.0.1]:{port}/x",
    "http://[%3A%3Affff%3A127.0.0.1]:{port}/x",
    "http://a@inner.example:{port}/x",
]


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_no_spelling_of_a_loopback_host_is_fetched(loopback, spelling):
    port, hits = loopback
    url = spelling.format(port=port)

    try:
        answer = webtools._http_get(url, timeout=5)
    except Exception as refusal:  # noqa: BLE001 - which refusal is asserted below
        answer = refusal

    assert hits == [], (url, answer)
    assert isinstance(answer, Exception), (url, answer)


@pytest.mark.parametrize(
    "spelling",
    [
        "http://127.0.0.1%3A{port}/x",
        "http://%31%32%37.0.0.1%3A{port}/x",
        "http://a@inner.example:{port}/x",
    ],
)
def test_the_guard_refuses_what_the_client_would_dial(loopback, spelling):
    port, _hits = loopback

    with pytest.raises(webtools.SSRFBlocked):
        webtools.guard_url(spelling.format(port=port))


@pytest.mark.parametrize(
    "url, host",
    [
        ("http://example.org/x", "example.org"),
        ("http://Example.ORG:8080/x", "Example.ORG"),
        ("https://example.org:/x", "example.org"),
        ("http://127.0.0.1%3A8760/x", "127.0.0.1"),
        ("http://127.0.0.1%3A8760:99/x", "127.0.0.1:8760"),
        ("http://gr%61nted.example/x", "granted.example"),
        ("http://[::1]:80/x", "::1"),
        ("http://[fe80::1%25eth0]/x", "fe80::1%eth0"),
        ("http://a@inner.example/x", "a@inner.example"),
        # What the client refuses to dial is no host.
        ("http://a:b@inner.example/x", ""),
        ("http://127.0.0.1%3A80%2Fx/y", ""),
        ("http://exa%20mple.org/x", ""),
        ("http:///x", ""),
        ("no-scheme.example/x", ""),
    ],
)
def test_the_dialled_host_is_the_clients_own_answer(url, host):
    assert webtools._dialled_host(url) == host
    assert _asked_of_the_client(url) == host


@pytest.mark.parametrize(
    "spelling",
    [
        "http://inner.example:{port}/x",
        "http://INNER.Example:{port}/x",
        "http://inner.example%3A{port}/x",
        "http://inn%65r.example:{port}/x",
    ],
)
def test_a_public_host_is_fetched_at_the_address_checked_for_it(loopback, spelling):
    """However the host is spelled, the guard's own answer is what is dialled."""

    port, hits = loopback

    body, _final, _content_type = webtools._http_get(
        spelling.format(port=port), timeout=5
    )

    assert body == b"loopback-only"
    assert hits == ["/x"]
    assert dialled == [(_PUBLIC, port)]


@pytest.mark.parametrize(
    "handler, opens",
    [
        (webtools._PinnedHTTPHandler, "http_open"),
        (webtools._PinnedHTTPSHandler, "https_open"),
    ],
)
def test_each_handler_passes_on_urllibs_word_for_a_proxied_request(handler, opens):
    """An ``https://`` proxy carries an ``http`` request with no tunnel."""

    built = handler(("inner.example", (_PUBLIC,)))
    built.do_open = lambda http_class, req, **_kwargs: http_class
    scheme = "https" if opens == "https_open" else "http"

    direct = urllib.request.Request(f"{scheme}://inner.example/x")
    assert getattr(built, opens)(direct).keywords["proxied"] is False

    proxied = urllib.request.Request("http://inner.example/x")
    proxied.set_proxy("proxy.example:8443", scheme)
    assert proxied.has_proxy()
    assert getattr(built, opens)(proxied).keywords["proxied"] is True


@pytest.mark.parametrize(
    "connection_class",
    [webtools._PinnedHTTPConnection, webtools._PinnedHTTPSConnection],
)
def test_a_connection_dials_another_host_only_as_a_proxy(loopback, connection_class):
    """Sent to a proxy, or tunnelling through one; otherwise the checked host."""

    port, _hits = loopback
    pin = ("inner.example", (_PUBLIC,))
    proxy = ("127.0.0.1", port)

    direct = connection_class("127.0.0.1", port, pin=pin)
    with pytest.raises(webtools.SSRFBlocked):
        direct._dial(proxy)

    sent_to_a_proxy = connection_class("127.0.0.1", port, pin=pin, proxied=True)
    sent_to_a_proxy._dial(proxy).close()

    tunnelling = connection_class("127.0.0.1", port, pin=pin)
    tunnelling.set_tunnel("inner.example", 443)
    tunnelling._dial(proxy).close()

    assert dialled == [proxy, proxy]


def _asked_of_the_client(url: str) -> str:
    try:
        return http.client.HTTPConnection(urllib.request.Request(url).host or "").host
    except (ValueError, http.client.InvalidURL):
        return ""


@pytest.mark.parametrize(
    "url",
    [
        # Read differently by one patch release of an interpreter and the
        # next (a bracketed IPv4 address, a bracket nothing closes): whatever
        # the running client makes of them is the answer.
        "http://[127.0.0.1]/x",
        "http://[127.0.0.1]:8760/x",
        "http://[%31%32%37.0.0.1]/x",
        "http://[v1.inner.example]/x",
        "http://[::1/x",
        "http://::1]/x",
    ],
)
def test_where_interpreters_differ_the_running_client_is_asked(url):
    assert webtools._dialled_host(url) == _asked_of_the_client(url)


def test_a_pinned_connection_dials_only_the_host_that_was_checked(loopback):
    """With no proxy in between there is one host a guarded hop may dial."""

    port, hits = loopback
    pin = ("inner.example", (_PUBLIC,))

    connection = webtools._PinnedHTTPConnection(
        "127.0.0.1", port, timeout=5, pin=pin, proxied=False
    )
    with pytest.raises(webtools.SSRFBlocked) as refusal:
        connection.request("GET", "/x")
    connection.close()

    assert "inner.example" in str(refusal.value)
    assert hits == []


def test_a_connection_to_a_proxy_is_dialled_as_it_was(loopback):
    """Through a proxy the proxy resolves the name; its own address is dialled."""

    port, hits = loopback
    pin = ("inner.example", (_PUBLIC,))

    connection = webtools._PinnedHTTPConnection(
        "127.0.0.1", port, timeout=5, pin=pin, proxied=True
    )
    connection.request("GET", "http://inner.example/x")
    assert connection.getresponse().read() == b"loopback-only"
    connection.close()

    assert hits == ["http://inner.example/x"]


def test_the_handler_tells_a_proxied_request_from_a_direct_one(loopback, monkeypatch):
    """What marks a hop as proxied is urllib's own word for it."""

    port, hits = loopback
    monkeypatch.setenv("HTTP_PROXY", f"http://127.0.0.1:{port}")
    monkeypatch.delenv("NO_PROXY")
    monkeypatch.delenv("no_proxy", raising=False)

    body, _final, _content_type = webtools._http_get(
        "http://inner.example/x", timeout=5
    )

    assert body == b"loopback-only"
    assert hits == ["http://inner.example/x"]
