"""`POST /frames/{id}/seen` — the caller has this session open (H-88/H-89).

What takes an ended session's card off the home board: the workbench writes
it when a session is opened, when it is left and when the page is hidden. It
writes only the caller's own mark (``store.session_seen``; the team user id,
or ``""`` without team mode) on the session root. No turn, kernel or provider
is touched, so the contract prober's blind POST is inert.

A frame-addressed route, dispatched after the gateway's frame scope guard:
in team mode a session the caller may not see is 404, and marking one they
may read but not control is refused like any other session mutation.
"""

from __future__ import annotations

from typing import Any

from . import contract
from .attention_routes import viewer_user_id
from .errors import GatewayError

_SEEN = contract.RouteSpec(
    "session.seen", "POST", r"/frames/([^/]+)/seen", mutates=True
)

ROUTES = contract.validate_routes((_SEEN,))


def handle(self: Any, method: str, sub: str, q: dict, runner: Any) -> bool:
    """Answer the seen route, or report that this group does not own it."""
    seen = _SEEN.match(method, sub.split("?")[0])
    if not seen:
        return False
    store = runner.store
    frame = store.get_frame(seen.group(1))
    if frame is None:
        raise GatewayError(404, "session not found", "session_not_found")
    root = str(frame.get("root_frame_id") or seen.group(1))
    seen_at = store.session_seen.mark_seen(root, viewer_user_id(self) or "")
    self._json({"frame_id": root, "seen_at": seen_at})
    return True
