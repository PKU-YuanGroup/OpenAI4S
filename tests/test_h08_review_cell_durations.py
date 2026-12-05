"""H-8: every Cell in the review packet carries how long it ran.

A review raised MEDIUM "B6's 6.04 s has no timing evidence" and the follow-up
turn re-ran B6 to prove it. The execution log has the measured ``wall_s``;
``list_cells`` did not select it, so the packet could not carry it.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from openai4s import review as review_mod
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        return self.events.append

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.events.append(event)


def test_list_cells_returns_the_measured_duration(tmp_path: Path):
    store = get_store(tmp_path / "db.sqlite")
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=1,
        code="slow()",
        result={"stdout": "done\n", "usage": {"wall_s": 6.04, "cpu_s": 5.9}},
    )
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=2,
        code="untimed()",
        result={"stdout": "done\n"},
    )
    cells = store.list_cells(fid)
    assert [cell["wall_s"] for cell in cells] == [6.04, None]


def test_the_review_packet_names_each_cells_duration(monkeypatch, tmp_path: Path):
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
    for index, seconds in ((5, 0.4), (6, 6.04)):
        store.log_cell(
            frame_id=fid,
            root_frame_id=fid,
            project_id="default",
            cell_index=index,
            code=f"step_{index}()",
            result={"stdout": f"B{index} done\n", "usage": {"wall_s": seconds}},
        )
    captured: dict = {}

    def fake_review(evidence, cfg):
        captured["evidence"] = evidence
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review)
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Time the steps",
        assistant_text="B6 took 6.04 s.",
        artifact_versions_before={},
        cell_count_before=0,
    )
    packet = json.loads(review_mod._bounded_packet(captured["evidence"]))
    assert {entry["cell"]: entry["wall_s"] for entry in packet["execution_index"]} == {
        5: 0.4,
        6: 6.04,
    }
    assert {cell["cell_index"]: cell["wall_s"] for cell in packet["execution"]} == {
        5: 0.4,
        6: 6.04,
    }
    assert "wall_s" in review_mod.REVIEWER_SYSTEM_PROMPT
