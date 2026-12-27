"""Local runtime adapters for the provider-neutral :mod:`agent.engine`.

The engine owns the turn state machine.  This module connects it to the
blocking LLM client, context compaction, persistent kernels, and the existing
dispatcher-backed control tools without importing those concrete services.
"""

from __future__ import annotations

import hashlib
import json
import logging
import queue
import re
import sys
import threading
import time
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from openai4s.execution.attempts import (
    attempt_state_for_exception,
    attempt_state_for_result,
)
from openai4s.host.run_evidence import RUN_EVIDENCE, RunEvidence
from openai4s.llm.client import request_capabilities
from openai4s.llm.images import drop_old_images
from openai4s.llm.images import materialize as materialize_viewed_images
from openai4s.llm.images import take_viewed_images
from openai4s.llm.models import LLMDeadlineExceeded
from openai4s.llm.transport import CallState, bind_call_context
from openai4s.observability import carry_context
from openai4s.storage.governance import QuotaExceeded
from openai4s.tools import (
    MAX_TOOL_CALLS_PER_TURN,
    execute_tool_call,
    get_tool,
    parse_tool_calls,
    run_tool_calls,
    tool_validation_error,
)

from .actions import (
    INCOMPLETE_CELL_NUDGE,
    MULTI_CELL_NOTE,
    NO_CODE_NUDGE,
    NO_NATIVE_COMPLETION_NUDGE,
    Action,
    CodeCell,
    FinalizeAction,
    NativeToolBatch,
    count_code_blocks,
    has_incomplete_code_block,
)
from .compaction import (
    DEFAULT_LARGE_OUTPUT_CHARS,
    CompactionArchiveMetadata,
    CompactionCancelled,
    ContextEstimate,
    compact,
    estimate_context,
    externalize_large_outputs,
    safe_keep_recent,
)
from .control import (
    call_reaches_dispatcher,
    execute_native_batch,
    tool_parallel_policy,
)
from .events import (
    ActionRouted,
    AgentEvent,
    OutcomeProduced,
    ReplyReceived,
    RunFinished,
    TurnStarted,
)
from .finalize import (
    execute_finalize_action,
    execution_evidence,
    note_execution_evidence,
)
from .models import CALL_TELEMETRY_KEY, ExecutionOutcome, ModelReply, RunState
from .stream_buffer import TextBuffer

LogFn = Callable[..., None]

_LOG = logging.getLogger(__name__)


class _DetachedCallBudget:
    """Bound provider calls that outlive the turn which cancelled them.

    Only *detached* calls are counted. A semaphore held for the whole life of
    every cancellable request would have bounded healthy concurrency instead:
    every delegated child is built with a ``cancellation`` (see
    ``delegation._ChildCancellation``), the fan-out cap of 48 is per node, and
    the session cap is 1000 -- so an ordinary nested fan-out routinely holds
    more than 128 live calls and would have started refusing requests that
    nobody ever cancelled.

    ``scope`` (a session's root frame) is bounded far more tightly than the
    process. Releasing the turn on Stop is what makes a second one admissible
    while the first request is still billing, and the team quota gate is
    check-then-call: it reads stored ``llm_*`` counters and reserves nothing
    for a call in flight. Stop-and-resend therefore passes a stale ledger every
    time, and the overrun is whatever this budget allows to stack. The
    process-wide 128 is a resource ceiling; the per-scope limit is the one that
    decides how far a single session can outrun its own accounting. It does not
    make the gate reservation-based -- the in-flight window is still there --
    it bounds it to a few calls instead of a hundred.
    """

    def __init__(self, limit: int, *, per_scope_limit: int) -> None:
        self._limit = limit
        self._per_scope_limit = per_scope_limit
        self._lock = threading.Lock()
        self._outstanding = 0
        self._by_scope: dict[str, int] = {}

    def outstanding(self, scope: str | None = None) -> int:
        with self._lock:
            if scope is None:
                return self._outstanding
            return self._by_scope.get(scope, 0)

    def admit(self, scope: str | None = None) -> None:
        """Refuse a new request while too many cancelled ones are closing."""

        with self._lock:
            if self._outstanding >= self._limit:
                raise RuntimeError(
                    "too many cancelled model requests are still closing; "
                    "wait for one to time out before retrying"
                )
            if (
                scope is not None
                and self._by_scope.get(scope, 0) >= self._per_scope_limit
            ):
                raise RuntimeError(
                    "this session already has cancelled model requests still "
                    "billing; wait for one to close before sending again"
                )

    def track(self, scope: str | None = None) -> "_DetachedCall":
        return _DetachedCall(self, scope)

    def _enter(self, scope: str | None) -> None:
        self._outstanding += 1
        if scope is not None:
            self._by_scope[scope] = self._by_scope.get(scope, 0) + 1

    def _exit(self, scope: str | None) -> None:
        self._outstanding = max(0, self._outstanding - 1)
        if scope is not None:
            remaining = self._by_scope.get(scope, 0) - 1
            if remaining > 0:
                self._by_scope[scope] = remaining
            else:
                self._by_scope.pop(scope, None)


class _DetachedCall:
    """One provider call's handle: at most one counted detachment, always settled.

    ``detach`` (owner thread) and ``settle`` (provider thread) race, so the
    budget counter is mutated under this handle's lock rather than the
    budget's own -- a detach that lost the race must not add a slot the
    settle already decided not to remove.
    """

    def __init__(self, budget: _DetachedCallBudget, scope: str | None) -> None:
        self._budget = budget
        self._scope = scope
        self._lock = threading.Lock()
        self._counted = False
        self._settled = False

    def detach(self) -> None:
        with self._lock:
            if self._counted or self._settled:
                return
            self._counted = True
            with self._budget._lock:
                self._budget._enter(self._scope)

    def settle(self) -> None:
        with self._lock:
            if self._settled:
                return
            self._settled = True
            if self._counted:
                with self._budget._lock:
                    self._budget._exit(self._scope)


# A cancelled non-streaming urllib call may remain blocked until its response
# or socket timeout (a streaming one ends at its next event: the transport
# polls ``should_cancel`` per event and closes the response). Bound those
# detached calls so repeated Stop presses cannot grow threads/sockets without
# limit; live requests are never charged against this budget.
# 128 process-wide is the resource ceiling. Four per session is the accounting
# one: it leaves the ordinary Stop-then-retype flow untouched while keeping a
# Stop-spam from stacking a hundred billed requests against a ledger that has
# not been charged for any of them yet. Only the session's own turn is keyed
# on a scope; delegated children pass ``call_scope=None`` (see
# ``loop.Agent._provider_call_scope``) so that stopping a fan-out cannot
# refuse the parent's next call.
_PROVIDER_CALL_BUDGET = _DetachedCallBudget(128, per_scope_limit=4)


class _LateAccounting:
    """Run a cancelled call's accounting off the detached provider thread.

    A reply that lands after Stop has no owning turn left to run its metering
    on, and the provider thread is the wrong substitute: there is one per
    abandoned call, they wake whenever their sockets happen to time out, and
    the sink they invoke reaches ``Store`` and the action ledger -- which the
    rest of this file treats as single-threaded state machines. Draining every
    late reply through one daemon worker keeps that sink on a single known
    thread, in arrival order, however many calls were abandoned.

    The worker is started on first use and never exits: it spends its life
    blocked in ``get()``, and being a daemon it cannot hold the process open.
    """

    def __init__(self) -> None:
        self._start_lock = threading.Lock()
        self._worker: threading.Thread | None = None
        self._pending: queue.Queue[
            tuple[Callable[[Mapping[str, Any]], None], Mapping[str, Any]]
        ] = queue.Queue()

    def submit(
        self,
        sink: Callable[[Mapping[str, Any]], None],
        reply: Mapping[str, Any],
    ) -> None:
        with self._start_lock:
            if self._worker is None or not self._worker.is_alive():
                self._worker = threading.Thread(
                    target=self._drain,
                    name="openai4s-late-accounting",
                    daemon=True,
                )
                self._worker.start()
        # The worker is daemon-lifetime and deliberately carries no context of
        # its own; each item carries the context of the turn that abandoned
        # the call, so the one log line a failed metering can leave is stamped
        # with that turn's request id instead of an empty one.
        self._pending.put((carry_context(sink), reply))

    def _drain(self) -> None:
        while True:
            sink, reply = self._pending.get()
            try:
                sink(reply)
            except BaseException:  # noqa: BLE001 - accounting is fail-soft
                # Nothing may end this thread: a sink that raises outside
                # ``Exception`` (a CancelledError from an async-flavoured
                # sink, an injected fault) would otherwise kill the only
                # drain and leave every later late reply queued forever.
                _LOG.exception("failed to account for an abandoned model reply")


_LATE_ACCOUNTING = _LateAccounting()


def _null_log(*args: object) -> None:
    del args


def _allow_cell(_action: CodeCell) -> None:
    return None


class _CancelProbe:
    """The ``should_cancel`` the transport polls, plus the mid-stream policy.

    ``abort_stream`` tells ``transport._consume`` whether Stop may end a live
    stream at its next event (True: the default, frees the socket and the
    provider's generation within one chunk) or must let it run to the end
    with the deltas discarded (False: a metered session, whose team quota
    ledger is charged from the terminal usage event that an aborted stream
    never delivers). Handed over as an attribute rather than a second kwarg
    because ``chat()`` and every provider adapter forward ``should_cancel``
    untouched to ``post_sse``.
    """

    __slots__ = ("_probe", "abort_stream", "call_state")

    def __init__(
        self,
        probe: Callable[[], bool],
        *,
        abort_stream: bool,
        call_state: CallState | None = None,
    ) -> None:
        self._probe = probe
        self.abort_stream = abort_stream
        self.call_state = call_state

    def __call__(self) -> bool:
        return self._probe()


