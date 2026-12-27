"""Work that waits, or was just given its turn, when its session moves on.

Opening another branch gives the session a new state, and deleting the session
takes its state away. A request that had read the old one before went on with it:

* a message that had waited for the switch could not be cancelled, nor stopped
  with the kernel, because its signal was the old state's;
* a Stop that had waited for the switch answered "stopped" beside the kernel
  that the new branch had started meanwhile;
* a Start that had waited for it started a kernel for the branch that was left,
  where nothing could reach it;
* what had its turn, but not the session's lock yet, went on after the deletion:
  it left a kernel running, or its message in the database.
"""

from __future__ import annotations

import threading
import time

import pytest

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


def _switch_and_hold(runner, frame_id, project_id, monkeypatch):
    """Start opening another branch, and hold it before anything has changed."""
    checkpoint = runner.session_domain.create_checkpoint(frame_id, reason="test")
    other = runner.session_domain.fork_branch(
        root_frame_id=frame_id,
        from_checkpoint_id=checkpoint["checkpoint_id"],
        name="other",
    )["branch_id"]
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


@pytest.mark.parametrize("kind", ["cell", "message", "start"])
def test_a_deletion_waits_for_what_it_cancelled(session, monkeypatch, kind):
    """The request has its turn and has done nothing yet. A busy machine holds
    it there by itself; here it is held until the deletion is over, or for a
    second if the deletion waits, as it should."""
    runner, frame_id, project_id = session
    runner._state(frame_id, project_id)
    monkeypatch.setattr(
        gateway_mod,
        "chat",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("no model in this test")),
    )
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

    ask = {
        "cell": lambda: runner.submit_repl(
            frame_id, project_id, "open('ran', 'w').close()"
        ).wait_result(),
        "message": lambda: runner.submit_message(
            frame_id, project_id, "What is in this folder?"
        ).wait_result(),
        "start": lambda: runner.start_kernel(frame_id, project_id),
    }[kind]
    asking, _answer = _in_background(ask)
    assert has_its_turn.wait(20)
    try:
        assert runner.delete_session(frame_id)["deleted"] is True
    finally:
        deleted.set()
    asking.join(60)
    assert not asking.is_alive()

    assert True not in spawned, "a kernel was started for a deleted session"
    assert frame_id not in runner._sessions
    assert runner.store.get_frame(frame_id) is None
    assert runner.store.list_messages(frame_id) == []
    assert runner.store.list_cells(frame_id) == []
