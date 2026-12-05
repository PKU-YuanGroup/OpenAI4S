"""Settings -> Memory routes added beside the gateway's ``/memory`` handlers (G-125).

* ``GET /memory/auto``: automatic capture's state for the caller --
  ``{"enabled", "switch", "calls_today", "daily_cap", "refused_today"}``.
  ``enabled`` is false while memory itself is off even when the switch is on;
  ``refused_today`` (R1-MEM-22) counts today's refused memory lines by reason.
* ``PUT /memory/auto`` with ``{"enabled": bool}``: the caller's capture switch
  (a person's own in team mode; the instance's otherwise).
* ``GET /memory/search?project_id=&q=``: the scope's effective memories that
  match any word, best match first (R1-MEM-13: more words, rarer words),
  capped (``storage.memories.MAX_SEARCH_RESULTS``).
* ``POST /memory/clear`` with ``{"project_id": scope, "confirm": true}``:
  deletes every memory in the scope (``all`` for every scope) and answers
  ``{"deleted": n}``. Without ``"confirm": true`` it is
  ``400 memory_clear_unconfirmed`` and nothing is deleted -- the page's
  in-page confirmation step sends it.

H-40: automatic capture proposes; a person decides.

* ``GET /memory/pending?project_id=[&frame_id=]``: what capture proposed and
  nobody has decided -- ``{"project_id", "pending": [...], "held": [...]}``.
  Each row is a memory row plus ``status`` and ``sessions`` (how many
  independent sessions proposed it). ``held`` rows are claims about the person
  still waiting for a second session (H-42). ``frame_id`` keeps what that one
  session proposed (the "remembered ..." line under an answer). A team
  member is not shown the global tier's rows: they may not decide them.
  R1-MEM-12: a proposed correction also has ``replaces`` (``memory_id``,
  ``content``): the memory in effect it would replace.
* ``POST /memory/{id}/confirm?project_id=``: the row becomes ``confirmed`` and
  is in effect from the next prompt on; answers the row. A row with
  ``replaces`` takes that memory out of effect (``forgotten``, restorable)
  and the answer names it under ``replaced``.
* ``POST /memory/{id}/dismiss?project_id=``: the row becomes ``dismissed``:
  hidden everywhere and never proposed again; answers ``{"ok", "memory_id",
  "status"}``.
  Both answer ``404 memory_not_found`` outside the scope and
  ``409 memory_not_pending`` for a row that is not awaiting review; confirm
  answers ``400 memory_scope_full`` when the scope already holds its limit of
  memories in effect (proposals never count against that limit).

H-45: the agent's ``memory_forget`` takes a memory out of effect undoably.

* ``POST /memory/{id}/restore?project_id=``: the undo -- a ``forgotten`` row
  (``dismissed`` when an older build forgot it) is ``confirmed`` again;
  answers the row. Forgotten rows are kept apart from turned-down proposals,
  so later dismissals do not push one out.
  ``404 memory_not_found`` outside the scope, ``409 memory_not_forgotten``
  for a row that is not forgotten, ``400 memory_scope_full`` at the cap.

H-47: the Memory page files an entry somewhere else.

* ``POST /memory/{id}/move?project_id=`` with ``{"to"?: scope, "block"?:
  category}``: one memory moves to another scope (``global`` or a project),
  another category, or both, in one write; answers the row.
  ``404 memory_not_found`` outside the scope, ``400 memory_no_change`` when
  nothing would change, ``400 memory_scope_unknown`` for a project that does
  not exist, and ``add``'s ``memory_scope_full`` codes at the target's cap.

Scopes go through the same team-mode guard as the other memory routes. The
gateway calls this module ahead of its ``/memory/{id}`` handlers.
"""

from __future__ import annotations

import time
from typing import Any

from openai4s import memory_prefs
from openai4s.server import contract
from openai4s.server.errors import GatewayError
from openai4s.storage.memories import (
    ALL_PROJECTS,
    CONFIRMED,
    DISMISSED,
    GLOBAL_SCOPE,
    MemoryLimitError,
)

_AUTO_GET = contract.RouteSpec("memory.auto.get", "GET", r"/memory/auto", mutates=False)
_AUTO_PUT = contract.RouteSpec("memory.auto.put", "PUT", r"/memory/auto", mutates=True)
_SEARCH = contract.RouteSpec(
    "memory.search.get", "GET", r"/memory/search", mutates=False
)
_CLEAR = contract.RouteSpec("memory.clear.post", "POST", r"/memory/clear", mutates=True)
_PENDING = contract.RouteSpec(
    "memory.pending.get", "GET", r"/memory/pending", mutates=False
)
_CONFIRM = contract.RouteSpec(
    "memory.confirm.post", "POST", r"/memory/([^/]+)/confirm", mutates=True
)
_DISMISS = contract.RouteSpec(
    "memory.dismiss.post", "POST", r"/memory/([^/]+)/dismiss", mutates=True
)

_RESTORE = contract.RouteSpec(
    "memory.restore.post", "POST", r"/memory/([^/]+)/restore", mutates=True
)
_MOVE = contract.RouteSpec(
    "memory.move.post", "POST", r"/memory/([^/]+)/move", mutates=True
)

