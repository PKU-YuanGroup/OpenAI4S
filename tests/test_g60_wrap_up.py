"""G-60: "Wrap up now" beside the amber token chip.

The chip keeps the owner's design; its one action queues a request already
marked "insert at next step" (``POST /frames/{id}/message`` with
``steer: true``), so the running turn reads it at its next step through the
G-48 path. With no agent turn running it is refused, never started as a turn.
"""

from __future__ import annotations

import copy
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, steering

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        return self.events.append

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.events.append(event)


def _runner(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=4,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    return cfg, hub, runner, frame_id


def _post(cfg, hub, runner, path, body):
    handler = object.__new__(gateway_mod.make_handler(cfg, hub, runner))
    handler._correlation_id = "req-wrap"
    sent: dict = {}

    def _send(code, payload, ctype, extra=None):
        sent["code"] = code
        sent["body"] = json.loads(payload.decode("utf-8"))

    handler._send = _send
    handler.command = "POST"
    handler.path = f"/api/v1{path}"
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(cfg.data_dir) or "",
    }
    handler._body = lambda: body
    handler._route("POST")
    return sent["code"], sent["body"]


def test_wrap_up_with_no_running_turn_is_refused_and_starts_nothing(
    tmp_path, monkeypatch
):
    cfg, hub, runner, frame_id = _runner(tmp_path)
    started: list = []
    monkeypatch.setattr(
        gateway_mod.SessionRunner,
        "run_message",
        lambda self, *a, **k: started.append(a) or {"status": "completed"},
    )
    try:
        code, body = _post(
            cfg,
            hub,
            runner,
            f"/frames/{frame_id}/message",
            {"request": "Please wrap up now", "wait": False, "steer": True},
        )
        assert code == 409
        assert body.get("code") == "no_running_turn"
        assert started == []
        assert not (runner.executions.snapshot(frame_id).get("queue") or [])
    finally:
        runner.close()


def test_wrap_up_joins_the_running_turn_at_its_next_step(tmp_path, monkeypatch):
    cfg, hub, runner, frame_id = _runner(tmp_path)
    holder: dict = {}

    class Dispatcher:
        last_output = None

        def __call__(self, method, args):
            code, body = _post(
                cfg,
                hub,
                runner,
                f"/frames/{frame_id}/message",
                {"request": "Please wrap up now", "wait": False, "steer": True},
            )
            holder["accepted"] = (code, body)
            queue = runner.executions.snapshot(frame_id).get("queue") or []
            holder["marked"] = [
                (item.get("metadata") or {}).get("steer") for item in queue
            ]
            return {"entries": []}

    def ensure_runtime(state):
        state.dispatcher = Dispatcher()
        if not state.messages:
            state.messages = [{"role": "system", "content": "sys"}]
        return state.dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    call = {
        "id": "call-1",
        "wire_id": "call-1",
        "name": "list_dir",
        "ordinal": 0,
        "raw_arguments": '{"path":"."}',
        "arguments": {"path": "."},
        "parse_error": None,
        "provider_meta": {},
    }
    sent: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        sent.append(copy.deepcopy(list(messages)))
        if len(sent) == 1:
            return {
                "content": "",
                "usage": {},
                "tool_calls": [call],
                "assistant_message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [call],
                },
            }
        return {
            "content": "```python\nhost.submit_output({'files': []}, ['done'])\n```",
            "usage": {},
        }

    def fake_execute(state, code, origin, emit, stream=True, language="python"):
        state.dispatcher.last_output = {"output": {}, "completion_bullets": []}
        return {"result": {"stdout": "", "stderr": "", "error": None}}

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(runner, "_execute_and_log", fake_execute)
    try:
        result = runner.run_message(frame_id, "default", "Long analysis")
        assert result["status"] == "completed"
        code, _body = holder["accepted"]
        assert code == 202
        # Queued already marked: no second request is needed to join the turn.
        assert holder["marked"] == [True]
        assert len(sent) == 2
        assert sent[1][-1]["content"] == steering.model_text("Please wrap up now")
        assert sent[1][-2]["role"] == "tool"
    finally:
        runner.close()
