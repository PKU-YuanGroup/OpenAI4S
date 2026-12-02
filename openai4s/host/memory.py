"""Reading long-term memory by topic (G-126).

Memory reached the model once, at the start of a session, as a block in the
system prompt -- and only while it fit the budget. Nothing let the agent look
something up later ("what did the user say about survival-analysis plots?"),
and the prompt never told it that ``host.remember`` exists. ``memory_search``
answers a topic query from the same effective memories the prompt would carry
for this session's project (its own plus the inherited global tier), at most
``MAX_RESULTS`` short rows, and only while memory is on.
"""

from __future__ import annotations

import uuid
from typing import Any, Callable
from urllib.parse import quote

from openai4s import memory_prefs

#: The most memories one search returns to the model.
MAX_RESULTS = 10

#: What the system prompt says about memory while it is on: when to read it
#: and when to write to it.
PROMPT_GUIDANCE = (
    "Long-term memory holds what this user wants remembered across sessions: "
    "preferences, facts about their work, project conventions. At the start "
    "of a task whose conventions the user may have stated before (figure "
    "style, language, organism, statistical choices, tools), call the "
    "`memory_search` tool with a few topic words before asking them again. "
    "When the user states a lasting preference or a fact about their work "
    "that will matter in later sessions, or asks you to remember something, "
    "save it in a Python cell with `host.remember(content, block=...)` "
    "(block: user, project, preference, fact or general), one short sentence "
    "each. When a saved memory proves wrong or out of date (a reviewer or the "
    "user says so, or this task shows it), fix it with the `memory_update` "
    "tool or drop it with `memory_forget`, using the id `memory_search` "
    "returns; the user sees each change and can undo it. When you finish an "
    "analysis, the completion carries `project_facts` -- a key of the "
    "`output` you pass to `host.submit_output`, or the `project_facts` "
    "argument of `finalize_response`: at most 5 one-sentence facts a later "
    "session in this project should know (what the data is, design decisions "
    "taken, this environment's pitfalls), or `[]` when nothing is worth "
    "keeping. They are put to the user as proposed memories for this "
    "project, and a completion that leaves the key out is sent back once. "
    "Never store secrets, "
    "credentials, file contents or data values, and do not save details that "
    "only matter for the current task."
)

#: R1-MEM-27: what ``remember`` answers for a memory that was forgotten.
FORGOTTEN_NOTE = (
    "remember: a memory saying this was taken out of effect ({memory_id}, "
    "forgotten), so it is not saved again. If the user asks for it back, they "
    "can undo that change; to change a memory in effect, use memory_update."
)

#: A memory longer than this is cut in the result, with a marker.
MAX_CONTENT_CHARS = 600


def session_scope(store: Any, frame_id: str | None) -> str:
    """The memory scope of the session a call runs in (its project)."""

    try:
        frame = store.get_frame(frame_id) if frame_id else None
    except Exception:  # noqa: BLE001 - an unreadable frame is the default scope
        frame = None
    return str((frame or {}).get("project_id") or "default")


def search(store: Any, frame_id: str | None, query: str, limit: Any = None) -> dict:
    """The memories matching ``query`` for this session, capped and trimmed."""

    text = " ".join(str(query or "").split())
    if not text:
        return {"error": "memory_search: query is empty"}
    if not memory_prefs.memory_enabled(store, frame_id):
        return {
            "query": text,
            "count": 0,
            "memories": [],
            "note": memory_prefs.off_note(store, frame_id),
        }
    try:
        cap = int(limit) if limit is not None else MAX_RESULTS
    except (TypeError, ValueError):
        cap = MAX_RESULTS
    cap = max(1, min(cap, MAX_RESULTS))
    # Not what retention withholds from the prompt (H-44): a stale convention
    # handed back here would be followed as a saved one.
    rows = store.memories.search(
        session_scope(store, frame_id), text, limit=cap, live_only=True
    )
    out = []
    for row in rows:
        content = str(row.get("content") or "")
        if len(content) > MAX_CONTENT_CHARS:
            content = content[:MAX_CONTENT_CHARS] + " …[truncated]"
        out.append(
            {
                # H-45: the id `memory_update` / `memory_forget` take.
                "memory_id": row.get("memory_id"),
                "content": content,
                "block": row.get("block"),
                "scope": row.get("project_id"),
                "source": row.get("source"),
            }
        )
    return {"query": text, "count": len(out), "memories": out}


# --- H-45: the agent corrects and forgets, audited and undoable ---------------

#: The conversation step a memory change is recorded as (``steps.kind``).
STEP_KIND = "memory"

