"""Settings -> Storage (G-85): where the data lives and what takes the space.

``GET /storage/usage`` answers the data directory's path and its bytes and
files per category (``openai4s.server.storage_usage``), cached for a minute;
``?refresh=1`` scans again. ``POST /storage/cache/clear`` empties the one
regenerable category, ``cache``, and answers what it freed with a fresh scan.
Nothing else is changed here: moving the data directory stays an
``OPENAI4S_DATA_DIR`` / ``--data-dir`` decision made before the daemon starts.

Both are an operator's: the path and the instance-wide usage are not a team
member's to read, and clearing is an instance mutation (``403 admin_only``).
"""

from __future__ import annotations

from typing import Any

from . import contract, team_policy
from .errors import GatewayError
from .storage_usage import UsageCache, clear_cache

_USAGE = contract.RouteSpec("storage.usage", "GET", r"/storage/usage", mutates=False)
_CLEAR = contract.RouteSpec(
    "storage.cache.clear", "POST", r"/storage/cache/clear", mutates=True
)

ROUTES = contract.validate_routes((_USAGE, _CLEAR))

_CACHE = UsageCache()


def _require_operator(self: Any) -> None:
    if team_policy.enabled(self) and not team_policy.is_admin(self):
        raise GatewayError(
            403, "only an admin may read or change storage", "admin_only"
        )


def handle(self: Any, method: str, sub: str, q: dict, cfg: Any) -> bool:
    if not sub.startswith("/storage/"):
        return False
    if _USAGE.match(method, sub):
        _require_operator(self)
        refresh = str((q.get("refresh") or [""])[0]).lower() in {"1", "true", "yes"}
        self._json(_CACHE.get(cfg.data_dir, refresh=refresh))
        return True
    if _CLEAR.match(method, sub):
        _require_operator(self)
        result = clear_cache(cfg.data_dir)
        _CACHE.forget()
        result["usage"] = _CACHE.get(cfg.data_dir, refresh=True)
        self._json(result, 200 if result.get("ok") else 409)
        return True
    return False


__all__ = ["ROUTES", "handle"]
