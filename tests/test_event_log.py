"""G-4: a default-on, size-capped event file under `<data_dir>/logs/`.

An hour of a running daemon left nine lines on stdout and an empty logs
directory; a first model call that stalled for four minutes left nothing to
look at afterwards. `openai4s.observability` now keeps `events.log` (JSON
lines, rotated, owner-only) on by default, independent of
`OPENAI4S_STRUCTURED_LOGS`, and the operational emitters write to it: daemon
start/stop, each model-call attempt with duration, retry and reason, tool
errors, approval waits, kernel spawn/exit. Ids, sizes, durations and reason
codes only -- never a prompt, message, key or file content.
"""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from openai4s import observability
from openai4s.config import get_config


@pytest.fixture
def data_dir(monkeypatch):
    cfg = get_config()  # the per-test data dir, created
    observability.close_event_file()
    monkeypatch.delenv(observability.LOG_FILE_ENV, raising=False)
    yield Path(cfg.data_dir)
    observability.close_event_file()


def _events(data_dir: Path) -> list[dict]:
    path = data_dir / "logs" / observability.EVENT_LOG_NAME
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line]


def _named(data_dir: Path, prefix: str) -> list[dict]:
    return [e for e in _events(data_dir) if e["event"].startswith(prefix)]


# --------------------------------------------------------------------------
# the sink
# --------------------------------------------------------------------------


def test_an_operational_event_lands_in_the_file_by_default(data_dir):
    observability.log_event("daemon.start", port=8760)

    path = data_dir / "logs" / "events.log"
    (event,) = _events(data_dir)
    assert event["event"] == "daemon.start" and event["port"] == 8760
    assert event["pid"] == os.getpid() and "ts" in event
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_only_the_operational_families_are_recorded(data_dir):
    observability.log_event("http_request", method="GET", path="/api/v1/x")
    observability.log_event("judgment", verdict="x")
    observability.log_event("unhandled_exception", surface="s", request_id="r-1")
    assert [e["event"] for e in _events(data_dir)] == ["unhandled_exception"]


def test_the_switch_turns_it_off(data_dir, monkeypatch):
    monkeypatch.setenv("OPENAI4S_LOG_FILE", "0")
    observability.log_event("daemon.start", port=1)
    assert not (data_dir / "logs" / "events.log").exists()


def test_it_never_creates_a_data_directory(tmp_path, monkeypatch):
    import openai4s.config as config_mod

    missing = tmp_path / "not-created"
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(missing))
    monkeypatch.setattr(config_mod, "_CONFIG", None)
    observability.close_event_file()
    observability.log_event("daemon.start", port=1)
    assert not missing.exists()


def test_it_rotates_at_its_cap(data_dir, monkeypatch):
    monkeypatch.setattr(observability, "_EVENT_LOG_MAX_BYTES", 2000)
    observability.close_event_file()
    for index in range(200):
        observability.log_event("kernel.spawn", worker="python", n=index)
    logs = data_dir / "logs"
    assert (logs / "events.log.1").exists()
    assert not (logs / f"events.log.{observability._EVENT_LOG_KEEP + 1}").exists()
    for path in logs.glob("events.log*"):
        assert path.stat().st_size <= 2000 + observability._EVENT_LINE_MAX
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_credentials_and_home_paths_never_reach_the_file(data_dir):
    secret = "sk-" + "a1b2c3d4" * 6
    observability.log_event(
        "tool.error", tool="bash", api_key=secret, where="/Users/someone/x"
    )
    text = (data_dir / "logs" / "events.log").read_text()
    assert secret not in text and "someone" not in text


# --------------------------------------------------------------------------
# model calls: start, end, retry, failure -- with reasons, without text
# --------------------------------------------------------------------------


def test_each_model_call_attempt_is_recorded_with_duration_and_retry(data_dir):
    from openai4s.llm import transport
    from openai4s.llm.models import TransportError

    calls = {"n": 0}

    def attempt():
        calls["n"] += 1
        if calls["n"] == 1:
            raise TransportError(
                "provider said: the secret prompt text",
                provider="deepseek",
                operation="post_json",
                status=429,
                retryable=True,
                retry_after=0.0,
            )
        return {"ok": True}

    result = transport._retry_loop(
        attempt,
        provider="deepseek",
        operation="post_json",
        max_attempts=None,
        base_backoff=0.0,
        max_backoff=0.0,
        retry_budget=None,
        sleep=lambda _s: None,
    )

    assert result == {"ok": True}
    kinds = [e["event"] for e in _named(data_dir, "llm.")]
    assert kinds == [
        "llm.call.start",
        "llm.call.error",
        "llm.call.retry",
        "llm.call.start",
        "llm.call.end",
    ]
    error = _named(data_dir, "llm.call.error")[0]
    assert error["reason"] == "rate_limited" and error["status"] == 429
    assert error["attempt"] == 1 and "duration_ms" in error
    retry = _named(data_dir, "llm.call.retry")[0]
    assert retry["attempt"] == 2 and "delay_s" in retry
    end = _named(data_dir, "llm.call.end")[0]
    assert end["provider"] == "deepseek" and end["duration_ms"] >= 0
    assert "secret prompt" not in (data_dir / "logs" / "events.log").read_text()


