"""H-57: the Usage page says what the tokens were spent on.

It summed only the Engine's calls (the Action Ledger) by day, session and
model. The calls made beside a turn -- the title, the reviewer and its
re-check, memory capture, side questions, the summarizer, the screeners,
``host.llm`` -- reached the governance ledger in team mode only, and no
per-call record anywhere, so the page could neither show nor split them.

Every metered call now carries a purpose through the one choke point
(``record_session_llm_usage``). A call that names none is ``other``; an agent
call recorded before purposes existed is ``unattributed``; a delegated
child's turn is ``delegation`` and is counted once.
"""

from __future__ import annotations

import time

import pytest

from openai4s import llm
from openai4s.config import Config, LLMConfig
from openai4s.llm.usage import UsageMetrics, usage_evidence
from openai4s.server import gateway as gateway_mod
from openai4s.storage.governance import (
    record_review_llm_usage,
    record_screening_llm_usage,
    record_session_llm_usage,
)
from openai4s.store import get_store

DAY = 86_400_000


def _usage(inp, out, **extra):
    counters = {"input_tokens": inp, "output_tokens": out, **extra}
    return UsageMetrics(counters, usage_evidence(counters, counters))


def _agent_call(store, frame, turn, model, usage, at):
    return store.append_action_group(
        root_frame_id=frame,
        turn_id=turn,
        kind="native_tools",
        model=model,
        provider="chatgpt",
        usage=dict(usage),
        created_at=at,
    )


def _report(store, now):
    # No `until_ms`: the report then ends at the store's own clock, the one that
    # dated the calls, so none is left out however slowly they were recorded.
    return store.governance.personal_usage(since_ms=now - 6 * DAY)


