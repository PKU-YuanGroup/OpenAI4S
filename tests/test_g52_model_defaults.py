"""G-52: the instance's model defaults in one place.

``GET/PUT /settings/model-defaults`` carries the reasoning effort, sub-agent
model, review model and title model together (the default model stays on the
Models page, which the Settings section links to). The review and title
models are the settings ``server/reviews.py`` and ``server/titles.py`` read,
and ``OPENAI4S_TITLE_MODEL`` is reported as the value standing behind the
title model.
"""

from __future__ import annotations

import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, team_policy
from openai4s.server.titles import TITLE_MODEL_SETTING

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _call(cfg, runner, method, path, body=None):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-defaults"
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


def test_the_model_defaults_read_and_save_together(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_TITLE_MODEL", "cheap-title-model")
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        code, body = _call(cfg, runner, "GET", "/settings/model-defaults")
        assert code == 200
        assert body["env_title_model"] == "cheap-title-model"
        assert {
            "default_reasoning_effort",
            "subagent_model",
            "reviewer_model",
            "title_model",
        } <= set(body)

        code, body = _call(
            cfg,
            runner,
            "PUT",
            "/settings/model-defaults",
            {
                "default_reasoning_effort": "medium",
                "reviewer_model": "review-model",
                "title_model": "title-model",
            },
        )
        assert code == 200
        assert (body["reviewer_model"], body["title_model"]) == (
            "review-model",
            "title-model",
        )
        # The settings the reviewer and the title writer already read.
        assert runner.store.get_setting("reviewer_model") == "review-model"
        assert runner.store.get_setting(TITLE_MODEL_SETTING) == "title-model"

        code, body = _call(
            cfg, runner, "PUT", "/settings/model-defaults", {"title_model": "a\nb"}
        )
        assert code == 400 and body.get("code") == "invalid_model_id"
        assert runner.store.get_setting(TITLE_MODEL_SETTING) == "title-model"
    finally:
        runner.close()


def test_writing_the_defaults_is_instance_config():
    assert team_policy.is_instance_config("PUT", "/settings/model-defaults")
    assert not team_policy.is_instance_config("GET", "/settings/model-defaults")
