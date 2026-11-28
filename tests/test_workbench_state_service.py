from __future__ import annotations

from types import SimpleNamespace

from openai4s.config import LLMConfig
from openai4s.server.workbench_state import SessionWorkbenchStateService
from openai4s.store import Store


class _Store:
    def __init__(self, generations=None):
        self.generations = generations or {}

    def get_frame(self, frame_id):
        return {"frame_id": frame_id, "root_frame_id": frame_id}

    def latest_kernel_generation(self, root_frame_id, language, *, branch_id=None):
        del root_frame_id, branch_id
        return self.generations.get(language)


def _service(state=None, pending=(), generations=None, store=None):
    return SessionWorkbenchStateService(
        store or _Store(generations),
        state_for=lambda _root: state,
        history_for=lambda _root: [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "world", "compaction_handoff": True},
        ],
        llm_config_for=lambda _state: LLMConfig(
            provider="deepseek", model="deepseek-chat", api_key="test"
        ),
        pending_for=lambda _root: pending,
        context_window_fallback=10_000,
    )


def test_context_projects_components_without_message_content():
    result = _service().context("root")
    assert result["token_count"] > 0
    assert result["handoff"] is True
    assert {item["kind"] for item in result["layers"]} == {
        "system_prompt",
        "text",
        "images",
        "tool_schemas",
        "tool_calls",
        "tool_results",
        "artifact_refs",
        "wire_state",
    }
    assert "hello" not in repr(result)
    # `system_prompt` is its own layer rather than part of `text` because the
    # two answer to different remedies: standing context is rebuilt every turn
    # and compaction never touches it, so a large system prompt shown as
    # conversation sends the user to the one tool that cannot help.
    assert (
        "omitted" in result
    ), "a projection that lists only what is present reads as complete"


def test_context_says_when_compaction_kicks_in():
    """SET-5. "Context usage" showed totals only: nothing said how big the
    model's window is or at what size older turns get compacted. The runtime
    compacts past ``window * compaction_trigger_ratio``; the projection says
    both, against the same window it already reports as ``token_limit``."""
    result = _service().context("root")
    assert result["token_limit"] > 0
    assert result["compaction_trigger_ratio"] == 0.75
    assert result["compaction_threshold"] == int(result["token_limit"] * 0.75)

    service = SessionWorkbenchStateService(
        _Store(),
        state_for=lambda _root: None,
        history_for=lambda _root: [],
        llm_config_for=lambda _state: LLMConfig(
            provider="custom", model="no-such-model", api_key="test"
        ),
        pending_for=lambda _root: (),
        context_window_fallback=10_000,
        compaction_trigger_ratio=0.5,
    )
    other = service.context("root")
    assert other["compaction_trigger_ratio"] == 0.5
    assert other["compaction_threshold"] == int(other["token_limit"] * 0.5)


def test_p21_the_window_comes_from_the_config_it_is_handed_and_names_no_model():
    """P2-1 baseline (tests/test_llm_transport_typed.py, "P2-1").

    The service reports whatever window `llm_config_for` resolves to: a known
    model's usable window, or `context_window_fallback` for a provider the
    capability table does not know. The payload names neither the model nor
    the fallback, so the workbench cannot say which window it shows; a label
    is left to the later interface. Which config a cold session is handed is
    the Gateway's wiring (tests/test_model_revision_binding.py, "P2-1")."""
    from openai4s.llm.capabilities import get_model_capabilities

    labels = {"model", "provider", "model_label", "model_profile_id", "window_source"}

    unknown = _service().context("root")  # `deepseek`: not in the table
    assert unknown["token_limit"] == 10_000
    assert not labels & set(unknown)

    known = SessionWorkbenchStateService(
        _Store(),
        state_for=lambda _root: None,
        history_for=lambda _root: [],
        llm_config_for=lambda _state: LLMConfig(
            provider="claude", model="m1", api_key="test", base_url="https://a"
        ),
        pending_for=lambda _root: (),
        context_window_fallback=10_000,
    ).context("root")
    expected = get_model_capabilities("claude", "m1", base_url="https://a")
    assert known["token_limit"] == expected.usable_context_tokens != 10_000
    assert not labels & set(known)


def test_context_projects_safe_persistent_compaction_history(tmp_path):
    store = Store(tmp_path / "workbench-context.db")
    root_frame_id = store.new_frame(project_id="science")
    store.archive_compaction(
        frame_id=root_frame_id,
        project_id="science",
        branch_id=root_frame_id,
        ledger_cursor={"group_id": "ag-1", "ordinal": 3},
        recovery_pointer={"checkpoint_id": "cp-1"},
        generation_id="generation-1",
        summary="sensitive summary",
        handoff="sensitive handoff",
        compacted=[{"role": "tool", "content": "secret raw output"}],
        context_before={"total": 1200},
        context_after={"total": 400},
        artifact_refs=[{"artifact_id": "a-1", "version_id": "v-1"}],
    )

    context = _service(store=store).context(root_frame_id)

    assert context["compaction_count"] == 1
    history = context["compaction_history"][0]
    assert history["tokens_before"] == 1200
    assert history["tokens_after"] == 400
    assert history["artifact_refs"] == [
        {"artifact_id": "a-1", "version_id": "v-1", "sha256": ""}
    ]
    assert "secret raw output" not in repr(context)
    assert "sensitive summary" not in repr(context)


