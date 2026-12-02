"""H-51: a capture that proposes something says so in the session.

The capture ran after the turn on a background thread and sent nothing: the
person found 33 new memories in Settings later, many of them wrong. Now a
capture that proposed something sends one ``memory_proposed`` event to the
session, carrying the ``pending`` rows with each row's own scope (the one
its Keep / Dismiss must name). A ``held`` profile claim is not put to the
person yet (H-42), and a capture that proposed nothing sends nothing.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server.memory_capture import MemoryAutoCapture
from openai4s.store import get_store

MESSAGE = (
    "Analyse the qPCR plate from the cold room, and I always want figure "
    "labels in English in every project."
)


class _Model:
    def __init__(self, reply: str):
        self.reply = reply

    def __call__(self, messages, llm_cfg, **kwargs):
        return {"content": self.reply, "usage": {}}


class _Inline:
    """A thread factory that runs the capture now, on this thread."""

    def __init__(self, target, name=None, daemon=None):
        self._target = target

    def start(self):
        self._target()


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _service(tmp_path, reply):
    store = get_store(tmp_path / "openai4s.db")
    sent: list[tuple[str, dict]] = []
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_Model(reply),
        thread_factory=_Inline,
        broadcast=lambda root_frame_id, event: sent.append((root_frame_id, event)),
    )
    return store, service, sent


def test_a_proposal_reaches_the_session_with_each_rows_own_scope(tmp_path):
    reply = json.dumps(
        [
            {
                "text": "Wants figure labels in English.",
                "lifetime": "durable",
                "category": "preference",
                "scope": "person",
            },
            {
                "text": "The plates are read on the cold-room cycler.",
                "lifetime": "durable",
                "category": "fact",
                "scope": "project",
            },
            # H-42: a profile claim is held, not put to the person yet.
            {
                "text": "Works in molecular biology.",
                "lifetime": "durable",
                "category": "user",
                "scope": "person",
            },
        ]
    )
    store, service, sent = _service(tmp_path, reply)
    service.after_turn("frame-1", "proj_x", MESSAGE, object())

    assert len(sent) == 1
    root, event = sent[0]
    assert root == "frame-1"
    assert event["type"] == "memory_proposed" and event["frame_id"] == "frame-1"
    shown = {row["content"]: row for row in event["memories"]}
    assert set(shown) == {
        "Wants figure labels in English.",
        "The plates are read on the cold-room cycler.",
    }
    assert shown["Wants figure labels in English."]["project_id"] == "global"
    assert shown["The plates are read on the cold-room cycler."]["project_id"] == (
        "proj_x"
    )
    assert all(row["status"] == "pending" for row in event["memories"])
    # The ids are the rows the review queue lists, so Keep / Dismiss work.
    queue = store.memories.review("proj_x", root_frame_id="frame-1")
    assert {row["memory_id"] for row in queue["pending"]} == {
        row["memory_id"] for row in event["memories"]
    }
    assert [row["content"] for row in queue["held"]] == ["Works in molecular biology."]


def test_nothing_is_sent_when_nothing_was_proposed(tmp_path):
    reply = json.dumps(
        [
            {"text": "Do not install packages.", "lifetime": "task"},
            {
                "text": "Works in molecular biology.",
                "lifetime": "durable",
                "category": "user",
                "scope": "person",
            },
        ]
    )
    _store, service, sent = _service(tmp_path, reply)
    service.after_turn("frame-1", "proj_x", MESSAGE, object())
    assert sent == []


def test_a_failing_notice_does_not_undo_the_capture(tmp_path):
    store = get_store(tmp_path / "openai4s.db")
    reply = json.dumps(
        [
            {
                "text": "The plates are read on the cold-room cycler.",
                "lifetime": "durable",
                "category": "fact",
                "scope": "project",
            }
        ]
    )

    def broken(root_frame_id, event):
        raise RuntimeError("socket closed")

    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_Model(reply),
        thread_factory=_Inline,
        broadcast=broken,
    )
    service.after_turn("frame-1", "proj_x", MESSAGE, object())
    queue = store.memories.review("proj_x", root_frame_id="frame-1")
    assert [row["content"] for row in queue["pending"]] == [
        "The plates are read on the cold-room cycler."
    ]


class _Hub:
    def __init__(self):
        self.events: list[tuple[str, dict]] = []

    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        self.events.append((root_frame_id, event))


def test_the_gateway_wires_the_capture_to_the_session_broadcast(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub)
    event = runner.memory_capture.announce(
        "frame-9",
        [
            {
                "memory_id": "mem_a_1",
                "project_id": "global",
                "block": "preference",
                "content": "Wants English labels.",
                "status": "pending",
            }
        ],
    )
    assert event is not None
    assert hub.events == [("frame-9", event)]
