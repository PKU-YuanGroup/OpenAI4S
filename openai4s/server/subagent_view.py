"""H-74: what a sub-agent's own page shows, read-only.

The frame id on a delegation card was a dead label, and typing a child frame's
address opened an empty "Start a new analysis" screen with a live composer.
``GET /frames/{child}/subagent`` answers that page: the brief the parent gave
the child, the child's result as its card shows it, its Cells (the
``execution_log`` rows keyed under the child frame), the semantic steps relayed
into the parent session for it, the Artifacts the store attributes to its
frame, its own tokens and duration, and the parent session to go back to.

A frame that is not a delegated child answers ``None`` (the route's 404
``not_a_subagent_frame``) so the page stays the ordinary session view.
Everything is bounded; result text is the same projection the parent's card
already shows (``host_dispatch._delegate_child_view``), minus the interpreter
paths of its environment.
"""

from __future__ import annotations

from typing import Any, Mapping

from openai4s.host.delegation_view import PERSONA_OPENER
from openai4s.specialists import builtin_specialist

BRIEF_LIMIT = 8000
CELL_LIMIT = 200
CODE_LIMIT = 6000
OUTPUT_LIMIT = 4000
ERROR_LIMIT = 2000
STEP_LIMIT = 200
ARTIFACT_LIMIT = 100
_STEP_PAGE = 800
_STEP_PAGES = 10


