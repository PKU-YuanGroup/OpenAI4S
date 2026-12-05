"""H-2: a turn the kernel's deaths ended can be continued without redoing work.

The failure bubble offered nothing: Continue was limited to five model-stream
codes and the kernel death fell through to ``internal_error``. The turn now
ends with ``kernel_execution_failed`` (H-4), the recovery note for that code
says recorded results stand and finished steps are not to be redone, and the
next turn -- the one Continue sends -- carries that note to the model.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from openai4s.agent.recovery import recovery_message
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod


def test_the_recovery_note_keeps_results_and_forbids_redoing_steps():
    note = recovery_message("kernel_execution_failed")
    assert note is not None and note["role"] == "system"
    text = note["content"]
    assert text.startswith("[Stopped turn recovery]")
    assert "kernel process exited" in text
    assert "Variables and imports from before are gone" in text
    assert "recorded cell results remain" in text
    assert "Do not redo finished steps" in text


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None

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
def test_the_turn_after_kernel_deaths_carries_the_recovery_note(tmp_path, monkeypatch):
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=6,
        ),
        _Hub(),
    )
    seen: list[list[dict]] = []
    replies = [KILL_CELL, KILL_CELL, KILL_CELL, "Picking up from the results."]

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": replies.pop(0) if replies else "Done.", "usage": {}}

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    runner.cfg.max_turns = 6
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    try:
        first = runner.run_message(frame_id, "default", "run the memory test")
        runner.cfg.max_turns = 1
        runner.run_message(frame_id, "default", "Continue from the completed work.")
        terminals = [
            event.get("result") or {}
            for group in runner.store.list_action_groups(frame_id)
            if group.get("kind") == "terminal"
            for event in group.get("events") or ()
        ]
    finally:
        runner.close()

    assert first["status"] == "failed"
    assert terminals and terminals[0].get("reason") == "kernel_execution_failed"
    continued = seen[-1]
    notes = [
        m
        for m in continued
        if m.get("role") == "system"
        and "[Stopped turn recovery]" in str(m.get("content"))
    ]
    assert notes and "Do not redo finished steps" in notes[-1]["content"]
