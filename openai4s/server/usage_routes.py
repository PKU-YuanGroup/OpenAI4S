"""G-128: the personal Usage page.

``GET /usage?days=7|30&tz=<minutes east of UTC>`` sums the model calls the
Action Ledger already recorded (`GovernanceRepository.personal_usage`) by
day, by session and by model, with tokens split into new input, cached input
and output. No new metering. In team mode the read is limited to the
sessions the caller owns -- an admin's page is their own usage too; the
team-wide ledger stays under the admin's governance routes.

G-129: ``GET/PUT /usage/prices`` hold the prices the user entered per model
(`openai4s/usage_prices.py`); with any set, every bucket of ``GET /usage``
carries an estimated ``cost`` and ``unpriced_calls``. Changing them is an
instance setting (an admin's in team mode).
"""

from __future__ import annotations

import time
from typing import Any

from openai4s import usage_prices
from openai4s.server import contract, team_policy
from openai4s.server.errors import GatewayError

_GET = contract.RouteSpec("usage.get", "GET", r"/usage", mutates=False)
_PRICES_GET = contract.RouteSpec(
    "usage.prices.get", "GET", r"/usage/prices", mutates=False
)
_PRICES_PUT = contract.RouteSpec(
    "usage.prices.put", "PUT", r"/usage/prices", mutates=True
)
ROUTES = contract.validate_routes((_GET, _PRICES_GET, _PRICES_PUT))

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
    prices = usage_prices.load(store)
    table = prices["models"]

    def cost_of(model: str, tokens: dict[str, int]) -> float | None:
        price = table.get(model)
        return usage_prices.call_cost(tokens, price) if price else None

    data = store.governance.personal_usage(
        since_ms=since,
        until_ms=now,
        user_id=user_id,
        tz_offset_minutes=tz_offset_minutes,
        cost_of=cost_of if table else None,
    )
    data["days_range"] = days
    data["scope"] = "own_sessions" if user_id else "all_sessions"
    # G-129: present only when the user entered a price for some model.
    data["cost_estimate"] = (
        {"currency": prices["currency"], "priced_models": sorted(table)}
        if table
        else None
    )
    return data


def _known_models(store: Any, user_id: str | None) -> list[str]:
    """Model ids worth offering a price row for: the ones this reader's calls used."""
    usage = store.governance.personal_usage(since_ms=0, user_id=user_id)
    return sorted(
        {str(row["model"]) for row in usage.get("models", []) if row.get("model")}
    )


def handle(self: Any, method: str, sub: str, q: dict, *, store: Any) -> bool:
    """Answer the usage routes, or report that this group does not own the path."""

    path = sub.split("?")[0]
    if _PRICES_GET.match(method, path):
        self._json(
            {
                **usage_prices.load(store),
                "known_models": _known_models(store, _user_id(self)),
            }
        )
        return True
    if _PRICES_PUT.match(method, path):
        if not team_policy.may_change_instance_config(self):
            self._json({"error": "admin only", "code": "admin_only"}, 403)
            return True
        try:
            saved = usage_prices.save(store, self._body())
        except ValueError as error:
            raise GatewayError(400, str(error), "bad_request") from error
        self._json({**saved, "known_models": _known_models(store, _user_id(self))})
        return True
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
