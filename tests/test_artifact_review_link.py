"""G-109: Provenance -> Review lists the review findings on one Artifact version."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import artifact_review_link
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.server.review_followup import ReviewFollowups, resolution
from openai4s.store import get_store


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        return lambda event: self.events.append(event)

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
    return cfg, hub, runner, store, fid, st


def _handler(cfg, runner, query: dict):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    replies: list[tuple[int, dict]] = []
    handler._query = lambda: query
    handler._body = lambda: {}
    handler._json = lambda obj, code=200: replies.append((code, obj))
    return handler, replies


@pytest.mark.stubbed_backend
def test_review_tab_lists_the_findings_on_the_version_the_review_saw(
    monkeypatch, tmp_path
):
    cfg, hub, runner, store, fid, st = _context(tmp_path)
    path = st.workspace / "growth.csv"
    path.write_text("t,od\n0,0.1\n", encoding="utf-8")
    v1 = runner._register_file(st, path, "cell-1", lambda _e: None)
    other_path = st.workspace / "notes.md"
    other_path.write_text("# notes", encoding="utf-8")
    other = runner._register_file(st, other_path, "cell-1", lambda _e: None)
    assert v1 and other

    def fake_review(evidence, _cfg):
        return {
            "verdict": "issues",
            "summary": "2 issues found",
            "issues": [
                {
                    "severity": "high",
                    "title": "Doubling time uses the wrong window",
                    "detail": "growth.csv covers 0-2 h only; the answer says 6 h.",
                    "evidence": "growth.csv has one row",
                },
                {
                    "severity": "medium",
                    "title": "Claim not in any file",
                    "detail": "The answer cites a p-value nothing computed.",
                    "evidence": "no cell computes it",
                },
                {
                    "severity": "low",
                    "title": "Units missing",
                    "detail": "Column od has no unit.",
                    "evidence": "header",
                    "artifact_id": v1["artifact_id"],
                },
            ],
        }

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review)
    review = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Fit growth",
        assistant_text="Doubling time is 6 h.",
        artifact_versions_before={},
        cell_count_before=0,
        mode="auto",
    )
    assert review is not None
    # The review records which version of each file it looked at.
    assert review["reviewed_versions"][v1["artifact_id"]] == v1["version_id"]

    # G-103's follow-up settled the findings: the first one was fixed.
    meta = {
        "review_step_id": review["step_id"],
        "findings": [{"id": 1}, {"id": 2}, {"id": 3}],
        "review_output": {k: v for k, v in review.items() if k != "step_id"},
    }
    state = resolution(
        meta,
        {
            "output": {
                "review_outcomes": [
                    {"finding": 1, "outcome": "fixed", "note": "window corrected"},
                    {"finding": 2, "outcome": "not_reproduced", "note": "removed"},
                    {"finding": 3, "outcome": "fixed", "note": "unit added"},
                ]
            }
        },
        "completed",
    )
    ReviewFollowups.publish(store, lambda _e: None, fid, meta, state)

    # The fix is a new version of the same file.
    path.write_text("t,od\n0,0.1\n6,0.8\n", encoding="utf-8")
    v2 = runner._register_file(st, path, "cell-2", lambda _e: None)
    assert v2 and v2["version_id"] != v1["version_id"]

    handler, replies = _handler(cfg, runner, {"version": [v1["version_id"]]})
    handler._api("GET", f"/artifacts/{v1['artifact_id']}/review")
    code, body = replies[-1]
    assert code == 200
    assert body["version_id"] == v1["version_id"]
    assert [r["step_id"] for r in body["reviews"]] == [review["step_id"]]
    entry = body["reviews"][0]
    assert entry["verdict"] == "issues"
    assert entry["mode"] == "auto"
    assert entry["resolution"] == "fixed"
    findings = entry["findings"]
    assert [f["number"] for f in findings] == [1, 2, 3]
    # Named by file name, not named at all, named by the reviewer's artifact id.
    assert [f["about_file"] for f in findings] == [True, False, True]
    assert findings[0]["outcome"] == "fixed"
    assert findings[0]["note"] == "window corrected"
    assert findings[1]["outcome"] == "not_reproduced"
    assert body["earlier"] == []

    # The fixed version was not itself reviewed, and says which review it answered.
    handler, replies = _handler(cfg, runner, {"version": [v2["version_id"]]})
    handler._api("GET", f"/artifacts/{v1['artifact_id']}/review")
    code, body = replies[-1]
    assert code == 200 and body["reviews"] == []
    assert [e["step_id"] for e in body["earlier"]] == [review["step_id"]]
    assert body["earlier"][0]["reviewed_ordinal"] == 1
    assert body["earlier"][0]["resolution"] == "fixed"
    assert body["earlier"][0]["about_file_count"] == 2

    # No version named: the latest.
    handler, replies = _handler(cfg, runner, {})
    handler._api("GET", f"/artifacts/{v1['artifact_id']}/review")
    assert replies[-1][1]["version_id"] == v2["version_id"]

    # Another file of the same review sees the review, none of these findings about it.
    view = artifact_review_link.version_review(store, other["artifact_id"])
    assert [f["about_file"] for f in view["reviews"][0]["findings"]] == [
        False,
        False,
        False,
    ]

    # A version of another artifact is not this artifact's.
    handler, _replies = _handler(cfg, runner, {"version": [other["version_id"]]})
    with pytest.raises(GatewayError) as refused:
        handler._api("GET", f"/artifacts/{v1['artifact_id']}/review")
    assert refused.value.code == 404
    assert refused.value.error_code == "artifact_version_not_found"


def test_a_review_stored_before_versions_were_recorded_is_placed_by_time():
    versions = [
        {"version_id": "v2", "created_at": 2_000},
        {"version_id": "v1", "created_at": 1_000},
    ]
    legacy = {"verdict": "pass", "issues": [], "reviewed_artifacts": ["a"]}
    assert (
        artifact_review_link.reviewed_version(
            legacy, {"created_at": 1_500}, "a", versions
        )
        == "v1"
    )
    assert (
        artifact_review_link.reviewed_version(
            legacy, {"created_at": 2_500}, "a", versions
        )
        == "v2"
    )
    assert (
        artifact_review_link.reviewed_version(
            legacy, {"created_at": 500}, "a", versions
        )
        is None
    )
    # Another artifact's review is not this one's.
    assert (
        artifact_review_link.reviewed_version(
            legacy, {"created_at": 2_500}, "b", versions
        )
        is None
    )
    # A V2 Scientific Reviewer names the exact version in its evidence.
    v2 = {"verdict": "issues", "findings": [{"evidence_refs": ["cell:x", "art:v1"]}]}
    assert (
        artifact_review_link.reviewed_version(v2, {"created_at": 9_999}, "a", versions)
        == "v1"
    )
    # A recorded map wins, and names only this artifact's versions.
    recorded = {"verdict": "pass", "reviewed_versions": {"a": "v2", "b": "v9"}}
    assert (
        artifact_review_link.reviewed_version(
            recorded, {"created_at": 0}, "a", versions
        )
        == "v2"
    )
    assert (
        artifact_review_link.reviewed_version(
            recorded, {"created_at": 0}, "b", versions
        )
        is None
    )
