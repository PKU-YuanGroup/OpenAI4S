"""G-63: a plan step carries a one-line result, stored and shown under it.

A completed step showed only "Executing as planned… (1/5)". `update_plan_step`
and `host.plan_update` now take a one-line ``result``; it is stored on the
step, survives a later status tick, is folded into the public plan and the
live `plan_progress` event, and the execution seeds ask for it.
"""

from __future__ import annotations

from openai4s.host.progress import STEP_RESULT_LIMIT, ProgressService
from openai4s.sdk.host import build_host
from openai4s.server.plans import PlanService, public_plan
from openai4s.store import Store
from openai4s.tools.progress import UpdatePlanStepTool


def _plan(store: Store) -> tuple[str, dict]:
    frame = store.new_frame(project_id="default", status="ready")
    plan = store.create_plan(
        frame_id=frame,
        title="FDR simulation",
        rationale="r",
        confidence="high",
        steps=[{"id": "s1", "title": "Simulate"}, {"id": "s2", "title": "Correct"}],
        status="executing",
    )
    return frame, plan


def test_a_step_result_is_stored_shown_and_streamed(tmp_path):
    store = Store(tmp_path / "plans.db")
    frame, plan = _plan(store)
    events: list[dict] = []
    service = ProgressService(
        store, get_frame_id=lambda: frame, get_plan_sink=lambda: events.append
    )

    answer = service.plan_update(
        {
            "step_id": "s1",
            "status": "completed",
            "result": "  Rejection sets match statsmodels;\n r = 0.0001/0.4999  ",
        }
    )
    assert answer["ok"] is True
    shown = public_plan(store.get_plan(plan["plan_id"]))
    assert shown["steps"][0]["result"] == (
        "Rejection sets match statsmodels; r = 0.0001/0.4999"
    )
    assert "result" not in shown["steps"][1]
    assert events[-1]["result"] == shown["steps"][0]["result"]

    # A later tick without a result keeps it.
    service.plan_update({"step_id": "s1", "status": "completed"})
    assert public_plan(store.get_plan(plan["plan_id"]))["steps"][0]["result"]

    # One bounded line.
    service.plan_update({"step_id": "s2", "status": "completed", "result": "x" * 999})
    assert len(public_plan(store.get_plan(plan["plan_id"]))["steps"][1]["result"]) == (
        STEP_RESULT_LIMIT
    )
    store.close()


def test_the_tool_and_the_sdk_accept_a_result():
    tool = UpdatePlanStepTool()
    assert "result" in tool.input_schema()["properties"]
    assert (
        tool.validation_error(
            {"step_id": "s1", "status": "completed", "result": "FDR 0.049"}
        )
        is None
    )

    calls = []
    build_host(
        lambda method, args: calls.append((method, args)) or {"ok": True}
    ).plan_update("s1", "completed", result="FDR 0.049")
    assert calls[0][0] == "plan_update"
    assert "FDR 0.049" in str(calls[0][1])


def test_the_execution_seeds_ask_for_the_result(tmp_path):
    store = Store(tmp_path / "seeds.db")
    _frame, plan = _plan(store)
    service = PlanService(store=store, emitter_for=lambda _f: (lambda _e: None), run_message=None)  # type: ignore[arg-type]
    assert 'result="' in service.execution_seed(plan)
    assert 'result="' in service.resume_seed(plan, plan["steps"])
    store.close()
