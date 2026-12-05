"""What a person calls a delegated child, and the delegation step's begin view.

G-67/G-68: a fan-out of three children was titled by the raw head of its spec
(``Sub-agent · [{"name": "GENERAL", "request": "…``) and every child was
named by its role, so all three read ``GENERAL``. A child now has a *title* --
the ``title`` the delegation spec gave it, else a label-like ``name`` that is
not a specialist, else the first words of its task -- and a *role*, the
specialist it was delegated to (``GENERAL``, ``SCOUT``, …), which the card
shows as a secondary badge. Titles are de-duplicated within one fan-out so
two children are never shown under one name.

Pure functions on a spec: the dispatcher's step projection and the delegation
runtime compute the same titles from the same input, so the card's names
match the children that later report under them.
"""

from __future__ import annotations

import json
import re
from typing import Any, Mapping, Sequence

from openai4s.specialists import builtin_specialist, canonical_specialist_name

#: Longest title shown for one child.
TITLE_LIMIT = 60
#: Longest pretty-printed spec kept on the step card's details block.
SPEC_PREVIEW_LIMIT = 4000
#: How a specialist persona prefix starts (`host.delegation.DelegationService`).
PERSONA_OPENER = "You are acting as the specialist **"

#: A sentence ends at ``.``/``!``/``?`` followed by a space (``rho=0.5`` is not
#: an end) or at a CJK full stop, a semicolon or a newline.
_SENTENCE_END = re.compile(r"[.!?](?=\s|$)|[。！？;；\n]")
#: A persona or instruction opener that names the child, not its task
#: ("You are the sub-task executor of …", "你是模拟研究的子任务执行者"). The
#: first sentence of such a request is the same for every child of a fan-out.
_PREAMBLE = re.compile(
    r"^\s*(?:you\s+are\b|you're\b|act\s+as\b|as\s+an?\b|你是|您是|作为|你作为)",
    re.IGNORECASE,
)


def _clean(text: Any) -> str:
    return " ".join(str(text or "").split())


def _lines(text: Any) -> str:
    """Whitespace collapsed within each line, line breaks kept."""
    return "\n".join(
        " ".join(line.split()) for line in str(text or "").splitlines() if line.strip()
    )


def role_of(spec: Mapping[str, Any]) -> str | None:
    """The specialist a child was delegated to, or None for a generic child.

    ``_role`` is set by the Host delegation service when the call's name
    resolved to a stored or builtin specialist; otherwise a builtin name on
    the spec (a fan-out item may carry its own) is recognised directly. Any
    other ``name`` is a label, not a role.
    """
    marked = spec.get("_role")
    if isinstance(marked, str) and marked.strip():
        return marked.strip()[:80]
    raw = spec.get("specialist") or spec.get("name")
    if not isinstance(raw, str) or not raw.strip():
        return None
    canonical = canonical_specialist_name(raw)
    return canonical if builtin_specialist(canonical) is not None else None


def task_text(spec: Mapping[str, Any]) -> str:
    """The words of a child's task, without a specialist persona prefix."""
    persona = spec.get("_persona_chars")
    for key in ("task", "request", "prompt"):
        value = spec.get(key)
        if isinstance(value, Mapping):
            value = value.get("task") or value.get("request") or value.get("prompt")
        if not isinstance(value, str) or not value.strip():
            continue
        # The Host service prepends a named specialist's persona to whichever
        # field carries the request (`host.delegation._with_persona`).
        if (
            type(persona) is int
            and 0 < persona < len(value)
            and value.startswith(PERSONA_OPENER)
        ):
            value = value[persona:]
        return _lines(value)
    return ""


def _shorten(text: str, limit: int = TITLE_LIMIT) -> str:
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space >= limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,，、") + "…"


def _first_words(text: str) -> str:
    """The first clause of a task that is about the task, bounded."""
    clauses = [_clean(part) for part in _SENTENCE_END.split(text) if part.strip()]
    for clause in clauses:
        if not _PREAMBLE.match(clause):
            return _shorten(clause)
    return _shorten(clauses[0]) if clauses else ""


def title_of(spec: Mapping[str, Any]) -> str:
    """The name one child is shown under (may be ``""`` for an empty task)."""
    explicit = spec.get("title")
    if isinstance(explicit, str) and explicit.strip():
        return _shorten(_clean(explicit))
    name = spec.get("name")
    if isinstance(name, str) and name.strip() and role_of(spec) is None:
        return _shorten(_clean(name))
    return _first_words(task_text(spec))


def titles_for(specs: Sequence[Mapping[str, Any]]) -> list[str]:
    """Titles for the children of one call, distinct within it.

    A repeated title gets ``· 1``, ``· 2``… in call order, so a fan-out whose
    requests all open with the same sentence still names each child apart.
    """
    titles = [title_of(spec) for spec in specs]
    counts: dict[str, int] = {}
    for title in titles:
        counts[title] = counts.get(title, 0) + 1
    seen: dict[str, int] = {}
    out: list[str] = []
    for title in titles:
        if title and counts[title] > 1:
            seen[title] = seen.get(title, 0) + 1
            out.append(f"{title} · {seen[title]}")
        else:
            out.append(title)
    return out


def item_specs(spec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The per-child specs one ``delegate`` call names, before normalization.

    Mirrors the runtime's ``_normalize_item`` closely enough for naming: a
    fan-out item inherits the call's ``name``/``task``/persona marks, and its
    own keys win.
    """
    inherited = {
        key: spec[key]
        for key in ("name", "specialist", "task", "_role", "_persona_chars")
        if spec.get(key) is not None
    }
    request = spec.get("request")
    items = request if isinstance(request, list) else [request]
    out: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, Mapping):
            merged = dict(inherited)
            merged.update({k: v for k, v in item.items() if v is not None})
            out.append(merged)
        else:
            out.append({**inherited, "request": item})
    if not isinstance(request, list) and spec.get("title") is not None:
        out[0]["title"] = spec.get("title")
    return out


def _spec_preview(spec: Mapping[str, Any]) -> str:
    shown = {
        key: value
        for key, value in spec.items()
        if not str(key).startswith("_") and value is not None and key != "wait"
    }
    try:
        text = json.dumps(shown, ensure_ascii=False, indent=2, default=str)
    except (TypeError, ValueError):
        text = str(shown)
    if len(text) > SPEC_PREVIEW_LIMIT:
        text = text[: SPEC_PREVIEW_LIMIT - 1] + "…"
    return text


def step_input(spec: Mapping[str, Any], *, short: Any) -> dict[str, Any]:
    """The delegation step card's begin input.

    ``children`` names every child the call starts (title and role), which is
    what the card is titled by; ``spec`` is the whole call pretty-printed for
    the card's details block. ``request`` keeps its former meaning for a
    single text request (older readers title a card from it) and is empty for
    a fan-out, whose raw head was the title G-67 replaced.
    """
    items = item_specs(spec)
    titles = titles_for(items)
    children = [
        {"title": title, "role": role_of(item)} for title, item in zip(titles, items)
    ]
    request = spec.get("request")
    name = spec.get("specialist") or spec.get("name") or "sub-agent"
    return {
        "specialist": name,
        "request": short(request, 400) if isinstance(request, str) else "",
        "children": children[:48],
        "spec": _spec_preview(spec),
    }


__all__ = [
    "SPEC_PREVIEW_LIMIT",
    "TITLE_LIMIT",
    "item_specs",
    "role_of",
    "step_input",
    "task_text",
    "title_of",
    "titles_for",
]
