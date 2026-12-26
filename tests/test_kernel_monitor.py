"""G-72: the kernel monitor reports what each live kernel is using.

There was no live view at all: ``peak_rss_kb`` was recorded per Cell and shown
nowhere, and nothing said how much memory or CPU a kernel was holding. The
monitor samples worker processes from outside (by pid, never through the
protocol), rate-limited, and lists them with their session, state, idle time,
Cells run, last Cell and a growth flag.
"""

from __future__ import annotations

import subprocess
import sys
import threading
import time

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.kernel import sampling
from openai4s.kernel.sampling import (
    KernelSampler,
    ProcessRow,
    memory_growing,
    parse_proc_stat,
    parse_ps_output,
    parse_ps_time,
    read_process_table,
    tree_usage,
)
from openai4s.kernel.supervisor import KernelSupervisor
from openai4s.server import gateway as gateway_mod
from openai4s.server import kernel_monitor_routes
from openai4s.server.errors import GatewayError

MIB = 1024 * 1024


# --------------------------------------------------------------------------
# parsing and arithmetic
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("0:01.23", 1.23),  # macOS
        ("190:40.30", 190 * 60 + 40.30),
        ("00:00:07", 7.0),  # procps
        ("01:02:03", 3723.0),
        ("2-00:00:01", 2 * 86400 + 1.0),
    ],
)
def test_ps_cpu_time_formats(text, seconds):
    assert parse_ps_time(text) == pytest.approx(seconds)


def test_ps_rows_are_read_in_bytes_and_junk_is_skipped():
    table = parse_ps_output(
        "  10     1  2048 0:01.50\nnot a row\n  11    10   512 00:00:02\n"
    )
    assert table[10] == ProcessRow(10, 1, 2048 * 1024, 1.5)
    assert table[11].ppid == 10 and table[11].cpu_seconds == 2.0


def test_proc_stat_survives_a_command_name_with_spaces_and_parentheses():
    stat = "4242 (my (odd) name) S 17 4242 4242 0 -1 4194560 1 0 0 0 30 12 0 0 20 0 1 0"
    assert parse_proc_stat(stat) == (17, 42)
    assert parse_proc_stat("garbage") is None


def test_a_worker_counts_with_its_descendants_only():
    table = {
        1: ProcessRow(1, 0, 100 * MIB, 50.0),
        10: ProcessRow(10, 1, 5 * MIB, 0.1),  # bubblewrap
        11: ProcessRow(11, 10, 300 * MIB, 4.0),  # the interpreter
        12: ProcessRow(12, 11, 50 * MIB, 1.0),  # an Rscript it started
        20: ProcessRow(20, 1, 999 * MIB, 9.0),  # someone else
    }
    assert tree_usage(table, 10) == (355 * MIB, pytest.approx(5.1), 3)
    assert tree_usage(table, 99) is None


def test_growth_needs_a_steady_climb_of_real_size():
    climbing = [400 * MIB + i * 20 * MIB for i in range(6)]
    assert memory_growing(climbing) is True
    assert memory_growing(climbing[:5]) is False  # too few samples
    flat = [400 * MIB + i * MIB for i in range(6)]
    assert memory_growing(flat) is False  # 5 MiB is noise
    dipped = list(climbing)
    dipped[3] = 300 * MIB
    assert memory_growing(dipped) is False  # a real drop ends a climb


# --------------------------------------------------------------------------
# the sampler
# --------------------------------------------------------------------------


class _Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


def _reader(tables):
    calls = []

    def read():
        calls.append(1)
        return "ps", tables[min(len(calls), len(tables)) - 1]

    return read, calls


def test_the_sampler_is_rate_limited_and_measures_cpu_between_reads():
    first = {7: ProcessRow(7, 1, 200 * MIB, 10.0)}
    second = {7: ProcessRow(7, 1, 210 * MIB, 13.0)}
    read, calls = _reader([first, second])
    clock = _Clock()
    sampler = KernelSampler(
        reader=read, clock=clock, wall_ms=lambda: 1, min_interval_s=2.0
    )

    a = sampler.sample({"g1": 7})["g1"]
    assert a["rss_bytes"] == 200 * MIB and a["cpu_percent"] is None
    clock.now += 0.5
    sampler.sample({"g1": 7})
    assert len(calls) == 1  # inside the interval: the last read again

    clock.now += 1.5  # two seconds after the first read
    b = sampler.sample({"g1": 7})["g1"]
    assert len(calls) == 2
    assert b["cpu_percent"] == pytest.approx(150.0)  # 3 CPU-s over 2 s
    assert [point["rss"] for point in b["history"]] == [200 * MIB, 210 * MIB]


