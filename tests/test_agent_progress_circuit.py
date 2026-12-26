"""Generic Agent no-progress circuit: thresholds, durability, completion truth."""

from __future__ import annotations

import copy
import json

import pytest

from openai4s.agent.actions import (
    CodeCell,
    FinalizeAction,
    NativeToolBatch,
    NativeToolCall,
)
from openai4s.agent.engine import AgentEngine
from openai4s.agent.events import (
    ActionRouted,
    OutcomeProduced,
    ReplyReceived,
    RunFinished,
)
from openai4s.agent.finalize import execute_finalize_action
from openai4s.agent.ledger import (
    RuntimeActionLedger,
    restore_action_history,
    restore_progress_circuit,
)
from openai4s.agent.models import EngineResult, ExecutionOutcome, ModelReply, RunState
from openai4s.agent.progress_circuit import (
    LONG_TEXT_MIN_CHARS,
    NO_PROGRESS_STOP_REASON,
    PROGRESS_REASON_EMPTY_REPLY,
    PROGRESS_REASON_LONG_TEXT,
    PROGRESS_REASON_MALFORMED,
    PROGRESS_REASON_SAME_ACTION,
    PROGRESS_REASON_SAME_TARGET,
    PROGRESS_REASON_TOOL_ERROR,
    PROGRESS_REASON_UNSENT_CELL,
    SAME_ACTION_GRACE,
    SAME_ACTION_THRESHOLD,
    SAME_TARGET_GRACE,
    SAME_TARGET_THRESHOLD,
    ProgressCircuit,
    attach_progress_circuit,
    circuit_from_state,
    reconstruct_progress_circuit,
)
from openai4s.store import Store

#: Identical calls with identical results before the turn is stopped: the
#: reminder at the threshold, then the grace the model gets to act on it.
_SAME_ACTION_STOP = SAME_ACTION_THRESHOLD + SAME_ACTION_GRACE
_SAME_TARGET_STOP = SAME_TARGET_THRESHOLD + SAME_TARGET_GRACE


def _call(
    call_id: str = "call_1",
    name: str = "list_dir",
    arguments: dict | None = None,
    *,
    parse_error: str | None = None,
) -> dict:
    arguments = (
        {"path": "."} if arguments is None and parse_error is None else arguments
    )
    raw = "{bad" if parse_error else json.dumps(arguments or {}, separators=(",", ":"))
    return {
        "id": call_id,
        "wire_id": call_id,
        "name": name,
        "ordinal": 0,
        "raw_arguments": raw,
        "arguments": arguments,
        "parse_error": parse_error,
        "provider_meta": {"provider": "test"},
    }


def _reply(content: str = "", *, tool_calls=(), reasoning=None, assistant_message=None):
    message = assistant_message or {"role": "assistant", "content": content}
    if tool_calls and "tool_calls" not in message:
        message = {**message, "tool_calls": list(tool_calls)}
    return {
        "content": content,
        "reasoning": reasoning,
        "usage": {},
        "finish_reason": "stop",
        "raw": {"test": True},
        "tool_calls": list(tool_calls),
        "assistant_message": message,
    }


def _long_text(seed: str = "loop") -> str:
    body = (seed + " the same analysis continues. ") * 40
    assert len(body) >= LONG_TEXT_MIN_CHARS
    return body


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def complete(self, messages, on_delta):
        del on_delta
        self.calls.append(copy.deepcopy(list(messages)))
        if not self.replies:
            raise AssertionError(
                "provider called after the circuit should have tripped"
            )
        return self.replies.pop(0)


class CountingExecutor:
    def __init__(self, *, error: str | None = None):
        self.calls = []
        self.dispatched = []
        self.error = error

    def execute(self, action, reply, state):
        del reply, state
        self.calls.append(action)
        if isinstance(action, FinalizeAction):
            # The Host contract itself: the circuit must read the result the
            # CLI and Web executors really produce.
            return execute_finalize_action(action)
        if isinstance(action, NativeToolBatch):
            history = []
            for call in action.calls:
                malformed = call.parse_error is not None or call.arguments is None
                if not malformed:
                    self.dispatched.append(call)
                text = (
                    f"[Tool error] {call.name}: {call.parse_error or 'bad json'}"
                    if malformed
                    else (
                        f"[Tool error] {call.name}: {self.error}"
                        if self.error
                        else f"{call.name} ok"
                    )
                )
                history.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "wire_id": call.wire_id,
                        "name": call.name,
                        "content": text,
                        "is_error": bool(malformed or self.error),
                    }
                )
            return ExecutionOutcome(tuple(history))
        return ExecutionOutcome()


class PollingExecutor(CountingExecutor):
    """The same call, answered differently each time -- a poll."""

    def __init__(self, contents):
        super().__init__()
        self.contents = list(contents)

    def execute(self, action, reply, state):
        outcome = super().execute(action, reply, state)
        if not isinstance(action, NativeToolBatch) or not self.contents:
            return outcome
        content = self.contents.pop(0)
        return ExecutionOutcome(
            tuple(
                {**message, "content": content} for message in outcome.history_messages
            )
        )


def _engine(replies, executor=None, *, max_turns=10, **overrides):
    model = FakeModel(replies)
    executor = executor or CountingExecutor()
    engine = AgentEngine(
        model,
        executor,
        cancellation=overrides.get("cancellation"),
        completion=overrides.get("completion"),
        max_turns=max_turns,
    )
    return engine, model, executor


def _native_replies(count: int, *, arguments=None, parse_error=None, name="list_dir"):
    replies = []
    for index in range(count):
        call = _call(
            f"call_{index}",
            name=name,
            arguments=arguments,
            parse_error=parse_error,
        )
        replies.append(_reply(tool_calls=[call]))
    return replies


def _tool_results(result) -> list[str]:
    return [m["content"] for m in result.messages if m["role"] == "tool"]


