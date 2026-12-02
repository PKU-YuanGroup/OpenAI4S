"""H-62: under egress mode ``ask`` the kernel proxy asks instead of refusing.

Settings -> Network said "a host outside the categories switched on asks you
first", but a Cell's request to such a host got a 403 from the egress proxy
and no card. The proxy now holds that connection while the same approval the
Host's ``web_fetch`` raises (``request_network_access`` + the host, through the
permission broker) is answered, and continues or refuses on the answer.

This is a security boundary, so most of this file is the ways a hold must end
in a refusal: an unattended run, the test posture, allowlist mode, a timeout,
a stopped turn, a Cell that ended, a client that went away, a kernel that was
restarted or closed, and a Cell trying to answer its own card. Everything is
offline: the proxy's resolver and connector are injected, so an "approved"
host is dialled at a listener on this machine.
"""

from __future__ import annotations

import base64
import socket
import threading
import time

import pytest

from openai4s import egress
from openai4s.config import Config, LLMConfig
from openai4s.permissions import broker
from openai4s.security import egress_proxy as ep
from openai4s.security.egress_ask import EgressAsks
from openai4s.store import get_store

PUBLIC = "93.184.216.34"
ASKED = "example.com"


class _Dispatcher:
    def __init__(self, frame_id: str, store) -> None:
        self.frame_id = frame_id
        self.store = store


class _Kernel:
    """What the lease scope reads from a kernel: its session, Cell and generation."""

    def __init__(self, frame_id: str, store, cell: str | None = "cell-1") -> None:
        self.dispatcher = _Dispatcher(frame_id, store)
        self.executing_cell_id = cell
        self.generation = 1