def test_a_replaced_worker_starts_a_new_history_and_gone_keys_are_dropped():
    tables = [
        {7: ProcessRow(7, 1, 200 * MIB, 10.0), 8: ProcessRow(8, 1, MIB, 0.0)},
        {9: ProcessRow(9, 1, 50 * MIB, 1.0)},
    ]
    read, _ = _reader(tables)
    clock = _Clock()
    sampler = KernelSampler(reader=read, clock=clock, wall_ms=lambda: 1)
    sampler.sample({"g1": 7, "g2": 8})
    clock.now += 5
    after = sampler.sample({"g1": 9})
    assert set(after) == {"g1"}
    assert after["g1"]["cpu_percent"] is None
    assert len(after["g1"]["history"]) == 1


def test_a_real_process_tree_is_measured_from_outside(tmp_path):
    code = (
        "import subprocess, sys, time\n"
        "block = b'x' * (64 * 1024 * 1024)\n"
        "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True
    )
    try:
        assert proc.stdout.readline().strip() == "ready"
        source, table = read_process_table()
        assert source in {"procfs", "ps"}
        usage = tree_usage(table, proc.pid)
        assert usage is not None
        rss, _cpu, count = usage
        assert count >= 2
        assert rss >= 64 * MIB
    finally:
        proc.kill()
        proc.wait()


# --------------------------------------------------------------------------
# supervisor: pids only
# --------------------------------------------------------------------------


class _ProcKernel:
    """A worker stand-in whose pid is a real process; no protocol at all."""

    def __init__(self, proc):
        self._proc = proc
        self.pid = proc.pid
        self.shut_down = False

    def is_alive(self):
        return self._proc.poll() is None

    def interrupt(self):
        return None

    def shutdown(self):
        self.shut_down = True
        self._proc.kill()
        self._proc.wait()


def _sleeper(megabytes: int = 0):
    code = f"import time\nb = b'x' * ({megabytes} * 1024 * 1024)\nprint('ready', flush=True)\ntime.sleep(60)\n"
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True
    )
    assert proc.stdout.readline().strip() == "ready"
    return proc


def test_the_supervisor_hands_over_live_pids_and_nothing_else():
    supervisor = KernelSupervisor()
    proc = _sleeper()
    try:
        kernel = _ProcKernel(proc)
        supervisor.ensure("python", "k", lambda: kernel)
        assert supervisor.worker_pids() == {"python": proc.pid}
        supervisor.stop("python", manual=True, reason="manual_stop")
        assert supervisor.worker_pids() == {}
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


# --------------------------------------------------------------------------
# the routes
# --------------------------------------------------------------------------


def _setup(tmp_path):
    config = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="test-key")
    )

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

        def has_subscriber(self, root_frame_id):
            return False

        def drop_frame(self, root_frame_id):
            return None

    runner = gateway_mod.SessionRunner(config, _Hub(), start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(config, _Hub(), runner))
    return runner, handler


