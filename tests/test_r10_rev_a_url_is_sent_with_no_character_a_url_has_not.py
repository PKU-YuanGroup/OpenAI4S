"""R10-REV-6: a request is sent with no character a URL has no use for.

RFC 3986 gives a URL no ``"``, ``<``, ``>``, ``\\``, ``^``, `````, ``{``,
``|`` or ``}``, and people type them all the same: an old DOI is written
``...35:4<425::AID-JBM3>3.0.CO;2-G``, a query ``?fields={a,b}`` or ``?q=a|b``.
``requests`` wrote each as its escape before it sent a request. urllib sends
a URL as it is, and a server may answer 400 for one of these raw (Tomcat
does, by default).

So where ``requests`` is installed such a URL went out escaped, until every
checked request moved to the standard library (R1-NET-4): from then on it
went out raw, there too. A URL was already rewritten for a space or a
character outside ASCII (R1-NET-8), with these escaped on the way; now it is
rewritten for these as well, and they reach a server as they did beside
``requests``, on every install.

Nothing here reaches the network: the name is answered by the test with a
public address, and the connection for that address is made to a server of
this machine instead.
"""

from __future__ import annotations

import errno
import http.server
import ipaddress
import socket
import sys
import threading

import pytest

from openai4s import webtools

#: A public address as far as ``ipaddress`` is concerned; never dialled here.
PUBLIC = "93.184.216.34"

#: Each character, and the escape ``requests`` sent it as.
ESCAPED = {
    '"': "%22",
    "<": "%3C",
    ">": "%3E",
    "\\": "%5C",
    "^": "%5E",
    "`": "%60",
    "{": "%7B",
    "|": "%7C",
    "}": "%7D",
}


class _Server:
    """Records the target of every request line, as it arrived. ``/go``
    answers with a redirect to ``location``; every other path with a page."""

    def __init__(self) -> None:
        outer = self
        self.seen: list[str] = []
        self.location = "/"

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
                outer.seen.append(self.path)
                if self.path == "/go":
                    self.send_response(302)
                    self.send_header("Location", outer.location)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"<html><body>page</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_HEAD = do_GET  # noqa: N815 - the stdlib's name

            def log_message(self, *_args: object) -> None:
                return None

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, target: str) -> str:
        return f"http://files.example:{self.port}{target}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def server(monkeypatch):
    """The server, reached the way a checked request reaches a public host:
    ``files.example`` resolves to ``PUBLIC`` and that address is pinned."""
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "files.example":
            host = PUBLIC
        try:
            ipaddress.ip_address(str(host))
        except ValueError:
            # No other name is answered, and none is asked of a resolver.
            raise socket.gaierror(socket.EAI_NONAME, "not answered by the test")
        return real(host, port, *args, **kwargs)

    connect = socket.create_connection

    def dial(address, *args, **kwargs):
        host, port = str(address[0]), int(address[1])
        if host == PUBLIC:
            host = "127.0.0.1"
        if not ipaddress.ip_address(host).is_loopback:
            raise OSError(errno.ENETUNREACH, "refused by the test: not this machine")
        return connect((host, port), *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "create_connection", dial)
    made = _Server()
    yield made
    made.close()


@pytest.fixture(params=["without requests", "beside requests"])
def client(request, monkeypatch):
    """A checked request is sent by the standard library either way; both
    are run because beside ``requests`` is where 1.0.2 sent the escapes."""
    if request.param == "without requests":
        monkeypatch.setitem(sys.modules, "requests", None)
    else:
        pytest.importorskip("requests")
    return request.param


@pytest.mark.parametrize("character", sorted(ESCAPED))
def test_each_is_sent_as_its_escape_in_a_path_and_in_a_query(character, server, client):
    typed = server.url(f"/a{character}b?q=x{character}y")
    escape = ESCAPED[character]

    body, final, _type = webtools._http_get(typed, timeout=5)

    assert server.seen == [f"/a{escape}b?q=x{escape}y"]
    assert body.startswith(b"<html>")
    assert final == server.url(f"/a{escape}b?q=x{escape}y")


