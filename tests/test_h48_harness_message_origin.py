"""H-48: a prompt the harness composed is never read as the person's words.

The plan-execution prompt, the resume prompt, the review follow-up and the
workbench's Continue prompts are stored as ``role="user"`` rows. Memory
capture read them as the user speaking -- one run saved "the user requires
that the final summary never link raw data files over ~1MB", a rule that
exists only in `PlanService.execution_seed` -- and a fallback title could be
cut from one.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import message_origin as origin
from openai4s.server.plans import PlanService

ROOT = Path(__file__).resolve().parents[1]


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _plan(language: str) -> dict:
    zh = language == "zh"
    return {
        "plan_id": "plan-1",
        "title": "差异表达分析" if zh else "Differential expression",
        "language": language,
        "steps": [
            {
                "id": "s1",
                "title": "读取数据" if zh else "Load counts",
                "detail": "",
                "deliverables": ["counts.csv"],
            }
        ],
        "step_status": {"s1": {"status": "completed"}},
    }


@pytest.mark.parametrize("language", ["en", "zh"])
def test_the_server_seeds_are_recognised_by_their_exact_opening(tmp_path, language):
    service = PlanService(
        store=None,  # type: ignore[arg-type]
        emitter_for=lambda _f: (lambda _e: None),
        run_message=lambda *a, **k: {},
    )
    service.plan_language = lambda plan, *rest: language  # type: ignore[method-assign]
    plan = _plan(language)
    service.planning_answers = lambda plan: ""  # type: ignore[method-assign]
    assert origin.composed_kind(service.execution_seed(plan)) == origin.PLAN_EXECUTION
    assert (
        origin.composed_kind(service.resume_seed(plan, plan["steps"]))
        == origin.PLAN_RESUME
    )


def _ts_string(path: Path, key: str) -> str:
    text = path.read_text(encoding="utf-8")
    match = re.search(rf'"{re.escape(key)}":\s*"((?:[^"\\]|\\.)*)"', text)
    assert match, f"{key} not found in {path}"
    return json.loads(f'"{match.group(1)}"')


def _failure_prompts() -> list[str]:
    text = (ROOT / "frontend/src/features/messages/failure.ts").read_text("utf-8")
    found = re.findall(r'^\s*prompt:\s*"((?:[^"\\]|\\.)*)",', text, re.M)
    assert len(found) == 2, "failure.ts COPY.en.prompt and COPY.zh.prompt"
    return [json.loads(f'"{value}"') for value in found]


def test_the_workbench_prompts_are_recognised_exactly_as_the_frontend_sends_them():
    """Pins the server's recognition to the strings the frontend sends: a
    reworded prompt fails here instead of silently becoming the person's."""
    i18n = ROOT / "frontend/src/i18n"
    for lang in ("en", "zh"):
        path = i18n / f"{lang}.ts"
        assert (
            origin.composed_kind(_ts_string(path, "perm.continuePrompt"))
            == origin.CONTINUE_AFTER_RESTART
        )
        assert (
            origin.composed_kind(_ts_string(path, "plan.legacy.approvedPrompt"))
            == origin.PLAN_APPROVED
        )
    for prompt in _failure_prompts():
        assert origin.composed_kind(prompt) == origin.CONTINUE_AFTER_STOP


def test_a_person_typed_message_is_a_person_message():
    typed = {"role": "user", "content": "Please continue the analysis with DESeq2."}
    assert origin.origin_of(typed) is None
    assert not origin.is_harness_message(typed)
    assert origin.person_text(typed) == typed["content"]


def test_marked_legacy_labelled_and_wrapped_rows():
    marked = {
        "role": "user",
        "content": "anything",
        "metadata": json.dumps({origin.ORIGIN_KEY: origin.PLAN_EXECUTION}),
    }
    followup = {
        "role": "user",
        "content": "Address the review findings",
        "metadata": {"review_followup": {"label": "Review follow-up"}},
    }
    wrapped = {
        "role": "user",
        "content": "[Plan Mode] Revise the plan.\n\nChange requests: use English labels",
        "metadata": {origin.ORIGIN_KEY: origin.PLAN_REVISION},
    }
    typed = {"role": "user", "content": "Plot the counts by condition, please."}
    assistant = {"role": "assistant", "content": "Done."}
    assert origin.is_harness_message(marked) and origin.person_text(marked) == ""
    assert origin.is_harness_message(followup)
    assert not origin.is_harness_message(wrapped)
    assert origin.person_text(wrapped) == "use English labels"
    assert origin.person_messages([marked, typed, followup, wrapped, assistant]) == [
        typed,
        wrapped,
    ]


# ---- the turn path ---------------------------------------------------------