#: Who made a change, as the change record says it.
BY_AGENT = "agent"

_TITLES = {
    "remember": "Remembered",
    "update": "Corrected a memory",
    "forget": "Forgot a memory",
}


def changeable_scopes(store: Any, frame_id: str | None, *, team_mode: bool) -> list:
    """The scopes whose memories this session's agent may change.

    Its own project, and the global tier only outside team mode: there that
    tier is every member's standing context, which capture and the agent
    never write (``team_policy.may_use_memory_scope``).
    """

    from openai4s.storage.memories import GLOBAL_SCOPE

    scope = session_scope(store, frame_id)
    return [scope] if team_mode or scope == GLOBAL_SCOPE else [scope, GLOBAL_SCOPE]


def _snapshot(row: dict | None) -> dict | None:
    if not row:
        return None
    return {"content": str(row.get("content") or ""), "block": row.get("block")}


def change_record(
    action: str,
    *,
    memory_id: str,
    project_id: str,
    before: dict | None,
    after: dict | None,
    by: str = BY_AGENT,
    reason: str | None = None,
) -> dict:
    """What one memory change did and the request that undoes it.

    ``undo`` is a request against ``/api/v1`` the conversation line sends as
    is: delete what was remembered, put back the previous wording, or
    restore what was forgotten.
    """

    query = f"?project_id={quote(project_id, safe='')}"
    path = f"/memory/{quote(memory_id, safe='')}"
    if action == "remember":
        undo = {"method": "DELETE", "path": path + query, "body": None}
    elif action == "update":
        undo = {"method": "PATCH", "path": path + query, "body": _snapshot(before)}
    else:
        undo = {"method": "POST", "path": f"{path}/restore{query}", "body": None}
    return {
        "action": action,
        "memory_id": memory_id,
        "project_id": project_id,
        "by": by,
        "before": _snapshot(before),
        "after": _snapshot(after),
        "reason": (str(reason).strip()[:300] or None) if reason else None,
        "undo": undo,
    }


def announce(on_step: Callable[[dict], None] | None, change: dict) -> None:
    """Put the change in the conversation as a finished ``memory`` step.

    The step is stored with the session's other steps, so the line and its
    undo survive a reload. A failure here never undoes the change.
    """

    if on_step is None:
        return
    step_id = "s-" + uuid.uuid4().hex[:12]
    shown = change.get("after") or change.get("before") or {}
    preview = " ".join(str(shown.get("content") or "").split())[:120]
    try:
        on_step(
            {
                "phase": "begin",
                "step_id": step_id,
                "kind": STEP_KIND,
                "title": _TITLES.get(str(change.get("action")), "Memory"),
                "input": {
                    "action": change.get("action"),
                    "memory_id": change.get("memory_id"),
                },
            }
        )
        on_step(
            {
                "phase": "end",
                "step_id": step_id,
                "status": "done",
                "output": {"memory": change},
                "summary": preview,
            }
        )
    except Exception:  # noqa: BLE001 - the record must never fail the change
        pass


def _find(store: Any, scopes: list, memory_id: str) -> dict | None:
    wanted = str(memory_id or "").strip()
    if not wanted:
        return None
    for row in store.memories.candidates(scopes):
        if row.get("memory_id") == wanted:
            return row
    return None


def _target(store: Any, frame_id: str | None, spec: dict, verb: str, team_mode: bool):
    """The confirmed row ``spec['memory_id']`` names, or a soft-fail dict."""

    if not memory_prefs.memory_enabled(store, frame_id):
        return {"error": memory_prefs.off_note(store, frame_id, verb)}
    memory_id = str(spec.get("memory_id") or "").strip()
    if not memory_id:
        return {"error": f"{verb}: memory_id is required (from memory_search)"}
    row = _find(
        store, changeable_scopes(store, frame_id, team_mode=team_mode), memory_id
    )
    if row is None or row.get("status") != "confirmed":
        return {
            "error": f"{verb}: no memory {memory_id!r} this session may change; "
            "use an id memory_search returned"
        }
    return row