def test_a_doi_written_with_angle_brackets_reaches_the_server_escaped(server, client):
    doi = "/10.1002/(SICI)1097-4636(199705)35:4<425::AID-JBM3>3.0.CO;2-G"

    webtools.web_fetch(server.url(doi), fmt="html", timeout=5)

    assert server.seen == [
        "/10.1002/(SICI)1097-4636(199705)35:4%3C425::AID-JBM3%3E3.0.CO;2-G"
    ]


def test_a_probe_and_a_download_send_the_same(server, client, tmp_path):
    assert webtools.web_probe(server.url("/a|b"), timeout=5)["exists"] is True
    webtools.web_download(server.url("/c{d}"), tmp_path / "x.bin", timeout=5)

    assert server.seen == ["/a%7Cb", "/c%7Bd%7D"]


def test_so_is_a_redirect_that_names_one(server, client):
    server.location = "/found?fields={a,b}|c"

    webtools._http_get(server.url("/go"), timeout=5)

    assert server.seen == ["/go", "/found?fields=%7Ba,b%7D%7Cc"]


def test_what_a_url_is_written_with_is_sent_as_typed(server, client):
    """The reserved characters, an escape that is there, and a ``%`` that
    begins none: ``requests`` wrote that one ``%25``, and here it is left."""
    for target in (
        "/a[1]?b=(c)&d=e;f,g'h!i*j+k$l~m@n:o",
        "/escaped%20already?q=%7Bx%7D&r=%41",
        "/100%?q=%zz",
        "/plain?q=1",
    ):
        del server.seen[:]
        webtools._http_get(server.url(target), timeout=5)
        assert server.seen == [target]


def test_a_url_rewritten_for_one_is_rewritten_as_for_a_space():
    """One rewrite, whichever character it is made for (R1-NET-8)."""
    assert (
        webtools.first_request("HTTP://Plain.Example/a<b")
        == "http://Plain.Example/a%3Cb"
    )
    assert (
        webtools.first_request("HTTP://Plain.Example/a b")
        == "http://Plain.Example/a%20b"
    )
    # An escape that is there, and a ``%`` that begins none, stay as typed.
    assert (
        webtools.first_request("http://plain.example/a%20b<c>?q=100%&r=%zz")
        == "http://plain.example/a%20b%3Cc%3E?q=100%&r=%zz"
    )
    # And a URL with none of them is the URL that was typed.
    assert (
        webtools.first_request("HTTP://Plain.Example/a?") == "HTTP://Plain.Example/a?"
    )


@pytest.mark.parametrize(
    "typed",
    [
        "http://plain.example/a<b>",
        "http://plain.example/?q={x}|y",
        "http://plain.example:8443/a\\b",
        "http://PLAIN.example/a^b`c",
    ],
)
def test_the_host_a_rule_is_asked_about_is_the_host_that_was_typed(typed):
    plain = typed.translate({ord(ch): None for ch in ESCAPED})

    assert webtools.rule_target(typed) == webtools.rule_target(plain)
    assert webtools.also_asked(typed)[:1] == webtools.also_asked(plain)[:1]


@pytest.mark.parametrize(
    "typed",
    [
        # The authority is not rewritten: what was refused for it is refused.
        "http://127.0.0.1:8760\\@files.example/x",
        "http://files.example\\@127.0.0.1/x",
        "http://files.example<x>/y",
        "http://files.example|127.0.0.1/y",
        "http://files.example{}/y",
    ],
)
def test_one_in_the_host_is_not_escaped_and_the_url_is_not_requested(
    typed, server, client
):
    with pytest.raises((webtools.UnsupportedURL, webtools.SSRFBlocked, OSError)):
        webtools.web_fetch(typed, timeout=3)

    assert server.seen == []
    request = webtools.first_request(typed)
    assert request.split("/")[2] == typed.split("/")[2]
