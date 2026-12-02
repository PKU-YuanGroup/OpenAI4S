"""Long-term memory control tool (G-126)."""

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
        "most 10 short entries from this project and the global tier."
    )
    parameters = {
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "maxLength": 200,
                "description": "Words to look for; every word must match.",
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


__all__ = ["MemorySearchTool"]
