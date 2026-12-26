"""Sub-agent orchestration control tools."""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.contexts import ControlToolContext


class DelegateTaskTool(Tool):
    """Start one bounded sub-agent task."""

    name = "delegate_task"
    host_method = "delegate"
    description = (
        "Delegate one self-contained task to a sub-agent or specialist. Brief "
        "it in four parts: context (what is known and done, exact file "
        "paths), task (the one thing to do, exact commands), output_format "
        "(the fields or files to return, with checks such as row counts) and "
        "constraints (what not to do); give it a short distinct title."
    )
    parameters = {
        "properties": {
            "request": {
                "type": "string",
                "minLength": 1,
                "maxLength": 100000,
                "description": (
                    "Self-contained task with inputs and desired output "
                    "(free text; or use task with the structured fields)."
                ),
            },
            "context": {
                "type": "string",
                "maxLength": 20000,
                "description": (
                    "Prior context: what is already known or done, inputs "
                    "and exact file paths the child should use."
                ),
            },
            "task": {
                "type": "string",
                "minLength": 1,
                "maxLength": 100000,
                "description": "The one task to do now, with exact commands.",
            },
            "output_format": {
                "type": "string",
                "maxLength": 20000,
                "description": (
                    "What to hand back: fields, files, and the checks that "
                    "prove it (e.g. row counts)."
                ),
            },
            "constraints": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 2000},
                "maxItems": 20,
                "description": (
                    "What the child must not do (e.g. 'Do not make figures "
                    "or reports.')."
                ),
            },
            "name": {
                "type": "string",
                "minLength": 1,
                "description": "Optional enabled specialist profile name.",
            },
            "title": {
                "type": "string",
                "minLength": 1,
                "maxLength": 80,
                "description": (
                    "Short name of this sub-task shown to the user (2-6 words, "
                    "e.g. 'Positive correlation run'); distinct per child."
                ),
            },
            "context_summary": {"type": "string", "maxLength": 20000},
            "output_schema": {
                "type": "object",
                "additionalProperties": True,
                "description": (
                    'Fields the result must carry, e.g. {"type": "object", '
                    '"required": ["n_rows", "path"]} (properties may '
                    "give each a type and a description). The child is told "
                    "them, a result missing one is sent back to it once, and "
                    "the result's output then holds them; a child that still "
                    "omits one is failed."
                ),
            },
            "steps": {"type": "integer", "minimum": 1, "maximum": 1000},
            "max_steps": {"type": "integer", "minimum": 1, "maximum": 1000},
            "max_turns": {"type": "integer", "minimum": 1, "maximum": 1000},
            "permissions": {
                "type": "object",
                "additionalProperties": {
                    "type": "string",
                    "enum": ["allow", "ask", "deny"],
                },
            },
            "capabilities": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "maxItems": 100,
            },
            "unrestricted": {"type": "boolean"},
            "require_artifacts": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "maxItems": 50,
                "description": (
                    "Artifact filenames (exact, or trailing-star globs) the "
                    "child must produce; missing ones downgrade its "
                    "task_status to at most partial."
                ),
            },
            # H-77: the native door to `host.delegate(inputs=[...])`; the
            # runner hashes, briefs and re-checks them (delegation_inputs.py,
            # whose INPUT_LIMIT is this maxItems).
            "inputs": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "maxItems": 20,
                "description": (
                    "Working-directory files (a script, data) the child must "
                    "use unchanged; their sha256 is recorded before it starts "
                    "and re-checked when it ends."
                ),
            },
            "retries": {
                "type": "integer",
                "description": (
                    "Re-run a partial/blocked/failed child up to this many "
                    "times (clamped to 0-2, default 0; wait=true only)."
                ),
            },
            "wait": {
                "type": "boolean",
                "description": "Wait for completion (default true).",
            },
        },
        # `request` or `task` (G-69): checked in `validation_error`.
        "required": [],
    }
    read_only = False
    side_effect_class = "runtime_mutation"
    permission_target_key = "name"
    permission_target_default = "sub-agent"
    resource_key_prefix = "delegation"
    resource_target_key = "name"
    resource_target_default = "sub-agent"

    @staticmethod
    def _without_nulls(arguments: dict) -> dict:
        """Explicit null == absent == default, scoped to this tool.

        The SDK door has always dropped top-level ``None`` values at the wire
        codec, so a provider-emitted ``"steps": null`` through the native door
        must mean the same thing — use the default — rather than a schema
        refusal. Top level only, symmetric with ``encode_args``: nulls nested
        inside user payloads (``output_schema``, ``request`` items) are the
        payload's own business.
        """
        return {key: value for key, value in arguments.items() if value is not None}

    def validation_error(self, arguments: Any) -> str | None:
        if isinstance(arguments, dict):
            arguments = self._without_nulls(arguments)
        detail = super().validation_error(arguments)
        if detail is None and isinstance(arguments, dict):
            if not arguments.get("request") and not arguments.get("task"):
                return "invalid arguments: request or task is required"
        return detail

    def execute(self, runtime: ControlToolContext, arguments: dict) -> Any:
        spec = self._without_nulls(dict(arguments))
        spec.setdefault("wait", True)
        return runtime.invoke(self.host_method, spec)

    def declared_failure(self, result: Any) -> str | None:
        """A child envelope that declares failure is a failed tool call.

        The Host answers a failed child with a structured envelope rather
        than the single-key soft-fail dict: it carries ``task_status``,
        ``stop_reason``, artifacts and environment alongside ``error``. Read
        that envelope instead of collapsing it, so a transport-failed child
        reaches the model and the no-progress circuit as an error while the
        Step card keeps its structured detail.
        """
        detail = super().declared_failure(result)
        if detail is not None:
            return detail
        # One child per call: the schema types ``request`` as a string, so the
        # runner's list (fan-out) answer cannot reach this tool.
        return _child_failure_reason(result)


