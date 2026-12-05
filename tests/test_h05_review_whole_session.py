"""H-5: the review packet is not cut at the turn boundary.

A second turn that re-ran three steps of a twenty-step analysis was reviewed
on those three Cells alone: the packet came from
``list_cells(root)[cell_count_before:]``, so the reviewer reported the
summary of the first seventeen as "no execution evidence" (HIGH) and the
follow-up turn re-ran them. Earlier turns' Cells must reach the reviewer, at
least as an index line with a stated count, and a Cell the answer cites must
arrive with its content whichever turn it ran in.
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
        def emit(event: dict) -> None:
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.events.append(event)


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


def test_second_turn_review_sees_the_first_turns_cells(monkeypatch, tmp_path):
    hub, runner, store, fid, st = _context(tmp_path)
    for index in range(1, 21):
        store.log_cell(
            frame_id=fid,
            root_frame_id=fid,
            project_id="default",
            cell_index=index,
            code=f"print('A{index}')",
            result={
                "stdout": f"A{index} result = {index * 11}\n",
                "stderr": "",
                "error": None,
            },
        )
    captured: dict = {}

    def fake_review(evidence, cfg):
        captured["evidence"] = evidence
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review)
    result = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Re-run A18-A20 and summarize all twenty steps",
        assistant_text="A1-A20 all ran; cell 5 gave A5 result = 55.",
        artifact_versions_before={},
        cell_count_before=17,
    )
    assert result is not None

    evidence = captured["evidence"]
    turns = [cell["turn"] for cell in evidence["execution"]]
    assert turns == ["earlier"] * 17 + ["this"] * 3

    packet = json.loads(review_mod._bounded_packet(evidence))
    overview = packet["execution_overview"]
    assert overview["earlier_turn_cells"] == 17
    assert overview["this_turn_cells"] == 3
    assert "17 Cells ran in earlier turns" in overview["note"]
    index = packet["execution_index"]
    assert [entry["cell"] for entry in index] == list(range(1, 21))
    assert index[0] == {
        "cell": 1,
        "turn": "earlier",
        "status": "ok",
        # H-6 replaced the one-line summary with the first (and last) line.
        "first": "A1 result = 11",
    }
    detail = {cell["cell_index"]: cell for cell in packet["execution"]}
    # The cited earlier-turn Cell carries its content.
    assert detail[5]["turn"] == "earlier"
    assert detail[5]["cited"] is True
    assert "A5 result = 55" in detail[5]["stdout"]
    assert {18, 19, 20} <= set(detail)


def test_cited_cell_indexes_reads_numbers_ranges_and_written_files():
    cells = [{"cell_index": index, "files_written": []} for index in range(1, 31)] + [
        {"cell_index": 31, "files_written": ["out/figures/volcano_plot.png"]}
    ]
    text = (
        "See cell 3, cells 7-9 and Cell #12 and 14; 单元格 20、21 hold the fit. "
        "The plot is volcano_plot.png; cell 999 is not a Cell of this session."
    )
    assert review_mod.cited_cell_indexes(text, cells) == {
        3,
        7,
        8,
        9,
        12,
        14,
        20,
        21,
        31,
    }
