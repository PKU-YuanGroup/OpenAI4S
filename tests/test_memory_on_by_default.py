"""G-125: memory is on by default, labelled by source, searchable, clearable,
and grows by itself after a turn -- bounded, metered and switchable off."""

from __future__ import annotations

import io
import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.memory_capture import MemoryAutoCapture, parse_candidates
from openai4s.store import get_store


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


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


# ---- on by default ---------------------------------------------------------


def test_memory_is_on_until_someone_turns_it_off(tmp_path):
    runner, call = _api(tmp_path)
    assert call("GET", "/memory/enabled")["body"]["enabled"] is True
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    store.add_memory(content="ON-CANARY prefers ggplot2", project_id=alpha)
    state = runner._state(runner.create_session(alpha), alpha)
    runner._seed_messages(state)
    system = str(next(m for m in state.messages if m["role"] == "system")["content"])
    assert "ON-CANARY" in system

    call("PUT", "/memory/enabled", {"enabled": False})
    assert call("GET", "/memory/enabled")["body"]["enabled"] is False
    assert memory_prefs.memory_enabled(store) is False


# ---- labelled by source ----------------------------------------------------


def test_every_memory_says_who_wrote_it(tmp_path):
    from openai4s.host_dispatch import build_dispatcher

    runner, call = _api(tmp_path)
    saved = call(
        "POST", "/memory", {"content": "I study zebrafish", "project_id": "global"}
    )["body"]
    assert saved["source"] == "user"

    dispatcher = build_dispatcher(
        Config(data_dir=tmp_path), workspace=tmp_path / "workspace"
    )
    assert dispatcher("remember", [{"content": "Uses R for stats"}])["ok"] is True
    rows = call("GET", "/memory?project_id=all")["body"]["memories"]
    by_content = {row["content"]: row["source"] for row in rows}
    assert by_content["I study zebrafish"] == "user"
    assert by_content["Uses R for stats"] == "agent"


# ---- search and clear-all ---------------------------------------------------


def test_search_and_a_confirmed_clear_that_really_deletes(tmp_path):
    runner, call = _api(tmp_path)
    for text in ("Works on zebrafish fins", "Prefers English axis labels"):
        call("POST", "/memory", {"content": text, "project_id": "global"})
    found = call("GET", "/memory/search?project_id=all&q=zebrafish")["body"]
    assert [row["content"] for row in found["memories"]] == ["Works on zebrafish fins"]
    assert call("GET", "/memory/search?q=x")["code"] == 400  # a scope is required

    refused = call("POST", "/memory/clear", {"project_id": "all"})
    assert refused["code"] == 400
    assert refused["body"]["code"] == "memory_clear_unconfirmed"
    assert len(call("GET", "/memory?project_id=all")["body"]["memories"]) == 2

    cleared = call("POST", "/memory/clear", {"project_id": "all", "confirm": True})
    assert cleared["body"]["deleted"] == 2
    rows = runner.store._conn.execute("SELECT COUNT(*) FROM memories").fetchone()
    assert rows[0] == 0  # deleted, not hidden


# ---- automatic capture ------------------------------------------------------


class _Model:
    def __init__(self, reply: str):
        self.reply = reply
        self.calls: list[list[dict]] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        self.calls.append(messages)
        return {"content": self.reply, "usage": {"prompt_tokens": 10}}


def _capture(tmp_path, reply, *, team=False):
    store = get_store(Config(data_dir=tmp_path).db_path)
    model = _Model(reply)
    metered: list = []
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=model,
        usage_sink=lambda fid, usage: metered.append((fid, usage)),
        team_mode=lambda: team,
    )
    return store, model, metered, service


MESSAGE = "Please plot the fin regeneration data; I always want English axis labels."


@pytest.fixture
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _durable(*texts):
    """The extractor's reply: each item a durable statement about the person
    (H-40 lifetime, H-43 category and scope)."""
    return json.dumps(
        [
            {
                "text": text,
                "lifetime": "durable",
                "category": "preference",
                "scope": "person",
            }
            for text in texts
        ]
    )


