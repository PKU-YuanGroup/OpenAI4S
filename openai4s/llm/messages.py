"""Content conversion, native-tool schemas, and history normalization."""

from __future__ import annotations

from typing import Any

from .images import image_parts_of
from .models import LLMError
from .tooling import _history_tool_call, _tool_result_object, _tool_result_text


def _is_parts(content: Any) -> bool:
    return isinstance(content, list)


def _to_openai_content(content: Any) -> Any:
    if not _is_parts(content):
        return content
    out: list[dict] = []
    for p in content:
        if p.get("type") == "text":
            out.append({"type": "text", "text": p.get("text", "")})
        elif p.get("type") == "image":
            if p.get("url"):
                url = p["url"]
            else:
                url = f"data:{p.get('mime', 'image/png')};base64,{p.get('data', '')}"
            out.append({"type": "image_url", "image_url": {"url": url}})
    return out


def _to_anthropic_content(content: Any) -> Any:
    if not _is_parts(content):
        return content
    out: list[dict] = []
    for p in content:
        if p.get("type") == "text":
            out.append({"type": "text", "text": p.get("text", "")})
        elif p.get("type") == "image":
            if p.get("url"):
                src = {"type": "url", "url": p["url"]}
            else:
                src = {
                    "type": "base64",
                    "media_type": p.get("mime", "image/png"),
                    "data": p.get("data", ""),
                }
            out.append({"type": "image", "source": src})
    return out


def _to_gemini_parts(content: Any) -> list[dict]:
    if not _is_parts(content):
        return [{"text": str(content)}]
    out: list[dict] = []
    for p in content:
        if p.get("type") == "text":
            out.append({"text": p.get("text", "")})
        elif p.get("type") == "image":
            if p.get("url"):
                out.append({"file_data": {"file_uri": p["url"]}})
            else:
                out.append(
                    {
                        "inline_data": {
                            "mime_type": p.get("mime", "image/png"),
                            "data": p.get("data", ""),
                        }
                    }
                )
    return out


def _to_responses_content(content: Any, text_type: str = "input_text") -> list[dict]:
    """Text and image parts as Responses ``input_text`` / ``input_image`` items."""
    out: list[dict] = []
    for p in content:
        if p.get("type") == "text":
            out.append({"type": text_type, "text": p.get("text", "")})
        elif p.get("type") == "image":
            url = p.get("url") or (
                f"data:{p.get('mime', 'image/png')};base64,{p.get('data', '')}"
            )
            out.append({"type": "input_image", "image_url": url})
    return out


def _openai_messages(messages: list[dict]) -> list[dict]:
    out: list[dict] = []
    # G-98: Chat Completions takes only text in a tool message, so the images
    # a tool result carries follow the whole tool batch as one user message --
    # a user message between two results of one batch is a rejected request.
    pending_images: list[dict] = []
    # A system note recorded while a tool batch is being answered (after the
    # calls, before or between their results) is held until the batch is: a
    # tool-call message not followed at once by all of its results is a
    # rejected request, as on the other wires.
    held_system: list[dict] = []
    answering_tools = False

    def close_batch() -> None:
        if pending_images:
            out.append(
                {"role": "user", "content": _to_openai_content(list(pending_images))}
            )
            pending_images.clear()
        out.extend(held_system)
        held_system.clear()

    for message in messages:
        role = message.get("role")
        if role == "tool":
            out.append(
                {
                    "role": "tool",
                    "tool_call_id": message.get("wire_id")
                    or message.get("tool_call_id"),
                    "content": _tool_result_text(message.get("content")),
                }
            )
            pending_images.extend(image_parts_of(message))
            continue
        item = {
            "role": role,
            "content": _to_openai_content(message.get("content")),
        }
        if role == "system" and answering_tools:
            held_system.append(item)
            continue
        close_batch()
        answering_tools = False
        if role == "assistant" and message.get("tool_calls"):
            answering_tools = True
            wire_calls: list[dict] = []
            for original_call in message["tool_calls"]:
                call = _history_tool_call(original_call)
                raw = call["raw_arguments"]
                wire_calls.append(
                    {
                        "id": call.get("wire_id") or call.get("id"),
                        "type": "function",
                        "function": {
                            "name": call["name"],
                            "arguments": raw,
                        },
                    }
                )
            item["tool_calls"] = wire_calls
        out.append(item)
    close_batch()
    return out


def _mid_timeline_text(content: str) -> str:
    """Mark a system message that is timeline content, not policy."""
    return f"[system] {content}"


def _mid_timeline_system(content: str) -> dict:
    return {"role": "user", "content": _mid_timeline_text(content)}


