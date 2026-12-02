"""H-50: an open session re-reads its memory set at the start of every turn.

The set was fixed when the session's system prompt was built: a session made
with one memory still said "1 saved memory applied" five turns later, and an
entry deleted in Settings stayed in its prompt until a restart, revert or
branch rebuilt it. Now each turn rebuilds the memory section -- the system
prompt's tail -- and rewrites it only when it changed, so an unchanged set
leaves the cached prefix alone; the turn's user message records that turn's
set.
"""

from __future__ import annotations

import json

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import session_memory


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _runner(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=2,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    return runner, store, alpha


def _system(state) -> str:
    return str(next(m for m in state.messages if m["role"] == "system")["content"])


def test_a_memory_deleted_in_settings_leaves_the_open_session(tmp_path):
    runner, store, alpha = _runner(tmp_path)
    wrong = store.add_memory(content="Reference gene is ACTB", project_id=alpha)
    store.add_memory(content="Plots use English labels", project_id=alpha)
    state = runner._state(runner.create_session(alpha), alpha)
    runner._seed_messages(state)
    before = _system(state)
    assert "Reference gene is ACTB" in before
    assert len(state.memories_applied) == 2

    # Nothing changed: the prompt is not rewritten at all.
    assert session_memory.refresh(state, store) is False
    assert _system(state) is before

    # Settings -> Memory deletes it (the route's own call).
    assert store.delete_memory(wrong["memory_id"], project_id=alpha)
    assert session_memory.refresh(state, store) is True
    after = _system(state)
    assert "Reference gene is ACTB" not in after
    assert "Plots use English labels" in after
    assert [m["preview"] for m in state.memories_applied] == [
        "Plots use English labels"
    ]
    # Only the tail moved: everything before the memory section is the same
    # text, so a provider's cached prefix of it still matches.
    head = before[: before.index("Long-term memory holds")]
    assert after.startswith(head)
    assert after.endswith(state.memory_section)


def test_a_memory_saved_later_reaches_the_open_session(tmp_path):
    runner, store, alpha = _runner(tmp_path)
    state = runner._state(runner.create_session(alpha), alpha)
    runner._seed_messages(state)
    assert state.memories_applied == []
    store.add_memory(content="Counts live in data/counts.tsv", project_id=alpha)
    assert session_memory.refresh(state, store) is True
    assert "Counts live in data/counts.tsv" in _system(state)
    assert len(state.memories_applied) == 1


def _finalize_reply(messages, cfg, on_delta=None, **kwargs):
    arguments = {"summary": "Done.", "completion_bullets": ["Answered the request"]}
    call = {
        "id": "finalize-1",
        "wire_id": "finalize-1",
        "name": "finalize_response",
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }
    return {
        "content": "",
        "usage": {},
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
    }


def test_each_turn_records_its_own_memory_set(monkeypatch, tmp_path):
    runner, store, alpha = _runner(tmp_path)
    frame_id = runner.create_session(alpha)
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        state.dispatcher = dispatcher
        return dispatcher

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(runner.memory_capture, "after_turn", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", _finalize_reply)

    first = store.add_memory(content="Reference gene is ACTB", project_id=alpha)
    assert runner.run_message(frame_id, alpha, "Normalise the qPCR data")["status"] == (
        "completed"
    )
    store.delete_memory(first["memory_id"], project_id=alpha)
    store.add_memory(content="Reference gene is GAPDH", project_id=alpha)
    assert runner.run_message(frame_id, alpha, "Now plot it")["status"] == "completed"

    rows = [r for r in store.list_messages(frame_id) if r.get("role") == "user"]
    applied = [
        (
            [m["preview"] for m in json.loads(r.get("metadata") or "{}")["memories"]]
            if isinstance(r.get("metadata"), str)
            else [m["preview"] for m in (r.get("metadata") or {})["memories"]]
        )
        for r in rows
    ]
    assert applied == [["Reference gene is ACTB"], ["Reference gene is GAPDH"]]
    system = str(runner._state(frame_id, alpha).messages[0]["content"])
    assert "GAPDH" in system and "ACTB" not in system
