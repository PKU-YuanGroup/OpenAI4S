"""Auxiliary model calls ask for the least thinking the model allows.

Measured on doubao-seed-evolving (2026-12-06), with the model's default
thinking: the automatic Reviewer spent 1 471 of its 1 515 tokens reasoning
under a 1 800-token cap and every review ended "no valid JSON object", 59-87 s
after the answer; the memory capture, capped at 600 tokens, produced 4 914
(4 656 reasoning) over 94 s. The title call already lowered its thinking
(H-34); the Reviewer, the memory capture and the context summarizer now do
the same through ``reasoning.with_least_thinking``. The agent's own calls keep
the session's choice.
"""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest

from openai4s import memory_prefs
from openai4s.agent import compaction as comp_mod
from openai4s.config import Config, LLMConfig
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.server.reviews import ReviewPorts, ReviewService
from openai4s.store import get_store

ARK = LLMConfig(provider="ark", api_key="ark-key", model="doubao-seed-evolving")
OLD_CLAUDE = LLMConfig(provider="claude", api_key="k", model="claude-sonnet-4-5")


class _ReviewStore:
    def __init__(self) -> None:
        self.steps: list[dict] = []

    def get_setting(self, key, default=None):
        return default

    def set_setting(self, key, value):
        pass

    def list_model_profiles(self):
        return []

    def add_step(self, **fields):
        self.steps.append(dict(fields))

    def update_step(self, step_id, **fields):
        next(step for step in self.steps if step["step_id"] == step_id).update(fields)

    def list_artifacts(self, _filters):
        return []

    def resolve_artifact_path(self, _artifact_id):
        return None

    def list_cells(self, _root):
        return []

    def step_count(self, _root):
        return len(self.steps)

    def list_steps(self, _root, *, start=0, limit=200):
        return self.steps[start : start + limit]

    def add_frame_tokens(self, *_args, **_kwargs):
        pass


class _State:
    root_frame_id = "frame"

    def __init__(self) -> None:
        self.cancel = threading.Event()
        self.dispatcher = SimpleNamespace(last_output=None)


def _review_config(agent: LLMConfig) -> LLMConfig:
    seen: list = []

    def review(evidence, cfg, _root=None):
        seen.append(cfg)
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    ports = ReviewPorts(
        state_for=lambda *_a: _State(),
        emitter_for=lambda _root: (lambda _event: None),
        llm_config_for=lambda _state: agent,
        review_evidence=review,
        providers=lambda: {"ark": {}, "claude": {}},
        clean_api_key=lambda value: str(value or ""),
        resolve_profile_key=lambda profile: str(profile.get("api_key") or ""),
        job_factory=lambda *_a: None,
        busy_error=lambda code, message: RuntimeError(message),
        profile_credential=lambda profile: SimpleNamespace(usable=False, api_key=""),
        thread_factory=lambda *, target, name, daemon: SimpleNamespace(start=target),
    )
    store = _ReviewStore()
    service = ReviewService(store=store, lock=threading.Lock(), jobs={}, ports=ports)
    service.run(
        _State(),
        lambda _event: None,
        user_text="q",
        assistant_text="a",
        artifact_versions_before={},
        cell_count_before=0,
    )
    return seen[0]


def test_the_reviewer_asks_for_the_least_thinking():
    used = _review_config(ARK)
    assert used.reasoning_effort == "low"
    assert (used.model, used.api_key) == ("doubao-seed-evolving", "ark-key")
    # The session's own config is untouched.
    assert ARK.reasoning_effort == ""


def test_the_reviewer_never_switches_thinking_on():
    """A fixed-budget Claude does not think by default; "low" would turn it on."""
    assert _review_config(OLD_CLAUDE).reasoning_effort == ""


@pytest.fixture
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def test_the_memory_capture_asks_for_the_least_thinking(tmp_path, capture_on):
    store = get_store(Config(data_dir=tmp_path).db_path)
    seen: list = []

    def chat_call(messages, cfg, **kwargs):
        seen.append((cfg, kwargs))
        return {"content": json.dumps([]), "usage": {}}

    service = MemoryAutoCapture(store=lambda: store, chat_call=chat_call)
    service.capture(
        "frame-1",
        "proj_x",
        "I always use edgeR for differential expression in my lab's projects.",
        ARK,
    )

    assert seen, "the capture made no model call"
    cfg, kwargs = seen[0]
    assert cfg.reasoning_effort == "low"
    assert cfg.api_key == "ark-key"
    assert kwargs["max_tokens"] == 600
    assert ARK.reasoning_effort == ""


def test_the_context_summarizer_asks_for_the_least_thinking(monkeypatch):
    seen: list = []

    def chat(request, cfg, **kwargs):
        seen.append(cfg)
        return {"content": "## Summary\nthings happened", "usage": {}}

    monkeypatch.setattr(comp_mod, "chat", chat)
    summary = comp_mod._summary_chunk(
        [{"role": "user", "content": "x"}],
        SimpleNamespace(llm=ARK),
        256,
        None,
    )

    assert "things happened" in summary
    assert seen[0].reasoning_effort == "low"
    assert seen[0].api_key == "ark-key"
    assert ARK.reasoning_effort == ""
