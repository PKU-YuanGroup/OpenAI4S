"""Atomic Auto Mode budget admission against a real SQLite repository."""

from __future__ import annotations

import threading
from dataclasses import asdict
from types import SimpleNamespace

import pytest

from openai4s.config import AutoModeBudgets, AutoModeConfig, Config, RoadmapFeatureFlags
from openai4s.llm import normalize_usage
from openai4s.server import gateway as gateway_mod
from openai4s.server.auto_budget import (
    CONSUMERS,
    FIELD_AUTHORITIES,
    SINK_REGISTRY,
    TERMINAL_USER_TRUTH,
    UNWIRED_CONSUMERS,
    AutoBudgetAdmission,
    AutoBudgetDenied,
    canonical_action_fingerprint,
    execution_action_group,
    inspect_budget_wiring,
    is_completion_disguise,
    token_upper_bound,
    verifiable_token_usage,
)
from openai4s.server.auto_mode import AutoModeService
from openai4s.server.auto_repair import (
    AutoRepairService,
    apply_claim_repair,
    declare_deterministic_repair,
)
from openai4s.server.evidence_snapshot import freeze_evidence_snapshot
from openai4s.server.scientific_review import ScientificReviewService
from openai4s.server.stage12_ga import rollout_status
from openai4s.storage.auto_mode import (
    AutoBudgetConflictError,
    create_auto_mode_budget_schema,
)
from openai4s.store import Store


def _store(tmp_path, name: str = "openai4s.db") -> Store:
    return Store(tmp_path / name)


def _budgets(**overrides) -> dict:
    return asdict(AutoModeBudgets(**overrides))


def _start(store: Store, **overrides):
    fields = {
        "run_id": "auto-run-1",
        "idempotency_key": "turn-1:auto-run",
        "root_frame_id": "root-1",
        "branch_id": "root-1",
        "turn_id": "turn-1",
        "execution_id": "execution-1",
        "mode": "auto_fix",
        "selection": {
            "preset": "autonomous",
            "result_review_mode": "auto_fix",
            "approvals_reviewer": "auto_review",
        },
        "budgets": _budgets(),
        "owner_instance_id": "daemon-1",
    }
    fields.update(overrides)
    root = fields["root_frame_id"]
    if store.get_frame(root) is None:
        project_id = f"project-{root}"
        store.create_project(name="Auto Budget test", project_id=project_id)
        store._conn.execute(
            "INSERT INTO frames(frame_id,parent_id,project_id,root_frame_id,kind,"
            "status,depth,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (root, None, project_id, root, "turn", "processing", 0, 1, 1),
        )
        store._conn.commit()
    store.ensure_session_branch(root_frame_id=root, branch_id=fields["branch_id"])
    return store.start_auto_mode_run(**fields)


def _reserve(store: Store, **overrides):
    fields = {
        "run_id": "auto-run-1",
        "admission_id": "adm-1",
        "consumer": "review",
        "action_group_id": "review-1",
        "amount": 1,
    }
    fields.update(overrides)
    return store.reserve_auto_mode_budget(**fields)


def _llm(model="reviewer-model"):
    return SimpleNamespace(
        provider="openai",
        model=model,
        base_url="https://review.example/v1",
        timeout_s=30,
        max_tokens=800,
    )


def _attested_usage(prompt: int = 1, completion: int = 1):
    """Counters as ``llm.chat()`` hands them on -- through the normalize seam.

    The meter trusts a TYPE, not a set of keys, so a fake adapter that returns
    a bare dict is refused: it skipped the one seam that attests a provider
    reply. Crossing it here is what the real wire does, not a workaround.
    """
    return normalize_usage(
        {"prompt_tokens": prompt, "completion_tokens": completion}, "chatgpt"
    )


def _pass_chat(messages, cfg, **kwargs):
    del messages, cfg, kwargs
    return {
        "content": '{"verdict": "pass", "summary": "ok", "findings": []}',
        "usage": _attested_usage(),
    }


def _unattested_pass_chat(messages, cfg, **kwargs):
    """The same passing reply, but with usage the attestation seam never saw."""
    reply = _pass_chat(messages, cfg, **kwargs)
    reply["usage"] = {"prompt_tokens": 1, "completion_tokens": 1}
    return reply


def _snapshot():
    return freeze_evidence_snapshot(
        {
            "identity": {
                "root_frame_id": "root-1",
                "branch_id": "root-1",
                "turn_id": "turn-1",
                "execution_id": "execution-1",
            },
            "user_request": "report n",
            "candidate_answer": "resid.csv has n=2 and mean=2.0",
            "artifacts": [
                {
                    "artifact_id": "art-1",
                    "filename": "resid.csv",
                    "content_type": "text/csv",
                    "version_id": "ver-1",
                    "checksum": "a" * 64,
                    "exists": True,
                }
            ],
            "adapters": [
                {
                    "adapter": "table",
                    "version_id": "ver-1",
                    "artifact_id": "art-1",
                    "complete": True,
                    "summary": {
                        "row_count": 2,
                        "columns": {"value": {"mean": 2.0}},
                    },
                }
            ],
        }
    )


def test_v29_budget_schema_is_additive_and_repeatable(tmp_path):
    store = _store(tmp_path)
    create_auto_mode_budget_schema(store._conn)
    create_auto_mode_budget_schema(store._conn)
    tables = {
        row["name"]
        for row in store._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    assert "auto_mode_budget_state" in tables
    assert "auto_mode_budget_reservations" in tables
    store.close()


def test_new_run_creates_budget_state_and_legacy_run_is_readonly(tmp_path):
    store = _store(tmp_path)
    _start(store)
    state = store.get_auto_mode_budget_state("auto-run-1")
    assert state is not None
    assert state["root_run_id"] == "auto-run-1"
    store._conn.execute(
        "DELETE FROM auto_mode_budget_state WHERE run_id=?", ("auto-run-1",)
    )
    store._conn.commit()
    projected = AutoBudgetAdmission(store).project_usage("auto-run-1")
    assert projected["legacy"] is True
    with pytest.raises(AutoBudgetDenied) as denied:
        _reserve(store, admission_id="legacy-1")
    assert denied.value.reason == "legacy_run_readonly"
    store.close()


def test_review_limit_two_blocks_third_inference(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_review_rounds=2))
    called = {"n": 0}

    def chat(messages, cfg, **kwargs):
        called["n"] += 1
        return _pass_chat(messages, cfg, **kwargs)

    service = ScientificReviewService(
        store=store,
        config=Config(
            auto_mode=AutoModeConfig(result_review_mode="review_only"),
            roadmap_features=RoadmapFeatureFlags(stage3_scientific_review_shadow=True),
        ),
        chat_call=chat,
    )
    for _ in range(3):
        result = service.evaluate(
            _snapshot(),
            result_review_mode="review_only",
            agent_cfg=_llm("agent"),
            reviewer_cfg=_llm("reviewer"),
            chat_call=chat,
            run_id="auto-run-1",
        )
    assert called["n"] == 2
    assert result["reason"] == "budget_exhausted"
    assert result["verdict"] != "pass"
    assert is_completion_disguise(result["verdict"], result["reason"]) is False
    store.close()

    # Paired negative: the attestation above is load-bearing, not decoration.
    # The same counters as a bare dict are not measurable, so the review path
    # stops on the measurement gate long before it can reach a round limit --
    # which is why `budget_exhausted` above is a real round-budget verdict.
    assert verifiable_token_usage({"prompt_tokens": 1, "completion_tokens": 1}) is None
    unattested_store = _store(tmp_path, "unattested.db")
    _start(unattested_store, budgets=_budgets(max_review_rounds=2))
    # Once the token phase binds, an unmeasurable reply is fatal rather than
    # merely charged `unknown`; the ceiling is generous so the only thing this
    # can stop on is the measurement gate.
    unattested_store.freeze_auto_mode_budget_initial_tokens(
        "auto-run-1", 1_000_000, extra_token_multiplier=1
    )
    unattested = ScientificReviewService(
        store=unattested_store,
        config=Config(
            auto_mode=AutoModeConfig(result_review_mode="review_only"),
            roadmap_features=RoadmapFeatureFlags(stage3_scientific_review_shadow=True),
        ),
        chat_call=_unattested_pass_chat,
    )
    refused = unattested.evaluate(
        _snapshot(),
        result_review_mode="review_only",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        chat_call=_unattested_pass_chat,
        run_id="auto-run-1",
    )
    assert refused["reason"] == "budget_measurement_unavailable"
    assert refused["verdict"] != "pass"
    unattested_store.close()


