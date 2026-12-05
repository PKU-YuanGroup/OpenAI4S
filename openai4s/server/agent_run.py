"""Web adapters that project :class:`AgentEngine` onto gateway contracts."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from openai4s.agent.actions import (
    INCOMPLETE_CELL_NUDGE,
    MULTI_CELL_NOTE,
    NO_CODE_NUDGE,
    Action,
    CodeCell,
    FinalizeAction,
    NativeToolBatch,
    count_code_blocks,
    has_incomplete_code_block,
    is_completion_only_cell,
)
from openai4s.agent.control import (
    call_reaches_dispatcher,
    execute_native_batch,
    tool_parallel_policy,
)
from openai4s.agent.events import (
    ActionRouted,
    AgentEvent,
    OutcomeProduced,
    ReplyReceived,
    RunFinished,
    TextDelta,
    TurnStarted,
)
from openai4s.agent.finalize import (
    execute_finalize_action,
    execution_evidence,
    note_execution_evidence,
)
from openai4s.agent.models import ExecutionOutcome, ModelReply, RunState
from openai4s.agent.runtime import evidence_cell_id, format_observation
from openai4s.kernel.errors import KernelWorkerExited
from openai4s.llm.images import take_viewed_images
from openai4s.security.egress_proxy import egress_refusal_note
from openai4s.server.artifacts import figure_check_observation
from openai4s.server.cell_run import kernel_cell_death_narration
from openai4s.server.completions import (
    action_narration,
    llm_retry_notice,
    outcome_narration,
)
from openai4s.server.pipeline_wrapup import with_wrapup
from openai4s.tools import (
    MAX_TOOL_CALLS_PER_TURN,
    execute_tool_call,
    finalize_tool_batch,
    parse_fence_delimiter,
    parse_tool_calls,
    scan_fenced_blocks,
    strip_fenced_blocks,
    tool_validation_error,
)

#: H-1: one kernel death is a failed Cell the model can recover from; a run of
#: this many deaths in a row, with no Cell finishing between them, ends the turn.
MAX_CONSECUTIVE_KERNEL_DEATHS = 3

#: The line the model reads after the Cell whose kernel died. It says what the
#: Cell's own error text cannot: that the turn goes on, and what was lost.
KERNEL_DIED_NOTE = (
    "[Kernel restarted] The kernel process died while this cell ran. A fresh "
    "kernel runs the next cell: variables and imports from earlier cells are "
    "gone, so re-run the imports and reload what the next step needs. Files "
    "already written to the workspace and recorded results are unaffected; do "
    "not redo finished steps."
)

#: H-3: the first line of the observation of a Cell that ran in a different
#: kernel generation than the session's previous Cell in its language.
KERNEL_RESTARTED_NOTE = (
    "[Kernel restarted] This cell ran in a new kernel: the kernel was restarted "
    "since the previous cell, so variables and imports from earlier cells are "
    "gone unless this cell defined them again."
)


def _never_cancelled() -> bool:
    return False


def _allow_cell(_action: CodeCell) -> None:
    return None


def _env_switch_notice(exc: BaseException) -> str:
    """What the model is told when a pending environment switch failed.

    This used to interpolate ``{exc}`` and the raiser is not an author writing
    for a reader: ``apply_pending`` reaches ``_apply_pending_env`` and on to
    ``_spawn_kernel`` -> ``subprocess.Popen``, so the text is whatever the OS
    produced -- an interpreter path under someone's home, the argv of a failed
    spawn, and, when the failure came from a broker or a provider probe, a
    token. Two sinks carry it out of this process: it is appended to the
    model's message history, which goes to the provider on the next turn and
    into the exported session package, and to the observation the Timeline
    renders.

    An earlier pass sent it through ``redacted_detail`` and called that enough.
    It is not: redaction is a set of patterns and an exception message is
    arbitrary, so an ordinary English sentence, a ``/srv`` path and a command
    with no identity in it all came through every pattern intact. The message
    is not a bounded thing that happens to need scrubbing; it is unbounded, and
    the only safe amount of it to forward is none.

    What the agent needs is the *category*, not the prose: whether to try a
    different environment, re-run, or give up. The exception's class name is
    that category, it comes from the type rather than from ``__str__``, and it
    is what this returns.
    """
    from openai4s.server.errors import record_diagnostic, safe_type_name

    # Even the class name is not free text: a type created at runtime carries
    # whatever its creator put in the name, and this string goes to the model.
    kind = safe_type_name(exc)

    try:
        record_diagnostic(exc, surface="agent:pending_env")
    except Exception:  # noqa: BLE001 — a diagnostic must not break the turn
        pass
    return (
        f"pending environment switch failed ({kind}); "
        "the environment was not changed and the previous one is still active"
    )


def model_wait_retry_event(
    call_state: Any, error: BaseException, attempt: int, root_frame_id: str
) -> dict:
    """The ``model_wait`` event for a model request about to be sent again.

    ``attempts`` is how many sends this logical call may make in all, from
    its retry policy. ``reason`` is a fixed word, never the error's text:
    ``stream_timeout`` (the stream went silent), ``header_timeout`` (the
    request got no byte of a response before the read timeout; asked again
    once), ``rate_limited`` (HTTP 429), ``busy`` (any other HTTP status) or
    ``connection`` (no response at all).
    """
    from openai4s.llm.models import ResponseHeaderTimeoutError, llm_failure_code

    status = getattr(error, "status", None)
    if llm_failure_code(error) == "llm_stream_timeout":
        reason = "stream_timeout"
    elif isinstance(error, ResponseHeaderTimeoutError):
        reason = "header_timeout"
    elif status == 429:
        reason = "rate_limited"
    elif status is not None:
        reason = "busy"
    else:
        reason = "connection"
    retries = getattr(call_state, "max_retries", None)
    if not isinstance(retries, int):
        retries = int(getattr(call_state, "max_attempts", 1) or 1) - 1
    event: dict[str, Any] = {
        "type": "model_wait",
        "frame_id": root_frame_id,
        "state": "retrying",
        "attempt": max(2, int(attempt)),
        "attempts": max(int(attempt), retries + 1),
        "reason": reason,
    }
    if isinstance(status, int) and not isinstance(status, bool):
        event["status"] = status
    return event


def announce_llm_retries(
    probe: Any, send: Callable[[dict], None], root_frame_id: str, language: str
) -> None:
    """Show each transport retry of this model call in the live turn.

    ``probe`` is the ``should_cancel`` the Agent runtime hands to the provider
    call; the call's retry state rides on it. The notice is streamed only: a
    retry that then succeeds leaves nothing in the stored conversation. A
    cancelled call stays silent, because by then the stream may already belong
    to the next turn.
    """
    call_state = getattr(probe, "call_state", None)
    if call_state is None:
        return

    def on_retry(error: BaseException, attempt: int) -> None:
        if probe():
            return
        # G-59: the same moment as a structured event, so the turn's status row
        # can say "attempt 2 of 3" and why, in the UI language, rather than
        # only a prose line in the turn's language. Live only, like the notice.
        send(model_wait_retry_event(call_state, error, attempt, root_frame_id))
        send(
            {
                "type": "text_chunk",
                "frame_id": root_frame_id,
                "block_type": "text",
                "chunk": "\n\n" + llm_retry_notice(error, attempt, language) + "\n\n",
            }
        )

    call_state.on_retry = on_retry
    # G-59: the same call's streamed reasoning, as a live status line.
    call_state.on_reasoning = ReasoningSummary(send, root_frame_id, probe)


#: Longest summary line sent, and the least time between two (seconds).
REASONING_SUMMARY_CHARS = 160
REASONING_SUMMARY_INTERVAL_S = 1.0
#: How much of the reasoning stream is held to find its latest line.
_REASONING_TAIL_CHARS = 4_000
_MARKDOWN_NOISE = re.compile(r"(\*\*|__|`+|^#+\s*|^[-*]\s+)")


def latest_reasoning_line(text: str, limit: int = REASONING_SUMMARY_CHARS) -> str:
    """The line the model is thinking now, plain and at most ``limit`` chars.

    The line being written when it already says something, else the last
    complete one. A long line keeps its newest words, starting at a word.
    """
    lines = [line.strip() for line in str(text or "").splitlines()]
    current = lines[-1] if lines else ""
    if len(current) < 24:
        complete = [line for line in lines[:-1] if line]
        if complete:
            current = complete[-1]
    line = " ".join(_MARKDOWN_NOISE.sub("", current).split())
    if len(line) <= limit:
        return line
    tail = line[-(limit - 1) :]
    space = tail.find(" ")
    if 0 <= space < limit // 3:
        tail = tail[space + 1 :]
    return "…" + tail


class ReasoningSummary:
    """Turn a model call's streamed reasoning into ``model_wait`` events (G-59).

    Each event carries ``state: "thinking"`` and the latest line of what the
    model is thinking, truncated, at most one per
    ``REASONING_SUMMARY_INTERVAL_S``. Live only: nothing here is written to
    the transcript or the Action Ledger, and the hub keeps ``model_wait`` out
    of the resume buffer. A cancelled call stays silent.
    """

    def __init__(
        self,
        send: Callable[[dict], None],
        root_frame_id: str,
        cancelled: Callable[[], bool] | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        interval_s: float = REASONING_SUMMARY_INTERVAL_S,
    ) -> None:
        self.send = send
        self.root_frame_id = root_frame_id
        self.cancelled = cancelled
        self.clock = clock
        self.interval_s = interval_s
        self.text = ""
        self.last_sent: float | None = None
        self.last_line = ""

    def __call__(self, delta: str) -> None:
        if not isinstance(delta, str) or not delta:
            return
        self.text = (self.text + delta)[-_REASONING_TAIL_CHARS:]
        now = self.clock()
        if self.last_sent is not None and now - self.last_sent < self.interval_s:
            return
        line = latest_reasoning_line(self.text)
        if not line or line == self.last_line:
            return
        if self.cancelled is not None and self.cancelled():
            return
        self.last_sent = now
        self.last_line = line
        self.send(
            {
                "type": "model_wait",
                "frame_id": self.root_frame_id,
                "state": "thinking",
                "summary": line,
            }
        )


def _is_action_fence(fence_char: str, info: str) -> bool:
    """Match the fence kinds understood by the action/legacy routers."""
    return fence_char == "`" and info in {"", "python", "py", "r", "tool"}


def _public_prose_before_action(text: str) -> str:
    """Return visible prose before the first executable top-level fence.

    Documentation fences such as ``json`` are still hidden from this plain
    prose projection, but they do not seal the stream: prose following their
    closing delimiter remains public until a Python/R/legacy-tool action.
    """
    blocks = scan_fenced_blocks(text)
    cutoff = next(
        (
            block.start
            for block in blocks
            if _is_action_fence(block.fence_char, block.info)
        ),
        len(text),
    )
    return strip_fenced_blocks(text[:cutoff])


def _first_code_draft(text: str) -> tuple[str, str, bool] | None:
    """Project the first Python/R action fence, including an open live draft."""

    for block in scan_fenced_blocks(text):
        if not _is_action_fence(block.fence_char, block.info):
            continue
        # A legacy ``tool`` fence is not a Python/R draft and does not prevent
        # the real action router from selecting a later executable Cell.
        # Continue scanning so the live Notebook projection cannot drift from
        # ``route_action`` for replies that contain both forms.
        if block.fence_char != "`" or block.info == "tool":
            continue
        language = "r" if block.info == "r" else "python"
        return language, block.body, block.closed
    return None


class CodeDraftStreamer:
    """Publish one replace-in-place Notebook draft while the model writes.

    Drafts are transient UI projections, never Cells or execution records.  A
    stable ``draft_id`` lets the browser replace the last block as tokens arrive
    instead of appending a succession of broken-looking fragments.
    """

    _MAX_REPLY_CHARS = 200_000
    # Once a Cell fence is active, projecting the complete accumulated source
    # on every streamed newline makes both scanning and WebSocket traffic
    # quadratic for long scientific cells.  The initial scan remains eager so
    # a newly opened fence appears quickly; active drafts update in bounded
    # chunks and always receive one final projection at ReplyReceived.
    _INITIAL_SCAN_STEP = 128
    _SCAN_STEP = 512

    def __init__(self, send: Callable[[dict], None], root_frame_id: str, turn: int):
        self.send = send
        self.rid = root_frame_id
        self.draft_id = f"draft:{root_frame_id}:{turn}"
        self.acc = ""
        self.last_scan_at = 0
        self.last_source: str | None = None
        self.last_complete = False
        self.revision = 0
        self.active = False

    def feed(self, delta: str) -> None:
        if not delta or len(self.acc) >= self._MAX_REPLY_CHARS:
            return
        remaining = self._MAX_REPLY_CHARS - len(self.acc)
        self.acc += str(delta)[:remaining]
        distance = len(self.acc) - self.last_scan_at
        should_scan = (
            not self.active
            and ("\n" in str(delta) or distance >= self._INITIAL_SCAN_STEP)
        ) or (self.active and (distance >= self._SCAN_STEP or "```" in str(delta)))
        if should_scan:
            self._project()

    def finalize(self, content: str) -> None:
        self.acc = str(content or "")[: self._MAX_REPLY_CHARS]
        self._project()

    def clear(self, reason: str) -> None:
        if not self.active:
            return
        self.revision += 1
        self.send(
            {
                "type": "notebook_cell_draft",
                "frame_id": self.rid,
                "root_frame_id": self.rid,
                "draft_id": self.draft_id,
                "revision": self.revision,
                "status": "discarded",
                "reason": str(reason or "discarded")[:80],
            }
        )
        self.active = False

    def _project(self) -> None:
        self.last_scan_at = len(self.acc)
        draft = _first_code_draft(self.acc)
        if draft is None:
            return
        language, source, complete = draft
        if source == self.last_source and complete == self.last_complete:
            return
        self.revision += 1
        self.last_source = source
        self.last_complete = complete
        self.active = True
        self.send(
            {
                "type": "notebook_cell_draft",
                "frame_id": self.rid,
                "root_frame_id": self.rid,
                "draft_id": self.draft_id,
                "revision": self.revision,
                "language": language,
                "source": source,
                "complete": complete,
                "status": "ready" if complete else "drafting",
            }
        )


class ProseStreamer:
    """Stream narration while hiding top-level fenced blocks.

    ``before_first_action`` is enabled by the Web event adapter.  The default
    retains the older standalone helper behaviour for compatibility; actual
    user-visible Web turns never resume streaming after their first action.
    """

    def __init__(
        self,
        send: Callable[[dict], None],
        root_frame_id: str,
        *,
        before_first_action: bool = False,
    ):
        self.send = send
        self.rid = root_frame_id
        self.before_first_action = before_first_action
        self.acc = ""
        self.line_buf = ""
        self.fence_stack: list[tuple[str, int]] = []
        self.action_started = False
        self.emitted_any = False
        self.emitted = ""

    def feed(self, delta: str) -> None:
        self.acc += delta
        self.line_buf += delta
        out: list[str] = []
        while True:
            newline = self.line_buf.find("\n")
            if newline < 0:
                break
            line = self.line_buf[: newline + 1]
            self.line_buf = self.line_buf[newline + 1 :]
            delimiter = parse_fence_delimiter(line)
            if delimiter:
                fence_char, fence_length, info = delimiter
                if not self.fence_stack:
                    if _is_action_fence(fence_char, info):
                        self.action_started = True
                    self.fence_stack.append((fence_char, fence_length))
                elif (
                    fence_char != self.fence_stack[-1][0]
                    or fence_length < self.fence_stack[-1][1]
                ):
                    pass
                elif info:
                    self.fence_stack.append((fence_char, fence_length))
                else:
                    self.fence_stack.pop()
            elif not self.fence_stack and not (
                self.before_first_action and self.action_started
            ):
                out.append(line)
        self._emit_prose("".join(out))

    def _emit_prose(self, chunk: str) -> None:
        if not chunk:
            return
        self.send(
            {
                "type": "text_chunk",
                "frame_id": self.rid,
                "block_type": "text",
                "chunk": chunk,
            }
        )
        self.emitted += chunk
        self.emitted_any = True

    def finalize(self) -> None:
        target = (
            _public_prose_before_action(self.acc)
            if self.before_first_action
            else strip_fenced_blocks(self.acc)
        )
        if target.startswith(self.emitted) and len(target) > len(self.emitted):
            self._emit_prose(target[len(self.emitted) :])

    def end_paragraph(self) -> None:
        """End the reply's prose with a blank line (SYNC-13).

        The client appends consecutive text chunks to one markdown block, and
        a reply's prose often ends without a newline, so the next stored row
        ran on into it ("...in a Python cell.Now I'll run ..."). Each row is
        its own paragraph on reload; it is one live too.
        """
        if self.emitted and not self.emitted.endswith("\n\n"):
            self._emit_prose("\n" if self.emitted.endswith("\n") else "\n\n")


@dataclass
class WebEventSink:
    """Translate typed engine events to stable WebSocket/store projections."""

    send: Callable[[dict], None]
    root_frame_id: str
    assistant_visible: list[dict]
    add_usage: Callable[[dict], None]
    language: str = "en"
    narrate_actions: bool = True
    cancelled: Callable[[], bool] = _never_cancelled
    action_ledger: Any | None = None
    #: `completions.narration_paths` for this session (CHAT-4).
    local_paths: tuple[tuple[str, str], ...] = ()
    current_prose: str = field(default="", init=False)
    model_prose: str = field(default="", init=False)
    _streamer: ProseStreamer | None = field(default=None, init=False)
    _code_draft: CodeDraftStreamer | None = field(default=None, init=False)
    _current_action: Action | None = field(default=None, init=False)
    _reply_received: bool = field(default=False, init=False)
    # CHAT-4: an "I am ... first" line belongs to the run's first action only,
    # and the same status line is not said twice in a row.
    _actions_routed: int = field(default=0, init=False)
    _last_visible: str = field(default="", init=False)
    # H-4: the exit status of the Cell whose kernel just died, set by the
    # executor and read once by the next outcome narration.
    kernel_death: tuple[int | None] | None = field(default=None, init=False)
    # H-9: what to say for a Cell handed back as its recorded result.
    held_narration: str | None = field(default=None, init=False)

    def emit(self, event: AgentEvent) -> None:
        # Persist the canonical engine event before projecting it to transient
        # WebSocket/UI state.  If persistence fails, execution must not advance
        # past an unrecorded action boundary.
        if self.action_ledger is not None:
            self.action_ledger.emit(event)
        if isinstance(event, TurnStarted):
            self._reply_received = False
            self.current_prose = ""
            self.model_prose = ""
            self._current_action = None
            self._streamer = ProseStreamer(
                self.send,
                self.root_frame_id,
                before_first_action=True,
            )
            self._code_draft = CodeDraftStreamer(
                self.send,
                self.root_frame_id,
                event.turn,
            )
        elif isinstance(event, TextDelta):
            self._ensure_streamer().feed(event.text)
            if self._code_draft is not None:
                self._code_draft.feed(event.text)
        elif isinstance(event, ReplyReceived):
            self._reply_received = True
            streamer = self._ensure_streamer()
            streamer.finalize()
            streamer.end_paragraph()
            if self._code_draft is not None:
                self._code_draft.finalize(event.reply.content)
            if event.reply.usage:
                self.add_usage(event.reply.usage)
            prose = _public_prose_before_action(event.reply.content).strip()
            self.model_prose = prose
            self.current_prose = prose
            if prose:
                self._last_visible = prose
                self.assistant_visible.append(
                    {"at": int(time.time() * 1000) - 1, "text": prose}
                )
                if not streamer.emitted_any:
                    self.send(
                        {
                            "type": "text_chunk",
                            "frame_id": self.root_frame_id,
                            "block_type": "text",
                            "chunk": prose + "\n\n",
                        }
                    )
        elif isinstance(event, ActionRouted):
            self._current_action = event.action
            if self._code_draft is not None and (
                not isinstance(event.action, CodeCell)
                or is_completion_only_cell(event.action)
            ):
                self._code_draft.clear("not_executed")
            opening = self._actions_routed == 0
            self._actions_routed += 1
            if self.narrate_actions and not self.current_prose and not self.cancelled():
                self._publish(
                    action_narration(event.action, self.language, opening=opening),
                    before_action=True,
                )
        elif isinstance(event, OutcomeProduced):
            if self._code_draft is not None:
                self._code_draft.clear("action_finished")
            death, self.kernel_death = self.kernel_death, None
            held, self.held_narration = self.held_narration, None
            if held is not None and self.narrate_actions and not self.cancelled():
                self._publish(held, before_action=False)
            elif self.narrate_actions and not self.cancelled():
                self._publish(
                    (
                        kernel_cell_death_narration(death[0], self.language)
                        if death is not None
                        else outcome_narration(
                            self._current_action,
                            event.outcome,
                            self.language,
                            had_public_prose=bool(self.model_prose),
                            local_paths=self.local_paths,
                        )
                    ),
                    before_action=False,
                )
        elif isinstance(event, RunFinished):
            # A run the engine ends as soon as the model answers with the
            # cancelled no-op emits no ReplyReceived/ActionRouted for that
            # turn, so nothing above flushes the prose tail or discards a code
            # draft that was still streaming when Stop landed. Both are no-ops
            # after a turn that did route its reply.
            if self._streamer is not None:
                self._streamer.finalize()
            if self._code_draft is not None:
                self._code_draft.clear("cancelled")

    def finish_interrupted(self) -> None:
        """Keep partial public prose on reopen, without creating a runnable reply."""
        if self._streamer is not None and not self._reply_received:
            self._streamer.finalize()
            prose = _public_prose_before_action(self._streamer.acc).strip()
            if prose:
                self.assistant_visible.append(
                    {"at": int(time.time() * 1000) - 1, "text": prose}
                )
            self._reply_received = True
        if self._code_draft is not None:
            self._code_draft.clear("interrupted")

    def _ensure_streamer(self) -> ProseStreamer:
        if self._streamer is None:
            self._streamer = ProseStreamer(
                self.send,
                self.root_frame_id,
                before_first_action=True,
            )
        return self._streamer

    def _publish(self, prose: str, *, before_action: bool) -> None:
        if not prose:
            return
        self.current_prose = prose
        if prose == self._last_visible:
            return
        self._last_visible = prose
        self.assistant_visible.append(
            {
                "at": int(time.time() * 1000) - (1 if before_action else 0),
                "text": prose,
            }
        )
        self.send(
            {
                "type": "text_chunk",
                "frame_id": self.root_frame_id,
                "block_type": "text",
                # Its own paragraph, as the stored row is on reload (SYNC-13).
                "chunk": prose + "\n\n",
            }
        )


@dataclass
class EventCancellation:
    event: Any

    def cancelled(self) -> bool:
        return bool(self.event.is_set())


def _only_questions(action: Action | None) -> bool:
    """G-61: a plan turn may ask the user (``ask_user``) before it drafts."""
    return (
        isinstance(action, NativeToolBatch)
        and bool(action.calls)
        and all(call.name == "ask_user" for call in action.calls)
    )


def _only_plan_entry(action: Action | None) -> bool:
    """H-73: a reply whose one action is the ``enter_plan_mode`` call."""
    from openai4s.server.plans import ENTER_PLAN_MODE_NAME

    return (
        isinstance(action, NativeToolBatch)
        and len(action.calls) == 1
        and action.calls[0].name == ENTER_PLAN_MODE_NAME
    )


@dataclass
class WebActionExecutor:
    """Execute routed actions through the gateway's persistent session runtime."""

    dispatcher: Callable[[], Any]
    apply_pending: Callable[[], None]
    execute_cell: Callable[[CodeCell], dict]
    events: WebEventSink
    prose_nudge: str
    explore_nudge: str
    # Admission belongs immediately before a Code Cell's first side effect.
    # In particular it must precede ``apply_pending``: applying an environment
    # switch may retire or respawn a persistent worker.  Control tools and a
    # sole structured finalization deliberately bypass this gate so the lazy-
    # kernel contract remains true when the scientific profile is absent.
    admit_cell: Callable[[CodeCell], None] = _allow_cell
    native_wrapper: (
        Callable[[Any, Callable[[], tuple[str, bool]]], tuple[str, bool]] | None
    ) = None
    explore_mode: bool = False
    plan_mode: bool = False
    finalize_plan: Callable[[ModelReply, str], None] | None = None
    # H-73: switches the turn into plan mode and returns the call's result,
    # or None when no one can approve a plan here (`plans.enter_plan_turn`).
    enter_plan: Callable[[], str | None] | None = None
    cancelled: Callable[[], bool] = _never_cancelled
    tool_catalog: Any = None
    # The gateway binds this short-lived context to the session while the
    # current Engine action crosses the native-tool or kernel boundary.
    rl_context_sink: Callable[[RunState | None], None] | None = None
    # H-22: the turn's one wrap-up reminder (`PipelineWrapup.check`), asked at
    # both completion doors; it records in ``state.metadata`` that it was given.
    wrapup_check: Callable[[Any, Any], str | None] | None = None
    # H-1: kernel deaths since the last Cell that finished; one executor per turn.
    consecutive_kernel_deaths: int = field(default=0, init=False)
    # H-9: in a review follow-up, `RecordedCellGuard.check`: a Cell this session
    # already ran comes back as its recorded result instead of running again.
    rerun_guard: Callable[[CodeCell], Any] | None = None

    def execute(
        self, action: Action | None, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome:
        if self.rl_context_sink is not None:
            self.rl_context_sink(state)
        try:
            return self._execute_bound(action, reply, state)
        finally:
            if self.rl_context_sink is not None:
                self.rl_context_sink(None)

    def _execute_bound(
        self, action: Action | None, reply: ModelReply, state: RunState
    ) -> ExecutionOutcome:
        if self.cancelled():
            if isinstance(action, NativeToolBatch):
                return self._refuse_native(
                    action, "run was cancelled before execution", "cancelled"
                )
            if isinstance(action, FinalizeAction):
                return execute_finalize_action(
                    action,
                    refusal="run was cancelled before execution",
                    stop_reason="cancelled",
                )
            return ExecutionOutcome(stop_reason="cancelled")
        if (
            not self.plan_mode
            and self.enter_plan is not None
            and isinstance(action, NativeToolBatch)
            and _only_plan_entry(action)
        ):
            return self._enter_plan(action)
        if self.plan_mode and not _only_questions(action):
            return self._capture_plan(action, reply)
        if isinstance(action, FinalizeAction):
            return execute_finalize_action(
                action,
                evidence=execution_evidence(state.metadata),
                code_evidence=with_wrapup(
                    getattr(self.dispatcher(), "verify_code_evidence", None),
                    self.wrapup_check,
                    state.metadata,
                ),
                reply_content=reply.content,
            )
        if isinstance(action, NativeToolBatch):
            kwargs = {
                "cancelled": self.cancelled,
                "prepare_group": self.apply_pending,
                "parallel_policy": lambda call: tool_parallel_policy(
                    call,
                    self.tool_catalog,
                    metadata_resolver=(
                        getattr(
                            self.dispatcher(),
                            "control_tool_execution_metadata",
                            None,
                        )
                    ),
                ),
            }
            if self.tool_catalog is not None:
                kwargs["validate"] = lambda name, arguments: tool_validation_error(
                    name, arguments, self.tool_catalog
                )
            # Count executed calls, not declared or merely dispatched ones:
            # the batch answers parse/validation/limit refusals and post-cancel
            # remainders without ever invoking a tool, an unknown tool name is
            # refused before the dispatcher, and a static precheck, the
            # permission gate, an auto-budget refusal, a soft-fail result or a
            # raised dispatch all end without the work a later bullet may
            # claim. Count a call only once its dispatch reports ok, so none of
            # those can become finalize-time evidence. list.append is atomic
            # under the GIL, so the parallel read waves count safely.
            executed: list[Any] = []

            def _counted_invoke(call):
                result = self._invoke_native(call, apply_pending=False)
                if result[1] is True and call_reaches_dispatcher(
                    call.name, self.tool_catalog, call.arguments
                ):
                    executed.append(call)
                return result

            outcome = execute_native_batch(action, _counted_invoke, **kwargs)
            if executed:
                note_execution_evidence(state.metadata, tool_calls=len(executed))
            if self.cancelled():
                return outcome
            return self._apply_trailing_pending(outcome)
        if isinstance(action, CodeCell):
            held = self.rerun_guard(action) if self.rerun_guard is not None else None
            if held is not None:
                # H-9: nothing runs; the model reads the recorded result.
                self.events.held_narration = held.narration
                return self._user_observation(held.observation)
            self.admit_cell(action)
            self.apply_pending()
            # G-98: what an earlier, failed Cell viewed is not this Cell's.
            take_viewed_images(self.dispatcher())
            try:
                cell_outcome = self.execute_cell(action)
            except KernelWorkerExited as exc:
                cell_outcome = self._kernel_died(exc)
            else:
                self.consecutive_kernel_deaths = 0
            # ``execute_cell`` returns the gateway's full outcome dict; legacy
            # fakes (and any embedder) may still hand back the bare kernel
            # result, which always came from a real execution.
            if isinstance(cell_outcome, dict) and "result" in cell_outcome:
                result = cell_outcome["result"]
                executed = bool(cell_outcome.get("executed", True))
            else:
                result, executed = cell_outcome, True
            if executed:
                note_execution_evidence(state.metadata, cells=1)
            observation = format_observation(
                result,
                cell_id=evidence_cell_id(
                    self.dispatcher(),
                    result.get("id") if executed and isinstance(result, dict) else None,
                ),
            )
            refused = egress_refusal_note(
                result.get("egress_refusals") if isinstance(result, dict) else None
            )
            if refused:
                # H-63: the cell's HTTP client hid the egress proxy's 403.
                observation += "\n\n" + refused
            if isinstance(cell_outcome, dict):
                # G-99: the after-cell geometry check of the Cell's figures.
                observation += figure_check_observation(
                    cell_outcome.get("figure_checks")
                )
                if cell_outcome.get("kernel_died"):
                    observation += "\n\n" + KERNEL_DIED_NOTE
                if cell_outcome.get("kernel_restarted"):
                    # H-3: first, so it is read before an error it explains.
                    observation = KERNEL_RESTARTED_NOTE + "\n\n" + observation
            if count_code_blocks(reply.content) > 1 or has_incomplete_code_block(
                reply.content
            ):
                observation += MULTI_CELL_NOTE
            dispatcher = self.dispatcher()
            revalidate = getattr(dispatcher, "revalidate_pending_completion", None)
            post_capture_error = revalidate() if callable(revalidate) else None
            if post_capture_error:
                observation += (
                    "\n\n[Completion evidence rejected after cell capture]\n"
                    + str(post_capture_error)
                )
            completion = getattr(dispatcher, "last_output", None)
            if completion is not None and self.wrapup_check is not None:
                # H-22: the same one reminder as the finalize door; the
                # submission is withdrawn so the turn continues.
                reminder = self.wrapup_check(completion, state.metadata)
                if reminder:
                    dispatcher.last_output = None
                    completion = None
                    observation += "\n\n" + reminder
            return self._user_observation(
                observation,
                completion=completion,
                images=take_viewed_images(dispatcher),
            )
        return self._legacy_or_nudge(reply, state)

    def _kernel_died(self, exc: KernelWorkerExited) -> dict:
        """H-1: the recorded failed Cell, or the raise once deaths repeat.

        The Cell service has already persisted the Cell and its terminal
        observation before raising. Without that record (a raise from some
        other path) nothing can be handed back, so the turn fails as before.
        """
        executed = getattr(exc, "cell_execution", None)
        self.consecutive_kernel_deaths += 1
        if (
            executed is None
            or self.consecutive_kernel_deaths >= MAX_CONSECUTIVE_KERNEL_DEATHS
        ):
            # H-4: the turn's failure sentence says how many deaths ended it.
            exc.consecutive_deaths = self.consecutive_kernel_deaths  # type: ignore[attr-defined]
            raise exc
        self.events.kernel_death = (exc.exit_code,)
        return {
            "result": dict(getattr(executed, "result", None) or {}),
            "executed": True,
            "kernel_died": True,
        }

    def _capture_plan(
        self, action: Action | None, reply: ModelReply
    ) -> ExecutionOutcome:
        if self.finalize_plan is not None:
            self.finalize_plan(reply, self.events.current_prose)
        if isinstance(action, NativeToolBatch):
            return self._refuse_native(
                action, "tools are disabled in plan mode", "plan"
            )
        if isinstance(action, FinalizeAction):
            return execute_finalize_action(
                action,
                refusal="structured finalization is disabled in plan mode",
                stop_reason="plan",
            )
        return ExecutionOutcome(stop_reason="plan")

    def _enter_plan(self, action: NativeToolBatch) -> ExecutionOutcome:
        """H-73: the sole ``enter_plan_mode`` call, answered here.

        Accepted, the rest of the turn is a plan turn: the next reply is
        captured as the draft (``_capture_plan``), and the gateway offers
        only what the Plan-first switch offers. Refused, the model carries on
        with the task.
        """
        assert self.enter_plan is not None
        call = action.calls[0]
        text = self.enter_plan()
        if text is None:
            content = (
                f"[Tool error] {call.name}: no one can approve a plan in this "
                "run; carry on with the task"
            )
        else:
            content = text
            self.plan_mode = True
            # A plan turn narrates nothing (see the gateway's WebEventSink).
            self.events.narrate_actions = False
        message: dict[str, Any] = {
            "role": "tool",
            "tool_call_id": call.id,
            "wire_id": call.wire_id,
            "name": call.name,
            "content": content,
        }
        if text is None:
            message["is_error"] = True
        return ExecutionOutcome(
            (message,), observation=finalize_tool_batch([content], 1, [])
        )

    @staticmethod
    def _refuse_native(
        action: NativeToolBatch, reason: str, stop_reason: str
    ) -> ExecutionOutcome:
        # Cancellation and plan mode happen *before* execution.  Close the
        # provider-native batch with one canonical result per declaration, but
        # do not run ordinary argument/schema validation: no tool was eligible
        # to execute, and a validation error would incorrectly hide the real
        # terminal reason (and make plan/cancel replay misleading).
        parts: list[str] = []
        history: list[dict] = []
        for call in action.calls:
            text = f"[Tool error] {call.name or '<unnamed>'}: {reason}"
            parts.append(text)
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "wire_id": call.wire_id,
                    "name": call.name,
                    "content": text,
                    "is_error": True,
                }
            )
        return ExecutionOutcome(
            tuple(history),
            observation=finalize_tool_batch(parts, len(action.calls), []),
            stop_reason=stop_reason,
        )

    def _invoke_native(self, call, *, apply_pending: bool = True) -> tuple[str, bool]:
        if apply_pending:
            self.apply_pending()
        payload = (
            {"name": call.name, "arguments": call.arguments}
            if hasattr(call, "name")
            else call
        )

        def invoke() -> tuple[str, bool]:
            if self.tool_catalog is None:
                return execute_tool_call(self.dispatcher(), payload)
            return execute_tool_call(self.dispatcher(), payload, self.tool_catalog)

        return self.native_wrapper(call, invoke) if self.native_wrapper else invoke()

    def _apply_trailing_pending(self, outcome: ExecutionOutcome) -> ExecutionOutcome:
        try:
            self.apply_pending()
            return outcome
        except Exception as exc:  # noqa: BLE001 — keep native history replayable
            notice = f"[Tool error] {_env_switch_notice(exc)}"
            history = [dict(message) for message in outcome.history_messages]
            if history:
                target = next(
                    (
                        index
                        for index in range(len(history) - 1, -1, -1)
                        if not history[index].get("is_error")
                    ),
                    len(history) - 1,
                )
                history[target]["content"] += "\n" + notice
                history[target]["is_error"] = True
            observation = str(outcome.observation or "") + "\n" + notice
            return ExecutionOutcome(tuple(history), observation=observation)

    def _legacy_or_nudge(self, reply: ModelReply, state: RunState) -> ExecutionOutcome:
        if self.tool_catalog is None:
            calls, errors = parse_tool_calls(reply.content)
        else:
            calls, errors = parse_tool_calls(reply.content, self.tool_catalog)
        if calls or errors:
            parts: list[str] = []
            executed = 0
            for call in calls[:MAX_TOOL_CALLS_PER_TURN]:
                if self.cancelled():
                    errors.append("remaining legacy tool calls skipped: cancelled")
                    break
                try:
                    text, ok = self._invoke_native(call)
                except Exception as exc:  # noqa: BLE001
                    errors.append(_env_switch_notice(exc))
                    break
                parts.append(text)
                # Count only calls that ran ok: an unknown name or invalid
                # arguments are refused before the dispatcher, and a precheck
                # block, a permission denial or a soft-fail result executed
                # nothing, so none may back an execution-shaped finalize.
                if ok is True and call_reaches_dispatcher(
                    (call or {}).get("name"),
                    self.tool_catalog,
                    (call or {}).get("arguments"),
                ):
                    executed += 1
            if executed:
                note_execution_evidence(state.metadata, tool_calls=executed)
            if not self.cancelled():
                try:
                    self.apply_pending()
                except Exception as exc:  # noqa: BLE001
                    errors.append(_env_switch_notice(exc))
            observation = finalize_tool_batch(parts, len(calls), errors)
        elif has_incomplete_code_block(reply.content):
            observation = INCOMPLETE_CELL_NUDGE
        elif self.events.current_prose:
            observation = self.explore_nudge if self.explore_mode else self.prose_nudge
        else:
            observation = NO_CODE_NUDGE
        return self._user_observation(observation)

    @staticmethod
    def _user_observation(
        observation: str,
        *,
        completion: Any = None,
        images: list[dict] | None = None,
    ) -> ExecutionOutcome:
        message: dict[str, Any] = {"role": "user", "content": observation}
        if images:
            # G-98: references only; the model request reads the pixels.
            message["images"] = [dict(ref) for ref in images]
        return ExecutionOutcome(
            (message,),
            observation=observation,
            completion=completion,
        )


__all__ = [
    "CodeDraftStreamer",
    "EventCancellation",
    "ProseStreamer",
    "ReasoningSummary",
    "latest_reasoning_line",
    "WebActionExecutor",
    "announce_llm_retries",
    "model_wait_retry_event",
    "WebEventSink",
]
