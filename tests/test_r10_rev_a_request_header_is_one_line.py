"""R10-REV-5: a request header written over more than one line is not sent.

``web_fetch``, ``web_probe`` and ``web_download`` take a ``user_agent`` from
their caller. ``http.client`` refuses a line break in a header unless a space
or a tab follows it, the retired way of folding one header over two lines,
and sends such a break as it stands: ``agent\\r\\n\\tX-Injected: 1`` went out
as a ``User-Agent`` line and a second line a lenient server may read as a
header of its own. ``requests`` refuses any line break in a header, and
carried these requests wherever it was installed until every checked one went
to the standard library (R1-NET-4). The same fold in ``Host`` is refused
where the port is read (R9-PORT-1).

Nothing here reaches the network: the name is answered by the test with a
public address, and the connection for that address is made to a server of
this machine instead.
"""

from __future__ import annotations

import errno
import ipaddress
import socket
import socketserver
import sys
import threading

import pytest

from openai4s import webtools

#: A public address as far as ``ipaddress`` is concerned; never dialled here.
PUBLIC = "93.184.216.34"

MORE_THAN_ONE_LINE = [
    "agent\r\n\tX-Injected: 1",
    "agent\r\n X-Injected: 1",
    "agent\n\tX-Injected: 1",
    "agent\r\tX-Injected: 1",
    "agent\r\nX-Injected: 1",
    "agent\n",
]


class _Lines(socketserver.StreamRequestHandler):
    """Keeps the lines of each request as they arrived, and answers 200."""

    def handle(self) -> None:
        lines: list[bytes] = []
        while True:
            line = self.rfile.readline()
            if line in (b"\r\n", b"\n", b""):
                break
            lines.append(line.rstrip(b"\r\n"))
        self.server.requests.append(lines)  # type: ignore[attr-defined]
        self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n")
        self.wfile.write(b"Connection: close\r\n\r\n")
        if not lines[0].startswith(b"HEAD"):
            self.wfile.write(b"ok")


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    monkeypatch.setitem(sys.modules, "requests", None)
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "plain.example":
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
    made = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Lines)
    made.daemon_threads = True
    made.requests = []  # type: ignore[attr-defined]
    made.url = f"http://plain.example:{made.server_address[1]}/x"  # type: ignore[attr-defined]
    threading.Thread(target=made.serve_forever, daemon=True).start()
    yield made
    made.shutdown()
    made.server_close()


@pytest.mark.parametrize("agent", MORE_THAN_ONE_LINE)
def test_a_user_agent_of_more_than_one_line_is_refused(agent, server, tmp_path):
    with pytest.raises(ValueError, match="line break"):
        webtools.web_fetch(server.url, user_agent=agent, timeout=3)
    with pytest.raises(ValueError, match="line break"):
        webtools.web_probe(server.url, user_agent=agent, timeout=3)
    with pytest.raises(ValueError, match="line break"):
        webtools.web_download(server.url, tmp_path / "x", user_agent=agent, timeout=3)

    assert server.requests == [], "nothing is sent for it"
    assert not (tmp_path / "x").exists()


def test_so_is_any_header_a_caller_hands_the_fetch(server):
    with pytest.raises(ValueError, match="line break"):
        webtools._http_get(server.url, headers={"X-Thing": "a\r\n b"}, timeout=3)
    with pytest.raises(ValueError, match="line break"):
        webtools._http_get(server.url, headers={"X-Thing\r\n X": "a"}, timeout=3)

    assert server.requests == []


def test_a_user_agent_of_one_line_is_sent_as_it_was_written(server):
    agent = "openai4s-skill/1.0 (mailto:someone@example.org; polite pool)"

    assert (
        webtools.web_fetch(server.url, user_agent=agent, timeout=3)["content"] == "ok"
    )
    assert webtools.web_probe(server.url, user_agent=agent, timeout=3)["exists"]

    assert len(server.requests) == 2
    for lines in server.requests:
        assert f"User-Agent: {agent}".encode() in lines
