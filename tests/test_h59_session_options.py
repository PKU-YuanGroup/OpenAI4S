"""H-59: the session options menu switches memory and specialists for this session.

Its Memory and Specialists rows opened the Settings page, where a switch
changed every session. The session now has its own memory switch and its own
specialist list on ``/frames/{id}/review-settings``. Memory off for a session
means no saved memory in its prompt or search, nothing captured from it, and
the agent's memory tools and ``host.remember`` refuse in plain words -- while
every other session keeps its memory.
"""

from __future__ import annotations

import io
import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.host import memory as memory_service
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, project_facts, session_memory
from openai4s.server.memory_capture import MemoryAutoCapture


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _api(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(raw)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw if body is not None else b"")
        handler._route(method)
        return sent

    return runner, call


def _two_sessions(runner):
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    off = store.new_frame(kind="turn", project_id=alpha, status="ready")
    on = store.new_frame(kind="turn", project_id=alpha, status="ready")
    child = store.new_frame(
        kind="delegate", project_id=alpha, parent_id=off, status="ready"
    )
    return store, alpha, off, on, child


def test_memory_off_for_one_session_reads_and_writes_nothing_there(tmp_path):
    runner, call = _api(tmp_path)
    store, alpha, off, on, child = _two_sessions(runner)
    row = store.add_memory(content="Reference gene is ACTB", project_id=alpha)

    reply = call("PATCH", f"/frames/{off}/review-settings", {"memory_enabled": False})
    assert reply["code"] == 200
    assert reply["body"]["memory_enabled"] is False
    assert reply["body"]["memory_global"] is True
    assert call("GET", f"/frames/{on}/review-settings")["body"]["memory_enabled"]

    # No injection, no search -- here only.
    assert session_memory.build(store, alpha, "reference gene", off).text == ""
    assert "ACTB" in session_memory.build(store, alpha, "reference gene", on).text
    found = memory_service.search(store, off, "reference gene")
    assert found["memories"] == []
    assert found["note"] == "memory is turned off for this session"
    assert memory_service.search(store, on, "reference gene")["count"] == 1

    # The agent's writes refuse in plain words, a delegated child's too.
    for frame in (off, child):
        assert memory_service.remember(store, frame, "Uses R 4.1") == {
            "error": "remember: memory is turned off for this session"
        }
    spec = {"memory_id": row["memory_id"], "content": "Reference gene is GAPDH"}
    assert memory_service.update(store, off, spec) == {
        "error": "memory_update: memory is turned off for this session"
    }
    assert "error" in memory_service.forget(store, off, {"memory_id": row["memory_id"]})
    assert [m["content"] for m in store.list_memories(alpha)] == [
        "Reference gene is ACTB"
    ]

    # No capture after a turn, no declared project facts saved.
    calls: list = []

    def model(messages, llm_cfg, **kwargs):
        calls.append(messages)
        return {"content": "[]", "usage": {}}

    capture = MemoryAutoCapture(store=lambda: store, chat_call=model)
    message = "I always want figure labels in English for every analysis."
    assert capture.capture(off, alpha, message, object()) == []
    assert calls == []  # not even a model call
    completion = {
        "output": {"project_facts": ["Counts are in data/counts.tsv, raw integers"]},
        "completion_bullets": ["Counted the reads"],
    }
    assert project_facts.save(store, off, completion) == []
    assert project_facts.save(store, on, completion) != []

    # Back on: the session reads its memory again.
    call("PATCH", f"/frames/{off}/review-settings", {"memory_enabled": True})
    assert "ACTB" in session_memory.build(store, alpha, "reference gene", off).text


def test_settings_memory_off_is_reported_beside_the_session_switch(tmp_path):
    runner, call = _api(tmp_path)
    store, _alpha, off, _on, _child = _two_sessions(runner)
    store.set_setting(memory_prefs.ENABLED_KEY, "0")
    body = call("GET", f"/frames/{off}/review-settings")["body"]
    assert body["memory_enabled"] is True and body["memory_global"] is False
    note = memory_service.search(store, off, "anything")["note"]
    assert note == "memory is turned off in Settings -> Memory"


def test_a_specialist_switched_off_in_the_session_stays_on_elsewhere(tmp_path):
    runner, call = _api(tmp_path)
    store, alpha, off, on, _child = _two_sessions(runner)
    store.upsert_agent(name="qpcr-checker", description="Checks qPCR plates")

    listed = call("GET", f"/frames/{off}/review-settings")["body"]["specialists"]
    names = {row["name"]: row for row in listed}
    assert names["qpcr-checker"]["enabled"] is True
    assert names["qpcr-checker"]["description"] == "Checks qPCR plates"
    builtin = next(row["name"] for row in listed if row["name"] != "qpcr-checker")

    reply = call(
        "PATCH",
        f"/frames/{off}/review-settings",
        {"specialists": {"qpcr-checker": False, builtin: False}},
    )
    assert reply["code"] == 200
    after = {row["name"]: row["enabled"] for row in reply["body"]["specialists"]}
    assert after["qpcr-checker"] is False and after[builtin] is False

    # This session only: the other session and Settings still have both.
    assert store.get_agent("qpcr-checker", project_id=alpha, session_id=off) is None
    assert store.get_agent("qpcr-checker", project_id=alpha, session_id=on)
    assert store.get_agent("qpcr-checker")
    other = call("GET", f"/frames/{on}/review-settings")["body"]["specialists"]
    assert all(row["enabled"] for row in other)

    # An unknown name is refused, and nothing in the request is applied.
    refused = call(
        "PATCH",
        f"/frames/{off}/review-settings",
        {
            "memory_enabled": False,
            "specialists": {"qpcr-checker": True, "no-such-agent": True},
        },
    )
    assert refused["code"] == 404
    assert refused["body"]["code"] == "unknown_specialist"
    assert store.get_agent("qpcr-checker", project_id=alpha, session_id=off) is None
    assert memory_prefs.session_memory_enabled(store, off) is True
