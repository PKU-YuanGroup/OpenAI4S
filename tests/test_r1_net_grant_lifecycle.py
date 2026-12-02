"""R1-NET-12: one host is one grant, however it is spelled, for its whole life.

A network grant is keyed by host name in three places: the process-wide
grant an approved ``request_network_access`` adds (``egress.grant_domain``),
the saved ``request_network_access`` rule a card answered "for this session"
or wider leaves, and the lookups that read them (the Host's ``ask_host``,
the kernel egress proxy's ``policy_decision``, the revoke route). A trailing
dot, upper case and an explicit default port already came to the same key.
An internationalised name did not: ``bücher.example`` and its wire form
``xn--bcher-kva.example`` were two grants and two rows, revoking one left
the other, and a grant of the Unicode spelling never covered the kernel
proxy, which only ever sees the ASCII name a client dials. A saved rule kept
the spelling the agent happened to use, so ``Example.COM.`` remembered for
a session did not answer the next ask about ``example.com``.

Pinned here: each spelling gives one grant, one row and one revoke, through
the routes Settings -> Network uses. And the whole life of one grant, from a
kernel that keeps running: granted for the session, used, listed, revoked
row by row, and the very next fetch from that same kernel is refused --
nothing is served from an allow the kernel-side client or the Host kept.
Offline: the host's name resolves through a stub to a public address that is
dialled at a loopback server of the test's own.
"""

from __future__ import annotations

import http.server
import socket
import sys
import threading

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.security import egress_proxy
from openai4s.server import gateway as gateway_mod

_REAL_GETADDRINFO = socket.getaddrinfo
_REAL_CREATE_CONNECTION = socket.create_connection
#: Public as far as the SSRF guard is concerned; redirected to loopback.
_PUBLIC = "1.1.1.1"


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")
    config = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    hub = _Hub()
    runner = gateway_mod.SessionRunner(config, hub, start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(config, hub, runner))
    egress.attach_settings_store(runner.store)
    egress.reset_grants()
    try:
        yield config, runner.store, handler
    finally:
        egress.reset_grants()
        egress.attach_settings_store(None)


def _call(handler, method, path):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


def _rows(handler) -> list[dict]:
    code, body = _call(handler, "GET", "/network/settings")
    assert code == 200
    return [g for g in body["grants"] if g["scope"] != "once"]


def _dispatcher(config, frame_id):
    from openai4s.host_dispatch import build_dispatcher

    disp = build_dispatcher(config)
    disp.frame_id = frame_id
    return disp


# --------------------------------------------------------------------------- #
#  One host, however it is spelled
# --------------------------------------------------------------------------- #

_SPELLINGS = {
    "trailing dot": ("example.com", ["example.com.", "Example.COM."]),
    "upper case": ("example.com", ["EXAMPLE.COM", "Example.Com"]),
    "default port": ("example.com", ["example.com:443", "https://example.com:443/"]),
    "idn": (
        "xn--bcher-kva.example",
        ["bücher.example", "BÜCHER.example.", "XN--BCHER-KVA.example"],
    ),
}


@pytest.mark.parametrize("case", sorted(_SPELLINGS))
def test_every_spelling_of_a_host_is_one_process_grant_one_row_one_revoke(daemon, case):
    _config, _store, handler = daemon
    canonical, spellings = _SPELLINGS[case]
    for granted in [canonical, *spellings]:
        assert egress.grant_domain(granted) == canonical, granted
    assert [(g["host"], g["scope"]) for g in _rows(handler)] == [(canonical, "process")]
    # The Host tools and the kernel proxy read the one grant, by any spelling
    # the request carries (a client dials the ASCII form).
    for spelled in [canonical, *spellings]:
        host = egress.domain_of(spelled)
        assert egress.ask_host(f"https://{host}/x") is None, spelled
    assert egress_proxy.policy_decision(canonical, 443).allowed
    # Revoked by any spelling (percent-encoded, as a browser sends it), once.
    from urllib.parse import quote

    for revoked_by in spellings:
        egress.grant_domain(canonical)
        code, body = _call(
            handler, "DELETE", "/network/grants/" + quote(revoked_by, safe="")
        )
        assert code == 200, revoked_by
        assert [g for g in body["grants"] if g["scope"] == "process"] == []
        assert egress.ask_host(f"https://{canonical}/x") == canonical
        assert not egress_proxy.policy_decision(canonical, 443).allowed