def test_review_retry_has_unique_admission_and_marks_started_token_unknown(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_review_rounds=2))
    calls = {"n": 0}

    def flaky_chat(messages, cfg, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("provider response was lost")
        return _pass_chat(messages, cfg, **kwargs)

    service = ScientificReviewService(
        store=store,
        config=Config(
            auto_mode=AutoModeConfig(result_review_mode="review_only"),
            roadmap_features=RoadmapFeatureFlags(stage3_scientific_review_shadow=True),
        ),
        chat_call=flaky_chat,
    )
    result = service.evaluate(
        _snapshot(),
        result_review_mode="review_only",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        chat_call=flaky_chat,
        run_id="auto-run-1",
        action_group_id="caller-review-group",
    )
    assert calls["n"] == 2
    assert result["verdict"] == "pass"
    rows = store.list_auto_mode_budget_reservations("auto-run-1")
    review_rows = [item for item in rows if item["consumer"] == "review"]
    token_rows = [item for item in rows if item["consumer"] == "token"]
    assert [item["state"] for item in review_rows] == ["unknown", "committed"]
    assert [item["state"] for item in token_rows] == ["unknown", "committed"]
    assert len({item["action_group_id"] for item in review_rows}) == 2
    assert all(
        item["action_group_id"].startswith("caller-review-group:")
        for item in review_rows
    )
    store.close()


def test_same_action_fourth_call_is_refused_before_invoke(tmp_path):
    store = _store(tmp_path)
    _start(store)
    fingerprint = canonical_action_fingerprint(
        kind="tool", name="read_file", arguments={"path": "a.csv"}
    )
    invoked = {"n": 0}
    for index in range(4):
        try:
            _reserve(
                store,
                admission_id=f"tool-{index}",
                consumer="native_tool",
                action_group_id=f"tool-{index}",
                action_sha256=fingerprint,
            )
            invoked["n"] += 1
        except AutoBudgetDenied as denied:
            assert denied.reason == "loop_detected"
            assert invoked["n"] == 3
            store.close()
            return
    raise AssertionError("fourth same-action reserve was not refused")


def test_five_no_delta_turns_refuse_the_sixth(tmp_path):
    store = _store(tmp_path)
    _start(store)
    admitted = 0
    for index in range(6):
        try:
            _reserve(
                store,
                admission_id=f"model-{index}",
                consumer="model",
                action_group_id=f"model-{index}",
                enforce_field_limit=False,
            )
            admitted += 1
        except AutoBudgetDenied as denied:
            assert denied.reason == "loop_detected"
            assert admitted == 5
            store.close()
            return
    raise AssertionError("sixth no-progress turn was not refused")


def test_concurrent_last_slot_has_one_winner(tmp_path):
    path = tmp_path / "race.db"
    store_a = Store(path)
    _start(store_a, budgets=_budgets(max_review_rounds=2))
    first = _reserve(store_a, admission_id="review-0", action_group_id="review-0")
    store_a.commit_auto_mode_budget(
        first["reservation"]["admission_id"], committed_amount=1
    )
    store_b = Store(path)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def attempt(store: Store, admission_id: str) -> None:
        barrier.wait()
        try:
            store.reserve_auto_mode_budget(
                run_id="auto-run-1",
                admission_id=admission_id,
                consumer="review",
                action_group_id=admission_id,
                amount=1,
            )
            outcomes.append("ok")
        except AutoBudgetDenied:
            outcomes.append("denied")

    threads = [
        threading.Thread(target=attempt, args=(store_a, "review-a")),
        threading.Thread(target=attempt, args=(store_b, "review-b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("ok") == 1
    assert outcomes.count("denied") == 1
    rows = [
        row
        for row in store_a.list_auto_mode_budget_reservations("auto-run-1")
        if row["consumer"] == "review" and row["state"] == "reserved"
    ]
    assert len(rows) == 1
    store_a.close()
    store_b.close()


def test_ten_identical_admission_ids_create_one_reservation(tmp_path):
    store = _store(tmp_path)
    _start(store)
    for _ in range(10):
        _reserve(store, admission_id="same-adm", action_group_id="same-group")
    rows = [
        row
        for row in store.list_auto_mode_budget_reservations("auto-run-1")
        if row["admission_id"] == "same-adm"
    ]
    assert len(rows) == 1
    store.close()


def test_restart_does_not_increase_remaining(tmp_path):
    path = tmp_path / "restart.db"
    store = Store(path)
    _start(store, budgets=_budgets(max_review_rounds=2))
    reserved = _reserve(store, admission_id="r1", action_group_id="r1")
    store.commit_auto_mode_budget(
        reserved["reservation"]["admission_id"], committed_amount=1
    )
    before = AutoBudgetAdmission(store).project_usage("auto-run-1")
    remaining_before = before["budget_usage"]["max_review_rounds"]["remaining"]
    used_before = before["budget_usage"]["max_review_rounds"]["used"]
    store.close()
    reopened = Store(path)
    after = AutoBudgetAdmission(reopened).project_usage("auto-run-1")
    assert after["budget_usage"]["max_review_rounds"]["used"] == used_before
    assert after["budget_usage"]["max_review_rounds"]["remaining"] == remaining_before
    assert after["budget_usage"]["max_review_rounds"]["remaining"] == 1
    reopened.close()


def test_started_without_receipt_refunds_zero(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_review_rounds=2))
    reserved = _reserve(store, admission_id="open-1", action_group_id="open-1")
    admission_id = reserved["reservation"]["admission_id"]
    settled = store.release_auto_mode_budget(admission_id, started=True)
    assert settled["reservation"]["state"] == "unknown"
    usage = AutoBudgetAdmission(store).project_usage("auto-run-1")
    assert usage["budget_usage"]["max_review_rounds"]["used"] == 1
    assert usage["budget_usage"]["max_review_rounds"]["remaining"] == 1
    never = _reserve(store, admission_id="never-1", action_group_id="never-1")
    store.release_auto_mode_budget(never["reservation"]["admission_id"], started=False)
    usage = AutoBudgetAdmission(store).project_usage("auto-run-1")
    assert usage["budget_usage"]["max_review_rounds"]["used"] == 1
    assert usage["budget_usage"]["max_review_rounds"]["remaining"] == 1
    store.close()


def test_trip_stops_further_provider_tool_and_cell_sinks(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_review_rounds=1, max_extra_cells=1))
    first = _reserve(store, admission_id="rev-0", action_group_id="rev-0")
    store.commit_auto_mode_budget(
        first["reservation"]["admission_id"], committed_amount=1
    )
    before = len(store.list_auto_mode_budget_reservations("auto-run-1"))
    for consumer, group in (
        ("review", "rev-1"),
        ("native_tool", "tool-1"),
        ("extra_cell", "cell-1"),
        ("model", "model-1"),
    ):
        with pytest.raises(AutoBudgetDenied):
            _reserve(
                store,
                admission_id=f"{consumer}-blocked",
                consumer=consumer,
                action_group_id=group,
                enforce_field_limit=consumer != "model",
            )
    after = store.list_auto_mode_budget_reservations("auto-run-1")
    assert len(after) == before
    store.close()


def test_each_public_field_has_one_authority_and_zero_sink_bypasses():
    inventory = inspect_budget_wiring()
    assert inventory["missing_authorities"] == []
    assert inventory["duplicate_authorities"] == []
    assert inventory["sink_bypass_count"] == 0
    assert inventory["ga_ready"] is True
    assert set(FIELD_AUTHORITIES) == set(AutoModeBudgets.__dataclass_fields__)
    authorities = list(FIELD_AUTHORITIES.values())
    assert authorities.count("guardian") == 4
    assert all(
        FIELD_AUTHORITIES[name] == "guardian"
        for name in (
            "guardian_timeout_s",
            "guardian_consecutive_denial_limit",
            "guardian_window_size",
            "guardian_window_denial_limit",
        )
    )


def test_guardian_meters_are_projected_from_authority_not_copied(tmp_path):
    store = _store(tmp_path)
    _start(store)
    state = store.get_auto_mode_budget_state("auto-run-1")
    assert "guardian_consecutive_denial_limit" not in state
    assert "guardian_window_denial_limit" not in state
    usage = AutoBudgetAdmission(store, AutoModeBudgets()).project_usage(
        "auto-run-1", root_frame_id="root-1"
    )
    guardian = usage["budget_usage"]["guardian_consecutive_denial_limit"]
    assert guardian["authority"] == "guardian"
    assert guardian["used"] == 0
    store.close()


def test_get_auto_mode_projects_budget_usage_and_circuit(tmp_path):
    store = _store(tmp_path)
    _start(store)
    frame = store.get_frame("root-1")
    assert frame is not None
    service = AutoModeService(store=store, config=Config())
    view = service.get("root-1")
    run = view["run"]
    assert run["legacy"] is False
    assert set(run["budget_usage"]) == set(FIELD_AUTHORITIES)
    for name, meter in run["budget_usage"].items():
        assert meter["authority"] == FIELD_AUTHORITIES[name]
        assert {
            "limit",
            "used",
            "reserved",
            "remaining",
            "exhausted",
            "authority",
        } <= set(meter)
    assert run["circuit"]["state"] == "closed"
    store.close()


def test_unverified_tokens_fail_closed_and_are_not_completion(tmp_path):
    assert verifiable_token_usage({}) is None
    # A plain mapping is refused even when it carries perfectly good-looking
    # counters: keys are not evidence, and a dict is exactly what a value that
    # LOST its provenance (`dict(u)`, `{**u}`, a JSON round trip) degrades to.
    assert verifiable_token_usage({"prompt_tokens": 1, "completion_tokens": 1}) is None
    # The same counters through the seam that attests a provider reply do
    # measure -- so this is fail-closed, not a meter that never counts.
    assert verifiable_token_usage(_attested_usage(1, 1)) == 2
    store = _store(tmp_path)
    _start(store)
    store.freeze_auto_mode_budget_initial_tokens(
        "auto-run-1", 10, extra_token_multiplier=1.5
    )
    with pytest.raises(AutoBudgetDenied) as denied:
        store.reserve_auto_mode_budget(
            run_id="auto-run-1",
            admission_id="tok-1",
            consumer="token",
            action_group_id="tok-1",
            token_upper_bound=None,
        )
    assert denied.value.reason == "budget_measurement_unavailable"
    assert TERMINAL_USER_TRUTH[denied.value.reason] == "无法验证 token 预算"
    assert is_completion_disguise("completed_with_issues", denied.value.reason)
    store.close()


def test_pre_provider_token_bound_covers_prompt_and_completion():
    cfg = _llm()
    assert token_upper_bound(cfg) is None  # output-only is not a total bound
    short = token_upper_bound(
        cfg,
        messages=[{"role": "user", "content": "x"}],
        tools=[],
    )
    long = token_upper_bound(
        cfg,
        messages=[{"role": "user", "content": "x" * 10_000}],
        tools=[],
    )
    assert short is not None and short > cfg.max_tokens
    assert long is not None and long > short
    assert token_upper_bound(cfg, messages=[{"content": object()}]) is None


def test_token_settlement_cannot_exceed_reserved_or_frozen_hard_limit(tmp_path):
    store = _store(tmp_path)
    _start(store)
    store.freeze_auto_mode_budget_initial_tokens(
        "auto-run-1", 100, extra_token_multiplier=1.5
    )
    reserved = store.reserve_auto_mode_budget(
        run_id="auto-run-1",
        admission_id="token-overrun",
        consumer="token",
        action_group_id="token-overrun",
        token_upper_bound=100,
    )
    with pytest.raises(AutoBudgetDenied) as denied:
        store.commit_auto_mode_budget(
            reserved["reservation"]["admission_id"], committed_amount=1000
        )
    assert denied.value.reason == "budget_exhausted"
    row = next(
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["admission_id"] == "token-overrun"
    )
    assert row["state"] == "committed"
    assert row["committed_amount"] == 1000
    assert (
        AutoBudgetAdmission(store).project_usage("auto-run-1")["circuit"]["state"]
        == "tripped"
    )
    store.close()


def test_execution_admission_is_single_use_and_replay_identity_is_exact(tmp_path):
    store = _store(tmp_path)
    _start(store)
    budget = AutoBudgetAdmission(store)
    fingerprint = canonical_action_fingerprint(
        kind="tool", name="write_file", arguments={"path": "a.txt"}
    )
    fields = {
        "run_id": "auto-run-1",
        "admission_id": "single-use",
        "consumer": "native_tool",
        "action_group_id": "batch:call-1",
        "action_sha256": fingerprint,
    }
    budget.reserve(**fields)
    with pytest.raises(AutoBudgetDenied, match="already used"):
        budget.reserve(**fields)
    changed = canonical_action_fingerprint(
        kind="tool", name="write_file", arguments={"path": "b.txt"}
    )
    with pytest.raises(AutoBudgetConflictError):
        store.reserve_auto_mode_budget(**{**fields, "action_sha256": changed})
    assert execution_action_group("batch", "call-1") == "batch:call-1"
    assert execution_action_group("batch", "call-1") != execution_action_group(
        "batch", "call-2"
    )
    assert execution_action_group("model") != execution_action_group("model")
    store.close()


def test_replay_cannot_bypass_an_open_circuit(tmp_path):
    store = _store(tmp_path)
    _start(store)
    fields = {
        "run_id": "auto-run-1",
        "admission_id": "before-trip",
        "consumer": "review",
        "action_group_id": "before-trip",
    }
    store.reserve_auto_mode_budget(**fields)
    store.trip_auto_mode_budget_circuit(
        "auto-run-1", reason="loop_detected", field="same_action_no_delta_limit"
    )
    with pytest.raises(AutoBudgetDenied) as denied:
        store.reserve_auto_mode_budget(**fields)
    assert denied.value.reason == "loop_detected"
    store.close()


def test_gateway_token_denial_precedes_provider_invocation(tmp_path):
    store = _store(tmp_path)
    _start(store)
    store.freeze_auto_mode_budget_initial_tokens(
        "auto-run-1", 1, extra_token_multiplier=1.0
    )
    runner = object.__new__(gateway_mod.SessionRunner)
    runner.store = store
    runner.cfg = Config()
    state = SimpleNamespace(
        active_auto_mode_run_id="auto-run-1",
        active_action_group_id=None,
        cell_index=1,
        auto_budget_terminal_reason=None,
        cancel=threading.Event(),
    )
    provider_calls = {"n": 0}

    def provider(*_args, **_kwargs):
        provider_calls["n"] += 1
        return {"usage": {"prompt_tokens": 1, "completion_tokens": 1}}

    with pytest.raises(AutoBudgetDenied) as denied:
        runner._invoke_model_with_auto_budget(
            state,
            [{"role": "user", "content": "must not reach provider"}],
            _llm("agent"),
            provider,
        )
    assert denied.value.reason == "budget_exhausted"
    assert provider_calls["n"] == 0
    rows = store.list_auto_mode_budget_reservations("auto-run-1")
    assert [item["state"] for item in rows if item["consumer"] == "model"] == [
        "released"
    ]
    assert [item for item in rows if item["consumer"] == "token"] == []
    store.close()


def test_a_cancelled_calls_late_denial_cannot_trip_the_next_turn(tmp_path):
    """Stop releases the turn; the provider request keeps going detached.

    Its post-processing (`usage_total is None`, or a denial while settling)
    then runs on that detached thread, possibly after the next turn has been
    admitted and installed a new Auto Mode run. Re-reading the live run id
    there tripped the *new* run and set the shared cancel Event -- aborting a
    turn that never asked to stop. The denial belongs to the run that made the
    call, and only that run.
    """

    store = _store(tmp_path)
    _start(store)
    runner = object.__new__(gateway_mod.SessionRunner)
    runner.store = store
    runner.cfg = Config()
    # The session has moved on: Stop was pressed, the coordinator cleared the
    # Event, and the next turn installed its own run.
    state = SimpleNamespace(
        active_auto_mode_run_id="auto-run-NEXT",
        active_action_group_id=None,
        cell_index=1,
        auto_budget_terminal_reason=None,
        cancel=threading.Event(),
    )
    denied = AutoBudgetDenied(
        "budget_measurement_unavailable",
        "adapter token usage is not verifiable",
        field="extra_token_multiplier",
    )

    runner._note_auto_budget_trip(state, denied, run_id="auto-run-1")

    assert not state.cancel.is_set(), "a late denial cancelled the following turn"
    assert state.auto_budget_terminal_reason is None
    store.close()


def test_a_live_denial_still_cancels_its_own_turn(tmp_path):
    """The pin must not disarm the ordinary path it was added to protect."""

    store = _store(tmp_path)
    _start(store)
    runner = object.__new__(gateway_mod.SessionRunner)
    runner.store = store
    runner.cfg = Config()
    state = SimpleNamespace(
        active_auto_mode_run_id="auto-run-1",
        active_action_group_id=None,
        cell_index=1,
        auto_budget_terminal_reason=None,
        cancel=threading.Event(),
    )
    denied = AutoBudgetDenied("budget_exhausted", "no headroom", field="max_cells")

    runner._note_auto_budget_trip(state, denied, run_id="auto-run-1")

    assert state.cancel.is_set()
    assert state.auto_budget_terminal_reason == "budget_exhausted"
    store.close()


def test_parent_and_child_share_root_run_id(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_review_rounds=2))
    store.ensure_auto_mode_budget_state(
        "child-run",
        root_run_id="auto-run-1",
        started_at=200,
    )
    _reserve(store, admission_id="root-r", action_group_id="root-r")
    store.reserve_auto_mode_budget(
        run_id="child-run",
        admission_id="child-r",
        consumer="review",
        action_group_id="child-r",
        amount=1,
    )
    usage = AutoBudgetAdmission(store).project_usage("child-run")
    assert usage["budget_usage"]["max_review_rounds"]["reserved"] == 2
    store.close()


def test_repair_budget_exhaustion_is_not_a_pass(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_repair_rounds=1, max_review_rounds=2))
    review = ScientificReviewService(
        store=store,
        config=Config(
            auto_mode=AutoModeConfig(
                result_review_mode="auto_fix",
                budgets=AutoModeBudgets(max_repair_rounds=1),
            ),
            roadmap_features=RoadmapFeatureFlags(stage5_auto_repair=True),
        ),
        chat_call=_pass_chat,
    )
    broken = freeze_evidence_snapshot(
        {
            "identity": {
                "root_frame_id": "root-1",
                "branch_id": "root-1",
                "turn_id": "turn-1",
                "execution_id": "execution-1",
            },
            "user_request": "report n",
            "candidate_answer": "resid.csv has n=99 and mean=2.0",
            "artifacts": [
                {
                    "artifact_id": "art-1",
                    "filename": "resid.csv",
                    "content_type": "text/csv",
                    "version_id": "ver-1",
                    "checksum": "a" * 64,
                    "exists": True,
                }
            ],
            "adapters": [
                {
                    "adapter": "table",
                    "version_id": "ver-1",
                    "artifact_id": "art-1",
                    "complete": True,
                    "summary": {
                        "row_count": 2,
                        "columns": {"value": {"mean": 2.0}},
                    },
                }
            ],
        }
    )
    initial = {
        "verdict": "issues",
        "findings": [
            {"severity": "high", "fingerprint": "same-finding", "finding_id": "f1"}
        ],
        "snapshot": broken,
    }

    @declare_deterministic_repair
    def noop_repair(snapshot, findings):
        del findings
        return {
            "changed": True,
            "self_certified": False,
            "candidate_answer": snapshot.get("candidate_answer"),
            "after_version_ids": [],
            "artifacts": list(snapshot.get("artifacts") or []),
        }

    repaired = AutoRepairService(
        store=store,
        config=Config(
            auto_mode=AutoModeConfig(
                result_review_mode="auto_fix",
                budgets=AutoModeBudgets(max_repair_rounds=1),
            ),
            roadmap_features=RoadmapFeatureFlags(stage5_auto_repair=True),
        ),
        scientific_review=review,
        repair_fn=noop_repair,
    ).run(
        initial=initial,
        result_review_mode="auto_fix",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        run_id="auto-run-1",
    )
    assert repaired.get("verdict") != "pass"
    assert repaired.get("stop_reason") in {"budget_exhausted", "loop_detected"}
    store.close()