ROUTES = contract.validate_routes(
    (
        _AUTO_GET,
        _AUTO_PUT,
        _SEARCH,
        _CLEAR,
        _PENDING,
        _CONFIRM,
        _DISMISS,
        _RESTORE,
        _MOVE,
    )
)

_DECISIONS = {"confirm": CONFIRMED, "dismiss": DISMISSED}
_DECISION_STATUS = {
    "memory_not_found": 404,
    "memory_not_pending": 409,
    "memory_not_forgotten": 409,
}
_MOVE_FIELDS = ("to", "block")


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def _user_id(self: Any) -> str | None:
    owner = getattr(self, "_team_owner_user_id", None)
    return owner() if callable(owner) else None


def handle(self: Any, method: str, sub: str, q: dict, store: Any) -> bool:
    """Answer a route this module owns, or report that it does not own it."""

    path = sub.split("?")[0]
    if _PENDING.match(method, path):
        _pending(self, q, store)
        return True
    decision = _CONFIRM.match(method, path) or _DISMISS.match(method, path)
    if decision:
        _decide(self, q, store, decision.group(1), path.rsplit("/", 1)[1])
        return True
    restore = _RESTORE.match(method, path)
    if restore:
        _restore(self, q, store, restore.group(1))
        return True
    move = _MOVE.match(method, path)
    if move:
        _move(self, q, store, move.group(1))
        return True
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


def _query_scope(q: dict, what: str) -> str:
    scope = str((q.get("project_id") or [""])[0] or "").strip()
    if not scope:
        raise GatewayError(
            400, f"{what} requires a project_id", "memory_scope_required"
        )
    return scope


def _pending(self: Any, q: dict, store: Any) -> None:
    scope = _query_scope(q, "the memory review queue")
    self._team_guard_memory_scope(scope)
    frame_id = str((q.get("frame_id") or [""])[0] or "").strip() or None
    queue = store.memories.review(scope, root_frame_id=frame_id)
    if scope != GLOBAL_SCOPE and not _may_decide(self, GLOBAL_SCOPE):
        # A team member cannot keep or dismiss the operator's global tier
        # (the decision routes answer 404), so its proposals are not theirs
        # to be asked about.
        queue = {
            state: [row for row in rows if row.get("project_id") != GLOBAL_SCOPE]
            for state, rows in queue.items()
        }
    self._json({"project_id": scope, **queue})


def _may_decide(self: Any, scope: str) -> bool:
    try:
        self._team_guard_memory_scope(scope)
    except GatewayError:
        return False
    return True


def _decide(self: Any, q: dict, store: Any, memory_id: str, verb: str) -> None:
    scope = _query_scope(q, f"to {verb} a memory")
    self._team_guard_memory_scope(scope)
    try:
        row = store.memories.set_status(memory_id, scope, _DECISIONS[verb])
    except MemoryLimitError as error:
        raise GatewayError(
            _DECISION_STATUS.get(error.code, 400), str(error), error.code
        ) from error
    if verb == "confirm":
        self._json(row)
    else:
        self._json({"ok": True, "memory_id": memory_id, "status": DISMISSED})


def _restore(self: Any, q: dict, store: Any, memory_id: str) -> None:
    """H-45: undo the agent's ``memory_forget``."""

    scope = _query_scope(q, "to restore a memory")
    self._team_guard_memory_scope(scope)
    try:
        row = store.memories.restore(memory_id, scope)
    except MemoryLimitError as error:
        raise GatewayError(
            _DECISION_STATUS.get(error.code, 400), str(error), error.code
        ) from error
    self._json(row)


def _move(self: Any, q: dict, store: Any, memory_id: str) -> None:
    """H-47: file a memory under another scope and/or category."""

    scope = _query_scope(q, "to move a memory")
    self._team_guard_memory_scope(scope)
    body = self._body() or {}
    fields: dict[str, str | None] = {}
    for name in _MOVE_FIELDS:
        value = body.get(name)
        if value is not None and not isinstance(value, str):
            raise GatewayError(400, f"{name} must be a string", "bad_request")
        fields[name] = value.strip() if isinstance(value, str) else None
    target = fields["to"] or None
    if target is not None and target != scope:
        if target == ALL_PROJECTS:
            raise GatewayError(
                400,
                f"{ALL_PROJECTS!r} is a read-only view; move to "
                f"{GLOBAL_SCOPE!r} or to one project",
                "memory_scope_invalid",
            )
        self._team_guard_memory_scope(target)
        if target != GLOBAL_SCOPE and store.get_project(target) is None:
            raise GatewayError(
                400, f"unknown project {target!r}", "memory_scope_unknown"
            )
    try:
        row = store.memories.move(
            memory_id, scope, to_project_id=target, block=fields["block"]
        )
    except MemoryLimitError as error:
        raise GatewayError(
            _DECISION_STATUS.get(error.code, 400), str(error), error.code
        ) from error
    self._json(row)


__all__ = ["ROUTES", "handle"]
