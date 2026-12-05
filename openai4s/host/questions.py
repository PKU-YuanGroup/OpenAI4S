"""The ``ask_user`` host service: who may be asked, and how the answer reads.

The dispatcher calls :meth:`QuestionService.ask` for the native ``ask_user``
tool (G-61). A person is asked only when one can answer right now: a root
conversation with a UI channel attached and no Auto Mode run owning it, from
a native tool call (never from inside a cell, where a blocked RPC would hold
the kernel). Everything else -- the CLI, a headless or unattended run, a
delegated child -- answers at once with "the agent decides". The turn is
paused only while the broker waits.
"""

from __future__ import annotations

from typing import Any, Callable

from openai4s.questions import (
    AGENT_DECIDES,
    ANSWERED,
    DEFAULT_TIMEOUT,
    QuestionBroker,
    question_broker,
)
from openai4s.tools.ask_user import answer_lines, normalize_questions

#: ``(root_frame_id, emit, cancel_event)`` when a person can answer this
#: call's conversation right now, else None.
ChannelLookup = Callable[[], tuple[str, Callable[[dict], Any], Any] | None]


def validated_answers(
    questions: list[dict[str, Any]], raw: Any
) -> list[dict[str, Any]] | None:
    """The answers a card posted, checked against its questions; None if malformed.

    Each answer names a question id and either one of its option labels, a
    free text, both, or neither (left to the agent). Unknown ids, a choice
    that is not an option, or text longer than 2000 characters refuse the
    whole post.
    """
    if not isinstance(raw, list):
        return None
    known = {str(question["id"]): question for question in questions}
    answers: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            return None
        question_id = str(item.get("id") or "")
        question = known.get(question_id)
        if question is None or question_id in seen:
            return None
        seen.add(question_id)
        choice = item.get("choice")
        text = item.get("text")
        if choice is not None and not isinstance(choice, str):
            return None
        if text is not None and (not isinstance(text, str) or len(text) > 2000):
            return None
        labels = {str(option["label"]) for option in question["options"]}
        if choice and choice not in labels:
            return None
        decided = bool(choice) or bool((text or "").strip())
        answers.append(
            {
                "id": question_id,
                "question": question["question"],
                "choice": choice or None,
                "text": (text or "").strip() or None,
                "decided_by": "user" if decided else "agent",
            }
        )
    for question_id, question in known.items():
        if question_id not in seen:
            answers.append(
                {
                    "id": question_id,
                    "question": question["question"],
                    "choice": None,
                    "text": None,
                    "decided_by": "agent",
                }
            )
    return answers


#: H-80: the frame status a turn holds while a person is asked. The schema
#: and `host/data.py` already named it; nothing wrote it, so the session read
#: `processing` -- "running" -- for the whole wait.
AWAITING_USER_RESPONSE = "awaiting_user_response"


def mark_frame_waiting(store: Any, root_frame_id: str, waiting: bool) -> None:
    """Move a root frame between ``processing`` and the waiting status.

    Only that pair: a frame in any other status (a terminal one written by a
    stop, a status set elsewhere) is left alone, so the wait never revives a
    finished turn or hides how one ended.
    """
    try:
        current = (store.get_frame(root_frame_id) or {}).get("status")
        if waiting and current == "processing":
            store.update_frame(root_frame_id, status=AWAITING_USER_RESPONSE)
        elif not waiting and current == AWAITING_USER_RESPONSE:
            store.update_frame(root_frame_id, status="processing")
    except Exception:  # noqa: BLE001 - a status projection never fails the call
        pass


#: R1-REV-6: what a question card says when the daemon died while it waited.
RESTART_TEXT = {
    "en": "The app restarted before this question was answered; the turn ended without an answer.",
    "zh": "应用在这个问题得到回答之前重启了；本轮没有得到回答就结束了。",
}
RESTART_SUMMARY = {"en": "Not answered: the app restarted", "zh": "未回答：应用已重启"}


def settle_after_restart(store: Any, step: dict[str, Any], language: str) -> bool:
    """R1-REV-6: close a question card a dead daemon left open; True if it did.

    The broker that held it lived in that process, so no answer can reach it.
    """
    if step.get("status") != "running":
        return False
    lang = "zh" if language == "zh" else "en"
    store.update_step(
        str(step["step_id"]),
        status="cancelled",
        output={"error": RESTART_TEXT[lang], "reason": "daemon_restart"},
        summary=RESTART_SUMMARY[lang],
    )
    return True


#: R1-RUN-7: the call's status when the user's Stop ended the wait. The
#: broker already names that outcome; it was stored as ``agent_decides`` and
#: the card said "Left to the agent", which no one decided.
CANCELLED = "cancelled"
STOP_TEXT = {
    "en": "The turn was stopped before this question was answered.",
    "zh": "这个问题得到回答之前，本轮已被停止。",
}
STOP_SUMMARY = {"en": "Not answered: the turn was stopped", "zh": "未回答：本轮已停止"}


def stopped_step_end(store: Any, root_frame_id: str) -> tuple[dict, str, str]:
    """R1-RUN-7: ``(output, summary, step status)`` of a question Stop ended.

    The card R1-REV-6 leaves for a restart, with Stop's words: ``cancelled``,
    no answers (the card would word each as "Left to the agent"), the
    reason, in the session's language.
    """
    from openai4s.host.contact_ask import session_language

    lang = "zh" if session_language(store, root_frame_id) == "zh" else "en"
    output = {"error": STOP_TEXT[lang], "reason": "turn_stopped", "status": CANCELLED}
    return output, STOP_SUMMARY[lang], "cancelled"


