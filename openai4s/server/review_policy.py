"""When an automatic review runs, of what, and how many rounds a turn gets.

* H-14: a turn that ran no Cell, called no tool and changed no file is not
  reviewed. A formula answer and a plan-only reply each paid about a minute of
  review while the composer still showed the turn running.
* H-48: the reviewer's "user request" is what a person typed. A follow-up turn,
  a plan-execution turn or a workbench Continue starts from text the harness
  composed; the review then reads the last message a person wrote instead.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from openai4s.server import message_origin


def turn_did_work(evidence: Any, cells_added: int, artifacts_changed: bool) -> bool:
    """H-14: whether the turn ran a Cell, called a tool or changed a file.

    ``evidence`` is the run's execution ledger (``execution_evidence``); a
    turn without one (an embedder's own loop) is assumed to have worked, so
    only a ledger that says "nothing ran" skips the review.
    """

    if cells_added > 0 or artifacts_changed:
        return True
    if not isinstance(evidence, Mapping):
        return True
    for key in ("cells", "tool_calls"):
        value = evidence.get(key)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return True
    return False


def person_request(
    current_text: str,
    current_origin: str | None,
    earlier_newest_first: Iterable[Mapping[str, Any]] = (),
) -> str:
    """H-48: the request a review checks the answer against.

    The turn's own text when a person typed it (without a plan-mode wrapper);
    otherwise the last earlier message a person typed, or ``""``.
    """

    metadata = {message_origin.ORIGIN_KEY: current_origin} if current_origin else {}
    own = message_origin.person_text(
        {"role": "user", "content": current_text, "metadata": metadata}
    )
    if own.strip():
        return own
    for row in earlier_newest_first:
        text = message_origin.person_text(row)
        if text.strip():
            return text
    return ""


__all__ = ["person_request", "turn_did_work"]
