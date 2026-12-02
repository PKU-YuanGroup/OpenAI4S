"""H-85: after a manual Stop, Continue builds on the recorded results.

The stopped marker's Continue sent a bare "继续" / "Continue", with no note
that what finished before the Stop stands, so the model restarted from the
top. A Stop now leaves a [Stopped turn recovery] note in the history -- live,
and in the same place when the history is rebuilt from the Action Ledger --
and the button sends the existing continuation prompt (frontend
`stopped.test.ts`).
"""

from __future__ import annotations

from types import SimpleNamespace

from openai4s.agent.ledger import reduce_action_groups
from openai4s.agent.recovery import recovery_message
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def test_the_stop_note_keeps_finished_results():
    note = recovery_message("cancelled")
    assert note is not None and note["role"] == "system"
    assert note["content"].startswith("[Stopped turn recovery]")
    assert "stopped by the user" in note["content"]
    assert "their results stand" in note["content"]
    assert "Do not redo finished steps" in note["content"]


def test_a_stopped_turn_leaves_the_note_for_the_turn_continue_sends(
    monkeypatch, tmp_path
):
    runner = gateway_mod.SessionRunner(
        Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        ),
        _Hub(),
    )
    dispatcher = SimpleNamespace(last_output=None)
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")

    def ensure_runtime(state):
        # Booted once, as the real runtime is: the history then persists.
        if state.dispatcher is not dispatcher:
            state.dispatcher = dispatcher
            state.messages = [{"role": "system", "content": "sys"}]
        return dispatcher

    seen: list[list[dict]] = []

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": "```python\nimport time\ntime.sleep(600)\n```", "usage": {}}

    def stopped_execute(state, code, origin, emit, stream=True, language="python"):
        del code, origin, emit, stream, language
        state.cancel.set()
        return {
            "result": {"stdout": "", "stderr": "", "error": None, "interrupted": True}
        }

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(runner, "_execute_and_log", stopped_execute)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    try:
        stopped = runner.run_message(frame_id, "default", "fit the long model")
        monkeypatch.setattr(
            gateway_mod,
            "chat",
            lambda m, *a, **k: seen.append(list(m))
            or {
                "content": "Continuing.",
                "usage": {},
            },
        )
        runner.run_message(frame_id, "default", "Continue from the completed work.")
        rebuilt = reduce_action_groups(runner.store.list_action_groups(frame_id))
    finally:
        runner.close()

    assert stopped["status"] == "cancelled"

    def notes(messages):
        return [
            m
            for m in messages
            if m.get("role") == "system"
            and "stopped by the user" in str(m.get("content"))
        ]

    # The turn Continue sends carries the note once, and a ledger rebuild of
    # the history derives the same note from the cancelled terminal.
    assert len(notes(seen[-1])) == 1
    assert len(notes(rebuilt)) == 1