def test_repeated_finding_reservations_are_settled_not_left_reserved(tmp_path):
    """A reservation that is never settled is a permanent charge.

    `AutoRepairService` reserves against `repeated_finding` and `repair` in
    the same block, but built the finding admission id inline, so the only id
    that reached commit/mark_unknown was the repair one. Reserved counts
    against remaining exactly like committed does -- that is the whole point
    of reserving before acting -- so every repair round permanently consumed
    a `repeated_finding` slot that no fact ever confirmed.
    """

    from openai4s.config import AutoModeConfig, RoadmapFeatureFlags
    from openai4s.server.auto_repair import AutoRepairService

    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_repair_rounds=2))
    cfg = Config(
        roadmap_features=RoadmapFeatureFlags(stage5_auto_repair=True),
        auto_mode=AutoModeConfig(
            result_review_mode="auto_fix",
            approvals_reviewer="auto_review",
            budgets=AutoModeBudgets(max_repair_rounds=2),
        ),
    )
    service = AutoRepairService(
        store=store,
        config=cfg,
        scientific_review=SimpleNamespace(
            evaluate=lambda *a, **k: {"verdict": "pass", "findings": []}
        ),
        repair_fn=declare_deterministic_repair(
            lambda snapshot, findings: {
                "changed": True,
                "candidate_answer": "corrected",
            }
        ),
    )
    service.run(
        initial={
            "verdict": "issues",
            "snapshot": {"candidate_answer": "wrong"},
            "findings": [{"severity": "high", "claim": "n=9", "id": "f-1"}],
        },
        result_review_mode="auto_fix",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        run_id="auto-run-1",
    )

    rows = store.list_auto_mode_budget_reservations("auto-run-1")
    finding_rows = [item for item in rows if item["consumer"] == "repeated_finding"]
    assert finding_rows, "no repeated_finding reservation was taken at all"
    assert [item["state"] for item in finding_rows] == [
        "committed"
    ], "repeated_finding reservation was never settled"
    store.close()


