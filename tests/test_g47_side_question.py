"""G-47: a side question answered from the session's context, stored nowhere.

One metered model call, no tools, the history rendered as plain text so any
wire accepts it, and nothing written to the transcript, the Action Ledger or
the running turn's history.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.llm import normalize_usage
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, side_question

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _post(cfg, runner, path, body):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-btw"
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


_HISTORY = [
    {"role": "system", "content": "the agent's system prompt"},
    {"role": "user", "content": "Fit a Cox model to cohort.csv"},
    {
        "role": "assistant",
        "content": "Loading the data.",
        "tool_calls": [{"id": "c1", "name": "read_file", "arguments": {}}],
    },
    {"role": "tool", "tool_call_id": "c1", "name": "read_file", "content": "id,age"},
]


def test_the_history_is_rendered_as_text_without_the_system_prompt():
    text = side_question.render_transcript(_HISTORY)
    assert "the agent's system prompt" not in text
    assert "[called: read_file]" in text
    assert "tool result (read_file)" in text
    long = [{"role": "user", "content": "x" * 50_000}, *_HISTORY[1:]]
    clipped = side_question.render_transcript(long, limit=1_000)
    assert clipped.startswith("[1 earlier messages are not shown]")
    messages = side_question.request_messages(_HISTORY, "Which file is it?")
    assert [m["role"] for m in messages] == ["system", "user"]
    assert messages[1]["content"].endswith("Side question: Which file is it?")


def test_a_side_question_is_answered_metered_and_stored_nowhere(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        state = runner._state(fid, "default")
        state.messages = [dict(m) for m in _HISTORY]
        before_history = json.dumps(state.messages)
        seen: list = []

        def fake_chat(messages, call_cfg, **kwargs):
            seen.append((messages, kwargs))
            return {
                "content": "It is cohort.csv.",
                "usage": normalize_usage(
                    {"prompt_tokens": 120, "completion_tokens": 8}, "chatgpt"
                ),
            }

        monkeypatch.setattr(gateway_mod, "chat", fake_chat)
        code, body = _post(
            cfg, runner, f"/frames/{fid}/side-question", {"question": "Which file?"}
        )
        assert code == 200, body
        assert body["answer"] == "It is cohort.csv."
        messages, kwargs = seen[0]
        assert "tools" not in kwargs
        assert "Fit a Cox model" in messages[1]["content"]
        # Nothing written: no rows, no ledger groups, the history untouched.
        assert runner.store.list_messages(fid) == []
        assert runner.store.list_action_groups(fid, branch_id=fid) == []
        assert json.dumps(state.messages) == before_history
        # Metered like any daemon-owned call.
        frame = runner.store.get_frame(fid) or {}
        assert int(frame.get("input_tokens") or 0) == 120

        code, body = _post(
            cfg, runner, f"/frames/{fid}/side-question", {"question": " "}
        )
        assert code == 400
    finally:
        runner.close()


def test_busy_and_no_model_are_refused_with_a_reason(tmp_path, monkeypatch):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        monkeypatch.setattr(gateway_mod, "chat", lambda *a, **k: {"content": "x"})
        side_question._BUSY.add(fid)
        try:
            code, body = _post(
                cfg, runner, f"/frames/{fid}/side-question", {"question": "q"}
            )
        finally:
            side_question._BUSY.discard(fid)
        assert code == 409 and body.get("code") == "side_question_busy"

        original = runner._llm_cfg
        monkeypatch.setattr(
            runner,
            "_llm_cfg",
            lambda st, **k: replace(original(st, **k), provider="claude", api_key=""),
        )
        monkeypatch.setattr(
            LLMConfig, "__post_init__", lambda self: None, raising=False
        )
        code, body = _post(
            cfg, runner, f"/frames/{fid}/side-question", {"question": "q"}
        )
        assert code == 409 and body.get("code") == "no_model"
    finally:
        runner.close()
