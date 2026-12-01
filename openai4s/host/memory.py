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

from typing import Any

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
    "each. Never store secrets, credentials, file contents or data values, and "
    "do not save details that only matter for the current task."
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
    if not memory_prefs.memory_enabled(store):
        return {
            "query": text,
            "count": 0,
            "memories": [],
            "note": "memory is turned off in Settings -> Memory",
        }
    try:
        cap = int(limit) if limit is not None else MAX_RESULTS
    except (TypeError, ValueError):
        cap = MAX_RESULTS
    cap = max(1, min(cap, MAX_RESULTS))
    rows = store.search_memories(session_scope(store, frame_id), text, limit=cap)
    out = []
    for row in rows:
        content = str(row.get("content") or "")
        if len(content) > MAX_CONTENT_CHARS:
            content = content[:MAX_CONTENT_CHARS] + " …[truncated]"
        out.append(
            {
                "content": content,
                "block": row.get("block"),
                "scope": row.get("project_id"),
                "source": row.get("source"),
            }
        )
    return {"query": text, "count": len(out), "memories": out}


__all__ = ["MAX_CONTENT_CHARS", "MAX_RESULTS", "search", "session_scope"]
