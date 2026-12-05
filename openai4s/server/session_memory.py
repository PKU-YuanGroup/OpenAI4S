"""Which saved memories a Web session's prompt carries (H-44).

A new session used to get every effective memory, newest first, up to the
budgets in ``memory_budget`` -- in a real run "12 saved memories applied" on
every new session, while the agent's ``memory_search`` tool was never once
called. Now the memories are chosen by topic: each tier (the session
project's own facts, and the global tier of the person's preferences) keeps
its few most relevant to the session's first message, and the prompt says how
many more are one ``memory_search`` away.

The section is built here and placed by the gateway; the gateway records
what it carried for the turn's "N saved memories applied" line (M-81).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from openai4s import memory_budget, memory_prefs

#: How much of the first message is the session's topic.
MAX_QUERY_CHARS = 2000


@dataclass(frozen=True)
class MemorySection:
    """The memory part of one session prompt, and what it was made from."""

    #: The text to put in the system prompt ("" when memory is off).
    text: str = ""
    #: ``memory_budget.applied`` rows, for the user message's metadata.
    applied: list[dict] = field(default_factory=list)
    #: What was left out, for the Context panel: the char/age budgets' drops
    #: and (``searchable``) the ones a tier's count left out as less related,
    #: which ``memory_search`` still reads.
    omitted: list[dict] = field(default_factory=list)


def session_query(store: Any, root_frame_id: str | None, fallback: str = "") -> str:
    """The session's topic: its first message a person typed, else ``fallback``.

    The first message, not the latest: it says what the session is about, and
    a query that moved every turn would change the chosen memories -- and so
    the cached system prompt -- every turn.
    """

    try:
        rows = (
            store.list_messages(str(root_frame_id), limit=20) if root_frame_id else []
        )
    except Exception:  # noqa: BLE001 - no history is the same as a new session
        rows = []
    from openai4s.server import message_origin

    for row in message_origin.person_messages(rows or []):
        text = message_origin.person_text(row).strip()
        if text:
            return text[:MAX_QUERY_CHARS]
    return str(fallback or "").strip()[:MAX_QUERY_CHARS]


def build(
    store: Any,
    project_id: str | None,
    query: str = "",
    root_frame_id: str | None = None,
) -> MemorySection:
    """The memory section for a session in ``project_id`` about ``query``.

    H-59: empty for a session whose own memory switch is off.
    """

    if not memory_prefs.memory_enabled(store, root_frame_id):
        return MemorySection()
    from openai4s.host.memory import PROMPT_GUIDANCE

    # This session's project plus the global tier it inherits, never every
    # project; "default" matches what `resolve_frame_scope` falls back to.
    rows = store.list_memories(project_id=project_id or "default")
    kept_rows, kept, dropped, not_loaded = memory_budget.choose_for_session(rows, query)
    parts = [PROMPT_GUIDANCE]
    block = memory_budget.render(kept, dropped, not_loaded)
    if block:
        parts.append(block)
    return MemorySection(
        text="\n\n".join(parts),
        applied=memory_budget.applied(kept_rows),
        omitted=[*dropped, *not_loaded],
    )


def suffix(section: MemorySection) -> str:
    """The text a section adds to the end of a system prompt (H-50)."""

    return "\n\n" + section.text if section.text else ""


def record(st: Any, section: MemorySection) -> None:
    """Note on the session what its prompt now carries and leaves out.

    ``memories_applied`` is what the turn's user message records as "N saved
    memories applied" (M-81); the Context panel reads ``context_omissions``.
    """

    st.memories_applied = list(section.applied)
    if section.omitted:
        st.context_omissions["memory"] = list(section.omitted)
    else:
        st.context_omissions.pop("memory", None)


def place(st: Any, section: MemorySection) -> bool:
    """Make the session's system message carry ``section``; True if it changed.

    H-50. The section is the system prompt's tail, so when the memory set
    changed only that tail is rewritten -- whatever a provider cached of the
    prompt before it still matches -- and when nothing changed the message is
    not touched at all, so the cached prefix is not invalidated every turn.
    """

    new = suffix(section)
    old = str(getattr(st, "memory_section", "") or "")
    system = next(
        (m for m in getattr(st, "messages", None) or () if m.get("role") == "system"),
        None,
    )
    if system is None or not isinstance(system.get("content"), str):
        st.memory_section = new
        return False
    content = system["content"]
    if old == new and (not old or content.endswith(old)):
        return False
    if old and content.endswith(old):
        updated = content[: len(content) - len(old)] + new
    elif old and old in content:
        head, _sep, tail = content.rpartition(old)
        updated = head + new + tail
    else:
        updated = content + new
    st.memory_section = new
    if updated == content:
        return False
    system["content"] = updated
    return True


def refresh(st: Any, store: Any) -> bool:
    """H-50: re-read the session's memory set at the start of a turn.

    The set used to be fixed when the system prompt was built: a session
    created with one memory said "1 saved memory applied" five turns later,
    and an entry deleted in Settings stayed in its prompt until a restart,
    revert or branch rebuilt it. Now every turn rebuilds the section with the
    session's topic and puts it in place (:func:`place`), and records the
    turn's applied set. True when the prompt changed.
    """

    query = str(getattr(st, "memory_query", "") or "") or session_query(
        store, getattr(st, "root_frame_id", None)
    )
    section = build(
        store,
        getattr(st, "project_id", None),
        query,
        getattr(st, "root_frame_id", None),
    )
    record(st, section)
    return place(st, section)


__all__ = [
    "MAX_QUERY_CHARS",
    "MemorySection",
    "build",
    "place",
    "record",
    "refresh",
    "session_query",
    "suffix",
]