def _anthropic_messages(messages: list[dict]) -> tuple[str, list[dict]]:
    system_parts: list[str] = []
    conv: list[dict] = []
    pending_results: list[dict] = []
    # A system note recorded right after a tool batch (a stopped-turn recovery
    # note, a permission resolution) must not be emitted between the
    # assistant's tool_use and its tool_result: Anthropic rejects that request,
    # and the note is durable history, so every later turn would fail too.
    # Held from the calls on, not only once a result is pending: a note
    # recorded before the first result is inside the batch too.
    held_system: list[str] = []
    answering_tools = False

    def flush_results() -> None:
        if pending_results:
            conv.append({"role": "user", "content": list(pending_results)})
            pending_results.clear()
        conv.extend(_mid_timeline_system(text) for text in held_system)
        held_system.clear()

    for message in messages:
        role = message.get("role")
        if role == "system":
            content = message.get("content")
            if isinstance(content, str) and content:
                if not conv and not pending_results:
                    system_parts.append(content)
                elif pending_results or answering_tools:
                    held_system.append(content)
                else:
                    conv.append(_mid_timeline_system(content))
            continue
        if role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": message.get("wire_id") or message.get("tool_call_id"),
                "content": _tool_result_text(message.get("content")),
            }
            images = image_parts_of(message)
            if images:
                # G-98: a tool_result's content may hold image blocks. A text
                # block may not be empty, so an empty result text is left out.
                text = block["content"]
                block["content"] = [
                    *([{"type": "text", "text": text}] if text else []),
                    *_to_anthropic_content(images),
                ]
            if message.get("is_error"):
                block["is_error"] = True
            pending_results.append(block)
            continue

        flush_results()
        answering_tools = role == "assistant" and bool(message.get("tool_calls"))
        if role == "assistant":
            wire_state = message.get("wire_state") or {}
            raw_blocks = wire_state.get("anthropic_content")
            if isinstance(raw_blocks, list):
                content = raw_blocks
            else:
                content = []
                text = message.get("content")
                if isinstance(text, str) and text:
                    content.append({"type": "text", "text": text})
                for call in message.get("tool_calls") or ():
                    call = _history_tool_call(call)
                    content.append(
                        {
                            "type": "tool_use",
                            "id": call.get("wire_id") or call.get("id"),
                            "name": call["name"],
                            "input": call["arguments"] or {},
                        }
                    )
            conv.append({"role": "assistant", "content": content})
        else:
            conv.append(
                {
                    "role": "user",
                    "content": _to_anthropic_content(message.get("content")),
                }
            )
    flush_results()
    return "\n\n".join(system_parts), conv


# Tool-call ``provider_meta`` keys the other wires write: OpenAI Chat (and the
# legacy OpenAI-shaped history) ``type``/``index``, Anthropic ``block``, and
# Responses ``item_id`` plus the item's own ``status``.
_FOREIGN_CALL_META = frozenset({"type", "index", "block", "item_id", "status"})


def _gemini_contents(
    messages: list[dict], *, model: str = ""
) -> tuple[str, list[dict]]:
    system_parts: list[str] = []
    contents: list[dict] = []
    pending_results: list[dict] = []
    known_calls: dict[str, tuple[str, str | None]] = {}
    # Same rule as the Anthropic assembler: a functionCall must be answered by
    # its functionResponse before any other turn content.
    held_system: list[str] = []
    answering_tools = False
    # G-98: images a function result carries go as inline data in a user turn
    # right after the function responses, as the held system notes do.
    pending_images: list[dict] = []

    def mid_timeline(content: str) -> dict:
        return {"role": "user", "parts": [{"text": _mid_timeline_text(content)}]}

    def flush_results() -> None:
        if pending_results:
            contents.append({"role": "user", "parts": list(pending_results)})
            pending_results.clear()
        if pending_images:
            contents.append(
                {"role": "user", "parts": _to_gemini_parts(list(pending_images))}
            )
            pending_images.clear()
        contents.extend(mid_timeline(text) for text in held_system)
        held_system.clear()

    for message in messages:
        role = message.get("role")
        if role == "system":
            content = message.get("content")
            if isinstance(content, str) and content:
                if not contents and not pending_results:
                    system_parts.append(content)
                elif pending_results or answering_tools:
                    held_system.append(content)
                else:
                    contents.append(mid_timeline(content))
            continue
        if role == "tool":
            value = message.get("content")
            call_id = message.get("tool_call_id")
            known_name, known_wire = known_calls.get(str(call_id), ("", None))
            response = _tool_result_object(
                value, is_error=bool(message.get("is_error"))
            )
            function_response = {
                "name": message.get("name") or known_name,
                "response": response,
            }
            wire_id = message.get("wire_id") or known_wire
            if wire_id:
                function_response["id"] = wire_id
            pending_results.append({"functionResponse": function_response})
            pending_images.extend(image_parts_of(message))
            continue

        flush_results()
        answering_tools = role == "assistant" and bool(message.get("tool_calls"))
        if role == "assistant":
            normalized_calls = [
                _history_tool_call(call) for call in message.get("tool_calls") or ()
            ]
            for call in normalized_calls:
                canonical_id = call.get("id")
                if canonical_id:
                    known_calls[str(canonical_id)] = (
                        call.get("name", ""),
                        call.get("wire_id"),
                    )
            wire_state = message.get("wire_state") or {}
            raw_content = wire_state.get("gemini_content")
            if isinstance(raw_content, dict) and isinstance(
                raw_content.get("parts"), list
            ):
                contents.append(raw_content)
                continue
            parts: list[dict] = []
            text = message.get("content")
            if isinstance(text, str) and text:
                parts.append({"text": text})
            for call in normalized_calls:
                function_call = {
                    "name": call.get("name", ""),
                    "args": call.get("arguments") or {},
                }
                if call.get("wire_id"):
                    function_call["id"] = call["wire_id"]
                meta = call.get("provider_meta") or {}
                # Opaque Gemini Part metadata (notably thoughtSignature) must
                # remain on the exact part where the provider emitted it. A call
                # another wire recorded carries that wire's keys instead, which
                # are not Part fields: Gemini 400s on them, on every later turn.
                part = {
                    k: v
                    for k, v in meta.items()
                    if k != "functionCall" and k not in _FOREIGN_CALL_META
                }
                if (
                    model.lower().startswith(("gemini-3-", "gemini-3."))
                    and _FOREIGN_CALL_META.intersection(meta)
                    and not part.get("thoughtSignature")
                ):
                    # Google's documented migration marker for calls created
                    # by another model. Native Gemini parts stay untouched.
                    # https://ai.google.dev/gemini-api/docs/thought-signatures
                    part["thoughtSignature"] = "skip_thought_signature_validator"
                part["functionCall"] = function_call
                parts.append(part)
            contents.append({"role": "model", "parts": parts})
        else:
            contents.append(
                {"role": "user", "parts": _to_gemini_parts(message.get("content"))}
            )
    flush_results()
    return "\n\n".join(system_parts), contents


