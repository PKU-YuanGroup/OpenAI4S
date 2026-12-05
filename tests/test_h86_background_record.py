"""H-86: a background job's end is recorded for the user and the model.

A Stop that also stopped the turn's background job left nothing in the
conversation; the task strip just emptied, and the agent later asserted the
job was unaffected. Now an agent-launched job's end (completed / failed /
stopped, by whom, how long, the last line printed) is stored as a conversation
row with a ``background_exec`` record, streamed as ``background_exec_finished``,
and queued as one note the model reads at its next model-call boundary,
recorded in the Action Ledger so a rebuilt history has it too.
"""

from __future__ import annotations

import threading
import time
from contextlib import nullcontext
from types import SimpleNamespace

from openai4s.agent.ledger import RuntimeActionLedger, restore_action_history
from openai4s.kernel.background import BackgroundExecutor
from openai4s.server.background_record import (
    BackgroundOutcomeRecorder,
    claim_background_notes,
    project_message_background_exec,
    record_background_finished,
)
from openai4s.store import Store


class _GatedKernel:
    def __init__(self) -> None:
        self.release = threading.Event()
        self.interrupted = False

    def execute(self, code, origin="agent", on_chunk=None):
        del code, origin
        if on_chunk is not None:
            on_chunk("epoch 1 loss 0.9\nepoch 2 loss 0.5\n")
        self.release.wait(30)
        if self.interrupted:
            return {"interrupted": True}
        return {"error": None}

    def interrupt(self):
        self.interrupted = True
        self.release.set()

    def kill_worker(self):
        self.release.set()

    def shutdown(self):
        self.release.set()


def _executor(kernel, records):
    return BackgroundExecutor(
        lambda: kernel,
        dispatcher=None,
        lifetime_factory=lambda: BackgroundOutcomeRecorder(
            nullcontext(), records.append
        ),
    )


def _wait_for_output(executor, exec_id):
    deadline = time.monotonic() + 10
    while "epoch 2" not in executor.peek(exec_id)["stdout"]:
        assert time.monotonic() < deadline
        time.sleep(0.02)


def test_a_job_the_user_stopped_is_recorded_with_duration_and_last_line():
    kernel, records = _GatedKernel(), []
    executor = _executor(kernel, records)
    exec_id = executor.launch("train()", turn_id="turn-1")["exec_id"]
    try:
        _wait_for_output(executor, exec_id)
        # What a turn's Stop does to the jobs that turn started.
        assert executor.stop_turn("turn-1", grace_s=1.0) == [exec_id]
        assert executor.wait(exec_id, 10)["status"] == "interrupted"
    finally:
        executor.shutdown(timeout_per_job=1.0)
    assert len(records) == 1
    record = records[0]
    assert record["exec_id"] == exec_id
    assert record["state"] == "stopped"
    assert record["stopped_by"] == "user"
    assert isinstance(record["duration_ms"], int) and record["duration_ms"] >= 0
    assert record["last_line"] == "epoch 2 loss 0.5"


def test_a_completed_job_is_recorded_and_a_notebook_job_is_not():
    kernel, records = _GatedKernel(), []
    executor = _executor(kernel, records)
    agent_id = executor.launch("train()")["exec_id"]
    try:
        _wait_for_output(executor, agent_id)
        kernel.release.set()
        assert executor.wait(agent_id, 10)["status"] == "done"
        notebook_kernel = _GatedKernel()
        notebook_kernel.release.set()
        executor._kernel_factory = lambda: notebook_kernel
        user_id = executor.launch("train()", origin="user")["exec_id"]
        assert executor.wait(user_id, 10)["done"] is True
    finally:
        executor.shutdown(timeout_per_job=1.0)
    assert [(r["exec_id"], r["state"]) for r in records] == [(agent_id, "completed")]
    assert "stopped_by" not in records[0]


def test_the_record_reaches_the_conversation_and_the_model_once(tmp_path):
    store = Store(tmp_path / "h86.db")
    root = store.new_frame(project_id="default", status="ready")
    session = SimpleNamespace(
        root_frame_id=root,
        branch_id=None,
        background_notes=[],
        background_notes_lock=threading.Lock(),
    )
    events: list[dict] = []
    record = {
        "exec_id": "exec-abc",
        "state": "stopped",
        "stopped_by": "user",
        "duration_ms": 218_000,
        "last_line": "epoch 7 loss 0.21",
    }
    try:
        record_background_finished(store, session, record, events.append)

        rows = store.list_messages(root)
        assert len(rows) == 1 and rows[0]["role"] == "assistant"
        assert project_message_background_exec(rows[0]) == record
        assert events[0]["type"] == "background_exec_finished"
        assert events[0]["background_exec"] == record

        ledger = RuntimeActionLedger(store, root, "turn-next")
        notes = claim_background_notes(session, ledger)
        assert len(notes) == 1 and notes[0]["role"] == "system"
        text = notes[0]["content"]
        assert text.startswith(
            "[Background job ended] exec-abc was stopped by the user"
        )
        assert "after 3 min 38 s" in text
        assert "epoch 7 loss 0.21" in text
        assert claim_background_notes(session, ledger) == []

        rebuilt = restore_action_history(store, root)
        assert {"role": "system", "content": text} in rebuilt
    finally:
        store.close()


def test_the_projection_keeps_only_the_closed_vocabulary():
    message = {
        "metadata": {
            "background_exec": {
                "exec_id": "exec-1",
                "state": "failed",
                "stopped_by": "someone",
                "duration_ms": 5,
                "secret": "x",
            }
        }
    }
    assert project_message_background_exec(message) == {
        "exec_id": "exec-1",
        "state": "failed",
        "duration_ms": 5,
    }
    assert project_message_background_exec({"metadata": {"cancelled": {}}}) is None


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def test_the_next_turn_reads_a_note_queued_after_the_last_one(monkeypatch, tmp_path):
    from openai4s.agent.ledger import reduce_action_groups
    from openai4s.config import Config, LLMConfig
    from openai4s.server import gateway as gateway_mod

    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        ),
        _Hub(),
    )
    dispatcher = SimpleNamespace(last_output=None)
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")

    def ensure_runtime(state):
        if state.dispatcher is not dispatcher:
            state.dispatcher = dispatcher
            state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    seen: list[list[dict]] = []

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": "The job was stopped.", "usage": {}}

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    try:
        state = runner._state(frame_id, "default")
        # The job ended after the previous turn: no turn is started for it.
        record_background_finished(
            runner.store,
            state,
            {"exec_id": "exec-9", "state": "stopped", "stopped_by": "user"},
            None,
        )
        runner.run_message(frame_id, "default", "Is the training still running?")
        rebuilt = reduce_action_groups(runner.store.list_action_groups(frame_id))
    finally:
        runner.close()

    def notes(messages):
        return [
            m
            for m in messages
            if m.get("role") == "system"
            and str(m.get("content")).startswith("[Background job ended] exec-9")
        ]

    assert len(notes(seen[0])) == 1
    assert len(notes(rebuilt)) == 1
    assert state.background_notes == []
