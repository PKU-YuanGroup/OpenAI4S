"""H-13: the Reviewer defaults to a second model when one is configured.

The reviewer used to default to the model that wrote the answer, and the card
did not say who reviewed. Now, with no Review model chosen, the first usable
saved model that is not the agent's reviews; with only one model, the record
says the same model reviewed. An explicit Review model always wins.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from types import SimpleNamespace

from openai4s.config import LLMConfig
from openai4s.server.reviews import ReviewPorts, ReviewService

AGENT = LLMConfig(
    provider="deepseek", api_key="agent-key", model="worker-model", timeout_s=60
)


class _Store:
    def __init__(self, profiles=(), settings=None) -> None:
        self.profiles = list(profiles)
        self.settings = dict(settings or {})
        self.steps: list[dict] = []

    def get_setting(self, key, default=None):
        return self.settings.get(key, default)

    def set_setting(self, key, value):
        self.settings[key] = value

    def list_model_profiles(self):
        return self.profiles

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

    @contextmanager
    def execution_barrier(self):
        yield


class _Immediate:
    def __call__(self, *, target, name, daemon):
        return SimpleNamespace(start=target)


def _profile(model, provider="claude", key="profile-key", **extra):
    return {
        "id": f"id-{model}",
        "name": model,
        "provider": provider,
        "model": model,
        "base_url": f"https://{provider}.example.test/v1",
        "api_key": key,
        **extra,
    }


def _service(store, seen=None):
    def review(evidence, cfg, _root=None):
        if seen is not None:
            seen.append(cfg)
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    ports = ReviewPorts(
        state_for=lambda *_a: _State(),
        emitter_for=lambda _root: (lambda _event: None),
        llm_config_for=lambda _state: AGENT,
        review_evidence=review,
        providers=lambda: {"deepseek": {}, "claude": {}, "chatgpt": {}},
        clean_api_key=lambda value: str(value or ""),
        resolve_profile_key=lambda profile: str(profile.get("api_key") or ""),
        job_factory=lambda *_a: None,
        busy_error=lambda code, message: RuntimeError(message),
        profile_credential=lambda profile: SimpleNamespace(
            usable=bool(profile.get("api_key")), api_key=profile.get("api_key") or ""
        ),
        thread_factory=_Immediate(),
    )
    return ReviewService(store=store, lock=threading.Lock(), jobs={}, ports=ports)


def _review(store):
    seen: list = []
    service = _service(store, seen)
    result = service.run(
        _State(),
        lambda _event: None,
        user_text="q",
        assistant_text="a",
        artifact_versions_before={},
        cell_count_before=0,
    )
    step = next(step for step in store.steps if step["kind"] == "review")
    return seen[0], result, step


def test_a_second_usable_model_reviews_by_default():
    store = _Store(
        [
            _profile("worker-model", provider="deepseek"),
            _profile("no-key-model", key=""),
            _profile("gone-model", deleted_at=123),
            _profile("second-model"),
        ]
    )
    config, result, step = _review(store)
    assert (config.provider, config.model) == ("claude", "second-model")
    assert config.base_url == "https://claude.example.test/v1"
    assert config.api_key == "profile-key"
    reviewer = {
        "model": "second-model",
        "provider": "claude",
        "choice": "second_model",
        "same_model_as_agent": False,
    }
    assert step["input"]["reviewer"] == reviewer
    assert result["reviewer"] == reviewer
    assert step["output"]["reviewer"] == reviewer


def test_with_one_model_the_record_says_the_same_model_reviewed():
    store = _Store([_profile("worker-model", provider="deepseek")])
    config, result, step = _review(store)
    assert config.model == "worker-model" and config.api_key == "agent-key"
    assert result["reviewer"] == {
        "model": "worker-model",
        "provider": "deepseek",
        "choice": "agent",
        "same_model_as_agent": True,
    }
    assert step["input"]["reviewer"]["same_model_as_agent"] is True


def test_an_explicit_review_model_always_wins():
    profiles = [_profile("worker-model", provider="deepseek"), _profile("second-model")]
    # The instance names the agent's own model: no automatic second model.
    config, result, _step = _review(
        _Store(profiles, {"reviewer_model": "worker-model"})
    )
    assert config.model == "worker-model"
    assert result["reviewer"]["choice"] == "instance"
    assert result["reviewer"]["same_model_as_agent"] is True
    # The session menu's "agent model" sentinel is an explicit choice too.
    config, result, _step = _review(
        _Store(profiles, {"review:model:frame": "__agent__"})
    )
    assert config.model == "worker-model"
    assert result["reviewer"]["choice"] == "session"
    # And a session choice beats the instance's.
    config, result, _step = _review(
        _Store(
            [*profiles, _profile("third-model", provider="chatgpt")],
            {"reviewer_model": "second-model", "review:model:frame": "third-model"},
        )
    )
    assert (config.provider, config.model) == ("chatgpt", "third-model")
    assert result["reviewer"]["choice"] == "session"
