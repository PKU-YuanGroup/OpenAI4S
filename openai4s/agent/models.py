"""Provider-neutral values owned by the agent engine."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Mapping, TypeAlias

from openai4s.llm.usage import copy_usage

from .actions import Action, NativeToolCall

Message: TypeAlias = dict[str, Any]

#: Reply key under which the runtime hands one provider call's telemetry to
#: the Action Ledger. It lands in ``ModelReply.extra``, which is never
#: replayed to a provider.
CALL_TELEMETRY_KEY = "call_telemetry"


@dataclass(frozen=True)
class KernelEnvSpec:
    """Interpreter/environment selection carried into Agent-owned kernels.

    Strings only, no kernel imports: this is the provider-neutral value the
    delegation tree threads through every nesting level so a delegated child's
    Python worker, background workers, and R channel inherit the parent
    session's selected environment instead of silently falling back to the
    daemon interpreter.
    """

    python: str | None = None
    env_root: str | None = None
    env_name: str | None = None
    r_env: str | None = None


def _tool_call(value: NativeToolCall | Mapping[str, Any]) -> NativeToolCall:
    if isinstance(value, NativeToolCall):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("tool_calls must contain mappings or NativeToolCall values")
    return NativeToolCall(**dict(value))


@dataclass(frozen=True)
class ModelReply:
    """One normalized model response, including replay-ready wire history."""

    content: str = ""
    reasoning: Any = None
    usage: dict[str, Any] = field(default_factory=dict)
    finish_reason: Any = None
    raw: Any = None
    tool_calls: tuple[NativeToolCall, ...] = ()
    assistant_message: Message = field(default_factory=dict)
    wire_state: dict[str, Any] = field(default_factory=dict)
    provider_finish_reason: Any = None
    extra: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Keep direct construction as replay-safe as ``from_mapping``."""
        if self.assistant_message:
            return
        message: Message = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            message["tool_calls"] = [asdict(call) for call in self.tool_calls]
        if self.wire_state:
            message["wire_state"] = dict(self.wire_state)
        object.__setattr__(self, "assistant_message", message)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ModelReply":
        """Accept the legacy five-key reply and the canonical native form."""
        if not isinstance(value, Mapping):
            raise TypeError("model reply must be a mapping")
        content_value = value.get("content")
        content = content_value if isinstance(content_value, str) else ""
        assistant_value = value.get("assistant_message")
        assistant_source = (
            dict(assistant_value) if isinstance(assistant_value, Mapping) else None
        )
        raw_calls = value.get("tool_calls")
        if raw_calls is None and assistant_source is not None:
            raw_calls = assistant_source.get("tool_calls")
        calls = tuple(_tool_call(call) for call in (raw_calls or ()))
        wire_value = value.get("wire_state")
        if not isinstance(wire_value, Mapping) and assistant_source is not None:
            wire_value = assistant_source.get("wire_state")
        wire_state = dict(wire_value) if isinstance(wire_value, Mapping) else {}
        if assistant_source is None:
            assistant_source = {"role": "assistant", "content": content}
            if calls:
                assistant_source["tool_calls"] = [asdict(call) for call in calls]
            if wire_state:
                assistant_source["wire_state"] = wire_state
        usage_value = value.get("usage")
        usage = copy_usage(usage_value)
        known = {
            "content",
            "reasoning",
            "usage",
            "finish_reason",
            "raw",
            "tool_calls",
            "assistant_message",
            "wire_state",
            "provider_finish_reason",
        }
        return cls(
            content=content,
            reasoning=value.get("reasoning"),
            usage=usage,
            finish_reason=value.get("finish_reason"),
            raw=value.get("raw"),
            tool_calls=calls,
            assistant_message=assistant_source,
            wire_state=wire_state,
            provider_finish_reason=value.get("provider_finish_reason"),
            extra={key: item for key, item in value.items() if key not in known},
        )


@dataclass
class RunState:
    messages: list[Message]
    max_turns: int = 32
    turn: int = 0
    last_reply: ModelReply | None = None
    last_action: Action | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExecutionOutcome:
    history_messages: tuple[Message, ...] = ()
    observation: Any = None
    completion: Any = None
    stop_reason: str | None = None


_INTERRUPTED_OUTCOME = "_openai4s_interrupted_outcome"


def attach_interrupted_outcome(
    error: BaseException, outcome: ExecutionOutcome
) -> BaseException:
    """Carry the outcome an interrupted action closed with on its interrupt.

    The interrupt itself (a Ctrl-C, a ``SystemExit``) still propagates: the
    Engine records the outcome so no declared call is left without a result,
    then lets it go on.
    """
    try:
        setattr(error, _INTERRUPTED_OUTCOME, outcome)
    except Exception:  # noqa: BLE001 - an exception type that refuses attributes
        pass
    return error


def interrupted_outcome(error: BaseException) -> ExecutionOutcome | None:
    """The outcome ``attach_interrupted_outcome`` put on ``error``, if any."""
    outcome = getattr(error, _INTERRUPTED_OUTCOME, None)
    return outcome if isinstance(outcome, ExecutionOutcome) else None


@dataclass(frozen=True)
class EngineStep:
    """Result of exactly one outer-loop decision/execution cycle.

    ``state`` is intentionally not copied: the engine owns the mutable
    :class:`RunState` supplied by the caller.  A rollout worker can therefore
    prepare an observation, sample externally, call ``step`` with that reply,
    and inspect the same state before the next decision.
    """

    turn: int
    observation: tuple[Message, ...]
    reply: ModelReply | None
    action: Action | None
    outcome: ExecutionOutcome | None
    completion: Any = None
    stop_reason: str | None = None

    @property
    def terminal(self) -> bool:
        return self.stop_reason is not None


@dataclass(frozen=True)
class EngineResult:
    history_messages: tuple[Message, ...]
    completion: Any
    stop_reason: str
    turns: int
    last_reply: ModelReply | None
    progress_reason: str | None = None

    @property
    def messages(self) -> tuple[Message, ...]:
        return self.history_messages
