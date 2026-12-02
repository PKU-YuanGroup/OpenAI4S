"""R1-RUN-2: a cancelled Agent's ``exec_wait`` ends at once.

H-84's ``exec_wait`` ends early only through the dispatcher's
``background_wait_interrupt`` hook, and only the Web session installed one.
A delegated child is a ``loop.Agent`` with its own dispatcher and a
``cancellation`` (``_ChildCancellation``): when the parent turn was stopped,
the child's wait kept blocking until its timeout (600 s by default, up to
3600 s). The parent's ``host.delegate`` waits for its children, so the
stopped session stayed busy for that long.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s.agent.loop import Agent
from openai4s.kernel.background import BackgroundExecutor

pytestmark = pytest.mark.stubbed_backend


class _GatedKernel:
    """A background job that runs until released."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def execute(self, code, origin="agent", on_chunk=None):
        del code, origin, on_chunk
        self.release.wait(60)
        return {"stdout": "", "error": None}

    def interrupt(self):
        self.release.set()

    def kill_worker(self):
        self.release.set()

    def shutdown(self):
        self.release.set()


class _Cancellation:
    def __init__(self) -> None:
        self.flag = threading.Event()

    def cancelled(self) -> bool:
        return self.flag.is_set()


def test_a_cancelled_agent_ends_its_exec_wait():
    cancellation = _Cancellation()
    agent = Agent(
        use_skills=False, allow_delegate=False, max_turns=1, cancellation=cancellation
    )
    kernel = _GatedKernel()
    executor = BackgroundExecutor(lambda: kernel, dispatcher=None)
    agent.dispatcher._bg_executor = executor
    try:
        exec_id = executor.launch("train()")["exec_id"]
        threading.Timer(0.3, cancellation.flag.set).start()
        began = time.monotonic()
        report = agent.dispatcher("exec_wait", [{"exec_id": exec_id, "timeout_s": 20}])
        assert time.monotonic() - began < 5
        assert report["ended_by"] == "stopped"
        assert report["status"] == "running"
    finally:
        executor.shutdown(timeout_per_job=1.0)


def test_stopping_a_delegated_child_ends_the_wait_it_is_blocked_in(monkeypatch):
    import openai4s.agent.loop as loop_mod
    from openai4s.agent.delegation import DelegationRunner
    from openai4s.config import get_config

    started = threading.Event()
    seen: dict = {}

    def waiting_run(self, task):
        del task
        kernel = _GatedKernel()
        executor = BackgroundExecutor(lambda: kernel, dispatcher=None)
        self.dispatcher._bg_executor = executor
        try:
            exec_id = executor.launch("train()")["exec_id"]
            started.set()
            began = time.monotonic()
            report = self.dispatcher(
                "exec_wait", [{"exec_id": exec_id, "timeout_s": 20}]
            )
            seen["waited_s"] = time.monotonic() - began
            seen["ended_by"] = report["ended_by"]
        finally:
            executor.shutdown(timeout_per_job=1.0)
        return {"stop_reason": "cancelled", "submitted_output": None}

    monkeypatch.setattr(loop_mod.Agent, "run", waiting_run)
    runner = DelegationRunner(get_config(), child_max_turns=2)
    try:
        handle = runner({"request": "wait for the training job", "wait": False})
        assert started.wait(30)
        runner.stop_child(handle["child_id"])
        result = runner.collect({"child_ids": [handle["child_id"]]})[0]
        assert result["stop_reason"] == "stopped"
        assert seen["ended_by"] == "stopped"
        assert seen["waited_s"] < 5
    finally:
        runner.close(cancel=True)


def test_an_embedders_own_hook_is_kept():
    def hook() -> str | None:
        return None

    from openai4s.config import get_config
    from openai4s.host_dispatch import build_dispatcher

    dispatcher = build_dispatcher(get_config())
    dispatcher.background_wait_interrupt = hook
    agent = Agent(
        dispatcher=dispatcher,
        use_skills=False,
        allow_delegate=False,
        max_turns=1,
        cancellation=_Cancellation(),
    )
    assert agent.dispatcher.background_wait_interrupt is hook
