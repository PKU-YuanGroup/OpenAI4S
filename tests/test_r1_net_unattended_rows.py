"""R1-NET-6: an unattended Cell's refused requests to one host leave one row, not one each.

Under egress mode ``ask`` with no one attending, the kernel egress proxy
refuses a request to a host outside the allowlist at once (H-62), through the
permission broker, which records a durable ``permission_requests`` row. That
refusal was "not an answer" and so not remembered: every further connection
to the same host asked the broker again and wrote another row. A Cell's HTTP
client that retries (``requests``/``urllib3``, ``pip``, a download loop) wrote
one row per attempt -- 1 000 refused requests, 1 000 rows.

An unattended refusal is now remembered for the Cell that asked, the way an
approval given once is (R1-NET-1): the rest of that Cell's requests to the
host are refused from memory, so the session's Permissions history gets one
row per (session, host, Cell). The Cell's own refusal record (H-63) still
counts every one, so the turn's ``[Network]`` line names the host and the
full count. The next Cell asks again, so a person who has come back gets a
card. Everything is offline: nothing is resolved or dialled.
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

ASKED = "example.com"
OTHER = "example.org"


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
    resolved: list[str] = []
    dialled: list[tuple[str, int]] = []

    def resolver(host, port):
        resolved.append(host)
        return ["93.184.216.34"]

    def connector(address, timeout):
        dialled.append(address)
        raise OSError("nothing is dialled in this test")

    proxy = ep.EgressProxy(
        resolver=resolver,
        connector=connector,
        asks=EgressAsks(timeout=30.0, poll=0.05),
    )
    events: list[dict] = []
    cancel = threading.Event()
    channels: list[str] = []
    alive: list[_Kernel] = []

    def attend(root: str) -> None:
        broker().register_channel(
            root, lambda event: events.append(event), cancel_event=cancel, store=store
        )
        channels.append(root)

    def lease_for(kernel: _Kernel):
        alive.append(kernel)  # the scope holds its kernel weakly
        return proxy.issue(scope=ep.owner_frame_scope(kernel))

    try:
        yield {
            "store": store,
            "events": events,
            "cancel": cancel,
            "attend": attend,
            "lease_for": lease_for,
            "resolved": resolved,
            "dialled": dialled,
        }
    finally:
        for root in channels:
            broker().unregister_channel(root)
        proxy.close()
        egress.reset_grants()


def _connect(lease, host: str) -> str:
    """One CONNECT through the proxy; the status line it answered."""

    auth = base64.b64encode(f"openai4s:{lease.token}".encode()).decode()
    with socket.create_connection(("127.0.0.1", lease.port), timeout=10) as sock:
        sock.sendall(
            (
                f"CONNECT {host}:443 HTTP/1.1\r\n"
                f"Proxy-Authorization: Basic {auth}\r\n\r\n"
            ).encode()
        )
        sock.settimeout(10)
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


def _rows(store, root: str) -> list[dict]:
    return store.list_permission_requests(root_frame_id=root)


def _unattended(status: str) -> bool:
    return status.startswith("HTTP/1.1 403 ") and "no one is attending" in status


def test_a_thousand_refused_requests_from_one_cell_leave_one_row(world):
    store = world["store"]
    lease = world["lease_for"](_Kernel("root-flood", store, cell="cell-1"))
    statuses = [_connect(lease, ASKED) for _ in range(1000)]

    assert all(_unattended(status) for status in statuses), statuses[:3]
    rows = _rows(store, "root-flood")
    assert [(r["tool"], r["target"], r["state"]) for r in rows] == [
        ("request_network_access", ASKED, "denied")
    ]
    assert rows[0]["resolution_context"] == "unattended"
    # The turn still sees the first refusal, and every one after it.
    refusals = lease.take_refusals("cell-1")
    assert refusals == [
        {"host": ASKED, "code": "not_approved", "detail": "unattended", "count": 1000}
    ]
    note = ep.egress_refusal_note(refusals)
    assert "refused 1000 requests from this cell" in note
    assert f"{ASKED} (not on the allowlist, and no one was attending" in note
    assert world["resolved"] == [] and world["dialled"] == []


def test_each_host_and_each_session_gets_its_own_row(world):
    store = world["store"]
    first = world["lease_for"](_Kernel("root-a", store, cell="cell-1"))
    second = world["lease_for"](_Kernel("root-b", store, cell="cell-1"))
    for _ in range(5):
        assert _unattended(_connect(first, ASKED))
        assert _unattended(_connect(first, OTHER))
        assert _unattended(_connect(second, ASKED))
    assert sorted(r["target"] for r in _rows(store, "root-a")) == [ASKED, OTHER]
    assert [r["target"] for r in _rows(store, "root-b")] == [ASKED]


def test_the_next_cell_asks_again_and_an_attended_one_gets_a_card(world):
    store = world["store"]
    kernel = _Kernel("root-next", store, cell="cell-1")
    lease = world["lease_for"](kernel)
    for _ in range(3):
        assert _unattended(_connect(lease, ASKED))
    assert len(_rows(store, "root-next")) == 1

    kernel.executing_cell_id = "cell-2"
    assert _unattended(_connect(lease, ASKED))
    # The next Cell asks the broker again, which (R1-NET-9) answers an
    # unattended session's host from its first refusal: still one row.
    assert len(_rows(store, "root-next")) == 1

    # Someone is back: the next Cell's request raises the card instead of
    # being answered from an unattended refusal.
    world["attend"]("root-next")
    kernel.executing_cell_id = "cell-3"
    outcome: list[str] = []
    asking = threading.Thread(target=lambda: outcome.append(_connect(lease, ASKED)))
    asking.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not any(
        event.get("type") == "await_permission" for event in world["events"]
    ):
        time.sleep(0.02)
    cards = [e for e in world["events"] if e.get("type") == "await_permission"]
    assert [card["target"] for card in cards] == [ASKED]
    world["cancel"].set()  # stop the turn; the held request is refused
    asking.join(10)
    assert outcome and outcome[0].startswith("HTTP/1.1 403 ")
    assert "no one is attending" not in outcome[0]