def _call(handler, method, path, *, body=None):
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: body if body is not None else {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api(method, path)
    return replies[-1]


@pytest.fixture
def live(tmp_path):
    runner, handler = _setup(tmp_path)
    frame_id = runner.store.new_frame(kind="turn", project_id="default")
    runner.store.update_frame(frame_id, name="Clustering run")
    state = runner._state(frame_id, "default")
    proc = _sleeper(48)
    kernel = _ProcKernel(proc)
    lease = state.kernels.ensure("python", "k", lambda: kernel)
    runner.store.log_cell(
        frame_id=frame_id,
        root_frame_id=frame_id,
        code="x = 1",
        result={"stdout": "", "usage": {"peak_rss_kb": 1000}},
        cell_index=1,
        generation_id=lease.generation_id,
    )
    # A Web Cell leaves the log row's generation empty; its attempt carries it.
    cell_id = runner.store.log_cell(
        frame_id=frame_id,
        root_frame_id=frame_id,
        code="# Fit k-means\nmodel = fit(x)",
        result={"stdout": "", "usage": {"peak_rss_kb": 1000}},
        cell_index=2,
    )
    with runner.store._lock:
        runner.store._conn.execute(
            "INSERT INTO execution_attempts(attempt_id,group_id,producing_cell_id,"
            "attempt_ordinal,generation_id,allocated_at) VALUES(?,?,?,?,?,?)",
            ("xa-test", "g-test", cell_id, 0, lease.generation_id, 1),
        )
        runner.store._conn.commit()
    yield runner, handler, frame_id, kernel, lease
    if proc.poll() is None:
        proc.kill()
        proc.wait()
    runner.store.close()


def test_the_monitor_lists_a_live_kernel_with_its_usage_and_last_cell(live):
    runner, handler, frame_id, _kernel, lease = live
    code, body = _call(handler, "GET", "/kernels/monitor")
    assert code == 200
    assert body["totals"]["kernels"] == 1
    (row,) = body["kernels"]
    assert row["frame_id"] == frame_id
    assert row["session_title"] == "Clustering run"
    assert row["language"] == "python"
    assert row["generation_id"] == lease.generation_id
    assert row["state"] == "idle"
    assert row["cells_run"] == 2
    assert row["last_cell"]["title"] == "Fit k-means"
    assert row["last_cell"]["code"].endswith("model = fit(x)")
    assert row["rss_bytes"] >= 48 * MIB
    assert body["totals"]["rss_bytes"] == row["rss_bytes"]
    assert row["can_stop"] is True
    assert body["host"]["cpu_count"] >= 1
    assert body["host"]["memory_total_bytes"] > 0
    assert body["sampler"] in {"procfs", "ps"}
    assert len(row["history"]) == 1


def test_polling_faster_than_the_interval_does_not_rescan(live):
    runner, handler, *_ = live
    _call(handler, "GET", "/kernels/monitor")
    sampler = kernel_monitor_routes.sampler_for(runner)
    reads = sampler.reads
    _call(handler, "GET", "/kernels/monitor")
    _call(handler, "GET", "/kernels/monitor")
    assert sampler.reads == reads


def test_stop_goes_through_the_session_stop_even_with_manual_cells_off(live):
    runner, handler, frame_id, kernel, _lease = live
    # The Notebook's own Stop is behind the manual-cells switch ...
    code, body = _call(handler, "POST", f"/frames/{frame_id}/kernel/stop")
    assert code == 403
    assert kernel.shut_down is False
    # ... the monitor's is not: stopping runs no code.
    code, body = _call(
        handler, "POST", "/kernels/monitor/stop", body={"frame_id": frame_id}
    )
    assert code == 200
    assert body["state"] == "stopped"
    assert kernel.shut_down is True
    assert (
        runner._existing_state(frame_id).kernels.status("python")["state"] == "stopped"
    )
    code, body = _call(handler, "GET", "/kernels/monitor")
    assert body["kernels"] == []


@pytest.mark.parametrize("route", ["monitor", "notebook"])
def test_both_stop_routes_answer_with_the_queue_they_cancelled(live, route):
    """The two Stop controls read one receipt: these four fields, with the ids
    of the executions that were waiting and not of the one that was running."""
    runner, handler, frame_id, kernel, _lease = live
    if route == "notebook":
        code, _body = _call(
            handler, "PUT", "/notebook/settings", body={"repl_enabled": True}
        )
        assert code == 200
        path, body = f"/frames/{frame_id}/kernel/stop", {}
    else:
        path, body = "/kernels/monitor/stop", {"frame_id": frame_id}

    state = runner._state(frame_id, "default")
    running, *waiting = [
        runner._queue_execution(state, owner="agent", owner_id=name, reason=name)
        for name in ("running", "waiting-1", "waiting-2")
    ]
    started = threading.Event()

    def hold():
        with runner.executions.admitted(running, cancel_event=state.cancel):
            started.set()
            state.cancel.wait(60)

    threading.Thread(target=hold, daemon=True).start()
    assert started.wait(10)

    # On its own thread: a stop that waits behind the queue must fail this
    # test, not hang it.
    replies: list[tuple] = []
    stop = threading.Thread(
        target=lambda: replies.append(_call(handler, "POST", path, body=body)),
        daemon=True,
    )
    stop.start()
    stop.join(30)
    assert replies == [
        (
            200,
            {
                "ok": True,
                "state": "stopped",
                "frame_id": frame_id,
                "cancelled_queued": [ticket.execution_id for ticket in waiting],
            },
        )
    ]
    assert kernel.shut_down is True


def test_stop_refuses_a_bad_or_unknown_session(live):
    _runner, handler, *_ = live
    with pytest.raises(GatewayError) as bad:
        _call(handler, "POST", "/kernels/monitor/stop", body={"frame_id": ""})
    assert bad.value.code == 400
    with pytest.raises(GatewayError) as missing:
        _call(handler, "POST", "/kernels/monitor/stop", body={"frame_id": "nope"})
    assert missing.value.code == 404


def test_a_team_member_sees_and_stops_only_what_they_may(live, monkeypatch):
    runner, handler, frame_id, kernel, _lease = live
    monkeypatch.setattr(
        kernel_monitor_routes.team_policy, "may_use_session", lambda *a: False
    )
    view = kernel_monitor_routes.monitor_view(runner, runner.store, identity=object())
    assert view["kernels"] == []
    monkeypatch.setattr(
        kernel_monitor_routes.team_policy, "may_use_session", lambda *a: True
    )
    monkeypatch.setattr(
        kernel_monitor_routes.team_policy, "may_control_session", lambda *a: False
    )
    view = kernel_monitor_routes.monitor_view(runner, runner.store, identity=object())
    assert view["kernels"][0]["can_stop"] is False
    with pytest.raises(GatewayError) as refused:
        _call(handler, "POST", "/kernels/monitor/stop", body={"frame_id": frame_id})
    assert refused.value.code == 403
    assert kernel.shut_down is False


def test_the_routes_are_contract_inventory():
    from openai4s.server.contract import http_routes

    routes = http_routes()
    assert "/kernels/monitor" in routes
    assert "/kernels/monitor/stop" in routes


def test_sampling_never_imports_a_third_party_module():
    source = open(sampling.__file__, encoding="utf-8").read()
    assert "psutil" not in source
