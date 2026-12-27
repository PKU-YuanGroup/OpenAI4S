"""Whether Stop can stop a session that has work waiting.

`stop_kernel` cancelled the running execution and then submitted its own
lifecycle ticket to the same FIFO — so anything already queued ran first. That
is not merely slow: a turn admitted after `stop_requested` is set blocks on
`stop_finished` the moment it submits anything, and `stop_finished` is what
Stop sets when it completes. Stop waits for the queue; the queue waits for
Stop.

Measured before the fix, with a running turn that cancelled correctly and three
items queued behind it: no return after 40 seconds. With nothing queued it
returned in 0.1s, which is why this went unnoticed — the tests stopped idle
sessions.

`cancel_queued` already existed on the coordinator. It is deliberately exact —
one ticket, matched on id and owner — because a queued cancellation must never
disturb a sibling. Right for a user cancelling one item, wrong for "stop this
session's kernel", where everything waiting is waiting for a kernel that is
going away. The lifecycle drain is the missing caller, not a missing mechanism.

Two moments were left in which Stop and an execution still waited for each
other. The running turn could end between its cancel and the drain, which let
the first item in the queue start. And an execution that had just been given
its turn, and had not taken ``turn_lock`` yet, waited for the Stop that stood
behind it in the queue.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@pytest.fixture
def session(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = runner.store
    store.create_project(name="p", description="", context="")
    project_id = [p["project_id"] for p in store.list_projects()][0]
    frame_id = runner.create_session(project_id)
    return runner, frame_id, project_id


def _hold_the_head(runner, state):
    """Occupy the queue head with a turn that honours cancellation, which is
    what a real agent turn does — `EventCancellation(st.cancel)`."""
    ticket = runner._queue_execution(
        state, owner="agent", owner_id="head", reason="running turn"
    )
    running = threading.Event()

    def _run():
        with runner.executions.admitted(ticket, cancel_event=state.cancel):
            running.set()
            deadline = time.time() + 60
            while time.time() < deadline and not state.cancel.is_set():
                time.sleep(0.02)

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    assert running.wait(5)
    return thread


def _stop_within(runner, frame_id, project_id, seconds):
    out: dict = {}

    def _stop():
        try:
            out["value"] = runner.stop_kernel(frame_id, project_id)
        except Exception as error:  # noqa: BLE001
            out["value"] = f"{type(error).__name__}: {error}"

    thread = threading.Thread(target=_stop, daemon=True)
    thread.start()
    thread.join(seconds)
    return (None if thread.is_alive() else out.get("value")), thread.is_alive()


def test_stop_returns_with_work_queued_behind_the_running_turn(session):
    """The defect. Everything below the first assertion is unreachable if Stop
    never returns, which is what made this a hang rather than a delay."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    _hold_the_head(runner, state)
    for index in range(3):
        runner._queue_execution(
            state, owner="agent", owner_id=f"queued-{index}", reason="follow-up"
        )
    assert len(runner.executions.snapshot(frame_id).get("queue", [])) == 3

    result, still_running = _stop_within(runner, frame_id, project_id, 30)
    assert not still_running, "stop_kernel did not return with 3 items queued"
    assert result["ok"] is True
    assert result["state"] == "stopped"


def test_the_queued_work_is_reported_rather_than_silently_dropped(session):
    """A follow-up the user submitted and that will never run is something they
    are entitled to know about — the same rule as a referenced file dropped
    from a prompt."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    _hold_the_head(runner, state)
    for index in range(2):
        runner._queue_execution(
            state, owner="agent", owner_id=f"queued-{index}", reason="follow-up"
        )

    result, still_running = _stop_within(runner, frame_id, project_id, 30)
    assert not still_running
    assert len(result["cancelled_queued"]) == 2


def test_the_receipt_names_exactly_the_executions_that_were_waiting(session):
    """Both Stop controls show how many ids this lists as the number of items
    cancelled: a chat follow-up and a Notebook Cell that waited, never the turn
    that was running."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    _hold_the_head(runner, state)
    queued = [
        runner._queue_execution(
            state, owner=owner, owner_id=f"queued-{owner}", reason="waiting"
        ).execution_id
        for owner in ("agent", "user_repl")
    ]

    result, still_running = _stop_within(runner, frame_id, project_id, 30)
    assert not still_running
    assert result == {
        "ok": True,
        "state": "stopped",
        "frame_id": frame_id,
        "cancelled_queued": queued,
    }


