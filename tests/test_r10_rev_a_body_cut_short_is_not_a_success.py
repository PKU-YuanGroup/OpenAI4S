"""R10-REV-2: a response that ends before its ``Content-Length`` is an error.

``http.client`` hands back what arrived when a connection closes early and
says nothing ("it might break compatibility", its source says of raising).
``requests`` raised. Until 1.0.3 a fetch went through ``requests`` wherever it
was installed, and a download cut in half failed there; with every checked
request sent by the standard library (R1-NET-4), the half came back as a
success beside ``requests`` too, and ``web_download`` put it in place of the
file that was there. Without ``requests`` it always had.

So the two readers of a body ask the response, when it ends, whether it still
expected more.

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
WHOLE = b"0123456789" * 20_000
GOOD = b"the file that was there before"


class _Server:
    """Answers ``/whole`` with the body it declares, ``/cut`` with half of
    it, ``/cut-by-one`` with all but its last byte, ``/chunked`` in chunks,
    ``/cut-chunked`` with the first chunk only, and ``/undeclared`` with no
    length at all, closing when it is done."""

    def __init__(self) -> None:
        outer = self
        self.seen: list[str] = []

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - the stdlib's name
                outer.seen.append(f"{self.command} {self.path}")
                head = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\n"
                half = WHOLE[: len(WHOLE) // 2]
                if self.path in ("/whole", "/cut", "/cut-by-one"):
                    head += b"Content-Length: %d\r\n" % len(WHOLE)
                    body = {"/whole": WHOLE, "/cut": half}.get(self.path, WHOLE[:-1])
                elif self.path in ("/chunked", "/cut-chunked"):
                    head += b"Transfer-Encoding: chunked\r\n"
                    body = b"%x\r\n%s\r\n" % (len(half), half)
                    if self.path == "/chunked":
                        body += body + b"0\r\n\r\n"
                else:
                    body = WHOLE
                self.wfile.write(head + b"Connection: close\r\n\r\n")
                if self.command != "HEAD":
                    self.wfile.write(body)
                self.close_connection = True

            do_HEAD = do_GET  # noqa: N815 - the stdlib's name

            def log_message(self, *_args: object) -> None:
                return None

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def url(self, path: str) -> str:
        return f"http://files.example:{self.port}{path}"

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
    are run because ``requests`` beside it is where 1.0.2 refused the half."""
    if request.param == "without requests":
        monkeypatch.setitem(sys.modules, "requests", None)
    else:
        pytest.importorskip("requests")
    return request.param


def test_a_body_that_arrives_whole_is_returned(server, client):
    body, _url, _type = webtools._http_get(server.url("/whole"), timeout=5)
    assert body == WHOLE

    body, _url, _type = webtools._http_get(server.url("/chunked"), timeout=5)
    assert body == WHOLE

    body, _url, _type = webtools._http_get(server.url("/undeclared"), timeout=5)
    assert body == WHOLE, "a body with no declared length ends where it ends"


def test_a_body_cut_short_is_an_error_of_the_fetch(server, client):
    with pytest.raises(webtools.ResponseCutShort) as refused:
        webtools._http_get(server.url("/cut"), timeout=5)

    assert str(len(WHOLE) // 2) in str(refused.value)
    assert str(len(WHOLE)) in str(refused.value)
    with pytest.raises(webtools.ResponseCutShort):
        webtools.web_fetch(server.url("/cut"), fmt="html", timeout=5)


def test_a_body_one_byte_short_is_cut_short_too(server, client, tmp_path):
    with pytest.raises(webtools.ResponseCutShort) as refused:
        webtools._http_get(server.url("/cut-by-one"), timeout=5)

    assert f"after {len(WHOLE) - 1} bytes" in str(refused.value)
    assert f"declared {len(WHOLE)}" in str(refused.value)
    with pytest.raises(webtools.ResponseCutShort):
        webtools.web_download(server.url("/cut-by-one"), tmp_path / "x.bin", timeout=5)
    assert list(tmp_path.iterdir()) == []


def test_a_chunked_body_cut_short_is_one_as_it_was(server, client):
    """The client checks that itself; nothing here changed it."""
    import http.client

    with pytest.raises(http.client.IncompleteRead):
        webtools._http_get(server.url("/cut-chunked"), timeout=5)


def test_a_head_declares_a_length_and_sends_no_body(server, client):
    body, _url, _type = webtools._http_get(server.url("/whole"), method="HEAD")
    assert body == b""
    assert webtools.web_probe(server.url("/whole"))["exists"] is True


def test_a_download_cut_short_leaves_the_file_that_was_there(server, client, tmp_path):
    kept = tmp_path / "checkpoint.bin"
    kept.write_bytes(GOOD)

    with pytest.raises(webtools.ResponseCutShort):
        webtools.web_download(server.url("/cut"), kept, timeout=5)

    assert kept.read_bytes() == GOOD
    assert sorted(path.name for path in tmp_path.iterdir()) == ["checkpoint.bin"]


def test_a_download_that_arrives_whole_replaces_it(server, client, tmp_path):
    kept = tmp_path / "checkpoint.bin"
    kept.write_bytes(GOOD)

    result = webtools.web_download(server.url("/whole"), kept, timeout=5)

    assert result["bytes"] == len(WHOLE)
    assert kept.read_bytes() == WHOLE


def test_a_declared_size_that_does_not_match_is_still_named_first(
    server, client, tmp_path
):
    """``expected_size`` refused the half before this did, by its own name."""
    with pytest.raises(webtools.DownloadIntegrityError, match="expected_size"):
        webtools.web_download(
            server.url("/cut"),
            tmp_path / "x.bin",
            timeout=5,
            expected_size=len(WHOLE),
        )


def test_a_reader_that_declares_nothing_is_read_to_its_end():
    """What is asked of a reader is ``length``, as ``http.client`` keeps it.
    A reader without one, or with one that is no number, is not refused."""
    import io

    assert webtools._read_capped(io.BytesIO(WHOLE), len(WHOLE)) == WHOLE

    class _Mock(io.BytesIO):
        length = object()

    assert webtools._read_capped(_Mock(WHOLE), len(WHOLE)) == WHOLE
