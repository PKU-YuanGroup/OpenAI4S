"""R1-NET-8: a URL with non-ASCII characters or a space is fetched, not refused.

``http.client`` refuses a space and any non-ASCII character in a request
target. The Host fetch handed it the URL as written, so
``https://zh.wikipedia.org/wiki/蛋白质`` failed with ``UnicodeEncodeError``
and a query with a space with ``InvalidURL`` before any request was made; a
redirect whose ``Location`` carried raw UTF-8 failed the same way on the next
hop. The optional ``requests`` transport quoted such URLs itself, so only the
standard-library branch -- the one a core install takes, and since R1-NET-4
the one every guarded hop takes -- was affected.

Driven against a loopback server (``OPENAI4S_ALLOW_PRIVATE_FETCH``), with
``requests`` hidden so the stdlib branch is the one under test.
"""

from __future__ import annotations

import http.server
import sys
import threading

import pytest

from openai4s import webtools


class _Server:
    def __init__(self) -> None:
        self.paths: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def _answer(self) -> None:
                outer.paths.append(self.path)
                if self.path == "/moved":
                    self.send_response(302)
                    # Raw UTF-8 bytes in the header, as many servers send it.
                    self.send_header(
                        "Location",
                        "/wiki/蛋白质?q=折叠 速率".encode("utf-8").decode("latin-1"),
                    )
                    self.end_headers()
                    return
                body = b"<html><body>ok</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(body)

            do_GET = _answer  # noqa: N815 - stdlib names
            do_HEAD = _answer  # noqa: N815

            def log_message(self, *_args):
                return

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setitem(sys.modules, "requests", None)
    running = _Server()
    try:
        yield running
    finally:
        running.close()


@pytest.mark.parametrize(
    ("written", "requested"),
    [
        ("/wiki/蛋白质", "/wiki/%E8%9B%8B%E7%99%BD%E8%B4%A8"),
        (
            "/search?q=蛋白质 折叠&n=5",
            "/search?q=%E8%9B%8B%E7%99%BD%E8%B4%A8%20%E6%8A%98%E5%8F%A0&n=5",
        ),
        ("/a b/c d.pdf", "/a%20b/c%20d.pdf"),
        ("/café", "/caf%C3%A9"),
    ],
)
def test_a_url_with_non_ascii_or_a_space_is_requested_percent_encoded(
    server, written, requested
):
    body, final, _ctype = webtools._http_get(server.base + written, timeout=5)

    assert body.startswith(b"<html>")
    assert server.paths == [requested]
    assert final == server.base + requested


def test_what_is_already_encoded_or_reserved_is_left_as_written(server):
    # An existing escape is not encoded twice; reserved characters keep
    # their meaning; an ASCII URL with no space, and none of the characters a
    # URL has no use for, is not touched at all.
    assert (
        webtools._ascii_url("https://example.org/a%20b/%E8%9B%8B?x=1&y=a+b#frag")
        == "https://example.org/a%20b/%E8%9B%8B?x=1&y=a+b#frag"
    )
    assert (
        webtools._ascii_url("https://example.org/蛋%20白?x=质&y=a+b;c=(1)#节 1")
        == "https://example.org/%E8%9B%8B%20%E7%99%BD?x=%E8%B4%A8&y=a+b;c=(1)#%E8%8A%82%201"
    )
    plain = "https://example.org/a;b(c)?d=[e]&f=g*h"
    assert webtools._ascii_url(plain) == plain
    # R10-REV-6: the characters a URL has no use for are escaped as a space
    # is, the way `requests` sent them, and the reserved ones stay.
    assert (
        webtools._ascii_url("https://example.org/a|b{c}?d=[e]")
        == "https://example.org/a%7Cb%7Bc%7D?d=[e]"
    )


def test_an_international_host_is_written_in_ascii_as_well(server):
    # R9-IDN-1. This used to assert that the host is left as written, "for
    # the client to encode". urllib does not encode it: the name went into
    # the Host header as it stood and the request failed or named no server
    # (test_r9_idn_a_fetch_dials_the_name_the_rules_read).
    assert (
        webtools._ascii_url("https://例子.测试/路径")
        == "https://xn--fsqu00a.xn--0zwm56d/%E8%B7%AF%E5%BE%84"
    )


def test_a_redirect_whose_location_carries_raw_utf8_is_followed(server):
    body, final, _ctype = webtools._http_get(server.base + "/moved", timeout=5)

    assert body.startswith(b"<html>")
    target = (
        "/wiki/%E8%9B%8B%E7%99%BD%E8%B4%A8?q=%E6%8A%98%E5%8F%A0%20%E9%80%9F%E7%8E%87"
    )
    assert server.paths == ["/moved", target]
    assert final == server.base + target


def test_a_probe_takes_such_a_url_too(server):
    result = webtools.web_probe(server.base + "/wiki/蛋白质", timeout=5)

    assert result.get("status") == 200, result
    assert server.paths == ["/wiki/%E8%9B%8B%E7%99%BD%E8%B4%A8"]
