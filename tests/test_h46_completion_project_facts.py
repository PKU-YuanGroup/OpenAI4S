"""H-46: a task's wrap-up keeps the project facts a later session needs.

The prompt said when to call ``host.remember``; in eight real sessions it was
called zero times, and every saved memory came from reading the user's
messages. Now the structured completion has a ``project_facts`` field, and a
Web analysis turn that delivered files while memory is on is asked for it
once -- beside H-22's pipeline-script step -- before its completion is
accepted.

The facts are proposals. They were first stored confirmed with an undo; three
real turns then stored four, of which one was useful, one a one-off
requirement and two restatements of a preference the same turn had already
saved. They are now ``pending`` rows (source ``agent``) put to the person with
Keep and Dismiss, as automatic capture's are, and in no prompt until kept.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

from openai4s.agent.actions import FinalizeAction, NativeToolCall
from openai4s.agent.finalize import (
    finalize_response_schema,
    validate_finalize_arguments,
)
from openai4s.agent.models import ModelReply, RunState
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import project_facts
from openai4s.server.agent_run import WebActionExecutor, WebEventSink
from openai4s.server.completions import completion_message
from openai4s.server.pipeline_wrapup import PipelineWrapup
from openai4s.store import get_store

_DONE = {"summary": "Done.", "completion_bullets": ["Plotted fig1"]}


def _store(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    return store, alpha


class _Pipeline:
    """H-22's wrap-up as the facts step sees it: its note, and the turn kind."""

    def __init__(self, *, note=None, delivered=True):
        self.note = note
        self.delivered = delivered

    def check(self, payload, metadata):
        return self.note

    def analysis_delivered(self):
        return self.delivered


# --- the completion field ----------------------------------------------------


def test_the_completion_names_its_facts_in_a_short_closed_list():
    properties = finalize_response_schema()["properties"]
    assert properties["project_facts"]["maxItems"] == project_facts.MAX_FACTS
    facts = ["Counts are in data/counts.tsv, genes by samples, raw integers"]
    assert validate_finalize_arguments({**_DONE, "project_facts": facts}) is None
    assert validate_finalize_arguments({**_DONE, "project_facts": []}) is None
    too_many = {**_DONE, "project_facts": [f"fact {n}" for n in range(6)]}
    assert validate_finalize_arguments(too_many) is not None
    too_long = {**_DONE, "project_facts": ["x" * 201]}
    assert validate_finalize_arguments(too_long) is not None


def test_both_completion_doors_carry_the_field():
    assert project_facts.declared_facts(_DONE) is None
    assert project_facts.declared_facts({**_DONE, "project_facts": []}) == []
    # finalize_response's arguments, and a host.submit_output record.
    assert project_facts.declared_facts({**_DONE, "project_facts": ["A", " "]}) == ["A"]
    record = {
        "output": {"summary": "x", "project_facts": "B"},
        "completion_bullets": [],
    }
    assert project_facts.declared_facts(record) == ["B"]
    assert project_facts.declared_facts({"project_facts": 3}) == []


def test_the_answer_does_not_print_the_facts_as_an_extra_field():
    record = {
        "output": {"summary": "Done.", "project_facts": ["Counts are raw"]},
        "completion_bullets": ["Plotted fig1"],
    }
    assert "Counts are raw" not in completion_message(record, "en")


# --- the wrap-up step --------------------------------------------------------


def test_an_analysis_turn_is_asked_for_its_facts_once_then_accepted(tmp_path):
    store, _alpha = _store(tmp_path)
    wrapup = project_facts.ProjectFactsWrapup(store=store, pipeline=_Pipeline())
    metadata: dict = {}
    note = wrapup.check(dict(_DONE), metadata)
    assert note is not None and "wrap-up step, asked once" in note
    assert "`project_facts`" in note and "`project_facts: []`" in note
    assert metadata[project_facts.NUDGED_KEY] is True
    assert wrapup.check(dict(_DONE), metadata) is None


def test_the_ask_rides_on_the_pipeline_reminder(tmp_path):
    store, _alpha = _store(tmp_path)
    pipeline = _Pipeline(note="[pipeline note]")
    wrapup = project_facts.ProjectFactsWrapup(store=store, pipeline=pipeline)
    metadata: dict = {}
    note = wrapup.check(dict(_DONE), metadata)
    assert note.startswith("[pipeline note] Also list in `project_facts`")
    # Asked once: the pipeline's own reminder no longer carries it.
    assert wrapup.check(dict(_DONE), metadata) == "[pipeline note]"
    pipeline.note = None
    assert wrapup.check(dict(_DONE), metadata) is None


