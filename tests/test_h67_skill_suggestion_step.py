"""H-67: a turn's skill suggestion is a step, closed with what was loaded.

The G-123 suggestion went only into the model's copy of the message: not
stored, not shown, so nobody could tell afterwards which skills a turn had
been pointed at or whether the model used them. It is now a ``skill`` step
("Suggested skills: A, B") opened at the start of the turn and closed at its
end with the skills the turn loaded (new ``skill_loaded`` events of the
session) and those it did not; a strong match (H-66) left unloaded is a
warning. Measured on the bundled corpus with the real capability store.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server.skill_match_step import SkillMatchStep
from openai4s.skills_loader import SkillLoader

_REQUEST = (
    "Do a literature review of deep learning methods for protein structure "
    "prediction, with a table of the key papers and their DOIs"
)


@pytest.fixture
def cfg(tmp_path):
    return Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )


def _loader(cfg, session_id):
    return SkillLoader(cfg=cfg).scoped(project_id="default", session_id=session_id)


def _load(loader, name):
    loader.capabilities.record_event("skill", name, "skill_loaded", metadata={})


def test_the_step_opens_with_the_suggestion_and_closes_with_the_load(cfg):
    loader = _loader(cfg, "sess-a")
    events: list[dict] = []
    match = SkillMatchStep.begin(
        loader, _REQUEST, session_id="sess-a", sink=events.append
    )

    assert match.note and "literature-review" in match.note
    (begin,) = events
    assert begin["phase"] == "begin" and begin["kind"] == "skill"
    assert begin["title"] == "Suggested skills: literature-review"
    assert begin["input"] == {
        "skills": ["literature-review"],
        "required": ["literature-review"],
    }

    _load(loader, "literature-review")  # the model loaded it during the turn
    end = match.finish()
    assert end is not None and events[-1] is end
    assert end["status"] == "done" and end["summary"] == "loaded literature-review"
    assert end["output"]["loaded"] == ["literature-review"]
    assert match.finish() is None  # closed once


def test_a_strong_match_left_unloaded_closes_as_a_warning(cfg):
    loader = _loader(cfg, "sess-b")
    _load(_loader(cfg, "sess-other"), "literature-review")  # another session
    events: list[dict] = []
    match = SkillMatchStep.begin(
        loader, _REQUEST, session_id="sess-b", sink=events.append
    )
    end = match.finish()
    assert end["status"] == "warning"
    assert end["summary"] == "not loaded literature-review"
    assert end["output"]["not_loaded"] == ["literature-review"]


def test_a_skill_loaded_in_an_earlier_turn_is_not_suggested_again(cfg):
    loader = _loader(cfg, "sess-c")
    _load(loader, "literature-review")
    events: list[dict] = []
    match = SkillMatchStep.begin(
        loader, _REQUEST, session_id="sess-c", sink=events.append
    )
    assert "literature-review" not in match.note
    assert events == [] and match.finish() is None


def test_no_sink_or_no_match_records_nothing_and_never_raises(cfg):
    loader = _loader(cfg, "sess-d")
    quiet = SkillMatchStep.begin(loader, "thanks!", session_id="sess-d", sink=None)
    assert quiet.note == "" and quiet.finish() is None

    def broken(_event):
        raise RuntimeError("sink down")

    match = SkillMatchStep.begin(loader, _REQUEST, session_id="sess-d", sink=broken)
    assert match.note  # the model still gets the line
    assert match.finish() is None


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _StubDispatcher:
    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        return {"ok": True}


@pytest.mark.stubbed_backend
def test_a_web_turn_stores_the_suggestion_step(cfg, monkeypatch):
    from openai4s.server import gateway as gateway_mod

    runner = gateway_mod.SessionRunner(cfg, _Hub())
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    loader = _loader(cfg, frame_id)

    def chat(messages, *_args, **_kwargs):
        _load(loader, "literature-review")  # as if load_skill ran this turn
        return {"content": "Noted.", "usage": {}}

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda state: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    monkeypatch.setattr(runner, "_skills_for", lambda state: loader)
    runner.cfg.max_turns = 1

    runner.run_message(frame_id, "default", _REQUEST)

    steps = [
        s
        for s in runner.store.list_steps(frame_id)
        if str(s.get("title") or "").startswith("Suggested skills")
    ]
    assert len(steps) == 1
    (step,) = steps
    assert step["kind"] == "skill"
    assert step["title"] == "Suggested skills: literature-review"
    assert step["status"] == "done"
    assert step["summary"] == "loaded literature-review"
    runner.store.close()
