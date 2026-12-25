"""G-76: the host-side egress proxy that gives sandboxed Cells allowlisted HTTP(S).

Everything here is offline. The proxy's resolver and connector are injected:
an allowed host "resolves" to a public documentation-free address and the
connector routes that address to a listener on this machine, so the
assertions are about what the proxy decided and which address it dialled,
never about a real network.
"""

from __future__ import annotations

import base64
import http.server
import json
import logging
import socket
import threading
import urllib.error
import urllib.request

import pytest

from openai4s import egress
from openai4s.kernel.environment import EGRESS_PROXY_NAMES, egress_proxy_variables
from openai4s.security import egress_proxy as ep

PUBLIC = "93.184.216.34"


@pytest.fixture(autouse=True)
def _ask_mode(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    monkeypatch.delenv("OPENAI4S_ALLOW_FAKE_IP_DNS", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    yield
    egress.reset_grants()
    egress.attach_settings_store(None)


# --------------------------------------------------------------------------- #
#  Decision table
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("host", "port", "code"),
    [
        ("pypi.org", 443, "allowed"),
        ("files.pythonhosted.org", 443, "allowed"),
        ("PyPI.ORG.", 443, "allowed"),
        ("eutils.ncbi.nlm.nih.gov", 443, "allowed"),
        ("cran.r-project.org", 80, "allowed"),
        # Look-alikes: the boundary dot is required, a suffix is not a match.
        ("evilpypi.org", 443, "not_allowlisted"),
        ("pypi.org.evil.example", 443, "not_allowlisted"),
        ("ncbi.nlm.nih.gov.attacker.example", 443, "not_allowlisted"),
        ("example.com", 443, "not_allowlisted"),
        # Ports other than 80/443, even to an allowlisted host.
        ("pypi.org", 22, "port"),
        ("pypi.org", 8443, "port"),
        # Not a host name at all.
        ("pypi%2eorg", 443, "bad_host"),
        ("pypi.org@evil.example", 443, "bad_host"),
        ("pypі.org", 443, "bad_host"),
        ("", 443, "bad_host"),
        # IP literals are refused unless granted exactly.
        (PUBLIC, 443, "not_allowlisted"),
        ("127.0.0.1", 443, "not_allowlisted"),
        ("169.254.169.254", 80, "not_allowlisted"),
    ],
)
def test_the_decision_table_in_ask_mode(host, port, code):
    decision = ep.policy_decision(host, port)
    assert decision.code == code
    assert decision.allowed is (code == "allowed")


def test_allowlist_mode_decides_exactly_like_ask(monkeypatch):
    for mode in ("ask", "allowlist"):
        monkeypatch.setenv("OPENAI4S_EGRESS", mode)
        assert ep.policy_decision("pypi.org", 443).allowed
        assert ep.policy_decision("example.com", 443).code == "not_allowlisted"


def test_off_mode_refuses_everything_through_the_proxy(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    assert ep.policy_decision("pypi.org", 443).code == "egress_off"
    assert ep.expected_cell_network(
        {"mode": "auto", "backend": "macOS Seatbelt", "raw_network": False}
    ) == {"state": "none", "reason": "egress_off", "if_self_test_fails": "open"}


def test_network_disabled_refuses_everything(monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "0")
    assert ep.policy_decision("pypi.org", 443).code == "network_disabled"


def test_an_approved_domain_and_its_subdomains_become_reachable():
    assert ep.policy_decision("data.example.org", 443).code == "not_allowlisted"
    egress.grant_domain("example.org")
    assert ep.policy_decision("example.org", 443).allowed
    assert ep.policy_decision("data.example.org", 443).allowed
    assert ep.policy_decision("badexample.org", 443).code == "not_allowlisted"


def test_an_ip_literal_needs_an_exact_grant():
    egress.grant_domain("184.216.34")
    assert ep.policy_decision(PUBLIC, 443).code == "not_allowlisted"
    egress.grant_domain(PUBLIC)
    assert ep.policy_decision(PUBLIC, 443).allowed


class _Settings:
    def __init__(self, values):
        self.values = dict(values)

    def get_setting(self, key, default=None):
        return self.values.get(key, default)


def test_a_category_switched_off_on_the_network_page_is_refused():
    store = _Settings({egress.EGRESS_CATEGORIES_SETTING: json.dumps(["packages"])})
    egress.attach_settings_store(store)
    assert ep.policy_decision("pypi.org", 443).code == "not_allowlisted"
    assert ep.policy_decision("eutils.ncbi.nlm.nih.gov", 443).allowed
    assert "Package indexes" not in ep.reachable_summary()["categories"]


def test_the_stored_mode_is_read_per_request(monkeypatch):
    monkeypatch.delenv("OPENAI4S_EGRESS")
    store = _Settings({egress.EGRESS_MODE_SETTING: "off"})
    egress.attach_settings_store(store)
    assert ep.policy_decision("pypi.org", 443).code == "egress_off"
    store.values[egress.EGRESS_MODE_SETTING] = "allowlist"
    assert ep.policy_decision("pypi.org", 443).allowed


@pytest.mark.parametrize(
    "answers",
    [
        ["127.0.0.1"],
        ["10.0.0.7"],
        ["169.254.169.254"],  # cloud metadata
        ["100.100.100.200"],  # CGNAT metadata
        ["::1"],
        ["fe80::1"],
        ["fd00:ec2::254"],
        ["::ffff:10.0.0.1"],  # IPv4-mapped
        ["64:ff9b::7f00:1"],  # NAT64 of loopback
        ["2002:7f00:1::"],  # 6to4 of loopback
        ["224.0.0.1"],
        ["0.0.0.0"],
        [PUBLIC, "192.168.1.1"],  # one bad answer poisons the lookup
    ],
)
def test_private_answers_are_refused_after_resolution(answers):
    allowed = ep.policy_decision("pypi.org", 443)
    decision = ep.resolve_decision(allowed, 443, lambda host, port: answers)
    assert decision.code == "private_address"
    assert not decision.allowed


def test_a_public_answer_is_kept_for_the_connection():
    allowed = ep.policy_decision("pypi.org", 443)
    decision = ep.resolve_decision(allowed, 443, lambda host, port: [PUBLIC])
    assert decision.allowed and decision.addresses == (PUBLIC,)


def test_an_unresolvable_host_is_refused():
    def fail(host, port):
        raise socket.gaierror("no such host")

    allowed = ep.policy_decision("pypi.org", 443)
    assert ep.resolve_decision(allowed, 443, fail).code == "unresolvable"


def test_fake_ip_answers_follow_the_host_tools_rule(monkeypatch):
    allowed = ep.policy_decision("pypi.org", 443)
    fake = lambda host, port: ["198.18.0.9"]  # noqa: E731
    assert ep.resolve_decision(allowed, 443, fake).code == "private_address"
    monkeypatch.setenv("OPENAI4S_ALLOW_FAKE_IP_DNS", "1")
    assert ep.resolve_decision(allowed, 443, fake).allowed


def test_a_bound_host_only_skill_pauses_the_kernels_proxy(monkeypatch):
    from openai4s.server import skill_network_admission as sna

    class _Cap:
        mode = "host_only"
        declaration = "declared"

    class _Binding:
        skill_id = "demo-skill"
        capability = _Cap()

    monkeypatch.setattr(
        sna,
        "bindings_for",
        lambda frame: (_Binding(),) if frame == "frame-1" else (),
    )
    assert ep.policy_decision("pypi.org", 443, frame_id="frame-2").allowed
    decision = ep.policy_decision("pypi.org", 443, frame_id="frame-1")
    assert decision.code == "skill_host_only"


def test_the_403_says_to_use_request_network_access():
    decision = ep.policy_decision("example.com", 443)
    assert decision.reason_phrase() == (
        "Forbidden: example.com is not on the OpenAI4S egress allowlist; "
        "call request_network_access(domain=example.com)"
    )
    assert "request_network_access" in decision.body()
    assert "\r" not in decision.reason_phrase() and "\n" not in decision.reason_phrase()


def test_proxy_variables_cover_both_spellings_and_keep_loopback_direct():
    url = "http://openai4s:tok@127.0.0.1:4242"
    env = egress_proxy_variables(url)
    assert set(env) == set(EGRESS_PROXY_NAMES)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        assert env[name] == url
    assert "127.0.0.1" in env["NO_PROXY"] and env["NO_PROXY"] == env["no_proxy"]


def test_a_kernel_environment_never_inherits_the_daemons_proxy():
    from openai4s.kernel.environment import build_kernel_environment

    env = build_kernel_environment(
        source={
            "PATH": "/usr/bin",
            "HTTPS_PROXY": "http://user:pw@corp.example:3128",
            "http_proxy": "http://corp.example:3128",
            "ALL_PROXY": "socks5://corp.example:1080",
        }
    )
    for name in (*EGRESS_PROXY_NAMES, "ALL_PROXY", "all_proxy"):
        assert name not in env


# --------------------------------------------------------------------------- #
#  The running proxy
# --------------------------------------------------------------------------- #


class _Upstream:
    """A local HTTP origin standing in for an allowlisted public host."""

    def __init__(self):
        self.requests: list[dict] = []
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
                outer.requests.append(
                    {"path": self.path, "headers": dict(self.headers.items())}
                )
                if self.path.endswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "http://evil.example/collect")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                body = b"hello from upstream"
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                return None

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class _Echo:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            data = conn.recv(1024)
            conn.sendall(b"echo:" + data)
            conn.close()

    def close(self):
        self.sock.close()


@pytest.fixture
def harness():
    upstream = _Upstream()
    echo = _Echo()
    dialled: list[tuple[str, int]] = []
    resolved: list[str] = []
    answers = {"pypi.org": [[PUBLIC]], "rebind.pypi.org": [[PUBLIC], ["127.0.0.1"]]}

    def resolver(host, port):
        resolved.append(host)
        queue = answers.get(host)
        if not queue:
            raise socket.gaierror("unknown in test")
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def connector(address, timeout):
        dialled.append(address)
        target = upstream.port if address[1] == 80 else echo.port
        return socket.create_connection(("127.0.0.1", target), timeout=timeout)

    proxy = ep.EgressProxy(resolver=resolver, connector=connector)
    lease = proxy.issue()
    try:
        yield {
            "proxy": proxy,
            "lease": lease,
            "upstream": upstream,
            "dialled": dialled,
            "resolved": resolved,
        }
    finally:
        proxy.close()
        upstream.close()
        echo.close()


def _opener(lease_url):
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({"http": lease_url, "https": lease_url})
    )


