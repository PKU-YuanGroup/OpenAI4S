"""H-79: ``POST /frames/{id}/continuation``.

Body ``{"message": str}`` -> ``{ok, frame_id, project_id, from_frame_id,
artifacts, sent, job_id?}``: a new session in the same project, started from
a summary of this one (``continuation.py``) with the message as its first
turn. ``400 bad_request`` without a message (nothing is spent or created),
``413 message_too_large``, ``404 session_not_found``, ``409 no_model`` when
the session has no usable model, ``409 continuation_busy`` while this session
is already being continued, ``502 continuation_failed`` when the summary call
fails (no session is created). ``sent: false`` with ``error`` / ``code`` means
the new session was created but its first message was refused.
"""

from __future__ import annotations

from typing import Any, Callable

from openai4s.server import continuation, contract
from openai4s.server.errors import GatewayError

_START = contract.RouteSpec(
    "continuation.start",
    "POST",
    r"/frames/([^/]+)/continuation",
    # It spends the session's quota and creates a session; a probe's blind
    # POST (no message) is refused before either.
    mutates=True,
)

ROUTES = contract.validate_routes((_START,))


def handle(
    self: Any,
    method: str,
    sub: str,
    runner: Any,
    store: Any,
    chat_fn: Callable[..., Any],
) -> bool:
    """Answer the continuation route, or report that this group does not own it."""

    match = _START.match(method, sub.split("?")[0])
    if not match:
        return False
    frame = store.get_frame(match.group(1))
    if frame is None:
        raise GatewayError(404, "session not found", "session_not_found")
    root = str(frame.get("root_frame_id") or match.group(1))
    origin = store.get_frame(root) or frame
    self._json(
        continuation.start(
            runner,
            {**origin, "frame_id": root},
            self._body(),
            chat_fn=chat_fn,
            owner_user_id=self._team_owner_user_id(),
        )
    )
    return True


__all__ = ["ROUTES", "handle"]
