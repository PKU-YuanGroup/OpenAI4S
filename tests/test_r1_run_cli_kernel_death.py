"""R1-RUN-10: on the CLI path a dead kernel is one failed Cell, as on the Web.

Reproduced with ``openai4s run`` against the scripted provider: a Cell that
SIGKILLs its own worker ended the whole run with a ``KernelWorkerExited``
traceback (runtime.py -> lazy.py -> manager.py), while the Web turn (H-1)
hands the model the failed Cell plus ``KERNEL_DIED_NOTE`` and runs the next
Cell in a fresh kernel. ``LocalActionExecutor`` now does the same: the Web
Cell service's result (``KERNEL_EXITED_MESSAGE`` with the exit status), the
same note, the same limit of three deaths in a row with no Cell finishing
between them, and the next Cell spawns a new worker.
"""

from __future__ import annotations

import signal
import sys

import pytest

from openai4s.agent.actions import CodeCell
from openai4s.agent.models import ModelReply, RunState
from openai4s.agent.runtime import LocalActionExecutor
from openai4s.kernel.errors import KernelWorkerExited
from openai4s.kernel.lazy import LazyKernel
from openai4s.kernel.manager import Kernel
from openai4s.server.agent_run import KERNEL_DIED_NOTE

KILL = "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n"


class _Dispatcher:
    last_output = None


class _Hooks:
    def __init__(self) -> None:
        self.recorded: list[dict | None] = []

    def before(self, action):
        return None

    def after(self, action, token, result):
        self.recorded.append(result)


class _AttemptStore:
    def __init__(self) -> None:
        self.finished: list[str] = []

    def allocate_execution_attempt(self, *, group_id, producing_cell_id):
        return {"attempt_id": f"attempt-{producing_cell_id}"}

    def mark_execution_attempt_started(self, attempt_id):
        pass

    def mark_execution_attempt_response(self, attempt_id):
        pass

    def mark_execution_attempt_capture(self, attempt_id):
        pass

    def finish_execution_attempt(self, attempt_id, *, terminal_state):
        self.finished.append(terminal_state)


class _Ledger:
    current_group_id = "group-1"

    def __init__(self) -> None:
        self.store = _AttemptStore()


def _executor(kernel, **kwargs) -> LocalActionExecutor:
    return LocalActionExecutor(
        kernel,
        _Dispatcher(),
        lambda code, messages: None,
        lambda code, **_: {"error": "R must not start"},
        **kwargs,
    )


def _run(executor, code: str, state: RunState):
    reply = ModelReply(content=f"```python\n{code}```")
    return executor.execute(CodeCell("python", code), reply, state)


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is a POSIX signal")
def test_a_killed_cli_kernel_is_a_failed_cell_and_the_next_cell_runs_fresh():
    workers: list[Kernel] = []

    def spawn() -> Kernel:
        workers.append(Kernel(dispatcher=lambda method, args: {"ok": True}))
        return workers[-1]

    hooks = _Hooks()
    ledger = _Ledger()
    lazy = LazyKernel(spawn)
    executor = _executor(lazy, cell_hooks=hooks, action_ledger=ledger)
    state = RunState([])
    try:
        _run(executor, "marker = 41\nprint('before', marker)\n", state)
        died = _run(executor, "print('dying')\n" + KILL, state)
        after = _run(executor, "print('after', 'marker' in globals())\n", state)
    finally:
        lazy.shutdown()
        for worker in workers:
            worker.shutdown()

    # The death is the model's observation, in the Web turn's words.
    observation = died.observation
    assert observation.endswith(KERNEL_DIED_NOTE)
    assert "the kernel process exited before this cell finished" in observation
    assert f"exit code {-signal.SIGKILL}: killed with SIGKILL" in observation
    assert "kernel_execution_failed" in observation
    assert "dying" in observation  # what it printed before it died
    # The Cell is recorded with the Web Cell service's result, not
    # "host-side execution failure", and its attempt ends.
    recorded = hooks.recorded[1]
    assert recorded is not None
    assert recorded["error"].startswith(
        "the kernel process exited before this cell finished"
    )
    assert set(recorded) >= {"type", "id", "stdout", "stderr", "error", "trace"}
    assert ledger.store.finished == ["completed", "failed", "completed"]
    # The next Cell ran in a new worker: the old namespace is gone.
    assert "after False" in after.observation
    assert len(workers) == 2


class _Worker:
    """A worker that dies on ``die`` and prints otherwise."""

    def __init__(self, born: list) -> None:
        born.append(self)
        self.generation = len(born)

    def execute(self, code, **_kwargs):
        if code.startswith("die"):
            raise KernelWorkerExited("kernel worker exited unexpectedly", exit_code=-9)
        return {"stdout": "ok\n", "error": None}

    def shutdown(self):
        pass


def _cells(codes: list[str]):
    born: list[_Worker] = []
    executor = _executor(LazyKernel(lambda: _Worker(born)))
    state = RunState([])
    outcomes = [_run(executor, code + "\n", state) for code in codes]
    return outcomes, born


def test_three_cli_kernel_deaths_in_a_row_end_the_run():
    born: list[_Worker] = []
    executor = _executor(LazyKernel(lambda: _Worker(born)))
    state = RunState([])
    for _ in range(2):
        assert KERNEL_DIED_NOTE in _run(executor, "die\n", state).observation
    with pytest.raises(KernelWorkerExited) as raised:
        _run(executor, "die\n", state)
    # H-4's failure sentence reads the count from the exception.
    assert raised.value.consecutive_deaths == 3
    assert len(born) == 3  # each death's next Cell had a fresh worker


def test_a_cell_that_finishes_resets_the_cli_death_count():
    # Two deaths, a Cell that finishes, two more deaths: never three in a row.
    outcomes, born = _cells(["die", "die", "print(1)", "die", "die"])
    assert [KERNEL_DIED_NOTE in o.observation for o in outcomes] == [
        True,
        True,
        False,
        True,
        True,
    ]
    # A new worker after each death; the finished Cell ran in the third.
    assert len(born) == 4
