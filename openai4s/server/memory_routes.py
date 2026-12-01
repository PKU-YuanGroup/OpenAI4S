"""Settings -> Memory routes added beside the gateway's ``/memory`` handlers (G-125).

* ``GET /memory/auto``: automatic capture's state for the caller --
  ``{"enabled", "switch", "calls_today", "daily_cap"}``. ``enabled`` is false
  while memory itself is off even when the switch is on.
* ``PUT /memory/auto`` with ``{"enabled": bool}``: the caller's capture switch
  (a person's own in team mode; the instance's otherwise).
* ``GET /memory/search?project_id=&q=``: the scope's effective memories that
  match every word, capped (``storage.memories.MAX_SEARCH_RESULTS``).
* ``POST /memory/clear`` with ``{"project_id": scope, "confirm": true}``:
  deletes every memory in the scope (``all`` for every scope) and answers
  ``{"deleted": n}``. Without ``"confirm": true`` it is
  ``400 memory_clear_unconfirmed`` and nothing is deleted -- the page's
  in-page confirmation step sends it.

Scopes go through the same team-mode guard as the other memory routes. The
gateway calls this module ahead of its ``/memory/{id}`` handlers.
"""

from __future__ import annotations

import time
from typing import Any

from openai4s import memory_prefs
from openai4s.server import contract
from openai4s.server.errors import GatewayError

_AUTO_GET = contract.RouteSpec("memory.auto.get", "GET", r"/memory/auto", mutates=False)
_AUTO_PUT = contract.RouteSpec("memory.auto.put", "PUT", r"/memory/auto", mutates=True)
_SEARCH = contract.RouteSpec(
    "memory.search.get", "GET", r"/memory/search", mutates=False
)
_CLEAR = contract.RouteSpec("memory.clear.post", "POST", r"/memory/clear", mutates=True)

ROUTES = contract.validate_routes((_AUTO_GET, _AUTO_PUT, _SEARCH, _CLEAR))


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _user_id(self: Any) -> str | None:
    owner = getattr(self, "_team_owner_user_id", None)
    return owner() if callable(owner) else None


def handle(self: Any, method: str, sub: str, q: dict, store: Any) -> bool:
    """Answer a route this module owns, or report that it does not own it."""

    path = sub.split("?")[0]
    if path not in ("/memory/auto", "/memory/search", "/memory/clear"):
        return False
    if _AUTO_GET.match(method, path):
        self._json(memory_prefs.state(store, _today(), _user_id(self)))
        return True
    if _AUTO_PUT.match(method, path):
        enabled = (self._body() or {}).get("enabled")
        if not isinstance(enabled, bool):
            raise GatewayError(400, "enabled must be true or false", "bad_request")
        memory_prefs.set_auto_capture(store, enabled, _user_id(self))
        self._json(memory_prefs.state(store, _today(), _user_id(self)))
        return True
    if _SEARCH.match(method, path):
        scope = str((q.get("project_id") or [""])[0] or "").strip()
        if not scope:
            raise GatewayError(
                400, "memory search requires a project_id", "memory_scope_required"
            )
        self._team_guard_memory_scope(scope)
        query = str((q.get("q") or [""])[0] or "")
        self._json({"query": query, "memories": store.search_memories(scope, query)})
        return True
    if _CLEAR.match(method, path):
        body = self._body() or {}
        scope = str(body.get("project_id") or "").strip()
        if not scope:
            raise GatewayError(
                400, "clearing memory requires a project_id", "memory_scope_required"
            )
        if body.get("confirm") is not True:
            raise GatewayError(
                400,
                "clearing memory deletes every memory in the scope; send "
                '"confirm": true to do it',
                "memory_clear_unconfirmed",
            )
        self._team_guard_memory_scope(scope)
        self._json({"deleted": store.clear_memories(scope), "project_id": scope})
        return True
    return False


__all__ = ["ROUTES", "handle"]
