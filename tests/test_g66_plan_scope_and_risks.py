"""G-66: a plan has a scope-and-risks section.

A plan carried only a "high confidence" badge; nothing said, for example,
that 500 replicates put the FDR's Monte-Carlo standard error near 0.002, so
an excess under two standard errors must not be read as a finding. Plan mode
now asks for ``scope_and_risks``, the plan keeps it (without a migration),
the public plan, the artifact and the execution seed carry it, and a
workbench plan-mode request -- whose own prompt text predates the field --
gets the request for it as a supplement.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from openai4s.server.plans import (
    PLAN_META_KEY,
    PlanService,
    normalize_plan,
    plan_draft_instruction,
    plan_draft_supplement,
    public_plan,
)
from openai4s.store import Store

_SCOPE = (
    "Covers equicorrelated blocks only. With 500 replicates the Monte-Carlo SE of "
    "the FDR is about 0.001-0.002: an excess under two SEs is not a finding."
)

_REPLY = (
    "Approach: simulate, then correct.\n```json\n"
    + json.dumps(
        {
            "title": "FDR under dependence",
            "rationale": "Compare three corrections.",
            "confidence": "high",
            "scope_and_risks": _SCOPE,
            "steps": [
                {"id": "s1", "title": "Simulate", "deliverables": ["sim.csv"]},
                {"id": "s2", "title": "Correct", "deliverables": ["fdr.csv"]},
            ],
        }
    )
    + "\n```"
)


def _service(tmp_path: Path) -> tuple[Store, PlanService, list[dict]]:
    store = Store(tmp_path / "scope.db")
    events: list[dict] = []
    service = PlanService(
        store=store,
        emitter_for=lambda _frame: events.append,
        run_message=lambda *a, **k: {"status": "completed"},
    )
    return store, service, events


def _session(store: Store, tmp_path: Path):
    frame = store.new_frame(project_id="default", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir(exist_ok=True)
    return SimpleNamespace(
        root_frame_id=frame,
        project_id="default",
        workspace=workspace,
        messages=[{"role": "user", "content": "Plan an FDR simulation."}],
    )


def test_a_drafted_plan_keeps_its_scope_and_shows_it(tmp_path):
    store, service, events = _service(tmp_path)
    session = _session(store, tmp_path)

    row = service.finalize(session, _REPLY, "Approach", events.append)
    assert row is not None
    shown = public_plan(store.get_plan(row["plan_id"]))
    assert shown["scope_and_risks"] == _SCOPE
    # Every reader looks steps up by id, so the plan-level entry is not one.
    assert [step["id"] for step in shown["steps"]] == ["s1", "s2"]
    assert service.unfinished_steps(store.get_plan(row["plan_id"])) == (
        store.get_plan(row["plan_id"])["steps"]
    )
    ready = [event for event in events if event.get("type") == "plan_ready"][-1]
    assert ready["plan"]["scope_and_risks"] == _SCOPE

    artifact = json.loads(next(session.workspace.glob("plan_*.json")).read_text())
    assert artifact["scope_and_risks"] == _SCOPE

    # A step tick keeps the plan-level entry, and the seed carries it.
    store.set_plan_step_status(row["plan_id"], "s1", "completed")
    plan = store.get_plan(row["plan_id"])
    assert public_plan(plan)["scope_and_risks"] == _SCOPE
    assert "Scope and risks: " + _SCOPE in service.execution_seed(plan)

    # A revised draft replaces it.
    revised = _REPLY.replace(_SCOPE, "Narrower scope.")
    row = service.finalize(session, revised, "Approach", events.append)
    assert public_plan(store.get_plan(row["plan_id"]))["scope_and_risks"] == (
        "Narrower scope."
    )
    store.close()


def test_plan_mode_asks_for_it_in_both_paths():
    # A REST plan turn gets the whole instruction, which now names the field.
    full = plan_draft_instruction("Plan an FDR simulation.")
    assert full is not None and "scope_and_risks" in full
    assert "Monte-Carlo standard error" in full
    # The workbench's own plan-mode text gets the supplement instead.
    carried = "[Plan Mode] Do not execute...\n\nTask: Plan an FDR simulation."
    assert plan_draft_instruction(carried) is None
    assert "scope_and_risks" in plan_draft_supplement(carried)
    assert "蒙特卡洛" in plan_draft_supplement("[计划模式] ……\n\n任务：模拟 FDR")


def test_normalization_reads_its_spellings_and_reserves_the_key():
    plan = normalize_plan(
        {
            "title": "t",
            "scope_and_feasibility": ["MC SE about 0.002", "n = 500"],
            "steps": [{"id": PLAN_META_KEY, "title": "a"}],
        }
    )
    assert plan["scope_and_risks"] == "- MC SE about 0.002\n- n = 500"
    assert plan["steps"][0]["id"] == "s1"
    assert normalize_plan({"title": "t", "steps": ["a"]})["scope_and_risks"] == ""
