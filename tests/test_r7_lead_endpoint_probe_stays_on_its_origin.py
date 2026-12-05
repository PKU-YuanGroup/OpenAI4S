"""R7-LEAD-4: an endpoint's readiness probe stays on the origin it probed.

``probe_ready`` checked the registered URL (the egress rules, then the
address check) and handed it to ``urllib.request.urlopen``, which follows a
redirect wherever it points. An endpoint's URL and its live route are the
agent's to choose, so an endpoint that answered its live route with
``Location: http://127.0.0.1:<port>/`` turned the probe's boolean into "does
that loopback port answer": the port scan the address check is there to
stop, one redirect later. The daemon's own managed endpoint, which is not
checked at all, could send the probe the same way.

And the opener read any scheme: a managed endpoint registered as
``ftp://127.0.0.1:<its port>`` was dialled as an FTP server.

Now the probe follows a redirect only to the origin it was sent to (the
same scheme, host and port, as urllib reads them), so ``/health`` to
``/health/`` still works, and it is sent to an ``http(s)`` URL or not at
all.

Offline: both services are on loopback, and "public.example" is one of them
behind a patched resolver.
"""

from __future__ import annotations

import http.server
import socket
import threading

import pytest

from openai4s.host.endpoints import probe_ready

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
#: Public as far as the address check is concerned; dialled at loopback.
_PUBLIC = "1.1.1.1"


def _serve(handler):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    return httpd, thread


@pytest.fixture
def services(monkeypatch):
    """``(outer, inner, inner_hits, dialled)``: the endpoint, and a stranger."""

    inner_hits: list[str] = []
    dialled: list[tuple] = []
    ports: dict[str, int] = {}

    class Inner(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            inner_hits.append(self.path)
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            return

    class Outer(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            outer, inner = ports["outer"], ports["inner"]
            target = {
                "/to-inner": f"http://127.0.0.1:{inner}/health",
                "/to-other-port": f"http://public.example:{inner}/health",
                "/to-ftp": f"ftp://127.0.0.1:{inner}/x",
                "/to-userinfo": f"http://public.example:{outer}@127.0.0.1:{inner}/h",
                "/to-escaped": f"http://127.0.0.1%3A{inner}/health",
                "/to-https-same": f"https://public.example:{outer}/health",
                "/to-ftp-same": f"ftp://public.example:{outer}/health",
                "/to-bracket": "http://[::1/health",
                "/to-slash": "/to-slash/",
                "/to-same": f"http://public.example:{outer}/health",
                "/to-same-own": f"http://127.0.0.1:{outer}/health",
                "/to-name": f"http://PUBLIC.Example:{outer}/health",
            }.get(self.path)
            self.send_response(307 if target else 200)
            if target:
                self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            return

    inner_httpd, inner_thread = _serve(Inner)
    outer_httpd, outer_thread = _serve(Outer)
    ports["inner"] = inner_httpd.server_address[1]
    ports["outer"] = outer_httpd.server_address[1]

    def resolve(host, port, *args, **kwargs):
        if str(host).lower() == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_PUBLIC, port))]
        return _REAL_GETADDRINFO(host, port, *args, **kwargs)

    def dial(address, *args, **kwargs):
        dialled.append(tuple(address[:2]))
        # R9-REV-1: a checked endpoint is dialled at the address the check
        # found for its name, and the daemon's own at the one it was given.
        if str(address[0]) in (_PUBLIC, "127.0.0.1"):
            return _REAL_CREATE_CONNECTION(("127.0.0.1", address[1]), *args, **kwargs)
        raise ConnectionRefusedError("test: never dial off loopback")

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "FTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    monkeypatch.setattr(socket, "create_connection", dial)
    try:
        yield ports["outer"], ports["inner"], inner_hits, dialled
    finally:
        for httpd, thread in ((inner_httpd, inner_thread), (outer_httpd, outer_thread)):
            httpd.shutdown()
            httpd.server_close()
            thread.join(5)


def test_a_registered_endpoint_that_answers_is_ready(services):
    outer, _inner, _hits, _dialled = services

    assert probe_ready(f"http://public.example:{outer}", "/health", 3) is True


STRANGERS = ["/to-inner", "/to-other-port", "/to-ftp", "/to-userinfo", "/to-escaped"]


@pytest.mark.parametrize("route", STRANGERS)
def test_a_redirect_to_another_origin_is_not_followed(services, route):
    outer, inner, inner_hits, dialled = services

    assert probe_ready(f"http://public.example:{outer}", route, 3) is False

    assert inner_hits == []
    assert [port for _host, port in dialled if port == inner] == []


@pytest.mark.parametrize("route", STRANGERS)
def test_the_daemons_own_endpoint_sends_the_probe_nowhere_else(services, route):
    """Its URL is not checked: it is the daemon's own port. Its redirect is."""

    outer, inner, inner_hits, dialled = services

    ready = probe_ready(f"http://127.0.0.1:{outer}", route, 3, own_port=outer)

    assert ready is False
    assert inner_hits == []
    assert [port for _host, port in dialled if port == inner] == []


@pytest.mark.parametrize("route", ["/to-https-same", "/to-ftp-same", "/to-bracket"])
def test_another_scheme_of_the_same_host_is_another_origin(services, route):
    """Nor is a location urllib cannot read followed anywhere."""

    outer, _inner, _hits, dialled = services

    assert probe_ready(f"http://public.example:{outer}", route, 3) is False

    assert dialled == [(_PUBLIC, outer)]


@pytest.mark.parametrize("route", ["/to-slash", "/to-same", "/to-name"])
def test_a_redirect_within_the_origin_is_followed_as_before(services, route):
    outer, _inner, inner_hits, _dialled = services

    assert probe_ready(f"http://public.example:{outer}", route, 3) is True
    assert inner_hits == []


@pytest.mark.parametrize("route", ["/to-slash", "/to-same-own"])
def test_the_daemons_own_endpoint_may_redirect_to_itself(services, route):
    outer, _inner, _hits, _dialled = services

    assert probe_ready(f"http://127.0.0.1:{outer}", route, 3, own_port=outer) is True


def test_a_probe_opens_no_file_of_this_machine(services, tmp_path):
    """Registered with its own port in a ``file:`` URL, the endpoint is unchecked.

    One answer for a file that exists and one that does not, as before: the
    probe is no way to ask which files the daemon's machine has.
    """

    outer, _inner, _hits, dialled = services
    (tmp_path / "there").write_text("x", encoding="utf-8")
    base = f"file://127.0.0.1:{outer}{tmp_path.as_posix()}"

    answers = [
        probe_ready(base, name, 3, own_port=outer) for name in ("there", "missing")
    ]

    assert answers == [False, False]
    assert dialled == []


@pytest.mark.parametrize("scheme", ["ftp", "FTP", "gopher", "data"])
def test_a_probe_is_sent_to_an_http_url_or_not_at_all(services, scheme):
    outer, _inner, _hits, dialled = services

    ready = probe_ready(f"{scheme}://127.0.0.1:{outer}", "/health", 3, own_port=outer)

    assert ready is False
    assert dialled == []


def test_the_scheme_is_http_in_either_case(services):
    outer, _inner, _hits, _dialled = services

    assert probe_ready(f"HTTP://127.0.0.1:{outer}", "/health", 3, own_port=outer)