def test_every_declared_consumer_has_a_sink_or_is_named_unwired():
    """A published limit with no sink permits an unbounded number of actions.

    `repair_turn` sat in CONSUMERS with a limit, a projected `used`, and no
    reserve call anywhere -- so the field read as measured while measuring
    nothing. It is now wired through AutoRepairService; UNWIRED_CONSUMERS
    stays as the fail-closed inventory for any future hole.
    """

    assert "repair_turn" in SINK_REGISTRY
    assert "repair_turn" not in UNWIRED_CONSUMERS
    assert not (set(SINK_REGISTRY) & set(UNWIRED_CONSUMERS))
    assert set(SINK_REGISTRY) | set(UNWIRED_CONSUMERS) == set(
        CONSUMERS
    ), "a consumer is neither wired to a sink nor declared unwired"
    inventory = inspect_budget_wiring()
    assert inventory["missing_sinks"] == []
    assert inventory["sink_bypass_count"] == 0
    assert inventory["ga_ready"] is True
    assert FIELD_AUTHORITIES["repair_turns_per_round"] == "auto_budget"
    assert "repair_turn" in inventory["sinks"]


def test_missing_token_ceiling_pauses_only_once_ceilings_bind(tmp_path, monkeypatch):
    """An adapter with no stateable ceiling must not pause a pre-freeze run.

    The Web turn loop gates its whole token block on `token_phase_active`, so
    before the extra phase an adapter that cannot state a prompt-plus-
    completion bound simply runs. The review path applied the same check
    unconditionally and treated the silence as `budget_measurement_
    unavailable`, pausing the entire run at its first review -- one missing
    capability, two answers, decided by which sink saw it first.

    Once a review round has landed the ceiling does bind, and the same
    adapter is correctly fatal.
    """

    from openai4s.server import scientific_review as review_mod

    monkeypatch.setattr(review_mod, "token_upper_bound", lambda *a, **k: None)
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_review_rounds=2))
    service = ScientificReviewService(
        store=store,
        config=Config(
            auto_mode=AutoModeConfig(result_review_mode="review_only"),
            roadmap_features=RoadmapFeatureFlags(stage3_scientific_review_shadow=True),
        ),
        chat_call=_pass_chat,
    )
    call = dict(
        result_review_mode="review_only",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        chat_call=_pass_chat,
        run_id="auto-run-1",
    )

    first = service.evaluate(_snapshot(), **call)
    assert first["verdict"] == "pass", first.get("reason")
    assert first.get("reason") != "budget_measurement_unavailable"
    assert not [
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["consumer"] == "token"
    ], "a token reservation was taken with no ceiling to reserve against"

    # The committed review round is what makes ceilings bind from here on.
    assert AutoBudgetAdmission(store).token_phase_active("auto-run-1") is True
    second = service.evaluate(_snapshot(), **call)
    assert second["reason"] == "budget_measurement_unavailable"
    store.close()