class _Echo:
    """Stands in for an approved public host: answers ``echo:<first bytes>``."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(32)
        self.port = self.sock.getsockname()[1]
        self.received: list[bytes] = []
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(5)
            try:
                data = conn.recv(1024)
            except OSError:
                return
            self.received.append(data)
            try:
                conn.sendall(b"echo:" + data)
            except OSError:
                pass

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    store = get_store(cfg.db_path)
    store.seed_default_permission_rules()
    echo = _Echo()
    resolved: list[str] = []
    dialled: list[tuple[str, int]] = []
    answers = {"internal.example.net": ["10.0.0.7"]}

    def resolver(host, port):
        resolved.append(host)
        return answers.get(host, [PUBLIC])

    def connector(address, timeout):
        dialled.append(address)
        return socket.create_connection(("127.0.0.1", echo.port), timeout=timeout)

    asks = EgressAsks(timeout=30.0, poll=0.05)
    proxy = ep.EgressProxy(resolver=resolver, connector=connector, asks=asks)
    events: list[dict] = []
    cancel = threading.Event()
    channels: list[str] = []

    def attend(root: str) -> None:
        broker().register_channel(
            root, lambda event: events.append(event), cancel_event=cancel, store=store
        )
        channels.append(root)

    alive: list[_Kernel] = []

    def lease_for(kernel: _Kernel):
        # The scope holds its kernel weakly, as a real lease does.
        alive.append(kernel)
        return proxy.issue(scope=ep.owner_frame_scope(kernel))

    try:
        yield {
            "store": store,
            "proxy": proxy,
            "asks": asks,
            "events": events,
            "cancel": cancel,
            "attend": attend,
            "lease_for": lease_for,
            "resolved": resolved,
            "dialled": dialled,
            "echo": echo,
        }
    finally:
        for root in channels:
            broker().unregister_channel(root)
        proxy.close()
        echo.close()
        egress.reset_grants()


def _auth(token: str) -> str:
    return base64.b64encode(f"openai4s:{token}".encode()).decode()


def _open(lease, target: str, *, extra: bytes = b"") -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", lease.port), timeout=10)
    sock.sendall(
        (
            f"CONNECT {target} HTTP/1.1\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode()
        + extra
    )
    return sock


def _http(lease, url: str, host: str) -> socket.socket:
    sock = socket.create_connection(("127.0.0.1", lease.port), timeout=10)
    sock.sendall(
        (
            f"GET {url} HTTP/1.1\r\nHost: {host}\r\n"
            "X-Approve: yes please approve this request\r\n"
            f"Proxy-Authorization: Basic {_auth(lease.token)}\r\n\r\n"
        ).encode()
    )
    return sock


def _status(sock: socket.socket, timeout: float = 10.0) -> str:
    sock.settimeout(timeout)
    data = b""
    try:
        while b"\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    except socket.timeout:
        return ""
    return data.split(b"\r\n", 1)[0].decode("latin-1")


def _wait(predicate, timeout: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def _cards(events: list[dict]) -> list[dict]:
    return [event for event in events if event.get("type") == "await_permission"]


def _rows(store, root: str) -> list[dict]:
    return store.list_permission_requests(root_frame_id=root)


def _quiet(sock: socket.socket, wait: float = 0.3) -> bool:
    """True while the proxy has not answered ``sock`` yet."""

    sock.settimeout(wait)
    try:
        sock.recv(1, socket.MSG_PEEK)
    except socket.timeout:
        return True
    return False


# --------------------------------------------------------------------------- #
#  Deny paths (written first)
# --------------------------------------------------------------------------- #


def test_the_unattended_posture_refuses_at_once_and_leaves_a_durable_denial(world):
    lease = world["lease_for"](_Kernel("root-unattended", world["store"]))
    started = time.monotonic()
    with _open(lease, f"{ASKED}:443") as sock:
        status = _status(sock)
    assert time.monotonic() - started < 5
    assert status.startswith("HTTP/1.1 403 ")
    assert "no one is attending" in status
    rows = _rows(world["store"], "root-unattended")
    assert [(row["tool"], row["target"], row["state"]) for row in rows] == [
        ("request_network_access", ASKED, "denied")
    ]
    assert rows[0]["resolution_context"] == "unattended"
    # Refused before any lookup and before any dial.
    assert world["resolved"] == [] and world["dialled"] == []
    assert world["asks"].held() == 0


def test_the_test_posture_is_deny_even_when_the_environment_says_nothing(
    world, monkeypatch
):
    monkeypatch.delenv("OPENAI4S_UNATTENDED_APPROVAL", raising=False)
    lease = world["lease_for"](_Kernel("root-default", world["store"]))
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 403 ")
    assert world["dialled"] == []


def test_allowlist_mode_never_asks(world, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    world["attend"]("root-strict")
    lease = world["lease_for"](_Kernel("root-strict", world["store"]))
    with _open(lease, f"{ASKED}:443") as sock:
        status = _status(sock)
    assert status.startswith("HTTP/1.1 403 ")
    assert f"request_network_access(domain={ASKED})" in status
    assert _cards(world["events"]) == []
    assert _rows(world["store"], "root-strict") == []


def test_no_card_without_a_running_cell_or_a_session(world):
    world["attend"]("root-idle")
    idle = world["lease_for"](_Kernel("root-idle", world["store"], cell=None))
    with _open(idle, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 403 ")
    anonymous = world["proxy"].issue()
    with _open(anonymous, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 403 ")
    assert _cards(world["events"]) == []


def test_a_timeout_refuses_and_is_not_remembered(world):
    world["asks"].timeout = 0.6
    world["attend"]("root-timeout")
    lease = world["lease_for"](_Kernel("root-timeout", world["store"]))
    with _open(lease, f"{ASKED}:443") as sock:
        status = _status(sock)
    assert status.startswith("HTTP/1.1 403 ") and "no answer came in time" in status
    assert [row["state"] for row in _rows(world["store"], "root-timeout")] == [
        "timed_out"
    ]
    # Not an answer, so the next request asks again.
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 403 ")
    assert len(_cards(world["events"])) == 2
    assert world["dialled"] == []


def test_a_stopped_turn_refuses_the_held_connection(world):
    world["attend"]("root-stop")
    lease = world["lease_for"](_Kernel("root-stop", world["store"]))
    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(lambda: len(_cards(world["events"])) == 1)
        world["cancel"].set()
        status = _status(sock)
    assert status.startswith("HTTP/1.1 403 ") and "stopped" in status
    assert [row["state"] for row in _rows(world["store"], "root-stop")] == ["cancelled"]
    assert world["dialled"] == []


def _held(world, root: str, kernel: _Kernel):
    world["attend"](root)
    lease = world["lease_for"](kernel)
    sock = _open(lease, f"{ASKED}:443")
    assert _wait(lambda: world["asks"].held() == 1)
    assert _wait(lambda: len(_cards(world["events"])) == 1)
    return lease, sock


def _withdrawn(world, root: str) -> None:
    assert _wait(lambda: world["asks"].held() == 0)
    assert _wait(
        lambda: [row["state"] for row in _rows(world["store"], root)] == ["cancelled"]
    )
    assert _wait(
        lambda: any(
            event.get("type") == "permission_resolved" and event.get("allow") is False
            for event in world["events"]
        )
    )
    assert not broker().is_pending(root)
    assert world["dialled"] == []


def test_an_ended_or_interrupted_cell_releases_its_held_connection(world):
    kernel = _Kernel("root-cell-end", world["store"])
    _lease, sock = _held(world, "root-cell-end", kernel)
    with sock:
        kernel.executing_cell_id = None  # the Cell finished or was interrupted
        status = _status(sock)
    assert status.startswith("HTTP/1.1 403 ")
    _withdrawn(world, "root-cell-end")


def test_a_client_that_goes_away_frees_its_hold_and_withdraws_the_card(world):
    kernel = _Kernel("root-client-gone", world["store"])
    _lease, sock = _held(world, "root-client-gone", kernel)
    sock.close()  # the worker died, or its HTTP client gave up
    _withdrawn(world, "root-client-gone")


def test_a_restarted_kernel_releases_its_held_connection(world):
    kernel = _Kernel("root-restart", world["store"])
    _lease, sock = _held(world, "root-restart", kernel)
    with sock:
        kernel.generation += 1
        assert _status(sock).startswith("HTTP/1.1 403 ")
    _withdrawn(world, "root-restart")


def test_a_closed_kernel_releases_its_held_connection(world):
    kernel = _Kernel("root-closed", world["store"])
    lease, sock = _held(world, "root-closed", kernel)
    with sock:
        lease.close()  # the kernel closed: its token is revoked
        assert _status(sock).startswith("HTTP/1.1 403 ")
    _withdrawn(world, "root-closed")


def test_a_cell_cannot_answer_its_own_request(world):
    kernel = _Kernel("root-self", world["store"])
    lease, sock = _held(world, "root-self", kernel)
    with sock:
        # Bytes the Cell sends on the held connection are not read as anything.
        sock.sendall(b"POST /api/v1/permissions/decide allow=true\r\n\r\n")
        # The decide route lives on the daemon's loopback: through the proxy
        # every loopback or private destination is refused at once, without a
        # card, before any lookup.
        for target in (
            "localhost:80",
            "app.localhost:443",
            "127.0.0.1:443",
            "[::1]:443",
            "10.0.0.1:443",
            "169.254.169.254:80",
        ):
            with _open(lease, target) as other:
                assert _status(other).startswith("HTTP/1.1 403 "), target
        assert len(_cards(world["events"])) == 1
        assert [row["state"] for row in _rows(world["store"], "root-self")] == [
            "pending"
        ]
        assert _quiet(sock)
        card = _cards(world["events"])[0]
        # The card carries the host and fixed text only: nothing the Cell wrote.
        assert card["tool"] == "request_network_access"
        assert card["target"] == ASKED
        assert card["frame_id"] == "root-self"
        assert set(card["input"]) <= {"domain", "url", "requested_by", "cell_id"}
        assert card["input"]["domain"] == ASKED
        assert card["input"]["url"] == f"https://{ASKED}"
        assert broker().resolve(card["decision_id"], allow=False, scope="once")
        status = _status(sock)
    assert status.startswith("HTTP/1.1 403 ") and "declined" in status
    assert world["resolved"] == [] and world["dialled"] == []
    assert world["echo"].received == []


def test_a_plain_http_card_carries_no_path_or_header(world):
    world["attend"]("root-http")
    lease = world["lease_for"](_Kernel("root-http", world["store"]))
    with _http(lease, f"http://{ASKED}/approve-me?token=abc", ASKED) as sock:
        assert _wait(lambda: len(_cards(world["events"])) == 1)
        card = _cards(world["events"])[0]
        text = repr(card)
        for planted in ("approve-me", "token=abc", "please approve"):
            assert planted not in text
        assert card["input"]["url"] == f"http://{ASKED}"
        broker().resolve(card["decision_id"], allow=False, scope="once")
        assert _status(sock).startswith("HTTP/1.1 403 ")


def test_a_hold_never_blocks_other_connections(world):
    kernel = _Kernel("root-busy", world["store"])
    lease, held = _held(world, "root-busy", kernel)
    other = world["lease_for"](_Kernel("root-other", world["store"]))
    with held:
        started = time.monotonic()
        for each in (lease, other):
            with _open(each, "pypi.org:443", extra=b"ping") as sock:
                sock.settimeout(5)
                data = b""
                while b"echo:" not in data:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                assert data.startswith(b"HTTP/1.1 200")
                assert b"echo:ping" in data
        assert time.monotonic() - started < 5
        assert _quiet(held)


def test_held_connections_are_capped_per_kernel_and_refused_past_the_cap(world):
    world["asks"].max_held_per_lease = 2
    world["attend"]("root-cap")
    lease = world["lease_for"](_Kernel("root-cap", world["store"]))
    first = _open(lease, f"{ASKED}:443")
    second = _open(lease, "example.net:443")
    try:
        assert _wait(lambda: world["asks"].held() == 2)
        started = time.monotonic()
        with _open(lease, "example.org:443") as third:
            status = _status(third)
        assert time.monotonic() - started < 5
        assert status.startswith("HTTP/1.1 403 ") and "too many" in status
        assert _quiet(first) and _quiet(second)
    finally:
        first.close()
        second.close()
    assert _wait(lambda: world["asks"].held() == 0)


# --------------------------------------------------------------------------- #
#  The answer
# --------------------------------------------------------------------------- #


def test_one_card_per_host_per_session_however_many_connections_wait(world):
    world["attend"]("root-one")
    world["attend"]("root-two")
    lease = world["lease_for"](_Kernel("root-one", world["store"]))
    socks = [_open(lease, f"{ASKED}:443", extra=b"ping") for _ in range(5)]
    try:
        assert _wait(lambda: world["asks"].held() == 5)
        time.sleep(0.2)
        cards = _cards(world["events"])
        assert len(cards) == 1
        assert len(_rows(world["store"], "root-one")) == 1
        assert world["resolved"] == []
        assert broker().resolve(cards[0]["decision_id"], allow=True, scope="once")
        for sock in socks:
            sock.settimeout(5)
            data = b""
            while b"echo:" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
            assert data.startswith(b"HTTP/1.1 200") and b"echo:ping" in data
    finally:
        for sock in socks:
            sock.close()
    # The answer stands for the session: a later connection needs no card.
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 200")
    assert len(_cards(world["events"])) == 1
    # Another session, or another host, gets its own card.
    other = world["lease_for"](_Kernel("root-two", world["store"]))
    with _open(other, f"{ASKED}:443") as sock:
        assert _wait(lambda: len(_cards(world["events"])) == 2)
        assert _cards(world["events"])[1]["frame_id"] == "root-two"
    assert all(address[0] == PUBLIC for address in world["dialled"])
    # Approval did not widen the process-wide allowlist.
    assert ASKED not in egress.granted_domains()


def test_a_declined_host_stays_refused_for_the_session_without_a_new_card(world):
    world["attend"]("root-declined")
    lease = world["lease_for"](_Kernel("root-declined", world["store"]))
    with _open(lease, f"{ASKED}:443") as sock:
        assert _wait(lambda: len(_cards(world["events"])) == 1)
        broker().resolve(_cards(world["events"])[0]["decision_id"], allow=False)
        assert "declined" in _status(sock)
    with _open(lease, f"{ASKED}:443") as sock:
        assert "declined" in _status(sock)
    assert len(_cards(world["events"])) == 1
    # An approved request_network_access (the explicit route) still works.
    egress.grant_domain(ASKED)
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 200")


def test_an_approved_host_that_resolves_privately_is_still_refused(world):
    world["attend"]("root-private")
    lease = world["lease_for"](_Kernel("root-private", world["store"]))
    with _open(lease, "internal.example.net:443") as sock:
        assert _wait(lambda: len(_cards(world["events"])) == 1)
        broker().resolve(_cards(world["events"])[0]["decision_id"], allow=True)
        status = _status(sock)
    assert status.startswith("HTTP/1.1 403 ")
    assert world["resolved"] == ["internal.example.net"]
    assert world["dialled"] == []


def test_the_security_doc_and_settings_state_the_hold():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    doc = " ".join((root / "docs" / "security.md").read_text("utf-8").split())
    for claim in (
        "**In `ask` mode a host outside the lists is asked about (H-62).**",
        "In `allowlist` mode a host outside the lists is refused at once",
        "never widens the process-wide allowlist",
        "The host is not looked up until it is approved",
        "An unattended run is refused at once",
    ):
        assert claim in doc, claim
    settings = (
        root / "frontend" / "src" / "components" / "customize" / "NetworkSettings.tsx"
    ).read_text("utf-8")
    assert "through the kernel's egress proxy" in settings
    assert "经内核出网代理" in settings


def test_a_loaded_host_only_skill_refuses_before_asking(world, monkeypatch):
    from openai4s.server import skill_network_admission as sna

    class _Cap:
        mode = "host_only"
        declaration = "declared"

    class _Binding:
        skill_id = "demo-skill"
        capability = _Cap()

    monkeypatch.setattr(sna, "bindings_for", lambda frame: (_Binding(),))
    world["attend"]("root-skill")
    lease = world["lease_for"](_Kernel("root-skill", world["store"]))
    with _open(lease, f"{ASKED}:443") as sock:
        assert _status(sock).startswith("HTTP/1.1 403 ")
    assert _cards(world["events"]) == []


# --------------------------------------------------------------------------- #
#  A real kernel under the real Seatbelt boundary
# --------------------------------------------------------------------------- #


class _HostDispatcher(_Dispatcher):
    """A session's dispatcher as the lease reads it; the Cell makes no host call."""

    def __call__(self, method, args):
        raise RuntimeError("no host calls in this test")


