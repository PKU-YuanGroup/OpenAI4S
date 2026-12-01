"""Fast contract tests for the Web adapters around the pure agent engine."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openai4s.agent.actions import (
    MULTI_CELL_NOTE,
    NO_CODE_NUDGE,
    CodeCell,
    NativeToolBatch,
    NativeToolCall,
)
from openai4s.agent.events import (
    ActionRouted,
    OutcomeProduced,
    ReplyReceived,
    TextDelta,
    TurnStarted,
)
from openai4s.agent.models import ExecutionOutcome, ModelReply, RunState
from openai4s.server import agent_run
from openai4s.server.agent_run import (
    CodeDraftStreamer,
    ProseStreamer,
    WebActionExecutor,
    WebEventSink,
)


def _native_call(
    index: int,
    *,
    name: str = "list_dir",
    wire_id: str | None = None,
    arguments: dict | None = None,
) -> NativeToolCall:
    return NativeToolCall(
        id=f"call-{index}",
        wire_id=wire_id,
        name=name,
        ordinal=index,
        raw_arguments="{}",
        arguments={} if arguments is None else arguments,
        provider_meta={"provider": "test"},
    )


def _event_sink(*, send=None, visible=None, usage=None) -> WebEventSink:
    sent = [] if send is None else send
    shown = [] if visible is None else visible
    used = [] if usage is None else usage
    return WebEventSink(
        sent.append,
        "frame-1",
        shown,
        used.append,
    )


def _executor(
    dispatcher,
    *,
    events=None,
    apply_pending=None,
    execute_cell=None,
    **overrides,
) -> WebActionExecutor:
    return WebActionExecutor(
        dispatcher=lambda: dispatcher,
        apply_pending=apply_pending or (lambda: None),
        execute_cell=execute_cell
        or (lambda action: {"stdout": "", "stderr": "", "error": None}),
        events=events or _event_sink(),
        prose_nudge="submit-nudge",
        explore_nudge="explore-nudge",
        **overrides,
    )


def test_prose_streamer_hides_nested_fences_across_delta_boundaries():
    sent = []
    streamer = ProseStreamer(sent.append, "frame-1")
    reply = (
        "Before.\n"
        "````python\n"
        "readme = '''\n"
        "```tool\n"
        '{"name":"list_dir","arguments":{}}\n'
        "```\n"
        "'''\n"
        "print(readme)\n"
        "````\n"
        "After."
    )

    for start, end in ((0, 13), (13, 31), (31, 67), (67, len(reply))):
        streamer.feed(reply[start:end])
    streamer.finalize()

    assert "".join(event["chunk"] for event in sent) == "Before.\nAfter."
    assert all(
        event
        == {
            "type": "text_chunk",
            "frame_id": "frame-1",
            "block_type": "text",
            "chunk": event["chunk"],
        }
        for event in sent
    )
    assert all("list_dir" not in event["chunk"] for event in sent)


def test_web_event_sink_streams_visible_prose_records_usage_and_visible_block():
    sent = []
    visible = []
    usage = []
    sink = _event_sink(send=sent, visible=visible, usage=usage)
    content = "Visible.\n```python\nprint('hidden')\n```\n"

    sink.emit(TurnStarted(turn=0))
    sink.emit(TextDelta("Visible.\n```python\n", turn=0))
    sink.emit(TextDelta("print('hidden')\n```\n", turn=0))
    reply = ModelReply(
        content=content,
        usage={"prompt_tokens": 11, "completion_tokens": 7},
    )
    sink.emit(ReplyReceived(reply, turn=0))

    assert [event["chunk"] for event in sent if event["type"] == "text_chunk"] == [
        "Visible.\n",
        "\n",
    ]
    drafts = [event for event in sent if event["type"] == "notebook_cell_draft"]
    assert drafts[-1]["source"] == "print('hidden')\n"
    assert drafts[-1]["complete"] is True
    assert drafts[-1]["status"] == "ready"
    assert sink.current_prose == "Visible."
    assert len(visible) == 1
    assert visible[0]["text"] == "Visible."
    assert isinstance(visible[0]["at"], int)
    assert usage == [{"prompt_tokens": 11, "completion_tokens": 7}]


def test_web_event_sink_falls_back_when_provider_emits_no_deltas():
    sent = []
    visible = []
    usage = []
    sink = _event_sink(send=sent, visible=visible, usage=usage)
    reply = ModelReply(
        content="Blocking reply.\n```r\nprint(1)\n```",
        usage={"prompt_tokens": 3},
    )

    sink.emit(TurnStarted(turn=2))
    sink.emit(ReplyReceived(reply, turn=2))

    assert [event for event in sent if event["type"] == "text_chunk"] == [
        {
            "type": "text_chunk",
            "frame_id": "frame-1",
            "block_type": "text",
            "chunk": "Blocking reply.\n\n",
        }
    ]
    assert [block["text"] for block in visible] == ["Blocking reply."]
    assert usage == [{"prompt_tokens": 3}]


def test_code_draft_streamer_replaces_one_transient_block_and_can_clear_it():
    sent = []
    draft = CodeDraftStreamer(sent.append, "frame-1", 7)

    draft.feed("Working.\n```python\nvalue =")
    draft.feed(" 4")
    draft.feed("2\n")
    draft.feed("```\n")
    draft.clear("executed")

    updates = [event for event in sent if event["type"] == "notebook_cell_draft"]
    assert {event["draft_id"] for event in updates} == {"draft:frame-1:7"}
    assert [event["revision"] for event in updates] == sorted(
        event["revision"] for event in updates
    )
    assert updates[-2]["source"] == "value = 42\n"
    assert updates[-2]["status"] == "ready"
    assert updates[-1]["status"] == "discarded"


def test_code_draft_streamer_throttles_long_multiline_cells():
    sent = []
    draft = CodeDraftStreamer(sent.append, "frame-1", 8)

    draft.feed("```python\n")
    for index in range(400):
        draft.feed(f"value_{index} = {index}\n")
    draft.finalize(draft.acc + "```\n")

    updates = [event for event in sent if event["type"] == "notebook_cell_draft"]
    assert updates[-1]["complete"] is True
    assert "value_399 = 399" in updates[-1]["source"]
    # Updating once per streamed line would make total scan and payload volume
    # quadratic.  The exact count is intentionally loose around the byte step.
    assert len(updates) < 30


def test_code_draft_skips_legacy_tool_fence_and_tracks_later_python_cell():
    sent = []
    draft = CodeDraftStreamer(sent.append, "frame-1", 9)
    content = (
        "```tool\n"
        '{"name":"list_dir","arguments":{"path":"."}}\n'
        "```\n"
        "```python\nprint('real cell')\n```\n"
    )

    draft.finalize(content)

    updates = [event for event in sent if event["type"] == "notebook_cell_draft"]
    assert len(updates) == 1
    assert updates[0]["language"] == "python"
    assert updates[0]["source"] == "print('real cell')\n"
    assert updates[0]["complete"] is True


def test_unclosed_model_code_is_visible_only_as_a_discardable_draft():
    sent = []
    sink = _event_sink(send=sent)

    sink.emit(TurnStarted(turn=3))
    sink.emit(TextDelta("```python\nvalue = call(\n", turn=3))
    reply = ModelReply(content="```python\nvalue = call(\n")
    sink.emit(ReplyReceived(reply, turn=3))
    sink.emit(ActionRouted(None, turn=3))

    drafts = [event for event in sent if event["type"] == "notebook_cell_draft"]
    assert any(event.get("status") == "drafting" for event in drafts)
    assert drafts[-1]["status"] == "discarded"


def test_completion_only_cell_draft_is_cleared_before_hidden_execution():
    sent = []
    sink = _event_sink(send=sent)
    content = (
        "```python\n"
        "host.submit_output({'summary': 'done'}, ['Completed it'])\n"
        "```"
    )
    action = CodeCell(
        "python",
        "host.submit_output({'summary': 'done'}, ['Completed it'])\n",
    )

    sink.emit(TurnStarted(turn=4))
    sink.emit(ReplyReceived(ModelReply(content=content), turn=4))
    sink.emit(ActionRouted(action, turn=4))

    drafts = [event for event in sent if event["type"] == "notebook_cell_draft"]
    assert drafts[0]["status"] == "ready"
    assert drafts[-1]["status"] == "discarded"
    assert drafts[-1]["reason"] == "not_executed"


def test_web_event_sink_narrates_tool_only_action_without_leaking_arguments():
    sent = []
    visible = []
    sink = WebEventSink(
        sent.append,
        "frame-1",
        visible,
        lambda usage: None,
        language="zh",
    )
    action = NativeToolBatch(
        (_native_call(0, name="web_search", arguments={"query": "private"}),)
    )

    sink.emit(TurnStarted(turn=0))
    sink.emit(ReplyReceived(ModelReply(content="", tool_calls=action.calls), turn=0))
    sink.emit(ActionRouted(action, turn=0))

    assert len(sent) == 1
    assert sent[0]["block_type"] == "text"
    assert "检索" in sent[0]["chunk"]
    assert "private" not in sent[0]["chunk"]
    assert [block["text"] for block in visible] == [sink.current_prose]
    assert sink.model_prose == ""


def test_web_event_sink_does_not_duplicate_real_prose_at_action_boundary():
    sent = []
    visible = []
    sink = _event_sink(send=sent, visible=visible)
    action = CodeCell("python", "print(42)")

    sink.emit(TurnStarted(turn=0))
    sink.emit(ReplyReceived(ModelReply(content="I will compute it."), turn=0))
    sink.emit(ActionRouted(action, turn=0))

    assert [event["chunk"] for event in sent] == ["I will compute it.\n\n"]
    assert [block["text"] for block in visible] == ["I will compute it."]


def test_web_event_sink_adds_real_post_cell_status_after_intent_prose():
    sent = []
    visible = []
    sink = _event_sink(send=sent, visible=visible)
    action = CodeCell("python", "print(42)\n")
    reply = ModelReply(content="I will compute it.\n```python\nprint(42)\n```")

    sink.emit(TurnStarted(turn=0))
    sink.emit(ReplyReceived(reply, turn=0))
    sink.emit(ActionRouted(action, turn=0))
    sink.emit(
        OutcomeProduced(
            ExecutionOutcome(observation="[Observation]\nstdout:\n42"), turn=0
        )
    )

    assert [block["text"] for block in visible][0] == "I will compute it."
    assert "```text\n42\n```" in visible[-1]["text"]
    assert [event["chunk"] for event in sent if event["type"] == "text_chunk"] == [
        "I will compute it.\n\n",
        "The cell finished. Output:\n```text\n42\n```\n\n",
    ]


def test_each_stored_row_is_its_own_paragraph_live():
    """SYNC-13: the client appends text chunks to one markdown block, and a
    reply's prose often ends without a newline, so live showed "...in a Python
    cell.Now I'll run the audit..." as one paragraph where a reload showed the
    two stored rows as two."""
    sent = []
    visible = []
    sink = _event_sink(send=sent, visible=visible)

    sink.emit(TurnStarted(turn=0))
    sink.emit(TextDelta("Now I'll run the structural audit in a Python cell.", turn=0))
    sink.emit(
        ReplyReceived(
            ModelReply(content="Now I'll run the structural audit in a Python cell."),
            turn=0,
        )
    )
    sink.emit(TurnStarted(turn=1))
    reply = "Now I'll run the audit as a Python cell.\n```python\nprint(1)\n```"
    sink.emit(TextDelta(reply, turn=1))
    sink.emit(ReplyReceived(ModelReply(content=reply), turn=1))
    sink.emit(ActionRouted(CodeCell("python", "print(1)\n"), turn=1))
    sink.emit(
        OutcomeProduced(
            ExecutionOutcome(observation="[Observation]\nstdout:\n1"), turn=1
        )
    )

    live = "".join(e["chunk"] for e in sent if e["type"] == "text_chunk")
    rows = [block["text"] for block in visible]
    assert len(rows) == 3
    # Every row the reload renders as a paragraph is one live: the text before
    # the next row ends in a blank line.
    for row in rows[:-1]:
        assert row + "\n\n" in live, (row, live)
    assert "cell.Now" not in live


def test_web_event_sink_shortens_this_sessions_paths_in_the_post_cell_status():
    """CHAT-4 follow-up: the gateway hands the sink this session's workspace
    and data directory; the status line under a cell shows them relative."""
    visible = []
    sink = WebEventSink(
        [].append,
        "frame-1",
        visible,
        lambda usage: None,
        local_paths=(
            ("/srv/lab/data/agent-workspaces/f-1", "."),
            ("/srv/lab/data", "<data_dir>"),
        ),
    )
    action = CodeCell("python", "print(open('out.txt').name)\n")
    sink.emit(TurnStarted(turn=0))
    sink.emit(ReplyReceived(ModelReply(content=""), turn=0))
    sink.emit(ActionRouted(action, turn=0))
    sink.emit(
        OutcomeProduced(
            ExecutionOutcome(
                observation="[Observation]\nstdout:\n"
                "/srv/lab/data/agent-workspaces/f-1/out.txt\n"
                "/srv/lab/data/artifacts/v-1__out.txt"
            ),
            turn=0,
        )
    )

    assert visible[-1]["text"] == (
        "The cell finished. Output:\n```text\n./out.txt\n"
        "<data_dir>/artifacts/v-1__out.txt\n```"
    )


def test_web_event_sink_says_a_status_line_once_and_opens_only_once():
    """CHAT-4: three identical tool calls produced the same canned sentence
    back to back, and "I am inspecting ... before continuing" came back in the
    middle of a run as if it were starting again."""
    sent = []
    visible = []
    sink = WebEventSink(
        sent.append, "frame-1", visible, lambda usage: None, language="zh"
    )

    def tool_turn(turn: int, name: str) -> None:
        action = NativeToolBatch((_native_call(turn, name=name),))
        sink.emit(TurnStarted(turn=turn))
        sink.emit(
            ReplyReceived(ModelReply(content="", tool_calls=action.calls), turn=turn)
        )
        sink.emit(ActionRouted(action, turn=turn))
        sink.emit(OutcomeProduced(ExecutionOutcome(observation="ok"), turn=turn))

    for turn in range(3):
        tool_turn(turn, "query")
    texts = [block["text"] for block in visible]
    assert texts == ["我正在执行下一步，并会把关键结果反馈在对话中。"]
    assert len([event for event in sent if event["type"] == "text_chunk"]) == 1

    tool_turn(3, "read_text_file")
    tool_turn(4, "query")
    texts = [block["text"] for block in visible]
    # Not the run's first action, so no "先…再…" opener; and a line that comes
    # back after a different one is said again.
    assert texts[1] == "我正在查看相关文件和数据。"
    assert texts[2] == texts[0] and len(texts) == 3

    opener = WebEventSink([].append, "frame-2", [], lambda usage: None, language="zh")
    action = NativeToolBatch((_native_call(0, name="read_text_file"),))
    opener.emit(TurnStarted(turn=0))
    opener.emit(ReplyReceived(ModelReply(content="", tool_calls=action.calls), turn=0))
    opener.emit(ActionRouted(action, turn=0))
    assert opener.current_prose.startswith("我先检查相关文件和数据")


def test_native_batch_returns_canonical_tool_history_and_never_completes(
    monkeypatch,
):
    dispatcher = SimpleNamespace(last_output={"stale": "not completion"})
    applied = []
    invoked = []

    def fake_execute(current_dispatcher, call):
        invoked.append((current_dispatcher, call))
        return f"result:{call['name']}", True

    monkeypatch.setattr(agent_run, "execute_tool_call", fake_execute)
    executor = _executor(
        dispatcher,
        apply_pending=lambda: applied.append("apply"),
    )
    calls = (
        _native_call(0, wire_id=None, arguments={"path": "."}),
        _native_call(
            1,
            name="web_search",
            wire_id="wire-1",
            arguments={"query": "ATP"},
        ),
    )

    outcome = executor.execute(
        NativeToolBatch(calls),
        ModelReply(tool_calls=calls),
        RunState([]),
    )

    assert list(outcome.history_messages) == [
        {
            "role": "tool",
            "tool_call_id": "call-0",
            "wire_id": None,
            "name": "list_dir",
            "content": "result:list_dir",
            "is_error": False,
        },
        {
            "role": "tool",
            "tool_call_id": "call-1",
            "wire_id": "wire-1",
            "name": "web_search",
            "content": "result:web_search",
            "is_error": False,
        },
    ]
    assert [call for _, call in invoked] == [
        {"name": "list_dir", "arguments": {"path": "."}},
        {"name": "web_search", "arguments": {"query": "ATP"}},
    ]
    assert all(current is dispatcher for current, _ in invoked)
    # One preparation for the parallel read-only wave, then the trailing
    # environment application check.
    assert applied == ["apply", "apply"]
    assert outcome.completion is None
    assert outcome.stop_reason is None


def test_web_action_executor_scopes_rl_context_sink_to_one_action():
    seen = []
    dispatcher = SimpleNamespace(last_output=None)
    executor = _executor(
        dispatcher,
        rl_context_sink=lambda state: seen.append(state),
    )
    state = RunState([])

    executor.execute(None, ModelReply(content="plain prose"), state)

    assert seen == [state, None]


def test_code_action_is_the_only_path_that_reads_submit_completion():
    dispatcher = SimpleNamespace(last_output=None)
    submitted = {
        "output": {"answer": 42},
        "completion_bullets": ["computed"],
    }
    executed = []

    def execute_cell(action):
        executed.append(action.code)
        if "submit_output" in action.code:
            dispatcher.last_output = submitted
        return {"stdout": "42\n", "stderr": "", "error": None, "usage": {}}

    executor = _executor(dispatcher, execute_cell=execute_cell)
    first = executor.execute(
        CodeCell("python", "print(6 * 7)\n"),
        ModelReply(content="```python\nprint(6 * 7)\n```"),
        RunState([]),
    )
    second = executor.execute(
        CodeCell("python", "host.submit_output(...)\n"),
        ModelReply(content="```python\nhost.submit_output(...)\n```"),
        RunState([]),
    )

    assert first.completion is None
    assert second.completion is submitted
    assert second.stop_reason is None
    assert executed == ["print(6 * 7)\n", "host.submit_output(...)\n"]


def test_web_revalidates_mid_cell_completion_after_gateway_capture():
    dispatcher = SimpleNamespace(last_output=None)
    submitted = {"output": {"answer": 42}, "completion_bullets": ["Computed it"]}
    order = []

    def execute_cell(_action):
        order.append("capture")
        dispatcher.last_output = submitted
        return {"stdout": "42\n", "stderr": "", "error": None, "usage": {}}

    def revalidate():
        order.append("revalidate")
        dispatcher.last_output = None
        return "verified source bytes changed after submission"

    dispatcher.revalidate_pending_completion = revalidate
    outcome = _executor(dispatcher, execute_cell=execute_cell).execute(
        CodeCell("python", "host.submit_output(...); mutate_source()\n"),
        ModelReply(content="```python\nhost.submit_output(...)\n```"),
        RunState([]),
    )

    assert order == ["capture", "revalidate"]
    assert outcome.completion is None
    assert "rejected after cell capture" in outcome.observation
    assert "source bytes changed" in outcome.observation


def test_code_action_executes_one_cell_and_warns_about_later_cells():
    dispatcher = SimpleNamespace(last_output=None)
    executed = []
    executor = _executor(
        dispatcher,
        execute_cell=lambda action: (
            executed.append(action.code)
            or {"stdout": "first\n", "stderr": "", "error": None, "usage": {}}
        ),
    )
    reply = ModelReply(
        content=("```python\nprint('first')\n```\n" "```python\nprint('second')\n```")
    )

    outcome = executor.execute(
        CodeCell("python", "print('first')\n"), reply, RunState([])
    )

    assert executed == ["print('first')\n"]
    assert "stdout:\nfirst" in outcome.observation
    assert MULTI_CELL_NOTE in outcome.observation
    assert outcome.history_messages == (
        {"role": "user", "content": outcome.observation},
    )


def test_cell_admission_precedes_pending_environment_and_execution():
    order = []

    def refuse(action):
        order.append(("admit", action.language))
        raise RuntimeError("environment not ready")

    executor = _executor(
        SimpleNamespace(last_output=None),
        admit_cell=refuse,
        apply_pending=lambda: order.append(("apply", None)),
        execute_cell=lambda action: order.append(("execute", action.language)),
    )

    with pytest.raises(RuntimeError, match="environment not ready"):
        executor.execute(
            CodeCell("python", "print(42)\n"),
            ModelReply(content="```python\nprint(42)\n```"),
            RunState([]),
        )

    assert order == [("admit", "python")]


def test_code_action_warns_when_a_complete_cell_has_an_incomplete_tail():
    executed = []
    executor = _executor(
        SimpleNamespace(last_output=None),
        execute_cell=lambda action: (
            executed.append(action.code)
            or {"stdout": "first\n", "stderr": "", "error": None, "usage": {}}
        ),
    )
    reply = ModelReply(
        content=("```python\nprint('first')\n```\n" "```python\nresult = unfinished(\n")
    )

    outcome = executor.execute(
        CodeCell("python", "print('first')\n"), reply, RunState([])
    )

    assert executed == ["print('first')\n"]
    assert MULTI_CELL_NOTE in outcome.observation


def test_legacy_fenced_tool_still_executes_and_returns_user_observation(monkeypatch):
    dispatcher = SimpleNamespace(last_output=None)
    applied = []
    invoked = []

    def fake_execute(current_dispatcher, call):
        invoked.append((current_dispatcher, call))
        return "legacy result", True

    monkeypatch.setattr(agent_run, "execute_tool_call", fake_execute)
    executor = _executor(
        dispatcher,
        apply_pending=lambda: applied.append("apply"),
    )
    reply = ModelReply(
        content=("```tool\n" '{"name":"list_dir","arguments":{"path":"."}}\n' "```")
    )

    outcome = executor.execute(None, reply, RunState([]))

    assert invoked == [(dispatcher, {"name": "list_dir", "arguments": {"path": "."}})]
    assert applied == ["apply", "apply"]
    assert "legacy result" in outcome.observation
    assert outcome.history_messages == (
        {"role": "user", "content": outcome.observation},
    )


@pytest.mark.parametrize(
    ("explore_mode", "expected"),
    [(False, "submit-nudge"), (True, "explore-nudge")],
)
def test_prose_only_reply_uses_normal_or_explore_nudge(explore_mode, expected):
    events = _event_sink()
    events.current_prose = "A prose-only conclusion"
    executor = _executor(
        SimpleNamespace(last_output=None),
        events=events,
        explore_mode=explore_mode,
    )

    outcome = executor.execute(
        None, ModelReply(content="A prose-only conclusion"), RunState([])
    )

    assert outcome.observation == expected
    assert outcome.history_messages == ({"role": "user", "content": expected},)


def test_empty_reply_uses_no_code_nudge():
    outcome = _executor(SimpleNamespace(last_output=None)).execute(
        None, ModelReply(content=""), RunState([])
    )

    assert outcome.observation == NO_CODE_NUDGE


def test_web_incomplete_cell_requests_full_replacement_without_execution():
    executed = []
    outcome = _executor(
        SimpleNamespace(last_output=None),
        execute_cell=lambda action: executed.append(action),
    ).execute(
        None,
        ModelReply(content="```python\nresult = call(\n"),
        RunState([]),
    )

    assert outcome.observation == agent_run.INCOMPLETE_CELL_NUDGE
    assert executed == []


def test_plan_mode_refuses_native_calls_without_executing_and_closes_history(
    monkeypatch,
):
    calls = (
        _native_call(0, wire_id="wire-0"),
        _native_call(1, name="web_search", wire_id=None),
    )
    reply = ModelReply(content="Plan prose", tool_calls=calls)
    finalized = []
    events = _event_sink()
    events.current_prose = "Plan prose"

    def unexpected(*args, **kwargs):
        raise AssertionError(f"plan mode executed an action: {args!r} {kwargs!r}")

    monkeypatch.setattr(agent_run, "execute_tool_call", unexpected)
    executor = _executor(
        SimpleNamespace(last_output=None),
        events=events,
        apply_pending=unexpected,
        execute_cell=unexpected,
        plan_mode=True,
        finalize_plan=lambda actual_reply, prose: finalized.append(
            (actual_reply, prose)
        ),
    )

    outcome = executor.execute(NativeToolBatch(calls), reply, RunState([]))

    assert finalized == [(reply, "Plan prose")]
    assert outcome.stop_reason == "plan"
    assert outcome.completion is None
    assert [message["tool_call_id"] for message in outcome.history_messages] == [
        "call-0",
        "call-1",
    ]
    assert [message["wire_id"] for message in outcome.history_messages] == [
        "wire-0",
        None,
    ]
    assert all(message["role"] == "tool" for message in outcome.history_messages)
    assert all(message["is_error"] is True for message in outcome.history_messages)
    assert all(
        "tools are disabled in plan mode" in message["content"]
        for message in outcome.history_messages
    )


def test_trailing_environment_failure_is_returned_without_dangling_history(
    monkeypatch,
):
    calls = (
        _native_call(0),
        _native_call(1, name="env_use", arguments={"name": "base"}),
    )
    apply_count = 0

    def apply_pending():
        nonlocal apply_count
        apply_count += 1
        if apply_count == 3:
            raise RuntimeError("spawn failed")

    monkeypatch.setattr(agent_run, "execute_tool_call", lambda *args: ("ok", True))
    executor = _executor(
        SimpleNamespace(last_output=None),
        apply_pending=apply_pending,
    )

    outcome = executor.execute(
        NativeToolBatch(calls), ModelReply(tool_calls=calls), RunState([])
    )

    assert len(outcome.history_messages) == 2
    assert "pending environment switch failed" in outcome.observation
    assert any(message["is_error"] for message in outcome.history_messages)
    # The class, not the message. This used to require `"spawn failed"` -- the
    # exception's own text -- in the history that is sent to the provider on
    # the next turn and exported in the session package.
    assert "RuntimeError" in outcome.history_messages[-1]["content"]
    assert "spawn failed" not in outcome.history_messages[-1]["content"]


def test_cancelled_run_stops_before_plan_or_action(monkeypatch):
    calls = (_native_call(0, wire_id="wire-0"),)

    def unexpected(*args, **kwargs):
        raise AssertionError(f"cancelled run executed work: {args!r} {kwargs!r}")

    monkeypatch.setattr(agent_run, "execute_tool_call", unexpected)
    executor = _executor(
        SimpleNamespace(last_output=None),
        apply_pending=unexpected,
        execute_cell=unexpected,
        plan_mode=True,
        finalize_plan=unexpected,
        cancelled=lambda: True,
    )

    outcome = executor.execute(
        NativeToolBatch(calls),
        ModelReply(tool_calls=calls),
        RunState([]),
    )

    assert outcome.stop_reason == "cancelled"
    assert outcome.completion is None
    assert len(outcome.history_messages) == 1
    assert outcome.history_messages[0]["tool_call_id"] == "call-0"
    assert outcome.history_messages[0]["is_error"] is True
    assert "cancelled before execution" in outcome.history_messages[0]["content"]


# --------------------------------------------------------------------------
# a failed environment switch is not a channel for what raised it
# --------------------------------------------------------------------------

# Same three canaries plan item 16 plants. Built here so no substring of this
# source is itself credential-shaped.
_ENV_KEY = "canary-live-" + "2b9e07f4a6c8d135e2f9b04a"
_ENV_HOME = "/Users/canary/miniconda3/envs/proteomics/bin/python"


class _EnvSwitchExploded(FileNotFoundError):
    """What `apply_pending` really raises.

    `_apply_pending_env` reaches `_spawn_kernel` -> `subprocess.Popen`, so the
    exception is whatever the OS produced: an interpreter path under someone's
    home, and, when the failure came from a broker or a provider probe, a
    token. Nothing authored it for a reader.
    """

    def __init__(self) -> None:
        super().__init__(
            f"[Errno 2] No such file or directory: {_ENV_HOME!r} " f"(token {_ENV_KEY})"
        )


def _assert_env_failure_is_reported_but_not_quoted(text: str) -> None:
    blob = str(text)
    assert "pending environment switch failed" in blob, blob
    # The agent still learns the shape of the failure, so it can react.
    assert "FileNotFoundError" in blob or "_EnvSwitchExploded" in blob, blob
    assert _ENV_KEY not in blob, blob
    assert "/Users/canary" not in blob, blob


def test_a_trailing_env_switch_failure_does_not_quote_the_exception(monkeypatch):
    """The notice is appended to the model's history AND to the observation.

    Both leave this process: the history is sent to the provider on the next
    turn and persisted into the session package the user exports. `{exc}` here
    is unknown provenance -- the raiser is `subprocess.Popen` by way of
    `_spawn_kernel`, not an author writing for a reader.
    """
    dispatcher = SimpleNamespace(last_output=None)
    monkeypatch.setattr(
        agent_run, "execute_tool_call", lambda *a, **k: ("tool ok", True)
    )
    calls = (_native_call(0, wire_id=None, arguments={"path": "."}),)
    seen: list[int] = []

    def apply_pending() -> None:
        # `prepare_group` calls this before the batch; the trailing call is the
        # one under test, so only the second raises.
        seen.append(1)
        if len(seen) > 1:
            raise _EnvSwitchExploded()

    executor = _executor(dispatcher, apply_pending=apply_pending)
    outcome = executor.execute(
        NativeToolBatch(calls), ModelReply(tool_calls=calls), RunState([])
    )

    _assert_env_failure_is_reported_but_not_quoted(outcome.observation)
    _assert_env_failure_is_reported_but_not_quoted(
        "\n".join(str(m.get("content", "")) for m in outcome.history_messages)
    )


def test_a_legacy_env_switch_failure_does_not_quote_the_exception(monkeypatch):
    """The other two sites, on the legacy path, reached the same way."""
    dispatcher = SimpleNamespace(last_output=None)
    monkeypatch.setattr(
        agent_run, "execute_tool_call", lambda *a, **k: ("legacy result", True)
    )

    def apply_pending() -> None:
        raise _EnvSwitchExploded()

    executor = _executor(dispatcher, apply_pending=apply_pending)
    reply = ModelReply(
        content=("```tool\n" '{"name":"list_dir","arguments":{"path":"."}}\n' "```")
    )
    outcome = executor.execute(None, reply, RunState([]))

    _assert_env_failure_is_reported_but_not_quoted(outcome.observation)


def test_run_finished_discards_a_draft_the_cancelled_turn_never_routed():
    """The engine ends a cancelled call before ReplyReceived/ActionRouted.

    Those two events were the only places a streaming code draft was
    discarded, so a Stop that landed mid-fence left the draft ``drafting``
    next to an unlocked composer. ``RunFinished`` now closes it.
    """
    from openai4s.agent.events import RunFinished, RunStarted
    from openai4s.agent.models import EngineResult

    sent: list[dict] = []
    sink = WebEventSink(
        sent.append, "frame-1", [], lambda _usage: None, cancelled=lambda: True
    )
    sink.emit(RunStarted(4, 2))
    sink.emit(TurnStarted(0))
    sink.emit(
        TextDelta("Let me compute.\n```python\nimport os\nprint(os.getcwd())\n", 0)
    )
    drafts = [e for e in sent if e["type"] == "notebook_cell_draft"]
    assert drafts and drafts[-1]["status"] == "drafting"

    sink.emit(RunFinished(EngineResult((), None, "cancelled", 0, None)))

    drafts = [e for e in sent if e["type"] == "notebook_cell_draft"]
    assert drafts[-1]["status"] == "discarded"
    assert drafts[-1]["reason"] == "cancelled"
    # A second RunFinished (a run that did route its reply) is a no-op.
    before = len(sent)
    sink.emit(RunFinished(EngineResult((), None, "completed", 1, None)))
    assert len(sent) == before


def test_a_retried_model_request_is_announced_in_the_live_turn():
    """M-36: the wait for a second attempt says what it is.

    The notice is streamed, not stored: it names the attempt, never the
    error's text, and a call that was cancelled says nothing, because by then
    the stream may belong to the next turn.
    """
    from openai4s.llm.models import StreamTimeoutError, TransportError
    from openai4s.llm.transport import CallState

    class Probe:
        def __init__(self):
            self.call_state = CallState()
            self.cancelled = False

        def __call__(self):
            return self.cancelled

    sent: list[dict] = []
    probe = Probe()
    agent_run.announce_llm_retries(probe, sent.append, "frame-1", "en")
    probe.call_state.on_retry(
        TransportError("LLM connection error: private provider detail"), 2
    )
    probe.call_state.on_retry(StreamTimeoutError("idle"), 2)
    probe.call_state.on_retry(TransportError("503", status=503), 3)

    # Each retry is also a structured `model_wait` event (G-59), checked in
    # tests/test_model_wait_event.py; this test reads the prose notices.
    sent[:] = [event for event in sent if event["type"] != "model_wait"]
    assert [event["type"] for event in sent] == ["text_chunk"] * 3
    assert {event["frame_id"] for event in sent} == {"frame-1"}
    chunks = [event["chunk"] for event in sent]
    assert "connection to the model was interrupted; retrying (attempt 2)" in chunks[0]
    assert "sent nothing for too long; asking again (attempt 2)" in chunks[1]
    assert "busy; retrying (attempt 3)" in chunks[2]
    assert all("private provider detail" not in chunk for chunk in chunks)
    # Its own paragraph, so the model's prose that follows does not run on.
    assert all(c.startswith("\n\n") and c.endswith("\n\n") for c in chunks)

    probe.cancelled = True
    probe.call_state.on_retry(TransportError("again"), 3)
    assert len(sent) == 3

    zh: list[dict] = []
    other = Probe()
    agent_run.announce_llm_retries(other, zh.append, "frame-2", "zh")
    other.call_state.on_retry(TransportError("x"), 2)
    zh = [event for event in zh if event["type"] == "text_chunk"]
    assert "连接中断，正在重试（第 2 次）" in zh[0]["chunk"]

    # A caller without a retry state (a test double, the CLI) is left alone.
    agent_run.announce_llm_retries(lambda: False, sent.append, "frame-1", "en")