def test_a_restart_does_not_run_what_the_stop_cancelled(session):
    """What the question before a Stop promises: the running Cell ends, and the
    two behind it never run. Real Cells on a real kernel: each leaves a file,
    and the session runs one at a time in order, so a Cell that came back would
    have run before the one submitted after the restart."""
    runner, frame_id, project_id = session
    workspace = Path(runner._state(frame_id, project_id).local_workspace)
    try:
        head = runner.submit_repl(
            frame_id,
            project_id,
            "import time\nopen('ran-head', 'w').close()\ntime.sleep(120)",
        )
        deadline = time.monotonic() + 120
        while not (workspace / "ran-head").exists():
            assert time.monotonic() < deadline, "the running Cell never started"
            time.sleep(0.02)
        queued = [
            runner.submit_repl(
                frame_id, project_id, f"open('ran-queued-{index}', 'w').close()"
            )
            for index in range(2)
        ]

        result, still_running = _stop_within(runner, frame_id, project_id, 60)
        assert not still_running
        assert result["cancelled_queued"] == [job.execution_id for job in queued]
        assert head.done.wait(30)
        assert head.result["cell"]["status"] == "interrupted"
        for job in queued:
            assert job.done.wait(30)
            assert job.result["status"] == "cancelled"

        assert runner.start_kernel(frame_id, project_id)["state"] == "running"
        later = runner.submit_repl(
            frame_id, project_id, "open('ran-later', 'w').close()"
        )
        assert later.done.wait(120)
        assert sorted(path.name for path in workspace.glob("ran-*")) == [
            "ran-head",
            "ran-later",
        ]
        assert runner.executions.snapshot(frame_id)["queue"] == []
    finally:
        runner.close()


def test_stop_returns_when_the_running_turn_ends_at_once(session, monkeypatch):
    """The turn may be over before Stop does anything else: what waited behind
    it must not start, and the receipt still names it."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    head = _hold_the_head(runner, state)
    queued = [
        runner._queue_execution(
            state, owner="agent", owner_id=f"queued-{index}", reason="follow-up"
        )
        for index in range(2)
    ]
    cancel = runner._cancel_current_for_lifecycle

    def cancel_and_let_it_end(*args, **kwargs):
        result = cancel(*args, **kwargs)
        head.join(20)
        assert not head.is_alive()
        return result

    monkeypatch.setattr(runner, "_cancel_current_for_lifecycle", cancel_and_let_it_end)

    result, still_running = _stop_within(runner, frame_id, project_id, 30)
    assert not still_running, "Stop waited for the item that took the turn's place"
    assert result["cancelled_queued"] == [ticket.execution_id for ticket in queued]
    assert all(ticket.started_at is None for ticket in queued)


def _start_only_once_a_stop_waits(runner, state, monkeypatch, method):
    """Hold ``runner.<method>`` between its admission and ``turn_lock`` until a
    Stop has taken its place in the queue. A busy machine does it by itself."""
    entered = threading.Event()
    body = getattr(runner, method)

    def late(*args, **kwargs):
        entered.set()
        deadline = time.monotonic() + 20
        while not (
            state.stop_requested.is_set()
            and runner.executions.snapshot(state.root_frame_id)["queue"]
        ):
            assert time.monotonic() < deadline, "no Stop came"
            time.sleep(0.005)
        return body(*args, **kwargs)

    monkeypatch.setattr(runner, method, late)
    return entered


def test_stop_returns_when_it_comes_as_a_cell_starts(session, monkeypatch):
    """The Cell has its turn and Stop waits behind it, so the Cell must not
    wait for the Stop. None of its code runs, it says so, and the session can
    be used again."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    workspace = Path(state.local_workspace)
    entered = _start_only_once_a_stop_waits(runner, state, monkeypatch, "run_repl")
    try:
        job = runner.submit_repl(frame_id, project_id, "open('ran', 'w').close()")
        assert entered.wait(20)

        result, still_running = _stop_within(runner, frame_id, project_id, 60)
        assert not still_running, "Stop and the Cell waited for each other"
        assert result["state"] == "stopped"
        assert result["cancelled_queued"] == []
        assert job.done.wait(20)
        assert job.result["cell"]["status"] == "interrupted"
        assert not (workspace / "ran").exists()

        monkeypatch.undo()
        later = runner.submit_repl(
            frame_id, project_id, "open('ran-later', 'w').close()"
        )
        assert later.done.wait(120)
        assert (workspace / "ran-later").exists()
        assert not (workspace / "ran").exists()
    finally:
        runner.close()