def _runner(monkeypatch, tmp_path, *, titled: bool):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=2,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    if titled:
        runner.store.update_frame(frame_id, name="Existing session")
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        state.dispatcher = dispatcher
        state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    titles: list[str] = []
    monkeypatch.setattr(
        runner,
        "_spawn_title_summary",
        lambda root, text, cfg, placeholder: titles.append(text),
    )
    captured: list[str] = []
    monkeypatch.setattr(
        runner.memory_capture,
        "after_turn",
        lambda root, project, text, cfg, **kwargs: captured.append(text),
    )
    monkeypatch.setattr(gateway_mod, "chat", _finalize_reply)
    return runner, frame_id, titles, captured


def _finalize_reply(messages, cfg, on_delta=None, **kwargs):
    arguments = {
        "summary": "Here is the result.",
        "completion_bullets": ["Answered the request"],
    }
    call = {
        "id": "finalize-1",
        "wire_id": "finalize-1",
        "name": "finalize_response",
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }
    assistant = {"role": "assistant", "content": "", "tool_calls": [call]}
    return {
        "content": "",
        "usage": {},
        "tool_calls": [call],
        "assistant_message": assistant,
    }


def _user_rows(runner, frame_id):
    return [
        row for row in runner.store.list_messages(frame_id) if row.get("role") == "user"
    ]


def test_a_plan_execution_prompt_is_marked_and_never_captured(monkeypatch, tmp_path):
    runner, frame_id, _titles, captured = _runner(monkeypatch, tmp_path, titled=True)
    seed = (
        'Plan "Differential expression" is approved; start executing it '
        "automatically now.\n\n4. Strictly follow every constraint from my "
        "original task (for example: in the final summary, do not use Markdown "
        "links for raw data files larger than about 1MB)."
    )
    result = runner.run_message(frame_id, "default", seed, origin=origin.PLAN_EXECUTION)
    assert result["status"] == "completed"
    (row,) = _user_rows(runner, frame_id)
    assert origin.metadata_of(row)[origin.ORIGIN_KEY] == origin.PLAN_EXECUTION
    assert origin.is_harness_message(row)
    # The extractor is handed nothing the person typed.
    assert captured == [""]


def test_a_workbench_continue_prompt_is_marked_and_never_titles(monkeypatch, tmp_path):
    runner, frame_id, titles, captured = _runner(monkeypatch, tmp_path, titled=False)
    prompt = _failure_prompts()[0]
    assert runner.run_message(frame_id, "default", prompt)["status"] == "completed"
    (row,) = _user_rows(runner, frame_id)
    assert origin.metadata_of(row)[origin.ORIGIN_KEY] == origin.CONTINUE_AFTER_STOP
    assert titles == []
    frame = runner.store.get_frame(frame_id) or {}
    assert not frame.get("task_summary")
    assert captured == [""]


def test_a_typed_message_still_titles_and_is_captured(monkeypatch, tmp_path):
    runner, frame_id, titles, captured = _runner(monkeypatch, tmp_path, titled=False)
    typed = "Plot the fin regeneration counts; I always want English axis labels."
    assert runner.run_message(frame_id, "default", typed)["status"] == "completed"
    (row,) = _user_rows(runner, frame_id)
    assert origin.ORIGIN_KEY not in origin.metadata_of(row)
    assert titles == [typed]
    assert captured == [typed]


def test_plan_execution_resume_and_revision_name_their_origin(tmp_path):
    from openai4s.store import get_store

    store = get_store(Config(data_dir=tmp_path).db_path)
    seen: list[tuple[str, str | None]] = []

    def run_message(
        root_frame_id, project_id, seed, model=None, *, plan=False, origin=None
    ):
        seen.append((seed, origin))
        return {"status": "completed", "frame_id": root_frame_id}

    service = PlanService(
        store=store, emitter_for=lambda _f: (lambda _e: None), run_message=run_message
    )
    frame_id = store.new_frame(kind="turn", project_id="science")
    plan = store.create_plan(
        frame_id=frame_id,
        project_id="science",
        title="Mean and spread",
        rationale="",
        confidence="high",
        steps=[
            {"id": "s1", "title": "Compute", "detail": "", "deliverables": []},
            {"id": "s2", "title": "Report", "detail": "", "deliverables": []},
        ],
    )
    service.run_execution(frame_id, "science")
    store.update_plan(plan["plan_id"], status="paused")
    service.resume_execution(frame_id, "science")
    service.run_revision(frame_id, "science", "label the axes in English")
    assert [kind for _seed, kind in seen] == [
        origin.PLAN_EXECUTION,
        origin.PLAN_RESUME,
        origin.PLAN_REVISION,
    ]
    # And what each one wrote is what the read side recognises.
    assert origin.composed_kind(seen[0][0]) == origin.PLAN_EXECUTION
    assert origin.composed_kind(seen[1][0]) == origin.PLAN_RESUME
    revision = {
        "role": "user",
        "content": seen[2][0],
        "metadata": {"origin": seen[2][1]},
    }
    assert origin.person_text(revision) == "label the axes in English"
