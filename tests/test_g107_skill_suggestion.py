"""G-107: a reusable turn offers "Save as a skill" under its answer.

The workbench has a Save as skill flow, but the agent never pointed at it.
After a completed turn whose work looks reusable -- the model set `reusable`
in its completion, or the turn ran several successful cells over input files
-- the final answer carries `skill_suggestion` (on its stored row and as a
live event), and the workbench shows a chip that opens the existing editor.
Nothing is saved automatically.
"""

from __future__ import annotations

from types import SimpleNamespace

from openai4s.agent.finalize import validate_finalize_arguments
from openai4s.server import skill_suggestion
from openai4s.server.gateway import make_handler
from tests.test_review import _Hub, _review_context


def _cells(n, **extra):
    return [{"status": "ok", "error": None, **extra} for _ in range(n)]


def test_the_model_flag_wins_either_way():
    yes = {"output": {"summary": "Done", "reusable": True}}
    no = {"output": {"summary": "Done", "reusable": False}}
    assert skill_suggestion.decide(yes, [], had_inputs=False) == {
        "reason": "model",
        "cells": 0,
    }
    assert skill_suggestion.decide(no, _cells(9), had_inputs=True) is None


def test_without_the_flag_several_cells_over_input_files_count():
    plain = {"output": {"summary": "Done"}}
    assert skill_suggestion.decide(plain, _cells(3), had_inputs=True) == {
        "reason": "repeatable",
        "cells": 3,
    }
    # Files the cells read count as inputs too (stored as JSON text).
    assert skill_suggestion.decide(
        plain, _cells(3, files_read='["plate.csv"]'), had_inputs=False
    )
    assert (
        skill_suggestion.decide(plain, _cells(3, files_read="[]"), had_inputs=False)
        is None
    )
    assert skill_suggestion.decide(plain, _cells(2), had_inputs=True) is None
    failed = _cells(2) + [{"status": "error", "error": "boom"}]
    assert skill_suggestion.decide(plain, failed, had_inputs=True) is None


def test_finalize_accepts_the_flag():
    base = {"summary": "Done", "completion_bullets": ["Processed the plate"]}
    assert validate_finalize_arguments({**base, "reusable": True}) is None
    assert validate_finalize_arguments({**base, "reusable": "yes"})


def test_a_reusable_answer_carries_the_suggestion_live_and_on_reload(
    monkeypatch, tmp_path
):
    cfg, hub, runner, store, fid, _st = _review_context(tmp_path)
    store.update_frame(fid, name="Plate session")

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)

    def loop(st, _emit, visible):
        st.last_engine_completion = {
            "output": {
                "summary": "Processed plate 1: 3 of 8 compounds are reliable.",
                "reusable": True,
            },
            "completion_bullets": ["Processed the plate"],
        }
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    result = runner.run_message(fid, "default", "Process this plate")
    assert result["status"] == "completed"

    live = [e for e in hub.events if e.get("type") == "skill_suggestion"]
    assert len(live) == 1 and live[0]["reason"] == "model"

    answers = [m for m in store.list_messages(fid) if m.get("role") == "assistant"]
    marked = [m for m in answers if skill_suggestion.stored(m)]
    assert len(marked) == 1
    assert "3 of 8 compounds" in marked[0]["content"]

    handler = object.__new__(make_handler(cfg, _Hub(), runner))
    replies: list[tuple[int, dict]] = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda obj, code=200: replies.append((code, obj))
    handler._api("GET", f"/frames/{fid}/messages")
    rows = [m for m in replies[-1][1]["messages"] if m.get("skill_suggestion")]
    assert [r["skill_suggestion"] for r in rows] == [{"reason": "model", "cells": 0}]


def test_an_ordinary_answer_has_no_suggestion(monkeypatch, tmp_path):
    _cfg, hub, runner, store, fid, _st = _review_context(tmp_path)

    def ensure_kernel(st):
        st.dispatcher = SimpleNamespace(last_output=None)

    monkeypatch.setattr(runner, "_ensure_kernel", ensure_kernel)
    monkeypatch.setattr(runner, "_wire_delegation", lambda _st: None)

    def loop(st, _emit, visible):
        st.last_engine_completion = {
            "output": {"summary": "Paris is the capital of France."},
            "completion_bullets": ["Answered the question"],
        }
        return "submitted"

    monkeypatch.setattr(runner, "_loop", loop)
    runner.run_message(fid, "default", "Capital of France?")
    assert not [e for e in hub.events if e.get("type") == "skill_suggestion"]
    assert not any(skill_suggestion.stored(m) for m in store.list_messages(fid))
