"""G-3: `openai4s logs [--tail N] [--follow]` reads the daemon's event log.

There was no command to look at what a daemon had been doing: only
`diagnostics`, which packs a bundle for a bug report. `logs` prints the
event file G-4 writes, oldest first across its rotated generations, and
follows it as it grows -- including across a rotation.
"""

from __future__ import annotations

import importlib
import io
import json
import os
from pathlib import Path

import pytest

from openai4s import observability
from openai4s.cli import logs
from openai4s.config import get_config


def _cli():
    return importlib.import_module("openai4s.cli.main")


def _line(event: str, ts: float, **fields) -> str:
    return json.dumps({"ts": ts, "event": event, "pid": 7, **fields})


@pytest.fixture
def logs_dir(tmp_path) -> Path:
    path = tmp_path / "logs"
    path.mkdir()
    (path / "events.log.2").write_text(_line("daemon.start", 1.0, port=8760) + "\n")
    (path / "events.log.1").write_text(
        _line("llm.call.start", 2.0, provider="ark", attempt=1) + "\n"
    )
    (path / "events.log").write_text(
        _line(
            "llm.call.error", 3.0, provider="ark", reason="timeout", duration_ms=258000
        )
        + "\n"
        + _line("llm.call.end", 4.0, provider="ark", attempt=2, duration_ms=900)
        + "\n"
    )
    return path


def test_generations_are_read_oldest_first(logs_dir):
    events = [json.loads(line)["event"] for line in logs.tail_lines(logs_dir, 0)]
    assert events == [
        "daemon.start",
        "llm.call.start",
        "llm.call.error",
        "llm.call.end",
    ]
    assert [json.loads(x)["ts"] for x in logs.tail_lines(logs_dir, 2)] == [3.0, 4.0]


def test_a_line_reads_as_time_event_and_fields(logs_dir):
    out = io.StringIO()
    assert logs.run(logs_dir, tail=1, as_json=False, follow_file=False, out=out) == 0
    (line,) = out.getvalue().splitlines()
    assert "llm.call.end" in line
    assert "provider=ark" in line and "duration_ms=900" in line
    assert line.endswith("[pid 7]")


def test_json_prints_the_raw_lines(logs_dir):
    out = io.StringIO()
    logs.run(logs_dir, tail=0, as_json=True, follow_file=False, out=out)
    assert [json.loads(x)["event"] for x in out.getvalue().splitlines()][0] == (
        "daemon.start"
    )


def test_a_torn_line_does_not_crash_the_reader():
    assert logs.render('{"ts": 1, "eve') == '{"ts": 1, "eve'


def test_no_log_yet_says_where_it_will_be(tmp_path):
    err = io.StringIO()
    code = logs.run(
        tmp_path / "logs", tail=10, as_json=False, follow_file=False, err=err
    )
    assert code == 1
    assert "no events logged yet" in err.getvalue()
    assert "events.log" in err.getvalue()


def test_follow_prints_appended_lines_and_survives_rotation(tmp_path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir()
    path = logs_dir / "events.log"
    path.write_text(_line("daemon.start", 1.0) + "\n")
    seen: list[str] = []
    steps = iter(range(10))

    def tick(_seconds):
        step = next(steps)
        if step == 0:
            with path.open("a") as handle:
                handle.write(_line("kernel.spawn", 2.0) + "\n")
        elif step == 1:
            os.replace(path, logs_dir / "events.log.1")
            path.write_text(_line("kernel.exit", 3.0) + "\n")

    stop = {"n": 0}

    def should_stop():
        stop["n"] += 1
        return stop["n"] > 4

    logs.follow(path, seen.append, sleep=tick, should_stop=should_stop)
    assert [json.loads(x)["event"] for x in seen] == ["kernel.spawn", "kernel.exit"]


def test_the_command_reads_this_data_dirs_log(capsys):
    cfg = get_config()
    observability.close_event_file()
    observability.log_event("daemon.start", port=8811)
    observability.close_event_file()

    assert _cli().main(["logs", "--tail", "5"]) == 0
    out = capsys.readouterr().out
    assert "daemon.start" in out and "port=8811" in out
    assert (Path(cfg.data_dir) / "logs" / "events.log").is_file()


def test_the_command_creates_nothing(tmp_path, monkeypatch, capsys):
    import openai4s.config as config_mod

    missing = tmp_path / "typo"
    # recorded so the CLI's own write is undone at teardown
    monkeypatch.setenv("OPENAI4S_DATA_DIR", os.environ["OPENAI4S_DATA_DIR"])
    monkeypatch.setattr(config_mod, "_CONFIG", None)
    assert _cli().main(["--data-dir", str(missing), "logs"]) == 1
    assert not missing.exists()


def test_logs_is_listed_in_the_overview():
    groups = dict(_cli()._COMMAND_GROUPS)
    assert "logs" in groups["maintenance"]
