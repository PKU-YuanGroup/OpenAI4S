"""G-30: the optional "about your work" answers from first-run setup.

Three closed-vocabulary answers (field, usual data, preferred language) are
stored per person, read back by ``GET /onboarding`` to order the examples
and starter prompts, and kept as one user-labelled memory on a single-user
install -- replaced on a new answer, deleted when every answer is cleared.
"""

from __future__ import annotations

import io
import json
from types import SimpleNamespace

from openai4s import onboarding_profile
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.storage.memories import GLOBAL_SCOPE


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

    def call(method, path, body=None, *, identity=None):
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
        if identity is not None:
            handler._team_identity = identity
        handler._route(method)
        return sent

    return runner, call


def _profile_memories(store):
    return [
        row
        for row in store.list_memories(project_id=GLOBAL_SCOPE)
        if row.get("block") == onboarding_profile.MEMORY_BLOCK
    ]


def test_answers_are_saved_read_back_and_kept_as_one_user_memory(tmp_path):
    runner, call = _api(tmp_path)
    before = call("GET", "/onboarding")
    assert before["code"] == 200
    assert before["body"]["research_profile"] == {
        "field": "",
        "data": "",
        "language": "",
    }

    saved = call(
        "PUT",
        "/onboarding/profile",
        {"field": "chemistry", "data": "spectra", "language": "zh"},
    )
    assert saved["code"] == 200
    assert saved["body"] == {
        "field": "chemistry",
        "data": "spectra",
        "language": "zh",
        "memory": "saved",
    }
    after = call("GET", "/onboarding")["body"]["research_profile"]
    assert after == {"field": "chemistry", "data": "spectra", "language": "zh"}

    rows = _profile_memories(runner.store)
    assert len(rows) == 1
    # Labelled as the user's own, in the scope every project inherits.
    assert rows[0]["source"] == "user"
    assert "chemistry" in rows[0]["content"]
    assert "spectra" in rows[0]["content"]
    assert "Chinese" in rows[0]["content"]

    # A new answer replaces the row; it does not accumulate.
    call("PUT", "/onboarding/profile", {"field": "physics", "data": "", "language": ""})
    rows = _profile_memories(runner.store)
    assert [row["content"] for row in rows] == [
        "About the user (from first-run setup): works in physics."
    ]

    # Clearing every answer deletes the memory and the stored answers.
    cleared = call("PUT", "/onboarding/profile", {})
    assert cleared["body"]["memory"] == "cleared"
    assert _profile_memories(runner.store) == []
    assert runner.store.get_setting(onboarding_profile.SETTING_KEY) is None


def test_an_unknown_answer_is_refused_not_dropped(tmp_path):
    runner, call = _api(tmp_path)
    refused = call("PUT", "/onboarding/profile", {"field": "astrology"})
    assert refused["code"] == 400
    assert refused["body"]["code"] == "bad_request"
    refused = call("PUT", "/onboarding/profile", {"language": ["en"]})
    assert refused["code"] == 400
    assert runner.store.get_setting(onboarding_profile.SETTING_KEY) is None
    assert _profile_memories(runner.store) == []


def test_team_mode_keeps_answers_per_person_and_writes_no_global_memory(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    # The route reads only the caller's id; the identity carries it.
    alice = SimpleNamespace(user_id="u-alice")
    saved = onboarding_profile.save(
        store, {"field": "social_science"}, user_id=alice.user_id, write_memory=False
    )
    assert saved["memory"] == "not_in_team_mode"
    assert onboarding_profile.load(store, "u-alice")["field"] == "social_science"
    # Another person, and the single-user key, see nothing of it.
    assert onboarding_profile.load(store, "u-bob")["field"] == ""
    assert onboarding_profile.load(store, None)["field"] == ""
    assert _profile_memories(store) == []


def test_memory_text_says_only_what_was_answered():
    assert (
        onboarding_profile.memory_text({"field": "", "data": "", "language": ""}) == ""
    )
    text = onboarding_profile.memory_text(
        {"field": "", "data": "tables", "language": "en"}
    )
    assert text == (
        "About the user (from first-run setup): usually works with tables and "
        "spreadsheets; prefers answers in English."
    )
