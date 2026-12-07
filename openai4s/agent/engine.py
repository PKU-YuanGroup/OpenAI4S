"""The single provider-neutral outer agent loop."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from typing import Any, Callable, Iterable, Mapping, Sequence, cast

from .actions import (
    ANNOUNCED_CELL_WITHHOLD_AFTER,
    RUN_CELL_NAME,
    CodeCell,
    NativeToolCall,
    announced_cell_note,
    route_action,
    run_cell_tool_spec,
    tool_only_streak_note,
    unexecuted_cell_note,
    user_cell_note,
)
from .events import (
    ActionRouted,
    OutcomeProduced,
    ReplyReceived,
    RunFinished,
    RunStarted,
    TextDelta,
    TurnStarted,
)
from .models import (
    EngineResult,
    EngineStep,
    ExecutionOutcome,
    ModelReply,
    RunState,
    interrupted_outcome,
)
from .ports import (
    ActionExecutor,
    CancellationPort,
    CompletionPort,
    ContextPolicy,
    EventSink,
    IdentityReplyInterceptor,
    ModelPort,
    NeverCancelled,
    NoCompletion,
    NullEventSink,
    PassthroughContext,
    ReplyInterceptor,
)
from .progress_circuit import (
    NO_PROGRESS_STOP_REASON,
    ProgressCircuit,
    attach_convergence_note,
    attach_progress_circuit,
    circuit_from_state,
)
from .recovery import recovery_message


def _detach_tool_spec(spec: Any) -> Mapping[str, Any]:
    """Normalize a ToolSpec-like value without importing the tool catalog."""

    if isinstance(spec, Mapping):
        value = deepcopy(dict(spec))
    else:
        try:
            value = {
                "name": getattr(spec, "name"),
                "description": getattr(spec, "description"),
                "input_schema": getattr(spec, "input_schema"),
                "strict": getattr(spec, "strict", False),
            }
        except AttributeError as exc:
            raise TypeError(
                "tool schema must be a mapping or ToolSpec-like value"
            ) from exc
        value = deepcopy(value)
    if not isinstance(value.get("name"), str) or not value["name"].strip():
        raise TypeError("tool schema name must be a non-empty string")
    if not isinstance(value.get("description"), str):
        raise TypeError("tool schema description must be a string")
    if not isinstance(value.get("input_schema"), Mapping):
        raise TypeError("tool schema input_schema must be a mapping")
    value["input_schema"] = deepcopy(dict(value["input_schema"]))
    value["strict"] = bool(value.get("strict", False))
    return value


class AgentEngine:
    """Coordinate context, model, routing, execution, and terminal states."""

    def __init__(
        self,
        model: ModelPort,
        executor: ActionExecutor,
        *,
        context_policy: ContextPolicy | None = None,
        event_sink: EventSink | None = None,
        cancellation: CancellationPort | None = None,
        completion: CompletionPort | None = None,
        reply_interceptor: ReplyInterceptor | None = None,
        tool_schema_provider: Callable[[RunState], Sequence[Any]] | None = None,
        max_turns: int = 32,
    ) -> None:
        if max_turns < 0:
            raise ValueError("max_turns must be non-negative")
        self.model = model
        self.executor = executor
        self.context_policy = context_policy or PassthroughContext()
        self.event_sink = event_sink or NullEventSink()
        self.cancellation = cancellation or NeverCancelled()
        self.completion = completion or NoCompletion()
        self.reply_interceptor = reply_interceptor or IdentityReplyInterceptor()
        self.tool_schema_provider = tool_schema_provider
        self.max_turns = max_turns

    def run(
        self,
        messages_or_state: RunState | Iterable[Mapping[str, Any]],
        *,
        max_turns: int | None = None,
    ) -> EngineResult:
        state = self._state(messages_or_state, max_turns)
        self.event_sink.emit(RunStarted(state.max_turns, len(state.messages)))
        while state.turn < state.max_turns:
            step = self.step(state)
            if step.terminal:
                return self._finish(
                    state,
                    step.completion,
                    step.stop_reason or "cancelled",
                    progress_reason=(
                        self._circuit(state).trip_reason
                        if step.stop_reason == NO_PROGRESS_STOP_REASON
                        else None
                    ),
                )
        return self._finish(state, None, "max_turns")

    def prepare_decision(self, state: RunState) -> tuple[Mapping[str, Any], ...]:
        """Return the exact context that the next policy call will receive.

        The returned messages are detached dictionaries.  A trainer may
        tokenize or persist them without being able to mutate engine state.
        Passing the same tuple to :meth:`step` avoids preparing context twice.
        """

        prepared = tuple(
            deepcopy(dict(message)) for message in self.context_policy.prepare(state)
        )
        state.messages[:] = [deepcopy(dict(message)) for message in prepared]
        return prepared

    def prepare_tools(self, state: RunState) -> tuple[Mapping[str, Any], ...]:
        """Return detached provider-neutral tools for an external policy.

        Local runtimes may inject the same dynamic projection they give their
        built-in model.  Lightweight embeddings can instead expose a
        ``policy_tools(messages)`` method on their executor.  The returned
        declarations are copied so a sampler cannot mutate a live catalog.
        It is ``run_cell`` alone for a decision the Engine makes with every
        other tool withheld (see :meth:`_tools_withheld`), and the declarations
        plus ``run_cell`` while it is on standing offer (see
        :meth:`_run_cell_sticky`), so an external policy samples it as the
        built-in model does.
        """

        if self._tools_withheld(state):
            return (_detach_tool_spec(run_cell_tool_spec()),)
        provider = self.tool_schema_provider
        if provider is not None:
            raw = provider(state)
        else:
            fallback = getattr(self.executor, "policy_tools", None)
            if not callable(fallback):
                return ()
            raw = fallback(tuple(dict(message) for message in state.messages))
        tools = tuple(_detach_tool_spec(spec) for spec in (raw or ()))
        if tools and self._run_cell_sticky(state):
            # Beside a catalogue, never in place of none (Web plan mode), as
            # ``ChatModel`` adds it.
            return (*tools, _detach_tool_spec(run_cell_tool_spec()))
        return tools

    def step(
        self,
        state: RunState,
        sampled_reply: ModelReply | Mapping[str, Any] | None = None,
        *,
        observation: Iterable[Mapping[str, Any]] | None = None,
        tools: Iterable[Mapping[str, Any]] | None = None,
    ) -> EngineStep:
        """Execute one decision using the built-in or an external policy.

        When ``sampled_reply`` is supplied, no model call is made.  This is the
        white-box RL boundary: an external sampler can return token telemetry
        in ``ModelReply.extra`` and the existing execution/ledger path still
        handles routing, permissions, kernels and completion.
        """

        if state.turn >= state.max_turns:
            return EngineStep(
                state.turn,
                tuple(dict(m) for m in state.messages),
                None,
                None,
                None,
                stop_reason="max_turns",
            )
        if self.cancellation.cancelled():
            return EngineStep(
                state.turn,
                tuple(dict(m) for m in state.messages),
                None,
                None,
                None,
                stop_reason="cancelled",
            )
        completion = self.completion.completion()
        if completion is not None:
            return EngineStep(
                state.turn,
                tuple(dict(m) for m in state.messages),
                None,
                None,
                None,
                completion=completion,
                stop_reason="submitted",
            )
        circuit = self._circuit(state)
        if circuit.tripped:
            return EngineStep(
                state.turn,
                tuple(dict(m) for m in state.messages),
                None,
                None,
                None,
                stop_reason=NO_PROGRESS_STOP_REASON,
            )
        turn = state.turn
        self.event_sink.emit(TurnStarted(turn))
        prepared = tuple(
            dict(message)
            for message in (
                observation if observation is not None else self.prepare_decision(state)
            )
        )
        state.messages[:] = [dict(message) for message in prepared]
        decision_hook = getattr(self.event_sink, "propose", None)
        detailed_decision_hook = getattr(self.event_sink, "propose_with_tools", None)
        if callable(detailed_decision_hook):
            # Tools are projected only for a sink that records them; ordinary
            # runs would otherwise pay the projection on every turn.
            prepared_tools = (
                self.prepare_tools(state)
                if tools is None
                else tuple(_detach_tool_spec(tool) for tool in tools)
            )
            detailed_decision_hook(turn, prepared, prepared_tools)
        elif callable(decision_hook):
            decision_hook(turn, prepared)

        def on_delta(text: str) -> None:
            self.event_sink.emit(TextDelta(text, turn))

        # Decided once, before the call: the reply is routed against what
        # that call offered.
        run_cell_withheld = self._tools_withheld(state)
        run_cell_sticky = self._run_cell_sticky(state)
        run_cell_offered = run_cell_withheld or run_cell_sticky
        raw_reply = sampled_reply
        if raw_reply is None:
            # Each passed only when set, so a port written before the switch
            # keeps its two-argument call everywhere else.
            run_cell = (_detach_tool_spec(run_cell_tool_spec()),)
            if run_cell_withheld:
                raw_reply = self.model.complete(
                    state.messages, on_delta, only_tools=run_cell
                )
            elif run_cell_sticky:
                raw_reply = self.model.complete(
                    state.messages, on_delta, extra_tools=run_cell
                )
            else:
                raw_reply = self.model.complete(state.messages, on_delta)
        reply = self._reply(raw_reply)
        if reply.finish_reason == "cancelled":
            return EngineStep(turn, prepared, None, None, None, stop_reason="cancelled")
        intercepted = self.reply_interceptor.intercept(reply, state)
        if intercepted is not None:
            reply = self._reply(intercepted)
        state.last_reply = reply
        state.messages.append(dict(reply.assistant_message))
        self.event_sink.emit(ReplyReceived(reply, turn))
        action = route_action(
            reply.content, reply.tool_calls, run_cell_offered=run_cell_offered
        )
        state.last_action = action
        circuit.observe_routed_action(action, reply)
        circuit.observe_model_call(reply.usage)
        self.event_sink.emit(ActionRouted(action, turn))
        # Stable join key for nested execution telemetry. This is metadata for
        # the runtime boundary, not an additional policy action.
        decision_id = getattr(self.event_sink, "decision_id", None)
        if callable(decision_id):
            state.metadata["rl_decision_id"] = str(decision_id(turn))
            segment_id = getattr(self.event_sink, "segment_id", None)
            if callable(segment_id):
                state.metadata["rl_segment_id"] = segment_id(turn)
            owner_id = getattr(self.event_sink, "owner_id", None)
            if owner_id is not None:
                state.metadata["rl_owner_id"] = owner_id
        try:
            outcome = self.executor.execute(action, reply, state)
        except BaseException as exc:
            self._record_interrupted(exc, turn, state)
            raise
        if not isinstance(outcome, ExecutionOutcome):
            raise TypeError("executor must return ExecutionOutcome")
        # Observed before any note is attached: the circuit weighs the
        # tool's own answer, and its streak decides one of the notes.
        circuit.observe_execution(action, outcome)
        if isinstance(action, CodeCell) and action.tool_call is not None:
            outcome = self._answer_run_cell(outcome, action.tool_call)
        outcome = self._note_unexecuted_cell(
            outcome,
            (
                unexecuted_cell_note(reply.content, action)
                or announced_cell_note(
                    reply.content,
                    action,
                    circuit.announced_cell_streak,
                    run_cell_on_offer=self._run_cell_standing(state),
                )
                # A cell the user wrote and the reply answered with tools.
                or user_cell_note(action, state.messages)
            )
            # The circuit's first stage: what repeated, before it stops the
            # turn for it.
            + circuit.reminder_note()
            # The specific notes say the same thing with a reason attached,
            # so the streak's turn is spent on whichever of them applies.
            or tool_only_streak_note(action, circuit.tool_only_streak),
        )
        # G-135: the turn's soft budget, never a stop.
        outcome = attach_convergence_note(circuit, outcome)
        # Counted from the results as noted, which is what the ledger records,
        # so a rebuilt circuit counts the same replies.
        circuit.observe_announced_cell(action, outcome.history_messages)
        state.messages.extend(dict(message) for message in outcome.history_messages)
        state.turn += 1
        self.event_sink.emit(OutcomeProduced(outcome, turn))
        if self.cancellation.cancelled():
            return EngineStep(
                turn, prepared, reply, action, outcome, stop_reason="cancelled"
            )
        if outcome.stop_reason:
            return EngineStep(
                turn,
                prepared,
                reply,
                action,
                outcome,
                completion=outcome.completion,
                stop_reason=outcome.stop_reason,
            )
        completion = outcome.completion
        if completion is None:
            completion = self.completion.completion()
        if completion is not None:
            return EngineStep(
                turn,
                prepared,
                reply,
                action,
                outcome,
                completion=completion,
                stop_reason="submitted",
            )
        return EngineStep(turn, prepared, reply, action, outcome)

    def _state(
        self,
        value: RunState | Iterable[Mapping[str, Any]],
        max_turns: int | None,
    ) -> RunState:
        if isinstance(value, RunState):
            state = value
            if max_turns is not None:
                state.max_turns = max_turns
        else:
            limit = self.max_turns if max_turns is None else max_turns
            state = RunState([dict(message) for message in value], limit)
        if state.max_turns < 0:
            raise ValueError("max_turns must be non-negative")
        return state

    def _record_interrupted(
        self, error: BaseException, turn: int, state: RunState
    ) -> None:
        """Record the results an interrupted batch closed with, then let it go.

        A Ctrl-C mid-batch still stops the run; recording first keeps every
        declared call answered in the transcript and the ledger, so the next
        request never carries a call without its result.
        """
        outcome = interrupted_outcome(error)
        if outcome is None:
            return
        state.messages.extend(dict(message) for message in outcome.history_messages)
        try:
            self.event_sink.emit(OutcomeProduced(outcome, turn))
        except Exception:  # noqa: BLE001 - the interrupt, not this, propagates
            pass

    @staticmethod
    def _note_unexecuted_cell(outcome: ExecutionOutcome, note: str) -> ExecutionOutcome:
        """Put ``note`` on the last tool result the model is about to read.

        Routing is decided here, so this is the one place every executor's
        outcome passes through after a native action displaced a cell. The
        note rides inside a tool result because every wire carries that text,
        while a separate message between a tool batch and its results is a
        request Anthropic rejects. It is recorded like any other result, so a
        restored history reads the same words the live run did.
        """
        if not note:
            return outcome
        history = [dict(message) for message in outcome.history_messages]
        for message in reversed(history):
            content = message.get("content")
            if message.get("role") == "tool" and isinstance(content, str):
                message["content"] = content + note
                break
        else:
            return outcome
        observation = outcome.observation
        if isinstance(observation, str):
            observation += note
        return replace(
            outcome, history_messages=tuple(history), observation=observation
        )

    @staticmethod
    def _answer_run_cell(
        outcome: ExecutionOutcome, call: NativeToolCall
    ) -> ExecutionOutcome:
        """Give a ``run_cell`` cell's observation back as that call's result.

        Every executor answers a cell with a user message, which is right for
        a fenced cell. The reply that called ``run_cell`` carries a tool call
        id instead, and every wire needs the next request to answer that id
        with a tool result, so the observation is moved there. An outcome
        with no observation (a cancelled or plan-mode cell) still closes the
        call, saying the cell did not run.
        """
        history = [dict(message) for message in outcome.history_messages]
        texts = [
            str(message["content"])
            for message in history
            if message.get("role") == "user" and isinstance(message.get("content"), str)
        ]
        content = "\n\n".join(texts)
        if not content and isinstance(outcome.observation, str):
            content = outcome.observation
        result: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": call.id,
            "wire_id": call.wire_id,
            "name": RUN_CELL_NAME,
            "content": content
            or (
                f"[Tool error] {RUN_CELL_NAME}: the cell did not run "
                f"({outcome.stop_reason or 'no observation was recorded'})"
            ),
            "is_error": not content,
        }
        # G-98: the images the cell viewed (references, never bytes) answer
        # the call with its text; each wire places them beside the result.
        images = [
            image
            for message in history
            if message.get("role") == "user" and isinstance(message.get("images"), list)
            for image in message["images"]
        ]
        if images:
            result["images"] = images
        rest = [message for message in history if message.get("role") != "user"]
        return replace(outcome, history_messages=(result, *rest))

    @staticmethod
    def _reply(value: ModelReply | Mapping[str, Any]) -> ModelReply:
        return (
            value if isinstance(value, ModelReply) else ModelReply.from_mapping(value)
        )

    def _tools_withheld(self, state: RunState) -> bool:
        """Whether the next model call offers ``run_cell`` and nothing else.

        True right after the announced-cell note went out on
        ``ANNOUNCED_CELL_WITHHOLD_AFTER`` replies in a row (see
        ``RUN_CELL_OFFERED_NOTE``). The reply to that call resets or moves the
        count past the threshold, so the other tools come back on the call
        after it, and ``run_cell`` goes away again unless it is on standing
        offer (see :meth:`_run_cell_sticky`).
        """
        streak = self._circuit(state).announced_cell_streak
        return bool(streak == ANNOUNCED_CELL_WITHHOLD_AFTER)

    def _run_cell_sticky(self, state: RunState) -> bool:
        """Whether the next model call offers ``run_cell`` beside the tools.

        A withheld call still offers ``run_cell`` alone.
        """
        if self._tools_withheld(state):
            return False
        return self._run_cell_standing(state)

    def _run_cell_standing(self, state: RunState) -> bool:
        """Whether ``run_cell`` is on offer on every call of this session.

        True once the session has sent a cell through ``run_cell``: a model
        that needed it once learned to send filler tools until the withheld
        call came round, so it keeps it. The circuit's ``run_cell_used`` is
        restored from the whole branch, so this survives a restart, a resumed
        run and compaction.

        True from the first call for a model known to need it
        (``ProviderCapabilities.cell_tool``). Step 5 Preview never earned the
        withheld call: it announced a cell on some replies and sent filler
        tools with no text on the ones between, for 32 turns of a two-line
        computation.
        """
        return (
            bool(self._circuit(state).run_cell_used)
            or getattr(self.model, "offers_run_cell", False) is True
        )

    def _circuit(self, state: RunState) -> ProgressCircuit:
        existing = circuit_from_state(state)
        if existing is not None:
            return existing
        binder = getattr(self.executor, "bind_progress_circuit", None)
        if callable(binder):
            cast(Callable[[RunState], None], binder)(state)
            existing = circuit_from_state(state)
            if existing is not None:
                return existing
        circuit = ProgressCircuit()
        attach_progress_circuit(state, circuit)
        return circuit

    def _finish(
        self,
        state: RunState,
        completion: Any,
        stop_reason: str,
        *,
        progress_reason: str | None = None,
    ) -> EngineResult:
        if stop_reason != NO_PROGRESS_STOP_REASON:
            progress_reason = None
            completion_value = completion
        else:
            completion_value = None
            note = recovery_message(
                stop_reason,
                progress_reason=progress_reason,
                tool_names=(
                    (call.name for call in state.last_reply.tool_calls)
                    if state.last_reply is not None
                    else ()
                ),
            )
            if note is not None and (not state.messages or state.messages[-1] != note):
                state.messages.append(note)
        result = EngineResult(
            tuple(dict(message) for message in state.messages),
            completion_value,
            stop_reason,
            state.turn,
            state.last_reply,
            progress_reason=progress_reason,
        )
        self.event_sink.emit(RunFinished(result))
        return result