def test_a_timed_out_call_says_timeout(data_dir):
    from openai4s.llm import transport
    from openai4s.llm.models import LLMDeadlineExceeded

    def attempt():
        raise LLMDeadlineExceeded("no headers", provider="ark", operation="stream")

    with pytest.raises(LLMDeadlineExceeded):
        transport._retry_loop(
            attempt,
            provider="ark",
            operation="stream",
            max_attempts=None,
            base_backoff=0.0,
            max_backoff=0.0,
            retry_budget=None,
            sleep=lambda _s: None,
        )
    (error,) = _named(data_dir, "llm.call.error")
    assert error["reason"] == "timeout" and error["error"] == "LLMDeadlineExceeded"


# --------------------------------------------------------------------------
# tools, approvals, kernels, the daemon
# --------------------------------------------------------------------------


def test_a_failed_tool_call_is_recorded_without_its_text(data_dir):
    from openai4s.tools.registry import execute_tool_call

    text, ok = execute_tool_call(lambda *_a: None, {"name": "no_such_tool"})
    assert ok is False
    (event,) = _named(data_dir, "tool.error")
    assert event["tool"] == "no_such_tool" and event["reason"] == "unknown_tool"
    assert "duration_ms" in event and text not in json.dumps(event)


def test_an_approval_wait_is_recorded_from_start_to_resolution(data_dir):
    from openai4s.permissions import PermissionBroker
    from openai4s.store import get_store

    store = get_store(get_config().db_path)
    store.seed_default_permission_rules()
    broker = PermissionBroker()
    events: list[dict] = []
    broker.register_channel("frame-g4", events.append)
    outcome: dict = {}
    try:
        thread = threading.Thread(
            target=lambda: outcome.update(
                broker.gate(
                    store=store,
                    frame_id="frame-g4",
                    method="bash",
                    target="rm -rf secret-dir",
                    timeout=5,
                )
            )
        )
        thread.start()
        for _ in range(300):
            ask = next((e for e in events if e.get("type") == "await_permission"), None)
            if ask:
                break
            time.sleep(0.01)
        assert ask is not None
        broker.resolve(ask["decision_id"], allow=False, scope="once")
        thread.join(timeout=5)
    finally:
        broker.unregister_channel("frame-g4")

    start = _named(data_dir, "approval.wait.start")
    end = _named(data_dir, "approval.wait.end")
    assert [e["decision_id"] for e in start] == [ask["decision_id"]]
    assert end[0]["state"] == "denied" and end[0]["method"] == "bash"
    assert end[0]["waited_ms"] >= 0
    assert "secret-dir" not in (data_dir / "logs" / "events.log").read_text()


def test_a_kernel_spawn_and_exit_are_recorded(data_dir, tmp_path):
    from openai4s.kernel.manager import Kernel

    kernel = Kernel(cwd=str(tmp_path))
    try:
        assert kernel.is_alive()
    finally:
        kernel.shutdown()
    (spawn,) = _named(data_dir, "kernel.spawn")
    (exit_,) = _named(data_dir, "kernel.exit")
    assert spawn["worker"] == "python" and isinstance(spawn["worker_pid"], int)
    assert exit_["reason"] == "shutdown"
    assert exit_["worker_pid"] == spawn["worker_pid"]


def test_the_daemon_start_and_stop_are_recorded(data_dir):
    from openai4s.server import gateway

    class _Server:
        server_address = ("127.0.0.1", 8811)

        def serve_forever(self):
            raise KeyboardInterrupt

        def shutdown(self):
            pass

        def server_close(self):
            pass

    gateway.run_server(_Server())
    assert [e["event"] for e in _named(data_dir, "daemon.")] == [
        "daemon.start",
        "daemon.stop",
    ]
    assert _named(data_dir, "daemon.start")[0]["port"] == 8811
    assert "uptime_s" in _named(data_dir, "daemon.stop")[0]
