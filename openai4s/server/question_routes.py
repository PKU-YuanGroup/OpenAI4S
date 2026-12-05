"""Answering and editing the agent's questions to the user (G-61).

* ``POST /frames/{id}/questions/{question_id}`` answers a question that a
  paused ``ask_user`` call is waiting on (``openai4s.questions``). The body is
  ``{"answers": [{"id", "choice"?, "text"?}, ...]}``: an option label, the
  user's own words, both, or neither (left to the agent); a question the body
  does not name is left to the agent too. ``404 question_not_waiting`` when
  nothing waits under that id for that session (answered, timed out, or the
  turn stopped); ``400 invalid_answers`` for an answer that does not fit its
  questions.
* ``PUT /frames/{id}/questions/{step_id}`` edits the answers stored on an
  answered question's step card, while the session's plan is still a draft:
  they reach the model when the plan is approved (the execution seed quotes
  the final answers) or revised. ``409 plan_not_draft`` once the plan has
  been approved (or when there is no draft); ``404 question_not_found`` for a
  step that is not a question of this session.
"""

from __future__ import annotations

import time
from typing import Any

from openai4s.host.questions import answers_note, validated_answers
from openai4s.questions import AGENT_DECIDES, ANSWERED, question_broker
from openai4s.server import contract
from openai4s.server.errors import GatewayError
from openai4s.tools.ask_user import answer_lines

_ANSWER = contract.RouteSpec(
    "questions.answer",
    "POST",
    r"/frames/([^/]+)/questions/([^/]+)",
    mutates=True,
)
_EDIT = contract.RouteSpec(
    "questions.edit",
    "PUT",
    r"/frames/([^/]+)/questions/([^/]+)",
    mutates=True,
)

ROUTES = contract.validate_routes((_ANSWER, _EDIT))


def _answers_body(self: Any) -> Any:
    body = self._body()
    if not isinstance(body, dict):
        raise GatewayError(400, "body must be a JSON object", "bad_request")
    return body.get("answers")


def _root(store: Any, frame_id: str) -> str:
    frame = store.get_frame(frame_id)
    if frame is None:
        raise GatewayError(404, "session not found", "session_not_found")
    return str(frame.get("root_frame_id") or frame_id)


def answer(store: Any, frame_id: str, question_id: str, raw: Any) -> dict[str, Any]:
    root = _root(store, frame_id)
    broker = question_broker()
    questions = broker.waiting_questions(question_id)
    if questions is None:
        raise GatewayError(
            404, "no question is waiting under that id", "question_not_waiting"
        )
    answers = validated_answers(questions, raw)
    if answers is None:
        raise GatewayError(
            400, "the answers do not fit the questions", "invalid_answers"
        )
    if not broker.answer(root, question_id, answers):
        raise GatewayError(
            404, "no question is waiting under that id", "question_not_waiting"
        )
    return {"ok": True, "question_id": question_id, "answers": answers}


def _question_step(store: Any, root: str, step_id: str) -> dict[str, Any]:
    for step in store.list_steps(root, limit=800):
        if step.get("step_id") == step_id and step.get("kind") == "question":
            return step
    raise GatewayError(404, "no such question in this session", "question_not_found")


def edit(store: Any, frame_id: str, step_id: str, raw: Any) -> dict[str, Any]:
    root = _root(store, frame_id)
    plan = store.get_plan_by_frame(root)
    if not plan or plan.get("status") != "draft":
        raise GatewayError(
            409,
            "answers can be changed only while the plan is a draft",
            "plan_not_draft",
        )
    step = _question_step(store, root, step_id)
    step_input = step.get("input") if isinstance(step.get("input"), dict) else {}
    questions = step_input.get("questions") if isinstance(step_input, dict) else None
    if not isinstance(questions, list) or not questions:
        raise GatewayError(
            404, "no such question in this session", "question_not_found"
        )
    answers = validated_answers(questions, raw)
    if answers is None:
        raise GatewayError(
            400, "the answers do not fit the questions", "invalid_answers"
        )
    # R1-REV-14: the answers' one-line note leads, and follows the edit.
    output = {
        "note": answers_note(answers),
        **{k: v for k, v in (step.get("output") or {}).items() if k != "note"},
    }
    status = (
        ANSWERED
        if any(answer["decided_by"] == "user" for answer in answers)
        else AGENT_DECIDES
    )
    output.update(
        {
            "status": status,
            "answers": answers,
            "edited_at": int(time.time() * 1000),
            "content": "The user answered:\n" + answer_lines(questions, answers),
        }
    )
    store.update_step(step_id, output=output)
    return {"ok": True, "step_id": step_id, "answers": answers}


def handle(self: Any, method: str, sub: str, store: Any) -> bool:
    """Answer a questions route, or report that this group does not own it."""

    path = sub.split("?")[0]
    if "/questions/" not in path:
        return False
    match = _ANSWER.match(method, path)
    if match:
        self._json(answer(store, match.group(1), match.group(2), _answers_body(self)))
        return True
    match = _EDIT.match(method, path)
    if match:
        self._json(edit(store, match.group(1), match.group(2), _answers_body(self)))
        return True
    return False


__all__ = ["ROUTES", "answer", "edit", "handle"]
