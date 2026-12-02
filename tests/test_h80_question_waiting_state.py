"""H-80: while `ask_user` waits, the session is waiting on the user.

`frames.status` stayed `processing` for the whole wait: the value the schema
names for it, `awaiting_user_response`, was in the schema comment and the
validation set and nowhere else. Sidebar, home and attention board all said
"running", and nothing reminded the user before the 900-second timeout let
the agent decide on its own.
"""

from __future__ import annotations

import threading
import time

import openai4s.server.gateway as gateway_mod
from openai4s.host.questions import (
    AWAITING_USER_RESPONSE,
    QuestionService,
    mark_frame_waiting,
)
from openai4s.questions import QuestionBroker, question_broker
from openai4s.server.attention import AttentionService
from openai4s.store import Store
from tests.test_gateway_engine import _cfg

_SPEC = {
    "questions": [
        {
            "id": "q1",
            "question": "Which export library?",
            "options": [{"label": "python-docx"}, {"label": "Plain Markdown"}],
        }
    ]
}


def _wait_for(predicate, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


def test_the_frame_waits_on_the_user_while_the_card_is_open(tmp_path):
    store = Store(tmp_path / "q.db")
    root = store.new_frame(project_id="default", status="processing")
    broker = QuestionBroker()
    result: dict = {}
    service = QuestionService(
        channel=lambda: (root, lambda _e: None, threading.Event()),
        delegated=lambda: False,
        in_cell=lambda: False,
        broker=broker,
        timeout=10.0,
        mark_waiting=lambda frame, on: mark_frame_waiting(store, frame, on),
    )
    worker = threading.Thread(target=lambda: result.update(service.ask(_SPEC)))
    worker.start()
    assert _wait_for(lambda: broker.pending_events(root))
    assert store.get_frame(root)["status"] == AWAITING_USER_RESPONSE
    question_id = broker.pending_events(root)[0]["question_id"]
    assert broker.answer(root, question_id, [{"id": "q1", "choice": "python-docx"}])
    worker.join(10)
    assert result["status"] == "answered"
    # The turn runs again: the status is the running one, not a terminal one.
    assert store.get_frame(root)["status"] == "processing"
    store.close()


def test_only_the_running_status_turns_into_waiting_and_back(tmp_path):
    store = Store(tmp_path / "s.db")
    root = store.new_frame(project_id="default", status="done")
    mark_frame_waiting(store, root, True)
    assert store.get_frame(root)["status"] == "done"
    store.update_frame(root, status="cancelled")
    mark_frame_waiting(store, root, False)
    assert store.get_frame(root)["status"] == "cancelled"
    store.close()


def test_one_reminder_before_the_agent_decides():
    broker = QuestionBroker()
    events: list[dict] = []
    outcome, answers = broker.ask(
        "root-r", [{"id": "q1"}], emit=events.append, timeout=1.4, remind_before=1.0
    )
    assert (outcome, answers) == ("timed_out", None)
    kinds = [event["type"] for event in events]
    assert kinds == ["question_request", "question_reminder", "question_resolved"]
    assert 0 <= events[1]["seconds_left"] <= 1
    # A wait shorter than the reminder window has nothing to remind about.
    quiet: list[dict] = []
    broker.ask("root-q", [{"id": "q1"}], emit=quiet.append, timeout=0.6)
    assert "question_reminder" not in [event["type"] for event in quiet]


class _Hub:
    def __init__(self) -> None:
        self.directory: list[dict] = []

    def emitter(self, _root):
        return lambda _event: None

    def notify_directory(self, _root, _project, payload):
        self.directory.append(dict(payload))


def test_sidebars_and_the_attention_board_say_waiting_for_your_answer(tmp_path):
    hub = _Hub()
    runner = gateway_mod.SessionRunner(_cfg(tmp_path), hub)
    root = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    stop = threading.Event()
    worker = threading.Thread(
        target=lambda: question_broker().ask(
            root, [{"id": "q1"}], emit=lambda _e: None, cancel_event=stop, timeout=30
        )
    )
    worker.start()
    try:
        assert _wait_for(lambda: question_broker().is_pending(root))
        assert runner.question_waiting(root) is True
        runner._announce_session_status(root, {"type": "question_request"})
        assert hub.directory[-1]["status"] == "question"
        assert hub.directory[-1]["awaiting_answer"] is True

        service = AttentionService(
            runner.store,
            workbench=None,
            recovery_status=lambda *_a, **_k: {},
            recovery_actions=lambda *_a, **_k: {},
            execution_snapshot=lambda _fid: {},
            workspace_key=lambda _fid: "",
        )
        cards = service._question_items({"frame_id": root, "project_id": "default"})
        assert len(cards) == 1
        card = cards[0]
        assert (card["source_kind"], card["severity"], card["action_hint"]) == (
            "question",
            "high",
            "answer",
        )
        assert card["target"]["dock"] == "security"
    finally:
        stop.set()
        worker.join(10)
    runner._announce_session_status(root, {"type": "question_resolved"})
    assert hub.directory[-1]["awaiting_answer"] is False
    assert runner.question_waiting(root) is False
