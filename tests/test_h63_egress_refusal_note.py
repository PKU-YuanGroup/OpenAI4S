"""H-63: a refusal by the kernel egress proxy reaches the model as one line.

``requests`` turns the proxy's 403 into a ``ProxyError`` and drops the reason
phrase that named the host and ``request_network_access``, so the model saw
an opaque connection error and retried for minutes. The proxy now records
each policy refusal against the Cell that made it, the kernel attaches them to
the Cell's result as ``egress_refusals``, and the Web and CLI executors add
one plain ``[Network]`` line to the observation. The prompt's network
passages say the same thing about what an approval covers.
"""

from __future__ import annotations

import base64
import socket
import sys
from types import SimpleNamespace

import pytest

from openai4s import egress, prompts
from openai4s.agent.actions import CodeCell
from openai4s.agent.models import ModelReply, RunState
from openai4s.security import egress_proxy as ep

ASKED = "example.com"


class _Kernel:
    def __init__(self, cell: str | None = "cell-1") -> None:
        self.dispatcher = SimpleNamespace(frame_id="root-h63", store=None)
        self.executing_cell_id = cell
        self.generation = 1


@pytest.fixture
def proxy(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    dialled: list[tuple[str, int]] = []

    def connector(address, timeout):
        dialled.append(address)
        raise OSError("nothing listens in this test")

    server = ep.EgressProxy(
        resolver=lambda host, port: ["93.184.216.34"], connector=connector
    )
    alive: list[_Kernel] = []

    def lease_for(kernel: _Kernel):
        alive.append(kernel)
        return server.issue(scope=ep.owner_frame_scope(kernel))

    try:
        yield SimpleNamespace(server=server, lease_for=lease_for, dialled=dialled)
    finally:
        server.close()
        egress.reset_grants()


def _connect(lease, target: str) -> str:
    token = base64.b64encode(f"openai4s:{lease.token}".encode()).decode()
    with socket.create_connection(("127.0.0.1", lease.port), timeout=10) as sock:
        sock.sendall(
            f"CONNECT {target} HTTP/1.1\r\nProxy-Authorization: Basic {token}\r\n\r\n".encode()
        )
        data = b""
        while b"\r\n" not in data:
            chunk = sock.recv(4096)
            if not chunk:
                break
            data += chunk
    return data.split(b"\r\n", 1)[0].decode("latin-1")


# --------------------------------------------------------------------------- #
#  The proxy records what it refused, per Cell
# --------------------------------------------------------------------------- #


def test_a_refusal_is_recorded_against_the_cell_that_made_it(proxy):
    lease = proxy.lease_for(_Kernel("cell-a"))
    assert _connect(lease, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    assert _connect(lease, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    assert _connect(lease, "127.0.0.1:8760").startswith("HTTP/1.1 403 ")
    assert lease.take_refusals("cell-a") == [
        {"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 2},
        {"host": "127.0.0.1", "code": "port", "detail": "", "count": 1},
    ]
    # Consumed once, and another Cell's list is its own.
    assert lease.take_refusals("cell-a") == []
    assert lease.take_refusals("cell-b") == []


def test_nothing_is_recorded_without_a_running_cell(proxy):
    lease = proxy.lease_for(_Kernel(cell=None))
    assert _connect(lease, f"{ASKED}:443").startswith("HTTP/1.1 403 ")
    assert lease._refusals == {}


def test_an_unreachable_allowed_host_is_not_a_policy_refusal(proxy):
    lease = proxy.lease_for(_Kernel("cell-502"))
    assert _connect(lease, "pypi.org:443").startswith("HTTP/1.1 502 ")
    assert proxy.dialled == [("93.184.216.34", 443)]
    assert lease.take_refusals("cell-502") == []


def test_the_record_is_bounded_per_cell_and_across_cells(proxy):
    lease = proxy.lease_for(_Kernel())
    refused = ep.Decision(False, "not_allowlisted", ASKED)
    for index in range(20):
        lease.record_refusal(
            "cell-many", ep.Decision(False, "not_allowlisted", f"h{index}.example")
        )
    taken = lease.take_refusals("cell-many")
    assert len(taken) == 17
    assert taken[-1] == {"host": "", "code": "more", "detail": "", "count": 4}
    assert sum(item["count"] for item in taken) == 20
    for index in range(12):
        lease.record_refusal(f"cell-{index}", refused)
    assert list(lease._refusals) == [f"cell-{index}" for index in range(4, 12)]


# --------------------------------------------------------------------------- #
#  The kernel carries them on the Cell's result
# --------------------------------------------------------------------------- #


def test_the_kernel_attaches_the_cells_refusals_to_its_result(tmp_path, monkeypatch):
    from openai4s.kernel import Kernel

    asked: list[str] = []
    record = [{"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 1}]

    with Kernel(cwd=str(tmp_path)) as kernel:

        def take(cell_id):
            asked.append(cell_id)
            return list(record) if cell_id == "cell-refused" else []

        monkeypatch.setattr(
            kernel._sandbox, "take_egress_refusals", take, raising=False
        )
        refused = kernel.execute("print(1)", origin="system", cell_id="cell-refused")
        clean = kernel.execute("print(2)", origin="system", cell_id="cell-clean")
    assert asked == ["cell-refused", "cell-clean"]
    assert refused["egress_refusals"] == record
    assert "egress_refusals" not in clean


# --------------------------------------------------------------------------- #
#  One plain line in the observation
# --------------------------------------------------------------------------- #


_CLIENT = (
    "Your HTTP client shows this as a proxy error (for example ProxyError or "
    "'Tunnel connection failed: 403'); it is policy, not an outage, so do not "
    "retry blindly: "
)


def test_the_note_names_the_host_the_reason_and_the_way_to_ask():
    note = ep.egress_refusal_note(
        [{"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 3}]
    )
    assert note == (
        "[Network] The kernel egress proxy refused 3 requests from this cell: "
        "example.com (not on the network allowlist). "
        + _CLIENT
        + "to reach a host outside the allowlist, call request_network_access "
        "with the domain and a reason, then retry once the user approves."
    )


def test_the_note_says_when_asking_cannot_help():
    note = ep.egress_refusal_note(
        [
            {
                "host": "blocked.example.org",
                "code": "not_approved",
                "detail": "declined",
                "count": 1,
            },
            {"host": "127.0.0.1", "code": "private_address", "detail": "", "count": 1},
        ]
    )
    assert note == (
        "[Network] The kernel egress proxy refused 2 requests from this cell: "
        "blocked.example.org (the user declined it); 127.0.0.1 (a loopback, "
        "private, link-local or metadata address). "
        + _CLIENT
        + "request_network_access asks the user for a host outside the "
        "allowlist, but it cannot change these refusals; do not retry a host "
        "the user declined."
    )
    assert ep.egress_refusal_note(None) == ""
    assert ep.egress_refusal_note([]) == ""


def _web_observation(result: dict) -> str:
    from openai4s.server.agent_run import WebActionExecutor, WebEventSink

    dispatcher = SimpleNamespace(last_output=None)
    executor = WebActionExecutor(
        dispatcher=lambda: dispatcher,
        apply_pending=lambda: None,
        execute_cell=lambda action: {"result": result, "executed": True},
        events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
        prose_nudge="submit-nudge",
        explore_nudge="explore-nudge",
    )
    outcome = executor.execute(
        CodeCell("python", "fetch()\n"),
        ModelReply(content="```python\nfetch()\n```"),
        RunState([]),
    )
    return outcome.observation


def _cli_observation(result: dict) -> str:
    from openai4s.agent.runtime import LocalActionExecutor

    class _FakeKernel:
        def execute(self, code, origin=None):
            return dict(result)

    class _FakeDispatcher:
        last_output = None

        def __call__(self, method, args):
            return {"ok": True}

    executor = LocalActionExecutor(
        _FakeKernel(),
        _FakeDispatcher(),
        lambda code, messages: None,
        lambda code: {"stdout": "R", "error": None},
    )
    outcome = executor.execute(
        CodeCell("python", "fetch()\n"),
        ModelReply(content="```python\nfetch()\n```"),
        RunState([]),
    )
    return outcome.observation


@pytest.mark.parametrize("observe", [_web_observation, _cli_observation])
def test_a_refused_cell_s_observation_carries_the_line(observe):
    result = {
        "stdout": "",
        "stderr": "",
        "error": "ProxyError: ('Unable to connect to proxy', OSError('Tunnel "
        "connection failed: 403'))",
        "usage": {},
        "egress_refusals": [
            {"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 1}
        ],
    }
    lines = [
        line for line in observe(result).splitlines() if line.startswith("[Network]")
    ]
    assert lines == [
        ep.egress_refusal_note(result["egress_refusals"]),
    ]
    clean = dict(result, error=None)
    clean.pop("egress_refusals")
    assert "[Network]" not in observe(clean)


# --------------------------------------------------------------------------- #
#  The prompt passages agree
# --------------------------------------------------------------------------- #


def test_both_network_passages_say_the_same_about_an_approval():
    summary = {"categories": ["Literature & preprints"], "granted": [], "mode": "ask"}
    proxy = prompts.web_network_proxy_paragraph(summary)
    host_only = prompts.WEB_NETWORK_HOST_ONLY
    for passage in (proxy, host_only):
        assert prompts.NETWORK_APPROVAL_COVERS in passage
        assert "never a cell's own network" not in passage
    assert "Here cells have no egress proxy" in host_only


def test_the_proxy_passage_describes_the_hold_only_in_ask_mode():
    ask = prompts.web_network_proxy_paragraph(
        {"categories": [], "granted": [], "mode": "ask"}
    )
    strict = prompts.web_network_proxy_paragraph(
        {"categories": [], "granted": [], "mode": "allowlist"}
    )
    for passage in (ask, strict):
        assert "`ProxyError`" in passage and "`[Network]` line" in passage
    # R1-NET-1: an approval given once covers the asking cell, not the session.
    assert "approval card (one card per host at a time" in ask
    assert "covers only the cell that asked" in ask
    assert "once per host per session" not in ask
    assert "approval card" not in strict


def test_the_network_passages_send_papers_to_science_search_first():
    passages = (
        prompts.WEB_NETWORK_OPEN,
        prompts.WEB_NETWORK_HOST_ONLY,
        prompts.web_network_proxy_paragraph(
            {"categories": [], "granted": [], "mode": "ask"}
        ),
    )
    for passage in passages:
        assert "to find papers" not in passage
        assert "`science_search`" in passage
        assert passage.index("`science_search`") < passage.index("host.web_search")


def test_the_kernel_note_agrees(monkeypatch):
    from openai4s.kernel.constraints import kernel_constraints_note

    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    posture = {
        "mode": "enforce",
        "backend": "seatbelt",
        "raw_network": False,
    }
    note = kernel_constraints_note(posture=posture)
    assert "approval card" in note
    assert "[Network] line" in note
    assert "until the daemon restarts" in note


# --------------------------------------------------------------------------- #
#  LIT's request: what the literature category alone reaches
# --------------------------------------------------------------------------- #


def test_the_literature_category_alone_reaches_preprint_full_text_not_eutils(
    monkeypatch,
):
    monkeypatch.setattr(
        egress,
        "disabled_categories",
        lambda: frozenset(set(egress.EGRESS_CATEGORY_IDS) - {"literature"}),
    )
    for host in ("pubmed.ncbi.nlm.nih.gov", "www.biorxiv.org", "www.medrxiv.org"):
        assert egress.domain_in_allowlist(host), host
    # E-utilities also serves ClinVar, Gene and SRA: with NCBI / NIH switched
    # off it must stay off, or that switch would not stop those queries.
    for host in ("eutils.ncbi.nlm.nih.gov", "ftp.ncbi.nlm.nih.gov", "evilbiorxiv.org"):
        assert not egress.domain_in_allowlist(host), host


# --------------------------------------------------------------------------- #
#  A real kernel under the real Seatbelt boundary
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(sys.platform != "darwin", reason="Seatbelt is macOS-only")
def test_a_real_seatbelt_cell_refused_by_the_proxy_reports_the_host(
    tmp_path, monkeypatch, proxy
):
    import shutil

    from openai4s.kernel import Kernel
    from openai4s.server.agent_run import WebActionExecutor, WebEventSink

    if not shutil.which("sandbox-exec"):
        pytest.skip("Seatbelt is unavailable")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    monkeypatch.delenv("OPENAI4S_KERNEL_ALLOW_RAW_NETWORK", raising=False)
    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    monkeypatch.setattr(ep, "_SHARED", proxy.server)
    dispatcher = SimpleNamespace(frame_id="root-real", store=None, last_output=None)
    code = (
        "import urllib.request\n"
        "try:\n"
        "    urllib.request.urlopen('https://example.com/', timeout=60)\n"
        "except Exception as exc:\n"
        "    print(type(exc).__name__)\n"
    )
    with Kernel(cwd=str(tmp_path), dispatcher=dispatcher) as kernel:
        assert kernel.sandbox_status["egress_proxy"] == "on"
        executor = WebActionExecutor(
            dispatcher=lambda: dispatcher,
            apply_pending=lambda: None,
            execute_cell=lambda action: {
                "result": kernel.execute(action.code, origin="system"),
                "executed": True,
            },
            events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
            prose_nudge="submit-nudge",
            explore_nudge="explore-nudge",
        )
        outcome = executor.execute(
            CodeCell("python", code),
            ModelReply(content=f"```python\n{code}```"),
            RunState([]),
        )
    lines = [
        line
        for line in outcome.observation.splitlines()
        if line.startswith("[Network]")
    ]
    assert lines == [
        ep.egress_refusal_note(
            [{"host": ASKED, "code": "not_allowlisted", "detail": "", "count": 1}]
        )
    ]
    assert proxy.dialled == []
