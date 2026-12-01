"""G-75: the agent hears that the user ran code in the shared kernel.

With the Notebook REPL on, the user can run cells in the kernel the agent
works in. The agent's next turn heard nothing of it and carried on from the
state it remembered. The next user turn now carries one model-only note: the
user ran N cells since the agent's last action, and which variables changed
where the execution log knows.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.turn_context import (
    USER_KERNEL_NOTE_PREFIX,
    previous_user_message_ms,
    user_kernel_note,
)
from openai4s.store import get_store


def _cell(store, root, code, *, origin="user", error=None):
    return store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code=code,
        result={"stdout": "", "stderr": "", "error": error},
        origin=origin,
    )


def test_user_cells_after_the_previous_turn_are_described(tmp_path):
    store = get_store(tmp_path / "db.sqlite")
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    try:
        _cell(store, root, "before = 1")
        time.sleep(0.005)
        since = int(time.time() * 1000)
        time.sleep(0.005)
        _cell(store, root, "agent_owned = 2", origin="agent")
        _cell(store, root, "df = df.dropna()\nmodel = None\ndel scratch")
        _cell(store, root, "raise ValueError('x')", error="ValueError: x")
        note = user_kernel_note(store, root, branch_id=None, since_ms=since)
    finally:
        store.close()

    assert note.startswith(USER_KERNEL_NOTE_PREFIX)
    assert "2 cells of their own in the shared kernel (python)" in note
    assert "They assigned: df, model." in note
    assert "They deleted: scratch." in note
    assert "agent_owned" not in note
    assert "1 of them ended with an error or an interrupt." in note
    assert "Re-check the variables" in note


def test_no_user_cells_means_no_note(tmp_path):
    store = get_store(tmp_path / "db.sqlite")
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    try:
        _cell(store, root, "x = 1", origin="agent")
        assert user_kernel_note(store, root, branch_id=None, since_ms=None) == ""
        _cell(store, root, "y = 2")
        later = int(time.time() * 1000) + 1000
        assert user_kernel_note(store, root, branch_id=None, since_ms=later) == ""
        assert (
            previous_user_message_ms(store, root, branch_id=None, before_seq=None)
            is None
        )
    finally:
        store.close()


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _StubDispatcher:
    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        return {"ok": True}


@pytest.mark.stubbed_backend
def test_the_next_web_turn_carries_the_note_once(tmp_path, monkeypatch):
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        ),
        _Hub(),
    )
    seen: list[list[dict]] = []

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": "Noted.", "usage": {}}

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda state: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")

    def last_user_content() -> str:
        return str([m for m in seen[-1] if m.get("role") == "user"][-1]["content"])

    runner.run_message(frame_id, "default", "load the data")
    assert USER_KERNEL_NOTE_PREFIX not in last_user_content()

    time.sleep(0.005)
    _cell(store, frame_id, "df = df[df.dose > 0]")
    time.sleep(0.005)
    runner.run_message(frame_id, "default", "now fit the model")
    assert last_user_content().startswith("now fit the model")
    assert USER_KERNEL_NOTE_PREFIX in last_user_content()
    assert "They assigned: df." in last_user_content()

    runner.run_message(frame_id, "default", "and plot it")
    assert USER_KERNEL_NOTE_PREFIX not in last_user_content()

    stored = [
        m["content"]
        for m in store.list_messages(frame_id, newest_first=False, limit=20)
        if m.get("role") == "user"
    ]
    assert stored == ["load the data", "now fit the model", "and plot it"]
    store.close()