def _child_failure_reason(result: Any) -> str | None:
    if not isinstance(result, dict):
        return None
    # The Step card's precedence (``host_dispatch._delegate_result_status``):
    # a declared task_status is authoritative, so a max_turns child kept at
    # ``partial`` is not a failure; without one, an error stop or a failed
    # lifecycle snapshot (a reused terminal child with no stored envelope) is.
    task_status = result.get("task_status")
    if isinstance(task_status, str):
        failed = task_status == "failed"
    else:
        failed = (
            result.get("stop_reason") == "error" or result.get("status") == "failed"
        )
    if not failed:
        return None
    detail = result.get("error")
    return str(detail) if detail else "sub-agent failed"


class ListChildrenTool(Tool):
    name = "list_children"
    host_method = "children"
    description = "List direct sub-agent children and their current states."
    parameters = {"properties": {}, "required": []}
    requires_approval = False
    resource_key_prefix = "delegation"
    resource_target_default = "children"

    def execute(self, runtime: ControlToolContext, arguments: dict) -> list:
        del arguments
        return runtime.invoke(self.host_method)


class CollectChildrenTool(Tool):
    name = "collect_children"
    host_method = "collect"
    description = (
        "Collect child results within one total waiting budget; timeout does "
        "not stop children. Omit child_ids to collect every direct child; an "
        "empty list collects none and returns at once."
    )
    parameters = {
        "properties": {
            "child_ids": {
                "type": "array",
                "items": {"type": "string", "minLength": 1},
                "maxItems": 100,
            },
            "timeout": {"type": "number", "minimum": 0, "maximum": 3600},
        },
        "required": [],
    }
    requires_approval = False
    resource_key_prefix = "delegation"
    resource_target_default = "children"

    def execute(self, runtime: ControlToolContext, arguments: dict) -> Any:
        error = self.validation_error(arguments)
        if error:
            raise ValueError(error)
        return runtime.invoke(self.host_method, dict(arguments))


class StopChildTool(Tool):
    name = "stop_child"
    host_method = "stop_child"
    description = "Cancel one running direct sub-agent child by exact ID."
    parameters = {
        "properties": {
            "child_id": {"type": "string", "minLength": 1},
        },
        "required": ["child_id"],
    }
    read_only = False
    requires_approval = False
    side_effect_class = "runtime_mutation"
    resource_key_prefix = "delegation"
    resource_target_key = "child_id"

    def execute(self, runtime: ControlToolContext, arguments: dict) -> Any:
        return runtime.invoke(self.host_method, arguments.get("child_id", ""))


class SendChildMessageTool(Tool):
    name = "send_child_message"
    host_method = "send_message"
    description = "Send steering context to one running direct sub-agent child."
    parameters = {
        "properties": {
            "child_id": {"type": "string", "minLength": 1},
            "message": {"type": "string", "minLength": 1, "maxLength": 20000},
        },
        "required": ["child_id", "message"],
    }
    read_only = False
    requires_approval = False
    side_effect_class = "runtime_mutation"
    resource_key_prefix = "delegation"
    resource_target_key = "child_id"

    def execute(self, runtime: ControlToolContext, arguments: dict) -> Any:
        return runtime.invoke(self.host_method, dict(arguments))


__all__ = [
    "CollectChildrenTool",
    "DelegateTaskTool",
    "ListChildrenTool",
    "SendChildMessageTool",
    "StopChildTool",
]