def test_every_call_is_split_by_purpose_and_the_tables_agree(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    now = int(time.time() * 1000)
    root = store.new_frame(kind="turn", project_id="default", status="done")
    child = store.new_frame(
        kind="delegate", project_id="default", parent_id=root, status="done"
    )

    # An agent turn: its tokens are in the Action Ledger, its purpose is
    # recorded by the ledger's meter call.
    _agent_call(store, root, "t-agent", "model-a", _usage(1000, 100), now - 5000)
    record_session_llm_usage(
        store,
        root,
        _usage(1000, 100),
        purpose="agent",
        model="model-a",
        turn_id="t-agent",
    )
    # A review follow-up turn.
    _agent_call(store, root, "t-follow", "model-a", _usage(300, 30), now - 4000)
    record_session_llm_usage(
        store, root, _usage(300, 30), purpose="review_followup", turn_id="t-follow"
    )
    # A delegated child's turn: "agent" from its runner, delegation here.
    _agent_call(store, child, "t-child", "model-b", _usage(200, 20), now - 3500)
    record_session_llm_usage(
        store, child, _usage(200, 20), purpose="agent", turn_id="t-child"
    )
    # An agent call recorded before purposes existed: no purpose row.
    _agent_call(store, root, "t-old", "model-a", _usage(50, 5), now - 3000)
    # Calls beside the turn: they had no per-call record at all.
    title = _usage(40, 4)
    title.model = "small-model"  # what `llm.chat` stamps on its reply
    record_session_llm_usage(store, root, title, purpose="title")
    record_review_llm_usage(store, root, _usage(500, 50))
    record_review_llm_usage(store, root, _usage(70, 7), purpose="review_recheck")
    record_screening_llm_usage(store, child, _usage(10, 1))
    # A meter call that names no purpose is kept, as "other".
    record_session_llm_usage(store, root, _usage(9, 1))
    # And one whose usage the provider did not report.
    record_session_llm_usage(store, root, None, purpose="memory")

    data = _report(store, now)
    purposes = {row["purpose"]: row for row in data["purposes"]}
    assert set(purposes) == {
        "agent",
        "review_followup",
        "delegation",
        "unattributed",
        "title",
        "review",
        "review_recheck",
        "screening",
        "other",
        "memory",
    }
    assert purposes["agent"]["fresh_input"] == 1000
    assert purposes["delegation"]["calls"] == 1  # counted once, not twice
    assert purposes["delegation"]["fresh_input"] == 200
    assert purposes["unattributed"]["fresh_input"] == 50
    assert purposes["title"]["output"] == 4
    assert purposes["review_recheck"]["fresh_input"] == 70
    assert purposes["other"]["fresh_input"] == 9
    assert purposes["memory"]["calls"] == 1
    assert purposes["memory"]["unknown_calls"] == 1

    total = data["total"]
    assert total["calls"] == 10
    assert total["fresh_input"] == 1000 + 300 + 200 + 50 + 40 + 500 + 70 + 10 + 9
    for table in ("purposes", "days", "sessions", "models"):
        rows = data[table]
        for key in ("calls", "fresh_input", "output", "unknown_calls"):
            assert sum(row[key] for row in rows) == total[key], (table, key)
    # The side calls belong to the session, the child's screening included.
    assert [row["session_id"] for row in data["sessions"]] == [root]
    models = {row["model"] for row in data["models"]}
    assert "small-model" in models


def test_a_team_member_sees_only_their_own_side_calls(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    now = int(time.time() * 1000)
    mine = store.new_frame(kind="turn", project_id="default", status="done")
    theirs = store.new_frame(kind="turn", project_id="default", status="done")
    store.team.set_session_owner(mine, "u-alice")
    store.team.set_session_owner(theirs, "u-bob")
    record_session_llm_usage(store, mine, _usage(10, 1), purpose="title")
    record_session_llm_usage(store, theirs, _usage(20, 2), purpose="title")

    alice = store.governance.personal_usage(since_ms=now - DAY, user_id="u-alice")
    assert alice["total"]["calls"] == 1
    assert alice["purposes"] == [
        {**alice["purposes"][0], "purpose": "title", "fresh_input": 10}
    ]


def test_llm_chat_stamps_the_model_on_its_usage(monkeypatch):
    body = {
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "ok"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1, "total_tokens": 4},
    }
    monkeypatch.setattr(llm, "_post_json", lambda *a, **k: body)
    reply = llm.chat(
        [{"role": "user", "content": "hi"}],
        LLMConfig(provider="stepfun", api_key="test-key", model="step-model"),
    )
    assert reply["usage"].model == "step-model"
    # An attribute only: the counters a reader sees are unchanged.
    assert "model" not in reply["usage"]


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@pytest.mark.stubbed_backend
def test_the_gateway_meters_titles_and_side_calls_with_their_purpose(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    store = runner.store
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    now = int(time.time() * 1000)

    runner.titles._usage_sink(fid, _usage(30, 3))
    runner.memory_capture._usage_sink(fid, _usage(40, 4))
    runner._record_overhead_usage(fid, _usage(50, 5), "compaction")
    runner._record_overhead_usage(fid, _usage(60, 6))
    runner._record_review_usage(fid, _usage(70, 7))
    runner._record_screening_usage(fid, _usage(80, 8))

    purposes = {
        row["purpose"]: row["fresh_input"] for row in _report(store, now)["purposes"]
    }
    assert purposes == {
        "title": 30,
        "memory": 40,
        "compaction": 50,
        "other": 60,
        "review": 70,
        "screening": 80,
    }


def test_the_usage_route_returns_the_purpose_split(tmp_path):
    import io
    import json

    from openai4s.server import local_auth

    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    fid = runner.store.new_frame(kind="turn", project_id="default", status="done")
    record_session_llm_usage(runner.store, fid, _usage(12, 2), purpose="title")
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    handler = object.__new__(handler_class)
    handler._correlation_id = "req-1"
    sent: dict = {}
    handler._send = lambda code, payload, ctype, extra=None, security=None: sent.update(
        code=code, body=json.loads(payload.decode("utf-8"))
    )
    handler.command = "GET"
    handler.path = "/api/v1/usage?days=7"
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(tmp_path) or "",
    }
    handler.rfile = io.BytesIO(b"")
    handler._route("GET")

    assert sent["code"] == 200
    assert [row["purpose"] for row in sent["body"]["purposes"]] == ["title"]
    assert sent["body"]["purposes"][0]["fresh_input"] == 12


def test_a_review_is_listed_under_the_reviewers_model(monkeypatch, tmp_path):
    """A review adds several calls into one total, which loses the model each
    call was stamped with; the Usage page then showed a row with no model
    name. A real run found it: the purpose table said "review", the model
    table said ""."""
    from openai4s import llm
    from tests.test_review import _review_context

    _cfg, hub, runner, store, fid, st = _review_context(tmp_path)
    store.set_setting(f"review:model:{fid}", "reviewer-model")
    store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=1,
        code="print(2 + 2)",
        result={"stdout": "4\n", "stderr": "", "error": None},
    )

    def fake_review_evidence(evidence, cfg):
        # What the Reviewer returns: counters attested by llm.chat's seam,
        # summed over its calls, so a plain total with no model stamp.
        total = llm.normalize_usage(
            {"prompt_tokens": 17, "completion_tokens": 4}, "chatgpt"
        )
        assert not getattr(total, "model", "")
        return {
            "verdict": "pass",
            "summary": "No issues found",
            "issues": [],
            "usage": total,
            "model": cfg.model,
        }

    monkeypatch.setattr(gateway_mod, "review_evidence", fake_review_evidence)
    now = int(time.time() * 1000)
    result = runner._run_reviewer(
        st,
        hub.emitter(fid),
        user_text="Add two and two",
        assistant_text="2 + 2 = 4.",
        artifact_versions_before={},
        cell_count_before=0,
        mode="auto",
    )
    assert result is not None and result["verdict"] == "pass"

    report = _report(store, now)
    assert [row["purpose"] for row in report["purposes"]] == ["review"]
    assert {row["model"]: row["fresh_input"] for row in report["models"]} == {
        "reviewer-model": 17
    }
