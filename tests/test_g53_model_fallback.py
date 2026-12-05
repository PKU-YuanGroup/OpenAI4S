"""G-53: a model profile may name a fallback profile.

When a turn's model call is refused for safety, stops empty, or the
transport gives up after its own retries without streaming anything, the
turn continues once on the fallback: the transcript says so, the declined
reply is metered, the fallback's own credential is used, and there is never
a second switch.
"""

from __future__ import annotations

import copy
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.llm import normalize_usage
from openai4s.llm.models import TransportError
from openai4s.server import gateway as gateway_mod
from openai4s.server.model_fallback import (
    TurnFallback,
    refusal_reason,
    transport_gave_up,
)
from openai4s.server.model_profiles import ModelProfileError, ModelProfileService

pytestmark = pytest.mark.stubbed_backend


def _fallback(resolved=("profile", "cfg-b"), cancelled=False):
    seen: dict = {"announced": [], "metered": []}

    def resolve():
        if resolved is None:
            return None
        return ({"id": "b", "name": "Model B"}, resolved[1])

    fallback = TurnFallback(
        resolve=resolve,
        announce=lambda line, detail: seen["announced"].append((line, detail)),
        meter_discarded=lambda reply: seen["metered"].append(reply),
        cancelled=lambda: cancelled,
        language="en",
    )
    return fallback, seen


def test_triggers_are_refusals_empty_stops_and_exhausted_transports():
    assert (
        refusal_reason({"content": "x", "finish_reason": "content_filter"}) == "refusal"
    )
    assert (
        refusal_reason({"content": "", "provider_finish_reason": "refusal"})
        == "refusal"
    )
    assert refusal_reason({"content": "", "finish_reason": "stop"}) == "empty"
    assert refusal_reason({"content": "", "finish_reason": "length"}) is None
    assert refusal_reason({"content": "", "tool_calls": [{"id": "c"}]}) is None
    assert refusal_reason({"content": "an answer", "finish_reason": "stop"}) is None

    assert transport_gave_up(TransportError("down", status=503)) is True
    assert transport_gave_up(TransportError("no connection")) is True
    assert transport_gave_up(TransportError("bad key", status=401)) is False
    assert (
        transport_gave_up(
            TransportError("cut mid-stream", status=503, output_committed=True)
        )
        is False
    )
    assert transport_gave_up(ValueError("not a transport")) is False


def test_one_switch_per_turn_and_the_declined_reply_is_metered():
    fallback, seen = _fallback()
    refused = {
        "content": "",
        "finish_reason": "content_filter",
        "usage": {"input_tokens": 9},
    }
    calls: list = []

    def invoke(cfg):
        calls.append(cfg)
        if cfg == "cfg-a":
            return refused
        # The fallback also declines: no second switch, no loop.
        return {"content": "", "finish_reason": "content_filter"}

    reply = fallback.call("cfg-a", invoke)
    assert calls == ["cfg-a", "cfg-b"]
    assert reply["finish_reason"] == "content_filter"
    assert seen["metered"] == [refused]
    assert len(seen["announced"]) == 1
    line, detail = seen["announced"][0]
    assert "declined this request" in line and "Model B" in line
    assert detail["reason"] == "refusal"
    # The rest of the turn stays on the fallback.
    fallback.call("cfg-a", invoke)
    assert calls[-1] == "cfg-b"
    assert len(seen["announced"]) == 1


def test_transport_failure_switches_but_not_after_output_or_without_a_fallback():
    fallback, seen = _fallback()

    def failing(cfg):
        if cfg == "cfg-a":
            raise TransportError("overloaded", status=529)
        return {"content": "ok"}

    assert fallback.call("cfg-a", failing) == {"content": "ok"}
    assert seen["announced"][0][1]["reason"] == "transport"

    committed, _ = _fallback()
    with pytest.raises(TransportError):
        committed.call(
            "cfg-a",
            lambda cfg: (_ for _ in ()).throw(
                TransportError("cut", status=503, output_committed=True)
            ),
        )

    none, seen_none = _fallback(resolved=None)
    with pytest.raises(TransportError):
        none.call("cfg-a", lambda cfg: (_ for _ in ()).throw(TransportError("x")))
    refused = {"content": "", "finish_reason": "refusal"}
    assert none.call("cfg-a", lambda cfg: refused) is refused
    assert seen_none["announced"] == []

    stopped, seen_stopped = _fallback(cancelled=True)
    assert stopped.call("cfg-a", lambda cfg: refused) is refused
    assert seen_stopped["announced"] == []


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        return self.events.append

    def broadcast(self, root_frame_id, event):
        self.events.append(event)


