"""H-83: a plan lists its risks and the decisions it leaves to the user.

The plan card's "Scope and risks" was one paragraph: five points run
together, risks mixed with the choices the user had to make. Plan mode now
asks for a ``risks`` list and a ``decisions`` list beside the scope text;
the plan keeps them (in the same plan-level `step_status` entry as the
scope, so no migration), and the public plan, the JSON artifact and the
execution seed carry them as lists.
"""

from __future__ import annotations

import json

from openai4s.server.plans import (
    normalize_plan,
    plan_draft_instruction,
    plan_draft_supplement,
    plan_points,
    public_plan,
)
from tests.test_g66_plan_scope_and_risks import _service, _session

_RISKS = ["MC SE about 0.002 at 500 replicates", "Assumes equicorrelated blocks"]
_DECISIONS = ["Block size: 5 or 10", "Replicates: 500 or 2000"]

_REPLY = (
    "Approach.\n```json\n"
    + json.dumps(
        {
            "title": "FDR under dependence",
            "confidence": "high",
            "scope_and_risks": "Simulation only; no real cohort.",
            "risks": _RISKS,
            "decisions": _DECISIONS,
            "steps": [{"id": "s1", "title": "Simulate", "deliverables": ["sim.csv"]}],
        }
    )
    + "\n```"
)


def test_a_drafted_plan_keeps_its_risks_and_decisions_as_lists(tmp_path):
    store, service, events = _service(tmp_path)
    session = _session(store, tmp_path)
    row = service.finalize(session, _REPLY, "Approach", events.append)
    assert row is not None
    shown = public_plan(store.get_plan(row["plan_id"]))
    assert shown["risks"] == _RISKS
    assert shown["decisions"] == _DECISIONS
    assert shown["scope_and_risks"] == "Simulation only; no real cohort."
    assert [step["id"] for step in shown["steps"]] == ["s1"]
    ready = [e for e in events if e.get("type") == "plan_ready"][-1]
    assert ready["plan"]["decisions"] == _DECISIONS

    artifact = json.loads(next(session.workspace.glob("plan_*.json")).read_text())
    assert artifact["risks"] == _RISKS and artifact["decisions"] == _DECISIONS

    # A step tick keeps them, and the approved plan's seed lists them.
    store.set_plan_step_status(row["plan_id"], "s1", "completed")
    plan = store.get_plan(row["plan_id"])
    assert public_plan(plan)["risks"] == _RISKS
    seed = service.execution_seed(plan)
    assert "Risks:\n- MC SE about 0.002 at 500 replicates" in seed
    assert "Decisions left to me:\n- Block size: 5 or 10" in seed
    store.close()


def test_plan_mode_asks_for_the_two_lists():
    full = plan_draft_instruction("Plan an FDR simulation.")
    assert full is not None and '"risks"' in full and '"decisions"' in full
    carried = "[Plan Mode] Do not execute...\n\nTask: Plan an FDR simulation."
    assert '"decisions" array' in plan_draft_supplement(carried)
    assert '"decisions" 数组' in plan_draft_supplement(
        "[计划模式] ……\n\n任务：模拟 FDR"
    )


def test_points_are_read_from_lists_and_bulleted_text():
    plan = normalize_plan(
        {
            "title": "t",
            "risks": "- a\n- b",
            "decisions": ["1) pick n", {"text": "pick blocks"}, ""],
            "steps": ["x"],
        }
    )
    # A "risks" string with no scope text is the scope, as before (G-66),
    # and is not listed a second time.
    assert plan["scope_and_risks"] == "- a\n- b"
    assert plan["risks"] == []
    assert plan["decisions"] == ["pick n", "pick blocks"]
    listed = normalize_plan({"title": "t", "risks": ["a", "b"], "steps": ["x"]})
    assert (listed["scope_and_risks"], listed["risks"]) == ("", ["a", "b"])
    assert plan_points(None) == [] and len(plan_points(["p"] * 40)) == 12
    # A plan stored before H-83 has neither list.
    assert public_plan({"plan_id": "p", "steps": []})["risks"] == []
