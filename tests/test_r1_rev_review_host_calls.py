"""R1-REV-18: the Host calls that record no step still reach the Reviewer.

83 of the dispatcher's 126 methods record no step; the Reviewer's
``tool_evidence`` is built from steps. A turn that recalled a fact from
memory, ran a remote compute job or labelled abstracts with ``host.llm``
inside a Cell therefore left the Reviewer nothing for any of it, and a claim
resting on that work read as having no evidence. Of the unrecorded methods,
the ones an answer can rest on now reach the packet from the Host call audit
log, one entry per method, the way R1-RUN-5's background jobs do; the
introspection, plumbing and secret-bearing ones do not.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace

from openai4s import review as review_mod
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.reviews import REVIEW_HOST_CALLS
from openai4s.store import get_store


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


def _packet(monkeypatch, runner, hub, fid, st) -> tuple[dict, dict]:
    captured: dict = {}

    def fake_review(evidence, cfg):
        captured["evidence"] = evidence
        return {"verdict": "pass", "summary": "ok", "issues": [], "usage": {}}

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review)
    runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Which reference did we agree on, and is the fold done?",
        assistant_text="GRCh38, as agreed last week; the fold finished with mean pLDDT 87.",
        artifact_versions_before={},
        cell_count_before=0,
    )
    evidence = captured["evidence"]
    return evidence, json.loads(review_mod._bounded_packet(evidence))


def _call(store, fid, method, args, *, ok=True, result=None):
    store.log_host_call(
        method=method, args=[args], ok=ok, frame_id=fid, result=result or {}
    )


def test_unrecorded_calls_an_answer_rests_on_reach_the_packet(monkeypatch, tmp_path):
    hub, runner, store, fid, st = _context(tmp_path)
    # An earlier turn's recall is not this turn's evidence.
    _call(store, fid, "memory_search", {"query": "earlier turn"})
    time.sleep(0.01)
    store.add_message(
        root_frame_id=fid, frame_id=fid, role="user", content="Which reference?"
    )
    time.sleep(0.01)
    _call(
        store,
        fid,
        "memory_search",
        {"query": "reference genome agreed"},
        result={"results": [{"text": "Use GRCh38"}]},
    )
    _call(store, fid, "compute_submit", {"command": "fold.py --seq P69905"})
    _call(
        store,
        fid,
        "compute_result",
        {"job_id": "job-7"},
        ok=False,
        result={"error": "job-7 is still running"},
    )
    # A message steered into the running turn does not start a new one.
    time.sleep(0.01)
    store.add_message(
        root_frame_id=fid,
        frame_id=fid,
        role="user",
        content="Also label the abstracts.",
        metadata={"steering": True},
    )
    time.sleep(0.01)
    for n in range(3):
        _call(store, fid, "llm", {"prompt": f"Label abstract {n}"})
    # Introspection and plumbing stay out.
    _call(store, fid, "list_skills", {})
    _call(store, fid, "session_status", {})
    # Twelve ordinary steps: the calls are kept beside them, not crowded out.
    for number in range(12):
        store.add_step(
            step_id=f"s-{number}",
            frame_id=fid,
            kind="read",
            title=f"Reading part_{number}.csv",
            status="done",
        )

    evidence, packet = _packet(monkeypatch, runner, hub, fid, st)

    calls = {
        json.loads(step["input"])["method"]: step
        for step in packet["tool_evidence"]
        if step["kind"] == "host_calls"
    }
    assert set(calls) == {"memory_search", "compute_submit", "compute_result", "llm"}
    assert len(packet["tool_evidence"]) == 10 + 4

    recall = calls["memory_search"]
    assert recall["status"] == "done" and recall["title"] == "memory_search: 1 call"
    assert "reference genome agreed" in recall["output"]
    assert "earlier turn" not in recall["output"]
    assert "recalled from memory" in recall["summary"]

    fetched = calls["compute_result"]
    assert fetched["status"] == "error" and "1 failed" in fetched["summary"]
    assert '"error": true' in fetched["output"]

    assert calls["llm"]["title"] == "llm: 3 calls"
    assert "Label abstract 2" in calls["llm"]["output"]


def test_a_cancel_is_reported_as_asked_for_not_as_done(monkeypatch, tmp_path):
    """The job may have ended first; the call then only brought its files back."""
    hub, runner, store, fid, st = _context(tmp_path)
    store.add_message(
        root_frame_id=fid, frame_id=fid, role="user", content="Stop the fold."
    )
    time.sleep(0.01)
    _call(
        store,
        fid,
        "compute_cancel",
        {"job_id": "job-7"},
        result={
            "status": "succeeded",
            "conflict": {"requested": "cancelled", "actual": "succeeded"},
        },
    )

    _evidence, packet = _packet(monkeypatch, runner, hub, fid, st)

    [stop] = [s for s in packet["tool_evidence"] if s["kind"] == "host_calls"]
    assert "(asked to cancel a remote compute job)" in stop["summary"]


def test_every_named_method_records_no_step():
    """The list names only calls that would otherwise leave nothing."""

    from openai4s.host_dispatch import step_view

    for method in REVIEW_HOST_CALLS:
        assert step_view(method, [{}]) is None, method


def test_a_turn_with_no_user_message_claims_no_calls(monkeypatch, tmp_path):
    hub, runner, store, fid, st = _context(tmp_path)
    _call(store, fid, "memory_search", {"query": "anything"})
    _evidence, packet = _packet(monkeypatch, runner, hub, fid, st)
    assert not [s for s in packet["tool_evidence"] if s["kind"] == "host_calls"]