class _CallProbe:
    """What one provider call looked like from outside: time and counters.

    Written from two threads -- deltas arrive on the provider thread, the
    rest on the owning one -- but every field has a single writer, and a
    torn read would only misplace a millisecond in a diagnostic record.
    Content-free by construction: no text, no argument, no URL.
    """

    __slots__ = (
        "stream",
        "started",
        "started_at",
        "deltas",
        "first_delta",
        "last_delta",
        "call_state",
    )

    def __init__(self, *, stream: bool) -> None:
        self.stream = bool(stream)
        self.started = time.monotonic()
        self.started_at = int(time.time() * 1000)
        self.deltas = 0
        self.first_delta: float | None = None
        self.last_delta: float | None = None
        self.call_state: CallState | None = None

    def delta(self) -> None:
        now = time.monotonic()
        if self.first_delta is None:
            self.first_delta = now
        self.last_delta = now
        self.deltas += 1

    def record(
        self,
        outcome: str,
        *,
        reply: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        def since(value: float | None) -> int | None:
            return None if value is None else int((value - self.started) * 1000)

        record: dict[str, Any] = {
            "outcome": outcome,
            "started_at": self.started_at,
            "duration_ms": since(time.monotonic()),
            "stream": self.stream,
            "deltas": self.deltas,
            "first_delta_ms": since(self.first_delta),
            "last_delta_ms": since(self.last_delta),
        }
        state = self.call_state
        if state is not None:
            record["attempts"] = int(state.attempts)
            record["sent"] = bool(state.sent)
            record["retry_wait_ms"] = int(state.spent * 1000)
            prior = state.last_error
            if prior is not None and state.attempts > 1:
                # Why an earlier attempt was retried: a closed code and the
                # HTTP status, never the provider's text. A request that got
                # no byte of a response has no failure code, but its retry is
                # its own kind: once only, and possibly billed twice.
                from openai4s.llm.models import (
                    ResponseHeaderTimeoutError,
                    llm_failure_code,
                )

                record["retried_after"] = llm_failure_code(prior) or (
                    "header_timeout"
                    if isinstance(prior, ResponseHeaderTimeoutError)
                    else "transport_error"
                )
                if isinstance(prior.status, int):
                    record["retried_status"] = prior.status
        if reply is not None:
            finish = reply.get("finish_reason")
            if isinstance(finish, str) and finish.isidentifier() and len(finish) <= 40:
                record["finish_reason"] = finish
            calls = reply.get("tool_calls")
            record["tool_calls"] = len(calls) if isinstance(calls, (list, tuple)) else 0
        return record


def _cancelled_model_reply() -> dict[str, Any]:
    """Return a normalized no-op reply for an abandoned provider call."""

    return {
        "content": "",
        "tool_calls": [],
        "assistant_message": {"role": "assistant", "content": ""},
        "finish_reason": "cancelled",
    }


@dataclass(frozen=True)
class TranscriptTurn:
    role: str
    content: str


@dataclass
class CompletionSignal:
    read: Callable[[], Any]

    def completion(self) -> Any:
        return self.read()


_IMAGE_NOT_SENT = "[image not shown: this model does not accept images]"


def _sendable_messages(
    messages: Sequence[Mapping[str, Any]], cfg: Any
) -> list[dict[str, Any]]:
    """This request's copy of the history, without images it cannot carry.

    A session whose history holds an image can be switched to a text-only
    model. ``chat`` refuses image parts there, so every later turn failed; the
    model reads that an image was left out instead. The history itself keeps
    the image for a model that can see it.

    G-98: images the model viewed with ``host.view_image`` are kept in the
    history as references; this is where they become image parts (or, for a
    text-only model, a note), from the reference alone.
    """
    try:
        vision = bool(request_capabilities(cfg).vision)
    except Exception:  # noqa: BLE001 - an unknown model is refused by ``chat``
        return materialize_viewed_images(messages, vision=False)
    copied = materialize_viewed_images(messages, vision=vision)
    if vision:
        return copied
    for message in copied:
        parts = message.get("content")
        if isinstance(parts, list) and any(
            isinstance(part, Mapping) and part.get("type") == "image" for part in parts
        ):
            message["content"] = "\n".join(
                (
                    _IMAGE_NOT_SENT
                    if part.get("type") == "image"
                    else str(part.get("text") or "")
                )
                for part in parts
                if isinstance(part, Mapping)
            )
    return copied


@dataclass
class ChatModel:
    """Adapt the blocking ``chat`` function to ``ModelPort``."""

    cfg: Any
    chat_fn: Callable[..., Mapping[str, Any]]
    tools: Sequence[Any] | Callable[..., Sequence[Any]] = ()
    stream: bool = False
    cancellation: Any = None
    #: Team-mode quota gate (M2-6): called before every provider request;
    #: raises to refuse. None (the default and the CLI's value) is a no-op,
    #: so single-user behavior is untouched (INV-1).
    quota_gate: Callable[[], None] | None = None
    #: Optional accounting-only sink for a provider reply which arrives after
    #: the owning turn was cancelled. It must never project content/actions.
    abandoned_reply: Callable[[Mapping[str, Any]], None] | None = None
    #: Session identity (root frame) used to bound how many cancelled requests
    #: one session can leave billing while the quota gate reads a ledger that
    #: has not been charged for them yet. None keeps only the process bound.
    call_scope: str | None = None
    #: Optional per-call context, captured on the OWNING thread before any
    #: hand-off and passed to ``chat_fn`` as ``call_context=``. The Web
    #: wrapper pins its Auto Mode identity (run, action group, token phase)
    #: through it: read at ``chat_fn`` entry instead, on the detached provider
    #: thread, that identity could already belong to the turn admitted after
    #: Stop, so the reservation, its settle and any denial landed on a run
    #: that never made the call.
    call_context: Callable[[], Mapping[str, Any]] | None = None
    #: Read an abandoned stream to its end instead of closing it at the next
    #: event. Set for a metered (team-owned) session: its quota ledger is
    #: charged from the terminal usage event via ``abandoned_reply``, and a
    #: stream closed before that event would leave every Stop-and-resend
    #: unbilled against the very ledger ``quota_gate`` reads. The detached-call
    #: budget then bounds how many such drains one session can stack.
    drain_cancelled_stream: bool = False

    @property
    def offers_run_cell(self) -> bool:
        """Whether this model is offered ``run_cell`` from the first call."""
        try:
            return request_capabilities(self.cfg).cell_tool
        except Exception:  # noqa: BLE001 - an unknown model gets the default
            return False

    def complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        on_delta: Callable[[str], None],
        *,
        only_tools: Sequence[Mapping[str, Any]] | None = None,
        extra_tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> Mapping[str, Any]:
        """One provider call, with its telemetry riding along.

        A reply carries it under ``CALL_TELEMETRY_KEY`` into the Action Ledger;
        a failure carries it as ``call_telemetry`` on the exception, which is
        where the terminal record's failure evidence reads it. Both are
        best-effort: telemetry can never change what the call returned.
        """
        probe = _CallProbe(stream=self.stream)
        try:
            reply = self._complete(messages, on_delta, probe, only_tools, extra_tools)
        except BaseException as error:
            try:
                error.call_telemetry = probe.record("error")  # type: ignore[attr-defined]
            except Exception:  # noqa: BLE001 - telemetry never masks the failure
                pass
            raise
        if not isinstance(reply, Mapping) or reply.get("finish_reason") == "cancelled":
            return reply
        try:
            telemetry = probe.record("ok", reply=reply)
        except Exception:  # noqa: BLE001
            return reply
        return {**reply, CALL_TELEMETRY_KEY: telemetry}

    def _complete(
        self,
        messages: Sequence[Mapping[str, Any]],
        on_delta: Callable[[str], None],
        probe: _CallProbe,
        only_tools: Sequence[Mapping[str, Any]] | None = None,
        extra_tools: Sequence[Mapping[str, Any]] | None = None,
    ) -> Mapping[str, Any]:
        if self.quota_gate is not None:
            self.quota_gate()
        if only_tools is not None:
            # The Engine's run_cell call: these declarations replace the
            # catalogue for this one request, with the default tool choice,
            # so every wire sends a non-empty tool list beside the tool
            # history and a fenced cell in the text still counts.
            source: Sequence[Any] = only_tools
        elif callable(self.tools):
            try:
                source = self.tools(messages)
            except TypeError as original:
                try:
                    source = self.tools()
                except TypeError:
                    raise original
        else:
            source = self.tools
        declared = tuple(source)
        if extra_tools and declared:
            # run_cell once the session has used it, or always for a model
            # that needs it: beside the catalogue,
            # never on a call that offers no tools (Web plan mode).
            declared = (*declared, *extra_tools)
        kwargs: dict[str, Any] = {"tools": declared}
        if self.call_context is not None:
            # Here, on the owning thread: this is the last point at which the
            # session state still describes the turn making this call.
            kwargs["call_context"] = dict(self.call_context())
        copied_messages = _sendable_messages(messages, self.cfg)
        # ``urllib`` cannot close a response which is blocked in another
        # thread. Running the provider call in a daemon thread still lets the
        # owning Agent turn stop immediately: a streaming request ends at its
        # next event (the transport polls ``should_cancel`` per event and
        # closes the response) unless the session is metered and the stream
        # must be drained for its usage, a non-streaming one may finish
        # against its normal network timeout, and either way its result is
        # detached and inert.
        #
        # The per-call Event is deliberately monotonic. The Web coordinator
        # clears its shared cancellation Event when it admits the next queued
        # turn. If a detached old request continued to read that shared Event
        # directly, it could be ABA-revived and emit late deltas into the new
        # turn. Once this call has observed cancellation, it stays cancelled.
        cancelled = threading.Event()
        finished = threading.Event()
        report_lock = threading.Lock()
        reported = False
        outcome: dict[str, Any] = {}
        # This state, not the one ``client.chat`` would build, governs every
        # Agent turn's sends, so the configured retry policy must ride on it.
        call_state = CallState.from_config(self.cfg)
        probe.call_state = call_state

        def is_cancelled() -> bool:
            if cancelled.is_set():
                return True
            try:
                requested = self.cancellation is not None and bool(
                    self.cancellation.cancelled()
                )
            except Exception:  # noqa: BLE001 - cancellation telemetry is fail-soft
                requested = False
            if requested:
                cancelled.set()
            return requested

        if is_cancelled():
            return _cancelled_model_reply()

        deltas = TextBuffer(cancelled=is_cancelled, remaining=call_state.remaining)

        _PROVIDER_CALL_BUDGET.admit(self.call_scope)
        detached_call = _PROVIDER_CALL_BUDGET.track(self.call_scope)

        def report_abandoned_reply() -> None:
            nonlocal reported
            # ``cancelled`` is this call's monotonic latch. Every path that
            # sets it ends with the owner returning ``abandon()``, never
            # ``outcome["reply"]``, so a stored reply is by definition a late
            # one. Read the latch itself, not ``is_cancelled()``: the provider
            # thread's ``finally`` must not pull the shared Event into this.
            if (
                (not cancelled.is_set() and "error" not in outcome)
                or self.abandoned_reply is None
                or not ("reply" in outcome or "error" in outcome)
            ):
                return
            if "reply" not in outcome and getattr(
                outcome.get("error"), "llm_not_started", False
            ):
                # Local validation and pre-provider quota denials did not bill.
                return
            with report_lock:
                if reported:
                    return
                reported = True
                sink = self.abandoned_reply
                reply = outcome.get(
                    "reply", {"usage": getattr(outcome.get("error"), "usage", None)}
                )
            # Handed off rather than called here: this runs from the provider
            # thread's ``finally`` as often as from the owning turn, and the
            # sink writes to Store and the action ledger.
            detached_call.detach()

            def account_and_release(value):
                try:
                    sink(value)
                finally:
                    detached_call.settle()

            try:
                _LATE_ACCOUNTING.submit(account_and_release, reply)
            except BaseException:  # noqa: BLE001 - accounting is fail-soft
                # ``reported`` is already latched, so neither ``settle_unreported``
                # call site can return this slot any more. A submit that never
                # started its sink (``Thread.start`` under process pressure is
                # the realistic one) must not hold one for the process lifetime
                # -- nor fail the turn: this also runs on the owning thread.
                detached_call.settle()
                _LOG.exception("failed to queue an abandoned model reply")

        def settle_unreported() -> None:
            with report_lock:
                if not reported:
                    detached_call.settle()

        def abandon() -> Mapping[str, Any]:
            # Latch before inspecting outcome: the provider may be between
            # storing its reply and running its accounting callback.
            cancelled.set()
            deltas.close()
            # The owning turn is about to return while the request may still be
            # blocked in urllib. From here it is a detached call and counts
            # against the budget until its socket finally closes.
            detached_call.detach()
            report_abandoned_reply()
            if finished.is_set():
                settle_unreported()
            return _cancelled_model_reply()

        if self.stream:

            def emit_delta(text: str) -> None:
                # WebEventSink and the action ledger are single-threaded state
                # machines. The provider thread only queues bytes; the owning
                # Agent thread below is the sole caller of on_delta.
                probe.delta()
                if not is_cancelled():
                    deltas.put(text)

            kwargs["on_delta"] = emit_delta
        kwargs["should_cancel"] = _CancelProbe(
            is_cancelled,
            abort_stream=not self.drain_cancelled_stream,
            call_state=call_state,
        )
        call_state.should_cancel = kwargs["should_cancel"]

        def invoke() -> None:
            try:
                # Stop can land between `Thread.start()` below and this line:
                # the owner may already have returned `abandon()` while this
                # thread was still waiting for the GIL through the engine
                # unwind and the next turn's admission.
                #
                # Running `chat_fn` then is not merely wasted. The whole reason
                # a cancelled call is left running is that its urllib request
                # is already on the wire and cannot be recalled -- here it has
                # not been sent yet, so there is nothing to salvage and a
                # provider request that nobody will read still gets billed.
                #
                # The Auto Mode identity is not decided here any more: the
                # owning thread captured it in ``call_context`` before this
                # thread started, so a run installed after Stop cannot be
                # charged, settled or tripped by a call it never made.
                if is_cancelled():
                    return
                invoke_kwargs = dict(kwargs)
                probe = invoke_kwargs.pop("should_cancel")
                chat_fn = bind_call_context(self.chat_fn, should_cancel=probe)
                outcome["reply"] = chat_fn(
                    copied_messages,
                    self.cfg,
                    **invoke_kwargs,
                )
            except BaseException as error:  # propagate on the owning turn
                outcome["error"] = error
            finally:
                try:
                    report_abandoned_reply()
                finally:
                    finished.set()
                    if cancelled.is_set():
                        settle_unreported()

        provider_thread = threading.Thread(
            target=carry_context(invoke),
            name="openai4s-provider-call",
            daemon=True,
        )
        try:
            provider_thread.start()
        except BaseException:
            detached_call.settle()
            raise
        while True:
            if is_cancelled():
                return abandon()
            try:
                call_state.remaining(getattr(self.cfg, "provider", None))
            except LLMDeadlineExceeded:
                abandon()
                raise
            if self.stream:
                try:
                    delta = deltas.get(timeout=0.05)
                except queue.Empty:
                    # ``finished`` can be set between the timeout above and this
                    # check, with the provider's last chunk already queued. Only
                    # an empty queue means there is nothing left to project.
                    if finished.is_set() and deltas.empty():
                        break
                    continue
                if is_cancelled():
                    return abandon()
                try:
                    on_delta(delta)
                except BaseException:
                    abandon()
                    raise
                continue
            if finished.wait(0.05):
                break
        if is_cancelled():
            return abandon()
        settle_unreported()
        if "error" in outcome:
            raise outcome["error"]
        return outcome["reply"]


def _positive_float(value: Any) -> float | None:
    """Return a finite number strictly greater than zero, else ``None``."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed <= 0 or parsed != parsed or parsed == float("inf"):
        return None
    return parsed


@dataclass
class CompactionPolicy:
    """Apply Context Policy V2 with low-yield and consecutive-failure breakers.

    ``metadata_provider`` is the persistence-neutral seam for Web runtimes to
    attach branch, ledger cursor, recovery pointer, and Kernel generation.  If
    omitted, the same keys are read from ``RunState.metadata``.
    ``workspace_provider`` returns the kernel cwd so oversized outputs can be
    copied next to the worker; a raising provider is treated as no workspace.
    """

    cfg: Any
    log: LogFn = _null_log
    metadata_provider: Callable[[RunState], Mapping[str, Any] | None] | None = None
    tool_schema_provider: Callable[[RunState], Sequence[Mapping[str, Any]]] | None = (
        None
    )
    context_budget_provider: Callable[[RunState], int | None] | None = None
    artifact_archiver: (
        Callable[[Any, Mapping[str, Any], dict[str, Any]], Mapping[str, Any]] | None
    ) = None
    archive_sink: Callable[[Mapping[str, Any]], Any] | None = None
    workspace_provider: Callable[[RunState], str | None] | None = None
    # Polled between summary chunks and handed to each summary ``chat()``;
    # the engine's own cancellation seam never reaches those calls.
    should_cancel: Callable[[], bool] | None = None
    # Who may spend, and where the spend is recorded. Injected like every other
    # seam here so a bare CompactionPolicy (CLI, delegation, tests) stays inert:
    # the summarizer must never be stricter than the turn it serves.
    quota_gate: Callable[[], None] | None = None
    usage_sink: Callable[[Any], None] | None = None
    minimum_yield_ratio: float = 0.10
    max_low_yield_attempts: int = 2
    large_output_chars: int = DEFAULT_LARGE_OUTPUT_CHARS
    low_yield_streak: int = field(default=0, init=False)
    circuit_open: bool = field(default=False, init=False)
    # Context size (tokens) when the breaker last tripped, so it can re-open a
    # retry once genuinely new material has accumulated.
    circuit_open_total: int = field(default=0, init=False)
    # Multiple of ``circuit_open_total`` at which compaction is retried.
    circuit_retry_growth: float = 1.5
    max_failure_attempts: int = 2
    failure_streak: int = field(default=0, init=False)
    # Which breaker tripped, as the skip log and metadata report it.  Both
    # streak counters can be non-zero at once, so neither one says.
    circuit_reason: str | None = field(default=None, init=False)

    def prepare(self, state: RunState) -> Sequence[Mapping[str, Any]]:
        if self.minimum_yield_ratio < 0 or self.minimum_yield_ratio >= 1:
            raise ValueError("minimum_yield_ratio must be in [0, 1)")
        if self.max_low_yield_attempts < 1:
            raise ValueError("max_low_yield_attempts must be positive")
        if self.max_failure_attempts < 1:
            raise ValueError("max_failure_attempts must be positive")

        ratio = self._calibration_ratio(state)
        tool_schemas = self._tool_schemas(state)
        context_budget = self._context_budget(state)
        prepared, sent = self._prepare(state, tool_schemas, context_budget, ratio)
        state.metadata["compaction_failure_streak"] = self.failure_streak
        state.metadata["compaction_circuit_open"] = self.circuit_open
        state.metadata["compaction_circuit_reason"] = self.circuit_reason
        # The estimate of the list actually returned, which the next reply's
        # ``input_tokens`` calibrates against; ``_prepare`` priced it already.
        state.metadata["context_estimate_sent"] = sent.total
        return prepared

    def _trip(self, reason: str, before: ContextEstimate) -> None:
        self.circuit_open = True
        self.circuit_open_total = before.total
        self.circuit_reason = reason

    def _prepare(
        self,
        state: RunState,
        tool_schemas: Sequence[Mapping[str, Any]],
        context_budget: int | None,
        calibration: float,
    ) -> tuple[Sequence[Mapping[str, Any]], ContextEstimate]:
        """Return the messages to send and the estimate of exactly that list."""
        metadata = self._metadata(state)
        workspace: str | None = None
        provider = self.workspace_provider
        if provider is not None:
            try:
                provided = provider(state)
            except Exception:
                provided = None
            workspace = None if provided is None else str(provided)
        try:
            messages = externalize_large_outputs(
                state.messages,
                self.cfg.compaction_dir,
                threshold_chars=self.large_output_chars,
                archive_metadata=metadata,
                artifact_archiver=self.artifact_archiver,
                workspace=workspace,
            )
        except Exception as error:  # noqa: BLE001 - preserve the live context
            state.metadata["last_externalization_error"] = str(error)[:500]
            self.log(f"[context output kept inline] Artifact archive failed: {error}")
            messages = state.messages
            # compact() externalizes again on its way in; handing it the same
            # workspace would fail the same way and count as a compaction
            # failure, tripping the breaker over a write that is best-effort.
            workspace = None
        before = estimate_context(messages, tool_schemas)
        state.metadata["context_estimate"] = before.as_dict()
        calibrated_total = before.total * calibration
        state.metadata["context_estimate_calibrated_total"] = calibrated_total

        if not self._should_trigger(
            context_budget=context_budget, calibrated_total=calibrated_total
        ):
            return messages, before
        # G-98: viewed images go first -- they cost the most and age the
        # fastest -- before any summary call is spent. Only the newest
        # image-bearing message keeps its images; the history keeps a
        # reference to each dropped one, so the ledger is unchanged.
        lightened, dropped = drop_old_images(messages)
        if dropped:
            light = estimate_context(lightened, tool_schemas)
            self.log(
                f"[context images dropped] {dropped} older viewed image(s); "
                f"tokens {before.total}->{light.total}"
            )
            state.metadata["context_images_dropped"] = dropped
            state.metadata["context_estimate"] = light.as_dict()
            messages, before = lightened, light
            if not self._should_trigger(
                context_budget=context_budget,
                calibrated_total=light.total * calibration,
            ):
                return messages, light
        if self.circuit_open:
            # The breaker prevents *repeated futile* compaction, not compaction
            # forever: once the context has grown materially past the size at
            # which it tripped, there is new compactible material, so reset and
            # retry.  Without this the breaker permanently disables compaction
            # for the run and the context grows unbounded into a provider 4xx.
            if before.total < self.circuit_open_total * self.circuit_retry_growth:
                self.log(
                    "[compaction skipped] circuit breaker open after "
                    f"{self.circuit_reason}"
                )
                return messages, before
            self.log(
                "[compaction retry] context grew "
                f"{before.total} >= {self.circuit_retry_growth}x "
                f"{self.circuit_open_total}; reopening compaction"
            )
            # A reopened breaker gets its full budget back on both counters;
            # the failure streak counts *consecutive* failures, and the trip
            # that opened the circuit is not one of the retry's.
            self.circuit_open = False
            self.circuit_reason = None
            self.low_yield_streak = 0
            self.failure_streak = 0
            self.circuit_open_total = 0

        # compact() hands the durable record to the sink from inside its
        # archive step, before this policy has decided whether the projection
        # is adopted.  Buffer it: a rejected compaction recorded as applied
        # makes the history a restart rebuilds disagree with the one the run
        # kept using.
        deferred: list[Mapping[str, Any]] = []
        try:
            prepared = compact(
                messages,
                self.cfg,
                keep_recent=safe_keep_recent(messages),
                archive_dir=self.cfg.compaction_dir,
                archive_metadata=metadata,
                large_output_chars=self.large_output_chars,
                artifact_archiver=self.artifact_archiver,
                archive_sink=deferred.append if self.archive_sink is not None else None,
                tool_schemas=tool_schemas,
                context_budget=context_budget,
                workspace=workspace,
                should_cancel=self.should_cancel,
                quota_gate=self.quota_gate,
                usage_sink=self.usage_sink,
            )
        except QuotaExceeded as error:
            # A quota window is a transient state of the ACCOUNT, not a defect
            # in compaction. Counted as a failure it would trip the breaker at
            # `max_failure_attempts` and disable compaction for the rest of an
            # otherwise healthy run, long after the window reopened.
            state.metadata["last_compaction_error"] = str(error)[:500]
            self.log(f"[compaction refused] {error}")
            return messages, before
        except CompactionCancelled as error:
            # The user stopped the run; that is not a compaction failure and
            # must not count toward the breaker.
            state.metadata["last_compaction_error"] = str(error)[:500]
            self.log(f"[compaction cancelled] {error}")
            return messages, before
        except Exception as error:  # noqa: BLE001 - compaction cannot kill a run
            return self._compaction_failed(state, before, error, messages), before
        after = estimate_context(prepared, tool_schemas)
        gain = max(0, before.total - after.total)
        ratio = gain / max(1, before.total)
        state.metadata["last_compaction_yield_ratio"] = ratio
        if ratio < self.minimum_yield_ratio:
            self.low_yield_streak += 1
            if self.low_yield_streak >= self.max_low_yield_attempts:
                self._trip(f"{self.low_yield_streak} low-yield attempts", before)
            self.log(
                "[compaction low-yield] "
                f"ratio={ratio:.3f} streak={self.low_yield_streak} "
                f"circuit_open={self.circuit_open}"
            )
        else:
            self.low_yield_streak = 0
            self.log(
                f"[compacted] messages -> {len(prepared)} "
                f"tokens {before.total}->{after.total} ({ratio:.1%} saved)"
            )

        state.metadata["compaction_low_yield_streak"] = self.low_yield_streak
        state.metadata["compaction_circuit_open"] = self.circuit_open
        # A non-shrinking summary must not replace a smaller, replay-valid
        # projection.  It still counts as a low-yield attempt and remains in
        # the audit archive, allowing the breaker to stop a second recurrence.
        if after.total >= before.total:
            # compact() itself worked; the streak counts exceptions, not gain.
            self.failure_streak = 0
            return messages, before
        if self.archive_sink is not None:
            try:
                for payload in deferred:
                    self.archive_sink(payload)
            except Exception as error:  # noqa: BLE001 - unrecorded is not adopted
                # The streak is still live here on purpose: a sink that keeps
                # failing must trip the breaker like any other repeated
                # failure instead of buying a fresh summary every turn.
                return self._compaction_failed(state, before, error, messages), before
        self.failure_streak = 0
        state.metadata["context_estimate"] = after.as_dict()
        return prepared, after

    def _compaction_failed(
        self,
        state: RunState,
        before: ContextEstimate,
        error: BaseException,
        messages: Sequence[Mapping[str, Any]],
    ) -> Sequence[Mapping[str, Any]]:
        self.failure_streak += 1
        state.metadata["last_compaction_error"] = str(error)[:500]
        self.log(f"[compaction skipped] durable archive failed: {error}")
        if self.failure_streak >= self.max_failure_attempts:
            self._trip(f"{self.failure_streak} consecutive failures", before)
            self.log(
                "[compaction circuit open] "
                f"{self.failure_streak} consecutive failures: {error}"
            )
        return messages

    def _calibration_ratio(self, state: RunState) -> float:
        previous = _positive_float(state.metadata.get("context_estimate_calibration"))
        if previous is None:
            previous = 1.0
        actual = 0.0
        reply = state.last_reply
        if reply is not None:
            usage = reply.usage
            if isinstance(usage, Mapping):
                actual_value = _positive_float(usage.get("input_tokens"))
                actual = actual_value if actual_value is not None else 0.0
        sent = _positive_float(state.metadata.get("context_estimate_sent")) or 0.0
        if actual > 0 and sent > 0:
            ratio = min(8.0, max(0.5, actual / sent))
        else:
            ratio = previous
        state.metadata["context_estimate_calibration"] = ratio
        return ratio

    def _should_trigger(
        self, *, context_budget: int | None, calibrated_total: float
    ) -> bool:
        """``calibrated_total`` already prices messages and tool schemas."""
        window = int(
            context_budget
            if context_budget is not None
            else self.cfg.context_window_tokens
        )
        trigger = int(
            window * float(getattr(self.cfg, "compaction_trigger_ratio", 0.75))
        )
        return calibrated_total > trigger

    def _tool_schemas(self, state: RunState) -> tuple[Mapping[str, Any], ...]:
        try:
            return tuple(
                self.tool_schema_provider(state)
                if self.tool_schema_provider is not None
                else ()
            )
        except Exception:  # noqa: BLE001 - schema accounting is fail-soft
            return ()

    def _context_budget(self, state: RunState) -> int | None:
        try:
            budget = (
                self.context_budget_provider(state)
                if self.context_budget_provider is not None
                else None
            )
        except Exception:  # noqa: BLE001 - config fallback remains available
            return None
        # 0 is what a capability entry whose max_output equals its window
        # reports; it means "unknown", and a zero window would compact on
        # every turn with a zero chunk budget.
        return int(budget) if budget is not None and int(budget) > 0 else None

    def _metadata(self, state: RunState) -> CompactionArchiveMetadata:
        source = (
            self.metadata_provider(state)
            if self.metadata_provider is not None
            else state.metadata
        )
        return CompactionArchiveMetadata.from_mapping(source)


def _generation_json_safe(value: Any) -> Any:
    """The supervisor's JSON coercion, mirrored: canonical JSON must not fail."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, (list, tuple)):
        return [_generation_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _generation_json_safe(item) for key, item in value.items()}
    return str(value)


class KernelGenerationRecorder:
    """Durable ``kernel_generations`` rows for Agent-owned local kernels.

    Web session kernels get their rows from ``KernelSupervisor``; CLI and
    delegated-child kernels are LazyKernel-spawned by the Agent itself and had
    none, so artifact environment provenance under a child frame could only
    degrade to the "assumed" daemon fallback.  The environment metadata here
    mirrors the field layout ``KernelSupervisor._begin_generation`` writes,
    without importing the supervisor (the runtime is language-normalized so
    provenance readers recognize it).  ``close`` finishes the open row; a
    child thread dying uncleanly may leave its row unfinished, which is
    acceptable — such a row is abandoned like any other live generation at
    the next daemon boot.
    """

    def __init__(self, store: Any, root_frame_id: str) -> None:
        self._store = store
        self._root_frame_id = str(root_frame_id)
        # language -> (generation_id, worker identity key)
        self._open: dict[str, tuple[str, tuple[Any, Any]]] = {}

    def observe(self, kernel: Any, *, language: str = "python") -> str | None:
        """Ensure a durable row describes the live worker; rotate on respawn."""
        inner = getattr(kernel, "current", None)
        if inner is None:
            inner = kernel
        generation = getattr(inner, "generation", None)
        if generation is None:
            open_row = self._open.get(language)
            return open_row[0] if open_row is not None else None
        # The per-instance authorization id (a fresh UUID per worker object)
        # guards against id() reuse after a replaced kernel is collected.
        identity = getattr(inner, "authorization_generation", None) or id(inner)
        key = (identity, generation)
        open_row = self._open.get(language)
        if open_row is not None and open_row[1] == key:
            return open_row[0]
        self.close(language=language, reason="kernel_respawned")
        generation_id = self._create(inner, language)
        if generation_id is not None:
            self._open[language] = (generation_id, key)
        return generation_id

    def current(self, language: str = "python") -> str | None:
        """The open durable generation id for ``language``, if any."""
        open_row = self._open.get(language)
        return open_row[0] if open_row is not None else None

    def close(
        self, *, language: str | None = None, reason: str = "run_finished"
    ) -> None:
        """Finish the open row(s); persistence failures never break a run."""
        languages = [language] if language is not None else list(self._open)
        for name in languages:
            open_row = self._open.pop(name, None)
            if open_row is None:
                continue
            try:
                self._store.finish_kernel_generation(
                    open_row[0], state="released", reason=reason
                )
            except Exception:  # noqa: BLE001 - provenance cannot break a run
                pass

    def _create(self, kernel: Any, language: str) -> str | None:
        argv = getattr(kernel, "argv", None)
        interpreter = getattr(kernel, "python", None)
        if language == "r" and isinstance(argv, (list, tuple)) and len(argv) >= 2:
            # r_kernel.r_argv ends with ``<Rscript> <r_worker.R>``.
            interpreter = argv[-2]
        environment: dict[str, Any] = {
            "key": None,
            "runtime": "r" if language == "r" else "python",
            "interpreter": interpreter,
            "worker_argv": _generation_json_safe(argv),
            "environment_root": getattr(kernel, "env_root", None),
            "environment_name": getattr(kernel, "env_name", None),
            "working_directory": getattr(kernel, "cwd", None),
        }
        try:
            sandbox = getattr(kernel, "sandbox_status", None)
            if sandbox is not None:
                environment["sandbox"] = _generation_json_safe(sandbox)
        except Exception:  # noqa: BLE001 - metadata must not break a cell
            pass
        try:
            json.dumps(environment)
        except (TypeError, ValueError):
            environment = {
                key: value
                for key, value in environment.items()
                if isinstance(value, (str, int, float, bool)) or value is None
            }
        pid = getattr(kernel, "pid", None)
        try:
            pid = int(pid) if pid is not None else None
        except (TypeError, ValueError):
            pid = None
        try:
            row = self._store.create_kernel_generation(
                root_frame_id=self._root_frame_id,
                branch_id=self._root_frame_id,
                language=language,
                environment=environment,
                bootstrap={"status": "agent_managed", "loaded_sidecars": []},
                worker_pid=pid,
                state="active",
            )
        except Exception:  # noqa: BLE001 - provenance cannot break a run
            return None
        generation_id = row.get("generation_id") if isinstance(row, dict) else None
        return str(generation_id) if generation_id else None


class LiveCellOutput:
    """A running cell's stdout as it arrives, for `openai4s run` (CLI-29).

    The ``-v`` trace showed a cell's output only in its observation, once the
    cell had ended: a long cell was silent, and Ctrl-C lost everything it had
    printed. With ``write`` set, each chunk is written as the kernel reads it
    (from the sink's reader thread); either way the current cell's text is
    kept, so a cell Ctrl-C stops still has the output it printed.
    """

    #: The kernel already caps a cell's kept stdout at this many bytes.
    MAX_CHARS = 1_000_000

    def __init__(self, write: Callable[[str], None] | None = None) -> None:
        self._write = write
        self._lock = threading.Lock()
        self._header = ""
        self._header_due = False
        # Chunks, not one growing string: a chatty cell sends thousands.
        self._parts: list[str] = []
        self._size = 0
        self._running = False
        self._interrupted = ""
        self._written_ends_line = True

    def label(self, header: str) -> None:
        """The trace line the next cell's live output starts under."""
        with self._lock:
            self._header = header

    def begin(self) -> None:
        """A cell is about to run: forget the previous one."""
        with self._lock:
            self._parts = []
            self._size = 0
            self._interrupted = ""
            self._running = True
            self._header_due = True
            self._written_ends_line = True

    def chunk(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            room = self.MAX_CHARS - self._size
            if room > 0:
                kept = text[:room]
                self._parts.append(kept)
                self._size += len(kept)
            if self._write is None:
                return
            try:
                if self._header_due and self._header:
                    self._write(self._header + "\n")
                self._header_due = False
                self._write(text)
                self._written_ends_line = text.endswith("\n")
            except Exception:  # noqa: BLE001 - a trace write must not stop a cell
                pass

    def end(self, *, interrupted: bool = False) -> str:
        """The cell is over; returns what it printed when it was interrupted."""
        with self._lock:
            self._running = False
            if interrupted:
                self._interrupted = "".join(self._parts)
            if self._write is not None and not self._written_ends_line:
                try:
                    self._write("\n")
                except Exception:  # noqa: BLE001
                    pass
                self._written_ends_line = True
            return self._interrupted

    def interrupted_output(self) -> str:
        """What the cell that was stopped mid-run had printed, or ``""``."""
        with self._lock:
            return self._interrupted

    def take_printed(self) -> str:
        """The last cell's output if it was already written live, once."""
        with self._lock:
            if self._write is None or self._running:
                return ""
            text = "".join(self._parts)
            self._parts, self._size = [], 0
            return text


def _without_printed_stdout(observation: str, printed: str) -> str:
    """The observation for the trace, without the stdout it already showed.

    ``format_observation`` writes the section as ``stdout:\\n`` plus the
    budgeted text, so it is found exactly; anything else (a capped stream, a
    worker that did not stream) leaves the observation as it is.
    """
    out = printed.rstrip()
    if not out:
        return observation
    if len(out) <= OBSERVATION_SECTION_BUDGET:
        section = "stdout:\n" + out
        start = observation.find(section)
        if start < 0:
            return observation
        end = start + len(section)
    else:
        head = "stdout:\n" + out[:_PREVIEW_HEAD]
        start = observation.find(head)
        if start < 0:
            return observation
        # The marker follows the head and the tail follows the marker, each
        # exactly: a search for the tail could match inside the marker's own
        # ending, a few characters early, and leave the rest behind.
        marker_at = start + len(head)
        marker = _budget_marker_at(observation, marker_at, len(out))
        tail = out[-_PREVIEW_TAIL:]
        if marker is None or not observation.startswith(tail, marker_at + len(marker)):
            return observation
        end = marker_at + len(marker) + len(tail)
    return (
        observation[:start]
        + "stdout: (shown above as the cell ran)"
        + observation[end:]
    )


def _budget_marker_at(observation: str, at: int, length: int) -> str | None:
    """The marker ``_budgeted`` wrote at ``at`` for a ``length`` section.

    Rebuilt rather than searched for: the marker names its spill file, or
    says the file could not be saved, and nothing else varies.
    """
    ref_at = observation.find("content ref=", at, at + 200)
    ref = None
    if ref_at >= 0:
        ref_at += len("content ref=")
        ref = observation[ref_at : ref_at + 200].split(" ", 1)[0]
    for candidate in (ref, None):
        marker = _budget_marker(length, candidate)
        if observation.startswith(marker, at):
            return marker
    return None


def _kernel_exited_result(cell_id: str, exc: BaseException, printed: str) -> dict:
    """R1-RUN-10: the Web path's failed-Cell result for a worker that died.

    The Web Cell service's shape and sentence (``KERNEL_EXITED_MESSAGE`` with
    the exit status, then the stable code), plus what the Cell had printed.
    The CLI has no request id to add; nothing the worker wrote is quoted.
    """
    from openai4s.server.cell_run import (
        KERNEL_TURN_FAILURE_CODE,
        _error_result,
        _worker_failure_text,
    )

    result = _error_result(
        cell_id, _worker_failure_text(exc, {"code": KERNEL_TURN_FAILURE_CODE})
    )
    partial = printed or str(getattr(exc, "partial_stdout", "") or "")
    if partial:
        result["stdout"] = partial
    return result


@dataclass
class LocalActionExecutor:
    """Execute one selected action against a run-scoped local runtime."""

    kernel: Any
    dispatcher: Any
    pre_exec_gate: Callable[[str, list[dict]], str | None]
    execute_r: Callable[[str], dict]
    admit_cell: Callable[[CodeCell], None] = _allow_cell
    cell_hooks: Any = None
    log: LogFn = _null_log
    tool_catalog: Any = None
    prose_nudge: str = NO_CODE_NUDGE
    action_ledger: Any = None
    # Applies a host.env.use() request recorded by the dispatcher callback at
    # the next Python-cell boundary — never mid-cell (the Web pending-env
    # model). None preserves the fixed-kernel contract.
    apply_pending_env: Callable[[], None] | None = None
    # Durable kernel-generation registration for Agent-owned workers; None
    # keeps the historical in-memory-only continuity metadata.
    generation_recorder: KernelGenerationRecorder | None = None
    # A running cell's stdout as it arrives (`LiveCellOutput`), set by
    # `openai4s run`. None executes cells exactly as before.
    live_output: LiveCellOutput | None = None
    # G-70: a delegated child's circuit owes one corrective note before the
    # error and malformed rules stop it. False keeps a root run unchanged.
    corrective_grace: bool = False
    # R1-RUN-10: kernel deaths in a row with no Cell finishing between them
    # (the Web turn's H-1 counter); the limit ends the run as it ends a turn.
    consecutive_kernel_deaths: int = field(default=0, init=False)

    def policy_tools(self, messages: Sequence[Mapping[str, Any]]) -> tuple[Any, ...]:
        """Expose this executor's current native declarations to RL samplers."""

        catalog = self.tool_catalog
        if catalog is None:
            return ()
        from .finalize import with_finalize_response

        return with_finalize_response(catalog.specs_for(messages))

    def bind_progress_circuit(self, state: RunState) -> None:
        """Restore the process cache from the Action Ledger, if present."""

        from .ledger import restore_progress_circuit
        from .progress_circuit import (
            ProgressCircuit,
            attach_progress_circuit,
            circuit_from_state,
        )

        if circuit_from_state(state) is not None:
            return
        ledger = self.action_ledger
        store = getattr(ledger, "store", None) if ledger is not None else None
        root = getattr(ledger, "root_frame_id", None) if ledger is not None else None
        if store is None or not str(root or "").strip():
            circuit = ProgressCircuit()
        else:
            try:
                circuit = restore_progress_circuit(
                    store,
                    str(root),
                    branch_id=getattr(ledger, "branch_id", None),
                )
            except Exception:  # noqa: BLE001 — missing ledger APIs must not break a run
                circuit = ProgressCircuit()
        circuit.corrective_grace = bool(self.corrective_grace)
        attach_progress_circuit(state, circuit)

    def execute(
        self, action: Action | None, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome:
        if isinstance(action, FinalizeAction):
            return execute_finalize_action(
                action,
                evidence=execution_evidence(state.metadata),
                code_evidence=getattr(self.dispatcher, "verify_code_evidence", None),
                reply_content=reply.content,
                # Item 12: a delegated child's parent-named fields.
                output_fields=getattr(self.dispatcher, "verify_output_fields", None),
            )
        if isinstance(action, NativeToolBatch):
            return self._execute_native(action, state)
        if isinstance(action, CodeCell):
            # Keep the lazy runtime genuinely lazy: readiness and other local
            # admission checks run before safety, action-context binding, or a
            # Python/R worker can be created.
            try:
                self.admit_cell(action)
            except BaseException as exc:
                from openai4s.egress import is_boundary_refusal

                if is_boundary_refusal(exc):
                    return self._egress_boundary_outcome(exc)
                raise
            return self._execute_code(action, reply, state)
        return self._execute_legacy_or_nudge(reply, state)

    def _execute_native(
        self, batch: NativeToolBatch, state: RunState
    ) -> ExecutionOutcome:
        # Evidence counts executed calls, not declared or merely dispatched
        # ones: the batch answers parse/validation/limit refusals without
        # invoking anything, an unknown tool name is refused before the
        # dispatcher, and a static precheck, the dispatcher's permission gate,
        # a soft-fail result or a raised dispatch all end without the work a
        # later bullet may claim. Count a call only once its dispatch reports
        # ok, so none of those can back an execution-shaped finalize claim.
        # list.append is atomic under the GIL, so parallel read waves count
        # safely.
        executed: list[Any] = []

        def dispatch(call):
            payload = {"name": call.name, "arguments": call.arguments}
            binder = getattr(self.dispatcher, "bind_action_context", None)

            def execute():
                if self.tool_catalog is None:
                    return execute_tool_call(self.dispatcher, payload)
                return execute_tool_call(self.dispatcher, payload, self.tool_catalog)

            resolver = (
                get_tool
                if self.tool_catalog is None
                else getattr(self.tool_catalog, "get", None)
            )
            tool = resolver(call.name) if callable(resolver) else None
            hooks = self.cell_hooks
            before_native = getattr(hooks, "before_native", None)
            after_native = getattr(hooks, "after_native", None)
            after_native_receipts = getattr(hooks, "after_native_with_receipts", None)

            def execute_with_capture():
                metadata_for = getattr(
                    self.dispatcher, "control_tool_execution_metadata", None
                )
                metadata = metadata_for(call.name) if callable(metadata_for) else {}
                writing = tool is not None and bool(
                    metadata.get("writes_files")
                    if "writes_files" in metadata
                    else getattr(tool, "writes_files", False)
                )
                if not writing:
                    return execute()
                token = before_native(call) if callable(before_native) else None
                receipt_binder = getattr(
                    self.dispatcher, "bind_artifact_receipt_scope", None
                )
                try:
                    with (
                        receipt_binder()
                        if callable(receipt_binder)
                        else nullcontext([])
                    ) as artifact_receipts:
                        result = execute()
                except BaseException:
                    # Preserve the writing tool's primary failure. The hook
                    # records exact changed-file claims before raising, so an
                    # enclosing parent capture still fails closed if durable
                    # attribution also failed.
                    if callable(after_native):
                        try:
                            after_native(call, token, None)
                        except BaseException:
                            pass
                    raise
                if callable(after_native_receipts):
                    after_native_receipts(call, token, result, list(artifact_receipts))
                elif callable(after_native):
                    after_native(call, token, result)
                return result

            if not callable(binder):
                return execute_with_capture()
            group_id = getattr(self.action_ledger, "current_group_id", None)
            with binder(
                {
                    "action_group_id": group_id,
                    "action_id": call.id,
                    "tool_call_id": call.id,
                    "decision_id": state.metadata.get("rl_decision_id"),
                    "episode_id": state.metadata.get("rl_episode_id"),
                    "segment_id": state.metadata.get("rl_segment_id"),
                    "rl_owner_id": state.metadata.get("rl_owner_id"),
                }
            ):
                return execute_with_capture()

        def invoke(call):
            result = dispatch(call)
            if result[1] is True and call_reaches_dispatcher(
                call.name, self.tool_catalog, call.arguments
            ):
                executed.append(call)
            return result

        metadata_resolver = getattr(
            self.dispatcher, "control_tool_execution_metadata", None
        )
        if self.tool_catalog is None:
            outcome = execute_native_batch(
                batch,
                invoke,
                parallel_policy=lambda call: tool_parallel_policy(
                    call,
                    metadata_resolver=(
                        metadata_resolver if callable(metadata_resolver) else None
                    ),
                ),
            )
        else:
            outcome = execute_native_batch(
                batch,
                invoke,
                validate=lambda name, arguments: tool_validation_error(
                    name, arguments, self.tool_catalog
                ),
                parallel_policy=lambda call: tool_parallel_policy(
                    call,
                    self.tool_catalog,
                    metadata_resolver=(
                        metadata_resolver if callable(metadata_resolver) else None
                    ),
                ),
            )
        if executed:
            note_execution_evidence(state.metadata, tool_calls=len(executed))
        return outcome

    def _execute_code(
        self, action: CodeCell, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome:
        if action.language != "r" and self.apply_pending_env is not None:
            self.apply_pending_env()
        refusal = self.pre_exec_gate(action.code, state.messages)
        if refusal is not None:
            self.log(f"[safety] cell not executed: {refusal}")
            return self._user_observation(refusal)
        attempt = self._allocate_code_attempt()
        hooks = self.cell_hooks
        # G-98: what an earlier, failed Cell viewed is not this Cell's.
        take_viewed_images(self.dispatcher)
        try:
            token = hooks.before(action) if hooks is not None else None
        except BaseException:
            if attempt is not None:
                self._finish_code_attempt(attempt, "prepare_failed")
            raise
        result: dict | None = None
        # The cell's stdout as it arrives, only when the run asked for it
        # (CLI-29); every other caller's kernel call is unchanged.
        live = self.live_output
        live_kwargs: dict[str, Any] = {}
        if live is not None:
            live.begin()
            live_kwargs["on_chunk"] = live.chunk
        receipt_binder = getattr(self.dispatcher, "bind_artifact_receipt_scope", None)
        evidence_binder = getattr(self.dispatcher, "bind_run_evidence", None)
        evidence: RunEvidence | None = None
        try:
            with (
                (
                    receipt_binder() if callable(receipt_binder) else nullcontext([])
                ) as artifact_receipts,
                (
                    evidence_binder() if callable(evidence_binder) else nullcontext()
                ) as evidence,
            ):
                if action.language == "r":
                    if attempt is None:
                        result = self.execute_r(action.code, **live_kwargs)
                    else:
                        result = self.execute_r(
                            action.code, cell_id=attempt[2], **live_kwargs
                        )
                else:
                    group_id = getattr(self.action_ledger, "current_group_id", None)
                    context = (
                        {
                            "action_group_id": group_id,
                            "action_id": f"{group_id}:action",
                            "tool_call_id": None,
                            "decision_id": state.metadata.get("rl_decision_id"),
                            "episode_id": state.metadata.get("rl_episode_id"),
                            "segment_id": state.metadata.get("rl_segment_id"),
                            "rl_owner_id": state.metadata.get("rl_owner_id"),
                        }
                        if group_id or state.metadata.get("rl_episode_id")
                        else None
                    )
                    binder = getattr(self.kernel, "bind_action_context", None)
                    if callable(binder):
                        with binder(context):
                            result = self.kernel.execute(
                                action.code,
                                origin="agent",
                                **({"cell_id": attempt[2]} if attempt else {}),
                                **live_kwargs,
                            )
                    else:
                        result = self.kernel.execute(
                            action.code,
                            origin="agent",
                            **({"cell_id": attempt[2]} if attempt else {}),
                            **live_kwargs,
                        )
                    self._record_kernel_generation(state)
                if attempt is not None:
                    assert result is not None
                    result["id"] = attempt[2]
                    durable_generation = self._attempt_generation(action, result, state)
                    if durable_generation:
                        attempt[0].bind_execution_attempt_generation(
                            attempt[1], str(durable_generation)
                        )
                    attempt[0].mark_execution_attempt_response(attempt[1])
            if result is not None and artifact_receipts:
                result["_openai4s_artifact_receipts"] = list(artifact_receipts)
            if result is not None and evidence is not None:
                evidence.accompany(result)
        except BaseException as exc:
            from openai4s.egress import is_boundary_refusal
            from openai4s.kernel.errors import KernelWorkerExited

            # What a cell Ctrl-C stopped had printed stays with it (CLI-29).
            printed = (
                live.end(interrupted=isinstance(exc, KeyboardInterrupt))
                if live is not None
                else ""
            )
            if is_boundary_refusal(exc):
                try:
                    if hooks is not None:
                        failed_result = (
                            {"id": attempt[2], "error": str(exc)}
                            if attempt is not None
                            else None
                        )
                        if failed_result is not None and evidence is not None:
                            evidence.accompany(failed_result)
                        hooks.after(action, token, failed_result)
                finally:
                    if attempt is not None:
                        self._finish_code_attempt(attempt, "egress_boundary_refused")
                return self._egress_boundary_outcome(exc)
            # R1-RUN-10: the Python worker died mid-Cell. The Cell is recorded
            # with the Web path's result (H-1/H-4 wording and shape), and the
            # model reads it instead of the run ending, until the deaths repeat.
            died = action.language != "r" and isinstance(exc, KernelWorkerExited)
            died_result = (
                _kernel_exited_result(attempt[2] if attempt else "", exc, printed)
                if died
                else None
            )
            try:
                if hooks is not None:
                    if attempt is None:
                        failed_result = None
                    elif died_result is not None:
                        failed_result = dict(died_result)
                    else:
                        failed_result = {
                            "id": attempt[2],
                            "error": "host-side execution failure",
                            **({"stdout": printed} if printed else {}),
                            **(
                                {"interrupted": True}
                                if isinstance(exc, KeyboardInterrupt)
                                else {}
                            ),
                        }
                    if failed_result is not None and evidence is not None:
                        evidence.accompany(failed_result)
                    hooks.after(action, token, failed_result)
            finally:
                if attempt is not None:
                    self._finish_code_attempt(
                        attempt, attempt_state_for_exception(exc, otherwise="failed")
                    )
            if died_result is not None:
                return self._kernel_died(exc, died_result, reply, state)
            raise
        # H-1: a Cell that finished ends a run of kernel deaths.
        self.consecutive_kernel_deaths = 0
        if live is not None:
            live.end()
        try:
            if hooks is not None:
                hooks.after(action, token, result)
            if attempt is not None:
                attempt[0].mark_execution_attempt_capture(attempt[1])
                self._finish_code_attempt(attempt, attempt_state_for_result(result))
        except BaseException:
            if attempt is not None:
                self._finish_code_attempt(attempt, "record_failed")
            raise
        assert result is not None
        # Hooks consume the Host-owned evidence before durable/output
        # projection. A headless CLI has no Artifact capture and discards it;
        # the private receipt must never enter the model transcript.
        result.pop("_openai4s_artifact_receipts", None)
        result.pop(RUN_EVIDENCE, None)
        # Recorded here, after the kernel ran — a safety-gate refusal above
        # returned already and must never count as finalize-time evidence.
        # The same goes for the R runner's spawn-failure / pre-execution
        # soft errors: a kernel-produced result always carries "stdout",
        # while those synthesized dicts carry only "error".
        if isinstance(result, dict) and "stdout" in result:
            note_execution_evidence(state.metadata, cells=1)
        observation = format_observation(
            result,
            cell_id=evidence_cell_id(
                self.dispatcher, attempt[2] if attempt is not None else None
            ),
        )
        from openai4s.security.egress_proxy import egress_refusal_note

        refused = egress_refusal_note(
            result.get("egress_refusals") if isinstance(result, dict) else None
        )
        if refused:
            # H-63: the cell's HTTP client hid the egress proxy's 403.
            observation += "\n\n" + refused
        if count_code_blocks(reply.content) > 1 or has_incomplete_code_block(
            reply.content
        ):
            observation += MULTI_CELL_NOTE
        revalidate = getattr(self.dispatcher, "revalidate_pending_completion", None)
        post_capture_error = revalidate() if callable(revalidate) else None
        if post_capture_error:
            observation += (
                "\n\n[Completion evidence rejected after cell capture]\n"
                + str(post_capture_error)
            )
        completion = getattr(self.dispatcher, "last_output", None)
        return self._user_observation(
            observation,
            completion=completion,
            images=take_viewed_images(self.dispatcher),
        )

    def _kernel_died(
        self, exc: BaseException, result: dict, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome:
        """R1-RUN-10: H-1 for the CLI -- the dead Cell's observation, or the raise.

        The Web turn hands the model the recorded failed Cell plus
        ``KERNEL_DIED_NOTE`` and goes on; a run of
        ``MAX_CONSECUTIVE_KERNEL_DEATHS`` deaths with no Cell finishing between
        them ends it. The CLI ended at the first death with a traceback. Same
        note, same result, same limit here; the dead worker's generation row
        ends and the next Cell spawns a fresh worker.
        """
        from openai4s.server.agent_run import (
            KERNEL_DIED_NOTE,
            MAX_CONSECUTIVE_KERNEL_DEATHS,
        )

        self.consecutive_kernel_deaths += 1
        if self.consecutive_kernel_deaths >= MAX_CONSECUTIVE_KERNEL_DEATHS:
            # H-4: the failure says how many deaths ended it.
            exc.consecutive_deaths = self.consecutive_kernel_deaths  # type: ignore[attr-defined]
            raise exc
        if self.generation_recorder is not None:
            self.generation_recorder.close(language="python", reason="worker_died")
        shutdown = getattr(self.kernel, "shutdown", None)
        if callable(shutdown):
            # A LazyKernel detaches its dead worker; the next Cell spawns anew.
            try:
                shutdown()
            except Exception:  # noqa: BLE001 - the worker is already gone
                pass
        self.log(f"[kernel] {result['error']}")
        note_execution_evidence(state.metadata, cells=1)
        observation = format_observation(
            result,
            cell_id=evidence_cell_id(self.dispatcher, result.get("id") or None),
        )
        observation += "\n\n" + KERNEL_DIED_NOTE
        if count_code_blocks(reply.content) > 1 or has_incomplete_code_block(
            reply.content
        ):
            observation += MULTI_CELL_NOTE
        return self._user_observation(observation)

    def _allocate_code_attempt(self) -> tuple[Any, str, str] | None:
        """Allocate a durable CLI Cell attempt before its worker can run."""

        group_id = getattr(self.action_ledger, "current_group_id", None)
        store = getattr(self.action_ledger, "store", None)
        required = (
            "allocate_execution_attempt",
            "mark_execution_attempt_started",
            "mark_execution_attempt_response",
            "mark_execution_attempt_capture",
            "finish_execution_attempt",
        )
        if (
            not group_id
            or store is None
            or not all(callable(getattr(store, name, None)) for name in required)
        ):
            return None
        cell_id = str(uuid.uuid4())
        attempt = store.allocate_execution_attempt(
            group_id=str(group_id),
            producing_cell_id=cell_id,
        )
        attempt_id = str(attempt.get("attempt_id") or "")
        if not attempt_id:
            raise RuntimeError("execution attempt allocation returned no identity")
        try:
            store.mark_execution_attempt_started(attempt_id)
        except BaseException:
            try:
                store.finish_execution_attempt(
                    attempt_id,
                    terminal_state="record_failed",
                )
            except BaseException:
                pass
            raise
        return store, attempt_id, cell_id

    @staticmethod
    def _finish_code_attempt(attempt: tuple[Any, str, str], state: str) -> None:
        attempt[0].finish_execution_attempt(
            attempt[1],
            terminal_state=state,
        )

    def _attempt_generation(
        self, action: CodeCell, result: dict, state: RunState
    ) -> str | None:
        """The durable generation that produced this Cell's result, if known."""
        if action.language != "r":
            python_generation = state.metadata.get("durable_kernel_generation_id")
            return str(python_generation) if python_generation else None
        # ``execute_r`` registers the R worker it is about to run on with this
        # recorder, so the open R row names that worker — but only when a
        # kernel produced the result. A spawn failure, a dead worker or a
        # cancellation synthesizes a dict without "stdout" (the same line the
        # evidence ledger draws below), and the recorder's R row may then still
        # name the previous, dead worker: absent beats wrong.
        if self.generation_recorder is None or "stdout" not in result:
            return None
        return self.generation_recorder.current("r")

    def _record_kernel_generation(self, state: RunState) -> None:
        """Publish generation continuity without inventing missing identity."""
        generation = getattr(self.kernel, "generation", None)
        if generation is None:
            return
        if self.generation_recorder is not None:
            durable = self.generation_recorder.observe(self.kernel)
            if durable is not None:
                state.metadata["durable_kernel_generation_id"] = durable
        previous = state.metadata.get("active_kernel_generation")
        if previous is not None and str(previous) != str(generation):
            state.metadata["previous_kernel_generation"] = previous
            state.metadata["kernel_restarted"] = True
        state.metadata["active_kernel_generation"] = generation

    def _execute_legacy_or_nudge(
        self, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome:
        if self.tool_catalog is None:
            calls, errors = parse_tool_calls(reply.content)
        else:
            calls, errors = parse_tool_calls(reply.content, self.tool_catalog)
        if calls or errors:
            # ``run_tool_calls`` dispatches only the first
            # MAX_TOOL_CALLS_PER_TURN parsed calls and reports how each ended.
            # Count only calls that ran ok: an unknown name or invalid
            # arguments are refused before the dispatcher, and a precheck
            # block, a permission denial or a soft-fail result executed none of
            # the work a later execution-shaped finalize claim may name.
            executed: list[Any] = []

            def count_executed(call: Any, ok: bool) -> None:
                if ok is True and call_reaches_dispatcher(
                    (call or {}).get("name"),
                    self.tool_catalog,
                    (call or {}).get("arguments"),
                ):
                    executed.append(call)

            if self.tool_catalog is None:
                observation = run_tool_calls(
                    self.dispatcher, calls, errors, on_result=count_executed
                )
            else:
                observation = run_tool_calls(
                    self.dispatcher,
                    calls,
                    errors,
                    self.tool_catalog,
                    on_result=count_executed,
                )
            if executed:
                note_execution_evidence(state.metadata, tool_calls=len(executed))
        elif has_incomplete_code_block(reply.content):
            observation = INCOMPLETE_CELL_NUDGE
        else:
            observation = self.prose_nudge
        return self._user_observation(observation)

    def _egress_boundary_outcome(self, exc: BaseException) -> ExecutionOutcome:
        from openai4s.egress import (
            EGRESS_BOUNDARY_UNAVAILABLE,
            boundary_refusal_decision,
        )

        message = str(exc)
        prefix = f"{EGRESS_BOUNDARY_UNAVAILABLE}:"
        if not message.startswith(prefix):
            # The refusal can sit below a wrapper; its decision travels with it.
            decision = boundary_refusal_decision(exc) or {}
            reason = str(decision.get("reason") or "")
            message = f"{EGRESS_BOUNDARY_UNAVAILABLE}: {reason}"
        print(f"error: {message}", file=sys.stderr)
        return ExecutionOutcome(
            ({"role": "user", "content": message},),
            observation=message,
            stop_reason=EGRESS_BOUNDARY_UNAVAILABLE,
        )

    @staticmethod
    def _user_observation(
        observation: str,
        *,
        completion: Any = None,
        images: Sequence[Mapping[str, Any]] = (),
    ) -> ExecutionOutcome:
        message: dict[str, Any] = {"role": "user", "content": observation}
        if images:
            # G-98: references only; ``_sendable_messages`` reads the pixels.
            message["images"] = [dict(ref) for ref in images]
        return ExecutionOutcome(
            (message,),
            observation=observation,
            completion=completion,
        )


#: How much of one observation the `-v` trace shows. The transcript, the model
#: and `--json` keep every character; a trace that prints a 24 KB Skill
#: document on a single line buries the turn that follows it.
_TRACE_MAX_LINES = 20
_TRACE_MAX_CHARS = 2_000
_TRACE_MAX_ARGUMENT_CHARS = 300


def _trace_preview(text: str) -> str:
    """The head of an observation, and how much of it the trace left out."""

    shown = "\n".join(text.splitlines()[:_TRACE_MAX_LINES])[:_TRACE_MAX_CHARS]
    if len(shown) >= len(text.rstrip("\n")):
        return text
    return (
        f"{shown}\n… [trace shows {len(shown):,} of {len(text):,} characters; "
        "the transcript in --json has all of it]"
    )


def _trace_tool_calls(action: Action | None) -> list[str]:
    """One `→ name(arguments)` line per native call the model made.

    The assistant text of a tool-only reply is empty, so without these lines
    the trace showed a result and never the question that produced it.
    """

    if isinstance(action, NativeToolBatch):
        calls = action.calls
    elif isinstance(action, FinalizeAction):
        calls = (action.call,)
    else:
        return []
    lines = []
    for call in calls:
        if isinstance(call.arguments, Mapping):
            rendered = ", ".join(
                f"{key}={json.dumps(value, ensure_ascii=False, default=str)}"
                for key, value in call.arguments.items()
            )
        else:
            rendered = str(call.raw_arguments or "")
        if len(rendered) > _TRACE_MAX_ARGUMENT_CHARS:
            rendered = rendered[:_TRACE_MAX_ARGUMENT_CHARS] + "…"
        lines.append(f"→ {call.name or '<unnamed>'}({rendered})")
    return lines


def _progress_label(action: Action | None) -> str | None:
    """What a routed action is doing, in the words of a progress line."""

    if isinstance(action, CodeCell):
        return f"running {'R' if action.language == 'r' else 'python'} cell"
    if isinstance(action, NativeToolBatch):
        names = [call.name or "<unnamed>" for call in action.calls]
        extra = f" +{len(names) - 3} more" if len(names) > 3 else ""
        return "calling " + ", ".join(names[:3]) + extra
    if isinstance(action, FinalizeAction):
        return "finishing"
    return None


class RunProgress:
    """Say what a foreground run is doing now, and keep saying it while it lasts.

    `openai4s run` without `-v` printed nothing until it ended -- 81 seconds
    to three and a half minutes of silence in which a hung run, a rate-limit
    wait and a long cell all looked the same. This writes one line when a
    phase starts (`turn 3 · running R cell`) and repeats it with the elapsed
    time (`turn 3 · running R cell · 60s`) every ``interval`` seconds for as
    long as that phase lasts. ``phases=False`` keeps only the repeats, for a
    `-v` trace that already shows where each turn begins.
    """

    def __init__(
        self,
        write: Callable[[str], None],
        *,
        phases: bool = True,
        interval: float = 30.0,
    ) -> None:
        self._write = write
        self._phases = phases
        self._interval = float(interval)
        self._lock = threading.Lock()
        self._phase: str | None = None
        self._since = 0.0
        self._next_report = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def emit(self, event: AgentEvent) -> None:
        # Turns are numbered from 1 for a reader; the engine counts from 0.
        if isinstance(event, TurnStarted):
            self._enter(f"turn {event.turn + 1} · waiting for the model")
        elif isinstance(event, ActionRouted):
            label = _progress_label(event.action)
            if label:
                self._enter(f"turn {event.turn + 1} · {label}")
        elif isinstance(event, (OutcomeProduced, RunFinished)):
            with self._lock:
                self._phase = None

    def close(self) -> None:
        """Stop repeating. The run is over, however it ended."""

        self._stop.set()
        with self._lock:
            self._phase = None

    def _enter(self, phase: str) -> None:
        with self._lock:
            self._phase = phase
            self._since = time.monotonic()
            self._next_report = self._interval
            start = (
                self._thread is None and self._interval > 0 and not self._stop.is_set()
            )
            if start:
                self._thread = threading.Thread(
                    target=self._repeat, name="openai4s-run-progress", daemon=True
                )
        if start:
            assert self._thread is not None
            self._thread.start()
        if self._phases:
            self._write(phase)

    def _repeat(self) -> None:
        while not self._stop.wait(min(1.0, self._interval)):
            with self._lock:
                phase = self._phase
                elapsed = time.monotonic() - self._since
                due = phase is not None and elapsed >= self._next_report
                if due:
                    self._next_report += self._interval
            if due:
                self._write(f"{phase} · {int(elapsed)}s")


@dataclass
class TranscriptEventSink:
    """Project typed engine events onto the stable CLI transcript."""

    transcript: list[TranscriptTurn]
    log: LogFn = _null_log
    #: Optional live view of the same events (`RunProgress`). It only watches:
    #: a progress line that cannot be written must not end the run.
    progress: Any = None
    #: The executor's `LiveCellOutput`, when a cell's stdout is written to the
    #: trace as it runs: its output is then not repeated in the observation.
    live_output: LiveCellOutput | None = None

    def emit(self, event: AgentEvent) -> None:
        if self.progress is not None:
            try:
                self.progress.emit(event)
            except Exception:  # noqa: BLE001 - see the field's comment
                pass
        # Turns are numbered from 1 for a reader; the engine counts from 0.
        if isinstance(event, ReplyReceived):
            self.transcript.append(TranscriptTurn("assistant", event.reply.content))
            self.log(
                f"\n--- turn {event.turn + 1} (assistant) ---\n{event.reply.content}"
            )
        elif isinstance(event, ActionRouted):
            for line in _trace_tool_calls(event.action):
                self.log(line)
            if self.live_output is not None and isinstance(event.action, CodeCell):
                self.live_output.label(f"--- turn {event.turn + 1} (cell output) ---")
        elif (
            isinstance(event, OutcomeProduced) and event.outcome.observation is not None
        ):
            content = str(event.outcome.observation)
            self.transcript.append(TranscriptTurn("observation", content))
            shown = content
            if self.live_output is not None:
                shown = _without_printed_stdout(
                    content, self.live_output.take_printed()
                )
            self.log(
                f"--- turn {event.turn + 1} (observation) ---\n"
                f"{_trace_preview(shown)}"
            )


# Per-section ceiling on what reaches the model. A cell that prints a 2M-char
# dataframe used to have every character forwarded, which is not a large
# observation so much as a destroyed turn: it evicts the task from the context
# window (or exceeds it outright) and bills for the privilege. The full bytes
# are not discarded — they spill to a file the agent can open, which is more
# useful than a tail it cannot search.
OBSERVATION_SECTION_BUDGET = 12_000
_PREVIEW_HEAD = 6_000
_PREVIEW_TAIL = 4_000
# Inside the workspace so the agent can open it with the relative path it is
# given (the kernel's cwd is the workspace), and under `.openai4s/` because
# that directory is already excluded from workspace snapshots — an observation
# dump must not become part of a checkpoint's content-addressed tree.
_SPILL_DIR = ".openai4s/observations"


def _spill_observation(text: str, kind: str, workspace: str | None) -> str | None:
    """Write the full section and return a WORKSPACE-RELATIVE reference.

    Relative, and content-addressed to a fixed width, on purpose. An absolute
    path would leak $HOME into the model's context and would make the rendered
    observation's length depend on where the data directory happens to live —
    which breaks byte-identical trace comparison across machines.
    """
    if not workspace:
        return None
    digest = hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:16]
    rel = f"{_SPILL_DIR}/obs-{kind}-{digest}.txt"
    try:
        target = Path(workspace) / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            target.write_text(text, encoding="utf-8", errors="replace")
    except OSError:
        return None
    return rel


def _budgeted(text: str, kind: str, workspace: str | None) -> str:
    """A section trimmed to the budget, with the full bytes still reachable.

    The marker states all three things the model needs: that something is
    missing, how much, and where the rest is. A silent truncation invites it to
    reason about a tail as though it were the whole.
    """
    if len(text) <= OBSERVATION_SECTION_BUDGET:
        return text
    ref = _spill_observation(text, kind, workspace)
    marker = _budget_marker(len(text), ref)
    return text[:_PREVIEW_HEAD] + marker + text[-_PREVIEW_TAIL:]


def _budget_marker(length: int, ref: str | None) -> str:
    """The marker between a budgeted section's head and tail."""
    omitted = length - _PREVIEW_HEAD - _PREVIEW_TAIL
    where = (
        f"full {length:,} chars at content ref={ref}"
        if ref
        else f"full {length:,} chars could not be saved"
    )
    return (
        f"\n\n[... {omitted:,} characters omitted — {where} ...]\n"
        f"[system] This is a preview, not the output. Do not infer what is in "
        f"the gap"
        + (
            f"; read the full text with open({ref!r}).read() if you need it.\n\n"
            if ref
            else ".\n\n"
        )
    )


def evidence_cell_id(dispatcher: Any, cell_id: Any) -> str | None:
    """The durable cell id to show the model, or ``None`` to show nothing.

    Only while an explicit code mode arms the completion contract: its
    ``test_evidence`` must name the producing cell, and that id is minted by
    the Host, so the Observation is the one place the model can learn it.
    Every other run keeps its Observation byte for byte.
    """

    from openai4s.host.code_evidence import requires_code_evidence

    mode = getattr(dispatcher, "binding_task_mode", None)
    if not requires_code_evidence(mode) or not cell_id:
        return None
    return str(cell_id)


#: Name-resolution / connection failures a sandboxed cell produces when it
#: tries to reach the network itself (Python, pip, curl and R spellings).
_NETWORK_BLOCKED = re.compile(
    r"Failed to resolve|NameResolutionError|nodename nor servname provided|"
    r"Temporary failure in name resolution|Name or service not known|"
    r"Could not resolve host|getaddrinfo failed|"
    r"cannot open URL|unable to access index for repository",
    re.IGNORECASE,
)
#: A package install a Cell attempted, by tool.
_INSTALL_ATTEMPT = re.compile(
    r"\bpip3?\s+install\b|Could not install packages|\bconda\s+install\b|"
    r"\bmamba\s+install\b|install\.packages\s*\(|BiocManager::install|"
    r"Installing package[s]? into",
    re.IGNORECASE,
)
#: How the OS sandbox's refusal reads from inside pip, conda and R.
_SANDBOX_REFUSAL = re.compile(
    r"Operation not permitted|Read-only file system|Permission denied|"
    r"is not writable|Failed to establish a new connection|"
    r"Network is unreachable|cannot open URL|unable to access index for "
    r"repository|failed to create lock directory|"
    r"Temporary failure in name resolution|nodename nor servname",
    re.IGNORECASE,
)


def _sandboxed_without_network() -> bool:
    """Whether a new kernel is sandboxed with direct network denied.

    Only then are these failures policy. Without a sandbox, or with raw
    network allowed, the same words are an ordinary failure (an outage, a
    read-only path) and a hint calling them policy would mislead.
    """

    try:
        from openai4s.kernel.constraints import expected_posture

        posture = expected_posture()
    except Exception:  # noqa: BLE001 - a hint must not break an Observation
        return False
    return posture.get("backend") is not None and not posture.get("raw_network")


def _install_refusal_hint(text: str) -> str | None:
    """Say plainly that a package install was refused by the sandbox.

    pip's "[Errno 1] Operation not permitted" and R's "'lib' is not
    writable" read like a fixable local problem, so the model went on to try
    another library directory, another channel, a proxy.
    """

    if not text or not _INSTALL_ATTEMPT.search(text):
        return None
    if not _SANDBOX_REFUSAL.search(text) or not _sandboxed_without_network():
        return None
    return (
        "[system] Installing packages from a Cell is refused here: the kernel's "
        "sandbox blocks direct network and writes outside the session "
        "workspace, so retrying, another library directory or another install "
        'channel will not help. Call host.env.list(["pkg"]) to find an '
        'environment that already has the package (host.env.use("<name>")), '
        "or ask for one with env_setup / host.env.create, which the user "
        "approves."
    )


def _network_refusal_hint(text: str) -> str | None:
    """Say that a cell's own network access was denied by policy (ENV-3).

    A sandboxed cell that tries to reach the network fails at name
    resolution, which reads like an outage: in the review a model spent 13
    minutes retrying pip, switching kernels and probing the machine because
    nothing said the denial was policy.
    """

    if not text or not _NETWORK_BLOCKED.search(text):
        return None
    if not _sandboxed_without_network():
        return None
    return (
        "[system] This looks like blocked network access. OpenAI4S's "
        "kernel sandbox denies direct network from cells by default, "
        "including pip/conda/install.packages run inside a cell, so "
        "retrying will not help. Fetch data with host.web_fetch, "
        "host.web_search or science_search; to install a package use "
        "host.env.create (the user approves it), or tell the user what "
        "to install."
    )


def format_observation(result: dict, *, cell_id: str | None = None) -> str:
    """Format one kernel result as the stable observation protocol.

    Oversized stdout/stderr are previewed and their full bytes spilled to a
    workspace-relative content reference the agent can open. ``cell_id`` adds
    a ``[cell id: …]`` line directly under the header; callers pass it only
    when a completion contract needs the model to cite the cell.
    """
    parts = ["[Observation]"]
    if cell_id:
        parts.append(f"[cell id: {cell_id}]")
    out = result.get("stdout") or ""
    err = result.get("stderr") or ""
    error = result.get("error")
    workspace = result.get("cwd")
    if out:
        parts.append(f"stdout:\n{_budgeted(out.rstrip(), 'stdout', workspace)}")
    if err:
        parts.append(f"stderr:\n{_budgeted(err.rstrip(), 'stderr', workspace)}")
    if error:
        trace = result.get("trace") or {}
        line = trace.get("error_lineno")
        location = f" (cell line {line})" if line else ""
        parts.append(f"ERROR{location}:\n{error.rstrip()}")
        parts.append(
            "[system] The cell stopped at the first exception. Statements "
            "after that line did not run, and their variables/files must not "
            "be assumed to exist. Repair with one complete cell beginning "
            "before the failed dependency; never send only a continuation "
            "fragment."
        )
        if "No module named 'host'" in str(error) or 'No module named "host"' in str(
            error
        ):
            parts.append(
                "[system] `host` is a pre-injected global in Python cells, and "
                "`import host` returns that same object. This kernel has no "
                "host, so `host.*` calls are unavailable here."
            )
    # At most one sandbox hint: the install one is the more specific.
    combined = "\n".join((out, err, str(error or "")))
    sandbox_hint = _install_refusal_hint(combined) or _network_refusal_hint(combined)
    if sandbox_hint:
        parts.append(sandbox_hint)
    if not out and not err and not error:
        parts.append("(no output)")
    usage = result.get("usage") or {}
    if usage:
        parts.append(
            f"[usage wall={usage.get('wall_s')}s "
            f"cpu={usage.get('cpu_s')}s rss={usage.get('peak_rss_kb')}kb]"
        )
    return "\n".join(parts)


__all__ = [
    "ChatModel",
    "CompactionPolicy",
    "CompletionSignal",
    "KernelGenerationRecorder",
    "LiveCellOutput",
    "LocalActionExecutor",
    "RunProgress",
    "TranscriptEventSink",
    "TranscriptTurn",
    "evidence_cell_id",
    "format_observation",
]
