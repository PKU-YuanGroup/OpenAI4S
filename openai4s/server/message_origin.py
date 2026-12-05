"""Did a person type this message? (H-48)

Several turns start from text the harness composed and stored as a
``role="user"`` row: the execution prompt sent once a plan is approved, the
resume prompt, the plan-revision seed, the review follow-up, and the
workbench's own Continue / Retry / "continue after restart" / "approved"
prompts. Read back, they looked exactly like something the person typed.
Memory capture therefore saved "the user requires that the final summary never
link raw files over ~1MB" -- a rule from the plan-execution prompt that nobody
said -- and a title could be summarised from one.

Each such row now carries ``metadata["origin"]`` naming its kind, and this
module is the one place that answers the question: memory extraction, titles
and the reviewer's "user request" all ask it.

How a row gets its marker
-------------------------
* The server's own seeds (plan execution, resume, revision) pass their kind to
  ``SessionRunner.run_message(origin=...)``.
* A review follow-up is known from the G-103 follow-up registry.
* The workbench's prompts arrive as an ordinary ``POST /message``; they are
  recognised by their exact opening (``composed_kind``), the same strings the
  frontend sends (``tests/test_h48_harness_message_origin.py`` pins the two
  together, so a reworded prompt fails a test instead of silently becoming
  "the person's words" again).

Rows written before the marker have none. The G-103 ``review_followup`` label
and the same exact openings identify them on read. That fallback matches only
openings this code base composes; a person who types one of them word for word
is read as the harness, which costs a memory, never a fabricated one.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping

#: The ``messages.metadata`` key that names a harness-composed row's kind.
ORIGIN_KEY = "origin"

REVIEW_FOLLOWUP = "review_followup"
PLAN_EXECUTION = "plan_execution"
PLAN_RESUME = "plan_resume"
PLAN_REVISION = "plan_revision"
CONTINUE_AFTER_STOP = "continue_after_stop"
CONTINUE_AFTER_RESTART = "continue_after_restart"
PLAN_APPROVED = "plan_approved"

#: Composed entirely by the harness: not one word in them is the person's.
HARNESS_KINDS = frozenset(
    {
        REVIEW_FOLLOWUP,
        PLAN_EXECUTION,
        PLAN_RESUME,
        CONTINUE_AFTER_STOP,
        CONTINUE_AFTER_RESTART,
        PLAN_APPROVED,
    }
)

#: Harness prompts that carry no request at all: a review follow-up and the
#: workbench's "continue" prompts say what to do next, not what the work is
#: about, so nothing in them can name a skill the turn needs (H-67).
NO_REQUEST_KINDS = frozenset(
    {REVIEW_FOLLOWUP, CONTINUE_AFTER_STOP, CONTINUE_AFTER_RESTART}
)

#: A harness wrapper around the person's own words: the plan-revision seed
#: ends with the change requests they typed (``plan_mode_request_text`` cuts
#: there).
WRAPPED_KINDS = frozenset({PLAN_REVISION})

KINDS = HARNESS_KINDS | WRAPPED_KINDS

#: The exact openings of the prompts this code base composes. The plan seeds
#: are `server/plans.py`'s; the rest are the workbench's
#: (`features/messages/failure.ts` Continue/Retry, `perm.continuePrompt`,
#: `plan.legacy.approvedPrompt`).
_OPENINGS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        PLAN_EXECUTION,
        re.compile(
            r'Plan "[^\n]*" is approved; start executing it automatically now\.'
        ),
    ),
    (PLAN_EXECUTION, re.compile(r"已批准计划「[^\n]*」，现在开始自动执行。")),
    (
        PLAN_RESUME,
        re.compile(
            r'Continue executing plan "[^\n]*" \(the previous run was interrupted\)\.'
        ),
    ),
    (PLAN_RESUME, re.compile(r"继续执行计划「[^\n]*」（上一次执行被中断）。")),
    (
        CONTINUE_AFTER_STOP,
        re.compile(
            r"Continue from the completed work\. Follow the stopped-turn "
            r"recovery guidance"
        ),
    ),
    (CONTINUE_AFTER_STOP, re.compile(r"请基于已完成的工作继续，遵循中断恢复提示")),
    (
        CONTINUE_AFTER_RESTART,
        re.compile(
            r"Continue\. The operation I just approved was interrupted before "
            r"the daemon restarted\."
        ),
    ),
    (
        CONTINUE_AFTER_RESTART,
        re.compile(r"继续。刚才批准的是守护进程重启前被中断的操作"),
    ),
    (
        PLAN_APPROVED,
        re.compile(r"Approved\. Please strictly follow the plan above"),
    ),
    (PLAN_APPROVED, re.compile(r"已批准。请严格按上面的计划执行")),
)


def known_kind(value: Any) -> str | None:
    """``value`` when it names a harness kind, else ``None``."""

    return value if isinstance(value, str) and value in KINDS else None


def composed_kind(text: Any) -> str | None:
    """The kind of a prompt this code base composes, by its exact opening."""

    value = str(text or "").lstrip()
    for kind, opening in _OPENINGS:
        if opening.match(value):
            return kind
    return None


def metadata_of(row: Mapping[str, Any]) -> dict:
    """A message row's metadata as a dict, whether stored as JSON or not."""

    raw = row.get("metadata")
    if isinstance(raw, Mapping):
        return dict(raw)
    if isinstance(raw, (str, bytes)) and raw:
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def origin_of(row: Mapping[str, Any]) -> str | None:
    """The harness kind a message row records, or ``None`` for a person's."""

    meta = metadata_of(row)
    kind = known_kind(meta.get(ORIGIN_KEY))
    if kind:
        return kind
    if meta.get(REVIEW_FOLLOWUP):  # the G-103 label predates the marker
        return REVIEW_FOLLOWUP
    return composed_kind(row.get("content"))


def _is_user(row: Mapping[str, Any]) -> bool:
    return str(row.get("role") or "user") == "user"


def is_harness_message(row: Mapping[str, Any]) -> bool:
    """True for a user-role row the harness composed, with no person's words."""

    return _is_user(row) and origin_of(row) in HARNESS_KINDS


def person_text(row: Mapping[str, Any]) -> str:
    """The words a person typed in this row; ``""`` when they typed none.

    A plan-mode request and a plan-revision seed wrap the person's words in
    harness instructions; only the words are returned.
    """

    if not _is_user(row) or is_harness_message(row):
        return ""
    from openai4s.server.plans import plan_mode_request_text

    return plan_mode_request_text(str(row.get("content") or ""))


def person_messages(rows: Iterable[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    """The user-role rows a person typed, in their original order."""

    return [row for row in rows if _is_user(row) and not is_harness_message(row)]


__all__ = [
    "CONTINUE_AFTER_RESTART",
    "CONTINUE_AFTER_STOP",
    "HARNESS_KINDS",
    "KINDS",
    "ORIGIN_KEY",
    "PLAN_APPROVED",
    "PLAN_EXECUTION",
    "PLAN_RESUME",
    "PLAN_REVISION",
    "REVIEW_FOLLOWUP",
    "WRAPPED_KINDS",
    "composed_kind",
    "is_harness_message",
    "known_kind",
    "metadata_of",
    "origin_of",
    "person_messages",
    "person_text",
]