def test_the_third_identical_call_is_warned_and_the_fifth_stops_the_turn():
    """Three `query {"sql": "SELECT 1"}` no-ops ended a reviewed session's
    turn as failed, with nothing in any result saying a loop had been seen.
    The third now carries a reminder that names the call; only a model that
    sends it twice more is stopped."""
    engine, model, executor = _engine(
        _native_replies(8, name="query", arguments={"sql": "SELECT 1"}),
        max_turns=10,
    )

    result = engine.run([{"role": "user", "content": "look around"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_SAME_ACTION
    assert result.completion is None
    assert len(executor.dispatched) == _SAME_ACTION_STOP == 5
    assert len(model.calls) == 5
    results = _tool_results(result)
    assert ["[system] NOTE:" in text for text in results] == [
        False,
        False,
        True,
        False,
        False,
    ]
    assert "identical call number 3 in a row to `query`" in results[2]
    assert "The turn is stopped if the same call keeps repeating." in results[2]


def test_a_model_that_heeds_the_reminder_is_not_stopped():
    """The session that was failed for three no-ops: after them the model
    sent a cell. With the reminder in between, the turn goes on."""
    replies = _native_replies(3, name="query", arguments={"sql": "SELECT 1"})
    replies.append(_reply("```python\nprint(1)\n```"))
    replies.extend(_native_replies(2, name="query", arguments={"sql": "SELECT 1"}))
    engine, model, executor = _engine(replies, max_turns=6)

    result = engine.run([{"role": "user", "content": "parse the structure"}])

    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    assert len(model.calls) == 6


def _reads(count: int, *, path: str = "notes/protocol.txt", start: int = 0):
    return [
        _reply(
            tool_calls=[
                _call(
                    f"call_{index}",
                    "read_text_file",
                    {"path": path, "offset": 37 * index, "limit": 40 + index},
                )
            ]
        )
        for index in range(start, start + count)
    ]


def test_one_file_read_through_many_windows_is_warned_then_stopped():
    """One spilled file was read twelve times at twelve offsets in the
    reviewed session, inside 21 tool-only replies. No two calls were equal,
    so the same-action rule counted each as new and nothing ever tripped."""
    engine, model, executor = _engine(_reads(12), max_turns=20)

    result = engine.run([{"role": "user", "content": "read the protocol"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_SAME_TARGET
    assert len(executor.dispatched) == _SAME_TARGET_STOP == 8
    results = _tool_results(result)
    warned = [i for i, text in enumerate(results) if "has now reached" in text]
    assert warned == [SAME_TARGET_THRESHOLD - 1]
    assert (
        "`read_text_file` has now reached `notes/protocol.txt` 5 times"
        in results[warned[0]]
    )


def test_a_rewritten_file_counts_like_a_reread_one():
    replies = [
        _reply(
            tool_calls=[
                _call(
                    f"call_{index}",
                    "write_file",
                    {"path": "scratch_inspect.py", "content": f"print({index})\n"},
                )
            ]
        )
        for index in range(10)
    ]
    engine, model, executor = _engine(replies, max_turns=20)

    result = engine.run([{"role": "user", "content": "inspect the workbook"}])

    assert result.progress_reason == PROGRESS_REASON_SAME_TARGET
    assert len(executor.dispatched) == _SAME_TARGET_STOP


@pytest.mark.parametrize(
    "arguments",
    [
        # Different files.
        lambda index: {"path": f"data/part{index}.csv"},
        # One directory searched for different things is not one thing reread.
        lambda index: {"path": ".", "pattern": f"term{index}"},
        # No file target at all: a search with new words every time.
        lambda index: {"query": f"growth curve {index}", "limit": 5},
    ],
)
def test_calls_that_only_look_alike_are_not_the_same_target(arguments):
    replies = [
        _reply(tool_calls=[_call(f"call_{index}", "content_search", arguments(index))])
        for index in range(12)
    ]
    engine, model, executor = _engine(replies, max_turns=12)

    result = engine.run([{"role": "user", "content": "look around"}])

    assert result.stop_reason == "max_turns"
    assert len(executor.dispatched) == 12
    assert not any("has now reached" in text for text in _tool_results(result))


def test_a_log_polled_with_the_same_call_is_not_the_same_target():
    """An identical call whose answer moves is a poll under this rule too."""
    executor = PollingExecutor([f"line {index}" for index in range(12)])
    replies = _native_replies(
        12, name="read_text_file", arguments={"path": "run.log", "offset": 0}
    )
    engine, model, executor = _engine(replies, executor, max_turns=12)

    result = engine.run([{"role": "user", "content": "watch the job"}])

    assert result.stop_reason == "max_turns"
    assert len(executor.dispatched) == 12


def test_a_cell_between_the_reads_starts_the_same_target_count_again():
    replies = _reads(6)
    replies.append(_reply("```python\nprint(1)\n```"))
    replies.extend(_reads(6, start=6))
    engine, model, executor = _engine(replies, max_turns=13)

    result = engine.run([{"role": "user", "content": "read the protocol"}])

    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    warned = [i for i, text in enumerate(_tool_results(result)) if "reached" in text]
    assert warned == [4, 10], "each streak is told once, on its fifth read"


def test_the_same_target_count_is_rebuilt_from_the_ledger(tmp_path):
    store = Store(tmp_path / "same-target.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-reads")
    user = {"role": "user", "content": "read the protocol"}
    ledger.append_user(user)
    state = RunState([user], max_turns=6)
    AgentEngine(FakeModel(_reads(6)), CountingExecutor(), event_sink=ledger).run(state)

    restored = restore_progress_circuit(store, root)
    assert restored == circuit_from_state(state)
    assert restored.same_target_streak == 6
    assert not restored.tripped

    resumed = RunState([user], max_turns=10)
    attach_progress_circuit(resumed, restored)
    result = AgentEngine(
        FakeModel(_reads(6, start=6)), CountingExecutor(), event_sink=ledger
    ).run(resumed)
    assert result.progress_reason == PROGRESS_REASON_SAME_TARGET
    # Two more reads reach the stop; the reminder was the earlier run's and is
    # not sent again.
    assert len(_tool_results(result)) == _SAME_TARGET_STOP - 6
    assert not any("has now reached" in text for text in _tool_results(result))
    final = restore_progress_circuit(store, root)
    assert final == circuit_from_state(resumed)
    assert (final.trip_reason, final.trip_count) == (PROGRESS_REASON_SAME_TARGET, 8)
    store.close()


def test_an_identical_poll_whose_results_move_is_progress_not_a_loop():
    """`collect_children(timeout=300)`, `exec_peek`, `compute_result` are
    called again with the same arguments by design; the answer moving is the
    progress. Counting the call alone failed the turn on the third poll --
    the one that delivered the child's finished output."""
    executor = PollingExecutor(
        [
            '{"status": "running", "progress": "10%"}',
            '{"status": "running", "progress": "55%"}',
            '{"status": "running", "progress": "90%"}',
            '{"status": "completed", "output": "done"}',
            '{"status": "completed", "output": "done"}',
        ]
    )
    engine, model, executor = _engine(
        _native_replies(5, name="collect_children", arguments={"timeout": 300}),
        executor,
        max_turns=5,
    )

    result = engine.run([{"role": "user", "content": "wait for the child"}])

    # Five polls, four distinct answers: the turn limit ends the run, not the
    # circuit, and every poll was dispatched.
    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    assert len(executor.dispatched) == 5


def test_an_identical_poll_whose_results_stopped_moving_still_trips():
    """The control: a status payload that never changes is the loop."""
    executor = PollingExecutor(['{"status": "running"}'] * 8)
    engine, model, executor = _engine(
        _native_replies(8, name="collect_children", arguments={"timeout": 300}),
        executor,
        max_turns=10,
    )

    result = engine.run([{"role": "user", "content": "wait for the child"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_SAME_ACTION
    assert len(executor.dispatched) == _SAME_ACTION_STOP


def test_malformed_twice_trips_without_a_third_provider_call():
    engine, model, executor = _engine(
        _native_replies(4, parse_error="invalid JSON", arguments=None),
        max_turns=10,
    )

    result = engine.run([{"role": "user", "content": "fix the call"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_MALFORMED
    assert result.completion is None
    assert executor.dispatched == []
    assert len(executor.calls) == 2
    assert len(model.calls) == 2


def test_similar_tool_error_twice_trips():
    engine, model, executor = _engine(
        _native_replies(4),
        CountingExecutor(error="path does not exist"),
        max_turns=10,
    )

    result = engine.run([{"role": "user", "content": "read missing"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert result.completion is None
    assert len(executor.dispatched) == 2
    assert len(model.calls) == 2


class DispatchingExecutor(CountingExecutor):
    """Runs every native call through the real tool seam, against ``dispatch``."""

    def __init__(self, dispatch):
        super().__init__()
        self.dispatch = dispatch

    def execute(self, action, reply, state):
        from openai4s.tools.registry import execute_tool_call

        del reply, state
        self.calls.append(action)
        history = []
        for call in action.calls:
            self.dispatched.append(call)
            text, ok = execute_tool_call(
                self.dispatch,
                {"name": call.name, "arguments": call.arguments},
            )
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "wire_id": call.wire_id,
                    "name": call.name,
                    "content": text,
                    "is_error": not ok,
                }
            )
        return ExecutionOutcome(tuple(history))


def _failed_children(child_error: str) -> DispatchingExecutor:
    """Every ``delegate_task`` answered by a child that died on ``child_error``."""
    return DispatchingExecutor(
        lambda _method, _args: {
            "child_id": "child-1",
            "task_status": "failed",
            "stop_reason": "error",
            "output": None,
            "error": child_error,
        }
    )


def _distinct_delegations(count: int):
    return [
        _reply(
            tool_calls=[
                _call(f"call_{index}", "delegate_task", {"request": f"task {index}"})
            ]
        )
        for index in range(count)
    ]


def test_children_failing_on_the_llm_transport_are_not_no_progress():
    """A delegated child that died on the provider connection is a transient.

    The child's failure now reaches the parent as an ``is_error`` result, and
    the transport's own message carries no status or socket text the provider
    markers used to recognise -- so two distinct delegations hitting one blip
    ended the parent's turn as ``similar_tool_error``.
    """
    engine, model, executor = _engine(
        _distinct_delegations(4),
        _failed_children("LLM connection or response headers failed"),
        max_turns=4,
    )

    result = engine.run([{"role": "user", "content": "delegate the analyses"}])

    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    assert len(executor.dispatched) == 4


def test_children_failing_on_their_own_error_still_trip():
    engine, model, executor = _engine(
        _distinct_delegations(4),
        _failed_children("KeyError: 'sample_id'"),
        max_turns=4,
    )

    result = engine.run([{"role": "user", "content": "delegate the analyses"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert len(executor.dispatched) == 2


def _pubmed_searches(*searches: dict):
    return [
        _reply(
            tool_calls=[
                _call(
                    f"call_{index}",
                    "science_search",
                    {"database": "pubmed", "limit": 1, **search},
                )
            ]
        )
        for index, search in enumerate(searches)
    ]


@pytest.mark.stubbed_backend
def test_pubmed_papers_without_details_are_not_no_progress(tmp_path, monkeypatch):
    """PubMed matched papers and sent no details for them, search after search.

    The error asks for a repeat, and the circuit ignores ids and numbers: the
    repeat, the next page and a search for another paper all read as the same
    error, so the second one ended the turn before the model could answer.
    """
    from openai4s import webtools
    from openai4s.config import Config
    from openai4s.host_dispatch import build_dispatcher

    def web_fetch(url, **_options):
        if "db=gds" in url:
            raise OSError("HTTP Error 502: Bad Gateway")
        if "esearch" in url:
            body = {"esearchresult": {"count": "9", "idlist": ["101"]}}
        else:
            body = {"result": {"uids": ["101"]}}
        return {"content": json.dumps(body)}

    monkeypatch.setattr(webtools, "web_fetch", web_fetch)
    dispatch = build_dispatcher(
        Config(data_dir=tmp_path / "data"), workspace=tmp_path / "workspace"
    )
    ask = [{"role": "user", "content": "find the papers"}]

    engine, _model, executor = _engine(
        _pubmed_searches(
            {"query": "BRCA2"},
            {"query": "BRCA2", "cursor": "0"},
            {"query": "BRCA2", "cursor": "1"},
            {"query": "38999999[uid]"},
        ),
        DispatchingExecutor(dispatch),
        max_turns=4,
    )
    result = engine.run(ask)
    errors = _tool_results(result)
    assert len(errors) == 4
    assert all("sent no details for this page" in text for text in errors)
    assert (result.stop_reason, result.progress_reason) == ("max_turns", None)
    assert len(executor.dispatched) == 4

    # Nor does it join the failures of another source on either side of it.
    engine, _model, executor = _engine(
        _pubmed_searches(
            {"database": "geo", "query": "BRCA2 RNA-seq"},
            {"query": "BRCA2"},
            {"database": "geo", "query": "TP53 RNA-seq"},
            {"query": "TP53"},
        ),
        DispatchingExecutor(dispatch),
        max_turns=4,
    )
    result = engine.run(ask)
    assert ["502" in text for text in _tool_results(result)] == [True, False] * 2
    assert (result.stop_reason, result.progress_reason) == ("max_turns", None)
    assert len(executor.dispatched) == 4

    # The identical call over and over is still stopped.
    engine, _model, executor = _engine(
        _pubmed_searches(*[{"query": "BRCA2"}] * 8),
        DispatchingExecutor(dispatch),
        max_turns=10,
    )
    result = engine.run(ask)
    assert result.progress_reason == PROGRESS_REASON_SAME_ACTION
    assert len(executor.dispatched) == _SAME_ACTION_STOP


@pytest.mark.stubbed_backend
def test_another_pubmed_error_met_twice_still_ends_the_turn(tmp_path, monkeypatch):
    from openai4s import webtools
    from openai4s.config import Config
    from openai4s.host_dispatch import build_dispatcher

    monkeypatch.setattr(webtools, "web_fetch", lambda url, **_: {"content": "{}"})
    dispatch = build_dispatcher(
        Config(data_dir=tmp_path / "data"), workspace=tmp_path / "workspace"
    )
    engine, _model, executor = _engine(
        _pubmed_searches(*[{"query": gene} for gene in ("BRCA2", "TP53", "EGFR")]),
        DispatchingExecutor(dispatch),
        max_turns=3,
    )
    result = engine.run([{"role": "user", "content": "find the papers"}])
    assert "unexpected search schema" in _tool_results(result)[0]
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert len(executor.dispatched) == 2


def test_long_text_three_times_trips():
    text = _long_text()
    engine, model, executor = _engine(
        [_reply(text) for _ in range(5)],
        max_turns=10,
    )

    result = engine.run([{"role": "user", "content": "summarise"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_LONG_TEXT
    assert result.completion is None
    assert len(model.calls) == 3
    assert len(executor.calls) == 3


def _exhausted_reply():
    """What a reasoning model returns when thinking used the whole budget."""
    reply = _reply("", reasoning="still thinking")
    reply["finish_reason"] = "length"
    reply["assistant_message"] = {"role": "assistant", "content": None}
    return reply


def test_empty_replies_twice_trip_without_a_third_provider_call():
    """GLM 5.3 on the Ark Agent Plan spent each turn's whole completion budget
    on reasoning and replied with nothing; the nudge changed nothing, and the
    turn looped -- a full budget per call -- until the turn limit."""
    engine, model, executor = _engine(
        [_exhausted_reply() for _ in range(6)], max_turns=10
    )

    result = engine.run([{"role": "user", "content": "fetch and parse"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_EMPTY_REPLY
    assert result.completion is None
    assert len(model.calls) == 2


def test_an_action_between_empty_replies_is_progress():
    replies = [
        _exhausted_reply(),
        _reply(tool_calls=[_call("call_0", arguments={"path": "."})]),
        _exhausted_reply(),
        _reply(tool_calls=[_call("call_1", arguments={"path": "src"})]),
        _exhausted_reply(),
    ]
    engine, model, executor = _engine(replies, max_turns=5)

    result = engine.run([{"role": "user", "content": "look around"}])

    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    assert len(model.calls) == 5


def test_empty_replies_rebuild_the_live_circuit(tmp_path):
    store = Store(tmp_path / "empty-replies.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-empty")
    user = {"role": "user", "content": "fetch and parse"}
    ledger.append_user(user)
    state = RunState([user], max_turns=10)
    model = FakeModel([_exhausted_reply() for _ in range(6)])

    result = AgentEngine(model, CountingExecutor(), event_sink=ledger).run(state)

    assert result.progress_reason == PROGRESS_REASON_EMPTY_REPLY
    restored = restore_progress_circuit(store, root)
    assert restored == circuit_from_state(state)
    assert restored.trip_reason == PROGRESS_REASON_EMPTY_REPLY
    store.close()


def _distinct_listings(count: int, *, start: int = 0):
    return [
        _reply(tool_calls=[_call(f"call_{index}", arguments={"path": f"dir{index}"})])
        for index in range(start, start + count)
    ]


def test_the_tool_only_streak_survives_a_restart_and_its_note_is_sent_once(tmp_path):
    """The streak is rebuilt from the ledger like every other count, so a
    daemon restart neither forgets five tool-only replies nor repeats the
    reminder for a streak that already had it."""
    store = Store(tmp_path / "tool-only.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-tools")
    user = {"role": "user", "content": "look around"}
    ledger.append_user(user)
    state = RunState([user], max_turns=5)
    AgentEngine(
        FakeModel(_distinct_listings(5)), CountingExecutor(), event_sink=ledger
    ).run(state)

    restored = restore_progress_circuit(store, root)
    assert restored == circuit_from_state(state)
    assert restored.tool_only_streak == 5
    assert not restored.tripped

    resumed = RunState([user], max_turns=3)
    attach_progress_circuit(resumed, restored)
    result = AgentEngine(
        FakeModel(_distinct_listings(3, start=5)),
        CountingExecutor(),
        event_sink=ledger,
    ).run(resumed)
    results = [m["content"] for m in result.messages if m["role"] == "tool"]
    assert ["tool calls only" in text for text in results] == [True, False, False]
    assert restore_progress_circuit(store, root) == circuit_from_state(resumed)
    store.close()


class _PromisingModel:
    """Promises a cell with a new listing while the catalogue is on offer. On
    the run_cell call it calls run_cell, or answers ``fallback`` as text;
    offered run_cell beside the catalogue it calls it straight away.
    ``offered`` records, per call, ``None``, the names offered instead, or
    ``"+run_cell"`` for the catalogue with run_cell beside it."""

    def __init__(self, fallback: str | None = None, *, start: int = 0):
        self.fallback = fallback
        self.index = start
        self.offered: list[list[str] | str | None] = []

    def complete(self, messages, on_delta, *, only_tools=None, extra_tools=None):
        del messages, on_delta
        if extra_tools is not None:
            names = [tool["name"] for tool in extra_tools]
            self.offered.append("+" + ",".join(names))
        else:
            self.offered.append(
                None if only_tools is None else [tool["name"] for tool in only_tools]
            )
        self.index += 1
        if only_tools is not None or extra_tools is not None:
            if self.fallback is not None:
                return _reply(self.fallback)
            arguments = {"language": "python", "code": "print(1)"}
            call = _call(f"call_{self.index}", "run_cell", arguments)
            return _reply("现在用 Python 读取 Excel。", tool_calls=[call])
        call = _call(f"call_{self.index}", arguments={"path": f"dir{self.index}"})
        return _reply("现在用 Python 读取 Excel。", tool_calls=[call])


class _CellExecutor(CountingExecutor):
    """Answers a cell with a user observation, as the real executors do."""

    def execute(self, action, reply, state):
        if isinstance(action, CodeCell):
            self.calls.append(action)
            return ExecutionOutcome(
                ({"role": "user", "content": "[Observation]\n1"},),
                observation="[Observation]\n1",
            )
        return super().execute(action, reply, state)


def test_the_run_cell_call_survives_a_restart_and_is_recorded_as_a_cell(tmp_path):
    """Two noted replies, then the turn ends before the next call. The count
    is rebuilt from the recorded results, so the resumed run's first call
    offers run_cell alone; the cell it sends is recorded as a ``code`` group
    that rebuilds as a cell (both streaks reset) and restores as the call and
    its tool result, and a second restart offers the catalogue with run_cell
    beside it, because the session has now used it."""
    store = Store(tmp_path / "withheld.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-withheld")
    user = {"role": "user", "content": "分析 demo.xlsx"}
    ledger.append_user(user)
    state = RunState([user], max_turns=2)
    first = _PromisingModel()
    AgentEngine(first, _CellExecutor(), event_sink=ledger).run(state)
    assert first.offered == [None, None]

    restored = restore_progress_circuit(store, root)
    assert restored == circuit_from_state(state)
    assert restored.announced_cell_streak == 2

    resumed = RunState([user], max_turns=1)
    attach_progress_circuit(resumed, restored)
    model = _PromisingModel(start=2)
    executor = _CellExecutor()
    AgentEngine(model, executor, event_sink=ledger).run(resumed)
    assert model.offered == [["run_cell"]]
    assert executor.calls == [CodeCell("python", "print(1)")]

    kinds = [group["kind"] for group in store.list_action_groups(root)]
    replies = [kind for kind in kinds if kind in {"native_tools", "code"}]
    assert replies == ["native_tools", "native_tools", "code"]
    again = restore_progress_circuit(store, root)
    assert again == circuit_from_state(resumed)
    assert (again.announced_cell_streak, again.tool_only_streak) == (0, 0)
    assert again.run_cell_used is True
    history = restore_action_history(store, root)
    position = next(
        index
        for index, message in enumerate(history)
        if [item["id"] for item in message.get("tool_calls") or ()] == ["call_3"]
    )
    answer = history[position + 1]
    assert (answer["role"], answer["tool_call_id"], answer["name"]) == (
        "tool",
        "call_3",
        "run_cell",
    )
    # Recorded as the call's result, not rebuilt from an unanswered group.
    assert answer["content"] == "[Observation]\n1" and answer["is_error"] is False

    last = RunState([user], max_turns=1)
    attach_progress_circuit(last, again)
    model = _PromisingModel(start=3)
    AgentEngine(model, _CellExecutor(), event_sink=ledger).run(last)
    assert model.offered == ["+run_cell"]
    store.close()


def test_a_run_cell_cell_that_never_answered_restores_as_a_tool_result(tmp_path):
    """The daemon stopped mid-cell: the ``code`` group has the run_cell call
    and no observation. The restored history still closes that call id with
    a tool result, never with a user message after a tool call."""
    store = Store(tmp_path / "interrupted.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-interrupted")
    ledger.append_user({"role": "user", "content": "分析 demo.xlsx"})
    arguments = {"language": "python", "code": "print(1)"}
    reply = ModelReply.from_mapping(
        _reply("", tool_calls=[_call("call_9", "run_cell", arguments)])
    )
    ledger.emit(ReplyReceived(reply, 0))
    ledger.emit(
        ActionRouted(CodeCell("python", "print(1)", tool_call=reply.tool_calls[0]), 0)
    )

    history = restore_action_history(store, root)

    assert [message["role"] for message in history] == ["user", "assistant", "tool"]
    assert history[-1]["tool_call_id"] == "call_9"
    assert history[-1]["is_error"] is True
    assert "interrupted" in history[-1]["content"]
    store.close()


def _session_that_used_run_cell(store, root):
    """Two noted replies, then the run_cell-only call's cell: the ledger's
    ``code`` group for it."""
    ledger = RuntimeActionLedger(store, root, "turn-1")
    user = {"role": "user", "content": "分析 demo.xlsx"}
    ledger.append_user(user)
    model = _PromisingModel()
    AgentEngine(model, _CellExecutor(), event_sink=ledger).run(
        RunState([user], max_turns=3)
    )
    assert model.offered == [None, None, ["run_cell"]]
    (code,) = [g for g in store.list_action_groups(root) if g["kind"] == "code"]
    return code


def test_run_cell_stays_on_offer_after_a_new_message_compaction_and_restart(
    tmp_path,
):
    """The session used run_cell in an earlier turn. A new user message
    starts a new epoch and a compaction drops the call from the provider
    history, but the ledger still holds its ``code`` group: the restored
    circuit keeps run_cell on offer, and the next cell comes with no filler
    call before it."""
    store = Store(tmp_path / "sticky.db")
    root = store.new_frame(project_id="default", status="ready")
    code = _session_that_used_run_cell(store, root)
    later = RuntimeActionLedger(store, root, "turn-2")
    later.append_user({"role": "user", "content": "再画一张图"})
    later.append_compaction("earlier work was summarised", code["group_id"])
    history = restore_action_history(store, root)
    assert not any(
        call.get("name") == "run_cell"
        for message in history
        for call in message.get("tool_calls") or ()
    )

    restored = restore_progress_circuit(store, root)
    assert restored.run_cell_used is True
    assert (restored.announced_cell_streak, restored.tool_only_streak) == (0, 0)

    resumed = RunState(history, max_turns=1)
    attach_progress_circuit(resumed, restored)
    model = _PromisingModel(start=3)
    executor = _CellExecutor()
    AgentEngine(model, executor, event_sink=later).run(resumed)
    assert model.offered == ["+run_cell"]
    assert executor.calls == [CodeCell("python", "print(1)")]
    store.close()


def test_a_fork_keeps_run_cell_on_offer_only_if_its_history_used_it(tmp_path):
    """Scoped to the branch being run: a fork whose inherited prefix holds
    the run_cell cell keeps it on offer, a fork from before it does not,
    each after a message of its own has started a new epoch there."""
    store = Store(tmp_path / "forks.db")
    root = store.new_frame(project_id="default", status="ready")
    code = _session_that_used_run_cell(store, root)
    for name, cursor in (("before", 0), ("after", code["ordinal"])):
        checkpoint = store.create_session_checkpoint(
            root_frame_id=root,
            branch_id=root,
            reason="fork base",
            workspace_tree_id="a" * 64,
            action_cursor=cursor,
        )
        store.fork_session_branch(
            root_frame_id=root,
            from_checkpoint_id=checkpoint["checkpoint_id"],
            branch_id=name,
        )
        RuntimeActionLedger(store, root, f"turn-{name}", branch_id=name).append_user(
            {"role": "user", "content": f"continue on {name}"}
        )

    assert restore_progress_circuit(store, root).run_cell_used is True
    assert restore_progress_circuit(store, root, branch_id="after").run_cell_used
    assert not restore_progress_circuit(store, root, branch_id="before").run_cell_used
    store.close()


def test_a_session_whose_cells_were_all_fenced_never_gets_run_cell(tmp_path):
    store = Store(tmp_path / "fenced.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-fenced")
    user = {"role": "user", "content": "分析 demo.xlsx"}
    ledger.append_user(user)
    replies = [_reply("```python\nprint(1)\n```") for _ in range(2)]
    # A two-argument port: a call that offered run_cell would raise here.
    AgentEngine(FakeModel(replies), _CellExecutor(), event_sink=ledger).run(
        RunState([user], max_turns=2)
    )
    kinds = [group["kind"] for group in store.list_action_groups(root)]
    assert kinds.count("code") == 2

    restored = restore_progress_circuit(store, root)
    assert restored.run_cell_used is False
    resumed = RunState([user], max_turns=1)
    attach_progress_circuit(resumed, restored)
    model = FakeModel([_reply("```python\nprint(2)\n```")])
    AgentEngine(model, _CellExecutor(), event_sink=ledger).run(resumed)
    assert len(model.calls) == 1
    store.close()


def test_the_unsent_cell_count_survives_a_restart_and_stops_the_fifth(tmp_path):
    """SYNC-6 / SCI-16: promises are counted since the last cell, the prose
    answers to the tool-less calls in between included, and the count is
    rebuilt from the recorded notes like the consecutive one."""
    store = Store(tmp_path / "unsent.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-unsent")
    user = {"role": "user", "content": "分析 demo.xlsx"}
    ledger.append_user(user)
    prose = "好的，我现在就运行 Python。"
    state = RunState([user], max_turns=4)
    first = _PromisingModel(prose)
    AgentEngine(first, CountingExecutor(), event_sink=ledger).run(state)
    # The catalogue (None) twice, then only run_cell on the withheld call.
    assert first.offered == [None, None, ["run_cell"], None]

    restored = restore_progress_circuit(store, root)
    assert restored == circuit_from_state(state)
    assert (restored.announced_cell_streak, restored.unsent_cell_count) == (1, 3)
    assert not restored.tripped

    resumed = RunState([user], max_turns=20)
    attach_progress_circuit(resumed, restored)
    model = _PromisingModel(prose, start=4)
    result = AgentEngine(model, CountingExecutor(), event_sink=ledger).run(resumed)

    assert model.offered == [None, ["run_cell"], None]
    assert result.progress_reason == PROGRESS_REASON_UNSENT_CELL
    rebuilt = restore_progress_circuit(store, root)
    assert rebuilt == circuit_from_state(resumed)
    assert rebuilt.trip_reason == PROGRESS_REASON_UNSENT_CELL
    store.close()


def test_a_cell_or_a_code_running_tool_ends_the_tool_only_streak():
    circuit = ProgressCircuit()
    listing = NativeToolBatch(
        (NativeToolCall("c", "c", "list_dir", 0, "{}", arguments={"path": "."}),)
    )
    background = NativeToolBatch(
        (NativeToolCall("b", "b", "exec_background", 0, "{}", arguments={"code": "1"}),)
    )
    for _ in range(2):
        circuit.observe_execution(listing, ExecutionOutcome())
    assert circuit.tool_only_streak == 2
    circuit.observe_execution(background, ExecutionOutcome())
    assert circuit.tool_only_streak == 0
    circuit.observe_execution(listing, ExecutionOutcome())
    circuit.observe_code_progress()
    assert circuit.tool_only_streak == 0


def test_different_arguments_do_not_trip():
    replies = [
        _reply(tool_calls=[_call(f"call_{index}", arguments={"path": path})])
        for index, path in enumerate((".", "src", "docs", "tests"))
    ]
    engine, model, executor = _engine(replies, max_turns=4)

    result = engine.run([{"role": "user", "content": "list several places"}])

    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    assert len(executor.dispatched) == 4
    assert len(model.calls) == 4


def test_reasoning_insert_does_not_reset_same_action_streak():
    replies = [
        _reply(tool_calls=[_call("call_0")]),
        _reply("", reasoning="considering the directory listing"),
        _reply(tool_calls=[_call("call_1")]),
        _reply(tool_calls=[_call("call_2")]),
        _reply(tool_calls=[_call("call_3")]),
        _reply(tool_calls=[_call("call_4")]),
        _reply(tool_calls=[_call("call_5")]),
    ]
    engine, model, executor = _engine(replies, max_turns=10)

    result = engine.run([{"role": "user", "content": "keep looking"}])

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_SAME_ACTION
    assert len(executor.dispatched) == _SAME_ACTION_STOP
    assert len(model.calls) == _SAME_ACTION_STOP + 1


def _record_same_action(store, root: str, count: int, *, contents=None) -> None:
    """`count` identical `list_dir` groups; `contents` varies each result.

    The default result is the one `CountingExecutor` produces, because the
    same-action streak now continues across a restart only when the persisted
    answer is the answer the live path sees again.
    """
    for index in range(count):
        ledger = RuntimeActionLedger(store, root, f"turn-{index}")
        if index == 0:
            ledger.append_user({"role": "user", "content": "look around"})
        call = NativeToolCall(
            id=f"call-{index}",
            wire_id=f"wire-{index}",
            name="list_dir",
            ordinal=0,
            raw_arguments='{"path":"."}',
            arguments={"path": "."},
        )
        reply = ModelReply(
            content="",
            tool_calls=(call,),
            assistant_message={
                "role": "assistant",
                "content": "",
                "tool_calls": [
                    {
                        "id": call.id,
                        "name": call.name,
                        "arguments": call.arguments,
                    }
                ],
            },
        )
        ledger.emit(ReplyReceived(reply, index))
        ledger.emit(ActionRouted(NativeToolBatch((call,)), index))
        ledger.emit(
            OutcomeProduced(
                ExecutionOutcome(
                    (
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "wire_id": call.wire_id,
                            "name": call.name,
                            "content": (
                                "list_dir ok" if contents is None else contents[index]
                            ),
                            "is_error": False,
                        },
                    )
                ),
                index,
            )
        )


def test_restore_from_the_ledger_applies_the_result_delta_rule(tmp_path):
    """The persisted result rows carry content, so a restart reads the same
    poll the live path saw: three moving answers are one streak of length
    one, and only trailing identical answers count."""
    store = Store(tmp_path / "poll.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(
        store, root, 4, contents=["10%", "55%", "completed", "completed"]
    )

    restored = restore_progress_circuit(store, root)
    assert not restored.tripped
    assert restored.same_action_streak == 2
    store.close()


def test_an_empty_epoch_is_restored_without_reading_a_single_group(tmp_path):
    """Right after `append_user` the epoch is empty by construction. The
    restore used to prove that by decoding every group on the branch."""
    store = Store(tmp_path / "empty-epoch.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(store, root, 3)
    RuntimeActionLedger(store, root, "turn-next").append_user(
        {"role": "user", "content": "try something else"}
    )
    reads = []
    original = store.list_action_groups

    def counting(*args, **kwargs):
        reads.append(kwargs)
        return original(*args, **kwargs)

    store.list_action_groups = counting  # type: ignore[method-assign]
    restored = restore_progress_circuit(store, root)
    assert restored == ProgressCircuit()
    # No epoch group is read. The one read asks whether the session ever used
    # run_cell, which is not the epoch's: code groups only, without events.
    assert reads == [{"branch_id": root, "kind": "code", "include_events": False}]
    store.close()


def test_restart_rebuilds_from_ledger_not_live_runstate(tmp_path):
    store = Store(tmp_path / "circuit.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(store, root, _SAME_ACTION_STOP)
    stale_state = RunState([{"role": "user", "content": "look around"}], max_turns=10)
    stale_circuit = ProgressCircuit()
    stale_circuit.same_action_streak = 0
    attach_progress_circuit(stale_state, stale_circuit)
    del stale_state
    del stale_circuit

    restored = restore_progress_circuit(store, root)
    assert restored.tripped
    assert restored.trip_reason == PROGRESS_REASON_SAME_ACTION
    assert restored.same_action_streak == _SAME_ACTION_STOP

    state = RunState([{"role": "user", "content": "look around"}], max_turns=10)
    attach_progress_circuit(state, restored)
    engine, model, executor = _engine(_native_replies(3), max_turns=10)
    result = engine.run(state)

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.completion is None
    assert model.calls == []
    assert executor.dispatched == []
    terminal = store.list_action_groups(root)
    assert any(group.get("kind") == "native_tools" for group in terminal)
    store.close()


def test_restart_mid_streak_does_not_zero_then_trips_on_next_same_action(tmp_path):
    store = Store(tmp_path / "mid-streak.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(store, root, _SAME_ACTION_STOP - 1)

    first = restore_progress_circuit(store, root)
    assert first.same_action_streak == _SAME_ACTION_STOP - 1
    assert not first.tripped
    del first

    restored = restore_progress_circuit(store, root)
    assert restored.same_action_streak == _SAME_ACTION_STOP - 1
    state = RunState([{"role": "user", "content": "look around"}], max_turns=10)
    attach_progress_circuit(state, restored)
    engine, model, executor = _engine(_native_replies(3), max_turns=10)
    result = engine.run(state)

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_SAME_ACTION
    assert len(executor.dispatched) == 1
    assert len(model.calls) == 1
    store.close()


def test_compaction_does_not_zero_because_ledger_is_the_authority(tmp_path):
    store = Store(tmp_path / "compact.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(store, root, _SAME_ACTION_STOP)

    compacted_messages = [
        {"role": "system", "content": "compacted handoff"},
        {"role": "user", "content": "[Observation] earlier work was summarised"},
    ]
    from_messages = reconstruct_progress_circuit([])
    from_ledger = restore_progress_circuit(store, root)

    assert not from_messages.tripped
    assert from_ledger.tripped
    assert from_ledger.same_action_streak == _SAME_ACTION_STOP
    assert compacted_messages[1]["role"] == "user"
    store.close()


def test_new_external_user_message_resets_epoch(tmp_path):
    store = Store(tmp_path / "reset.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(store, root, _SAME_ACTION_STOP)
    RuntimeActionLedger(store, root, "turn-new").append_user(
        {"role": "user", "content": "try a different approach"}
    )

    restored = restore_progress_circuit(store, root)
    assert not restored.tripped
    assert restored.same_action_streak == 0
    store.close()


def test_no_progress_continuation_explains_the_loop_in_live_and_restored_history(
    tmp_path,
):
    from openai4s.agent.ledger import restore_action_history

    store = Store(tmp_path / "continue.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-loop")
    user = {"role": "user", "content": "inspect the files"}
    ledger.append_user(user)
    model = FakeModel(_native_replies(_SAME_ACTION_STOP))
    executor = CountingExecutor()
    result = AgentEngine(model, executor, event_sink=ledger).run([user])

    assert result.stop_reason == "no_progress"
    guidance = result.messages[-1]
    assert guidance["role"] == "system"
    assert "list_dir" in guidance["content"]
    assert "different approach" in guidance["content"]
    assert "Do not repeat" in guidance["content"]
    restored = restore_action_history(store, root)
    assert restored[-1] == guidance
    restored_results = [m["content"] for m in restored if m["role"] == "tool"]
    assert len(restored_results) == _SAME_ACTION_STOP
    # The reminder is part of the recorded result, so the restored history
    # reads the words the live model did.
    assert restored_results == _tool_results(result)
    assert "identical call number 3" in restored_results[2]

    followup = {"role": "user", "content": "continue"}
    RuntimeActionLedger(store, root, "turn-continue").append_user(followup)
    state = RunState(restore_action_history(store, root), max_turns=1)
    attach_progress_circuit(state, restore_progress_circuit(store, root))
    next_model = FakeModel(
        _native_replies(1, name="read_file", arguments={"path": "README.md"})
    )
    AgentEngine(next_model, executor).run(state)
    assert next_model.calls[0][-2:] == [guidance, followup]
    assert (
        len(executor.dispatched) == _SAME_ACTION_STOP + 1
    ), "restoring must not replay the earlier calls"
    store.close()


def test_cancel_wins_over_an_already_tripped_circuit():
    class Cancelled:
        def cancelled(self):
            return True

    state = RunState([{"role": "user", "content": "stop"}], max_turns=10)
    circuit = ProgressCircuit()
    circuit.trip_reason = PROGRESS_REASON_SAME_ACTION
    attach_progress_circuit(state, circuit)
    engine, model, executor = _engine(
        _native_replies(3),
        max_turns=10,
        cancellation=Cancelled(),
    )

    result = engine.run(state)

    assert result.stop_reason == "cancelled"
    assert result.progress_reason is None
    assert model.calls == []
    assert executor.calls == []


def test_max_turns_still_wins_when_the_circuit_is_below_threshold():
    engine, model, executor = _engine(_native_replies(5), max_turns=2)

    result = engine.run([{"role": "user", "content": "two tries"}])

    assert result.stop_reason == "max_turns"
    assert result.progress_reason is None
    assert len(executor.dispatched) == 2
    assert len(model.calls) == 2


def test_successful_submit_is_not_rewritten_as_no_progress():
    replies = _native_replies(1)
    executor = CountingExecutor()
    engine, model, _ = _engine(replies, executor, max_turns=10)

    original_execute = executor.execute

    def complete_on_first(action, reply, state):
        outcome = original_execute(action, reply, state)
        return ExecutionOutcome(
            outcome.history_messages,
            completion={"ok": True},
        )

    executor.execute = complete_on_first
    result = engine.run([{"role": "user", "content": "once then done"}])

    assert result.stop_reason == "submitted"
    assert result.completion == {"ok": True}
    assert result.progress_reason is None
    assert len(model.calls) == 1


def test_ledger_terminal_for_no_progress_is_failed_not_completed(tmp_path):
    store = Store(tmp_path / "terminal.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-term")
    ledger.append_user({"role": "user", "content": "loop"})
    reply = ModelReply(content="still going")
    ledger.emit(
        RunFinished(
            EngineResult(
                (),
                None,
                NO_PROGRESS_STOP_REASON,
                3,
                reply,
                progress_reason=PROGRESS_REASON_SAME_ACTION,
            )
        )
    )
    groups = store.list_action_groups(root)
    terminal = groups[-1]
    assert terminal["kind"] == "terminal"
    event = terminal["events"][0]
    assert event["type"] == "failed"
    assert event["result"]["reason"] == NO_PROGRESS_STOP_REASON
    assert event["result"]["progress_reason"] == PROGRESS_REASON_SAME_ACTION
    assert "completion" not in event["result"]
    store.close()


def test_metadata_cache_is_not_durable_authority(tmp_path):
    store = Store(tmp_path / "cache.db")
    root = store.new_frame(project_id="default", status="ready")
    _record_same_action(store, root, 2)
    state = RunState([{"role": "user", "content": "look"}], max_turns=4)
    cached = ProgressCircuit()
    cached.same_action_streak = 0
    attach_progress_circuit(state, cached)
    del state

    restored = restore_progress_circuit(store, root)
    assert restored.same_action_streak == 2
    assert restored.same_action_streak != cached.same_action_streak
    store.close()


_FINALIZE_ARGUMENTS = {
    # The 2026-09-24 Web repro: `output` where the schema wants `summary`.
    "invalid": {"output": {"answer": 42}, "completion_bullets": ["Answered it"]},
    # A different refusal: no completion bullet at all.
    "unbulleted": {"summary": "The answer is 42.", "completion_bullets": []},
    "valid": {"summary": "The answer is 42.", "completion_bullets": ["Answered it"]},
}


def _finalize_call(index: int, kind: str) -> NativeToolCall:
    if kind == "malformed":
        return NativeToolCall(
            id=f"call-{index}",
            wire_id=f"wire-{index}",
            name="finalize_response",
            ordinal=0,
            raw_arguments='{"summary": ',
            parse_error="invalid JSON",
        )
    arguments = copy.deepcopy(_FINALIZE_ARGUMENTS[kind])
    return NativeToolCall(
        id=f"call-{index}",
        wire_id=f"wire-{index}",
        name="finalize_response",
        ordinal=0,
        raw_arguments=json.dumps(arguments, separators=(",", ":")),
        arguments=arguments,
    )


def _finalize_replies(count: int, kind: str) -> list[ModelReply]:
    return [
        ModelReply(tool_calls=(_finalize_call(index, kind),)) for index in range(count)
    ]


def _live_and_restored_finalize(tmp_path, kinds, *, name="finalize"):
    """Feed one finalize sequence to a live circuit and to the ledger.

    The live side observes each outcome the way `AgentEngine` does -- after
    execution, before `OutcomeProduced` is recorded -- so a sequence the
    engine would never reach (a run continuing after an accepted one) can be
    compared as well.
    """
    store = Store(tmp_path / f"{name}.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, f"turn-{name}")
    ledger.append_user({"role": "user", "content": "What is 6 * 7?"})
    live = ProgressCircuit()
    for index, kind in enumerate(kinds):
        action = FinalizeAction(_finalize_call(index, kind))
        outcome = execute_finalize_action(action)
        ledger.emit(ReplyReceived(ModelReply(tool_calls=(action.call,)), index))
        ledger.emit(ActionRouted(action, index))
        live.observe_execution(action, outcome)
        ledger.emit(OutcomeProduced(outcome, index))
    restored = restore_progress_circuit(store, root)
    assert [group["kind"] for group in store.list_action_groups(root)] == [
        "user",
        *(["finalize"] * len(kinds)),
    ]
    store.close()
    return live, restored


def test_a_refused_finalize_loop_is_rebuilt_as_the_live_run_tripped(tmp_path):
    """The live circuit and `restore_progress_circuit` read the same rows:
    the finalize call's proposed event and its recorded tool result."""
    store = Store(tmp_path / "finalize-loop.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-finalize")
    user = {"role": "user", "content": "What is 6 * 7?"}
    ledger.append_user(user)
    state = RunState([user], max_turns=64)
    model = FakeModel(_finalize_replies(64, "invalid"))

    result = AgentEngine(model, CountingExecutor(), event_sink=ledger).run(state)

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert len(model.calls) == 2
    live = circuit_from_state(state)
    restored = restore_progress_circuit(store, root)
    assert restored == live
    assert restored.trip_reason == PROGRESS_REASON_TOOL_ERROR
    assert restored.error_streak == 2
    store.close()


def test_restart_mid_finalize_streak_trips_on_the_next_refusal(tmp_path):
    store = Store(tmp_path / "finalize-restart.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-before-restart")
    user = {"role": "user", "content": "What is 6 * 7?"}
    ledger.append_user(user)
    AgentEngine(
        FakeModel(_finalize_replies(1, "invalid")),
        CountingExecutor(),
        event_sink=ledger,
        max_turns=1,
    ).run([user])

    restored = restore_progress_circuit(store, root)
    assert restored.error_streak == 1
    assert not restored.tripped
    state = RunState([user], max_turns=10)
    attach_progress_circuit(state, restored)
    engine, model, executor = _engine(_finalize_replies(3, "invalid"), max_turns=10)
    result = engine.run(state)

    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert len(model.calls) == 1
    store.close()


@pytest.mark.parametrize(
    ("kinds", "trip_reason"),
    [
        (["invalid", "invalid"], PROGRESS_REASON_TOOL_ERROR),
        (["invalid", "invalid", "invalid"], PROGRESS_REASON_TOOL_ERROR),
        (["malformed", "malformed"], PROGRESS_REASON_MALFORMED),
        (["invalid", "unbulleted", "invalid"], None),
    ],
)
def test_refused_finalize_groups_rebuild_the_live_circuit(tmp_path, kinds, trip_reason):
    live, restored = _live_and_restored_finalize(tmp_path, kinds)

    assert restored == live
    assert restored.trip_reason == trip_reason


def test_an_accepted_finalize_never_moves_the_circuit_live_or_rebuilt(tmp_path):
    """An accepted finalization ends the run, so it can never be part of a
    loop. It is not observed at all: counted like a native call, identical
    accepted results would build a same-action streak, and one after a
    refusal would reset the error streak the refusal started."""
    refused, _ = _live_and_restored_finalize(tmp_path, ["invalid"], name="refused")
    live, restored = _live_and_restored_finalize(
        tmp_path, ["invalid", "valid", "valid", "valid"], name="then-accepted"
    )
    assert live == restored == refused
    assert refused.error_streak == 1

    live, restored = _live_and_restored_finalize(
        tmp_path, ["valid"] * 4, name="accepted"
    )
    assert live == restored == ProgressCircuit()


def _stop_detail(replies, executor=None, *, max_turns=20):
    from openai4s.agent.recovery import progress_stop_detail

    state = RunState([{"role": "user", "content": "look around"}], max_turns=max_turns)
    engine, _, _ = _engine(replies, executor, max_turns=max_turns)
    result = engine.run(state)
    names = [call.name for call in result.last_reply.tool_calls]
    return progress_stop_detail(
        result.progress_reason, circuit_from_state(state), names
    )


def test_a_stop_reports_which_call_repeated_and_how_often():
    from openai4s.agent.recovery import no_progress_notice, no_progress_step

    detail = _stop_detail(
        _native_replies(8, name="query", arguments={"sql": "SELECT 1"})
    )

    assert detail == {
        "reason": PROGRESS_REASON_SAME_ACTION,
        "count": 5,
        "tools": ["query"],
        "target": "",
    }
    english = no_progress_notice(detail, "en")
    assert (
        "Stopped repeating actions: the model sent the identical `query` call 5 "
        "times in a row and its result never changed." in english
    )
    assert no_progress_step(detail, "en") == {
        "kind": "loop",
        "title": "Repeated query × 5",
        "input": {"tools": ["query"], "count": 5, "reason": "same_action"},
        "summary": "same arguments, same result",
    }


def test_a_same_target_stop_names_the_file_but_not_a_spilled_output():
    from openai4s.agent.recovery import no_progress_notice

    detail = _stop_detail(_reads(12))
    assert detail == {
        "reason": PROGRESS_REASON_SAME_TARGET,
        "count": 8,
        "tools": ["read_text_file"],
        "target": "notes/protocol.txt",
    }
    assert (
        "模型对 `notes/protocol.txt` 调用了 8 次 `read_text_file`"
        in no_progress_notice(detail, "zh")
    )

    spilled = _stop_detail(_reads(12, path=".openai4s/context/" + "ab" * 32 + ".txt"))
    notice = no_progress_notice(spilled, "zh")
    assert "模型对一份已存档的工具输出调用了 8 次 `read_text_file`" in notice
    assert ".openai4s" not in notice


@pytest.mark.parametrize("language", ["en", "zh"])
def test_a_stop_without_a_recorded_cause_keeps_the_plain_notice(language):
    from openai4s.agent.recovery import no_progress_notice, no_progress_step

    notice = no_progress_notice(None, language)
    assert ("Stopped repeating actions." in notice) or ("已停止重复动作。" in notice)
    assert no_progress_step(None, language) is None
    # A stop with no tool to point at (empty replies) says so and draws no card.
    empty = {
        "reason": PROGRESS_REASON_EMPTY_REPLY,
        "count": 2,
        "tools": [],
        "target": "",
    }
    assert ("empty reply 2 times" in no_progress_notice(empty, language)) or (
        "连续 2 次返回空回复" in no_progress_notice(empty, language)
    )
    assert no_progress_step(empty, language) is None


def test_an_unsent_cell_stop_says_what_was_promised_in_both_languages():
    from openai4s.agent.recovery import (
        no_progress_notice,
        no_progress_step,
        progress_stop_detail,
        recovery_message,
    )

    circuit = ProgressCircuit(unsent_cell_count=5)
    circuit.trip_reason = PROGRESS_REASON_UNSENT_CELL
    detail = progress_stop_detail(PROGRESS_REASON_UNSENT_CELL, circuit, ["list_dir"])

    # The calls sent instead differ each time and have their own cards.
    assert detail == {
        "reason": PROGRESS_REASON_UNSENT_CELL,
        "count": 5,
        "tools": [],
        "target": "",
    }
    assert no_progress_step(detail, "en") is None
    assert (
        "Stopped repeating actions: the model said 5 times that it would run a "
        "code cell, but sent only tool calls and no code ran."
        in no_progress_notice(detail, "en")
    )
    assert "模型 5 次说要运行单元，却每次都只发了工具调用" in no_progress_notice(
        detail, "zh"
    )
    note = recovery_message("no_progress", progress_reason=PROGRESS_REASON_UNSENT_CELL)
    assert note is not None
    assert "kept saying a code cell would run but sent tool calls" in note["content"]


def test_a_stop_detail_carries_no_arguments_or_unsafe_names():
    from openai4s.agent.recovery import progress_stop_detail

    circuit = ProgressCircuit()
    circuit.trip_reason = PROGRESS_REASON_TOOL_ERROR
    circuit.error_streak = 2
    detail = progress_stop_detail(
        PROGRESS_REASON_TOOL_ERROR, circuit, ["read_text_file", "x`; rm -rf /", 7]
    )
    assert detail == {
        "reason": PROGRESS_REASON_TOOL_ERROR,
        "count": 2,
        "tools": ["read_text_file"],
        "target": "",
    }
    assert progress_stop_detail(None, circuit, ["query"]) is None
