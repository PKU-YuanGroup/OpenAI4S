"""G-65: a plan says which steps run in parallel.

The plan was five linear steps, with "in parallel" only in a step's prose.
A step may now carry a ``parallel_group`` label. It is an annotation for
delegation: plan mode asks for it, the plan keeps it, the execution seed
marks the grouped steps and says they can go to sub-agents together, and
nothing about how the plan executes changes.
"""

from __future__ import annotations

from openai4s.server.plans import (
    PlanService,
    normalize_plan,
    plan_draft_instruction,
    plan_draft_supplement,
    public_plan,
)
from openai4s.store import Store


def _raw():
    return {
        "title": "FDR under dependence",
        "steps": [
            {"id": "s1", "title": "Freeze the spec"},
            {"id": "s2", "title": "Independent", "parallel_group": "g1"},
            {"id": "s3", "title": "Positive corr", "parallel_group": "g1"},
            {"id": "s4", "title": "Negative corr", "parallel": "g1"},
            {"id": "s5", "title": "Compare", "parallel_group": True},
        ],
    }


def test_steps_keep_their_parallel_group():
    plan = normalize_plan(_raw())
    groups = [step.get("parallel_group") for step in plan["steps"]]
    # A boolean is not a label.
    assert groups == [None, "g1", "g1", "g1", None]
    assert "parallel_group" not in plan["steps"][0]


def test_the_execution_seed_marks_grouped_steps_and_nothing_else_changes(tmp_path):
    store = Store(tmp_path / "par.db")
    frame = store.new_frame(project_id="default", status="ready")
    normalized = normalize_plan(_raw())
    row = store.create_plan(
        frame_id=frame,
        title=normalized["title"],
        rationale="",
        confidence="high",
        steps=normalized["steps"],
        status="executing",
    )
    service = PlanService(
        store=store, emitter_for=lambda _f: (lambda _e: None), run_message=None  # type: ignore[arg-type]
    )
    seed = service.execution_seed(row)
    assert "[s2 (parallel g1)] Independent" in seed
    assert "[s1] Freeze the spec" in seed
    assert "one host.delegate list call" in seed
    # Every step is still a step to run, in order.
    assert [step["id"] for step in service.unfinished_steps(row)] == [
        "s1",
        "s2",
        "s3",
        "s4",
        "s5",
    ]
    assert public_plan(row)["steps"][1]["parallel_group"] == "g1"
    store.close()


def test_plan_mode_asks_for_it():
    assert "parallel_group" in (plan_draft_instruction("Plan it.") or "")
    assert "parallel_group" in plan_draft_supplement("[Plan Mode] x\n\nTask: y")
    assert "parallel_group" in plan_draft_supplement("[计划模式] x\n\n任务：y")
