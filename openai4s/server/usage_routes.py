"""G-128: the personal Usage page.

``GET /usage?days=7|30&tz=<minutes east of UTC>`` sums the model calls the
Action Ledger already recorded (`GovernanceRepository.personal_usage`) by
day, by session and by model, with tokens split into new input, cached input
and output. No new metering. In team mode the read is limited to the
sessions the caller owns -- an admin's page is their own usage too; the
team-wide ledger stays under the admin's governance routes.
"""

from __future__ import annotations

import time
from typing import Any

from openai4s.server import contract
from openai4s.server.errors import GatewayError

_GET = contract.RouteSpec("usage.get", "GET", r"/usage", mutates=False)
ROUTES = contract.validate_routes((_GET,))

#: The ranges the page offers.
RANGES_DAYS = (7, 30)
_DAY_MS = 86_400_000


def _user_id(self: Any) -> str | None:
    owner = getattr(self, "_team_owner_user_id", None)
    return owner() if callable(owner) else None


def _int_param(q: dict, name: str, default: int) -> int:
    raw = (q.get(name) or [str(default)])[0]
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        raise GatewayError(400, f"{name} must be an integer", "bad_request") from None


def usage_payload(
    store: Any, *, days: int, tz_offset_minutes: int, user_id: str | None
) -> dict[str, Any]:
    """The page's data for the last ``days`` days, starting at local midnight."""

    now = int(time.time() * 1000)
    shift = tz_offset_minutes * 60_000
    local_midnight = (now + shift) // _DAY_MS * _DAY_MS - shift
    since = local_midnight - (days - 1) * _DAY_MS
    data = store.governance.personal_usage(
        since_ms=since,
        until_ms=now,
        user_id=user_id,
        tz_offset_minutes=tz_offset_minutes,
    )
    data["days_range"] = days
    data["scope"] = "own_sessions" if user_id else "all_sessions"
    return data


def handle(self: Any, method: str, sub: str, q: dict, *, store: Any) -> bool:
    """Answer ``GET /usage``, or report that this group does not own the path."""

    path = sub.split("?")[0]
    if not _GET.match(method, path):
        return False
    days = _int_param(q, "days", 7)
    if days not in RANGES_DAYS:
        raise GatewayError(400, "days must be 7 or 30", "bad_request")
    tz = _int_param(q, "tz", 0)
    if not -14 * 60 <= tz <= 14 * 60:
        raise GatewayError(400, "tz must be minutes east of UTC", "bad_request")
    self._json(
        usage_payload(store, days=days, tz_offset_minutes=tz, user_id=_user_id(self))
    )
    return True


__all__ = ["RANGES_DAYS", "ROUTES", "handle", "usage_payload"]
