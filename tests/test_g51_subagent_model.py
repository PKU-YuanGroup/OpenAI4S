"""G-51: a sub-agent model, as an instance default and a per-session override.

It is used only when a delegation spec names no model (or provider), and it
goes through the same ``child_llm_config`` checks as a model the spec named:
a saved profile's endpoint takes that destination's own credential, and an
endpoint nobody configured is refused before any budget is reserved.
"""

from __future__ import annotations

import json

import pytest

from openai4s.agent.child_model import ChildCredential
from openai4s.agent.delegation import (
    DelegationError,
    DelegationRunner,
    _child_config,
    _with_default_model,
)
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, model_options


def test_the_default_fills_only_a_spec_that_names_no_model():
    pick = lambda: "small-model"  # noqa: E731
    assert _with_default_model({"request": "x"}, pick)["model"] == "small-model"
    named = {"request": "x", "model": "own"}
    assert _with_default_model(named, pick) is named
    by_provider = {"request": "x", "provider": "claude"}
    assert _with_default_model(by_provider, pick) is by_provider
    assert "model" not in _with_default_model({"request": "x"}, lambda: None)

    def broken():
        raise RuntimeError("settings unreadable")

    assert "model" not in _with_default_model({"request": "x"}, broken)
    assert "model" not in _with_default_model({"request": "x"}, None)


def test_the_default_meets_the_same_destination_checks(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="parent-key", model="big"),
    )
    # A bare id stays on the parent's endpoint and keeps its credential.
    same = _child_config(cfg, _with_default_model({"request": "x"}, lambda: "small"))
    assert (same.llm.model, same.llm.api_key) == ("small", "parent-key")
    # A profile elsewhere takes that destination's own credential...
    moved = {
        "provider": "chatgpt",
        "model": "gpt-x",
        "base_url": "https://a.invalid/v1",
    }
    resolver = lambda _cfg: ChildCredential("profile-key", "profile")  # noqa: E731
    child = _child_config(
        cfg, _with_default_model({"request": "x"}, lambda: moved), resolver
    )
    assert (child.llm.provider, child.llm.api_key) == ("chatgpt", "profile-key")
    # ...and one nobody configured is refused, never sent the parent's key.
    with pytest.raises(DelegationError):
        _child_config(
            cfg, _with_default_model({"request": "x"}, lambda: moved), lambda _c: None
        )


def test_a_runner_carries_the_default_on_its_tree(tmp_path):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = DelegationRunner(cfg, default_model=lambda: "small")
    assert runner._tree.default_model() == "small"


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _call(cfg, runner, method, path, body=None):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-subagent"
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
def test_instance_default_and_session_override(tmp_path):
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k", model="m")
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    try:
        store = runner.store
        store.set_model_profiles(
            [
                {
                    "id": "mp-small",
                    "name": "Small",
                    "provider": "chatgpt",
                    "model": "gpt-small",
                    "base_url": "https://a.invalid/v1",
                    "revision": 1,
                }
            ]
        )
        fid = store.new_frame(kind="turn", project_id="default", status="ready")
        assert model_options.subagent_model_spec(store, fid) is None

        code, body = _call(
            cfg,
            runner,
            "PUT",
            "/settings/model-defaults",
            {"subagent_model": "mp-small"},
        )
        assert code == 200 and body["subagent_model"] == "mp-small"
        assert model_options.subagent_model_spec(store, fid) == {
            "provider": "chatgpt",
            "model": "gpt-small",
            "base_url": "https://a.invalid/v1",
        }

        code, body = _call(
            cfg,
            runner,
            "PATCH",
            f"/frames/{fid}/model-options",
            {"subagent_model": "tiny-model"},
        )
        assert code == 200
        assert body["effective_subagent_model"] == "tiny-model"
        assert body["subagent_model_source"] == "session"
        assert model_options.subagent_model_spec(store, fid) == "tiny-model"

        # "Same as the main model" wins over the instance default.
        _call(
            cfg,
            runner,
            "PATCH",
            f"/frames/{fid}/model-options",
            {"subagent_model": model_options.SAME_AS_MAIN},
        )
        assert model_options.subagent_model_spec(store, fid) is None
        # Clearing the override inherits the default again.
        _call(
            cfg, runner, "PATCH", f"/frames/{fid}/model-options", {"subagent_model": ""}
        )
        assert model_options.subagent_model_choice(store, fid) == (
            "mp-small",
            "default",
        )
    finally:
        runner.close()
