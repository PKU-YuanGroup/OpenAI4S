"""Resume a frozen decision in a new, independently owned rollout."""

from __future__ import annotations

import time
import uuid
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, Mapping

from openai4s.agent.actions import (
    CodeCell,
    FinalizeAction,
    NativeToolBatch,
    NativeToolCall,
    route_action,
)
from openai4s.agent.models import ModelReply
from openai4s.agent.progress_circuit import ProgressCircuit, attach_progress_circuit

from .boundary import BoundaryCheckpoint
from .budget import BudgetExceeded, BudgetState
from .requests import canonical_json, decode_trajectory

if TYPE_CHECKING:
    from .environment import RolloutEnvironment
    from .rollout import RolloutSession


@dataclass
class RestoreReport:
    mode: str
    status: Literal["complete", "partial", "unsupported", "failed"] = "failed"
    observation_restored: bool = False
    workspace_restored: bool = False
    kernel_restored: bool | None = None
    environment_restored: bool | None = None
    budget_restored: bool = False
    rng_isolated: bool = False
    restore_seconds: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class BoundaryRestoreError(RuntimeError):
    """A strict restore never hands a partially initialized runtime to the caller."""

    def __init__(self, report: RestoreReport, message: str):
        super().__init__(message)
        self.report = report


def restore_session(
    session: RolloutSession, data: dict[str, Any], report: RestoreReport
) -> None:
    state = session._state()
    provider = session.state_provider
    binding = session.kernel_replay
    if data["mode"] == "kernel_replay":
        if binding is None or session.workspace is None:
            report.kernel_restored = False
            report.status = "unsupported"
            raise BoundaryRestoreError(report, "no kernel replay binding")
        if not data["kernel"]["recipe"]["steps"] and any(
            d["action"]["type"] == "code_cell" for d in data["prefix"]["decisions"]
        ):
            report.kernel_restored = False
            report.status = "partial"
            raise BoundaryRestoreError(report, "missing replay history for prior cells")
        binding.restore(
            data["kernel"], session.workspace, session.recorder.episode, report
        )
    elif data["mode"] == "workspace" and (
        binding is not None
        or any(d["action"]["type"] == "code_cell" for d in data["prefix"]["decisions"])
    ):
        report.kernel_restored = False
        report.status = "partial"
        raise BoundaryRestoreError(report, "workspace does not recover kernel state")
    if data["mode"] == "explicit_state":
        report.environment_restored = False
        if provider is None:
            report.status = "unsupported"
            raise BoundaryRestoreError(report, "missing environment state provider")
        expected = data["environment"]
        provider.restore_state(deepcopy(expected))
        if provider.validate_state(deepcopy(expected)).get(
            "valid"
        ) is not True or canonical_json(provider.capture_state()) != canonical_json(
            expected
        ):
            report.status = "partial"
            raise BoundaryRestoreError(report, "environment validation failed")
        report.environment_restored = True
    elif provider is not None:
        report.status = "partial"
        report.environment_restored = False
        raise BoundaryRestoreError(
            report, "checkpoint lacks required environment state"
        )
    if (
        session.engine.cancellation.cancelled()
        or session.engine.completion.completion() is not None
    ):
        report.status = "partial"
        raise BoundaryRestoreError(report, "child has no next policy decision")
    state.metadata.update(data["metadata"])
    circuit = ProgressCircuit(**data["circuit"])
    circuit.cycle_actions = tuple((a, b, c) for a, b, c in circuit.cycle_actions)
    circuit.target_calls = {
        k: (n, digest) for k, (n, digest) in circuit.target_calls.items()
    }
    if circuit.reminder is not None:
        a, b, count, target = circuit.reminder
        circuit.reminder = (a, b, count, target)
    attach_progress_circuit(state, circuit)
    last = data["last_reply"]
    last["tool_calls"] = tuple(NativeToolCall(**call) for call in last["tool_calls"])
    state.last_reply = ModelReply(**last)
    # Restore the routed action, not a new interpretation of the reply. A
    # model can offer run_cell even when the projected tool list is empty.
    action = data["prefix"]["decisions"][-1]["action"]
    if action["type"] == "code_cell":
        calls = state.last_reply.tool_calls
        state.last_action = CodeCell(
            action["language"], action["code"], calls[0] if calls else None
        )
    elif action["type"] == "native_tool_batch":
        state.last_action = NativeToolBatch(
            tuple(NativeToolCall(**c) for c in action["calls"])
        )
    elif action["type"] == "finalize":
        state.last_action = FinalizeAction(NativeToolCall(**action["call"]))
    elif action["type"] != "none":
        raise ValueError("unknown boundary action")
    # The captured messages have *already* passed through the context policy.
    # Re-prepare only declarations, after restoring task and circuit state.
    tools_now = tuple(session.engine.prepare_tools(state))
    if canonical_json(tools_now) != canonical_json(data["tools"]):
        report.status = "partial"
        raise BoundaryRestoreError(report, "restored tools differ from boundary")
    session._pending_observation = tuple(deepcopy(state.messages))
    session._pending_observation_turn = state.turn
    session._pending_tools = tools_now
    report.observation_restored = True
    report.budget_restored = True
    report.rng_isolated = True