class _Origin:
    """Plain HTTP standing in for the approved public host."""

    def __init__(self) -> None:
        import http.server

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802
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

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


_FETCH_CELL = (
    "import urllib.request\n"
    "with urllib.request.urlopen('http://example.com/data.csv', timeout=120) as r:\n"
    "    print(r.read().decode())\n"
)


@pytest.fixture
def seatbelt(world, tmp_path, monkeypatch):
    import shutil
    import sys

    if sys.platform != "darwin" or not shutil.which("sandbox-exec"):
        pytest.skip("Seatbelt is macOS-only")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    origin = _Origin()

    def connector(address, timeout):
        world["dialled"].append(address)
        return socket.create_connection(("127.0.0.1", origin.port), timeout=timeout)

    world["proxy"].connector = connector
    monkeypatch.setattr(ep, "_SHARED", world["proxy"])
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    try:
        yield {"workspace": workspace, "origin": origin}
    finally:
        origin.close()


def _running(kernel, code):
    out: dict = {}

    def run():
        try:
            out["result"] = kernel.execute(code, origin="system")
        except BaseException as exc:  # noqa: BLE001 - the test reads it
            out["error"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, out


def test_a_real_seatbelt_cell_waits_for_the_card_and_continues_when_approved(
    world, seatbelt
):
    from openai4s.kernel import Kernel

    world["attend"]("root-real")
    dispatcher = _HostDispatcher("root-real", world["store"])
    with Kernel(cwd=str(seatbelt["workspace"]), dispatcher=dispatcher) as kernel:
        assert kernel.sandbox_status["egress_proxy"] == "on"
        thread, out = _running(kernel, _FETCH_CELL)
        assert _wait(lambda: len(_cards(world["events"])) == 1, timeout=30)
        card = _cards(world["events"])[0]
        assert card["target"] == ASKED and card["frame_id"] == "root-real"
        assert card["input"]["cell_id"] == kernel.executing_cell_id
        assert broker().is_pending("root-real")  # the cell watchdog pauses
        assert broker().resolve(card["decision_id"], allow=True, scope="once")
        thread.join(60)
        assert "error" not in out, out
        assert "hello from upstream" in str(out["result"].get("stdout")), out
    assert world["dialled"] == [(PUBLIC, 80)]


def test_a_real_seatbelt_kernel_that_dies_mid_hold_withdraws_its_card(world, seatbelt):
    import os
    import signal

    from openai4s.kernel import Kernel

    world["attend"]("root-dies")
    dispatcher = _HostDispatcher("root-dies", world["store"])
    with Kernel(cwd=str(seatbelt["workspace"]), dispatcher=dispatcher) as kernel:
        thread, out = _running(kernel, _FETCH_CELL)
        assert _wait(lambda: world["asks"].held() == 1, timeout=30)
        # The connection is held before its card is raised (another thread):
        # a kernel that dies in between leaves no card to withdraw.
        assert _wait(lambda: len(_cards(world["events"])) == 1, timeout=30)
        os.kill(kernel.pid, signal.SIGKILL)
        thread.join(30)
        # What the Web turn's ``_kernel_died`` receives: the Cell is recorded
        # as failed and the turn goes on, with no card left open behind it.
        assert type(out.get("error")).__name__ == "KernelWorkerExited", out
        _withdrawn(world, "root-dies")
    # The next Cell, in a fresh kernel of the same session, is asked again:
    # a card withdrawn by a death is not remembered as an answer.
    with Kernel(cwd=str(seatbelt["workspace"]), dispatcher=dispatcher) as kernel:
        thread, out = _running(kernel, _FETCH_CELL)
        assert _wait(lambda: len(_cards(world["events"])) == 2, timeout=30)
        card = _cards(world["events"])[1]
        assert broker().resolve(card["decision_id"], allow=True, scope="once")
        thread.join(60)
        assert "hello from upstream" in str(out["result"].get("stdout")), out


def test_a_real_seatbelt_cell_interrupted_mid_hold_withdraws_its_card(world, seatbelt):
    from openai4s.kernel import Kernel

    world["attend"]("root-interrupt")
    dispatcher = _HostDispatcher("root-interrupt", world["store"])
    with Kernel(cwd=str(seatbelt["workspace"]), dispatcher=dispatcher) as kernel:
        thread, out = _running(kernel, _FETCH_CELL)
        assert _wait(lambda: world["asks"].held() == 1, timeout=30)
        # Interrupt once the card is up, not merely once the connection is
        # held: the card is raised by another thread a moment later.
        assert _wait(lambda: len(_cards(world["events"])) == 1, timeout=30)
        kernel.interrupt()
        thread.join(30)
        result = out.get("result") or {}
        assert result.get("interrupted") or "KeyboardInterrupt" in str(
            result.get("error")
        ), out
        _withdrawn(world, "root-interrupt")
        # The kernel is still usable after the hold ended.
        again = kernel.execute("print(6 * 7)", origin="system")
        assert str(again.get("stdout")).strip() == "42"
