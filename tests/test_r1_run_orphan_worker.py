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

Each state runs in two process shapes. ``platform`` is the default sandbox:
on macOS the worker is the manager's child and leads its own group. On the
Ubuntu CI runners the default is single-user bubblewrap, and there the
``user_code`` case failed (PR #317): the worker is the child of ``bwrap``,
which leads the group the manager created, so the worker's watch did not kill
that group and the Cell's child outlived everything. ``bwrap`` runs the same
states through ``tests/_bwrap_launcher.py``, which reproduces that shape
without bubblewrap, so it is checked on every platform. ``bwrap-pdeathsig``
(Linux only) adds what ``--die-with-parent`` is documented to do to
bubblewrap's command: ``PR_SET_PDEATHSIG`` (SIGKILL), which exec keeps. A
worker that kept it would die with its launcher before its watch ran, and the
Cell's child and the ``host.bash`` command would outlive it; the worker clears
it when the watch starts.

Under bubblewrap, and behind the stand-in, ``kernel.pid`` is the launcher's,
and the launcher dies with the manager whatever the worker does. So the first
Cell reports the worker's own pid, and every state in every shape watches it
as well as ``kernel.pid``.

The watch kills only the group the manager made for the kernel. Behind the
launcher's ``group`` variant the worker's parent leads the worker's group but
not its session, and a sibling in that group must outlive the watch.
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
    variant, repository = sys.argv[3], sys.argv[4]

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
    sandbox = None
    if variant:
        # Single-user bubblewrap's process shape, without bubblewrap.
        sys.path.insert(0, repository)
        from tests._bwrap_launcher import bwrap_shaped_sandbox, write_launcher

        temp = workspace.parent / "kernel-temp"
        temp.mkdir()
        launcher = write_launcher(workspace.parent)
        sandbox = bwrap_shaped_sandbox(launcher, workspace, temp, variant)
    kernel = Kernel(dispatcher=dispatcher, cwd=str(workspace), sandbox=sandbox)
    first = kernel.execute("import os; print(os.getpid())")
    assert first["error"] is None, first
    # Behind a launcher the process Popen started is not the worker.
    pids = {"started": kernel.pid, "worker": int(first["stdout"])}
    print(json.dumps(pids), flush=True)
    if state == "idle":
        (workspace / "ready").write_text("idle")
        time.sleep(600)
    kernel.execute(sys.stdin.read())
    """)

_CELLS = {
    "idle": "",
    "user_code": (
        "import json, subprocess, time\n"
        "child = subprocess.Popen(['sleep', '600'])\n"
        "open('pids.json', 'w').write(json.dumps([child.pid]))\n"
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


_REPOSITORY = str(Path(__file__).resolve().parent.parent)

#: The launcher variant behind each process shape; ``platform`` has none.
_VARIANTS = {"platform": "", "bwrap": "plain", "bwrap-pdeathsig": "pdeathsig"}
_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="PR_SET_PDEATHSIG is Linux's"
)


@pytest.mark.parametrize(
    "shape", ["platform", "bwrap", pytest.param("bwrap-pdeathsig", marks=_LINUX_ONLY)]
)
@pytest.mark.parametrize("state", ["idle", "user_code", "host_call", "bash"])
def test_a_worker_whose_manager_was_killed_exits_with_its_work(tmp_path, state, shape):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = tmp_path / "manager.py"
    script.write_text(_MANAGER)
    manager = subprocess.Popen(
        [
            sys.executable,
            str(script),
            state,
            str(workspace),
            _VARIANTS[shape],
            _REPOSITORY,
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    # pid -> what it is. `started` first: the cleanup names the group by it.
    watched: dict[int, str] = {}
    try:
        line = manager.stdout.readline()
        assert line, "the manager process did not start a kernel"
        pids = json.loads(line)
        watched[pids["started"]] = "the process the manager started"
        watched.setdefault(pids["worker"], "the worker")
        manager.stdin.write(_CELLS[state])
        manager.stdin.close()
        assert _wait_for(workspace / "ready", _READY_BOUND_S), state
        if (workspace / "pids.json").exists():
            for pid in json.loads((workspace / "pids.json").read_text()):
                watched.setdefault(pid, f"what the {state} Cell started")

        manager.kill()  # SIGKILL: no shutdown frame, no group signal
        manager.wait(timeout=30)

        left = _survivors(list(watched), _EXIT_BOUND_S)
        still = ", ".join(f"{watched[pid]} ({pid})" for pid in left)
        assert not left, f"{state} ({shape}): {still} outlived the manager"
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
        if watched:
            # The kernel's group is named by the pid the manager started in a
            # new session, even once that process is gone: a survivor in it
            # (PR #317's `sleep 600`) must not outlive a failed assertion.
            try:
                os.killpg(next(iter(watched)), signal.SIGKILL)
            except OSError:
                pass


_BUSY = (
    "import json, os, time\n"
    "sibling = int(open('../sibling.pid').read())\n"
    "shape = {'parent': os.getppid(), 'group': os.getpgrp(), 'session': os.getsid(0),"
    " 'sibling': sibling, 'sibling_group': os.getpgid(sibling)}\n"
    "open('shape.json', 'w').write(json.dumps(shape))\n"
    "open('ready', 'w').write('busy')\n"
    "time.sleep(600)\n"
)


def test_a_worker_leaves_alone_a_group_its_manager_did_not_make(tmp_path):
    """The watch kills its parent's group only if that parent leads its session.

    That is the group the manager made for the kernel: Popen starts its child
    in a new session. Behind the launcher's ``group`` variant the worker's
    parent leads the worker's group but not its session, and a sibling
    ``sleep`` shares that group. It is not the kernel's group, so the sibling
    outlives the watch that ends the worker.
    """
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    script = tmp_path / "manager.py"
    script.write_text(_MANAGER)
    manager = subprocess.Popen(
        [sys.executable, str(script), "busy", str(workspace), "group", _REPOSITORY],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    pids: dict[str, int] = {}
    shape: dict[str, int] = {}
    try:
        line = manager.stdout.readline()
        assert line, "the manager process did not start a kernel"
        pids = json.loads(line)
        manager.stdin.write(_BUSY)
        manager.stdin.close()
        assert _wait_for(workspace / "ready", _READY_BOUND_S)
        shape = json.loads((workspace / "shape.json").read_text())
        # The intermediate leads the worker's group and the sibling's, inside
        # the session of the process the manager started.
        assert shape["group"] == shape["parent"] == shape["sibling_group"]
        assert shape["session"] == pids["started"] != shape["parent"]

        manager.kill()  # SIGKILL: no shutdown frame, no group signal
        manager.wait(timeout=30)

        # The launcher, then the intermediate, then (by its watch) the worker.
        gone = [pids["started"], shape["parent"], pids["worker"]]
        assert _survivors(gone, _EXIT_BOUND_S) == []
        time.sleep(1.0)  # a sibling killed with the worker is reaped by now
        assert _alive(shape["sibling"]), "the watch killed a group not the kernel's"
    finally:
        if manager.poll() is None:
            manager.kill()
            manager.wait(timeout=30)
        for pid in (shape.get("sibling"), pids.get("worker")):
            try:
                if pid:
                    os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        for group in (shape.get("group"), pids.get("started")):
            try:
                if group:
                    os.killpg(group, signal.SIGKILL)
            except OSError:
                pass


def test_the_watch_takes_over_from_a_parent_death_signal_it_inherited(monkeypatch):
    """The Linux call, driven on any host: ``bwrap-pdeathsig`` needs Linux.

    The watch clears ``PR_SET_PDEATHSIG`` (option 1, value 0) when it starts,
    and only then: a worker with no parent to watch keeps the signal, since
    nothing would replace it.
    """
    import ctypes
    import threading

    from openai4s.kernel import worker

    calls: list[tuple] = []
    started: list[str] = []

    class _Libc:
        def prctl(self, *args):
            calls.append(args)
            return 0

    class _Thread:
        def __init__(self, **kwargs):
            self.name = kwargs.get("name")

        def start(self):
            started.append(self.name)

    monkeypatch.setattr(worker.sys, "platform", "linux")
    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: _Libc())
    monkeypatch.setattr(threading, "Thread", _Thread)

    worker._watch_manager(1)  # reparented already, or a private PID namespace
    assert (calls, started) == ([], [])
    worker._watch_manager(os.getppid())
    assert calls == [(1, 0, 0, 0, 0)]
    assert started == ["openai4s-manager-watch"]