def _profiles(runner):
    service = ModelProfileService(
        runner.store, runner.cfg, providers=lambda: gateway_mod.PROVIDERS
    )
    a = service.create(
        {
            "name": "Model A",
            "provider": "chatgpt",
            "base_url": "https://a.invalid/v1",
            "model": "model-a",
            "api_key": "sk-test-key-a",
        }
    )
    b = service.create(
        {
            "name": "Model B",
            "provider": "chatgpt",
            "base_url": "https://b.invalid/v1",
            "model": "model-b",
            "api_key": "sk-test-key-b",
        }
    )
    service.activate(a["id"])
    return service, a, b


def test_profile_fallback_is_validated(tmp_path):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        service, a, b = _profiles(runner)
        with pytest.raises(ModelProfileError):
            service.edit(a["id"], {"fallback_profile_id": a["id"]})
        with pytest.raises(ModelProfileError):
            service.edit(a["id"], {"fallback_profile_id": "mp-missing"})
        edited, _ = service.edit(a["id"], {"fallback_profile_id": b["id"]})
        assert edited["fallback_profile_id"] == b["id"]
        cleared, _ = service.edit(a["id"], {"fallback_profile_id": ""})
        assert cleared["fallback_profile_id"] == ""
    finally:
        runner.close()


def test_a_refused_turn_continues_once_on_the_fallback(tmp_path, monkeypatch):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="k"),
        max_turns=3,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    try:
        service, a, b = _profiles(runner)
        service.edit(a["id"], {"fallback_profile_id": b["id"]})
        frame_id = runner.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )

        class Dispatcher:
            last_output = None

            def __call__(self, method, args):
                return {}

        def ensure_runtime(state):
            state.dispatcher = Dispatcher()
            if not state.messages:
                state.messages = [{"role": "system", "content": "sys"}]
            return state.dispatcher

        monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
        monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
        sent: list[tuple[str, str]] = []

        def fake_chat(messages, call_cfg, on_delta=None, **kwargs):
            sent.append((call_cfg.model, call_cfg.api_key))
            if call_cfg.model == "model-a":
                return {
                    "content": "",
                    "finish_reason": "content_filter",
                    "provider_finish_reason": "content_filter",
                    "usage": normalize_usage(
                        {"prompt_tokens": 40, "completion_tokens": 0}, "chatgpt"
                    ),
                }
            return {
                "content": "```python\nhost.submit_output({'files': []}, ['done'])\n```",
                "usage": normalize_usage(
                    {"prompt_tokens": 50, "completion_tokens": 5}, "chatgpt"
                ),
            }

        def fake_execute(state, code, origin, emit, stream=True, language="python"):
            state.dispatcher.last_output = {"output": {}, "completion_bullets": []}
            return {"result": {"stdout": "", "stderr": "", "error": None}}

        monkeypatch.setattr(gateway_mod, "chat", fake_chat)
        monkeypatch.setattr(runner, "_execute_and_log", fake_execute)
        result = runner.run_message(frame_id, "default", "Analyse this")

        assert result["status"] == "completed"
        # Once on A, then on B with B's own key; never back to A.
        assert sent == [("model-a", "sk-test-key-a"), ("model-b", "sk-test-key-b")]
        events = [e for e in hub.events if e.get("type") == "model_fallback"]
        assert len(events) == 1 and events[0]["reason"] == "refusal"
        assert events[0]["to_model"] == "model-b"
        # Said plainly in the stored transcript, not only live.
        stored = [
            row["content"]
            for row in runner.store.list_messages(frame_id)
            if row.get("role") == "assistant"
        ]
        assert any("fallback model Model B" in text for text in stored)
        # The declined call was paid for: its tokens are in the frame totals.
        frame = runner.store.get_frame(frame_id) or {}
        assert int(frame.get("input_tokens") or 0) >= 90
        groups = runner.store.list_action_groups(frame_id, branch_id=frame_id)
        models = {g.get("model") for g in groups if g.get("kind") == "code"}
        assert models == {"model-b"}
    finally:
        runner.close()