def _stage5_cfg(**budget_overrides) -> Config:
    return Config(
        roadmap_features=RoadmapFeatureFlags(stage5_auto_repair=True),
        auto_mode=AutoModeConfig(
            result_review_mode="auto_fix",
            approvals_reviewer="auto_review",
            budgets=AutoModeBudgets(**budget_overrides),
        ),
    )


def _issues_initial() -> dict:
    return {
        "verdict": "issues",
        "snapshot": {"candidate_answer": "wrong"},
        "findings": [
            {"severity": "high", "fingerprint": "same-finding", "finding_id": "f-1"}
        ],
    }


def test_named_unwired_consumer_is_a_missing_sink_and_refuses_ga(monkeypatch):
    """Naming a hole is not GA-ready. inspect_budget_wiring fail-closes it."""

    from openai4s.server import auto_budget as budget_mod

    monkeypatch.setattr(
        budget_mod,
        "UNWIRED_CONSUMERS",
        {"phantom": "named unwired for the fail-closed probe"},
    )
    inventory = inspect_budget_wiring()
    assert "phantom" in inventory["missing_sinks"]
    assert inventory["ga_ready"] is False
    assert inventory["sink_bypass_count"] >= 1
    status = rollout_status(
        Config(roadmap_features=RoadmapFeatureFlags(stage12_auto_mode_ga=True))
    )
    assert status["auto_budget"]["ga_ready"] is False
    assert status["ga_refused"] is True
    assert "budget_sink_unwired" in status["ga_blocked_on"]


def test_thirteenth_repair_turn_does_not_invoke_the_provider(tmp_path):
    """Per-round limit 12: the 12th provider call runs, the 13th does not.

    Counts the real callable, not a mocked budget counter, against a real
    SQLite reservation ledger.
    """

    store = _store(tmp_path)
    _start(store, budgets=_budgets(repair_turns_per_round=12, max_repair_rounds=2))
    provider_calls = {"n": 0}

    def provider():
        provider_calls["n"] += 1
        return "ok"

    def metered_repair(snapshot, findings, admission=None):
        del findings
        for _ in range(13):
            admission.run_provider(provider)
        return {
            "changed": True,
            "self_certified": False,
            "candidate_answer": snapshot.get("candidate_answer"),
            "after_version_ids": [],
        }

    result = AutoRepairService(
        store=store,
        config=_stage5_cfg(repair_turns_per_round=12, max_repair_rounds=2),
        scientific_review=SimpleNamespace(
            evaluate=lambda *a, **k: (_ for _ in ()).throw(
                AssertionError("re-review must not run after turn denial")
            )
        ),
        repair_fn=metered_repair,
    ).run(
        initial=_issues_initial(),
        result_review_mode="auto_fix",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        run_id="auto-run-1",
    )
    assert provider_calls["n"] == 12
    assert result.get("stop_reason") == "budget_exhausted"
    assert result.get("verdict") != "pass"
    turn_rows = [
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["consumer"] == "repair_turn"
    ]
    assert len(turn_rows) == 12
    assert [item["state"] for item in turn_rows] == ["committed"] * 12
    usage = AutoBudgetAdmission(store).project_usage("auto-run-1")
    meter = usage["budget_usage"]["repair_turns_per_round"]
    assert meter["authority"] == "auto_budget"
    assert meter["used"] == 12
    assert meter["reserved"] == 0
    assert meter["remaining"] == 0
    store.close()


def test_deterministic_repair_does_not_consume_repair_turns(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(max_repair_rounds=2))
    result = AutoRepairService(
        store=store,
        config=_stage5_cfg(max_repair_rounds=2),
        scientific_review=SimpleNamespace(
            evaluate=lambda *a, **k: {"verdict": "pass", "findings": []}
        ),
        repair_fn=apply_claim_repair,
    ).run(
        initial={
            "verdict": "issues",
            "snapshot": {
                "candidate_answer": "resid.csv has n=99 and mean=2.0",
                "adapters": [
                    {
                        "adapter": "table",
                        "complete": True,
                        "summary": {
                            "row_count": 2,
                            "columns": {"value": {"mean": 2.0}},
                        },
                    }
                ],
                "artifacts": [],
            },
            "findings": [
                {
                    "severity": "high",
                    "fingerprint": "n-claim",
                    "finding_id": "f-1",
                }
            ],
        },
        result_review_mode="auto_fix",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        run_id="auto-run-1",
    )
    assert result.get("verdict") == "pass"
    turn_rows = [
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["consumer"] == "repair_turn"
    ]
    assert turn_rows == []
    usage = AutoBudgetAdmission(store).project_usage("auto-run-1")
    assert usage["budget_usage"]["repair_turns_per_round"]["used"] == 0
    assert usage["budget_usage"]["repair_turns_per_round"]["reserved"] == 0
    store.close()


