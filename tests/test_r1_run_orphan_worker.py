"""R1-RUN-14: a kernel worker whose manager was killed exits by itself.

Reproduced on the scripted daemon: a Cell sleeping 120 s, the daemon killed
with ``kill -9``. The worker was reparented to pid 1 and ran on until the
Cell ended. The protocol pipes were closed, but a worker only noticed that on
its next read or write. A Cell that never ends kept its worker, and whatever
the Cell had started, for ever.

Here a real manager process (a real ``Kernel`` over pipes, with the
platform's default sandbox) is killed with SIGKILL in each state the worker
can be in, and the worker must be gone within a bound:

- idle (it already exited on EOF before the fix: the baseline);
- a Cell in user code, with a child process it started;
- a Cell whose ``host_call`` lost its manager and that carries on;
- a Cell inside ``host.bash``, whose command runs in a session of its own.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX process groups")

#: The watch polls every second; the rest is room for a loaded runner.
_EXIT_BOUND_S = 15.0
_READY_BOUND_S = 120.0

_MANAGER = textwrap.dedent("""
    import json, sys, time
    from pathlib import Path

    from openai4s.config import Config, LLMConfig
    from openai4s.host_dispatch import build_dispatcher
    from openai4s.kernel import Kernel

    state, workspace = sys.argv[1], Path(sys.argv[2])

    def blocking(method, args):
        if method == "block":
            (workspace / "ready").write_text("host_call")
            time.sleep(600)
        raise ValueError(method)

    dispatcher = blocking
    if state == "bash":
        config = Config(
            data_dir=workspace.parent / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-only"),
        )
        dispatcher = build_dispatcher(config, workspace=workspace)
        frame_id = dispatcher.store.new_frame(kind="turn")
        dispatcher.frame_id = frame_id
        dispatcher.store.set_permission_rule(
            scope="conversation", scope_id=frame_id, tool="bash",
            pattern="*", decision="allow",
        )
    kernel = Kernel(dispatcher=dispatcher, cwd=str(workspace))
    assert kernel.execute("pass")["error"] is None
    print(json.dumps({"worker": kernel.pid}), flush=True)
    if state == "idle":
        (workspace / "ready").write_text("idle")
        time.sleep(600)
    kernel.execute(sys.stdin.read())
    """)

_CELLS = {
    "idle": "",
    "user_code": (
        "import subprocess, time\n"
        "child = subprocess.Popen(['sleep', '600'])\n"
        "open('pids.json', 'w').write(__import__('json').dumps([child.pid]))\n"
        "open('ready', 'w').write('user_code')\n"
        "time.sleep(600)\n"
    ),
    "host_call": (
        "import time\n"
        "try:\n"
        "    host._call('block', [])\n"
        "except Exception as exc:\n"
        "    open('host_call_error', 'w').write(str(exc))\n"
        "time.sleep(600)\n"
    ),
    "bash": (
        'host.bash("echo \\"[$$]\\" > pids.json; echo bash > ready; exec sleep 600",'
        " timeout=600)\n"
    ),
}


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for(path: Path, bound: float) -> bool:
    deadline = time.monotonic() + bound
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return True
        time.sleep(0.1)
    return False


def _survivors(pids: list[int], bound: float) -> list[int]:
    deadline = time.monotonic() + bound
    while time.monotonic() < deadline:
        left = [pid for pid in pids if _alive(pid)]
        if not left:
            return []
        time.sleep(0.2)
    return [pid for pid in pids if _alive(pid)]


@pytest.mark.parametrize("state", ["idle", "user_code", "host_call", "bash"])
def test_a_worker_whose_manager_was_killed_exits_with_its_work(tmp_path, state):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = tmp_path / "manager.py"
    script.write_text(_MANAGER)
    manager = subprocess.Popen(
        [sys.executable, str(script), state, str(workspace)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    watched: list[int] = []
    try:
        line = manager.stdout.readline()
        assert line, "the manager process did not start a kernel"
        worker = json.loads(line)["worker"]
        watched.append(worker)
        manager.stdin.write(_CELLS[state])
        manager.stdin.close()
        assert _wait_for(workspace / "ready", _READY_BOUND_S), state
        if (workspace / "pids.json").exists():
            watched.extend(json.loads((workspace / "pids.json").read_text()))

        manager.kill()  # SIGKILL: no shutdown frame, no group signal
        manager.wait(timeout=30)

        assert (
            _survivors(watched, _EXIT_BOUND_S) == []
        ), f"{state}: still running after the manager died"
    finally:
        if manager.poll() is None:
            manager.kill()
            manager.wait(timeout=30)
        for pid in watched:
            try:
                if os.getpgid(pid) == pid:
                    os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