def test_who_is_not_asked(tmp_path):
    store, _alpha = _store(tmp_path)

    def asks(payload, pipeline=None):
        wrapup = project_facts.ProjectFactsWrapup(
            store=store, pipeline=pipeline or _Pipeline()
        )
        return wrapup.check(payload, {}) is not None

    assert asks(dict(_DONE))
    # It answered, even with nothing worth keeping.
    assert not asks({**_DONE, "project_facts": []})
    # A task declared incomplete, at either level.
    assert not asks({**_DONE, "task_status": "partial"})
    partial = {"output": {"summary": "x", "task_status": "blocked"}}
    assert not asks({**partial, "completion_bullets": ["Did"]})
    # No analysis that delivered files (or not a Web analysis turn at all).
    assert not asks(dict(_DONE), _Pipeline(delivered=False))
    # Memory is off: nothing would be saved.
    store.set_setting("memory_enabled", "0")
    assert not asks(dict(_DONE))


class _Cells:
    """The four reads H-22's wrap-up makes, over plain lists."""

    def __init__(self):
        self.cells: list[dict] = [{"language": "python", "code": "old()"}]
        self.artifacts: list[dict] = []

    def cell_count(self, _root):
        return len(self.cells)

    def list_cells(self, _root):
        return list(self.cells)

    def list_artifacts(self, _filters):
        return [dict(row) for row in self.artifacts]

    def artifact_role_marks(self, _ids):
        return {}


def test_the_turns_held_are_the_ones_the_pipeline_step_holds(tmp_path):
    cells = _Cells()
    pipeline = PipelineWrapup(
        store=cells, root_frame_id="f1", workspace=tmp_path, applies=True
    )
    assert pipeline.analysis_delivered() is False
    cells.cells.append({"language": "python", "status": "ok", "code": "plot(df)"})
    assert pipeline.analysis_delivered() is False  # nothing delivered yet
    cells.artifacts.append(
        {"artifact_id": "a1", "filename": "fig1.png", "latest_version_id": "v1"}
    )
    assert pipeline.analysis_delivered() is True
    # Its pipeline script exists and ran: only the facts step is left.
    (tmp_path / "pipeline.py").write_text("print(1)\n", encoding="utf-8")
    cells.cells.append(
        {
            "language": "python",
            "status": "ok",
            "code": 'import runpy\nrunpy.run_path("pipeline.py", run_name="__main__")',
        }
    )
    store, _alpha = _store(tmp_path / "db")
    wrapup = project_facts.ProjectFactsWrapup(store=store, pipeline=pipeline)
    payload = {**_DONE, "pipeline_script": "pipeline.py"}
    assert pipeline.check(payload, {}) is None
    assert "wrap-up step, asked once" in wrapup.check(payload, {})
    off = PipelineWrapup(
        store=cells, root_frame_id="f1", workspace=tmp_path, applies=False
    )
    assert off.analysis_delivered() is False


def test_the_finalize_door_holds_the_turn_once(tmp_path):
    store, _alpha = _store(tmp_path)
    wrapup = project_facts.ProjectFactsWrapup(store=store, pipeline=_Pipeline())
    executor = WebActionExecutor(
        dispatcher=lambda: SimpleNamespace(last_output=None),
        apply_pending=lambda: None,
        execute_cell=lambda action: {"result": {}, "executed": True},
        events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
        prose_nudge="submit-nudge",
        explore_nudge="explore-nudge",
        wrapup_check=wrapup.check,
    )
    state = RunState([])
    state.metadata["execution_evidence"] = {"cells": 1, "tool_calls": 0}
    action = FinalizeAction(
        NativeToolCall(
            id="c1",
            wire_id="c1",
            name="finalize_response",
            ordinal=0,
            raw_arguments="{}",
            arguments=dict(_DONE),
        )
    )
    first = executor.execute(action, ModelReply(content=""), state)
    assert first.completion is None
    assert "`project_facts`" in first.observation
    second = executor.execute(action, ModelReply(content=""), state)
    assert second.completion is not None


# --- what is kept ------------------------------------------------------------


