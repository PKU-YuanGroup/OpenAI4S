"""Long-term memory control tools: search (G-126), correct and forget (H-45)."""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.contexts import ControlToolContext


class MemorySearchTool(Tool):
    """Look up what the user asked the agent to remember, by topic."""

    name = "memory_search"
    host_method = "memory_search"
    description = (
        "Search the user's long-term memory (preferences, facts about their "
        "work, project conventions) for a topic, e.g. 'plot style' or "
        "'survival analysis'. Use it at the start of a task whose conventions "
        "the user may have stated before, before asking them again. Returns at "
        "most 10 short entries from this project and the global tier, each "
        "with the `memory_id` that memory_update and memory_forget take."
    )
    parameters = {
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": (
                    "A few topic words, English or Chinese; entries matching "
                    "more of them, and rarer ones, come first."
                ),
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10,
                "description": "At most this many entries (default 10).",
            },
        },
        "required": ["query"],
    }
    requires_approval = False
    output_limit = 8_000
    resource_key_prefix = "memory"
    resource_target_default = "search"

    def execute(self, runtime: ControlToolContext, arguments: Any) -> dict:
        spec = arguments if isinstance(arguments, dict) else {}
        return runtime.invoke(
            self.host_method,
            {"query": spec.get("query", ""), "limit": spec.get("limit")},
        )


_MEMORY_ID = {
    "type": "string",
    "minLength": 1,
    "maxLength": 128,
    "description": "The memory's `memory_id`, as memory_search returned it.",
}
_REASON = {
    "type": "string",
    "maxLength": 300,
    "description": "One short line on why, shown to the user with the change.",
}


class MemoryUpdateTool(Tool):
    """H-45: correct one saved memory the agent found to be wrong or stale."""

    name = "memory_update"
    host_method = "memory_update"
    description = (
        "Correct one saved memory of this project or the global tier when it "
        "is wrong or out of date (a reviewer or the user pointed it out, or "
        "this task proved otherwise). Find it with memory_search first and "
        "pass its `memory_id` with the corrected `content` (one short "
        "sentence) and/or `block`. The user sees the change in the "
        "conversation and can undo it."
    )
    parameters = {
        "properties": {
            "memory_id": _MEMORY_ID,
            "content": {"type": "string", "minLength": 1, "maxLength": 2000},
            "block": {
                "type": "string",
                "minLength": 1,
                "maxLength": 32,
                "description": "user, project, preference, fact or general.",
            },
            "reason": _REASON,
        },
        "required": ["memory_id"],
    }
    read_only = False
    requires_approval = False
    side_effect_class = "runtime_mutation"
    output_limit = 4_000
    resource_key_prefix = "memory"
    resource_target_key = "memory_id"

    def execute(self, runtime: ControlToolContext, arguments: Any) -> dict:
        return runtime.invoke(self.host_method, dict(arguments or {}))


class MemoryForgetTool(Tool):
    """H-45: take one saved memory out of effect; the user can undo it."""

    name = "memory_forget"
    host_method = "memory_forget"
    description = (
        "Forget one saved memory of this project or the global tier that is "
        "wrong, no longer true, or that the user asked you to forget. Find it "
        "with memory_search first and pass its `memory_id`. It stops being "
        "used in every session; the user sees this in the conversation and "
        "can undo it. To fix wording, use memory_update instead."
    )
    parameters = {
        "properties": {"memory_id": _MEMORY_ID, "reason": _REASON},
        "required": ["memory_id"],
    }
    read_only = False
    requires_approval = False
    side_effect_class = "runtime_mutation"
    output_limit = 4_000
    resource_key_prefix = "memory"
    resource_target_key = "memory_id"

    def execute(self, runtime: ControlToolContext, arguments: Any) -> dict:
        return runtime.invoke(self.host_method, dict(arguments or {}))


__all__ = ["MemoryForgetTool", "MemorySearchTool", "MemoryUpdateTool"]
