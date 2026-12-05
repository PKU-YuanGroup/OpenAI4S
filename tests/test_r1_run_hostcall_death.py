"""R1-RUN-1: a kernel that dies while the host answers its call is a kernel death.

H-1 made a dead kernel fail its Cell instead of the whole Web turn, keyed on
``KernelWorkerExited``. That exception is raised when the reader sees the end
of the worker's stream. A worker killed while the host was still servicing one
of its ``host.*`` calls (a sub-agent, a model call, ``exec_wait``) never got
that far: writing the answer to its closed pipe raised ``BrokenPipeError`` out
of ``Kernel.execute``, so the turn failed as an internal error and H-1/H-2/H-4
never applied.
"""

from __future__ import annotations

import signal
import time

import pytest

from openai4s.kernel import Kernel
from openai4s.kernel.errors import KernelWorkerExited


def _slow_dispatcher(method, args):
    del method, args
    # Still working on the call when the worker is killed.
    time.sleep(1.5)
    return "late"


_KILL_DURING_HOST_CALL = """
import os, signal, threading
threading.Timer(0.3, os.kill, (os.getpid(), signal.SIGKILL)).start()
host._call("slow", [])
"""


def test_a_worker_killed_during_a_host_call_raises_kernel_worker_exited():
    with Kernel(dispatcher=_slow_dispatcher) as kernel:
        assert kernel.execute("x = 1")["error"] is None
        with pytest.raises(KernelWorkerExited) as raised:
            kernel.execute(_KILL_DURING_HOST_CALL)
        # The exit status the H-4 sentence is built from: -9 under bubblewrap
        # too, whose 137 the sandbox reads back as the signal.
        assert raised.value.exit_code == -signal.SIGKILL


@pytest.mark.stubbed_backend
def test_the_web_turn_goes_on_after_a_death_during_a_host_call(tmp_path, monkeypatch):
    from tests import test_h01_kernel_death_soft_fail as h01

    slow = h01._StubDispatcher.__call__

    def call(self, method, args):
        if method == "slow":
            return _slow_dispatcher(method, args)
        return slow(self, method, args)

    monkeypatch.setattr(h01._StubDispatcher, "__call__", call)
    runner, frame_id, seen = h01._runner(
        tmp_path,
        monkeypatch,
        [
            "```python\n" + _KILL_DURING_HOST_CALL.strip() + "\n```",
            "```python\nprint('after-death', 'x' in globals())\n```",
            h01._finalize_reply(),
        ],
    )
    try:
        result = runner.run_message(frame_id, "default", "run the self-test")
        cells = h01._agent_cells(runner, frame_id)
        observations = h01._observations(seen)
    finally:
        runner.close()

    assert result["status"] == "completed", result
    assert any("after-death False" in (cell.get("stdout") or "") for cell in cells)
    assert "restarted" in observations[0].lower()
