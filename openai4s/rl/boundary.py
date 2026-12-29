"""Stable, nonterminal decision boundaries for local rollout environments."""

from __future__ import annotations

import json
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Protocol

from openai4s.agent.progress_circuit import (
    METADATA_KEY,
    ProgressCircuit,
    circuit_from_state,
)

from .budget import task_budget
from .models import Trajectory
from .requests import canonical_json, decode_trajectory

if TYPE_CHECKING:
    from .rollout import RolloutSession


class EnvironmentStateProvider(Protocol):
    """Task-owned JSON state. Validation must explicitly return {"valid": True}."""

    def capture_state(self) -> dict[str, Any]: ...

    def restore_state(self, state: dict[str, Any]) -> None: ...

    def validate_state(self, state: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class BoundaryCheckpoint:
    """Immutable JSON plus a reference to a retained WorkspaceCAS tree.

    The CAS location is supplied by the environment, never by a checkpoint.
    Each reader gets fresh containers, including nested messages and tool inputs.
    """

    _json: str = field(repr=False)

    def __post_init__(self) -> None:
        data = self.to_dict()
        prefix = decode_trajectory(data["prefix"])
        if (
            prefix.episode.status != "running"
            or not prefix.decisions
            or not isinstance(data["circuit"], dict)
            or ProgressCircuit(**data["circuit"]).tripped
            or not isinstance(data["last_reply"], dict)
            or any(
                not isinstance(data[k], list)
                or not all(isinstance(item, dict) for item in data[k])
                for k in ("messages", "tools")
            )
            or data["turn"] != len(prefix.decisions)
            or data["turn"] >= data["max_turns"]
            or any(segment.status == "open" for segment in prefix.segments)
        ):
            raise ValueError("expected a stable nonterminal decision boundary")
        budget = task_budget(prefix, data["max_turns"])
        if data["remaining_budget"] != {k: budget.remaining(k) for k in budget.limits}:
            raise ValueError("inconsistent remaining budget")
        if data["mode"] not in {"explicit_state", "workspace", "kernel_replay"}:
            raise ValueError("unknown boundary mode")
        if (data["mode"] == "kernel_replay") != isinstance(data.get("kernel"), dict):
            raise ValueError("inconsistent kernel state")
        if (data["mode"] == "explicit_state") != isinstance(data["environment"], dict):
            raise ValueError("inconsistent environment state")

    @property
    def boundary_id(self) -> str:
        return str(self.to_dict()["boundary_id"])

    @property
    def prefix(self) -> Trajectory:
        return decode_trajectory(self.to_dict()["prefix"])

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = json.loads(self._json)
        return data

    def _check_suffix(self, suffix: Trajectory) -> None:
        parent = self.prefix
        episode = suffix.episode
        if (
            episode.parent_episode_id != parent.episode.episode_id
            or episode.metadata.get("boundary_id") != self.boundary_id
            or episode.metadata.get("parent_decision_id")
            != parent.decisions[-1].decision_id
            or "shared_decisions" in episode.metadata
        ):
            raise ValueError("suffix does not belong to this boundary")

    def export_suffix(self, suffix: Trajectory) -> str:
        """Compact export. Do not repeat the boundary prompt in each observation."""
        self._check_suffix(suffix)
        frozen = self.to_dict()
        records = suffix.to_dict()
        for observation in records["observations"]:
            messages = observation["messages"]
            shared = 0
            for old, new in zip(frozen["messages"], messages):
                if canonical_json(old) != canonical_json(new):
                    break
                shared += 1
            observation["shared_messages"] = shared
            observation["messages"] = messages[shared:]
            if canonical_json(observation.get("tools", [])) == canonical_json(
                frozen["tools"]
            ):
                observation.pop("tools", None)
                observation["shared_tools"] = True
        return canonical_json({"suffix": records})

    def load_suffix(self, payload: str | bytes) -> Trajectory:
        """Rehydrate a native suffix, verifying the exact sampled prompts."""
        from .agent_sink import _prompt_hash

        frozen = self.to_dict()
        records = json.loads(payload)["suffix"]
        for observation in records["observations"]:
            count = observation.pop("shared_messages")
            if type(count) is not int or not 0 <= count <= len(frozen["messages"]):
                raise ValueError("invalid shared message count")
            observation["messages"] = (
                frozen["messages"][:count] + observation["messages"]
            )
            if observation.pop("shared_tools", False):
                observation["tools"] = frozen["tools"]
        suffix = decode_trajectory(records)
        self._check_suffix(suffix)
        prompts = {
            o.observation_id: _prompt_hash(o.messages, o.tools)
            for o in suffix.observations
        }
        if any(
            prompts.get(d.observation_id) != d.prompt_hash for d in suffix.decisions
        ):
            raise ValueError("suffix prompt does not match decision")
        return suffix

    def materialize(
        self,
        suffix: Trajectory,
        *,
        ancestors: Mapping[str, BoundaryCheckpoint] | None = None,
    ) -> Trajectory:
        """Read-only full view; retain source IDs, rebase turns and event sequence."""
        self._check_suffix(suffix)
        prefix = self.prefix
        previous = prefix.episode.metadata.get("boundary_id")
        if previous is not None:
            if ancestors is None or previous not in ancestors:
                raise ValueError("missing ancestor boundary")
            prefix = ancestors[previous].materialize(prefix, ancestors=ancestors)
        history = prefix.to_dict()
        view = suffix.to_dict()
        episode = view["episode"]
        shared = len(prefix.decisions)
        episode["metadata"]["shared_decisions"] = shared
        for decision in view["decisions"]:
            decision["turn"] += shared
        for event in view["execution_events"]:
            if event["kind"] == "episode.finished":
                event["payload"]["turns"] += shared
        for key in (
            "observations",
            "decisions",
            "segments",
            "execution_events",
            "rewards",
            "costs",
        ):
            for record in history[key]:
                record["episode_id"] = episode["episode_id"]
            view[key] = history[key] + view[key]
        for sequence, event in enumerate(view["execution_events"], start=1):
            event["sequence"] = sequence
        return decode_trajectory(view)

    def save(self, path: str | Path) -> None:
        from openai4s.storage.snapshots import WorkspaceCAS

        WorkspaceCAS._atomic_write(Path(path), self._json.encode("utf-8"), mode=0o600)

    @classmethod
    def load(cls, path: str | Path) -> BoundaryCheckpoint:
        return cls(canonical_json(json.loads(Path(path).read_bytes())))


def capture(session: RolloutSession, name: str | None) -> BoundaryCheckpoint:
    state = session._state()
    owner = session._environment
    if owner is None or owner._active is None or owner._active[0] is not session:
        raise RuntimeError("capture requires an active RolloutEnvironment session")
    if (
        not session._at_boundary
        or session.finished
        or state.turn >= state.max_turns
        or session.engine.cancellation.cancelled()
        or session.engine.completion.completion() is not None
        or session.recorder.open_segments()
    ):
        raise RuntimeError("capture requires a stable nonterminal decision boundary")
    # Prepare exactly once: context compaction may change RunState.messages.
    observation = session.observe()
    circuit = circuit_from_state(state)
    if circuit is None or circuit.tripped:
        raise RuntimeError("no next policy decision")
    metadata = {
        key: value
        for key, value in state.metadata.items()
        if key
        not in {
            METADATA_KEY,
            "rl_episode_id",
            "rl_reset",
            "rl_decision_id",
            "rl_segment_id",
            "rl_owner_id",
        }
    }
    provider = session.state_provider
    explicit = provider.capture_state() if provider is not None else None
    if provider is not None and not isinstance(explicit, dict):
        raise TypeError("capture_state must return a JSON object")
    workspace = owner._active[1].workspace
    if workspace.is_symlink():
        raise ValueError("cannot checkpoint a symlink workspace")
    mode = "explicit_state" if provider is not None else "workspace"
    kernel = None
    if session.kernel_replay is not None:
        kernel = session.kernel_replay.capture(workspace)
        mode = "kernel_replay"
    prefix = session.recorder.snapshot()
    budget = task_budget(prefix, state.max_turns)
    tree = owner._boundary_cas().capture(workspace)
    return BoundaryCheckpoint(
        canonical_json(
            {
                "boundary_id": "boundary-" + uuid.uuid4().hex,
                "name": name,
                "mode": mode,
                "kernel": kernel,
                "tree_id": tree["tree_id"],
                "environment": explicit,
                "turn": state.turn,
                "max_turns": state.max_turns,
                "messages": observation,
                "tools": session.current_tools,
                "metadata": metadata,
                "circuit": asdict(circuit),
                "last_reply": (
                    asdict(state.last_reply) if state.last_reply is not None else None
                ),
                "prefix": prefix.to_dict(),
                "remaining_budget": {k: budget.remaining(k) for k in budget.limits},
            }
        )
    )
