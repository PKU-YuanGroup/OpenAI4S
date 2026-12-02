"""H-3: the model and the step row are told when the kernel was restarted.

The kernel was replaced silently: on a follow-up the model's `df` was gone,
nothing in its context said so, and it inferred the restart from a drop in
memory use. Each Cell's worker generation is now compared with the session's
previous Cell in the same language; when it changed, that Cell's observation
starts with a "[Kernel restarted]" line and its start events carry
``kernel_restarted: true`` for the activity card.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod

pytestmark = [
    pytest.mark.skipif(sys.platform == "win32", reason="SIGKILL is a POSIX signal"),
    pytest.mark.stubbed_backend,
]

RESTARTED = "[Kernel restarted] This cell ran in a new kernel"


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


def _runner(data_dir, monkeypatch, replies, seen, hub, *, max_turns):
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=data_dir,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=max_turns,
        ),
        hub,
    )
    script = list(replies)

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": script.pop(0) if script else "Done.", "usage": {}}

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    return runner


def _last_user(messages: list[dict]) -> str:
    return str([m for m in messages if m.get("role") == "user"][-1]["content"])


def _cell(code: str) -> str:
    return f"```python\n{code}\n```"


def test_the_cell_after_a_kernel_death_says_the_kernel_was_restarted(
    tmp_path, monkeypatch
):
    hub = _Hub()
    seen: list[list[dict]] = []
    runner = _runner(
        tmp_path / "data",
        monkeypatch,
        [
            _cell("df = 1\nprint('loaded')"),
            _cell("print('still here', df)"),
            _cell("import os, signal\nos.kill(os.getpid(), signal.SIGKILL)"),
            _cell("print('df' in globals())"),
        ],
        seen,
        hub,
        max_turns=5,
    )
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    try:
        runner.run_message(frame_id, "default", "load and keep going")
    finally:
        runner.close()

    observations = [_last_user(messages) for messages in seen[1:]]
    # Same kernel: no notice. After the death: the next Cell's notice.
    assert len(seen) == 5
    assert not observations[0].startswith("[Kernel restarted]")
    assert not observations[1].startswith("[Kernel restarted]")
    assert observations[3].startswith(RESTARTED)
    assert "False" in observations[3]
    starts = [
        event
        for event in hub.events
        if event.get("type") == "text_chunk"
        and str(event.get("chunk") or "").startswith("⚙")
    ]
    assert [bool(event.get("kernel_restarted")) for event in starts][:3] == [
        False,
        False,
        False,
    ]
    assert starts[3].get("kernel_restarted") is True
    notebook_starts = [
        event for event in hub.events if event.get("type") == "notebook_cell_start"
    ]
    assert notebook_starts[3].get("kernel_restarted") is True
    assert "kernel_restarted" not in notebook_starts[0]


def test_the_first_cell_after_a_daemon_restart_says_so(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    seen: list[list[dict]] = []
    first = _runner(
        data_dir,
        monkeypatch,
        [_cell("df = 1"), "ok"],
        seen,
        _Hub(),
        max_turns=2,
    )
    frame_id = first.store.new_frame(kind="turn", project_id="default", status="ready")
    try:
        first.run_message(frame_id, "default", "load")
    finally:
        first.close()

    seen.clear()
    second = _runner(
        data_dir,
        monkeypatch,
        [_cell("print('df' in globals())"), "ok"],
        seen,
        _Hub(),
        max_turns=2,
    )
    try:
        second.run_message(frame_id, "default", "use df")
    finally:
        second.close()

    assert _last_user(seen[1]).startswith(RESTARTED)