def update(
    store: Any,
    frame_id: str | None,
    spec: dict,
    *,
    team_mode: bool = False,
    on_step: Callable[[dict], None] | None = None,
) -> dict:
    """``memory_update``: correct one memory's wording or block."""

    from openai4s.storage.memories import MemoryLimitError

    spec = spec if isinstance(spec, dict) else {}
    row = _target(store, frame_id, spec, "memory_update", team_mode)
    if "error" in row:
        return row
    content, block = spec.get("content"), spec.get("block")
    if content is None and block is None:
        return {"error": "memory_update: give the corrected content, block, or both"}
    try:
        edited = store.update_memory(
            row["memory_id"], content=content, block=block, project_id=row["project_id"]
        )
    except MemoryLimitError as error:
        return {"error": f"memory_update: {error}"}
    if edited is None:
        return {"error": f"memory_update: memory {row['memory_id']!r} is gone"}
    change = change_record(
        "update",
        memory_id=row["memory_id"],
        project_id=row["project_id"],
        before=row,
        after=edited,
        reason=spec.get("reason"),
    )
    announce(on_step, change)
    return {"ok": True, "memory_id": row["memory_id"], "change": change}


def forget(
    store: Any,
    frame_id: str | None,
    spec: dict,
    *,
    team_mode: bool = False,
    on_step: Callable[[dict], None] | None = None,
) -> dict:
    """``memory_forget``: take one memory out of effect (undoable)."""

    from openai4s.storage.memories import MemoryLimitError

    spec = spec if isinstance(spec, dict) else {}
    row = _target(store, frame_id, spec, "memory_forget", team_mode)
    if "error" in row:
        return row
    try:
        store.memories.forget(row["memory_id"], row["project_id"])
    except MemoryLimitError as error:
        return {"error": f"memory_forget: {error}"}
    change = change_record(
        "forget",
        memory_id=row["memory_id"],
        project_id=row["project_id"],
        before=row,
        after=None,
        reason=spec.get("reason"),
    )
    announce(on_step, change)
    return {"ok": True, "memory_id": row["memory_id"], "change": change}


def remember(
    store: Any,
    frame_id: str | None,
    content: Any,
    block: Any = None,
    *,
    root_frame_id: str | None = None,
    on_step: Callable[[dict], None] | None = None,
) -> dict:
    """Save what the agent chose to keep, in the session's project.

    Stored ``confirmed`` with source ``agent`` (a deliberate write, not a
    proposal). A near-duplicate of a memory already in effect in the
    project, or of the global tier, is not saved twice: the existing id is
    returned with ``duplicate: true`` and no change is recorded.

    R1-MEM-27: nor is a near-duplicate of a memory taken out of effect
    (``forgotten``): a person who had it forgotten restating it in passing
    does not put it back in every prompt. Refused as a soft-fail naming the
    forgotten id; the person brings it back with that change's undo.
    """

    from openai4s.server.memory_capture import closest, turned_down
    from openai4s.storage.memories import (
        CONFIRMED,
        FORGOTTEN,
        GLOBAL_SCOPE,
        MemoryLimitError,
    )

    text = " ".join(str(content or "").split()) if content is not None else ""
    if not text:
        return {"error": "remember: empty content"}
    # H-59: a session with its memory switched off writes none.
    if not memory_prefs.session_memory_enabled(store, frame_id):
        return {"error": "remember: " + memory_prefs.SESSION_OFF_NOTE}
    scope = session_scope(store, frame_id)
    rows = store.memories.candidates(list(dict.fromkeys([scope, GLOBAL_SCOPE])))
    existing = [row for row in rows if row.get("status") == CONFIRMED]
    same = closest(text, existing)
    if same is not None:
        return {"ok": True, "memory_id": same["memory_id"], "duplicate": True}
    # R1-MEM-30: the same in other words too.
    gone = turned_down(text, rows, (FORGOTTEN,))
    if gone is not None:
        return {"error": FORGOTTEN_NOTE.format(memory_id=gone["memory_id"])}
    try:
        row = store.add_memory(
            content=str(content).strip(),
            block=str(block or "general"),
            project_id=scope,
            source="agent",  # G-125: labelled as the agent's
            status=CONFIRMED,
            evidence=[root_frame_id] if root_frame_id else None,
        )
    except MemoryLimitError as error:
        return {"error": f"remember: {error}"}
    change = change_record(
        "remember",
        memory_id=row["memory_id"],
        project_id=row["project_id"],
        before=None,
        after=row,
    )
    announce(on_step, change)
    # `host.remember`'s answer keeps its shape; the step carries the change.
    return {"ok": True, "memory_id": row["memory_id"]}


__all__ = [
    "BY_AGENT",
    "FORGOTTEN_NOTE",
    "MAX_CONTENT_CHARS",
    "MAX_RESULTS",
    "STEP_KIND",
    "announce",
    "change_record",
    "changeable_scopes",
    "forget",
    "remember",
    "search",
    "session_scope",
    "update",
]
