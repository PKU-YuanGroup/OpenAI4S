"""R1-RUN-16: `openai4s run` ended by kernel deaths is a failed run, not a crash.

R1-RUN-10 made a dead kernel one failed Cell on the CLI, with the Web's limit
of three deaths in a row. The third death still left `cmd_run` as an
unhandled `KernelWorkerExited`: a crash record in logs/cli-run.log, "the run
crashed" and a Python traceback on stderr, exit 1. Exit 1 is documented as a
bug in this program, which this is not.

The run now ends as a failed run:
- one sentence on stderr, with the Web turn's wording for the same limit;
- exit 3 (ended without completing);
- the traceback only with -v;
- --json prints the error and its code (`kernel_execution_failed`).
The real Agent runs real Cells here: each SIGKILLs its own worker, and the
next Cell spawns a new one.

`shape` runs both checks again behind `tests/_bwrap_launcher.py`, Linux's
process shape: there the kernel's process is bubblewrap, which reports the
SIGKILLed worker as 137, and CI printed "exit code 137" (PR #317).
"""

from __future__ import annotations

import importlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import openai4s.agent.loop as loop_mod
import openai4s.kernel.manager as manager_module
from openai4s.config import Config, LLMConfig
from tests._bwrap_launcher import bwrap_shaped_sandbox, write_launcher

# The module, not the `main` function `openai4s.cli` re-exports under that name.
cli_main = importlib.import_module("openai4s.cli.main")

KILL = "```python\nimport os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n```"


class _ScriptedLLM:
    def __init__(self, replies):
        self._replies = list(replies)

    def __call__(self, messages, cfg, **kw):
        content = self._replies.pop(0) if self._replies else "No more replies."
        return {
            "content": content,
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }


def _run(tmp_path, monkeypatch, **flags):
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setattr(cli_main, "get_config", lambda: cfg)
    monkeypatch.setattr(loop_mod, "chat", _ScriptedLLM([KILL] * 3))
    args = {"task": "run the cell", "json": False, "verbose": False, **flags}
    return cli_main.cmd_run(SimpleNamespace(**args)), cfg


@pytest.fixture(params=["platform", "bwrap"])
def shape(request, tmp_path, monkeypatch):
    if request.param == "bwrap":
        launcher = write_launcher(tmp_path)

        def create(workspace, **_options):
            temp = Path(tempfile.mkdtemp(dir=tmp_path))
            return bwrap_shaped_sandbox(launcher, Path(workspace), temp)

        monkeypatch.setattr(manager_module, "create_kernel_sandbox", create)
    return request.param


def test_the_third_kernel_death_ends_a_failed_run_in_one_line(
    tmp_path, monkeypatch, capsys, shape
):
    monkeypatch.setenv("OPENAI4S_LANG", "en")
    status, cfg = _run(tmp_path, monkeypatch)
    err = capsys.readouterr().err

    assert status == cli_main.RUN_NOT_COMPLETED_EXIT == 3
    errors = [line for line in err.splitlines() if line.startswith("error:")]
    assert errors == [
        "error: the kernel process exited 3 times in a row, the last time while "
        "a cell was running (exit code -9: killed with SIGKILL, which usually "
        "means it ran out of memory), so this run stopped."
    ]
    assert "Traceback" not in err and "crashed" not in err
    assert not (cfg.data_dir / "logs" / "cli-run.log").exists()


def test_verbose_adds_the_traceback_and_chinese_reads_chinese(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("OPENAI4S_LANG", "zh")
    status, _cfg = _run(tmp_path, monkeypatch, verbose=True)
    err = capsys.readouterr().err

    assert status == 3
    assert "Traceback" in err and "KernelWorkerExited" in err
    assert "错误：内核进程已连续退出 3 次，最后一次在单元运行时退出" in err


def test_json_prints_the_error_and_its_code(tmp_path, monkeypatch, capsys, shape):
    status, _cfg = _run(tmp_path, monkeypatch, json=True)
    out, err = capsys.readouterr()

    assert status == 3
    payload = json.loads(out)
    assert payload["code"] == "kernel_execution_failed"
    assert payload["consecutive_deaths"] == 3
    assert payload["exit_code"] == -9
    assert payload["error"].startswith("the kernel process exited 3 times in a row")
    assert payload["frame_id"]
    assert "Traceback" not in err


@pytest.fixture(autouse=True)
def _no_debug(monkeypatch):
    monkeypatch.delenv("OPENAI4S_DEBUG", raising=False)