def test_one_metered_call_keeps_clean_durable_lines_labelled_auto(tmp_path, capture_on):
    reply = _durable(
        "Prefers English axis labels on figures.",
        # Built, so the source holds no key-shaped literal.
        "Their API key is " + "sk-" + "live-" + "1234567890abcdef" * 2,
        "The password for the cluster is hunter2",
        "x" * 400,
        "Prefers English axis labels on figures.",
    )
    store, model, metered, service = _capture(tmp_path, reply)
    saved = service.capture("frame-1", "proj_x", MESSAGE, object())
    assert [row["content"] for row in saved] == [
        "Prefers English axis labels on figures."
    ]
    assert saved[0]["source"] == "auto" and saved[0]["project_id"] == "global"
    # H-40: proposed, not in effect until a person confirms it.
    assert saved[0]["status"] == "pending"
    assert len(model.calls) == 1 and len(metered) == 1
    assert metered[0][0] == "frame-1"
    # The extractor read the user's message only.
    assert model.calls[0][1]["content"] == MESSAGE
    # Already remembered: a second capture adds nothing new.
    assert service.capture("frame-1", "proj_x", MESSAGE, object()) == []


def test_capture_respects_its_switch_the_message_length_and_the_daily_cap(
    tmp_path, capture_on
):
    store, model, _metered, service = _capture(tmp_path, "[]")
    memory_prefs.set_auto_capture(store, False)
    assert service.capture("f", "p", MESSAGE, object()) == []
    memory_prefs.set_auto_capture(store, True)
    assert service.capture("f", "p", "ok", object()) == []  # too short to ask
    assert model.calls == []
    for _ in range(memory_prefs.DAILY_CALL_CAP + 3):
        service.capture("f", "p", MESSAGE, object())
    assert len(model.calls) == memory_prefs.DAILY_CALL_CAP
    store.set_setting("memory_enabled", "0")
    assert memory_prefs.auto_capture_enabled(store) is False


def test_the_server_switch_turns_capture_off(tmp_path, monkeypatch):
    monkeypatch.setenv(memory_prefs.AUTO_ENV, "0")
    _store, model, _metered, service = _capture(tmp_path, "[]")
    assert service.capture("f", "p", MESSAGE, object()) == []
    assert model.calls == []


def test_team_mode_capture_is_the_owners_and_stays_in_the_project(tmp_path, capture_on):
    reply = _durable("Works on zebrafish.")
    real, _model, _metered, _service = _capture(tmp_path, reply, team=True)

    class _TeamStore:
        """The real Store, with the session owned by user u-1."""

        team = type(
            "T", (), {"session_owner": staticmethod(lambda fid: {"user_id": "u-1"})}
        )()

        def __getattr__(self, name):
            return getattr(real, name)

    store = _TeamStore()
    service = MemoryAutoCapture(
        store=lambda: store, chat_call=_Model(reply), team_mode=lambda: True
    )
    memory_prefs.set_auto_capture(store, False, "u-2")  # someone else's switch
    saved = service.capture("frame-1", "proj_team", MESSAGE, object())
    assert [row["project_id"] for row in saved] == ["proj_team"]
    memory_prefs.set_auto_capture(store, False, "u-1")
    assert memory_prefs.auto_capture_enabled(store, "u-1") is False
    assert memory_prefs.auto_capture_enabled(store, "u-2") is False
    assert memory_prefs.auto_capture_enabled(store, None) is True


def test_the_page_reads_and_sets_the_capture_switch(tmp_path, capture_on):
    _runner, call = _api(tmp_path)
    state = call("GET", "/memory/auto")["body"]
    assert state["enabled"] is True and state["daily_cap"] == 20
    state = call("PUT", "/memory/auto", {"enabled": False})["body"]
    assert state["enabled"] is False and state["switch"] is False
    assert call("PUT", "/memory/auto", {"enabled": "no"})["code"] == 400


def test_parse_candidates_takes_only_a_json_array_of_labelled_short_lines():
    assert parse_candidates("no json here") == []
    assert parse_candidates(
        'Sure: [{"text": "a fact about them", "lifetime": "durable"}] done'
    ) == [
        # H-43: no category or scope given -> the project's fact.
        {
            "text": "a fact about them",
            "lifetime": "durable",
            "category": "fact",
            "scope": "project",
            # H-41: no action given -> an add (the similarity check still runs).
            "action": "add",
            "into": None,
        }
    ]
    assert parse_candidates('{"not": "a list"}') == []
    # H-40: an unlabelled line is not durable by anyone's say-so.
    assert parse_candidates('["a fact about them"]') == []