def test_a_session_rule_is_kept_under_the_host_it_names(daemon):
    """The card's "for this session" answer to ``request_network_access(domain=
    "Bücher.Example.")`` is the rule every later ask about that host reads."""

    config, store, handler = daemon
    disp = _dispatcher(config, "root-spelled")
    from openai4s.tools.registry import get_tool_by_host_method

    tool = get_tool_by_host_method("request_network_access")
    target = tool.permission_target({"domain": "Bücher.Example."})
    assert target == "xn--bcher-kva.example"
    # The card offers the target itself as the narrowest rule.
    store.set_permission_rule(
        scope="conversation",
        scope_id="root-spelled",
        tool="request_network_access",
        pattern=target,
        decision="allow",
    )
    assert disp("request_network_access", [{"domain": "Bücher.Example."}])["ok"]
    # One host in both rows: the process grant and the session's rule.
    assert {(g["host"], g["scope"]) for g in _rows(handler)} == {
        ("xn--bcher-kva.example", "process"),
        ("xn--bcher-kva.example", "session"),
    }
    # With the process grant revoked, the session rule still answers the
    # session's own asks about the host in any spelling, without a card.
    _call(handler, "DELETE", "/network/grants/xn--bcher-kva.example")
    for spelled in ("bücher.example", "XN--BCHER-KVA.EXAMPLE"):
        result = disp("request_network_access", [{"domain": spelled}])
        assert result.get("ok") is True, (spelled, result)
    rows = store.list_permission_requests(root_frame_id="root-spelled")
    assert rows == [], rows  # answered by the rule each time, never asked


# --------------------------------------------------------------------------- #
#  The whole life of one grant, from a kernel that keeps running
# --------------------------------------------------------------------------- #


@pytest.fixture
def site(monkeypatch):
    """``granted.example`` resolves to a public stub address dialled at loopback."""

    hits: list[str] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - stdlib name
            hits.append(self.path)
            body = b"granted-body"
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
    monkeypatch.setitem(sys.modules, "requests", None)

    def resolve(host, port_, *args, **kwargs):
        if host == "granted.example":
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
    try:
        yield f"http://granted.example:{port}/data", hits
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(5)


def test_a_revoked_grant_refuses_the_next_fetch_from_a_running_kernel(
    daemon, site, tmp_path
):
    from openai4s.kernel import Kernel

    config, store, handler = daemon
    url, hits = site
    disp = _dispatcher(config, "root-life")
    fetch = f"print(host.web_fetch({url!r}, format='text')['content'])"
    workdir = tmp_path / "work"
    workdir.mkdir()
    with Kernel(dispatcher=disp, cwd=str(workdir)) as kernel:
        # Before any grant: under `ask`, with no one attending, refused.
        before = kernel.execute(fetch, origin="system", cell_id="c0")
        assert before.get("error") and "granted.example" in str(before["error"])
        assert hits == []

        # The card answered "for this session", then the agent's request.
        store.set_permission_rule(
            scope="conversation",
            scope_id="root-life",
            tool="request_network_access",
            pattern="granted.example",
            decision="allow",
        )
        asked = kernel.execute(
            "print(host.request_network_access(domain='granted.example')['ok'])",
            origin="system",
            cell_id="c1",
        )
        assert not asked.get("error"), asked
        served = kernel.execute(fetch, origin="system", cell_id="c2")
        assert not served.get("error"), served
        assert "granted-body" in served["stdout"] and len(hits) == 1

        # Listed: the process grant and the session's rule, each revocable.
        rows = [g for g in _rows(handler) if g["host"] == "granted.example"]
        assert {g["scope"] for g in rows} == {"process", "session"}
        for row in rows:
            code, _ = _call(handler, row["revoke"]["method"], row["revoke"]["path"])
            assert code == 200, row
        assert [g for g in _rows(handler) if g["host"] == "granted.example"] == []

        # The same kernel, the very next fetch: refused, and nothing is dialled.
        after = kernel.execute(fetch, origin="system", cell_id="c3")
        assert after.get("error"), after
        assert "granted.example" in str(after["error"])
        assert len(hits) == 1
        assert not egress_proxy.policy_decision("granted.example", 443).allowed
