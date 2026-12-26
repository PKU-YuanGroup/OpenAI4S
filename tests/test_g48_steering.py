"""G-48: a queued message can join the running turn at its next step.

Send still queues and Stop is still separate; "Insert at next step" marks a
queued message, and the running Web turn takes it at its next model-call
boundary -- after the tool batch or Cell it was executing has its result --
without stopping. These tests drive the real ``SessionRunner`` turn with a
fake model, and check what reached the model, the transcript, the queue and
the Action Ledger that resume and branch fork rebuild history from.
"""

from __future__ import annotations

import copy
import json
import threading
import time

import pytest

from openai4s.agent.ledger import restore_action_history
from openai4s.config import Config, LLMConfig
from openai4s.llm.messages import (
    _anthropic_messages,
    _gemini_contents,
    _openai_messages,
    _responses_input,
)
from openai4s.server import gateway as gateway_mod
from openai4s.server import steering
from openai4s.server.errors import GatewayError
from tests._timing import RENDEZVOUS_TIMEOUT

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        def emit(event: dict) -> None:
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        event.setdefault("root_frame_id", root_frame_id)
        self.events.append(event)


def _native_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "id": call_id,
        "wire_id": call_id,
        "name": name,
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments, separators=(",", ":")),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }


def _runner(monkeypatch, tmp_path, dispatcher, *, max_turns: int = 4):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=max_turns,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    runner.store.update_frame(frame_id, name="Steering session")

    def ensure_runtime(state):
        state.dispatcher = dispatcher
        if not state.messages:
            state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    return runner, hub, frame_id


def _submit_cell() -> dict:
    return {
        "content": (
            "```python\n" "host.submit_output({'files': []}, ['done'])\n" "```"
        ),
        "usage": {},
    }


def _fake_execute(state, code, origin, emit, stream=True, language="python"):
    del code, origin, emit, stream, language
    state.dispatcher.last_output = {"output": {"files": []}, "completion_bullets": []}
    return {"result": {"stdout": "", "stderr": "", "error": None}}


def _queued_job(runner, frame_id, text):
    """Queue ``text`` behind the running turn and return its job."""

    job = runner.submit_message(frame_id, "default", text)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        queue = runner.executions.snapshot(frame_id).get("queue") or []
        if any(item.get("execution_id") == job.execution_id for item in queue):
            return job
        time.sleep(0.01)
    raise AssertionError("the follow-up never reached the queue")


def test_a_marked_message_joins_the_running_turn_after_the_tool_result(
    monkeypatch, tmp_path
):
    """The regression: without G-48 the second model call never sees the
    follow-up, which instead runs as a turn of its own after this one."""

    holder: dict = {}

    class Dispatcher:
        last_output = None

        def __call__(self, method, args):
            # The tool runs inside the turn: queue a follow-up now and ask
            # for it at the next step, as the queue strip's action does.
            job = _queued_job(runner, frame_id, "Also plot the residuals")
            holder["job"] = job
            holder["steer"] = steering.request_steer(runner, frame_id, job.execution_id)
            return {"entries": [{"name": "fit.csv", "type": "file"}]}

    runner, hub, frame_id = _runner(monkeypatch, tmp_path, Dispatcher())
    call = _native_call("call-list", "list_dir", {"path": "."})
    model_calls: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        del cfg, on_delta, kwargs
        model_calls.append(copy.deepcopy(list(messages)))
        if len(model_calls) == 1:
            return {
                "content": "Listing files.",
                "usage": {},
                "tool_calls": [call],
                "assistant_message": {
                    "role": "assistant",
                    "content": "Listing files.",
                    "tool_calls": [call],
                },
            }
        return _submit_cell()

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(runner, "_execute_and_log", _fake_execute)
    try:
        result = runner.run_message(frame_id, "default", "Fit the model")
        job = holder["job"]
        assert job.done.wait(5)

        assert result["status"] == "completed"
        assert holder["steer"]["steer"] is True
        # Two model calls in all: the follow-up did not run as its own turn.
        assert len(model_calls) == 2
        second = model_calls[1]
        assert [m["role"] for m in second[-3:]] == ["assistant", "tool", "user"]
        assert second[-2]["tool_call_id"] == "call-list"
        assert "fit.csv" in second[-2]["content"]
        assert second[-1]["content"] == steering.model_text("Also plot the residuals")
        assert job.wait_result()["status"] == "steered"

        # The transcript stores it as the user's row, marked as steering.
        users = [
            row
            for row in runner.store.list_messages(frame_id)
            if row.get("role") == "user"
        ]
        assert [row["content"] for row in users] == [
            "Fit the model",
            "Also plot the residuals",
        ]
        metadata = users[1].get("metadata") or {}
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        assert metadata.get("steering") is True
        delivered = [e for e in hub.events if e.get("type") == "steering_delivered"]
        assert [e["execution_id"] for e in delivered] == [job.execution_id]
        live_user = [
            e
            for e in hub.events
            if e.get("type") == "user_message" and e.get("steering")
        ]
        assert live_user and live_user[0]["execution_id"] == job.execution_id
        assert not (runner.executions.snapshot(frame_id).get("queue") or [])

        # Resume rebuilds the history the turn sent: same order, same text.
        st = runner._existing_state(frame_id)
        live = [m for m in st.messages if m.get("role") != "system"]
        restored = restore_action_history(runner.store, frame_id)
        assert [m["role"] for m in restored] == [m["role"] for m in live]
        assert [m.get("content") for m in restored if m["role"] == "user"] == [
            m.get("content") for m in live if m["role"] == "user"
        ]

        # A branch forked after the turn inherits the same prefix.
        groups = runner.store.list_action_groups(frame_id, branch_id=frame_id)
        checkpoint = runner.store.create_session_checkpoint(
            root_frame_id=frame_id,
            branch_id=frame_id,
            reason="fork base",
            workspace_tree_id="a" * 64,
            action_cursor=max(int(g.get("ordinal") or 0) for g in groups),
        )
        runner.store.fork_session_branch(
            root_frame_id=frame_id,
            from_checkpoint_id=checkpoint["checkpoint_id"],
            branch_id="branch-after-steer",
        )
        forked = restore_action_history(
            runner.store, frame_id, branch_id="branch-after-steer"
        )
        assert forked == restored
    finally:
        runner.close()


