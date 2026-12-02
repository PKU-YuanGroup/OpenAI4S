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


def build(store: Any, project_id: str | None, query: str = "") -> MemorySection:
    """The memory section for a session in ``project_id`` about ``query``."""

    if not memory_prefs.memory_enabled(store):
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


__all__ = ["MAX_QUERY_CHARS", "MemorySection", "build", "session_query"]
