"""R1-RUN-9: a sub-agent's background jobs end with the sub-agent.

Reproduced on the scripted daemon (KIDBG): a delegated child launched
``host.exec_background`` (a 300 s job) and submitted. The child's frame was
``done``, and the job's worker process ran on -- in the child's own
dispatcher, which ended with the child, so no strip, no ``exec_wait`` and
no Stop could reach it, and no receipt recorded it.

The child's end now stops each job still running the way a person's Stop
does (``stop_requested``, SIGINT, then the exact kill), waits for it,
bounded, and lists the stopped ids on the child's result as
``background_stopped`` -- the field the cancel route uses for a turn's
Stop. Covered: done, failed (the run raises), stopped (the child's own
Stop), and the parent cancelling its children (which is also what daemon
shutdown does to a running child). The parent's own jobs are untouched.
"""

from __future__ import annotations

import threading

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.config import get_config
from openai4s.kernel.background import BackgroundExecutor

pytestmark = pytest.mark.stubbed_backend


class _GatedKernel:
    """A background job that runs until a Stop reaches it."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.interrupted = False

    def execute(self, code, origin="agent", on_chunk=None):
        del code, origin, on_chunk
        self.release.wait(60)
        return {"stdout": "", "error": None, "interrupted": self.interrupted}

    def interrupt(self):
        self.interrupted = True
        self.release.set()

    def kill_worker(self):
        self.release.set()

    def shutdown(self):
        self.release.set()


class _Submits(_GatedKernel):
    """One that asks, as a submit of a remote job does, whether it was stopped."""

    def __init__(self, stopped) -> None:
        super().__init__()
        self.stopped = stopped
        self.go_on, self.asked = threading.Event(), threading.Event()
        self.answer = None

    def execute(self, code, origin="agent", on_chunk=None):
        self.go_on.wait(60)
        self.answer = self.stopped()
        self.asked.set()
        return super().execute(code, origin, on_chunk)


def _child_with_a_job(monkeypatch, ending, worker=lambda _agent: _GatedKernel()):
    """Patch ``Agent.run``: launch one job in the child's dispatcher, then end."""

    seen: dict = {}
    launched = threading.Event()

    def run(self, task):
        del task
        seen["worker"] = worker(self)
        executor = BackgroundExecutor(lambda: seen["worker"], dispatcher=None)
        self.dispatcher._bg_executor = executor
        seen["executor"] = executor
        seen["exec_id"] = executor.launch("train()")["exec_id"]
        launched.set()
        return ending(self)

    monkeypatch.setattr(loop_mod.Agent, "run", run)
    return seen, launched


def _job(seen):
    [job] = [j for j in seen["executor"].summaries() if j["exec_id"] == seen["exec_id"]]
    return job


def _submitted(_agent):
    return {
        "stop_reason": "submitted",
        "submitted_output": {"output": {"summary": "started a job"}},
        "final_message": "started a job",
        "turns": 1,
    }


def _raises(_agent):
    raise RuntimeError("the child's model call failed")


def test_a_done_child_stops_its_job(monkeypatch):
    seen, _ = _child_with_a_job(monkeypatch, _submitted)
    runner = DelegationRunner(get_config(), child_max_turns=2)
    try:
        result = runner({"request": "start a training job"})
    finally:
        runner.close(cancel=True)

    job = _job(seen)
    assert job["status"] == "interrupted"
    assert job["stop_requested"] is True
    assert result["background_stopped"] == [seen["exec_id"]]


def test_a_failed_child_stops_its_job(monkeypatch):
    seen, _ = _child_with_a_job(monkeypatch, _raises)
    runner = DelegationRunner(get_config(), child_max_turns=2)
    try:
        result = runner({"request": "start a training job"})
    finally:
        runner.close(cancel=True)

    assert result["task_status"] == "failed"
    assert _job(seen)["status"] == "interrupted"
    assert result["background_stopped"] == [seen["exec_id"]]


@pytest.mark.parametrize("who", ["the child's own Stop", "the parent's cancel"])
def test_a_stopped_child_stops_its_job(monkeypatch, who):
    stop = threading.Event()

    def until_stopped(_agent):
        stop.wait(30)
        return {"stop_reason": "cancelled", "submitted_output": None}

    seen, launched = _child_with_a_job(monkeypatch, until_stopped)
    runner = DelegationRunner(get_config(), child_max_turns=2)
    try:
        handle = runner({"request": "start a training job", "wait": False})
        assert launched.wait(30)
        if who == "the child's own Stop":
            runner.stop_child(handle["child_id"])
        else:
            runner.cancel_all("parent execution cancelled")
        stop.set()
        [result] = runner.collect({"child_ids": [handle["child_id"]]})
    finally:
        runner.close(cancel=True)

    assert result["stop_reason"] == "stopped"
    job = _job(seen)
    assert (job["status"], job["stop_requested"]) == ("interrupted", True)


@pytest.mark.parametrize("stopped", [False, True])
def test_a_job_knows_of_the_stop_before_the_child_has_ended(monkeypatch, stopped):
    """The child ends its jobs when it ends, and that can take as long as an answer
    of its model. A remote job that one of them submitted until then ran on, for a
    session that had been deleted meanwhile."""
    end = threading.Event()

    def until_told(_agent):
        end.wait(30)
        return {"stop_reason": "cancelled", "submitted_output": None}

    seen, launched = _child_with_a_job(
        monkeypatch, until_told, lambda agent: _Submits(agent.dispatcher._turn_stopped)
    )
    runner = DelegationRunner(get_config(), child_max_turns=2)
    try:
        handle = runner({"request": "start a training job", "wait": False})
        assert launched.wait(30)
        if stopped:
            runner.cancel_all("the session is deleted")
        seen["worker"].go_on.set()
        assert seen["worker"].asked.wait(30)
        assert _job(seen)["status"] == "running", "the child is not over"
        end.set()
        runner.collect({"child_ids": [handle["child_id"]]})
    finally:
        end.set()
        runner.close(cancel=True)

    assert seen["worker"].answer is stopped


def test_the_parents_own_job_is_untouched(monkeypatch):
    parent = BackgroundExecutor(lambda: _GatedKernel(), dispatcher=None)
    parents_job = parent.launch("serve()")["exec_id"]
    seen, _ = _child_with_a_job(monkeypatch, _submitted)
    runner = DelegationRunner(get_config(), child_max_turns=2)
    try:
        runner({"request": "start a training job"})
        assert _job(seen)["status"] == "interrupted"
        assert parent.peek(parents_job)["status"] == "running"
    finally:
        runner.close(cancel=True)
        parent.shutdown(timeout_per_job=1.0)
