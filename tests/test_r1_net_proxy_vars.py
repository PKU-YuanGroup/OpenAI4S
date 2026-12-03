"""R1-NET-10: the Host's guarded fetch neither ignores ALL_PROXY nor mis-speaks SOCKS.

Since R1-NET-4 a guarded hop always takes the standard-library transport,
and urllib reads only ``HTTP_PROXY`` / ``HTTPS_PROXY``. So:

* ``ALL_PROXY=http://...`` (which curl and ``requests`` use for any scheme
  without a proxy of its own) was ignored and the request went out directly;
* ``ALL_PROXY=socks5://...`` was ignored the same way;
* ``HTTPS_PROXY=socks5://...`` was sent an HTTP ``CONNECT``, which a SOCKS
  server does not answer ("Remote end closed connection without response");
* ``HTTP_PROXY=socks5h://...`` failed with "unknown url type: socks5h".

Now ``ALL_PROXY`` carries a scheme that has no proxy of its own, and a request
a SOCKS proxy would carry is refused before anything is sent, with a sentence
that names the variable (and not the proxy URL, which may hold a password).
``NO_PROXY`` still sends a host directly.

Offline: ``public.example`` resolves (by stub) to a public address that is
never dialled -- every off-loopback connection is refused and recorded -- and
the "proxy" is a loopback listener that records what it is sent.
"""

from __future__ import annotations

import socket
import sys
import threading

import pytest

from openai4s import webtools

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection


class _Listener:
    """A loopback port that records the first bytes of each connection."""

    def __init__(self) -> None:
        self.seen: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                try:
                    self.seen.append(conn.recv(200))
                except OSError:
                    self.seen.append(b"")

    def close(self) -> None:
        self.sock.close()
        self._thread.join(5)


@pytest.fixture
def world(monkeypatch):
    import os

    for name in list(os.environ):
        if name.lower().endswith("_proxy"):
            monkeypatch.delenv(name)
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    # The stdlib branch: the one a core install takes, and the one that pins.
    monkeypatch.setitem(sys.modules, "requests", None)
    direct: list[tuple] = []

    def resolve(host, port, *args, **kwargs):
        if host == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", port))]
        return _REAL_GETADDRINFO(host, port, *args, **kwargs)

    def dial(address, *args, **kwargs):
        if str(address[0]) != "127.0.0.1":
            direct.append(tuple(address))
            raise ConnectionRefusedError("test: never dial off loopback")
        return _REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    proxy = _Listener()
    try:
        yield monkeypatch, proxy, direct
    finally:
        proxy.close()


def _fetch(url: str) -> BaseException:
    with pytest.raises(Exception) as caught:
        webtools.web_fetch(url, timeout=5)
    return caught.value


@pytest.mark.parametrize(
    "url, asked_for",
    [
        # The method and the target, without the protocol version: the
        # interpreter writes the tunnel request, as HTTP/1.0 up to Python
        # 3.11 and HTTP/1.1 from 3.12.
        ("http://public.example/x", b"GET http://public.example/x"),
        ("https://public.example/x", b"CONNECT public.example:443"),
    ],
)
def test_all_proxy_carries_a_scheme_without_its_own_proxy(world, url, asked_for):
    monkeypatch, proxy, direct = world
    monkeypatch.setenv("ALL_PROXY", f"http://127.0.0.1:{proxy.port}")
    _fetch(url)  # the listener answers nothing, so the fetch itself fails
    assert direct == [], "the request went out directly"
    assert [
        seen.split(b"\r\n", 1)[0].rsplit(b" HTTP/", 1)[0] for seen in proxy.seen
    ] == [asked_for]


def test_a_scheme_proxy_still_wins_over_all_proxy(world):
    monkeypatch, proxy, direct = world
    other = _Listener()
    try:
        monkeypatch.setenv("ALL_PROXY", f"http://127.0.0.1:{other.port}")
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{proxy.port}")
        _fetch("https://public.example/x")
        assert len(proxy.seen) == 1 and other.seen == [] and direct == []
    finally:
        other.close()


@pytest.mark.parametrize(
    "variable, value, url",
    [
        (
            "ALL_PROXY",
            "socks5://user:secret@127.0.0.1:{port}",
            "https://public.example/",
        ),
        ("all_proxy", "socks5h://127.0.0.1:{port}", "http://public.example/"),
        ("HTTPS_PROXY", "socks5://127.0.0.1:{port}", "https://public.example/"),
        ("HTTP_PROXY", "socks4a://127.0.0.1:{port}", "http://public.example/"),
    ],
)
def test_a_socks_proxy_is_refused_by_name_before_anything_is_sent(
    world, variable, value, url
):
    monkeypatch, proxy, direct = world
    monkeypatch.setenv(variable, value.format(port=proxy.port))
    error = _fetch(url)
    assert isinstance(error, webtools.ProxyUnsupported), repr(error)
    text = str(error)
    scheme = value.split("://", 1)[0]
    assert text.startswith(f"{variable} names a {scheme}:// proxy"), text
    assert "NO_PROXY" in text and "public.example" in text
    assert "secret" not in text and str(proxy.port) not in text
    assert proxy.seen == [] and direct == []


def test_no_proxy_still_reaches_a_host_directly_past_a_socks_proxy(world):
    monkeypatch, proxy, direct = world
    monkeypatch.setenv("ALL_PROXY", f"socks5://127.0.0.1:{proxy.port}")
    monkeypatch.setenv("NO_PROXY", "public.example")
    error = _fetch("https://public.example/x")
    assert not isinstance(error, webtools.ProxyUnsupported), error
    assert proxy.seen == []
    assert direct == [("1.1.1.1", 443)]  # the pinned address, refused by the stub


def test_the_keyed_search_post_and_the_probe_take_the_same_proxies(world):
    """`_post_json` (Tavily, You.com, ...) and `web_probe` build their opener
    the same way; one refusal covers all three callers."""

    monkeypatch, proxy, direct = world
    monkeypatch.setenv("HTTPS_PROXY", f"socks5://127.0.0.1:{proxy.port}")
    with pytest.raises(webtools.ProxyUnsupported):
        webtools._post_json(
            "https://public.example/search", {"q": "x"}, headers={}, timeout=5
        )
    with pytest.raises(webtools.ProxyUnsupported):
        webtools.web_probe("https://public.example/x", timeout=5)
    assert proxy.seen == [] and direct == []
