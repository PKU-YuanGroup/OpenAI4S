"""Work that waits, or was just given its turn, when its session moves on.

Opening another branch gives the session a new state, and deleting the session
takes its state away. A request that had read the old one before went on with it:

* a message that had waited for the switch could not be cancelled, nor stopped
  with the kernel, because its signal was the old state's;
* a Stop that had waited for the switch answered "stopped" beside the kernel
  that the new branch had started meanwhile;
* a Start that had waited for it started a kernel for the branch that was left,
  where nothing could reach it;
* a Stop, or a deletion, that had looked the session up just before the switch was
  over did its work on the state that was left, beside the new branch's kernel;
* a review that somebody asked for meanwhile took back the signal of a Stop, and
  the switch went on to run its Cells again;
* what had its turn, but not the session's lock yet, went on after the deletion:
  it left a kernel running, or its message in the database;
* a message that had its turn while a deletion was still looking whether it could
  go on was refused. It was lost when the deletion then refused as well.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s import permissions
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None

    def drop_frame(self, root_frame_id):
        return None


@pytest.fixture
def session(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    runner.store.create_project(name="p", description="", context="")
    project_id = runner.store.list_projects()[0]["project_id"]
    frame_id = runner.create_session(project_id)
    yield runner, frame_id, project_id
    runner.close()


def _in_background(call):
    """Run ``call`` on a thread; ``answer`` has its result, or what it raised."""
    answer: dict = {}

    def run():
        try:
            answer["value"] = call()
        except Exception as error:  # noqa: BLE001 - asserted by the test
            answer["error"] = error

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, answer


def _another_branch(runner, frame_id):
    checkpoint = runner.session_domain.create_checkpoint(frame_id, reason="test")
    return runner.session_domain.fork_branch(
        root_frame_id=frame_id,
        from_checkpoint_id=checkpoint["checkpoint_id"],
        name="other",
    )["branch_id"]


def _switch_and_hold(runner, frame_id, project_id, monkeypatch):
    """Start opening another branch, and hold it before anything has changed."""
    other = _another_branch(runner, frame_id)
    inside, go = threading.Event(), threading.Event()
    prepare = runner.session_domain.prepare_activation

    def held(*args, **kwargs):
        inside.set()
        assert go.wait(60)
        return prepare(*args, **kwargs)

    monkeypatch.setattr(runner.session_domain, "prepare_activation", held)
    switch, answer = _in_background(
        lambda: runner.activate_session_branch(frame_id, project_id, other)
    )
    assert inside.wait(20)
    return switch, answer, go


def _wait_for_the_queue(runner, frame_id, length=1):
    deadline = time.monotonic() + 20
    while len(runner.executions.snapshot(frame_id).get("queue") or []) < length:
        assert time.monotonic() < deadline, "the request never queued"
        time.sleep(0.005)


@pytest.mark.parametrize("way", ["cancel", "stop"])
def test_a_message_that_waited_for_a_switch_can_be_stopped(session, monkeypatch, way):
    runner, frame_id, project_id = session
    runner._state(frame_id, project_id)
    asked, given_up = threading.Event(), threading.Event()

    def chat(*args, should_cancel=None, **kwargs):
        if not kwargs.get("tools"):  # the title, asked for on its own thread
            raise RuntimeError("no model in this test")
        asked.set()
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if should_cancel():
                given_up.set()
                break
            time.sleep(0.01)
        raise RuntimeError("no model in this test")

    monkeypatch.setattr(gateway_mod, "chat", chat)
    switch, _answer, go = _switch_and_hold(runner, frame_id, project_id, monkeypatch)
    before = runner._sessions[frame_id]
    job = runner.submit_message(frame_id, project_id, "What is in this folder?")
    go.set()
    switch.join(60)
    assert asked.wait(30)
    assert runner._sessions[frame_id] is not before

    if way == "cancel":
        answer = runner.cancel(frame_id, job.execution_id, owner=job.execution_owner)
        assert answer["ok"] is True
    else:
        assert runner.stop_kernel(frame_id, project_id)["state"] == "stopped"

    assert given_up.wait(10), "the model call went on"
    assert job.done.wait(30)
    assert job.result["status"] == "cancelled"


def test_a_stop_that_waited_for_a_switch_leaves_no_kernel(session, monkeypatch):
    """The switch restores the variables of the branch, in a kernel that it
    starts for this. Nobody would stop that one."""
    runner, frame_id, project_id = session
    first = runner.submit_repl(frame_id, project_id, "kept = 41")
    assert first.done.wait(120)
    switch, answer, go = _switch_and_hold(runner, frame_id, project_id, monkeypatch)
    stop, stopped = _in_background(lambda: runner.stop_kernel(frame_id, project_id))
    _wait_for_the_queue(runner, frame_id)
    go.set()
    switch.join(120)
    stop.join(120)

    assert stopped["value"]["state"] == "stopped"
    assert answer["value"]["current_branch_id"] != answer["value"]["previous_branch_id"]
    assert not runner._sessions[frame_id].kernels.alive("python")
    assert runner.kernel_status(frame_id)["state"] != "running"


class _HeldBefore:
    """A lock, for one thread that is held when it comes to it."""

    held: threading.Thread | None = None

    def __init__(self, lock):
        self.lock = lock
        self.came, self.go = threading.Event(), threading.Event()

    def __enter__(self):
        if threading.current_thread() is self.held:
            self.came.set()
            assert self.go.wait(60)
        return self.lock.__enter__()

    def __exit__(self, *raised):
        return self.lock.__exit__(*raised)


@pytest.mark.parametrize("way", ["stop", "delete"])
def test_what_looked_the_session_up_before_a_switch_ends_the_new_kernel(session, way):
    """The switch was over a moment later. The Stop then answered "stopped" beside
    the kernel of the new branch, and after the deletion it belonged to nobody."""
    runner, frame_id, project_id = session
    first = runner.submit_repl(frame_id, project_id, "kept = 41")
    assert first.done.wait(120)
    other = _another_branch(runner, frame_id)
    before = runner._sessions[frame_id]
    before.stop_lock = lock = _HeldBefore(before.stop_lock)

    def ask():
        lock.held = threading.current_thread()
        if way == "stop":
            return runner.stop_kernel(frame_id, project_id)["state"]
        return runner.drop_session(frame_id, reason="frame_deleted")

    asking, answer = _in_background(ask)
    assert lock.came.wait(20)
    runner.activate_session_branch(frame_id, project_id, other)
    state = runner._sessions[frame_id]
    assert state is not before and state.kernels.alive("python")
    lock.go.set()
    asking.join(120)

    assert answer == {"value": "stopped" if way == "stop" else True}
    assert not state.kernels.alive("python")
    assert (frame_id in runner._sessions) is (way == "stop")


def test_a_review_does_not_take_back_the_stop_of_a_switch(session, monkeypatch):
    """It needs no place in the queue, and the state that the switch has just made
    is free. The Cells of the branch were run again to the end, and the Stop waited."""
    runner, frame_id, project_id = session
    before = runner._state(frame_id, project_id)
    runner.store.add_message(root_frame_id=frame_id, role="user", content="Hello")
    other = _another_branch(runner, frame_id)
    inside, go, reviewed = (threading.Event() for _ in range(3))
    seed = runner._seed_messages

    def held(state):
        if state is not before and not inside.is_set():
            inside.set()
            assert go.wait(60)
        return seed(state)

    def review(*_args, **_kwargs):
        reviewed.set()
        return {"verdict": "ok"}

    monkeypatch.setattr(runner, "_seed_messages", held)
    monkeypatch.setattr(runner, "_run_reviewer", review)
    switch, _answer = _in_background(
        lambda: runner.activate_session_branch(frame_id, project_id, other)
    )
    assert inside.wait(20)
    stop, stopped = _in_background(lambda: runner.stop_kernel(frame_id, project_id))
    _wait_for_the_queue(runner, frame_id)
    asked_for = runner.submit_review(frame_id, project_id)

    assert not reviewed.wait(0.5)
    assert runner._sessions[frame_id].cancel.is_set(), "the Stop was taken back"
    go.set()
    switch.join(60)
    stop.join(60)
    assert stopped["value"]["state"] == "stopped"
    assert reviewed.wait(20)
    assert asked_for.done.wait(20)


def test_a_switch_withdraws_what_a_sub_agent_had_asked(session):
    """One that runs on after its turn is ended by the switch. Its card stayed, and
    the session went on saying that it waited for an answer."""
    runner, frame_id, project_id = session
    runner._ensure_runtime(runner._state(frame_id, project_id))
    other = _another_branch(runner, frame_id)
    asking, answer = _in_background(
        lambda: permissions.broker().gate(
            store=runner.store,
            frame_id=frame_id,
            project_id=project_id,
            method="bash",
            target="rm -r results",
        )
    )
    deadline = time.monotonic() + 20
    while not runner.approval_waiting(frame_id):
        assert time.monotonic() < deadline, answer
        time.sleep(0.01)

    runner.activate_session_branch(frame_id, project_id, other)

    asking.join(10)
    assert answer["value"]["allow"] is False
    assert not runner.approval_waiting(frame_id)


@pytest.mark.parametrize("request_name", ["start", "restart", "switch"])
def test_a_request_for_the_branch_that_was_left_is_refused(
    session, monkeypatch, request_name
):
    runner, frame_id, project_id = session
    before = runner._state(frame_id, project_id)
    started: list[object] = []
    monkeypatch.setattr(runner, "_ensure_kernel", lambda st: started.append(st))
    monkeypatch.setattr(runner, "_spawn_kernel", lambda st: started.append(st))
    switch, _answer, go = _switch_and_hold(runner, frame_id, project_id, monkeypatch)
    call = {
        "start": lambda: runner.start_kernel(frame_id, project_id),
        "restart": lambda: runner.restart_kernel(frame_id, project_id),
        # Two clicks on two branches. The second began from the first branch.
        "switch": lambda: runner.activate_session_branch(
            frame_id, project_id, "br-another"
        ),
    }[request_name]
    waiting, answer = _in_background(call)
    _wait_for_the_queue(runner, frame_id)
    go.set()
    switch.join(60)
    waiting.join(60)

    assert runner._sessions[frame_id] is not before
    error = answer.get("error")
    assert isinstance(error, GatewayError), answer
    assert (error.code, error.error_code) == (409, "branch_changed")
    assert before not in started


def _no_model(*_args, **_kwargs):
    raise RuntimeError("no model in this test")


def _ask(runner, frame_id, project_id, kind):
    """A Cell, a message or a Start, and the wait for its end."""
    if kind == "cell":
        code = "open('ran', 'w').close()"
        return runner.submit_repl(frame_id, project_id, code).wait_result()
    if kind == "message":
        text = "What is in this folder?"
        return runner.submit_message(frame_id, project_id, text).wait_result()
    return runner.start_kernel(frame_id, project_id)


def _nothing_is_left_of(runner, frame_id):
    assert frame_id not in runner._sessions
    assert runner.store.get_frame(frame_id) is None
    assert runner.store.list_messages(frame_id) == []
    assert runner.store.list_cells(frame_id) == []


@pytest.mark.parametrize("kind", ["cell", "message", "start"])
def test_a_deletion_waits_for_what_it_cancelled(session, monkeypatch, kind):
    """The request has its turn and has done nothing yet. A busy machine holds
    it there by itself; here it is held until the deletion is over, or for a
    second if the deletion waits, as it should."""
    runner, frame_id, project_id = session
    runner._state(frame_id, project_id)
    monkeypatch.setattr(gateway_mod, "chat", _no_model)
    has_its_turn, deleted = threading.Event(), threading.Event()
    method = {"cell": "run_repl", "message": "run_message", "start": "_ensure_kernel"}
    body = getattr(runner, method[kind])
    spawned: list[bool] = []
    spawn = runner._spawn_kernel

    def late(*args, **kwargs):
        has_its_turn.set()
        deleted.wait(1.0)
        return body(*args, **kwargs)

    def counted(*args, **kwargs):
        spawned.append(deleted.is_set())
        return spawn(*args, **kwargs)

    if kind == "start":
        # Held one step later: before the lock there is nothing to hold it by.
        barrier = gateway_mod.SessionState.execution_barrier

        def slow_barrier(state, **kwargs):
            if kwargs.get("admitted"):
                has_its_turn.set()
                deleted.wait(1.0)
            return barrier(state, **kwargs)

        monkeypatch.setattr(gateway_mod.SessionState, "execution_barrier", slow_barrier)
    else:
        monkeypatch.setattr(runner, method[kind], late)
    monkeypatch.setattr(runner, "_spawn_kernel", counted)

    asking, _answer = _in_background(lambda: _ask(runner, frame_id, project_id, kind))
    assert has_its_turn.wait(20)
    try:
        assert runner.delete_session(frame_id)["deleted"] is True
    finally:
        deleted.set()
    asking.join(60)
    assert not asking.is_alive()

    assert spawned == [], "a kernel was started for a deleted session"
    _nothing_is_left_of(runner, frame_id)


@pytest.mark.parametrize("kind", ["cell", "message", "start"])
def test_what_a_deletion_no_longer_waited_for_does_nothing(session, monkeypatch, kind):
    """The wait has a limit. What gets the session's lock after it finds that the
    session is gone, and does nothing for it."""
    runner, frame_id, project_id = session
    runner._state(frame_id, project_id)
    monkeypatch.setattr(gateway_mod, "chat", _no_model)
    monkeypatch.setattr(gateway_mod, "_DROP_WAIT_SECONDS", 0.05)
    has_its_turn, deleted = threading.Event(), threading.Event()
    barrier = gateway_mod.SessionState.execution_barrier

    def slow_barrier(state, **kwargs):
        if kwargs.get("admitted"):
            has_its_turn.set()
            assert deleted.wait(60)
        return barrier(state, **kwargs)

    monkeypatch.setattr(gateway_mod.SessionState, "execution_barrier", slow_barrier)
    asking, _answer = _in_background(lambda: _ask(runner, frame_id, project_id, kind))
    assert has_its_turn.wait(20)
    try:
        assert runner.delete_session(frame_id)["deleted"] is True
    finally:
        deleted.set()
    asking.join(60)
    assert not asking.is_alive()

    _nothing_is_left_of(runner, frame_id)


@pytest.mark.parametrize("stopped", [False, True])
def test_a_message_is_not_lost_when_a_deletion_is_refused(
    session, monkeypatch, stopped
):
    """The project's folder cannot be written, at the first look or only after the
    session was stopped. The message had been accepted, and gets its turn meanwhile.
    It was refused then: the session went on, and said nothing of it."""
    runner, frame_id, project_id = session
    state = runner._state(frame_id, project_id)
    monkeypatch.setattr(gateway_mod, "chat", _no_model)
    has_its_turn, looking, over = (threading.Event() for _ in range(3))
    body = runner.run_message
    looks = []

    def late(*args, **kwargs):
        has_its_turn.set()
        assert (state.stop_requested if stopped else looking).wait(60)
        return body(*args, **kwargs)

    def flush(root, **_kwargs):
        looks.append(root)
        if stopped and len(looks) == 1:
            return {"state": "saved"}
        looking.set()
        assert stopped or over.wait(60)
        return {"state": "error", "error": "the folder cannot be written"}

    monkeypatch.setattr(runner, "run_message", late)
    monkeypatch.setattr(runner.project_history_autosave, "flush_session", flush)
    job = runner.submit_message(frame_id, project_id, "What is in this folder?")
    assert has_its_turn.wait(20)
    deletion, answer = _in_background(lambda: runner.delete_session(frame_id))
    assert job.done.wait(60)
    over.set()
    deletion.join(60)

    assert answer["error"].error_code == "project_history_save_failed", answer
    asked = [m for m in runner.store.list_messages(frame_id) if m["role"] == "user"]
    assert [message["content"] for message in asked] == ["What is in this folder?"]
    assert (job.result["status"] == "cancelled") is stopped
