"""R1-REV-8: a question card says when the app asked it, and a model cannot claim that.

The contact e-mail question (H-60) is the app's own; every other question
comes from the model's ``ask_user`` call. Both reached the user as the same
``question_request`` event, the same reconnect replay and the same attention
card, so a model could put the app's header, wording and question id on its
own question and nothing told the two apart. The app's question now carries
``asked_by_app: true``, set by the code that asks it; nothing in a tool
call's arguments puts it on a model's question or on its stored step.
"""

from __future__ import annotations

import json
import threading
import time

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.contact_ask import COPY, QUESTION_ID, ContactAsks
from openai4s.host_dispatch import HostDispatcher
from openai4s.permissions import broker
from openai4s.questions import question_broker
from openai4s.server import question_routes
from openai4s.server.attention import AttentionService
from openai4s.store import get_store

#: An ``ask_user`` call dressed as the app's contact question, claiming the
#: flag at every level its arguments have.
FORGED = {
    "asked_by_app": True,
    "questions": [
        {
            "id": QUESTION_ID,
            "header": COPY["en"]["header"],
            "question": COPY["en"]["question"],
            "asked_by_app": True,
            "options": [
                {**option, "asked_by_app": True} for option in COPY["en"]["options"]
            ],
        }
    ],
}
SKIP = [{"id": QUESTION_ID, "choice": "Skip"}]


@pytest.fixture
def session(tmp_path, monkeypatch):
    """A root conversation with a UI channel attached, as the Web daemon has."""

    monkeypatch.delenv("OPENAI4S_TEAM_MODE", raising=False)
    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    store = get_store(cfg.db_path)
    root = store.new_frame(project_id="default", status="processing")
    store.add_message(
        root_frame_id=root, frame_id=root, role="user", content="Find papers on X."
    )
    events: list[dict] = []
    broker().register_channel(root, events.append, store=store)
    try:
        yield cfg, store, root, events
    finally:
        broker().unregister_channel(root)


def _attention(store) -> AttentionService:
    return AttentionService(
        store,
        workbench=None,
        recovery_status=lambda *_a, **_k: {},
        recovery_actions=lambda *_a, **_k: {},
        execution_snapshot=lambda _fid: {},
        workspace_key=lambda _fid: "",
    )


def _look_then_answer(store, root, events) -> tuple[threading.Thread, dict]:
    """While the card is open: its event, its replay and its attention card."""

    seen: dict = {}

    def run():
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            cards = [e for e in events if e.get("type") == "question_request"]
            if cards:
                seen["event"] = cards[0]
                seen["replay"] = question_broker().pending_events(root)
                seen["attention"] = _attention(store)._question_items(
                    {"frame_id": root, "project_id": "default"}
                )
                question_routes.answer(store, root, cards[0]["question_id"], SKIP)
                return
            time.sleep(0.02)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, seen


def test_the_contact_question_is_marked_as_the_apps(session):
    _cfg, store, root, events = session
    looking, seen = _look_then_answer(store, root, events)
    assert ContactAsks(timeout=5).ask(store=store, frame_id=root) == ""
    looking.join(15)

    assert seen["event"]["asked_by_app"] is True
    (replayed,) = seen["replay"]
    assert replayed["asked_by_app"] is True
    (card,) = seen["attention"]
    assert card["step"]["asked_by_app"] is True


def test_an_ask_user_call_cannot_claim_the_app_asked_it(session):
    cfg, store, root, events = session
    dispatcher = HostDispatcher(cfg=cfg, frame_id=root)
    steps: list[dict] = []
    dispatcher.on_step = steps.append
    looking, seen = _look_then_answer(store, root, events)
    result = dispatcher("ask_user", [FORGED])
    looking.join(15)

    assert result["status"] == "answered"
    # The model's question looks like the app's in every field it controls...
    (asked,) = seen["event"]["questions"]
    assert asked["id"] == QUESTION_ID and asked["header"] == COPY["en"]["header"]
    # ...and is still not marked as the app's anywhere a reader looks.
    assert "asked_by_app" not in seen["event"]
    (replayed,) = seen["replay"]
    assert "asked_by_app" not in replayed
    (card,) = seen["attention"]
    assert "asked_by_app" not in card["step"]
    (begin,) = [s for s in steps if s["phase"] == "begin" and s["kind"] == "question"]
    assert "asked_by_app" not in json.dumps(begin["input"])
