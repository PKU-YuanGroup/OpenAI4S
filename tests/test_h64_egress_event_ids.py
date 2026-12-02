"""H-64: a ``kernel.egress`` event names the session and the Cell, and the
Cell's card is told how many of its requests were blocked.

The proxy serves each connection on its own thread, so the event's
``correlation_id`` was empty and ``events.log`` could not say which session's
which step had been refused. The decision now carries ``frame_id`` and
``cell_id`` whenever the kernel knows them, and ``notebook_cell_finished``
carries ``egress_blocked`` when the proxy refused something for that Cell.
"""

from __future__ import annotations

import base64
import socket
import sys
from types import SimpleNamespace

import pytest

from openai4s import egress
from openai4s.security import egress_proxy as ep

ASKED = "example.com"


class _Kernel:
    def __init__(self, frame: str | None, cell: str | None, store=None) -> None:
        self.dispatcher = SimpleNamespace(frame_id=frame, store=store)
        self.executing_cell_id = cell
        self.generation = 1


@pytest.fixture
def world(monkeypatch):
    from openai4s import observability

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    events: list[dict] = []
    monkeypatch.setattr(
        observability,
        "log_event",
        lambda event, **fields: (
            events.append(fields) if event == "kernel.egress" else None
        )
        or {},
    )
    echo = socket.socket()
    echo.bind(("127.0.0.1", 0))
    echo.listen(8)

    def connector(address, timeout):
        return socket.create_connection(echo.getsockname(), timeout=timeout)

    server = ep.EgressProxy(
        resolver=lambda host, port: ["93.184.216.34"], connector=connector
    )
    alive: list[_Kernel] = []

    def lease_for(kernel: _Kernel):
        alive.append(kernel)
        return server.issue(scope=ep.owner_frame_scope(kernel))

    try:
        yield SimpleNamespace(server=server, lease_for=lease_for, events=events)
    finally:
        server.close()
        echo.close()
        egress.reset_grants()


def _connect(lease, target: str) -> str:
    token = base64.b64encode(f"openai4s:{lease.token}".encode()).decode()
    with socket.create_connection(("127.0.0.1", lease.port), timeout=10) as sock:
        sock.sendall(
            (
                f"CONNECT {target} HTTP/1.1\r\n"
                f"Proxy-Authorization: Basic {token}\r\n\r\n"
            ).encode()
        )
        data = b""
        while b"\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    return data.split(b"\r\n", 1)[0].decode("latin-1")


def test_a_decision_names_the_session_and_the_running_cell(world):
    lease = world.lease_for(_Kernel("root-h64", "cell-7"))
    assert _connect(lease, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    assert _connect(lease, "pypi.org:443").startswith("HTTP/1.1 200 ")
    assert world.events == [
        {
            "decision": "deny:not_allowlisted",
            "host": ASKED,
            "frame_id": "root-h64",
            "cell_id": "cell-7",
        },
        {
            "decision": "allow",
            "host": "pypi.org",
            "frame_id": "root-h64",
            "cell_id": "cell-7",
        },
    ]


def test_only_what_is_known_is_named(world):
    between_cells = world.lease_for(_Kernel("root-idle", None))
    assert _connect(between_cells, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    anonymous = world.server.issue()
    assert _connect(anonymous, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    assert world.events == [
        {"decision": "deny:not_allowlisted", "host": ASKED, "frame_id": "root-idle"},
        {"decision": "deny:not_allowlisted", "host": ASKED},
    ]


def test_an_ask_mode_hold_and_its_refusal_name_them_too(world, tmp_path, monkeypatch):
    from openai4s.config import Config, LLMConfig
    from openai4s.store import get_store

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.setenv("OPENAI4S_UNATTENDED_APPROVAL", "deny")
    store = get_store(
        Config(
            data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k")
        ).db_path
    )
    store.seed_default_permission_rules()
    lease = world.lease_for(_Kernel("root-ask", "cell-9", store))
    assert _connect(lease, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    named = {"host": ASKED, "frame_id": "root-ask", "cell_id": "cell-9"}
    assert world.events == [
        {"decision": "hold", **named},
        {"decision": "deny:not_approved", **named},
    ]


def test_the_finished_cell_event_counts_the_blocked_requests():
    from openai4s.server.cell_run import CellExecutionService

    emitted: list[dict] = []
    session = SimpleNamespace(root_frame_id="root-h64")
    request = SimpleNamespace(language="python", origin="agent", code="fetch()")
    capture = SimpleNamespace(figures=[], files_written=[], files_read=[])

    def finish(result: dict) -> dict:
        CellExecutionService._emit_finished(
            session,
            request,
            emitted.append,
            3,
            "cell-3",
            "python",
            result,
            capture,
            "gen-1",
        )
        return emitted[-1]

    refused = finish(
        {
            "stdout": "",
            "error": "ProxyError",
            "egress_refusals": [
                {"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 2},
                {"host": "", "code": "more", "detail": "", "count": 1},
            ],
        }
    )
    assert refused["type"] == "notebook_cell_finished"
    assert refused["producing_cell_id"] == "cell-3"
    assert refused["egress_blocked"] == 3
    clean = finish({"stdout": "ok\n", "error": None})
    assert "egress_blocked" not in clean


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS-only")
def test_a_real_seatbelt_cells_refusal_names_its_session_and_cell(
    world, tmp_path, monkeypatch
):
    import shutil

    from openai4s.kernel import Kernel

    if not shutil.which("sandbox-exec"):
        pytest.skip("Seatbelt is unavailable")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    monkeypatch.setattr(ep, "_SHARED", world.server)
    dispatcher = SimpleNamespace(frame_id="root-real", store=None)
    code = (
        "import urllib.request\n"
        "try:\n"
        "    urllib.request.urlopen('https://example.com/', timeout=60)\n"
        "except Exception as exc:\n"
        "    print(type(exc).__name__)\n"
    )
    with Kernel(cwd=str(tmp_path), dispatcher=dispatcher) as kernel:
        assert kernel.sandbox_status["egress_proxy"] == "on"
        result = kernel.execute(code, origin="system", cell_id="cell-real")
    assert result["egress_refusals"] == [
        {"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 1}
    ]
    assert world.events == [
        {
            "decision": "deny:not_allowlisted",
            "host": ASKED,
            "frame_id": "root-real",
            "cell_id": "cell-real",
        }
    ]