def test_security_never_claims_unstarted_sandbox(monkeypatch):
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    result = _service(pending=({"decision_id": "secret"},)).security("root")
    assert result["sandbox"]["state"] == "not_started"
    assert result["sandbox"]["enforced"] is False
    assert result["permission"]["pending_count"] == 1
    assert "secret" not in repr(result)


def test_security_uses_only_public_live_sandbox_fields():
    kernel = SimpleNamespace(
        sandbox_status={
            "mode": "auto",
            "state": "enforced",
            "backend": "seatbelt",
            "enforced": True,
            "self_test_passed": True,
            "network_policy": "blocked",
            "workspace": "/private/session",
            "temp_dir": "/private/tmp",
            "detail": "verified",
        }
    )
    state = SimpleNamespace(kernel=kernel)
    result = _service(state=state).security("root")
    assert result["sandbox"]["enforced"] is True
    assert result["sandbox"]["backend"] == "seatbelt"
    assert "workspace" not in result["sandbox"]
    assert "/private" not in repr(result)


def test_security_projects_an_r_only_worker_without_claiming_not_started():
    r_kernel = SimpleNamespace(
        sandbox_status={
            "mode": "auto",
            "state": "enforced",
            "backend": "seatbelt",
            "enforced": True,
            "self_test_passed": True,
            "network_policy": "blocked",
        }
    )
    state = SimpleNamespace(kernel=None, r_kernel=r_kernel)

    result = _service(state=state).security("root")

    assert result["sandbox"]["state"] == "enforced"
    assert result["sandbox"]["enforced"] is True
    assert result["sandbox"]["runtimes"] == [
        {
            "language": "r",
            "mode": "auto",
            "state": "enforced",
            "backend": "seatbelt",
            "enforced": True,
            "self_test_passed": True,
            "network_policy": "blocked",
        }
    ]


def test_security_aggregates_python_and_r_to_the_weakest_truthful_claim():
    python = SimpleNamespace(
        sandbox_status={
            "mode": "auto",
            "state": "enforced",
            "backend": "seatbelt",
            "enforced": True,
            "self_test_passed": True,
            "network_policy": "blocked",
        }
    )
    r = SimpleNamespace(
        sandbox_status={
            "mode": "auto",
            "state": "warning",
            "backend": "none",
            "enforced": False,
            "self_test_passed": False,
            "network_policy": "unknown",
            "detail": "R sandbox unavailable",
            "workspace": "/must/not/leak",
        }
    )

    result = _service(state=SimpleNamespace(kernel=python, r_kernel=r)).security("root")

    assert result["sandbox"]["state"] == "mixed"
    assert result["sandbox"]["backend"] == "mixed"
    assert result["sandbox"]["enforced"] is False
    assert result["sandbox"]["self_test_passed"] is False
    assert len(result["sandbox"]["runtimes"]) == 2
    assert "/must/not/leak" not in repr(result)


def test_security_keeps_last_verified_generation_after_ttl_release(tmp_path):
    store = Store(tmp_path / "workbench.db")
    root_frame_id = store.new_frame(project_id="science")
    generation = store.create_kernel_generation(
        root_frame_id=root_frame_id,
        language="python",
        environment={
            "sandbox": {
                "mode": "auto",
                "state": "enabled",
                "backend": "seatbelt",
                "enforced": True,
                "self_test_passed": True,
                "network_policy": "blocked",
                "detail": "verified",
                "workspace": "/must/not/leak",
            }
        },
        state="active",
        started_at=1000,
    )
    store.finish_kernel_generation(
        generation["generation_id"],
        state="released",
        reason="idle_ttl",
        ended_at=2000,
    )

    sandbox = _service(store=store).security(root_frame_id)["sandbox"]

    assert sandbox["state"] == "enabled"
    assert sandbox["enforced"] is True
    assert sandbox["self_test_passed"] is True
    assert sandbox["generation_ended"] is True
    assert sandbox["ended_languages"] == ["python"]
    assert sandbox["runtimes"][0]["source"] == "persisted_generation"
    assert sandbox["runtimes"][0]["generation_ended_reason"] == "idle_ttl"
    assert "generation ended (idle_ttl)" in sandbox["detail"]
    assert "/must/not/leak" not in repr(sandbox)


