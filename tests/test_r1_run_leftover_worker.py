"""R1-RUN-15: start-up names an old worker that may still run, and stops none.

R1-RUN-14 makes a Python worker exit by itself once its manager is gone. An R
worker cannot: it is single-threaded, so a Cell in user code runs to its end
first. Probe: an R worker in ``Sys.sleep(600)`` was still running with ppid 1
fifteen seconds after its manager's SIGKILL. At the next start the daemon
marked its generation ``abandoned`` and said nothing about the process.

The generation row keeps only a pid and the daemon's own clock. A pid can be
reused, so that is no proof the process is the old worker, and start-up must
not signal it. It lists every old worker whose pid still answers (on
``leftover_workers`` and as one daemon-log line) and leaves the process
running.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX pids")


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        pass

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        pass


def _runner(data_dir):
    config = Config(
        data_dir=data_dir, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )
    return gateway_mod.SessionRunner(config, _Hub(), start_idle_sweeper=False)


def test_start_up_lists_a_live_old_worker_and_leaves_it_running(tmp_path, capsys):
    # Stand-ins for the old daemon's workers: one still running, one gone.
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    try:
        first = _runner(tmp_path)
        frame_id = first.store.new_frame(kind="turn", project_id="p", status="ready")
        live_row = first.store.create_kernel_generation(
            root_frame_id=frame_id,
            language="r",
            worker_pid=running.pid,
            owner_instance_id="an-older-daemon",
        )
        first.store.create_kernel_generation(
            root_frame_id=frame_id,
            language="python",
            worker_pid=gone.pid,
            owner_instance_id="an-older-daemon",
        )
        first.close()
        capsys.readouterr()

        second = _runner(tmp_path)
        try:
            leftovers = getattr(second.recovery, "leftover_workers", None)
            row = second.store.get_kernel_generation(live_row["generation_id"])
        finally:
            second.close()
        logged = capsys.readouterr().err

        assert leftovers == [
            {
                "generation_id": live_row["generation_id"],
                "root_frame_id": frame_id,
                "language": "r",
                "worker_pid": running.pid,
                "stopped": False,
                "reason": "identity_unproven",
            }
        ]
        assert f"pid {running.pid}" in logged and "not stopped" in logged
        assert f"pid {gone.pid}" not in logged
        # The row is still abandoned as before, and the process was not touched.
        assert (row["state"], row["ended_reason"]) == ("abandoned", "daemon_restart")
        assert running.poll() is None
    finally:
        running.kill()
        running.wait(timeout=30)
