"""H-4: a turn ended by kernel deaths says what happened, in the user's language.

It used to read "**这一轮出错了。** internal error": a Chinese prefix glued to
an English code, with the cause (`kernel_execution_failed` /
`KernelWorkerExited`) only in `logs/support.log`. The sentence now names the
Cell, how the process ended, and that the next Cell starts a fresh kernel.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.kernel.errors import KernelWorkerExited
from openai4s.server import gateway as gateway_mod
from openai4s.server.cell_run import (
    kernel_cell_death_narration,
    kernel_turn_failure_code,
    kernel_turn_failure_text,
)


def _death(exit_code=-9, *, index=3, deaths=3) -> KernelWorkerExited:
    exc = KernelWorkerExited(
        "kernel worker exited unexpectedly: /Users/someone/private/run.py",
        exit_code=exit_code,
    )
    exc.cell_execution = SimpleNamespace(cell_index=index)
    exc.consecutive_deaths = deaths
    return exc


def test_the_sentence_names_the_cell_the_signal_and_the_fresh_kernel():
    zh = kernel_turn_failure_text(_death(), "zh")
    en = kernel_turn_failure_text(_death(), "en")

    assert zh is not None and en is not None
    assert "第 3 个单元运行时内核进程退出了" in zh
    assert "SIGKILL" in zh and "内存不足" in zh
    assert "连续退出 3 次" in zh
    assert "下一个单元会启动新的内核" in zh
    assert "cell 3" in en and "SIGKILL" in en and "3 times in a row" in en
    assert "next cell starts a fresh kernel" in en
    for text in (zh, en):
        # No glued generic prefix, no code, nothing the worker wrote.
        assert "internal error" not in text
        assert "这一轮出错了" not in text and "This turn failed" not in text
        assert "kernel_execution_failed" not in text
        assert "/Users/someone" not in text


def test_other_exit_statuses_and_other_failures():
    sigterm = kernel_turn_failure_text(_death(-15, index=None, deaths=1), "zh")
    assert sigterm is not None and "被信号 15（SIGTERM）终止" in sigterm
    assert "一个单元" in sigterm and "连续" not in sigterm
    unknown = kernel_turn_failure_text(_death(None, deaths=1), "en")
    assert unknown is not None and "exit status unknown" in unknown
    assert kernel_turn_failure_text(RuntimeError("boom"), "en") is None
    assert kernel_turn_failure_code(_death()) == "kernel_execution_failed"
    assert kernel_turn_failure_code(RuntimeError("boom")) is None
    narration = kernel_cell_death_narration(-9, "zh")
    assert "SIGKILL" in narration and "下一个单元重新启动" in narration
    assert "SIGKILL" in kernel_cell_death_narration(137, "en")


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        def emit(event):
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id, event):
        event.setdefault("root_frame_id", root_frame_id)
        self.events.append(event)

    def has_subscriber(self, root_frame_id):
        return False


class _StubDispatcher:
    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        return {"ok": True}


KILL_CELL = "```python\nimport os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n```"


@pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is a POSIX signal")
@pytest.mark.stubbed_backend
def test_a_chinese_turn_ended_by_kernel_deaths_reads_in_chinese(tmp_path, monkeypatch):
    hub = _Hub()
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=6,
        ),
        hub,
    )
    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(
        gateway_mod, "chat", lambda *a, **k: {"content": KILL_CELL, "usage": {}}
    )
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    try:
        result = runner.run_message(frame_id, "default", "运行内存压力测试")
    finally:
        runner.close()

    assert result["status"] == "failed"
    visible = "".join(
        str(event.get("chunk") or "")
        for event in hub.events
        if event.get("type") == "text_chunk" and event.get("block_type") == "text"
    )
    assert "第 3 个单元运行时内核进程退出了" in visible
    assert "SIGKILL" in visible
    assert "internal error" not in visible
    assert "这一轮出错了" not in visible
    # The deaths the turn survived are narrated in Chinese too, not as the
    # Cell's English error and code quoted inside a Chinese sentence.
    assert visible.count("这个单元运行时内核进程退出了") == 2
    assert "the kernel process exited" not in visible
    assert "kernel_execution_failed" not in visible
    terminal = [
        event
        for event in hub.events
        if event.get("type") == "frame_update" and event.get("status") == "failed"
    ]
    assert terminal and terminal[-1].get("code") == "kernel_execution_failed"