def test_legacy_repair_fn_is_refused_as_metered(tmp_path):
    store = _store(tmp_path)
    _start(store)
    called = {"n": 0}

    def legacy(snapshot, findings):
        called["n"] += 1
        del snapshot, findings
        return {"changed": True, "candidate_answer": "x"}

    with pytest.raises(RuntimeError, match="unmetered"):
        AutoRepairService(
            store=store,
            config=_stage5_cfg(),
            scientific_review=SimpleNamespace(evaluate=lambda *a, **k: {}),
            repair_fn=legacy,
        ).run(
            initial=_issues_initial(),
            result_review_mode="auto_fix",
            agent_cfg=_llm("agent"),
            reviewer_cfg=_llm("reviewer"),
            run_id="auto-run-1",
        )
    assert called["n"] == 0
    adapted = AutoRepairService(
        store=store,
        config=_stage5_cfg(),
        scientific_review=SimpleNamespace(
            evaluate=lambda *a, **k: {"verdict": "pass", "findings": []}
        ),
        repair_fn=declare_deterministic_repair(legacy),
    ).run(
        initial=_issues_initial(),
        result_review_mode="auto_fix",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        run_id="auto-run-1",
    )
    assert called["n"] == 1
    assert adapted.get("verdict") == "pass"
    store.close()


def test_repair_turn_exception_marks_unknown_not_released(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(repair_turns_per_round=12))

    def boom(snapshot, findings, admission=None):
        del snapshot, findings
        admission.admit_turn()
        raise RuntimeError("provider response was lost")

    with pytest.raises(RuntimeError, match="lost"):
        AutoRepairService(
            store=store,
            config=_stage5_cfg(repair_turns_per_round=12),
            scientific_review=SimpleNamespace(evaluate=lambda *a, **k: {}),
            repair_fn=boom,
        ).run(
            initial=_issues_initial(),
            result_review_mode="auto_fix",
            agent_cfg=_llm("agent"),
            reviewer_cfg=_llm("reviewer"),
            run_id="auto-run-1",
        )
    turn_rows = [
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["consumer"] == "repair_turn"
    ]
    assert turn_rows
    assert [item["state"] for item in turn_rows] == ["unknown"]
    finding_rows = [
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["consumer"] == "repeated_finding"
    ]
    repair_rows = [
        item
        for item in store.list_auto_mode_budget_reservations("auto-run-1")
        if item["consumer"] == "repair"
    ]
    assert [item["state"] for item in finding_rows] == ["unknown"]
    assert [item["state"] for item in repair_rows] == ["unknown"]
    store.close()


def test_repair_turn_restart_does_not_increase_remaining(tmp_path):
    path = tmp_path / "repair-turn-restart.db"
    store = Store(path)
    _start(store, budgets=_budgets(repair_turns_per_round=12))

    def three_turns(snapshot, findings, admission=None):
        del findings
        for _ in range(3):
            admission.admit_turn()
        return {
            "changed": True,
            "self_certified": False,
            "candidate_answer": snapshot.get("candidate_answer"),
            "after_version_ids": [],
        }

    AutoRepairService(
        store=store,
        config=_stage5_cfg(repair_turns_per_round=12),
        scientific_review=SimpleNamespace(
            evaluate=lambda *a, **k: {"verdict": "pass", "findings": []}
        ),
        repair_fn=three_turns,
    ).run(
        initial=_issues_initial(),
        result_review_mode="auto_fix",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        run_id="auto-run-1",
    )
    before = AutoBudgetAdmission(store).project_usage("auto-run-1")
    remaining_before = before["budget_usage"]["repair_turns_per_round"]["remaining"]
    used_before = before["budget_usage"]["repair_turns_per_round"]["used"]
    assert used_before == 3
    store.close()
    reopened = Store(path)
    after = AutoBudgetAdmission(reopened).project_usage("auto-run-1")
    assert after["budget_usage"]["repair_turns_per_round"]["used"] == used_before
    assert (
        after["budget_usage"]["repair_turns_per_round"]["remaining"] == remaining_before
    )
    reopened.close()


def test_parent_and_child_share_repair_turn_root(tmp_path):
    store = _store(tmp_path)
    _start(store, budgets=_budgets(repair_turns_per_round=12))
    store.ensure_auto_mode_budget_state(
        "child-run",
        root_run_id="auto-run-1",
        started_at=200,
    )
    for index in range(6):
        store.reserve_auto_mode_budget(
            run_id="auto-run-1",
            admission_id=f"p-turn-{index}",
            consumer="repair_turn",
            action_group_id=f"p-turn-{index}",
            amount=1,
        )
    for index in range(6):
        store.reserve_auto_mode_budget(
            run_id="child-run",
            admission_id=f"c-turn-{index}",
            consumer="repair_turn",
            action_group_id=f"c-turn-{index}",
            amount=1,
        )
    with pytest.raises(AutoBudgetDenied) as denied:
        store.reserve_auto_mode_budget(
            run_id="child-run",
            admission_id="c-turn-6",
            consumer="repair_turn",
            action_group_id="c-turn-6",
            amount=1,
        )
    assert denied.value.reason == "budget_exhausted"
    store.close()