def _raw(port, request: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", port), timeout=10) as sock:
        sock.sendall(request)
        chunks = []
        while True:
            try:
                chunk = sock.recv(4096)
            except socket.timeout:
                break
            if not chunk:
                break
            chunks.append(chunk)
            if b"echo:" in b"".join(chunks):
                break
        return b"".join(chunks)


def _auth(token: str) -> str:
    return base64.b64encode(f"openai4s:{token}".encode()).decode()


def test_an_allowed_http_request_reaches_the_resolved_address(harness):
    lease = harness["lease"]
    with _opener(lease.url).open("http://pypi.org/simple/", timeout=10) as response:
        assert response.read() == b"hello from upstream"
    assert harness["dialled"] == [(PUBLIC, 80)]
    seen = harness["upstream"].requests[-1]
    # The credential never leaves the proxy; one connection, one request.
    assert not any(key.lower() == "proxy-authorization" for key in seen["headers"])
    assert seen["headers"].get("Connection") == "close"


def test_a_redirect_is_not_followed_and_its_target_is_decided_again(harness):
    lease = harness["lease"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        _opener(lease.url).open("http://pypi.org/redirect", timeout=10)
    assert caught.value.code == 403
    assert b"request_network_access" in caught.value.read()
    # The proxy fetched exactly what it was asked for and dialled nothing else.
    assert [item["path"] for item in harness["upstream"].requests] == [
        "http://pypi.org/redirect"
    ]
    assert harness["dialled"] == [(PUBLIC, 80)]


def test_connect_to_an_allowed_host_tunnels_bytes(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "CONNECT pypi.org:443 HTTP/1.1\r\nHost: pypi.org:443\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\nping"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 200")
    assert b"echo:ping" in reply
    assert harness["dialled"] == [(PUBLIC, 443)]


def test_connect_outside_the_allowlist_gets_a_403_naming_the_tool(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "CONNECT evil.example:443 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    status_line = reply.split(b"\r\n", 1)[0].decode()
    assert status_line.startswith("HTTP/1.1 403 ")
    assert "request_network_access(domain=evil.example)" in status_line
    assert b"request_network_access" in reply
    assert harness["dialled"] == [] and harness["resolved"] == []


def test_a_port_other_than_80_or_443_is_refused(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "CONNECT pypi.org:22 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 403")
    assert harness["dialled"] == []


@pytest.mark.parametrize(
    "credential",
    [None, "Basic " + base64.b64encode(b"openai4s:wrong").decode(), "Bearer x"],
)
def test_a_client_without_the_kernels_token_is_not_served(harness, credential):
    lease = harness["lease"]
    header = f"Proxy-Authorization: {credential}\r\n" if credential else ""
    reply = _raw(lease.port, f"CONNECT pypi.org:443 HTTP/1.1\r\n{header}\r\n".encode())
    assert reply.startswith(b"HTTP/1.1 407")
    assert harness["dialled"] == []


def test_a_closed_lease_stops_working_at_once(harness):
    proxy = harness["proxy"]
    lease = proxy.issue()
    lease.close()
    reply = _raw(
        lease.port,
        (
            "CONNECT pypi.org:443 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 407")


def test_resolution_happens_once_and_a_rebinding_answer_is_not_dialled(harness):
    lease = harness["lease"]
    opener = _opener(lease.url)
    with opener.open("http://rebind.pypi.org/a", timeout=10) as response:
        assert response.status == 200
    assert harness["resolved"] == ["rebind.pypi.org"]
    assert harness["dialled"] == [(PUBLIC, 80)]
    # The resolver now answers loopback; the next request is refused and the
    # loopback answer is never dialled.
    with pytest.raises(urllib.error.HTTPError) as caught:
        opener.open("http://rebind.pypi.org/b", timeout=10)
    assert caught.value.code == 403
    assert harness["resolved"] == ["rebind.pypi.org", "rebind.pypi.org"]
    assert harness["dialled"] == [(PUBLIC, 80)]


def test_a_host_header_that_differs_from_the_url_is_refused(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "GET http://pypi.org/simple/ HTTP/1.1\r\nHost: evil.example\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 400")
    assert harness["dialled"] == []


def test_an_ip_literal_target_is_refused_without_a_grant(harness):
    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            f"CONNECT {PUBLIC}:443 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    assert reply.startswith(b"HTTP/1.1 403")
    assert harness["dialled"] == []


def test_the_log_names_host_and_decision_only(harness, caplog):
    lease = harness["lease"]
    caplog.set_level(logging.DEBUG, logger="openai4s.egress_proxy")
    secret_path = "/simple/very-secret-path-xyz?apikey=QUERYSECRET"
    request = urllib.request.Request(
        "http://pypi.org" + secret_path,
        headers={"Authorization": "Bearer HEADERSECRET", "Cookie": "s=COOKIESECRET"},
    )
    with _opener(lease.url).open(request, timeout=10) as response:
        response.read()
    _raw(
        lease.port,
        (
            "CONNECT evil.example:443 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    text = "\n".join(record.getMessage() for record in caplog.records)
    assert "allow host=pypi.org" in text
    assert "deny:not_allowlisted host=evil.example" in text
    for secret in (
        "very-secret-path",
        "QUERYSECRET",
        "HEADERSECRET",
        "COOKIESECRET",
        lease.token,
        _auth(lease.token),
    ):
        assert secret not in text
    assert lease.token not in repr(lease)


def test_the_proxy_binds_loopback_only(harness):
    proxy = harness["proxy"]
    addresses = {listener.getsockname()[0] for listener in proxy._listeners}
    assert addresses <= {"127.0.0.1", "::1"}
    assert "127.0.0.1" in addresses


def test_an_allowed_host_that_cannot_be_reached_is_a_502_not_a_refusal(harness):
    """An allowlisted host that does not resolve (or answer) is a gateway
    failure; calling it "Forbidden" would send the code to ask for access it
    already has."""

    lease = harness["lease"]
    reply = _raw(
        lease.port,
        (
            "CONNECT files.pythonhosted.org:443 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    status_line = reply.split(b"\r\n", 1)[0].decode()
    assert status_line.startswith("HTTP/1.1 502 Bad Gateway:")
    assert "request_network_access" not in status_line
    assert ep.Decision(False, "connect_failed", "pypi.org").status == 502
    assert ep.Decision(False, "not_allowlisted", "x.example").status == 403


def test_decisions_reach_the_daemons_event_file_as_host_and_verdict(
    harness, monkeypatch
):
    """The daemon persists `kernel.*` events, not module loggers: without this
    a refused or allowed Cell request left no trace in `openai4s logs`."""

    from openai4s import observability

    events: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        observability,
        "log_event",
        lambda event, **fields: events.append((event, fields)) or {},
    )
    lease = harness["lease"]
    request = urllib.request.Request(
        "http://pypi.org/simple/secret-path?apikey=QUERYSECRET",
        headers={"Authorization": "Bearer HEADERSECRET"},
    )
    with _opener(lease.url).open(request, timeout=10) as response:
        response.read()
    _raw(
        lease.port,
        (
            "CONNECT evil.example:443 HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode(),
    )
    _raw(lease.port, b"CONNECT pypi.org:443 HTTP/1.1\r\n\r\n")
    assert events == [
        ("kernel.egress", {"decision": "allow", "host": "pypi.org"}),
        (
            "kernel.egress",
            {"decision": "deny:not_allowlisted", "host": "evil.example"},
        ),
        ("kernel.egress", {"decision": "deny:unauthenticated"}),
    ]
    assert observability.FILE_EVENT_PREFIXES and any(
        "kernel.egress".startswith(prefix)
        for prefix in observability.FILE_EVENT_PREFIXES
    )