def fork(
    environment: RolloutEnvironment,
    boundary: BoundaryCheckpoint,
    *,
    seed: int,
    branch_index: int,
    sampling_config: Mapping[str, Any] | None,
) -> RolloutSession:
    from .environment import RolloutEnvironment

    if type(seed) is not int or type(branch_index) is not int or branch_index < 0:
        raise ValueError("expected an integer seed and nonnegative branch index")
    started = time.monotonic()
    data = boundary.to_dict()
    report = RestoreReport(data["mode"])
    prefix = decode_trajectory(data["prefix"])
    parent = prefix.episode
    last = prefix.decisions[-1]
    reset = parent.metadata["reset"]
    branch_id = "branch-" + uuid.uuid4().hex
    budget = data["remaining_budget"]
    turns = int(budget["turns"])
    episode = replace(
        parent,
        episode_id=branch_id,
        session_id=branch_id,
        policy_name=last.policy_name,
        policy_version=last.policy_version,
        created_at=time.time_ns() // 1_000_000,
        parent_episode_id=parent.episode_id,
        metadata={
            **parent.metadata,
            "branch_id": branch_id,
            "branch_seed": seed,
            "branch_index": branch_index,
            "root_episode_id": parent.metadata.get(
                "root_episode_id", parent.episode_id
            ),
            "boundary_id": data["boundary_id"],
            "boundary_turn": data["turn"],
            "parent_decision_id": last.decision_id,
            "restore_mode": report.mode,
            "remaining_turns": turns,
            "sampling_config": dict(
                last.sampling_config if sampling_config is None else sampling_config
            ),
        },
    )
    child = RolloutEnvironment(
        environment.engine_factory,
        repository=environment.repository,
        workspace_root=environment.workspace_root,
        enforce_task_budget=True,
        state_provider=environment.state_provider,
        kernel_replay=environment.kernel_replay,
        close_engine=environment.close_engine,
        interrupt_engine=environment.interrupt_engine,
    )
    child._sessions = environment._sessions
    child._branch_indices = environment._branch_indices
    try:
        if any(value == 0 for value in budget.values()):
            raise BoundaryRestoreError(report, "task budget exhausted")
        session = child.reset(
            episode,
            data["messages"],
            max_turns=turns,
            budget=budget,
            initial_artifacts=reset["initial_artifacts"],
            config=reset["config"],
            _continuation=(data, report),
        )
        report.status = "complete"
        session.restore_report = report
        return session
    except BoundaryRestoreError:
        raise
    except Exception as exc:
        raise BoundaryRestoreError(report, f"boundary restore failed: {exc}") from exc
    finally:
        report.restore_seconds = time.monotonic() - started


def check_reply_budget(
    budget: BudgetState, reply: ModelReply | Mapping[str, object]
) -> None:
    """Reject known over-budget actions before dispatch, without charging a ledger."""
    from openai4s.llm.usage import measured_usage

    model = reply if isinstance(reply, ModelReply) else ModelReply.from_mapping(reply)
    for name, limit in budget.limits.items():
        if limit is None:
            continue
        field = name.removeprefix("max_")
        if field == "tool_calls":
            required = len(model.tool_calls) or int(
                route_action(model.content) is not None
            )
        elif field == "tokens":
            usage = measured_usage(model.usage)
            if not {"input_tokens", "output_tokens"} <= usage.keys():
                raise ValueError("token budget requires measured policy usage")
            required = usage["input_tokens"] + usage["output_tokens"]
        else:
            continue
        remaining = budget.remaining(name)
        if remaining is not None and required > remaining:
            raise BudgetExceeded({name: required - remaining})