def test_a_steering_message_waits_for_a_blocked_tool_and_never_answers_it(
    monkeypatch, tmp_path
):
    """A tool that waits (an approval, an ``ask_user`` question) gets its own
    answer; the steering text arrives only after that result."""

    release = threading.Event()
    entered = threading.Event()

    class Dispatcher:
        last_output = None

        def __call__(self, method, args):
            entered.set()
            assert release.wait(10)
            return {"entries": [{"name": "answered-by-its-own-route", "type": "file"}]}

    runner, hub, frame_id = _runner(monkeypatch, tmp_path, Dispatcher())
    call = _native_call("call-wait", "list_dir", {"path": "."})
    model_calls: list[list[dict]] = []

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        del cfg, on_delta, kwargs
        model_calls.append(copy.deepcopy(list(messages)))
        if len(model_calls) == 1:
            return {
                "content": "",
                "usage": {},
                "tool_calls": [call],
                "assistant_message": {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [call],
                },
            }
        return _submit_cell()

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(runner, "_execute_and_log", _fake_execute)
    outcome: dict = {}
    turn = threading.Thread(
        target=lambda: outcome.update(
            runner.run_message(frame_id, "default", "Wait for me")
        )
    )
    try:
        turn.start()
        assert entered.wait(RENDEZVOUS_TIMEOUT)
        job = _queued_job(runner, frame_id, "Use log scale")
        steering.request_steer(runner, frame_id, job.execution_id)
        time.sleep(0.1)
        # Still blocked: nothing was delivered, the tool has no result yet.
        assert not [e for e in hub.events if e.get("type") == "steering_delivered"]
        assert len(model_calls) == 1
        release.set()
        turn.join(10)
        assert outcome.get("status") == "completed"
        second = model_calls[1]
        assert second[-2]["role"] == "tool"
        assert "answered-by-its-own-route" in second[-2]["content"]
        assert "Use log scale" not in second[-2]["content"]
        assert second[-1]["content"] == steering.model_text("Use log scale")
    finally:
        release.set()
        turn.join(10)
        runner.close()


def test_a_marked_message_left_when_the_turn_ends_runs_as_a_follow_up(
    monkeypatch, tmp_path
):
    """No boundary after the mark (the reply finished the turn): the message
    is not lost; it runs as the ordinary next turn."""

    class Dispatcher:
        last_output = None

        def __call__(self, method, args):
            return {}

    runner, _hub, frame_id = _runner(monkeypatch, tmp_path, Dispatcher())
    model_calls: list[list[dict]] = []
    holder: dict = {}

    def fake_chat(messages, cfg, on_delta=None, **kwargs):
        del cfg, on_delta, kwargs
        model_calls.append(copy.deepcopy(list(messages)))
        if len(model_calls) == 1:
            job = _queued_job(runner, frame_id, "One more thing")
            holder["job"] = job
            steering.request_steer(runner, frame_id, job.execution_id)
        return _submit_cell()

    monkeypatch.setattr(gateway_mod, "chat", fake_chat)
    monkeypatch.setattr(runner, "_execute_and_log", _fake_execute)
    try:
        runner.run_message(frame_id, "default", "Finish quickly")
        job = holder["job"]
        assert job.done.wait(RENDEZVOUS_TIMEOUT)
        assert job.wait_result()["status"] == "completed"
        # Its own turn: the request is the last user message of a new call.
        assert len(model_calls) == 2
        assert model_calls[1][-1]["content"].startswith("One more thing")
        assert steering.STEERING_PREAMBLE not in model_calls[1][-1]["content"]
    finally:
        runner.close()


