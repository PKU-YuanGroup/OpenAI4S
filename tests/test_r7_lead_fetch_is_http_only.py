"""R7-LEAD-2: a fetch requests http(s) and nothing else, at every hop.

``web_fetch`` follows redirects by hand, so that every hop passes the egress
check and the SSRF guard: a client that follows them itself checks the first
hop and trusts the rest. A hop's target is whatever the server wrote in
``Location``, and it was opened the way the first URL is, by an opener that
still carried urllib's default handlers. A redirect to ``file:///...``
returned a file of this machine as the page -- to the model, the transcript
and the model's provider -- under every egress mode: a ``file:`` URL has no
host, so the egress check had nothing to ask about and the guard nothing to
resolve. ``data:`` came back as a page, and ``ftp://`` was dialled by a
client the guard does not pin. The stdlib's own redirect handler refuses
such a hop; following by hand had stepped around it. Older than this
branch: ``origin/main`` answers the same.

Now a hop that is not written as ``http://`` or ``https://`` is refused
before anything is asked, resolved or opened, and the opener these requests
go through has no handler for a file, an FTP server or a ``data:`` URL.

Offline: the "public" host is a stub on loopback, reached through a patched
resolver.
"""

from __future__ import annotations

import http.server
import socket
import sys
import threading
import urllib.request

import pytest

from openai4s import egress, webtools

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
#: Public as far as the SSRF guard is concerned; dialled at loopback.
_PUBLIC = "1.1.1.1"
SECRET = "LOCAL-FILE-CONTENT"


