"""R1-NET-3: under egress mode ``ask`` every redirect hop of a Host fetch is asked about.

The agent's ``web_fetch`` / ``web_download`` raise the domain approval card for
the host they name (G-87). The Host then follows redirects itself
(``webtools._open_guarded_response``), and each hop passed
``egress.check_url`` -- which acts only in ``allowlist`` mode. So under the
default ``ask`` mode a listed or approved host answering 302 handed the
request to any other host with no card and no refusal: ``doi.org`` (listed)
to an unlisted publisher, or an open redirector on a listed domain to
anywhere.

Pinned here against two local HTTP servers whose names are made to resolve
to loopback (no outside host is contacted): a hop to an unlisted host is
refused unattended, naming that host, before it is reached; attended, the
card names that host and the hop goes on only once approved; a hop to a
listed host needs no card; the verify_dois / web_fetch_many fixed-host
fetch refuses such a hop the way it refuses a first request.
"""

from __future__ import annotations

import http.server
import socket
import threading
import time

import pytest

from openai4s import egress
from openai4s.config import Config

_REAL_GETADDRINFO = socket.getaddrinfo


class _Server:
    """One loopback HTTP server: `/go` redirects to `target`, anything else is 200."""

    def __init__(self, target: str = "") -> None:
        self.hits: list[str] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib name
                outer.hits.append(self.path)
                if self.path.startswith("/go") and outer.target:
                    self.send_response(302)
                    self.send_header("Location", outer.target)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b'{"reached": "' + self.path.encode() + b'"}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):  # noqa: D401 - quiet
                return

        self.target = target
        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    """Ask mode, two named loopback servers, a real dispatcher and real fetch."""

    from openai4s.host_dispatch import build_dispatcher

    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    # The stub names resolve to loopback, which the SSRF guard would refuse.
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "1")
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("no_proxy", "*")

    def resolve(host, *args, **kwargs):
        if isinstance(host, str) and host.endswith(".example"):
            return _REAL_GETADDRINFO("127.0.0.1", *args, **kwargs)
        return _REAL_GETADDRINFO(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    unlisted = _Server()
    listed_too = _Server()
    disp = build_dispatcher(Config(data_dir=tmp_path / "data"))
    egress.attach_settings_store(disp.store)
    egress.reset_grants()
    # `listed.example` stands for a host in an enabled category.
    egress.grant_domain("listed.example")
    egress.grant_domain("also-listed.example")
    first = _Server()
    try:
        yield {
            "disp": disp,
            "first": first,
            "unlisted": unlisted,
            "listed_too": listed_too,
        }
    finally:
        for server in (first, unlisted, listed_too):
            server.close()
        egress.attach_settings_store(None)
        egress.reset_grants()
        disp.store.close()


def _start_url(world, target: str) -> str:
    world["first"].target = target
    return f"http://listed.example:{world['first'].port}/go"


def _to_unlisted(world) -> str:
    return f"http://unlisted.example:{world['unlisted'].port}/secret"


def test_unattended_a_redirect_to_an_unlisted_host_is_refused_before_it_is_reached(
    world,
):
    disp = world["disp"]
    disp.frame_id = "frame-redirect-unattended"
    url = _start_url(world, _to_unlisted(world))
    result = disp("web_fetch", [{"url": url, "format": "json"}])
    assert world["first"].hits == ["/go"]
    assert world["unlisted"].hits == []
    assert "error" in result, result
    assert "'unlisted.example'" in result["error"]
    assert "Settings -> Network" in result["error"]
    asked = disp.store.list_permission_requests(
        root_frame_id="frame-redirect-unattended"
    )
    assert [(r["tool"], r["target"], r["state"]) for r in asked] == [
        ("request_network_access", "unlisted.example", "denied")
    ]


def test_a_download_redirected_to_an_unlisted_host_is_refused_too(world, tmp_path):
    disp = world["disp"]
    disp.frame_id = "frame-redirect-download"
    # The download itself is allowed by a standing rule; only the hop asks.
    disp.store.set_permission_rule(
        scope="conversation",
        scope_id="frame-redirect-download",
        tool="web_download",
        pattern="*",
        decision="allow",
    )
    url = _start_url(world, _to_unlisted(world))
    result = disp("web_download", [{"url": url, "path": "got.json"}])
    assert world["first"].hits == ["/go"]
    assert world["unlisted"].hits == []
    assert "error" in result and "'unlisted.example'" in result["error"], result


def test_web_fetch_many_urls_refuse_the_redirect_per_url(world):
    """Each URL is a nested web_fetch envelope, so its hops are decided there."""

    disp = world["disp"]
    disp.frame_id = "frame-redirect-many"
    url = _start_url(world, _to_unlisted(world))
    result = disp("web_fetch_many", [{"urls": [url]}])
    assert world["unlisted"].hits == []
    rows = result.get("results") or []
    assert len(rows) == 1, result
    assert "unlisted.example" in str(rows[0].get("error") or ""), rows[0]


def test_attended_the_card_names_the_redirect_host_and_approval_lets_it_go_on(world):
    from openai4s.permissions import broker

    disp = world["disp"]
    disp.frame_id = "frame-redirect-card"
    events: list[dict] = []
    broker().register_channel("frame-redirect-card", events.append)
    try:
        url = _start_url(world, _to_unlisted(world))
        out: dict = {}
        worker = threading.Thread(
            target=lambda: out.setdefault(
                "result", disp("web_fetch", [{"url": url, "format": "json"}])
            )
        )
        worker.start()
        for _ in range(500):
            if any(e.get("type") == "await_permission" for e in events):
                break
            time.sleep(0.01)
        cards = [e for e in events if e.get("type") == "await_permission"]
        assert [(c["tool"], c["target"]) for c in cards] == [
            ("request_network_access", "unlisted.example")
        ]
        # Asked before it is reached.
        assert world["unlisted"].hits == []
        decided = broker().resolve_result(
            cards[0]["decision_id"],
            allow=True,
            scope="once",
            store=disp.store,
            root_frame_id="frame-redirect-card",
        )
        assert decided["ok"] is True
        worker.join(timeout=15)
        result = out["result"]
        assert "error" not in result, result
        assert result["json"] == {"reached": "/secret"}
        assert world["unlisted"].hits == ["/secret"]
    finally:
        broker().unregister_channel("frame-redirect-card")


def test_a_redirect_to_a_listed_host_needs_no_card(world):
    disp = world["disp"]
    disp.frame_id = "frame-redirect-listed"
    target = f"http://also-listed.example:{world['listed_too'].port}/page"
    result = disp("web_fetch", [{"url": _start_url(world, target), "format": "json"}])
    assert "error" not in result, result
    assert result["json"] == {"reached": "/page"}
    assert (
        disp.store.list_permission_requests(root_frame_id="frame-redirect-listed") == []
    )


def test_the_fixed_host_fetch_refuses_a_redirect_to_an_unlisted_host(world):
    """verify_dois / web_fetch_many(dois) never ask; a hop they would not
    have been allowed to start at is refused, not followed."""

    from openai4s import webtools
    from openai4s.tools.literature import _fixed_host_fetch

    class Runtime:
        def fetch_web(self, url, **options):
            return webtools.web_fetch(url, **options)

    fetch = _fixed_host_fetch(Runtime())
    url = _start_url(world, _to_unlisted(world))
    try:
        result = fetch(url, fmt="json", timeout=10)
    except egress.EgressBlocked as error:
        result = {"error": str(error)}
    assert world["unlisted"].hits == []
    assert "error" in result and "unlisted.example" in result["error"], result
