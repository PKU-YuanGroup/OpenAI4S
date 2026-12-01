"""G-47: ``POST /frames/{id}/side-question``.

Body ``{"question": str}`` -> ``{ok, frame_id, question, answer, model,
usage}``. One metered model call from the session's current context, written
nowhere (``side_question.py``). ``400 bad_request`` without a question,
``413 message_too_large`` over 4,000 characters, ``409 no_model`` when the
session has no usable model, ``409 side_question_busy`` while another side
question in the session is being answered.
"""

from __future__ import annotations

from typing import Any, Callable

from openai4s.server import contract, side_question
from openai4s.server.errors import GatewayError

_ASK = contract.RouteSpec(
    "side_question.ask",
    "POST",
    r"/frames/([^/]+)/side-question",
    # It spends the session's quota, so it is never a probe's free read.
    mutates=True,
)

ROUTES = contract.validate_routes((_ASK,))


def handle(
    self: Any,
    method: str,
    sub: str,
    runner: Any,
    store: Any,
    chat_fn: Callable[..., Any],
) -> bool:
    """Answer the side-question route, or report that this group does not own it."""

    match = _ASK.match(method, sub.split("?")[0])
    if not match:
        return False
    frame = store.get_frame(match.group(1))
    if frame is None:
        raise GatewayError(404, "session not found", "session_not_found")
    root = str(frame.get("root_frame_id") or match.group(1))
    self._json(
        side_question.ask(
            runner,
            root,
            str(frame.get("project_id") or "default"),
            self._body(),
            chat_fn=chat_fn,
        )
    )
    return True


__all__ = ["ROUTES", "handle"]
