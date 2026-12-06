"""Provider-neutral native-tool schemas and call normalization."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

from .models import LLMError

# How deep JSON from a model may nest (R3-RUN-6). Deeper than any tool schema
# asks for, and far inside what the code that walks a reply afterwards can
# follow: the ledger copies each reply and redacts it, each of those recurses
# per level, and about 450 levels already exhausts the interpreter's stack.
MAX_JSON_NESTING = 100
TOO_DEEP_ARGUMENTS = f"tool arguments nest deeper than {MAX_JSON_NESTING} levels"


def nests_too_deep(value: Any, limit: int = MAX_JSON_NESTING) -> bool:
    """Whether decoded JSON nests more than ``limit`` containers deep.

    Never recurses: it is asked about values nothing else can walk.
    """
    pending = [(value, 1)]
    while pending:
        node, depth = pending.pop()
        if isinstance(node, dict):
            children: Any = node.values()
        elif isinstance(node, (list, tuple)):
            children = node
        else:
            continue
        if depth > limit:
            return True
        pending.extend((child, depth + 1) for child in children)
    return False


def _tool_attr(tool: Any, name: str, default: Any = None) -> Any:
    if isinstance(tool, dict):
        return tool.get(name, default)
    return getattr(tool, name, default)


def _canonical_tool_specs(tools: list[Any] | tuple[Any, ...] | None) -> list[dict]:
    """Return provider-neutral native function declarations.

    The public ``chat`` facade accepts either ``tools.native.ToolSpec`` values
    or equivalent dictionaries.  Keeping this coercion here prevents provider
    adapters from importing the tool registry (and keeps the LLM layer usable
    by classifier/compaction calls with no agent dependencies).
    """
    out: list[dict] = []
    for tool in tools or ():
        source = tool
        if isinstance(tool, dict) and isinstance(tool.get("function"), dict):
            # OpenAI-compatible declarations are accepted at the public facade
            # for backward compatibility, then normalized before wire routing.
            source = tool["function"]
        name = _tool_attr(source, "name")
        description = _tool_attr(source, "description", "")
        schema = _tool_attr(source, "input_schema")
        if schema is None:
            schema = _tool_attr(source, "parameters", {})
        if not isinstance(name, str) or not name:
            raise LLMError("native tool is missing a non-empty name")
        if not isinstance(schema, dict):
            raise LLMError(f"native tool {name!r} has a non-object input schema")
        schema = dict(schema)
        schema.setdefault("type", "object")
        schema.setdefault("properties", {})
        out.append(
            {
                "name": name,
                "description": str(description or ""),
                "input_schema": schema,
                "strict": bool(_tool_attr(source, "strict", False)),
            }
        )
    return out


def _parse_tool_arguments(value: Any) -> tuple[str, dict | None, str | None]:
    """Preserve exact arguments while exposing a validated object view."""
    if value is None or (isinstance(value, str) and not value.strip()):
        # A call to a tool that takes no parameters. OpenAI-compatible relays
        # forward it as "" (an Anthropic tool_use with an empty input streams
        # no input_json at all) or leave the field null; the Anthropic adapter
        # already reads its own empty input as {}. Refusing it answered every
        # zero-argument call with a parse error the model cannot fix, and the
        # no-progress circuit stopped the turn after the second identical one.
        # "{}" is also what goes back on the wire when the call is replayed.
        return "{}", {}, None
    if isinstance(value, str):
        raw = value
        try:
            decoded = json.loads(value)
        except RecursionError:
            return raw, None, TOO_DEEP_ARGUMENTS
        except (TypeError, ValueError) as e:
            return raw, None, f"invalid JSON arguments: {e}"
        if nests_too_deep(decoded):
            return raw, None, TOO_DEEP_ARGUMENTS
    else:
        if nests_too_deep(value):
            # Not written out: `json.dumps` and `str` both recurse into it.
            return "{}", None, TOO_DEEP_ARGUMENTS
        try:
            raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
        except (TypeError, ValueError) as e:
            return str(value), None, f"arguments are not JSON serializable: {e}"
        decoded = value
    if not isinstance(decoded, dict):
        return raw, None, "tool arguments must decode to a JSON object"
    return raw, decoded, None


def request_salt(messages: Any) -> Callable[[], str]:
    """A digest of the request a reply answers, computed once, on first use.

    Folded into the id of a tool call a provider sent without one. Two turns
    of one transcript never send the same history (each carries the calls
    and results of the turns before it), so the same call made in two turns
    gets two ids; one reply parsed twice for one request (a stream and its
    blocking fallback, or a repeated parse) keeps its ids.
    """
    cached: list[str] = []

    def salt() -> str:
        if not cached:
            try:
                text = json.dumps(
                    messages, sort_keys=True, ensure_ascii=True, default=repr
                )
            except (TypeError, ValueError, RecursionError):
                # Keys of mixed types cannot be sorted; the length still
                # tells the turns of one growing transcript apart.
                text = f"len:{len(messages) if isinstance(messages, list) else 0}"
            cached.append(hashlib.sha256(text.encode("ascii")).hexdigest()[:16])
        return cached[0]

    return salt


def _normalized_tool_call(
    *,
    provider: str,
    ordinal: int,
    name: Any,
    arguments: Any,
    wire_id: Any = None,
    provider_meta: dict | None = None,
    request: Callable[[], str] | None = None,
) -> dict:
    raw, parsed, parse_error = _parse_tool_arguments(arguments)
    wire = wire_id if isinstance(wire_id, str) and wire_id else None
    if wire:
        canonical_id = wire
    else:
        # ``request`` (see ``request_salt``) keeps the same call made in two
        # turns from sharing an id, which a replayed history would then name
        # twice: Anthropic refuses a repeated ``tool_use`` id.
        identity = f"{provider}\0{ordinal}\0{name}\0{raw}"
        if request is not None:
            identity += f"\0{request()}"
        digest = hashlib.sha256(identity.encode("utf-8", "surrogatepass")).hexdigest()
        canonical_id = f"local-{provider}-{digest[:16]}"
    if not isinstance(name, str) or not name:
        parse_error = parse_error or "tool call is missing a non-empty name"
        name = ""
    return {
        "id": canonical_id,
        "wire_id": wire,
        "name": name,
        "ordinal": ordinal,
        "raw_arguments": raw,
        "arguments": parsed,
        "parse_error": parse_error,
        "provider_meta": dict(provider_meta or {}),
    }


def _tool_result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(content)


def _tool_result_object(content: Any, *, is_error: bool = False) -> dict:
    if is_error:
        return {"error": _tool_result_text(content)}
    if isinstance(content, dict):
        return content
    if isinstance(content, str):
        try:
            decoded = json.loads(content)
        except (TypeError, ValueError, RecursionError):
            decoded = None
        if isinstance(decoded, dict) and not nests_too_deep(decoded):
            return decoded
    return {"output": _tool_result_text(content)}


def _assistant_message(content: str, tool_calls: list[dict], wire_state: dict) -> dict:
    return {
        "role": "assistant",
        "content": content,
        "tool_calls": tool_calls,
        "wire_state": wire_state,
    }


def _history_tool_call(call: dict) -> dict:
    """Accept canonical calls and the legacy OpenAI-compatible history shape."""
    function = call.get("function")
    if isinstance(function, dict):
        raw, arguments, parse_error = _parse_tool_arguments(
            function.get("arguments", "")
        )
        return {
            "id": call.get("id"),
            "wire_id": call.get("id"),
            "name": function.get("name", ""),
            "raw_arguments": raw,
            "arguments": arguments,
            "parse_error": parse_error,
            "provider_meta": {"type": call.get("type", "function")},
        }
    raw = call.get("raw_arguments")
    if not isinstance(raw, str):
        raw = _parse_tool_arguments(call.get("arguments", {}))[0]
    return {
        "id": call.get("id"),
        "wire_id": call.get("wire_id"),
        "name": call.get("name", ""),
        "raw_arguments": raw,
        "arguments": call.get("arguments"),
        "parse_error": call.get("parse_error"),
        "provider_meta": call.get("provider_meta") or {},
    }


def _chat_tool_schema(spec: dict) -> dict:
    return {
        "type": "function",
        "function": {
            "name": spec["name"],
            "description": spec["description"],
            "parameters": spec["input_schema"],
            "strict": spec["strict"],
        },
    }


def _anthropic_tool_schema(spec: dict) -> dict:
    return {
        "name": spec["name"],
        "description": spec["description"],
        "input_schema": spec["input_schema"],
        "strict": spec["strict"],
    }


def _gemini_tool_schema(spec: dict) -> dict:
    return {
        "name": spec["name"],
        "description": spec["description"],
        "parametersJsonSchema": spec["input_schema"],
    }


def _responses_tool_schema(spec: dict) -> dict:
    return {
        "type": "function",
        "name": spec["name"],
        "description": spec["description"],
        "parameters": spec["input_schema"],
        "strict": spec["strict"],
    }


def _named_tool_choice(tool_choice: Any) -> str | None:
    if isinstance(tool_choice, dict):
        name = tool_choice.get("name")
        if isinstance(name, str) and name:
            return name
    if isinstance(tool_choice, str) and tool_choice not in (
        "auto",
        "none",
        "required",
        "any",
    ):
        return tool_choice
    return None


def _apply_chat_tools(
    payload: dict,
    specs: list[dict],
    tool_choice: Any,
    parallel_tool_calls: bool | None,
) -> None:
    if not specs:
        return
    payload["tools"] = [_chat_tool_schema(spec) for spec in specs]
    named = _named_tool_choice(tool_choice)
    if named:
        payload["tool_choice"] = {"type": "function", "function": {"name": named}}
    elif tool_choice in ("auto", "none", "required"):
        payload["tool_choice"] = tool_choice
    if parallel_tool_calls is not None:
        payload["parallel_tool_calls"] = bool(parallel_tool_calls)


def _apply_anthropic_tools(
    payload: dict,
    specs: list[dict],
    tool_choice: Any,
    parallel_tool_calls: bool | None,
) -> None:
    if not specs:
        return
    payload["tools"] = [_anthropic_tool_schema(spec) for spec in specs]
    named = _named_tool_choice(tool_choice)
    if named:
        choice: dict[str, Any] = {"type": "tool", "name": named}
    elif tool_choice in ("required", "any"):
        choice = {"type": "any"}
    elif tool_choice == "none":
        choice = {"type": "none"}
    else:
        choice = {"type": "auto"}
    # `{"type": "none"}` takes no other field.
    if parallel_tool_calls is not None and choice["type"] != "none":
        choice["disable_parallel_tool_use"] = not parallel_tool_calls
    if tool_choice is not None or parallel_tool_calls is not None:
        payload["tool_choice"] = choice


def _apply_gemini_tools(
    payload: dict,
    specs: list[dict],
    tool_choice: Any,
    parallel_tool_calls: bool | None,
) -> None:
    del parallel_tool_calls  # generateContent has no equivalent control
    if not specs:
        return
    payload["tools"] = [
        {"functionDeclarations": [_gemini_tool_schema(spec) for spec in specs]}
    ]
    named = _named_tool_choice(tool_choice)
    if named:
        config = {"mode": "ANY", "allowedFunctionNames": [named]}
    elif tool_choice in ("required", "any"):
        config = {"mode": "ANY"}
    elif tool_choice == "none":
        config = {"mode": "NONE"}
    else:
        config = {"mode": "AUTO"}
    if tool_choice is not None:
        payload["toolConfig"] = {"functionCallingConfig": config}


def _apply_responses_tools(
    payload: dict,
    specs: list[dict],
    tool_choice: Any,
    parallel_tool_calls: bool | None,
) -> None:
    if not specs:
        return
    payload["tools"] = [_responses_tool_schema(spec) for spec in specs]
    named = _named_tool_choice(tool_choice)
    if named:
        payload["tool_choice"] = {"type": "function", "name": named}
    elif tool_choice in ("auto", "none", "required"):
        payload["tool_choice"] = tool_choice
    if parallel_tool_calls is not None:
        payload["parallel_tool_calls"] = bool(parallel_tool_calls)
