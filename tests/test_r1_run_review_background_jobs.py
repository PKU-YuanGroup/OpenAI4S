"""R1-RUN-5: the Reviewer is told which records are background jobs.

A real-model run launched a 25 s ``exec_background`` job, computed meanwhile,
waited with ``exec_wait`` and finalized. The Reviewer then reported, twice and
at high severity, that "a Cell slept through the 25 seconds; no background job
or wait tool is evidenced": the job's record reached it exactly like a Cell's
(same index line, a 25 s ``wall_s``), and ``tool_evidence`` -- built from
steps, which no background call records -- had neither the launch nor the
wait. An ordinary Cell that sleeps must still read as one.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from openai4s import review as review_mod
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.artifacts import record_background_cell
from openai4s.store import get_store

JOB_CODE = "import time\ntime.sleep(25)\nopen('slow_result.txt','w').write('done')\nprint('slow job done')"


class _Hub:
    def emitter(self, root_frame_id: str):
        return lambda event: None

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        return None


def _context(tmp_path: Path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key", model="worker-model"),
        max_turns=3,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    store = get_store(cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    st = gateway_mod.SessionState(fid, "default", runner.workspace_for(fid))
    st.dispatcher = SimpleNamespace(last_output=None)
    return hub, runner, store, fid, st


def _cell(store, fid, index, code, stdout, wall):
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=index,
        code=code,
        result={
            "stdout": stdout,
            "stderr": "",
            "error": None,
            "usage": {"wall_s": wall},
        },
    )


def _review(monkeypatch, runner, hub, fid, st, answer):
    captured: dict = {}

    def fake_review(evidence, cfg):
        captured["evidence"] = evidence
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review)
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Start a 25 s background job, compute 2**100 meanwhile, wait for it.",
        assistant_text=answer,
        artifact_versions_before={},
        cell_count_before=0,
    )
    evidence = captured["evidence"]
    return evidence, json.loads(review_mod._bounded_packet(evidence))


def test_a_background_job_is_shown_as_one_with_its_launch_and_wait(
    monkeypatch, tmp_path
):
    hub, runner, store, fid, st = _context(tmp_path)
    store.log_host_call(
        method="exec_background",
        args=[{"code": JOB_CODE}],
        ok=True,
        frame_id=fid,
        result={"exec_id": "exec-2c3444588161", "status": "running"},
        action_id="call_launch",
    )
    _cell(store, fid, 1, "print(2 ** 100)", "1267650600228229401496703205376\n", 0.01)
    store.log_host_call(
        method="exec_wait",
        args=[{"exec_id": "exec-2c3444588161", "timeout_s": 60}],
        ok=True,
        frame_id=fid,
        result={"done": True},
        action_id="call_wait",
    )
    # A busy turn: the job's entry must not push ordinary steps out.
    for number in range(12):
        store.add_step(
            step_id=f"s-{number}",
            frame_id=fid,
            kind="write",
            title=f"Writing note_{number}.txt",
            status="done",
        )
    session = SimpleNamespace(root_frame_id=fid, project_id="default", cell_index=1)
    record_background_cell(
        store,
        session,
        "exec-2c3444588161",
        {"code": JOB_CODE, "stdout": "slow job done\n", "usage": {"wall_s": 25.0108}},
        [{"filename": "slow_result.txt"}],
    )

    evidence, packet = _review(
        monkeypatch,
        runner,
        hub,
        fid,
        st,
        "The 25 s job ran in the background (exec-2c3444588161) while cell 1 "
        "computed 2**100; slow_result.txt says done.",
    )

    index = {entry["cell"]: entry for entry in packet["execution_index"]}
    detail = {cell["cell_index"]: cell for cell in packet["execution"]}
    job_row = index[2]["background_job"]
    assert job_row["job_id"] == "exec-2c3444588161"
    assert job_row["state"] == "completed"
    assert "background worker" in job_row["ran_in"]
    assert detail[2]["background_job"] == job_row
    assert "background_job" not in index[1]

    jobs = [
        step for step in packet["tool_evidence"] if step["kind"] == "background_job"
    ]
    assert len(jobs) == 1
    assert len(packet["tool_evidence"]) == 10 + 1
    assert "exec-2c3444588161" in jobs[0]["title"]
    assert "started with exec_background" in jobs[0]["summary"]
    assert "exec_wait x1" in jobs[0]["summary"]
    assert "slow job done" in jobs[0]["summary"]
    assert json.loads(jobs[0]["input"])["calls"] == {"exec_wait": 1}
    assert json.loads(jobs[0]["output"])["duration_s"] == 25.01

    # The Reviewer's own reading tools say the same.
    listed = {row["cell"]: row for row in evidence["reader"].list_cells({})["cells"]}
    assert listed[2]["background_job"]["job_id"] == "exec-2c3444588161"
    assert "background_job" not in listed[1]
    read = evidence["reader"].read_cell({"cell_index": 2})
    assert read["background_job"]["state"] == "completed"


def test_a_cell_that_sleeps_is_still_an_ordinary_cell(monkeypatch, tmp_path):
    hub, runner, store, fid, st = _context(tmp_path)
    _cell(
        store, fid, 1, "import time\ntime.sleep(25)\nprint('slept')", "slept\n", 25.01
    )

    evidence, packet = _review(
        monkeypatch, runner, hub, fid, st, "Cell 1 slept for 25 s and printed slept."
    )

    assert "background_job" not in packet["execution_index"][0]
    assert "background_job" not in packet["execution"][0]
    assert packet["execution_index"][0]["wall_s"] == 25.01
    assert not [s for s in packet["tool_evidence"] if s["kind"] == "background_job"]
    listed = evidence["reader"].list_cells({})["cells"]
    assert "background_job" not in listed[0]
