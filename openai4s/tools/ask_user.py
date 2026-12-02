"""Ask the user structured questions before acting (G-61).

The agent drafted a plan by choosing a design (rho = -0.2, blocks of 5)
the user might have chosen differently, when the choice decided the
conclusion. ``ask_user`` puts up to four questions to the user, each with
two to four options (a label, an optional description, pros and cons, at
most one marked recommended); a free-text answer and "let the agent decide"
are always available. The turn pauses like an approval and resumes with the
answers; a run nobody can answer gets "the agent decides" at once.
"""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.contexts import ControlToolContext

MAX_QUESTIONS = 4
MIN_OPTIONS = 2
MAX_OPTIONS = 4

_OPTION = {
    "type": "object",
    "properties": {
        "label": {"type": "string", "minLength": 1, "maxLength": 80},
        "description": {"type": "string", "maxLength": 300},
        "pros": {"type": "string", "maxLength": 200},
        "cons": {"type": "string", "maxLength": 200},
        "recommended": {"type": "boolean"},
    },
    "required": ["label"],
    "additionalProperties": False,
}

_QUESTION = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1, "maxLength": 40},
        "header": {
            "type": "string",
            "maxLength": 40,
            "description": "A two-to-four-word label for the question.",
        },
        "question": {"type": "string", "minLength": 1, "maxLength": 500},
        "options": {
            "type": "array",
            "minItems": MIN_OPTIONS,
            "maxItems": MAX_OPTIONS,
            "items": _OPTION,
        },
    },
    "required": ["question", "options"],
    "additionalProperties": False,
}


def normalize_questions(spec: Any) -> list[dict[str, Any]]:
    """The questions of one call, with ids, trimmed text and booleans."""
    raw = spec.get("questions") if isinstance(spec, dict) else None
    questions: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw if isinstance(raw, list) else []):
        if not isinstance(item, dict):
            continue
        question_id = str(item.get("id") or f"q{index + 1}").strip()[:40]
        if not question_id or question_id in seen:
            question_id = f"q{index + 1}"
        seen.add(question_id)
        options = []
        for option in item.get("options") or []:
            if (
                not isinstance(option, dict)
                or not str(option.get("label") or "").strip()
            ):
                continue
            options.append(
                {
                    "label": str(option["label"]).strip()[:80],
                    **{
                        key: str(option[key]).strip()
                        for key in ("description", "pros", "cons")
                        if isinstance(option.get(key), str) and option[key].strip()
                    },
                    "recommended": option.get("recommended") is True,
                }
            )
        questions.append(
            {
                "id": question_id,
                "header": str(item.get("header") or "").strip()[:40],
                "question": str(item.get("question") or "").strip()[:500],
                "options": options[:MAX_OPTIONS],
            }
        )
    return questions[:MAX_QUESTIONS]


def answer_lines(questions: list[dict[str, Any]], answers: list[dict[str, Any]]) -> str:
    """The answers as the model reads them: one line per question."""
    by_id = {str(answer.get("id")): answer for answer in answers or []}
    lines = []
    for question in questions:
        answer = by_id.get(str(question["id"])) or {}
        text = str(answer.get("text") or "").strip()
        choice = str(answer.get("choice") or "").strip()
        if answer.get("decided_by") == "user" and (choice or text):
            said = choice + (
                f" ({text})" if choice and text else text if not choice else ""
            )
            lines.append(f"- {question['question']} -> the user chose: {said}")
        else:
            recommended = next(
                (o["label"] for o in question["options"] if o.get("recommended")), None
            )
            hint = (
                f" (your recommended option was {recommended!r})" if recommended else ""
            )
            lines.append(
                f"- {question['question']} -> the user left this to you{hint}: "
                "choose the most defensible option and say which you chose and why"
            )
    return "\n".join(lines)


class AskUserTool(Tool):
    """Put up to four structured questions to the user and wait for answers."""

    name = "ask_user"
    host_method = "ask_user"
    description = (
        "Ask the user up to 4 questions before acting, each with 2-4 options "
        "(label, optional description, pros, cons; mark at most one "
        "recommended). The user can also answer in their own words or let you "
        "decide. Use it when a design choice would change the conclusion "
        "and the request does not settle it, and when you are blocked by a "
        "constraint (a missing library for a requested export, a blocked host "
        "or download) and several workable routes remain: offer the routes as "
        "options instead of ending your turn with a prose question. Otherwise "
        "decide and say so. In plan mode it is the one tool you may call."
    )
    parameters = {
        "properties": {
            "questions": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_QUESTIONS,
                "items": _QUESTION,
            },
        },
        "required": ["questions"],
    }
    read_only = False
    requires_approval = False
    side_effect_class = "runtime_mutation"
    resource_key_prefix = "workflow"
    resource_target_default = "questions"

    def validation_error(self, arguments: Any) -> str | None:
        detail = super().validation_error(arguments)
        if detail is not None or not isinstance(arguments, dict):
            return detail
        for item in arguments.get("questions") or []:
            options = item.get("options") if isinstance(item, dict) else None
            recommended = [
                option
                for option in options or []
                if isinstance(option, dict) and option.get("recommended") is True
            ]
            if len(recommended) > 1:
                return (
                    "invalid arguments: at most one option per question is recommended"
                )
        return None

    def execute(self, runtime: ControlToolContext, arguments: dict) -> Any:
        return runtime.invoke(self.host_method, {"questions": arguments["questions"]})

    def render_observation(self, result: Any) -> str | None:
        if isinstance(result, dict) and isinstance(result.get("content"), str):
            return str(result["content"])
        return None


__all__ = [
    "AskUserTool",
    "MAX_OPTIONS",
    "MAX_QUESTIONS",
    "MIN_OPTIONS",
    "answer_lines",
    "normalize_questions",
]
