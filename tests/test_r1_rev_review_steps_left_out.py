"""R1-REV-17: a long turn's failed steps reach the Reviewer, and the rest are counted.

The Reviewer saw a turn's tool steps through two fixed windows: the review
service listed the newest 32, and ``_bounded_packet`` kept the newest 10 of
those. A step that failed or was refused early in a 40-step turn was gone
before the packet was built, and nothing said that 30 steps were missing or
what they were. The packet's size bound stays; which steps it shows now
depends on how they ended, and ``tool_evidence_omitted`` counts the rest by
kind and status.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

from openai4s import review as review_mod
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store

#: index -> (kind, status, title) of the steps in a 40-step turn that did not
#: end done; the other 36 are successful reads, searches and writes.
UNSETTLED = {
    1: ("fetch", "error", "Fetching https://www.ebi.ac.uk/ena/browser/api/PRJEB1"),
    4: ("bash", "error", "Running rm"),
    6: ("delegate", "warning", "Delegating QC of batch 2"),
    7: ("question", "cancelled", "Asking you 1 question"),
}
ROUTINE = ("read", "search", "write")


def _turn(count: int = 40, unsettled: dict | None = None) -> list[dict]:
    unsettled = UNSETTLED if unsettled is None else unsettled
    steps = []
    for index in range(count):
        kind, status, title = unsettled.get(
            index, (ROUTINE[index % 3], "done", f"Routine step {index}")
        )
        steps.append(
            {
                "kind": kind,
                "title": title,
                "status": status,
                "summary": "failed: HTTP 403" if status == "error" else "ok",
                "input": {"n": index},
                "output": {"error": "HTTP 403"} if status == "error" else {"n": index},
            }
        )
    return steps


def _packet(steps: list[dict], **extra) -> dict:
    return json.loads(
        review_mod._bounded_packet(
            {
                "user_request": "Assemble the ENA cohort.",
                "final_answer": "Done.",
                "tool_evidence": steps,
                **extra,
            }
        )
    )


def test_a_forty_step_turn_keeps_its_failures_and_counts_the_rest():
    packet = _packet(_turn())

    shown = packet["tool_evidence"]
    assert len(shown) == 10
    titles = [step["title"] for step in shown]
    for kind, status, title in UNSETTLED.values():
        assert title in titles, (kind, status)
    # The turn's order is kept: the early failure comes first.
    assert titles[0] == UNSETTLED[1][2]
    assert [json.loads(step["input"])["n"] for step in shown] == sorted(
        json.loads(step["input"])["n"] for step in shown
    )

    left = packet["tool_evidence_omitted"]
    assert left["steps_left_out"] == 30 and left["not_read"] == 0
    rows = left["by_kind_and_status"]
    assert sum(row["count"] for row in rows) == 30
    assert {row["status"] for row in rows} == {"done"}
    # The six newest routine steps are shown; 30 of the 36 are counted.
    by_kind = {row["kind"]: row["count"] for row in rows}
    shown_routine = [s["kind"] for s in shown if s["status"] == "done"]
    for kind in ROUTINE:
        everyone = sum(
            1 for i in range(40) if i not in UNSETTLED and ROUTINE[i % 3] == kind
        )
        assert by_kind[kind] == everyone - shown_routine.count(kind)
    assert "every step left out ended done" in left["note"]


def test_more_failures_than_the_packet_holds_says_how_many_are_missing():
    failures = {i: ("fetch", "error", f"Fetching record {i}") for i in range(12)}
    packet = _packet(_turn(40, failures))

    shown = packet["tool_evidence"]
    assert [step["status"] for step in shown] == ["error"] * 10
    assert [step["title"] for step in shown] == [
        f"Fetching record {i}" for i in range(2, 12)
    ]
    left = packet["tool_evidence_omitted"]
    assert {"kind": "fetch", "status": "error", "count": 2} in left[
        "by_kind_and_status"
    ]
    assert left["by_kind_and_status"][0]["status"] == "error"
    assert "2 of them are among those left out" in left["note"]


def test_a_short_turn_is_shown_whole_and_claims_nothing_left_out():
    packet = _packet(_turn(6, {2: ("bash", "error", "Running rm")}))
    assert len(packet["tool_evidence"]) == 6
    assert "tool_evidence_omitted" not in packet


def test_steps_the_service_did_not_read_are_named_as_such():
    packet = _packet(_turn(12, {}), tool_steps_not_read=88)
    left = packet["tool_evidence_omitted"]
    assert left["steps_left_out"] == 2 + 88 and left["not_read"] == 88
    assert "88 earlier steps" in left["note"]


class _Hub:
    def emitter(self, root_frame_id: str):
        return lambda event: None

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        return None


def test_the_review_service_hands_the_packet_the_early_failure(monkeypatch, tmp_path):
    """Through ``_run_reviewer``: the service no longer cuts to the newest 32."""

    cfg = Config(
        data_dir=Path(tmp_path),
        llm=LLMConfig(provider="deepseek", api_key="test-key", model="worker-model"),
        max_turns=3,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    store = get_store(cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    st = gateway_mod.SessionState(fid, "default", runner.workspace_for(fid))
    st.dispatcher = SimpleNamespace(last_output=None)
    for index, step in enumerate(_turn()):
        store.add_step(
            step_id=f"s-{index}",
            frame_id=fid,
            kind=step["kind"],
            title=step["title"],
            input=step["input"],
        )
        store.update_step(
            f"s-{index}",
            status=step["status"],
            output=step["output"],
            summary=step["summary"],
        )
    captured: dict = {}

    def fake_review(evidence, cfg):
        captured["evidence"] = evidence
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review)
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Assemble the ENA cohort.",
        assistant_text="Done.",
        artifact_versions_before={},
        cell_count_before=0,
    )
    packet = json.loads(review_mod._bounded_packet(captured["evidence"]))

    titles = [step["title"] for step in packet["tool_evidence"]]
    assert UNSETTLED[1][2] in titles and UNSETTLED[4][2] in titles
    assert packet["tool_evidence_omitted"]["steps_left_out"] == 30