def agent_decides(questions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": question["id"],
            "question": question["question"],
            "choice": None,
            "text": None,
            "decided_by": "agent",
        }
        for question in questions
    ]


class QuestionService:
    """One dispatcher's ``ask_user``: ask a person if one can answer, else decide."""

    def __init__(
        self,
        *,
        channel: ChannelLookup,
        delegated: Callable[[], bool],
        in_cell: Callable[[], bool],
        broker: QuestionBroker | None = None,
        timeout: float = DEFAULT_TIMEOUT,
        mark_waiting: Callable[[str, bool], None] | None = None,
    ) -> None:
        self._channel = channel
        self._delegated = delegated
        self._in_cell = in_cell
        self._broker = broker or question_broker()
        self._timeout = timeout
        self._mark_waiting = mark_waiting

    def ask(self, spec: dict[str, Any]) -> dict[str, Any]:
        if self._in_cell():
            return {
                "error": "ask_user is a native tool call; it cannot be called "
                "from inside a cell"
            }
        questions = normalize_questions(spec)
        if not questions or any(len(q["options"]) < 2 for q in questions):
            return {"error": "ask_user needs 1-4 questions with 2-4 options each"}
        channel = None
        reason = "no one is attending this run"
        if self._delegated():
            reason = "a sub-agent does not ask the user"
        else:
            channel = self._channel()
        if channel is None:
            return self._result(
                questions, agent_decides(questions), AGENT_DECIDES, reason
            )
        root, emit, cancel_event = channel
        # H-80: the session waits on a person, not on work, while the card
        # is open; `mark_frame_waiting` writes that and restores it.
        if self._mark_waiting is not None:
            self._mark_waiting(root, True)
        try:
            outcome, raw = self._broker.ask(
                root,
                questions,
                emit=emit,
                cancel_event=cancel_event,
                timeout=self._timeout,
                # R1-REV-8: the model asked this; no argument of its call says otherwise.
                asked_by_app=False,
            )
        finally:
            if self._mark_waiting is not None:
                self._mark_waiting(root, False)
        if outcome == ANSWERED and raw is not None:
            answers = validated_answers(questions, raw) or agent_decides(questions)
            status = (
                ANSWERED
                if any(answer["decided_by"] == "user" for answer in answers)
                else AGENT_DECIDES
            )
            return self._result(questions, answers, status, None)
        if outcome == CANCELLED:
            return self._result(questions, [], CANCELLED, "the turn was stopped")
        why = "no answer came"
        return self._result(questions, agent_decides(questions), AGENT_DECIDES, why)

    @staticmethod
    def _result(
        questions: list[dict[str, Any]],
        answers: list[dict[str, Any]],
        status: str,
        reason: str | None,
    ) -> dict[str, Any]:
        if status == CANCELLED:
            content = (
                f"No answer from the user ({reason}); these questions are still "
                "unanswered:\n"
                + "\n".join(f"- {question['question']}" for question in questions)
            )
        else:
            head = (
                "The user answered:"
                if status == ANSWERED
                else f"No answer from the user ({reason}); decide yourself:"
            )
            content = head + "\n" + answer_lines(questions, answers)
        return {
            "status": status,
            **({"reason": reason} if reason else {}),
            "questions": questions,
            "answers": answers,
            "content": content,
        }


def answers_note(answers: list[dict[str, Any]]) -> str:
    """R1-REV-14: every answer in one line, for a bounded reader of the card.

    Each stored answer repeats its question (up to 500 characters), so the
    Reviewer's 1,600-character copy of the output lost the later answers.
    """
    said: list[str] = []
    for answer in answers:
        label = str(answer.get("id") or "?")
        if answer.get("decided_by") != "user":
            said.append(f"{label}: left to the agent")
            continue
        choice = str(answer.get("choice") or "")
        text = str(answer.get("text") or "").strip()[:120]
        both = f"{choice} ({text})" if choice and text else choice or text
        said.append(f"{label}: {both}")
    return "; ".join(said)


def question_step_end(result: dict[str, Any]) -> tuple[dict, str, list[dict]]:
    """``(output, summary, summary parts)`` for an ``ask_user`` step card.

    The card keeps the questions' answers (and why the agent decided, if it
    did); the model-facing ``content`` stays on the tool result.
    """
    answers = [dict(answer) for answer in result.get("answers") or []]
    status = str(result.get("status") or AGENT_DECIDES)
    output: dict[str, Any] = {
        "note": answers_note(answers),
        "status": status,
        "answers": answers,
    }
    if result.get("reason"):
        output["reason"] = str(result["reason"])
    chosen = sum(1 for answer in answers if answer.get("decided_by") == "user")
    if status == ANSWERED:
        summary = f"{chosen} of {len(answers)} answered"
        part: dict[str, Any] = {"key": "answered", "n": chosen, "total": len(answers)}
    else:
        summary = "left to the agent"
        part = {"key": "agentDecides"}
    return output, summary, [part]


__all__ = [
    "AWAITING_USER_RESPONSE",
    "QuestionService",
    "agent_decides",
    "answers_note",
    "mark_frame_waiting",
    "question_step_end",
    "settle_after_restart",
    "stopped_step_end",
    "validated_answers",
]