@pytest.fixture
def site(monkeypatch, tmp_path):
    """``public.example`` on loopback, answering each path with a redirect."""

    secret = tmp_path / "secret.txt"
    secret.write_text(SECRET, encoding="utf-8")
    file_url = secret.as_uri()
    hits: list[str] = []
    state: dict = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            hits.append(self.path)
            location = state["targets"].get(self.path)
            if location:
                self.send_response(302)
                self.send_header("Location", location)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = b"inner-page"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_HEAD = do_GET  # noqa: N815 - stdlib name

        def log_message(self, *_args):
            return

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = httpd.server_address[1]
    state["targets"] = {
        "/file": file_url,
        "/file-upper": "FILE" + file_url[4:],
        "/file-host": file_url.replace("file:///", "file://localhost/"),
        "/file-wrapped": "URL:" + file_url,
        "/file-angled": "<" + file_url + ">",
        "/data": "data:text/plain," + SECRET,
        "/ftp": "ftp://public.example/secret.txt",
        "/wrapped-http": f"URL:http://127.0.0.1:{port}/inner",
        "/angled-http": f"<http://127.0.0.1:{port}/inner>",
        "/onward": f"http://public.example:{port}/landed",
        "/again": f"http://public.example:{port}/again",
    }
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setitem(sys.modules, "requests", None)

    def resolve(host, port_, *args, **kwargs):
        if host == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC, port_))]
        return _REAL_GETADDRINFO(host, port_, *args, **kwargs)

    def dial(address, *args, **kwargs):
        if address[0] == _PUBLIC and address[1] == port:
            address = ("127.0.0.1", port)
        elif address[0] != "127.0.0.1":
            raise ConnectionRefusedError("test: never dial off loopback")
        return _REAL_CREATE_CONNECTION(address, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    egress.reset_grants()
    egress.grant_domain("public.example")
    try:
        yield f"http://public.example:{port}", hits, file_url
    finally:
        egress.reset_grants()
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


OTHER_SCHEMES = [
    "/file",
    "/file-upper",
    "/file-host",
    "/file-wrapped",
    "/data",
    "/ftp",
]


@pytest.mark.parametrize("mode", ["off", "ask", "allowlist"])
@pytest.mark.parametrize("path", OTHER_SCHEMES)
def test_a_redirect_to_another_scheme_is_refused(site, monkeypatch, mode, path):
    base, hits, _file_url = site
    monkeypatch.setenv("OPENAI4S_EGRESS", mode)

    with pytest.raises(webtools.UnsupportedURL) as refusal:
        webtools._http_get(base + path, timeout=5)

    assert SECRET not in str(refusal.value)
    # The first hop was made; nothing was requested after it.
    assert hits == [path]


@pytest.mark.parametrize("path", ["/file", "/data"])
def test_web_fetch_hands_back_no_file_of_this_machine(site, monkeypatch, path):
    base, _hits, _file_url = site
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")

    try:
        answer = webtools.web_fetch(base + path, timeout=5)
    except Exception as refusal:  # noqa: BLE001 - any refusal is the fix
        answer = {"refused": str(refusal)}

    assert SECRET not in repr(answer)
    assert "refused" in answer, answer


def test_a_redirect_urllib_would_unwrap_is_not_followed_to_loopback(site):
    """``URL:http://...`` is a URL to urllib alone.

    ``urlsplit`` reads no host in it, so nothing was checked, and
    ``urllib.request.Request`` strips the ``URL:`` and dials what follows:
    the redirect was followed to ``/inner`` on loopback.
    """

    base, hits, _file_url = site

    with pytest.raises(webtools.UnsupportedURL):
        webtools._http_get(base + "/wrapped-http", timeout=5)

    assert hits == ["/wrapped-http"]  # "/inner" was never asked for


@pytest.mark.parametrize("path", ["/file-angled", "/angled-http"])
def test_a_location_in_angle_brackets_is_a_path_on_the_host_that_sent_it(site, path):
    """``<...>`` is no scheme to ``urljoin``: it stays on the host, as before.
    The bracket is asked for as its escape (R10-REV-6)."""

    base, hits, _file_url = site

    body, final, _content_type = webtools._http_get(base + path, timeout=5)

    assert body == b"inner-page" and SECRET not in final
    assert final.startswith(base + "/%3C")
    assert len(hits) == 2 and hits[1].startswith("/%3C")


def test_a_redirect_to_http_is_followed_as_before(site):
    base, hits, _file_url = site

    body, final, _content_type = webtools._http_get(base + "/onward", timeout=5)

    assert body == b"inner-page"
    assert final == base + "/landed"
    assert hits == ["/onward", "/landed"]


def test_a_first_url_of_another_scheme_is_refused(site):
    _base, hits, file_url = site

    for url in (
        file_url,
        "data:text/plain," + SECRET,
        "ftp://public.example/x",
        # A scheme without its two slashes names no host to dial.
        "http:public.example/x",
        "https:/public.example/x",
        " http://public.example/x",
    ):
        with pytest.raises(webtools.UnsupportedURL):
            webtools._require_http(url)
        with pytest.raises(webtools.UnsupportedURL):
            webtools.guard_url(url)
    for url in (file_url, "data:text/plain," + SECRET, "ftp://public.example/x"):
        with pytest.raises(webtools.UnsupportedURL):
            webtools._http_get(url, timeout=5)
    assert hits == []


def test_a_scheme_is_http_in_either_case(site):
    base, hits, _file_url = site

    body, _final, _content_type = webtools._http_get(
        "HTTP" + base[4:] + "/landed", timeout=5
    )

    assert body == b"inner-page"
    assert hits == ["/landed"]


@pytest.mark.parametrize("pinned", [False, True])
def test_the_opener_has_no_handler_for_a_file(site, pinned):
    """Whatever builds the request, this opener reads no file and dials no FTP."""

    _base, _hits, file_url = site
    pin = ("public.example", (_PUBLIC,)) if pinned else None

    with webtools._pinned(pin):
        opener = webtools._no_redirect_opener()
    for url in (file_url, "data:text/plain," + SECRET, "ftp://public.example/x"):
        with pytest.raises(webtools.UnsupportedURL):
            opener.open(urllib.request.Request(url), timeout=5)


def test_the_guard_other_modules_call_refuses_another_scheme(site):
    """``guard_url`` is what the endpoint probe and the MCP client ask."""

    _base, _hits, file_url = site

    for url in (file_url, "ftp://public.example/health", "URL:http://public.example/"):
        with pytest.raises(webtools.UnsupportedURL):
            webtools.guard_url(url)


def test_a_chain_of_redirects_is_followed_five_times_and_no_further(site, tmp_path):
    """Every hop is checked and dialled, so the chain has an end the server
    does not choose: the first request and five redirects. The one test of
    that end asks for it with a bound of its own, and none asked what the
    bound of a fetch is, or of a download, which has its own."""

    base, hits, _file_url = site

    with pytest.raises(RuntimeError):
        webtools._http_get(base + "/again", timeout=5)

    assert hits == ["/again"] * 6

    del hits[:]
    with pytest.raises(RuntimeError):
        webtools.web_download(base + "/again", tmp_path / "kept.bin", timeout=5)

    assert hits == ["/again"] * 6
    assert not (tmp_path / "kept.bin").exists()
