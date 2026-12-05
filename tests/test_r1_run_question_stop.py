"""R1-RUN-7: a question the user's Stop left open is not "left to the agent".

Reproduced on the scripted daemon (ASK scenario, Stop while the card is
open): the step was stored ``done`` with ``status: agent_decides`` and every
answer ``decided_by: agent``, and the card read "left to the agent" -- but
nobody decided anything; the turn was stopped. It is now stored the way a
restart leaves an open question (R1-REV-6): step ``cancelled``, no answers,
the reason, in the session's language.
"""

from __future__ import annotations

import threading
import time

from openai4s.config import Config, LLMConfig
from openai4s.host.questions import CANCELLED, QuestionService
from openai4s.host_dispatch import HostDispatcher
from openai4s.permissions import broker
from openai4s.questions import QuestionBroker, question_broker
from openai4s.store import get_store

_SPEC = {
    "questions": [
        {
            "id": "q1",
            "header": "Test choice",
            "question": "Which test should I report?",
            "options": [
                {"label": "Welch t-test", "recommended": True},
                {"label": "Mann-Whitney U"},
            ],
        }
    ]
}


def test_the_service_says_the_question_was_not_answered():
    stop = threading.Event()
    stop.set()
    result = QuestionService(
        channel=lambda: ("root", lambda _event: None, stop),
        delegated=lambda: False,
        in_cell=lambda: False,
        broker=QuestionBroker(),
        timeout=5.0,
    ).ask(_SPEC)

    assert result["status"] == CANCELLED
    assert result["answers"] == []
    assert "still unanswered" in result["content"]
    assert "decide yourself" not in result["content"]
    assert "left this to you" not in result["content"]


def _stop_while_open(tmp_path, user_text):
    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    store = get_store(cfg.db_path)
    root = store.new_frame(project_id="default", status="processing")
    store.add_message(root_frame_id=root, role="user", content=user_text)
    stop = threading.Event()
    broker().register_channel(root, lambda _event: None, store=store, cancel_event=stop)
    dispatcher = HostDispatcher(cfg=cfg, frame_id=root)
    steps: list[dict] = []
    dispatcher.on_step = steps.append
    result: dict = {}
    worker = threading.Thread(
        target=lambda: result.update(dispatcher("ask_user", [_SPEC]))
    )
    try:
        worker.start()
        deadline = time.monotonic() + 10
        while not question_broker().is_pending(root) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert question_broker().is_pending(root)
        stop.set()  # the user presses Stop while the card is open
        worker.join(10)
    finally:
        broker().unregister_channel(root)
    return result, next(step for step in steps if step["phase"] == "end")


def test_the_card_is_cancelled_with_no_answers(tmp_path):
    result, end = _stop_while_open(tmp_path, "Compare the two groups")

    assert result["status"] == CANCELLED
    assert end["status"] == "cancelled"
    assert "answers" not in end["output"]
    assert end["output"]["reason"] == "turn_stopped"
    assert end["summary"] == "Not answered: the turn was stopped"
    assert "left to the agent" not in end["summary"]


def test_the_card_speaks_the_sessions_language(tmp_path):
    _result, end = _stop_while_open(tmp_path, "比较两组的差异")

    assert end["status"] == "cancelled"
    assert end["summary"] == "未回答：本轮已停止"
    assert "本轮已被停止" in end["output"]["error"]
