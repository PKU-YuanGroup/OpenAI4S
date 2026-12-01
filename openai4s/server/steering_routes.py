"""G-48: ``POST /frames/{id}/execution-queue/{execution_id}/steer``.

Marks one queued message "insert at next step": the running Web turn takes it
at its next model-call boundary without stopping (``steering.py``). Refusals
are ``409 no_running_turn``, ``steer_unavailable_plan``, ``queue_held``,
``steer_not_supported``, ``steer_branch_mismatch`` and ``404 not_queued``.
"""

from __future__ import annotations

from typing import Any

from openai4s.server import contract, steering
from openai4s.server.errors import GatewayError

_STEER = contract.RouteSpec(
    "execution_queue.steer",
    "POST",
    r"/frames/([^/]+)/execution-queue/([^/]+)/steer",
    mutates=True,
)

ROUTES = contract.validate_routes((_STEER,))


def handle(self: Any, method: str, sub: str, runner: Any, store: Any) -> bool:
    """Answer the steering route, or report that this group does not own it."""

    path = sub.split("?")[0]
    match = _STEER.match(method, path)
    if not match:
        return False
    frame_id, execution_id = match.group(1), match.group(2)
    frame = store.get_frame(frame_id)
    if frame is None:
        raise GatewayError(404, "session not found", "session_not_found")
    root = str(frame.get("root_frame_id") or frame_id)
    self._json(steering.request_steer(runner, root, execution_id))
    return True


__all__ = ["ROUTES", "handle"]