def test_concurrent_last_repair_turn_has_one_winner(tmp_path):
    path = tmp_path / "repair-turn-race.db"
    store_a = Store(path)
    _start(store_a, budgets=_budgets(repair_turns_per_round=2))
    first = store_a.reserve_auto_mode_budget(
        run_id="auto-run-1",
        admission_id="turn-0",
        consumer="repair_turn",
        action_group_id="turn-0",
        amount=1,
    )
    store_a.commit_auto_mode_budget(
        first["reservation"]["admission_id"], committed_amount=1
    )
    store_b = Store(path)
    outcomes: list[str] = []
    barrier = threading.Barrier(2)

    def attempt(store: Store, admission_id: str) -> None:
        barrier.wait()
        try:
            store.reserve_auto_mode_budget(
                run_id="auto-run-1",
                admission_id=admission_id,
                consumer="repair_turn",
                action_group_id=admission_id,
                amount=1,
            )
            outcomes.append("ok")
        except AutoBudgetDenied:
            outcomes.append("denied")

    threads = [
        threading.Thread(target=attempt, args=(store_a, "turn-a")),
        threading.Thread(target=attempt, args=(store_b, "turn-b")),
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert outcomes.count("ok") == 1
    assert outcomes.count("denied") == 1
    store_a.close()
    store_b.close()


def test_pinned_identity_outranks_the_live_run_on_the_provider_thread(tmp_path):
    """A detached call reserves against the run that made it, not the live one.

    ``_invoke_model_with_auto_budget`` runs on ChatModel's provider thread.
    Reading ``st.active_auto_mode_run_id`` there, after Stop released the turn
    and the next turn installed its run, reserved and settled the NEW run's
    budget for a request it never made. The owning thread pins the identity
    through ``call_context`` before the hand-off; the wrapper must use it.
    """
    store = _store(tmp_path)
    _start(store)  # no token phase: only the model admission is exercised
    runner = object.__new__(gateway_mod.SessionRunner)
    runner.store = store
    runner.cfg = Config()
    state = SimpleNamespace(
        # The next turn is already running by the time the detached call admits.
        active_auto_mode_run_id="auto-run-NEXT",
        active_action_group_id=None,
        cell_index=7,
        auto_budget_terminal_reason=None,
        cancel=threading.Event(),
    )
    pinned = runner._auto_budget_call_context(
        SimpleNamespace(
            active_auto_mode_run_id="auto-run-1",
            active_action_group_id=None,
            cell_index=1,
        )
    )
    assert pinned["run_id"] == "auto-run-1"

    runner._invoke_model_with_auto_budget(
        state,
        [{"role": "user", "content": "hi"}],
        _llm("agent"),
        lambda *a, **k: {"usage": _attested_usage()},
        **pinned,
    )
    assert store.list_auto_mode_budget_reservations(
        "auto-run-1"
    ), "the pinned run was not charged"
    assert (
        store.list_auto_mode_budget_reservations("auto-run-NEXT") == []
    ), "the live (next) run was charged by a call it never made"

    # Paired negative: the reply above settled because it was attested, not
    # because the wrapper accepts any dict that looks like usage. The bare
    # form is refused at the same boundary -- and the refusal is still pinned
    # to the run that made the call.
    with pytest.raises(AutoBudgetDenied) as refused:
        runner._invoke_model_with_auto_budget(
            state,
            [{"role": "user", "content": "hi again"}],
            _llm("agent"),
            lambda *a, **k: {"usage": {"prompt_tokens": 1, "completion_tokens": 1}},
            **{**pinned, "action_group_id": "unattested-call"},
        )
    assert refused.value.reason == "budget_measurement_unavailable"
    assert (
        store.list_auto_mode_budget_reservations("auto-run-NEXT") == []
    ), "the live (next) run absorbed another run's refusal"
    store.close()


def test_verified_zero_settles_to_zero_in_storage_and_projection(tmp_path):
    store = _store(tmp_path)
    try:
        _start(store)
        store.freeze_auto_mode_budget_initial_tokens(
            "auto-run-1", 100, extra_token_multiplier=1
        )
        _reserve(
            store,
            admission_id="zero",
            action_group_id="zero",
            consumer="token",
            amount=80,
            token_upper_bound=80,
        )
        store.commit_auto_mode_budget("zero", committed_amount=0)
        meter = AutoBudgetAdmission(store).project_usage("auto-run-1")["budget_usage"][
            "extra_token_multiplier"
        ]
        assert meter["used"] == 0 and meter["remaining"] == 100
        _reserve(
            store,
            admission_id="next",
            action_group_id="next",
            consumer="token",
            amount=100,
            token_upper_bound=100,
        )
    finally:
        store.close()


@pytest.mark.stubbed_backend
def test_initial_unmeasured_facade_reply_cannot_freeze_a_zero_budget(
    tmp_path, monkeypatch
):
    from openai4s import llm
    from openai4s.config import LLMConfig

    store = _store(tmp_path)
    try:
        _start(store)
        runner = object.__new__(gateway_mod.SessionRunner)
        runner.store = store
        runner.cfg = Config()
        state = SimpleNamespace(
            root_frame_id="root-1",
            active_auto_mode_run_id="auto-run-1",
            active_action_group_id=None,
            cell_index=1,
            auto_budget_terminal_reason=None,
            cancel=threading.Event(),
        )
        monkeypatch.setattr(
            llm.transport,
            "post_json",
            lambda *_args: {
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]
            },
        )
        with pytest.raises(AutoBudgetDenied) as caught:
            runner._invoke_model_with_auto_budget(
                state,
                [{"role": "user", "content": "hi"}],
                LLMConfig(provider="chatgpt", api_key="test-key"),
                llm.chat,
                run_id="auto-run-1",
                action_group_id="initial",
                extra=False,
            )
        assert caught.value.reason == "budget_measurement_unavailable"
        assert caught.value.llm_not_started is False
        runner._freeze_auto_budget_tokens(state)
        rows = store.list_auto_mode_budget_reservations("auto-run-1")
        assert [row["state"] for row in rows if row["consumer"] == "model"] == [
            "unknown"
        ]
        budget = store.get_auto_mode_budget_state("auto-run-1")
        assert not any(event["type"] == "freeze" for event in budget.get("events", []))
    finally:
        store.close()


def test_unsent_reviewer_error_releases_review_and_token_reservations(tmp_path):
    store = _store(tmp_path)
    try:
        _start(store, budgets=_budgets(max_review_rounds=2))

        def refuse(*_args, **_kwargs):
            error = RuntimeError("local refusal")
            error.llm_not_started = True
            raise error

        service = ScientificReviewService(
            store=store,
            config=Config(
                auto_mode=AutoModeConfig(result_review_mode="review_only"),
                roadmap_features=RoadmapFeatureFlags(
                    stage3_scientific_review_shadow=True
                ),
            ),
            chat_call=refuse,
        )
        service.evaluate(
            _snapshot(),
            result_review_mode="review_only",
            agent_cfg=_llm("agent"),
            reviewer_cfg=_llm("reviewer"),
            run_id="auto-run-1",
        )
        rows = store.list_auto_mode_budget_reservations("auto-run-1")
        assert {row["consumer"] for row in rows} == {"review", "token"}
        assert all(row["state"] == "released" for row in rows)
    finally:
        store.close()


def test_failed_call_budget_overrun_retains_real_usage(tmp_path):
    from openai4s.llm.models import LLMError

    store = _store(tmp_path)
    try:
        _start(store)
        store.freeze_auto_mode_budget_initial_tokens(
            "auto-run-1", 100, extra_token_multiplier=1
        )
        runner = object.__new__(gateway_mod.SessionRunner)
        runner.store = store
        runner.cfg = Config()
        state = SimpleNamespace(
            active_auto_mode_run_id="auto-run-1",
            active_action_group_id=None,
            cell_index=1,
            auto_budget_terminal_reason=None,
            cancel=threading.Event(),
        )
        config = _llm("agent")
        config.total_token_upper_bound = 80

        def failed(*_args, **_kwargs):
            error = LLMError("failed after billing")
            # `llm.chat()` re-attests `error.usage` through `normalize_usage`
            # on the way out, exactly as it does a successful reply -- the
            # provider billed, so the counters are real even though the call
            # failed. A bare dict here would be a fake that skipped that.
            error.usage = _attested_usage(80, 1)
            raise error

        with pytest.raises(AutoBudgetDenied) as caught:
            runner._invoke_model_with_auto_budget(
                state,
                [],
                config,
                failed,
                run_id="auto-run-1",
                action_group_id="old-call",
                extra=True,
            )
        assert caught.value.llm_not_started is False
        assert verifiable_token_usage(caught.value.usage) == 81
        # Paired negative: 81 is retained because the failure carried attested
        # counters, not because the settlement re-derives a total from any
        # dict shaped like usage. Stripped of its attestation, the same
        # payload is unmeasured and settles unknown instead.
        assert (
            verifiable_token_usage({"prompt_tokens": 80, "completion_tokens": 1})
            is None
        )
    finally:
        store.close()


def test_a_deeply_nested_request_still_gets_a_bound():
    """The node count used to recurse and raise past ~500 levels of nesting.

    That mattered far from here: the quota reservation in `LLMService` reads
    ANY raise as "this call cannot be priced", which it then treated as free.
    A cell could put a deeply nested value in a message key the adapters drop
    and buy an unmetered fan-out — 32 concurrent calls and 1280 tokens through
    a 100-token window.

    Never `json.dumps`: the C encoder serialises depth 5000 without complaint.
    It was this count, which is now iterative.
    """
    from openai4s.config import LLMConfig
    from openai4s.server.auto_budget import token_upper_bound_parts

    # 600, and the number is load-bearing in both directions. The recursive
    # count died from ~450 on the oldest supported interpreter, so this is
    # past it; and `json.dumps` -- which this function still calls, and which
    # has its own limit tied to the interpreter's recursion limit -- handles
    # 600 on 3.10 but not 1500. An earlier draft used 2000 and passed on 3.13
    # while failing on 3.10 for a reason that has nothing to do with the count.
    #
    # Deeper than json itself can go is not left unguarded, it is simply not
    # this function's problem: `LLMService` treats any raise as unpriceable and
    # runs such a call alone, which
    # `test_a_call_nobody_can_price_runs_alone` pins.
    head = {"role": "user", "content": "x", "d": None}
    node = head
    for _ in range(600):
        node["d"] = {"n": None}
        node = node["d"]

    cfg = LLMConfig(provider="ark", api_key="k", max_tokens=64)
    parts = token_upper_bound_parts(cfg, messages=[head], max_tokens=64)
    assert parts is not None, "a deep request must be priceable, not free"
    prompt, completion, attempts = parts
    # Priced in proportion to what it is, not flattened to a token amount that
    # would let it through: 600 nested nodes at the per-node allowance.
    assert prompt > 64 * 600
    assert (completion, attempts) == (64, 3)


