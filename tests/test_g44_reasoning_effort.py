"""G-44: reasoning effort is a session option with an instance default.

The choice (``low`` / ``medium`` / ``high``) rides on the turn's
``LLMConfig.reasoning_effort`` and each wire maps it to its own parameter,
only where the capability table says it applies; anything else is reported as
not adjustable with a reason. ``OPENAI4S_LLM_REASONING_EFFORT`` keeps working
as the lowest-priority default on the wires it always reached.
"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.llm import reasoning
from openai4s.llm.providers.anthropic import _chat_anthropic
from openai4s.llm.providers.gemini import _chat_gemini
from openai4s.llm.providers.openai import _chat_openai
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

_MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]


def _sent_openai(cfg, model):
    sent: dict = {}

    def post_json(url, payload, headers, timeout):
        sent.update(payload)
        return {"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]}

    _chat_openai(
        _MESSAGES,
        cfg,
        "https://example.invalid/v1",
        model,
        1024,
        None,
        None,
        post_json=post_json,
        post_sse=None,
    )
    return sent


def _sent_anthropic(cfg, model, tool_choice=None):
    sent: dict = {}

    def post_json(url, payload, headers, timeout):
        sent.update(payload)
        return {"content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"}

    _chat_anthropic(
        _MESSAGES,
        cfg,
        "https://example.invalid",
        model,
        32000,
        None,
        None,
        tool_choice=tool_choice,
        post_json=post_json,
        post_sse=None,
    )
    return sent


def _sent_gemini(cfg, model):
    sent: dict = {}

    def post_json(url, payload, headers, timeout):
        sent.update(payload)
        return {
            "candidates": [{"content": {"role": "model", "parts": [{"text": "ok"}]}}]
        }

    _chat_gemini(
        _MESSAGES,
        cfg,
        "https://example.invalid",
        model,
        4096,
        None,
        None,
        post_json=post_json,
    )
    return sent


def _cfg(provider, effort=""):
    return LLMConfig(provider=provider, api_key="k", reasoning_effort=effort)


def test_each_wire_maps_the_choice_to_its_own_parameter(monkeypatch):
    monkeypatch.delenv("OPENAI4S_LLM_REASONING_EFFORT", raising=False)
    assert _sent_openai(_cfg("chatgpt", "low"), "gpt-5")["reasoning_effort"] == "low"
    ark = _sent_openai(_cfg("ark", "low"), "doubao-seed")
    assert ark["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in ark
    assert _sent_openai(_cfg("ark", "high"), "doubao-seed")["thinking"] == {
        "type": "enabled"
    }

    modern = _sent_anthropic(_cfg("claude", "medium"), "claude-opus-5-5")
    assert modern["output_config"] == {"effort": "medium"}
    assert "thinking" not in modern
    older = _sent_anthropic(_cfg("claude", "high"), "claude-sonnet-4-5")
    assert older["thinking"] == {"type": "enabled", "budget_tokens": 16384}
    assert "temperature" not in older
    # A forced tool choice cannot run with a thinking budget: nothing is sent.
    forced = _sent_anthropic(_cfg("claude", "high"), "claude-sonnet-4-5", "any")
    assert "thinking" not in forced

    flash = _sent_gemini(_cfg("gemini", "low"), "gemini-2.5-flash")
    assert flash["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 1024}
    three = _sent_gemini(_cfg("gemini", "high"), "gemini-3-pro")
    assert three["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "high"}


@pytest.mark.parametrize(
    "model", ["doubao-seed-evolving", "doubao-seed-2.1-pro", "kimi-k3.1-pro"]
)
def test_ark_medium_is_a_reasoning_effort_never_thinking_auto(monkeypatch, model):
    """Both Doubao Seed plan models answer `thinking.type = auto` with HTTP 400
    ("Unsupported thinking type for the current model: auto"), so a session
    set to Medium failed every call; `reasoning_effort = medium` is accepted
    by all eleven plan models (measured 2026-12-06)."""
    monkeypatch.delenv("OPENAI4S_LLM_REASONING_EFFORT", raising=False)
    sent = _sent_openai(_cfg("ark", "medium"), model)
    assert sent["reasoning_effort"] == "medium"
    assert "thinking" not in sent


@pytest.mark.parametrize("model", ["glm-5.3", "glm-5.3-flash", "GLM-5.3"])
def test_ark_low_never_sends_thinking_disabled_to_glm(monkeypatch, model):
    """GLM 5.3 and GLM 5.3 Flash refuse `thinking.type = disabled` (HTTP 400)
    and GLM 5.3 refuses `reasoning_effort = minimal`; `low` is the least they
    take, so Low (and every lowered auxiliary call) still reaches them."""
    monkeypatch.delenv("OPENAI4S_LLM_REASONING_EFFORT", raising=False)
    sent = _sent_openai(_cfg("ark", "low"), model)
    assert sent["reasoning_effort"] == "low"
    assert "thinking" not in sent
    high = _sent_openai(_cfg("ark", "high"), model)
    assert high["thinking"] == {"type": "enabled"}
    assert "reasoning_effort" not in high


def test_ark_effort_fields_cover_every_choice_and_nothing_else():
    assert reasoning.ark_effort_fields("low", "doubao-seed-evolving") == {
        "thinking": {"type": "disabled"}
    }
    assert reasoning.ark_effort_fields("low", "glm-5.3") == {"reasoning_effort": "low"}
    assert reasoning.ark_effort_fields("medium", "glm-5.3") == {
        "reasoning_effort": "medium"
    }
    assert reasoning.ark_effort_fields("high", "deepseek-v4-pro") == {
        "thinking": {"type": "enabled"}
    }
    assert reasoning.ark_effort_fields("", "doubao-seed-evolving") == {}
    assert reasoning.ark_effort_fields("auto", "doubao-seed-evolving") == {}


def test_least_thinking_copies_the_config_and_never_raises_a_budget():
    ark = LLMConfig(provider="ark", api_key="k", model="doubao-seed-evolving")
    lowered = reasoning.with_least_thinking(ark)
    assert lowered is not ark
    assert lowered.reasoning_effort == "low"
    assert (lowered.model, lowered.api_key) == ("doubao-seed-evolving", "k")
    # The caller's own config is untouched.
    assert ark.reasoning_effort == ""
    # An older Claude takes a fixed thinking budget: "low" would turn thinking
    # ON for a model that does not think by default, so nothing changes.
    older = LLMConfig(provider="claude", api_key="k", model="claude-sonnet-4-5")
    assert reasoning.with_least_thinking(older) is older
    # A local server is not adjustable at all.
    local = LLMConfig(provider="ollama", api_key="k", model="llama3")
    assert reasoning.with_least_thinking(local) is local
    # Not a dataclass (a test double): returned as it is.
    stub = object()
    assert reasoning.with_least_thinking(stub) is stub


def test_no_choice_sends_nothing_new_and_the_environment_still_works(monkeypatch):
    monkeypatch.delenv("OPENAI4S_LLM_REASONING_EFFORT", raising=False)
    assert "reasoning_effort" not in _sent_openai(_cfg("chatgpt"), "gpt-5")
    assert "output_config" not in _sent_anthropic(_cfg("claude"), "claude-opus-5-5")
    assert (
        "thinkingConfig"
        not in _sent_gemini(_cfg("gemini"), "gemini-3-pro")["generationConfig"]
    )
    monkeypatch.setenv("OPENAI4S_LLM_REASONING_EFFORT", "minimal")
    assert _sent_openai(_cfg("chatgpt"), "gpt-5")["reasoning_effort"] == "minimal"
    # The session's choice wins over the environment.
    assert _sent_openai(_cfg("chatgpt", "high"), "gpt-5")["reasoning_effort"] == "high"
    assert reasoning.responses_effort(_cfg("openai_responses", "low")) == "low"


def test_support_follows_the_capability_table():
    assert reasoning.effort_support("claude", "claude-opus-5-5")["supported"] is True
    assert reasoning.effort_support("ollama", "llama3")["reason"] == "local_server"
    assert reasoning.effort_support("claude", "proxy-model")["reason"] == (
        "unknown_model"
    )
    assert reasoning.effort_support("gemini", "gemini-1.5-pro")["supported"] is False
    assert reasoning.effort_support("ark", "")["parameter"] == "thinking.type"
    assert reasoning.effort_support("no-such-provider", "x")["supported"] is False


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _call(cfg, runner, method, path, body=None):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-effort"
    sent: dict = {}

    def _send(code, payload, ctype, extra=None):
        sent["code"] = code
        sent["body"] = json.loads(payload.decode("utf-8"))

    handler._send = _send
    handler.command = method
    handler.path = f"/api/v1{path}"
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(cfg.data_dir) or "",
    }
    handler._body = lambda: body or {}
    handler._route(method)
    return sent["code"], sent["body"]


@pytest.mark.stubbed_backend
def test_session_choice_and_instance_default_reach_the_turn_config(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("OPENAI4S_LLM_REASONING_EFFORT", raising=False)
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="claude", api_key="k", model="claude-opus-5-5"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        code, body = _call(cfg, runner, "GET", f"/frames/{fid}/model-options")
        assert code == 200
        assert body["reasoning_effort"] == ""
        assert body["reasoning_effort_source"] == "provider"
        assert body["reasoning_effort_support"]["supported"] is True
        assert body["reasoning_effort_support"]["parameter"] == "output_config.effort"

        code, body = _call(
            cfg,
            runner,
            "PUT",
            "/settings/model-defaults",
            {"default_reasoning_effort": "low"},
        )
        assert code == 200 and body["default_reasoning_effort"] == "low"
        state = runner._state(fid, "default")
        assert runner._llm_cfg(state).reasoning_effort == "low"

        code, body = _call(
            cfg,
            runner,
            "PATCH",
            f"/frames/{fid}/model-options",
            {"reasoning_effort": "high"},
        )
        assert code == 200
        assert body["effective_reasoning_effort"] == "high"
        assert body["reasoning_effort_source"] == "session"
        assert runner._llm_cfg(state).reasoning_effort == "high"
        # Back to the default.
        _call(
            cfg,
            runner,
            "PATCH",
            f"/frames/{fid}/model-options",
            {"reasoning_effort": ""},
        )
        assert runner._llm_cfg(state).reasoning_effort == "low"

        code, body = _call(
            cfg,
            runner,
            "PATCH",
            f"/frames/{fid}/model-options",
            {"reasoning_effort": "extreme"},
        )
        assert code == 400 and body.get("code") == "invalid_reasoning_effort"
        assert replace(_cfg("claude"), reasoning_effort="x").reasoning_effort == "x"
    finally:
        runner.close()


def test_adding_the_effort_never_refills_the_credential_or_endpoint(
    tmp_path, monkeypatch
):
    """``dataclasses.replace`` re-runs ``LLMConfig.__post_init__``, which fills
    an empty key, endpoint or model from the environment -- the generic key of
    another provider included. Carrying the effort must change nothing else."""

    from openai4s.server import model_options
    from openai4s.store import Store

    monkeypatch.setenv("OPENAI4S_LLM_API_KEY", "sk-environment-generic")
    monkeypatch.setenv("OPENAI4S_LLM_BASE_URL", "https://env.invalid/v1")
    keyless = LLMConfig(provider="ollama", api_key="", model="llama-local")
    keyless.api_key = ""
    keyless.base_url = ""
    store = Store(tmp_path / "effort.db")
    try:
        store.set_setting(model_options.DEFAULT_EFFORT_KEY, "high")
        carried = model_options.with_effort(keyless, store, None)
        assert carried.reasoning_effort == "high"
        assert (carried.api_key, carried.base_url, carried.model) == (
            "",
            "",
            "llama-local",
        )
        assert keyless.reasoning_effort == ""
    finally:
        store.close()
