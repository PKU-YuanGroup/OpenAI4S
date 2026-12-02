"""H-84: wait for a background exec without a sleep-poll Cell.

The agent had only ``exec_peek`` and polled a long job with a foreground
``time.sleep(90)`` Cell: the kernel was held for the whole sleep and every
look cost a model call. ``exec_wait`` (native tool and ``host.exec_wait``)
blocks on the job's terminal event instead, holds no kernel, ends early on a
Stop or a new user message, and on a timeout answers with the current state
and output tail.
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace

from openai4s.config import Config
from openai4s.host_dispatch import build_dispatcher
from openai4s.kernel.background import BackgroundExecutor
from openai4s.server.gateway import SessionRunner
from openai4s.tools.background import WaitBackgroundExecTool
from openai4s.tools.catalog import _TOOL_GROUP
from openai4s.tools.registry import get_tool


class _GatedKernel:
    """Prints one line, then runs until released (or interrupted)."""

    def __init__(self) -> None:
        self.release = threading.Event()

    def execute(self, code, origin="agent", on_chunk=None):
        del code, origin
        if on_chunk is not None:
            on_chunk("epoch 1 loss 0.9\nepoch 2 loss 0.5\n")
        self.release.wait(30)
        if on_chunk is not None:
            on_chunk("finished training\n")
        return {"stdout": "", "error": None}

    def interrupt(self):
        self.release.set()

    def kill_worker(self):
        self.release.set()

    def shutdown(self):
        self.release.set()


def _dispatcher_with(tmp_path, kernel):
    dispatcher = build_dispatcher(
        Config(data_dir=tmp_path / "data"), workspace=tmp_path
    )
    dispatcher._bg_executor = BackgroundExecutor(lambda: kernel, dispatcher=None)
    return dispatcher


def test_exec_wait_is_a_native_background_tool_without_approval():
    tool = get_tool("exec_wait")
    assert isinstance(tool, WaitBackgroundExecTool)
    assert tool.requires_approval is False
    assert _TOOL_GROUP["exec_wait"] == "background"
    assert set(tool.parameters["properties"]) == {"exec_id", "timeout_s"}


def test_exec_wait_timeout_returns_state_and_output_tail(tmp_path):
    kernel = _GatedKernel()
    dispatcher = _dispatcher_with(tmp_path, kernel)
    # The launch goes to the executor directly: `exec_background` itself is
    # approval-gated in the default posture and is not what this test is about.
    exec_id = dispatcher._bg_executor.launch("train()")["exec_id"]
    try:
        began = time.monotonic()
        report = dispatcher("exec_wait", [{"exec_id": exec_id, "timeout_s": 0.5}])
        assert time.monotonic() - began < 5
        assert report["ended_by"] == "timeout"
        assert report["status"] == "running"
        assert report["done"] is False
        assert "epoch 2 loss 0.5" in report["output_tail"]
        assert isinstance(report["duration_s"], float)
        assert "still running" in report["note"]
    finally:
        dispatcher._bg_executor.shutdown(timeout_per_job=1.0)


def test_exec_wait_returns_when_the_job_ends(tmp_path):
    kernel = _GatedKernel()
    dispatcher = _dispatcher_with(tmp_path, kernel)
    exec_id = dispatcher._bg_executor.launch("train()")["exec_id"]
    threading.Timer(0.3, kernel.release.set).start()
    try:
        report = dispatcher("exec_wait", [{"exec_id": exec_id, "timeout_s": 30}])
        assert report["ended_by"] == "finished"
        assert report["status"] == "done"
        assert report["done"] is True
        assert report["output_tail"].endswith("finished training")
        assert report["waited_s"] < 10
    finally:
        dispatcher._bg_executor.shutdown(timeout_per_job=1.0)


def test_exec_wait_ends_early_when_the_session_says_so(tmp_path):
    kernel = _GatedKernel()
    dispatcher = _dispatcher_with(tmp_path, kernel)
    exec_id = dispatcher._bg_executor.launch("train()")["exec_id"]
    dispatcher.background_wait_interrupt = lambda: "user_message"
    try:
        began = time.monotonic()
        report = dispatcher("exec_wait", [{"exec_id": exec_id, "timeout_s": 600}])
        assert time.monotonic() - began < 5
        assert report["ended_by"] == "user_message"
        assert report["status"] == "running"
        assert "Reply to the user" in report["note"]
    finally:
        dispatcher._bg_executor.shutdown(timeout_per_job=1.0)


def test_exec_wait_rejects_an_out_of_range_timeout(tmp_path):
    dispatcher = _dispatcher_with(tmp_path, _GatedKernel())
    try:
        assert set(
            dispatcher("exec_wait", [{"exec_id": "exec-x", "timeout_s": 99999}])
        ) == {"error"}
    finally:
        dispatcher._bg_executor.shutdown(timeout_per_job=1.0)


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        pass

    def has_subscriber(self, root_frame_id):
        return False


def test_a_web_session_dispatcher_ends_exec_wait_on_stop(tmp_path):
    """The Web session's own dispatcher carries the hook (R1-RUN-11).

    The reasons below are read from the method directly, so dropping the
    line that installs it on the session dispatcher left them green. This
    goes through ``_ensure_runtime``, the dispatcher a Web turn uses.
    """
    from openai4s.config import LLMConfig

    runner = SessionRunner(
        Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        ),
        _Hub(),
        start_idle_sweeper=False,
    )
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    state = runner._state(frame_id, "default")
    dispatcher = runner._ensure_runtime(state)
    kernel = _GatedKernel()
    dispatcher._bg_executor = BackgroundExecutor(lambda: kernel, dispatcher=None)
    exec_id = dispatcher._bg_executor.launch("train()")["exec_id"]
    stop = threading.Timer(0.3, state.cancel.set)
    try:
        stop.start()
        began = time.monotonic()
        report = dispatcher("exec_wait", [{"exec_id": exec_id, "timeout_s": 20}])
        waited = time.monotonic() - began
    finally:
        stop.cancel()
        dispatcher._bg_executor.shutdown(timeout_per_job=1.0)
        runner.close()

    assert report["ended_by"] == "stopped"
    assert waited < 10


def test_web_wait_interrupt_reasons():
    queue: list[dict] = []
    runner = SimpleNamespace(
        executions=SimpleNamespace(snapshot=lambda root: {"queue": list(queue)})
    )
    st = SimpleNamespace(
        root_frame_id="f-root", branch_id="b-1", cancel=threading.Event()
    )
    reason = SessionRunner._background_wait_interrupt

    assert reason(runner, st) is None
    queue.append({"owner": {"kind": "agent"}, "held": True})
    assert reason(runner, st) is None  # a held queue runs nothing
    queue.append({"owner": {"kind": "agent"}, "branch_id": "b-2"})
    assert reason(runner, st) is None  # another branch's message
    queue.append({"owner": {"kind": "agent"}, "branch_id": "b-1"})
    assert reason(runner, st) == "user_message"
    st.cancel.set()
    assert reason(runner, st) == "stopped"
