"""Questions the agent asks the user before it acts (G-61).

The ``ask_user`` tool pauses its turn the way an approval does: the question
goes out on the conversation's UI channel (the one the permission broker
holds for approvals), the tool call blocks, and the answer posted from the
card resumes it. A question nobody can answer -- a headless or CLI run, an
Auto Mode run, a delegated child, a turn that was stopped, or one left
unanswered past the timeout -- resolves at once as "the agent decides", so
nothing waits forever.

Stdlib only; shared by the CLI and the Web daemon. Answers are kept by the
step card the dispatcher records for the call, not here: this broker only
holds the questions that are waiting.
"""

from __future__ import annotations

import copy
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

#: How long a question waits for an answer before the agent decides. The
#: approval backstop's length: a person who walked away does not strand the
#: turn.
DEFAULT_TIMEOUT = 900.0
#: H-80: how long before the timeout the open card is reminded about, once.
REMIND_BEFORE = 120.0
_POLL = 0.5

#: Answer statuses, per question and for the whole call.
ANSWERED = "answered"
AGENT_DECIDES = "agent_decides"


@dataclass
class _Waiting:
    root_frame_id: str
    payload: dict[str, Any]
    event: threading.Event = field(default_factory=threading.Event)
    answers: list[dict[str, Any]] | None = None


class QuestionBroker:
    """The questions waiting for an answer, by conversation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: dict[str, _Waiting] = {}

    def ask(
        self,
        root_frame_id: str,
        questions: list[dict[str, Any]],
        *,
        emit: Callable[[dict[str, Any]], Any],
        cancel_event: threading.Event | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        remind_before: float = REMIND_BEFORE,
        asked_by_app: bool = False,
    ) -> tuple[str, list[dict[str, Any]] | None]:
        """Publish ``questions`` and wait; ``(how it ended, answers or None)``.

        ``how it ended`` is ``answered``, ``cancelled`` or ``timed_out``. The
        waiting entry is removed on every exit, and a ``question_resolved``
        event tells every open tab the card is settled. H-80: once, when
        ``remind_before`` seconds are left (and the wait is longer than
        that), a ``question_reminder`` event says the agent will decide soon.
        R1-REV-8: ``asked_by_app`` marks a question the app itself asks (the
        contact e-mail); only daemon code passes it, never a tool's arguments.
        """
        question_id = "q-" + uuid.uuid4().hex[:12]
        payload = {
            "type": "question_request",
            "frame_id": root_frame_id,
            "question_id": question_id,
            "questions": copy.deepcopy(questions),
            "created_at": int(time.time() * 1000),
            **({"asked_by_app": True} if asked_by_app is True else {}),
        }
        waiting = _Waiting(root_frame_id, payload)
        with self._lock:
            self._waiting[question_id] = waiting
        outcome = "timed_out"
        try:
            try:
                emit(dict(payload))
            except Exception:  # noqa: BLE001 - a reconnect re-reads the payload
                pass
            deadline = time.monotonic() + max(0.0, float(timeout))
            remind = float(remind_before) > 0 and float(timeout) > float(remind_before)
            while not waiting.event.wait(_POLL):
                if cancel_event is not None and cancel_event.is_set():
                    outcome = "cancelled"
                    break
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                if remind and left <= float(remind_before):
                    remind = False
                    try:
                        emit(
                            {
                                "type": "question_reminder",
                                "frame_id": root_frame_id,
                                "question_id": question_id,
                                "seconds_left": int(left),
                            }
                        )
                    except Exception:  # noqa: BLE001 - a reminder is best effort
                        pass
            else:
                outcome = ANSWERED
            if waiting.answers is not None:
                outcome = ANSWERED
        finally:
            with self._lock:
                self._waiting.pop(question_id, None)
            try:
                emit(
                    {
                        "type": "question_resolved",
                        "frame_id": root_frame_id,
                        "question_id": question_id,
                        "outcome": outcome,
                    }
                )
            except Exception:  # noqa: BLE001
                pass
        return outcome, waiting.answers

    def answer(
        self, root_frame_id: str, question_id: str, answers: list[dict[str, Any]]
    ) -> bool:
        """Deliver answers to a waiting question; False when none is waiting."""
        with self._lock:
            waiting = self._waiting.get(question_id)
            if waiting is None or waiting.root_frame_id != root_frame_id:
                return False
            if waiting.answers is not None:
                return False
            waiting.answers = copy.deepcopy(answers)
        waiting.event.set()
        return True

    def waiting_questions(self, question_id: str) -> list[dict[str, Any]] | None:
        """The questions an id is waiting on (to validate an answer), else None."""
        with self._lock:
            waiting = self._waiting.get(question_id)
            return (
                copy.deepcopy(waiting.payload["questions"])
                if waiting is not None
                else None
            )

    def pending_events(self, root_frame_id: str) -> list[dict[str, Any]]:
        """The ``question_request`` events still waiting, for a reconnect."""
        with self._lock:
            return [
                copy.deepcopy(waiting.payload)
                for waiting in self._waiting.values()
                if waiting.root_frame_id == root_frame_id and waiting.answers is None
            ]

    def is_pending(self, root_frame_id: str) -> bool:
        with self._lock:
            return any(
                waiting.root_frame_id == root_frame_id
                for waiting in self._waiting.values()
            )


_BROKER = QuestionBroker()


def question_broker() -> QuestionBroker:
    """The process-wide broker (one daemon, many conversations)."""
    return _BROKER


__all__ = [
    "AGENT_DECIDES",
    "ANSWERED",
    "DEFAULT_TIMEOUT",
    "REMIND_BEFORE",
    "QuestionBroker",
    "question_broker",
]
