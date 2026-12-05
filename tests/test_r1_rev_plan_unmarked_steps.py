"""R1-REV-19: a completed plan says which steps the agent never marked.

``PlanService._status_after_turn`` keeps a plan ``completed`` when its
execution turn completes with steps still ``pending``: only ``in_progress``
pauses it. That mapping stays. Pausing would offer Resume, and Resume would
redo steps whose work may well have landed without the agent recording it.
But ``GET /frames/{id}/plan`` then showed PLAN COMPLETE over steps that
carried no outcome at all, and nothing distinguished that from a plan whose
every step was marked done. The plan now lists those steps as
``unmarked_steps``. Driven over real HTTP, approve then read, the way the
workbench does.
"""

from __future__ import annotations

import http.client
import json
import threading
import time

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.plans import public_plan
from tests._ports import bound_gateway_server


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        def emit(event):
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id, event):
        self.emitter(root_frame_id)(event)

    def has_subscriber(self, root_frame_id):
        del root_frame_id
        return False

    def drop_frame(self, root_frame_id):
        del root_frame_id


def _draft(store, frame_id):
    return store.create_plan(
        frame_id=frame_id,
        project_id="science",
        title="Differential expression",
        rationale="",
        confidence="high",
        steps=[
            {"id": "s1", "title": "Load counts", "detail": "", "deliverables": []},
            {"id": "s2", "title": "Fit DESeq2", "detail": "", "deliverables": []},
            {"id": "s3", "title": "Report", "detail": "", "deliverables": []},
        ],
        status="draft",
    )


def _request(port, token, method, path, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request(
            method,
            path,
            body=None if body is None else json.dumps(body).encode(),
            headers={
                "Content-Type": "application/json",
                local_auth.TOKEN_HEADER: token,
            },
        )
        response = conn.getresponse()
        return response.status, json.loads(response.read() or b"{}")
    finally:
        conn.close()


def test_a_completed_plan_names_the_steps_its_turn_never_marked(tmp_path):
    httpd, port = bound_gateway_server()
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        host="127.0.0.1",
        port=port,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub, start_idle_sweeper=False)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="science", status="ready")
    plan_id = _draft(store, frame_id)["plan_id"]

    def _run_message(root_frame_id, project_id, seed, model, plan=False, origin=None):
        # The turn did the work but recorded an outcome for the first step only.
        store.set_plan_step_status(plan_id, "s1", "completed")
        return {"status": "completed", "frame_id": root_frame_id}

    runner.plans.run_message = _run_message
    httpd.RequestHandlerClass = gateway_mod.make_handler(cfg, hub, runner)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = local_auth.load_or_mint(cfg.data_dir)
    try:
        code, _ = _request(
            port, token, "POST", f"/api/v1/frames/{frame_id}/plan/approve", {}
        )
        assert code == 202
        deadline = time.time() + 20
        while (
            time.time() < deadline and store.get_plan(plan_id)["status"] != "completed"
        ):
            time.sleep(0.05)

        code, state = _request(port, token, "GET", f"/api/v1/frames/{frame_id}/plan")
        assert code == 200
        assert state["status"] == "completed"
        assert [s["status"] for s in state["plan"]["steps"]] == [
            "completed",
            "pending",
            "pending",
        ]
        assert state["plan"]["unmarked_steps"] == ["s2", "s3"]
        # The live event says the same.
        ready = [e for e in hub.events if e.get("type") == "plan_ready"][-1]
        assert ready["plan"]["unmarked_steps"] == ["s2", "s3"]
    finally:
        httpd.shutdown()
        httpd.server_close()
        runner.close()


def test_only_a_completed_plan_claims_unmarked_steps():
    steps = [{"id": "s1", "title": "a"}, {"id": "s2", "title": "b"}]
    marked = {"s1": {"status": "completed"}, "s2": {"status": "skipped"}}
    every = {
        "plan_id": "p",
        "steps": steps,
        "step_status": marked,
        "status": "completed",
    }
    assert public_plan(every)["unmarked_steps"] == []
    for status in ("draft", "executing", "paused", "failed"):
        plan = {"plan_id": "p", "steps": steps, "step_status": {}, "status": status}
        assert public_plan(plan)["unmarked_steps"] == [], status