def test_the_facts_are_proposed_and_take_effect_only_when_kept(tmp_path):
    store, alpha = _store(tmp_path)
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    # A proposal the user turned down.
    turned_down = store.add_memory(
        content="Plots use English labels", project_id=alpha, status="pending"
    )
    store.memories.set_status(turned_down["memory_id"], alpha, "dismissed")
    counts = "Counts are in data/counts.tsv, genes by samples, raw integers"
    pip = "pip cannot reach PyPI here; use the conda env"
    completion = {
        "output": {
            "summary": "Done.",
            "project_facts": [
                counts,
                "Plots use English labels",  # turned down before: not again
                "The API token for GEO is abc123",  # credential-shaped
                "two\nlines",
                pip,
                "f4",
                "f5",
                "f6 is past the cap",
            ],
        },
        "completion_bullets": ["Plotted fig1"],
    }
    proposed = project_facts.save(store, frame, completion)

    assert [row["content"] for row in proposed] == [counts, pip]
    for row in proposed:
        assert row["status"] == "pending" and row["source"] == "agent"
        assert row["block"] == "project" and row["project_id"] == alpha
    stored = {r["content"]: r for r in store.memories.candidates([alpha])}
    assert stored[counts]["evidence"] == [frame]
    assert "f6 is past the cap" not in stored

    # Proposed is not in effect: not listed, not searched, not in the prompt.
    assert store.list_memories(alpha) == []
    assert store.search_memories(alpha, "counts") == []
    # It waits in this session's queue, where the page reads it after a reload.
    queue = store.memories.review(alpha, root_frame_id=frame)
    assert {r["content"] for r in queue["pending"]} == {counts, pip}
    assert store.memories.review(alpha, root_frame_id="another")["pending"] == []

    # Keep one: that one is in effect from here on, the other still waits.
    store.memories.set_status(stored[counts]["memory_id"], alpha, "confirmed")
    assert [r["content"] for r in store.list_memories(alpha)] == [counts]
    assert [r["content"] for r in store.search_memories(alpha, "counts")] == [counts]
    # Neither is proposed a second time: one is in effect, one is waiting.
    assert project_facts.save(store, frame, completion) == []


def test_a_dismissed_fact_is_gone_and_does_not_come_back(tmp_path):
    store, alpha = _store(tmp_path)
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    record = {**_DONE, "project_facts": ["The cycler exports one sheet per plate"]}
    (row,) = project_facts.save(store, frame, record)
    store.memories.set_status(row["memory_id"], alpha, "dismissed")
    assert store.list_memories(alpha) == []
    assert store.memories.review(alpha)["pending"] == []
    later = store.new_frame(kind="turn", project_id=alpha, status="ready")
    assert project_facts.save(store, later, record) == []


def test_a_fact_already_known_is_not_proposed(tmp_path):
    store, alpha = _store(tmp_path)
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    # In effect in this project, and in the tier every project inherits.
    store.add_memory(content="Reads are 150 bp paired-end", project_id=alpha)
    store.add_memory(content="Figures use English labels", project_id="global")
    record = {
        **_DONE,
        "project_facts": [
            "Reads are 150 bp paired-end.",
            "figures use English labels",
            # And the same thing said twice in one completion.
            "Counts are raw integers in data/counts.tsv",
            "Counts are raw integers in data/counts.tsv.",
        ],
    }
    proposed = project_facts.save(store, frame, record)
    assert [row["content"] for row in proposed] == [
        "Counts are raw integers in data/counts.tsv"
    ]