def test_stop_returns_when_it_comes_as_a_turn_starts(session, monkeypatch):
    """The same for a message: no model call is made, and the turn ends as
    cancelled with the message kept, as it does when Stop comes a little later."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    callers: list[str] = []

    def chat(*args, **kwargs):
        callers.append(threading.current_thread().name)
        raise RuntimeError("no model in this test")

    monkeypatch.setattr(gateway_mod, "chat", chat)
    entered = _start_only_once_a_stop_waits(runner, state, monkeypatch, "run_message")

    job = runner.submit_message(frame_id, project_id, "What is in this folder?")
    assert entered.wait(20)
    result, still_running = _stop_within(runner, frame_id, project_id, 60)

    assert not still_running, "Stop and the turn waited for each other"
    assert result["state"] == "stopped"
    assert job.done.wait(20)
    assert job.result["status"] == "cancelled"
    # The session's title is asked for on a thread of its own.
    assert [name for name in callers if not name.startswith("os-title-")] == []
    stored = runner.store.list_branch_messages(frame_id, limit=None)
    assert [row["role"] for row in stored][:1] == ["user"]
    assert runner.executions.snapshot(frame_id)["owner"] is None


@pytest.mark.parametrize("way", ["stop", "delete"])
def test_a_review_that_holds_the_turn_does_not_hold_up_a_stop(
    session, monkeypatch, way
):
    """A person asked for the review. It holds the session's turn without a place
    in the queue, so nothing that cancels the queue reaches it: Stop and the
    deletion waited until the reviewer's model had answered, up to two minutes."""
    runner, frame_id, project_id = session
    runner.store.add_message(root_frame_id=frame_id, role="user", content="request")
    asked, answer = threading.Event(), threading.Event()

    def reviewer(*args, **kwargs):
        asked.set()
        answer.wait(60)
        return {"verdict": "pass", "summary": "fine", "issues": [], "usage": {}}

    monkeypatch.setattr(gateway_mod, "review_evidence", reviewer)
    review = runner.submit_review(frame_id, project_id)
    try:
        assert asked.wait(20)
        if way == "stop":
            result, still_running = _stop_within(runner, frame_id, project_id, 20)
            assert not still_running, "Stop waited for the reviewer's model"
            assert result["state"] == "stopped"
            card = [
                step
                for step in runner.store.list_steps(frame_id)
                if step["kind"] == "review"
            ][-1]
            assert card["status"] == "cancelled"
        else:
            deletion = threading.Thread(
                target=runner.delete_session, args=(frame_id,), daemon=True
            )
            deletion.start()
            deletion.join(20)
            assert not deletion.is_alive(), "the deletion waited for the model"
            assert runner.store.get_frame(frame_id) is None
        assert review.done.wait(10)
        assert review.result["status"] == "cancelled"
    finally:
        answer.set()


def test_the_queue_is_actually_empty_afterwards(session):
    """Reporting the ids is not the same as cancelling the tickets."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    _hold_the_head(runner, state)
    for index in range(3):
        runner._queue_execution(
            state, owner="agent", owner_id=f"queued-{index}", reason="follow-up"
        )

    _result, still_running = _stop_within(runner, frame_id, project_id, 30)
    assert not still_running
    assert runner.executions.snapshot(frame_id).get("queue") == []


def test_stopping_an_idle_session_is_unchanged(session):
    """The path every existing test took, and the reason this was invisible."""
    runner, frame_id, project_id = session
    result, still_running = _stop_within(runner, frame_id, project_id, 30)
    assert not still_running
    assert result["ok"] is True
    assert result["cancelled_queued"] == []