def _responses_input(messages: list[dict]) -> tuple[str, list[dict]]:
    instructions: list[str] = []
    items: list[dict] = []
    # Only the leading system messages are policy. One recorded later -- a
    # compaction handoff, a stopped-turn recovery note -- describes a moment in
    # the timeline; hoisted into ``instructions`` it became a standing order
    # for every later request, and each further note stacked another copy.
    # Held while a tool batch is being answered, for the same reason as the
    # Anthropic and Gemini assemblers.
    held_system: list[str] = []
    answering_tools = False
    # G-98: a function_call_output is answered with text here; the images a
    # result carries follow the outputs as one user message.
    pending_images: list[dict] = []

    def flush_images() -> None:
        if pending_images:
            items.append(
                {"role": "user", "content": _to_responses_content(pending_images)}
            )
            pending_images.clear()

    def flush_system() -> None:
        items.extend(
            {
                "role": "user",
                "content": [{"type": "input_text", "text": _mid_timeline_text(note)}],
            }
            for note in held_system
        )
        held_system.clear()

    for message in messages:
        role = message.get("role")
        text = _flatten_text(message.get("content"))
        if role == "system":
            if text:
                if not items:
                    instructions.append(text)
                else:
                    held_system.append(text)
                    if not answering_tools:
                        flush_system()
            continue
        # Open from an assistant's calls until the next message that is not
        # one of their results: a note recorded before the first result is
        # inside the batch too.
        answering_tools = role == "tool" or (
            role == "assistant" and bool(message.get("tool_calls"))
        )
        if role != "tool":
            flush_images()
            flush_system()
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.get("wire_id") or message.get("tool_call_id"),
                    "output": _tool_result_text(message.get("content")),
                }
            )
            pending_images.extend(image_parts_of(message))
            continue
        if role == "assistant":
            wire_state = message.get("wire_state") or {}
            raw_output = wire_state.get("responses_output")
            if isinstance(raw_output, list):
                items.extend(raw_output)
                continue
            calls = message.get("tool_calls") or ()
            if calls:
                if text:
                    items.append(
                        {
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": text}],
                        }
                    )
                for original_call in calls:
                    call = _history_tool_call(original_call)
                    call_id = call.get("wire_id") or call.get("id")
                    if not call_id:
                        raise LLMError(
                            "Responses tool-call history is missing a call_id"
                        )
                    item = {
                        "type": "function_call",
                        "call_id": call_id,
                        "name": call["name"],
                        "arguments": call["raw_arguments"],
                    }
                    item_id = (call.get("provider_meta") or {}).get("item_id")
                    if item_id:
                        item["id"] = item_id
                    items.append(item)
                continue
        ptype = "output_text" if role == "assistant" else "input_text"
        content = message.get("content")
        if (
            role == "user"
            and _is_parts(content)
            and any(isinstance(p, dict) and p.get("type") == "image" for p in content)
        ):
            # ``_flatten_text`` keeps only the text, so a user message's
            # images never reached this wire.
            items.append({"role": role, "content": _to_responses_content(content)})
            continue
        items.append({"role": role, "content": [{"type": ptype, "text": text}]})
    flush_images()
    flush_system()
    return "\n\n".join(instructions), items


def _flatten_text(content: Any) -> str:
    """Collapse a string-or-parts message content into plain text."""
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            p.get("text", "")
            for p in content
            if isinstance(p, dict)
            and p.get("type") in ("text", "input_text", "output_text")
        )
    return str(content)
