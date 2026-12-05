"""H-67 with H-10: a harness-composed prompt suggests no skills.

A review follow-up turn is opened by text the harness writes ("correct the
report, table or figure ... review findings"). The skill suggestion read that
text as if it were a request and stored a "Suggested skills: literature-review,
figure-composer, ..." step in the conversation after every failed review (seen
in a real run with a scripted model). A review follow-up and the workbench's
"continue" prompts carry no request, so they suggest nothing; a person's own
message still does.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import message_origin
from openai4s.server import review_followup as followup_mod
from openai4s.skills_loader import SkillLoader

_META = {
    "review_step_id": "review-1",
    "findings": [
        {
            "id": 1,
            "severity": "high",
            "title": "The figure does not match the literature review table",
            "detail": "Figure 2 plots 12 papers; the review table lists 14.",
            "evidence": "papers.csv has 14 rows",
        }
    ],
    "language": "en",
}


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


def _suggestion_steps(tmp_path, monkeypatch, text, origin):
    from openai4s.server import gateway as gateway_mod

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    loader = SkillLoader(cfg=cfg).scoped(project_id="default", session_id=frame_id)
    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda state: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(
        gateway_mod, "chat", lambda *a, **k: {"content": "Noted.", "usage": {}}
    )
    monkeypatch.setattr(runner, "_skills_for", lambda state: loader)
    runner.cfg.max_turns = 1
    try:
        runner.run_message(frame_id, "default", text, origin=origin)
        return [
            s["title"]
            for s in runner.store.list_steps(frame_id)
            if str(s.get("title") or "").startswith("Suggested skills")
        ]
    finally:
        runner.store.close()


@pytest.mark.stubbed_backend
def test_a_review_follow_up_prompt_suggests_no_skills(tmp_path, monkeypatch):
    text = followup_mod.followup_text(_META)
    assert "figure" in text and "review" in text.lower()  # words skills are named for

    assert (
        _suggestion_steps(tmp_path, monkeypatch, text, message_origin.REVIEW_FOLLOWUP)
        == []
    )


@pytest.mark.stubbed_backend
def test_the_same_words_typed_by_a_person_still_suggest(tmp_path, monkeypatch):
    text = "Check whether the figure matches the literature review table."

    titles = _suggestion_steps(tmp_path, monkeypatch, text, None)
    assert len(titles) == 1 and "literature-review" in titles[0]


def test_the_kinds_with_no_request_are_harness_kinds():
    assert message_origin.NO_REQUEST_KINDS <= message_origin.HARNESS_KINDS
    assert message_origin.PLAN_EXECUTION not in message_origin.NO_REQUEST_KINDS