def test_the_extractor_does_not_reword_a_fact_the_agent_proposed(tmp_path, monkeypatch):
    from openai4s import memory_prefs
    from openai4s.server.memory_capture import MemoryAutoCapture

    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)
    store, alpha = _store(tmp_path)
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    fact = "wget to ftp.ncbi.nlm.nih.gov is refused here; the https mirror works"
    (row,) = project_facts.save(store, frame, {**_DONE, "project_facts": [fact]})
    # The capture's own proposal, for comparison: that one it may refine.
    own = store.add_memory(
        content="Plates are read on the CFX96",
        block="fact",
        project_id=alpha,
        source="auto",
        status="pending",
        evidence=["an-earlier-session"],
    )
    shown: list[str] = []

    def extractor(messages, llm_cfg, **kwargs):
        shown.append(messages[1]["content"])
        alias = {
            line.split(": ", 1)[1]: line.split(": ", 1)[0]
            for line in messages[1]["content"].splitlines()
            if line.startswith("m") and ": " in line
        }
        items = [
            {
                "text": "The proxy refuses all outbound connections.",
                "lifetime": "durable",
                "category": "fact",
                "scope": "project",
                "action": "merge",
                "into": alias[fact],
            },
            {
                "text": "Plates are read on the cold-room CFX96 cycler.",
                "lifetime": "durable",
                "category": "fact",
                "scope": "project",
                "action": "merge",
                "into": alias["Plates are read on the CFX96"],
            },
        ]
        return {"content": json.dumps(items), "usage": {}}

    capture = MemoryAutoCapture(store=lambda: store, chat_call=extractor)
    saved = capture.capture(
        frame, alpha, "Download the reference and align the plate reads.", object()
    )

    assert fact in shown[0]  # the extractor did see the agent's proposal
    by_id = {r["memory_id"]: r for r in store.memories.candidates([alpha])}
    assert by_id[row["memory_id"]]["content"] == fact
    assert by_id[row["memory_id"]]["evidence"] == [frame]
    # Its own proposal took the newer wording and this session as evidence.
    refined = by_id[own["memory_id"]]
    assert refined["content"] == "Plates are read on the cold-room CFX96 cycler."
    assert refined["evidence"] == ["an-earlier-session", frame]
    # Only what changed is announced again; the agent's row is not.
    assert [r["memory_id"] for r in saved] == [own["memory_id"]]


def test_host_remember_is_still_a_deliberate_write(tmp_path):
    from openai4s.host import memory as memory_service

    store, alpha = _store(tmp_path)
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    steps: list[dict] = []
    result = memory_service.remember(
        store,
        frame,
        "Plates are read on the cold-room cycler",
        "project",
        root_frame_id=frame,
        on_step=steps.append,
    )
    assert set(result) == {"ok", "memory_id"}
    (row,) = store.list_memories(alpha)
    assert row["memory_id"] == result["memory_id"] and row["source"] == "agent"
    (end,) = [s for s in steps if s["phase"] == "end"]
    assert end["output"]["memory"]["undo"]["method"] == "DELETE"
    assert end["output"]["memory"]["by"] == "agent"


def test_nothing_is_proposed_while_memory_is_off(tmp_path):
    store, alpha = _store(tmp_path)
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    store.set_setting("memory_enabled", "0")
    record = {**_DONE, "project_facts": ["Counts are raw integers"]}
    assert project_facts.save(store, frame, record) == []
    assert store.memories.candidates([alpha]) == []


def _finalize_with_facts(messages, cfg, on_delta=None, **kwargs):
    arguments = {
        "summary": "Done.",
        "completion_bullets": ["Answered the request"],
        "project_facts": ["Counts are in data/counts.tsv, raw integers"],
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
    return {
        "content": "",
        "usage": {},
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
    }


class _Hub:
    def __init__(self):
        self.sent: list[tuple[str, dict]] = []

    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        self.sent.append((root_frame_id, event))


def test_a_completed_web_turn_puts_its_facts_to_the_person(monkeypatch, tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=2,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame_id = runner.create_session(alpha)
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        dispatcher.on_step = runner._make_step_sink(state)
        state.dispatcher = dispatcher
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(runner.memory_capture, "after_turn", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", _finalize_with_facts)

    result = runner.run_message(frame_id, alpha, "Normalise the counts")
    assert result["status"] == "completed", result.get("error")
    # Nothing is in effect, and nothing was recorded as an agent's change.
    assert store.list_memories(alpha) == []
    assert [s for s in store.list_steps(frame_id) if s.get("kind") == "memory"] == []
    (row,) = store.memories.review(alpha, root_frame_id=frame_id)["pending"]
    assert row["content"] == "Counts are in data/counts.tsv, raw integers"
    assert row["block"] == "project" and row["source"] == "agent"
    # The session is told once, with the row's own scope for Keep and Dismiss.
    proposed = [e for f, e in hub.sent if e.get("type") == "memory_proposed"]
    assert proposed == [
        {
            "type": "memory_proposed",
            "frame_id": frame_id,
            "memories": [
                {
                    "memory_id": row["memory_id"],
                    "project_id": alpha,
                    "block": "project",
                    "content": "Counts are in data/counts.tsv, raw integers",
                    "status": "pending",
                }
            ],
        }
    ]
    assert {f for f, e in hub.sent if e.get("type") == "memory_proposed"} == {frame_id}