def test_live_and_ended_language_sandboxes_still_aggregate_to_weaker_claim():
    python = SimpleNamespace(
        sandbox_status={
            "mode": "auto",
            "state": "enabled",
            "backend": "seatbelt",
            "enforced": True,
            "self_test_passed": True,
            "network_policy": "blocked",
        }
    )
    ended_r = {
        "generation_id": "generation-r",
        "state": "released",
        "ended_at": 3000,
        "ended_reason": "manual_stop",
        "environment": {
            "sandbox": {
                "mode": "auto",
                "state": "unavailable",
                "backend": "none",
                "enforced": False,
                "self_test_passed": False,
                "network_policy": "not_enforced",
                "detail": "R sandbox unavailable",
            }
        },
    }

    sandbox = _service(
        state=SimpleNamespace(kernel=python, r_kernel=None),
        generations={"r": ended_r},
    ).security("root")["sandbox"]

    assert sandbox["state"] == "mixed"
    assert sandbox["enforced"] is False
    assert sandbox["self_test_passed"] is False
    assert sandbox["generation_ended"] is False
    assert sandbox["ended_languages"] == ["r"]
    assert {runtime["language"] for runtime in sandbox["runtimes"]} == {
        "python",
        "r",
    }


def test_delegation_event_projection_owns_the_output_exclusion():
    """The live delegation_child_event ships the browser-safe child shape.

    The projection contract (docs/webapp-api.md, delegations row) excludes
    result/output bodies and steering text from the browser. That exclusion is
    owned server-side by this normalizer; the frontend sanitizer stays as a
    belt, not the only owner.
    """

    from openai4s.server.workbench_state import delegation_event_projection

    projected = delegation_event_projection(
        {
            "type": "delegation_child_event",
            "event": "steering_delivered",
            "at": 9.0,
            "message_ids": ["m-1"],
            "boundary": 2,
            "child": {
                "child_id": "c-9",
                "name": "scout",
                "status": "running",
                "task_status": None,
                "output": {"secret": "not for the socket"},
                "error": None,
                "depth": 2,
                "parent_child_id": "c-1",
                "parent_frame_id": "f-root",
                "frame_id": "f-child",
                "created_at": 1.0,
                "started_at": 2.0,
                "finished_at": None,
                "progress": {
                    "turn_boundary": 2,
                    "max_turns": 6,
                    "last_progress_at": 3.0,
                },
                "steering": {
                    "queued": 1,
                    "delivered": 0,
                    "discarded": 0,
                    "messages": [{"message_id": "m-1", "status": "queued"}],
                },
                "overrides": {
                    "model": "deepseek-chat",
                    "steps": 4,
                    "permissions": ["read", "write"],
                    "capabilities": ["skills"],
                },
            },
        }
    )

    assert projected["type"] == "delegation_child_event"
    assert projected["event"] == "steering_delivered"
    assert projected["message_ids"] == ["m-1"] and projected["boundary"] == 2
    child = projected["child"]
    assert "output" not in child
    assert "messages" not in child["steering"]
    assert child["steering"] == {"queued": 1, "delivered": 0, "discarded": 0}
    assert child["overrides"] == {
        "model": "deepseek-chat",
        "steps": 4,
        "permission_count": 2,
        "capability_count": 1,
    }
    assert child["child_id"] == "c-9"
    assert child["frame_id"] == "f-child"
    assert child["depth"] == 2
    assert child["progress"]["max_turns"] == 6
    assert "artifact_evidence" not in child


def test_delegation_event_projection_forwards_bounded_artifact_evidence():
    """A child snapshot's artifact_evidence is copied, and output stays off the wire."""

    from openai4s.server.workbench_state import delegation_event_projection

    evidence = {
        "scope": "version_and_producer",
        "items": [
            {
                "filename": f"f{index:02d}.txt",
                "artifact_id": f"a-{index}",
                "version_id": f"v-{index}",
                "checksum": "ab" * 32,
                "size_bytes": index,
                "capture_kind": None,
                "producing_cell_id": None,
                "cell_status": None,
                "verdict": "verified_version_and_producer",
                "reasons": ["no_cell_receipt"],
            }
            for index in range(13)
        ],
        "total": 13,
        "truncated": False,
    }
    evidence["items"][0]["filename"] = "/Users/private/report.csv"
    projected = delegation_event_projection(
        {
            "type": "delegation_child_event",
            "event": "done",
            "at": 9.0,
            "child": {
                "child_id": "c-9",
                "status": "done",
                "output": {"secret": "not for the socket"},
                "artifact_evidence": evidence,
            },
        }
    )

    child = projected["child"]
    assert "output" not in child
    assert len(child["artifact_evidence"]["items"]) == 12
    assert child["artifact_evidence"]["items"][-1]["version_id"] == "v-11"
    assert child["artifact_evidence"]["truncated"] is True
    assert child["artifact_evidence"]["total"] == 13
    assert child["artifact_evidence"]["items"][0]["filename"] is None
    assert evidence["items"][0]["filename"] == "/Users/private/report.csv"
    assert len(evidence["items"]) == 13
    assert "v-12" not in {
        item["version_id"] for item in child["artifact_evidence"]["items"]
    }


def test_delegation_event_projection_tolerates_a_missing_child():
    from openai4s.server.workbench_state import delegation_event_projection

    projected = delegation_event_projection(
        {"type": "delegation_child_event", "event": "x", "at": 1.0}
    )
    assert projected["child"] == {}