def _text(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else ("" if value is None else str(value))
    return text if len(text) <= limit else text[: limit - 1] + "…"


def split_persona(text: str) -> tuple[str, str | None]:
    """The brief without a builtin specialist's persona prefix, and its name.

    The Host delegation service prepends
    ``You are acting as the specialist **NAME**.\\n<prompt>\\n\\n`` to the
    request. A builtin persona is removed exactly; any other prefix is left in
    place (the page shows what the child was given, never a guessed cut).
    """
    if not text.startswith(PERSONA_OPENER):
        return text, None
    head = text[len(PERSONA_OPENER) :]
    end = head.find("**.\n")
    if end <= 0:
        return text, None
    name = head[:end]
    profile = builtin_specialist(name)
    prompt = getattr(profile, "system_prompt", None)
    if isinstance(prompt, str):
        persona = f"{PERSONA_OPENER}{name}**.\n{prompt}\n\n"
        if text.startswith(persona):
            return text[len(persona) :], name
    return text, None


def _brief(store: Any, frame_id: str) -> tuple[str, str | None]:
    reader = getattr(store, "list_action_groups", None)
    if not callable(reader):
        return "", None
    try:
        groups = reader(frame_id, kind="user", limit=1, include_events=False)
    except Exception:  # noqa: BLE001 - a missing brief is shown as missing
        return "", None
    for group in groups or ():
        message = group.get("assistant_message") if isinstance(group, Mapping) else None
        content = message.get("content") if isinstance(message, Mapping) else None
        if isinstance(content, str) and content.strip():
            brief, specialist = split_persona(content)
            return _text(brief.strip(), BRIEF_LIMIT), specialist
    return "", None


def _child_record(store: Any, root: str, frame_id: str) -> dict[str, Any] | None:
    try:
        tree = store.delegation_tree(root) or {}
    except Exception:  # noqa: BLE001 - the page still renders without it
        return None
    for child in tree.get("children") or ():
        if isinstance(child, Mapping) and child.get("frame_id") == frame_id:
            # The tree is the browser projection (no result body); the card's
            # fields are read from the stored result and projected below.
            try:
                full = store.delegation_child_record(root, child.get("child_id"))
            except Exception:  # noqa: BLE001 - fall back to the projection
                full = None
            return dict(full) if isinstance(full, Mapping) else dict(child)
    return None


def _result_view(record: Mapping[str, Any] | None) -> dict[str, Any] | None:
    result = record.get("result") if record else None
    if not isinstance(result, Mapping):
        return None
    from openai4s.host_dispatch import _delegate_child_view

    view = _delegate_child_view(dict(result))
    environment = view.pop("environment", None)
    if isinstance(environment, Mapping) and environment.get("env_name"):
        view["env_name"] = _text(environment.get("env_name"), 80)
    for key in ("turns", "max_turns", "frame_id", "child_id"):
        view.pop(key, None)
    return view


def _cells(store: Any, frame_id: str) -> list[dict[str, Any]]:
    try:
        rows = store.list_cells(frame_id)
    except Exception:  # noqa: BLE001 - the page still renders without them
        return []
    cells: list[dict[str, Any]] = []
    for row in rows[:CELL_LIMIT]:
        cells.append(
            {
                "cell_index": row.get("cell_index"),
                "language": row.get("language") or "python",
                "status": row.get("status"),
                "code": _text(row.get("code"), CODE_LIMIT),
                "stdout": _text(row.get("stdout"), OUTPUT_LIMIT),
                "error": _text(row.get("error"), ERROR_LIMIT) or None,
                "wall_s": row.get("wall_s"),
            }
        )
    return cells


def _steps(store: Any, root: str, frame_id: str) -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = []
    for page in range(_STEP_PAGES):
        try:
            rows = store.list_steps(root, start=page * _STEP_PAGE, limit=_STEP_PAGE)
        except Exception:  # noqa: BLE001 - the page still renders without them
            return steps
        for row in rows:
            data = row.get("input")
            delegation = data.get("delegation") if isinstance(data, Mapping) else None
            if not isinstance(delegation, Mapping):
                continue
            if delegation.get("child_frame_id") != frame_id:
                continue
            steps.append(
                {
                    "step_id": row.get("step_id"),
                    "kind": row.get("kind"),
                    "title": _text(row.get("title"), 200),
                    "summary": _text(row.get("summary"), 600),
                    "status": row.get("status"),
                }
            )
            if len(steps) >= STEP_LIMIT:
                return steps
        if len(rows) < _STEP_PAGE:
            break
    return steps


def _artifacts(store: Any, frame_id: str) -> list[dict[str, Any]]:
    reader = getattr(store, "artifact_evidence_rows_for_frame", None)
    if not callable(reader):
        return []
    try:
        rows = reader(frame_id, limit=ARTIFACT_LIMIT) or {}
    except Exception:  # noqa: BLE001 - the page still renders without them
        return []
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for version in rows.get("versions") or ():
        artifact_id = version.get("artifact_id")
        if not artifact_id or artifact_id in seen:
            continue
        seen.add(artifact_id)
        out.append(
            {
                "artifact_id": artifact_id,
                "version_id": version.get("version_id"),
                "filename": _text(version.get("filename"), 200),
                "size_bytes": version.get("size_bytes"),
                "content_type": version.get("content_type"),
            }
        )
    return out


def subagent_view(store: Any, frame_id: str) -> dict[str, Any] | None:
    """The child page's payload, or None when ``frame_id`` is not a child."""

    frame = store.get_frame(frame_id)
    if not frame or frame.get("kind") != "delegate" or not frame.get("parent_id"):
        return None
    parent_id = str(frame["parent_id"])
    parent = store.get_frame(parent_id) or {}
    root = str(frame.get("root_frame_id") or parent.get("root_frame_id") or parent_id)
    record = _child_record(store, root, frame_id)
    result = _result_view(record)
    brief, specialist = _brief(store, frame_id)
    started = record.get("started_at") if record else None
    finished = record.get("finished_at") if record else None
    duration = None
    if isinstance(started, (int, float)) and isinstance(finished, (int, float)):
        duration = round(max(0.0, float(finished) - float(started)), 1)
    title = (
        (result or {}).get("title")
        or frame.get("task_summary")
        or frame.get("name")
        or frame_id
    )
    return {
        "frame_id": frame_id,
        "project_id": frame.get("project_id"),
        "root_frame_id": root,
        "title": _text(title, 200),
        "role": (result or {}).get("role") or specialist,
        "status": (record or {}).get("status") or frame.get("status"),
        "task_status": (record or {}).get("task_status"),
        "parent": {
            "frame_id": parent_id,
            "title": _text(parent.get("task_summary") or parent.get("name") or "", 200),
            "is_session": parent_id == root,
        },
        "brief": brief,
        "result": result,
        "usage": {
            "input_tokens": int(frame.get("input_tokens") or 0),
            "output_tokens": int(frame.get("output_tokens") or 0),
        },
        "duration_s": duration,
        "cells": _cells(store, frame_id),
        "steps": _steps(store, root, frame_id),
        "artifacts": _artifacts(store, frame_id),
    }


__all__ = ["split_persona", "subagent_view"]
