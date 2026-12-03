"""Pinned sessions (G-37): a person's sessions kept at the top of the sidebar.

* ``GET    /session-pins``             -- the caller's pinned sessions, newest pin first
* ``PUT    /session-pins/<frame_id>``  -- pin a session
* ``DELETE /session-pins/<frame_id>``  -- unpin it

Pins are a per-person preference, stored in the settings key-value table
(no migration): ``session_pins`` for the single-user daemon,
``session_pins:user:<user_id>`` per member in team mode. A pin names a root
session the caller may see (``team_policy.may_use_session``); anything else
is ``404 frame_not_found``, and a sub-frame is ``400 not_a_session_root``.
The GET lists each pinned session the caller can still see with the fields
the sidebar row needs, across projects, and leaves out a deleted or hidden
one without failing. At most ``MAX_PINS`` are kept; pinning one more drops
the oldest pin.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from openai4s.server import contract, team_policy
from openai4s.server.errors import GatewayError
from openai4s.server.session_recovery import interruption_reason

_LIST = contract.RouteSpec("session_pins.list", "GET", r"/session-pins", mutates=False)
_PIN = contract.RouteSpec(
    "session_pins.pin", "PUT", r"/session-pins/([^/]+)", mutates=True
)
_UNPIN = contract.RouteSpec(
    "session_pins.unpin", "DELETE", r"/session-pins/([^/]+)", mutates=True
)

ROUTES = contract.validate_routes((_LIST, _PIN, _UNPIN))

MAX_PINS = 50
_KEY = "session_pins"


def pins_key(identity: Any) -> str:
    """The settings key of this caller's pins."""
    user_id = getattr(identity, "user_id", None) if identity is not None else None
    return f"{_KEY}:user:{user_id}" if user_id else _KEY


def read_pins(store: Any, identity: Any) -> list[str]:
    """The pinned frame ids, newest pin first; an unreadable value is no pins."""
    try:
        raw = store.get_setting(pins_key(identity))
        value = json.loads(raw) if raw else []
    except (TypeError, ValueError):
        return []
    if not isinstance(value, list):
        return []
    out: list[str] = []
    for item in value:
        if isinstance(item, str) and item and item not in out:
            out.append(item)
    return out[:MAX_PINS]


def _write(store: Any, identity: Any, ids: list[str]) -> None:
    store.set_setting(pins_key(identity), json.dumps(ids[:MAX_PINS]))


def _iso(ms: Any) -> str | None:
    try:
        stamp = datetime.fromtimestamp(float(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None
    return stamp.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _is_root(frame: dict) -> bool:
    fid = frame.get("frame_id")
    return not frame.get("parent_id") and (frame.get("root_frame_id") or fid) == fid


def _row(frame: dict, store: Any) -> dict[str, Any]:
    row = {
        "id": frame["frame_id"],
        "project_id": frame.get("project_id"),
        "name": frame.get("name"),
        "task_summary": frame.get("task_summary"),
        "status": frame.get("status"),
        "updated_at": _iso(frame.get("updated_at")),
    }
    if row["status"] == "failed":
        # R3-RUN-2: a pinned session of another project is drawn from this
        # row; it says "Interrupted" where its `GET /frames` row does (R2-21).
        reason = interruption_reason(store, frame["frame_id"])
        if reason:
            row["status_reason"] = reason
    return row


def pinned_rows(store: Any, identity: Any) -> list[dict[str, Any]]:
    """The caller's pinned sessions it may still see, newest pin first."""
    rows: list[dict[str, Any]] = []
    for fid in read_pins(store, identity):
        frame = store.get_frame(fid)
        if not frame or not _is_root(frame):
            continue
        if not team_policy.may_use_session(store, identity, fid):
            continue
        rows.append(_row(frame, store))
    return rows


def _visible_root(store: Any, identity: Any, fid: str) -> None:
    frame = store.get_frame(fid)
    if not frame or not team_policy.may_use_session(store, identity, fid):
        raise GatewayError(404, "no such session", "frame_not_found")
    if not _is_root(frame):
        raise GatewayError(
            400, "only a session can be pinned, not a sub-frame", "not_a_session_root"
        )


def set_pinned(store: Any, identity: Any, fid: str, pinned: bool) -> None:
    ids = [x for x in read_pins(store, identity) if x != fid]
    if pinned:
        _visible_root(store, identity, fid)
        ids.insert(0, fid)
    _write(store, identity, ids)


def handle(self: Any, method: str, sub: str, store: Any) -> bool:
    """Answer a session-pin route, or report that this group does not own it."""
    path = sub.split("?")[0]
    if path != "/session-pins" and not path.startswith("/session-pins/"):
        return False
    identity = getattr(self, "_team_identity", None)
    if _LIST.match(method, path):
        self._json({"pinned": pinned_rows(store, identity), "max": MAX_PINS})
        return True
    for spec, pinned in ((_PIN, True), (_UNPIN, False)):
        match = spec.match(method, path)
        if match:
            set_pinned(store, identity, match.group(1), pinned)
            self._json({"pinned": pinned_rows(store, identity), "max": MAX_PINS})
            return True
    return False


__all__ = ["MAX_PINS", "ROUTES", "handle", "pinned_rows", "pins_key", "read_pins"]
