"""H-40: automatic capture keeps only durable items, and only as proposals.

A real run saved "do not install packages", "show a plan first" and "deliver
as docx" -- one task's constraints -- as global preferences, and every later
session obeyed them. The extractor now labels each item durable or task-only,
only durable ones are kept, and a kept item is ``pending``: it is listed for a
one-click confirmation and reaches no prompt, search or export until a person
confirms it.
"""

from __future__ import annotations

import io
import json
import sqlite3

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.storage.migrations import SCHEMA_VERSION
from openai4s.store import get_store

MESSAGE = (
    "Analyse the qPCR plate; do not install any packages for this one, and I "
    "always want figure labels in English."
)


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _Model:
    def __init__(self, reply):
        self.reply = reply
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {"content": self.reply, "usage": {}}


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _api(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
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


def _service(store, reply):
    model = _Model(reply)
    return model, MemoryAutoCapture(store=lambda: store, chat_call=model)


REPLY = json.dumps(
    [
        {"text": "Do not install packages.", "lifetime": "task"},
        {
            "text": "Wants figure labels in English.",
            "lifetime": "durable",
            # H-43: a statement about the person, so the global tier.
            "category": "preference",
            "scope": "person",
        },
        "Analyses qPCR plates.",  # unlabelled: not durable by anyone's say-so
    ]
)


def _system_prompt(runner, project_id):
    state = runner._state(runner.create_session(project_id), project_id)
    runner._seed_messages(state)
    return str(next(m for m in state.messages if m["role"] == "system")["content"])


def test_only_durable_items_are_kept_and_they_start_pending(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    _model, service = _service(store, REPLY)
    saved = service.capture("frame-1", "proj_x", MESSAGE, object())
    assert [row["content"] for row in saved] == ["Wants figure labels in English."]
    assert saved[0]["status"] == "pending" and saved[0]["source"] == "auto"

    # Not in effect: not listed, not searched, not in a new session's prompt.
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    assert store.list_memories(project_id="all") == []
    assert store.search_memories("all", "English") == []
    assert "figure labels in English" not in _system_prompt(runner, alpha)

    # Listed for review, with the session that proposed it.
    queue = call("GET", "/memory/pending?project_id=global")["body"]
    assert [row["content"] for row in queue["pending"]] == [
        "Wants figure labels in English."
    ]
    assert queue["pending"][0]["sessions"] == 1 and queue["held"] == []
    by_frame = call("GET", "/memory/pending?project_id=global&frame_id=frame-1")
    assert len(by_frame["body"]["pending"]) == 1
    other = call("GET", "/memory/pending?project_id=global&frame_id=frame-2")
    assert other["body"]["pending"] == []

    # One click: confirmed, and from then on it is standing context.
    memory_id = saved[0]["memory_id"]
    confirmed = call("POST", f"/memory/{memory_id}/confirm?project_id=global", {})
    assert confirmed["code"] == 200 and confirmed["body"]["status"] == "confirmed"
    assert "figure labels in English" in _system_prompt(runner, alpha)
    assert call("GET", "/memory/pending?project_id=global")["body"]["pending"] == []
    again = call("POST", f"/memory/{memory_id}/confirm?project_id=global", {})
    assert again["code"] == 409 and again["body"]["code"] == "memory_not_pending"


def test_a_dismissed_proposal_is_hidden_and_never_proposed_again(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    model, service = _service(store, REPLY)
    (saved,) = service.capture("frame-1", "proj_x", MESSAGE, object())
    memory_id = saved["memory_id"]
    dismissed = call("POST", f"/memory/{memory_id}/dismiss?project_id=global", {})
    assert dismissed["body"] == {
        "ok": True,
        "memory_id": memory_id,
        "status": "dismissed",
    }
    assert call("GET", "/memory/pending?project_id=global")["body"]["pending"] == []
    assert store.list_memories(project_id="all") == []
    # The next session's capture proposes the same thing: nothing is added.
    assert service.capture("frame-2", "proj_x", MESSAGE, object()) == []
    assert len(model.calls) == 2


def test_the_review_routes_refuse_what_they_cannot_answer(tmp_path):
    runner, call = _api(tmp_path)
    assert call("GET", "/memory/pending")["code"] == 400
    missing = call("POST", "/memory/mem_a_000000000000/confirm?project_id=global", {})
    assert missing["code"] == 404 and missing["body"]["code"] == "memory_not_found"
    typed = runner.store.add_memory(content="I study zebrafish", project_id="global")
    refused = call(
        "POST", f"/memory/{typed['memory_id']}/dismiss?project_id=global", {}
    )
    assert refused["code"] == 409  # a confirmed memory is deleted, not dismissed
    assert call("POST", "/memory/x/confirm", {})["code"] == 400  # scope required


def test_a_v46_database_keeps_every_memory_in_effect(tmp_path):
    """Migration 47 on a real schema-46 table: existing rows are confirmed."""
    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    kept = store.add_memory(content="Prefers ggplot2", project_id="global")
    store.close()
    with sqlite3.connect(str(db)) as connection:
        # Rebuilt rather than DROP COLUMN, which older SQLite mis-parses.
        connection.execute("DROP INDEX IF EXISTS ix_memories_scope_status")
        connection.execute(
            "CREATE TABLE _v46_memories (memory_id TEXT PRIMARY KEY, "
            "project_id TEXT NOT NULL DEFAULT 'default', block TEXT, "
            "content TEXT, created_at INTEGER NOT NULL, updated_at INTEGER)"
        )
        connection.execute(
            "INSERT INTO _v46_memories SELECT memory_id,project_id,block,content,"
            "created_at,updated_at FROM memories"
        )
        connection.execute("DROP TABLE memories")
        connection.execute("ALTER TABLE _v46_memories RENAME TO memories")
        connection.execute("DELETE FROM schema_migrations WHERE version=47")
        connection.execute("PRAGMA user_version = 46")

    upgraded = get_store(db)
    try:
        assert upgraded.schema_state()["version"] == SCHEMA_VERSION
        row = upgraded._conn.execute(
            "SELECT status, evidence FROM memories WHERE memory_id=?",
            (kept["memory_id"],),
        ).fetchone()
        assert (row[0], row[1]) == ("confirmed", None)
        assert [m["content"] for m in upgraded.list_memories(project_id="global")] == [
            "Prefers ggplot2"
        ]
    finally:
        upgraded.close()
