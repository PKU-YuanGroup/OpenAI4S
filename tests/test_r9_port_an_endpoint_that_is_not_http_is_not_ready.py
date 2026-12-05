"""R9-PORT-3: an endpoint the probe cannot talk HTTP to is not ready, not a raise.

``probe_ready`` reports a URL it may not open, or cannot, as "not ready": its
docstring says a refusal is not raised. It caught ``URLError``, ``OSError``
and ``ValueError``. ``http.client`` has errors of its own that are none of
the three (``HTTPException``), and urllib hands them on as they are:
``InvalidURL`` for a URL with a tab, a line break or a space in it, and
``BadStatusLine``, ``LineTooLong`` and "got more than 100 headers" for a
service that answers, and not in HTTP. So a probe ended in that error for an
endpoint registered under such a URL, and for one whose port is held by
something that is no HTTP server.

And a URL with a tab or a line break before its port was the daemon's own
endpoint to ``_is_own_managed_endpoint``, which reads the port as ``urlsplit``
does, with those characters dropped. The request then went to that port with
the characters in ``Host``: a tab, or a line folded in two. R9-PORT-1 says a
port that is not written in digits is not requested.

Found by the review of R9-PORT-2, which measured the raises.

Offline: every socket here is this file's own loopback listener.
"""

from __future__ import annotations

import socket
import threading

import pytest

from openai4s.host.endpoints import _is_own_managed_endpoint, probe_ready

OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"

#: What a port answers with when what holds it is no HTTP server.
NOT_HTTP = {
    "no_status_line": b"garbage\r\n\r\n",
    "a_status_that_is_no_number": b"HTTP/1.1 abc OK\r\n\r\n",
    "an_ssh_banner": b"SSH-2.0-OpenSSH_9.6\r\n",
    "a_page_with_no_status_line": b"<html>hi</html>",
    "a_status_line_without_end": b"HTTP/1.1 200 " + b"A" * 70000 + b"\r\n\r\n",
    "more_headers_than_are_read": (
        b"HTTP/1.1 200 OK\r\n"
        + b"".join(b"X-%d: 1\r\n" % number for number in range(150))
        + b"\r\n"
    ),
}


@pytest.fixture
def listener(monkeypatch):
    """Start a loopback listener that answers every connection with the
    bytes it is given; its port, and what it was sent."""

    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    started: list[socket.socket] = []

    def start(reply: bytes) -> tuple[int, list[bytes]]:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        started.append(server)
        received: list[bytes] = []

        def serve() -> None:
            while True:
                try:
                    connection, _address = server.accept()
                except OSError:
                    return
                with connection:
                    connection.settimeout(3)
                    try:
                        received.append(connection.recv(65536))
                        connection.sendall(reply)
                    except OSError:
                        pass

        threading.Thread(target=serve, daemon=True).start()
        return server.getsockname()[1], received

    yield start
    for server in started:
        server.close()


def test_an_endpoint_that_answers_in_http_is_ready_as_before(listener):
    port, received = listener(OK)

    assert probe_ready(f"http://127.0.0.1:{port}", "/health", 3, own_port=port) is True
    (request,) = received
    assert request.startswith(b"GET /health HTTP/1.1\r\n")
    assert f"\r\nHost: 127.0.0.1:{port}\r\n".encode() in request


@pytest.mark.parametrize("reply", list(NOT_HTTP))
def test_an_endpoint_that_does_not_answer_in_http_is_not_ready(listener, reply):
    port, received = listener(NOT_HTTP[reply])

    ready = probe_ready(f"http://127.0.0.1:{port}", "/health", 3, own_port=port)

    assert ready is False
    # It was asked: what came back is what makes it not ready.
    assert len(received) == 1


def _written(form: str, port: int) -> str:
    digits = str(port)
    return {
        "a_tab_in_the_port": f"http://127.0.0.1:{digits[:2]}\t{digits[2:]}",
        "a_line_feed_in_the_port": f"http://127.0.0.1:{digits[:2]}\n{digits[2:]}",
        "a_carriage_return_in_the_port": f"http://127.0.0.1:{digits[:2]}\r{digits[2:]}",
        "a_tab_in_the_host": f"http://127.0\t.0.1:{digits}",
        "a_tab_before_the_port": f"http://127.0.0.1:\t{digits}",
        "a_line_folded_before_the_port": f"http://127.0.0.1:\r\n\t{digits}",
        "a_line_feed_after_the_port": f"http://127.0.0.1:{digits}\n",
        "a_tab_in_the_path": f"http://127.0.0.1:{digits}/a\tb",
        "a_line_feed_in_the_path": f"http://127.0.0.1:{digits}/a\nb",
        "a_space_in_the_path": f"http://127.0.0.1:{digits}/a b",
    }[form]


#: The two a request was made for, on the endpoint's own port: ``int`` reads
#: the port past a tab, and a line break followed by a tab is a header
#: folded in two, which ``http.client`` sends.
WAS_REQUESTED = ["a_tab_before_the_port", "a_line_folded_before_the_port"]

#: Read as the daemon's own port with the characters dropped, and then
#: refused by ``http.client`` (``InvalidURL``, or its ``ValueError`` for a
#: header with a bare line feed): nothing was dialled.
WAS_NOT_SENT = [
    "a_tab_in_the_port",
    "a_line_feed_in_the_port",
    "a_carriage_return_in_the_port",
    "a_tab_in_the_host",
    "a_line_feed_after_the_port",
    "a_tab_in_the_path",
    "a_line_feed_in_the_path",
    "a_space_in_the_path",
]


@pytest.mark.parametrize("form", WAS_REQUESTED + WAS_NOT_SENT)
def test_a_url_with_a_tab_a_line_break_or_a_space_is_not_ready(listener, form):
    """With the port the daemon allocated, so nothing but the writing stands
    between the URL and a request."""

    port, received = listener(OK)

    ready = probe_ready(_written(form, port), "/health", 3, own_port=port)

    assert ready is False
    assert received == []


@pytest.mark.parametrize("form", WAS_REQUESTED + WAS_NOT_SENT[:5])
def test_a_tab_or_a_line_break_beside_the_host_is_not_the_daemons_own(form):
    """``urlsplit`` reads the port with them dropped; the opener sends them."""

    assert _is_own_managed_endpoint(_written(form, 1234), 1234) is False


def test_a_url_in_plain_characters_is_the_daemons_own_as_before():
    assert _is_own_managed_endpoint("http://127.0.0.1:1234", 1234) is True
    assert _is_own_managed_endpoint("http://127.0.0.1:1234/a/b", 1234) is True
    assert _is_own_managed_endpoint("http://localhost:1234/", 1234) is True


def test_a_live_route_with_a_tab_is_not_ready(listener):
    port, received = listener(OK)

    ready = probe_ready(f"http://127.0.0.1:{port}", "/he\talth", 3, own_port=port)

    assert ready is False
    assert received == []
