"""Dependency ports for the pure agent engine."""

from __future__ import annotations

from typing import Any, Callable, Mapping, Protocol, Sequence

from .actions import Action
from .events import AgentEvent
from .models import ExecutionOutcome, ModelReply, RunState


class ModelPort(Protocol):
    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        on_delta: Callable[[str], None],
        *,
        only_tools: Sequence[Mapping[str, Any]] | None = None,
        extra_tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> ModelReply | Mapping[str, Any]:
        """One model call.

        ``only_tools``: offer exactly these declarations on this call instead
        of the port's own catalogue (the Engine's ``run_cell`` fallback).
        ``extra_tools``: offer these beside the port's own catalogue, and
        nothing when that catalogue is empty (``run_cell`` once the session
        has used it, and from the first call when the port has a true
        ``offers_run_cell``). The Engine passes each only when it is set.
        """
        ...


class ContextPolicy(Protocol):
    def prepare(self, state: RunState) -> Sequence[Mapping[str, Any]]: ...


class ActionExecutor(Protocol):
    def execute(
        self, action: Action | None, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome: ...


class EventSink(Protocol):
    def emit(self, event: AgentEvent) -> None: ...


class CancellationPort(Protocol):
    def cancelled(self) -> bool: ...


class CompletionPort(Protocol):
    def completion(self) -> Any: ...


class ReplyInterceptor(Protocol):
    def intercept(
        self, reply: ModelReply, state: RunState
    ) -> ModelReply | Mapping[str, Any] | None: ...


class PassthroughContext:
    def prepare(self, state: RunState) -> Sequence[Mapping[str, Any]]:
        return state.messages


class NullEventSink:
    def emit(self, event: AgentEvent) -> None:
        del event


class NeverCancelled:
    def cancelled(self) -> bool:
        return False


class NoCompletion:
    def completion(self) -> None:
        return None


class IdentityReplyInterceptor:
    def intercept(self, reply: ModelReply, state: RunState) -> ModelReply:
        del state
        return reply