@pytest.mark.parametrize(("retries", "sends"), [(0, 2), (2, 3), (6, 7)])
def test_the_token_bound_prices_every_send_the_retry_policy_allows(retries, sends):
    """The reservation multiplies by the attempt ceiling. It read the
    transport's constant 3 while the transport now allows ``max_retries + 1``
    sends (never below two, for the stream-compatibility request): raising
    OPENAI4S_LLM_MAX_RETRIES to 6 would have reserved for 3 of 7 possible
    sends."""
    from openai4s.config import LLMConfig
    from openai4s.llm.transport import CallState
    from openai4s.server.auto_budget import token_upper_bound_parts

    cfg = LLMConfig(provider="ark", api_key="k", max_tokens=64, max_retries=retries)
    parts = token_upper_bound_parts(
        cfg, messages=[{"role": "user", "content": "x"}], max_tokens=64
    )
    assert parts is not None
    _prompt, _completion, attempts = parts
    assert attempts == sends == CallState.from_config(cfg).max_attempts


def test_an_adapter_without_a_retry_policy_keeps_the_default_attempt_bound():
    from openai4s.llm.transport import DEFAULT_MAX_ATTEMPTS
    from openai4s.server.auto_budget import token_upper_bound_parts

    parts = token_upper_bound_parts(
        {"input_token_upper_bound": 10, "max_tokens": 5}, max_tokens=5
    )
    assert parts == (10, 5, DEFAULT_MAX_ATTEMPTS)


# --------------------------------------------------------------------------
# Item 11: a send that got no byte of an answer, made again
# --------------------------------------------------------------------------


def _answered_after(abandoned: int, prompt: int = 20, completion: int = 10):
    """The answering send's measured counters, after ``abandoned`` sends that
    got no byte back, as ``llm.chat`` hands them on."""
    from openai4s.llm.usage import with_unanswered_sends

    return with_unanswered_sends(_attested_usage(prompt, completion), abandoned)


def _token_phase_runner(store):
    store.freeze_auto_mode_budget_initial_tokens(
        "auto-run-1", 1_000_000, extra_token_multiplier=1
    )
    runner = object.__new__(gateway_mod.SessionRunner)
    runner.store = store
    runner.cfg = Config()
    state = SimpleNamespace(
        active_auto_mode_run_id="auto-run-1",
        active_action_group_id=None,
        cell_index=1,
        auto_budget_terminal_reason=None,
        cancel=threading.Event(),
    )
    return runner, state


def _rows_by_group(store):
    return {
        row["action_group_id"]: row
        for row in store.list_auto_mode_budget_reservations("auto-run-1")
    }


@pytest.mark.stubbed_backend
def test_a_call_that_abandoned_a_send_is_charged_its_whole_token_reservation(
    tmp_path,
):
    """The provider may have billed the send it never answered, for an amount
    nobody will learn. Committing only the answer's tokens charged it nothing,
    where the failure that send used to end the call with charged the whole
    reservation; that reservation is priced for every send the retry policy
    allows. One model call is counted for each send."""
    store = _store(tmp_path)
    try:
        _start(store)
        runner, state = _token_phase_runner(store)
        for group, abandoned in (("answered", 0), ("replayed", 1)):
            usage = _answered_after(abandoned)
            runner._invoke_model_with_auto_budget(
                state,
                [{"role": "user", "content": "hi"}],
                _llm("agent"),
                lambda *_a, _usage=usage, **_k: {"usage": _usage},
                run_id="auto-run-1",
                action_group_id=group,
                extra=True,
            )
        rows = _rows_by_group(store)
        # Paired negative: nothing abandoned, the measured tokens are the spend.
        assert rows["answered:token"]["state"] == "committed"
        assert rows["answered:token"]["committed_amount"] == 30
        assert rows["answered"]["committed_amount"] == 1
        replayed = rows["replayed:token"]
        assert replayed["state"] == "unknown"
        assert replayed["committed_amount"] == replayed["reserved_amount"] > 30
        assert rows["replayed"]["state"] == "committed"
        assert rows["replayed"]["committed_amount"] == 2
        meter = AutoBudgetAdmission(store).project_usage("auto-run-1")["budget_usage"][
            "extra_token_multiplier"
        ]
        assert meter["used"] == 30 + replayed["reserved_amount"]
    finally:
        store.close()


@pytest.mark.stubbed_backend
def test_a_failed_call_that_abandoned_a_send_is_charged_its_whole_reservation(
    tmp_path,
):
    from openai4s.llm.models import LLMError

    store = _store(tmp_path)
    try:
        _start(store)
        runner, state = _token_phase_runner(store)
        for group, abandoned in (("measured", 0), ("replayed", 1)):

            def failed(*_args, _abandoned=abandoned, **_kwargs):
                error = LLMError("failed after billing")
                error.usage = _answered_after(_abandoned, 80, 1)
                raise error

            with pytest.raises(LLMError):
                runner._invoke_model_with_auto_budget(
                    state,
                    [{"role": "user", "content": "hi"}],
                    _llm("agent"),
                    failed,
                    run_id="auto-run-1",
                    action_group_id=group,
                    extra=True,
                )
        rows = _rows_by_group(store)
        assert rows["measured:token"]["state"] == "committed"
        assert rows["measured:token"]["committed_amount"] == 81
        assert rows["measured"]["committed_amount"] == 1
        replayed = rows["replayed:token"]
        assert replayed["state"] == "unknown"
        assert replayed["committed_amount"] == replayed["reserved_amount"] > 81
        assert rows["replayed"]["committed_amount"] == 2
    finally:
        store.close()


def _reviewer(store, chat):
    return ScientificReviewService(
        store=store,
        config=Config(
            auto_mode=AutoModeConfig(result_review_mode="review_only"),
            roadmap_features=RoadmapFeatureFlags(stage3_scientific_review_shadow=True),
        ),
        chat_call=chat,
    )


def _review_token_states(store, chat) -> list[str]:
    _reviewer(store, chat).evaluate(
        _snapshot(),
        result_review_mode="review_only",
        agent_cfg=_llm("agent"),
        reviewer_cfg=_llm("reviewer"),
        chat_call=chat,
        run_id="auto-run-1",
    )
    return [
        row["state"]
        for row in store.list_auto_mode_budget_reservations("auto-run-1")
        if row["consumer"] == "token"
    ]


@pytest.mark.stubbed_backend
@pytest.mark.parametrize(("abandoned", "state"), [(0, "committed"), (1, "unknown")])
def test_a_review_that_abandoned_a_send_is_charged_its_whole_token_reservation(
    tmp_path, abandoned, state
):
    def chat(messages, cfg, **kwargs):
        reply = _pass_chat(messages, cfg, **kwargs)
        reply["usage"] = _answered_after(abandoned)
        return reply

    store = _store(tmp_path)
    try:
        _start(store)
        assert _review_token_states(store, chat) == [state]
    finally:
        store.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize(("abandoned", "state"), [(0, "committed"), (1, "unknown")])
def test_a_failed_review_that_abandoned_a_send_is_charged_its_whole_reservation(
    tmp_path, abandoned, state
):
    """The answer came back measured and unusable, so the round is asked
    again; the first attempt's tokens settle by the same rule."""
    calls = {"n": 0}

    def chat(messages, cfg, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"content": "not json", "usage": _answered_after(abandoned)}
        return _pass_chat(messages, cfg, **kwargs)

    store = _store(tmp_path)
    try:
        _start(store, budgets=_budgets(max_review_rounds=2))
        assert _review_token_states(store, chat) == [state, "committed"]
        assert calls["n"] == 2
    finally:
        store.close()