def test_the_route_refuses_what_cannot_be_steered(monkeypatch, tmp_path):
    class Dispatcher:
        last_output = None

        def __call__(self, method, args):
            return {}

    runner, _hub, frame_id = _runner(monkeypatch, tmp_path, Dispatcher())
    try:
        with pytest.raises(GatewayError) as idle:
            steering.request_steer(runner, frame_id, "exec-none")
        assert idle.value.error_code == "no_running_turn"

        state = runner._state(frame_id, "default")
        hold = runner._queue_execution(
            state, owner="agent", owner_id="job-running", reason="test hold"
        )
        owner = runner.executions.snapshot(frame_id).get("owner") or {}
        assert owner.get("execution_id") == hold.execution_id
        with pytest.raises(GatewayError) as missing:
            steering.request_steer(runner, frame_id, "exec-none")
        assert missing.value.error_code == "not_queued"

        pinned = runner.submit_message(
            frame_id, "default", "With a file", attachments=[{"artifact_id": "a"}]
        )
        assert pinned.steer_text == ""
        with pytest.raises(GatewayError) as unsupported:
            steering.request_steer(runner, frame_id, pinned.execution_id)
        assert unsupported.value.error_code == "steer_not_supported"

        state.plan = True
        plain = runner.submit_message(frame_id, "default", "plain words")
        with pytest.raises(GatewayError) as plan:
            steering.request_steer(runner, frame_id, plain.execution_id)
        assert plan.value.error_code == "steer_unavailable_plan"
        state.plan = False
        runner.executions.drain_queued(frame_id, reason="test over")
        runner.executions._coordinator.complete(hold)
    finally:
        runner.close()


_HISTORY = [
    {"role": "system", "content": "sys"},
    {"role": "user", "content": "Fit the model"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [_native_call("call-1", "list_dir", {"path": "."})],
    },
    {
        "role": "tool",
        "tool_call_id": "call-1",
        "wire_id": "call-1",
        "name": "list_dir",
        "content": "fit.csv",
    },
    {"role": "user", "content": steering.model_text("Also plot the residuals")},
]


def test_every_wire_sends_the_steering_text_after_the_tool_result():
    """A user text after a batch's results is legal on each wire: the result
    still immediately answers its call, and the text follows it."""

    chat = _openai_messages(_HISTORY)
    assert [m["role"] for m in chat] == ["system", "user", "assistant", "tool", "user"]
    assert chat[3]["tool_call_id"] == "call-1"

    _system, conv = _anthropic_messages(_HISTORY)
    assert [m["role"] for m in conv] == ["user", "assistant", "user", "user"]
    assert conv[2]["content"][0]["type"] == "tool_result"
    assert conv[2]["content"][0]["tool_use_id"] == "call-1"
    assert "Also plot the residuals" in json.dumps(conv[3])

    _system, contents = _gemini_contents(_HISTORY)
    assert [c["role"] for c in contents] == ["user", "model", "user", "user"]
    assert "functionResponse" in contents[2]["parts"][0]
    assert "Also plot the residuals" in contents[3]["parts"][0]["text"]

    _instructions, items = _responses_input(_HISTORY)
    kinds = [item.get("type") or item.get("role") for item in items]
    assert kinds == ["user", "function_call", "function_call_output", "user"]
    assert items[2]["call_id"] == "call-1"


def test_the_steer_route_answers_through_the_real_handler(tmp_path):
    from openai4s.server import local_auth

    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    try:
        frame_id = runner.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        handler_class = gateway_mod.make_handler(cfg, hub, runner)
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-steer"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None):
            sent["code"] = code
            sent["body"] = json.loads(payload.decode("utf-8"))

        handler._send = _send
        handler.command = "POST"
        handler.path = f"/api/v1/frames/{frame_id}/execution-queue/exec-x/steer"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: local_auth.read_token(tmp_path) or "",
        }
        handler._body = lambda: {}
        handler._route("POST")
        assert sent["code"] == 409
        assert sent["body"].get("code") == "no_running_turn"
    finally:
        runner.close()
