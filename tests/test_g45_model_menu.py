"""G-45: the composer's model menu shows where each model comes from and
what it can do, so ``GET /models`` carries ``source`` and capability tags
read from the same capability resolution a request uses."""

from __future__ import annotations

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.model_profiles import ModelProfileService

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def test_models_entries_carry_source_and_capability_tags(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="claude", api_key="k", model="claude-opus-5-5"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        service = ModelProfileService(
            runner.store, runner.cfg, providers=lambda: gateway_mod.PROVIDERS
        )
        service.create(
            {
                "name": "Local",
                "provider": "ollama",
                "base_url": "http://127.0.0.1:11434/v1",
                "model": "llama-local",
                "api_key": "",
            }
        )
        entries = service.models_payload("")["models"]["default"]
        live = entries[0]
        assert live["source"] == "environment"
        assert live["reasoning"] is True
        profile = next(e for e in entries if e.get("profile_id"))
        assert profile["source"] == "profile"
        assert isinstance(profile["vision"], bool)
        assert isinstance(profile["reasoning"], bool)
    finally:
        runner.close()


def test_an_unknown_provider_gets_no_tags_rather_than_a_guess():
    assert ModelProfileService._picker_tags("no-such", "x", "") == {
        "vision": False,
        "reasoning": False,
    }
