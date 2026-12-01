"""G-105: a one-line description per delivered file, kept with its version.

The answer listed delivered files by name only ("ic50_results.csv"), so a
reader had to open each to learn what it held. A description now comes from
the completion (``finalize_response``'s ``deliverables``, or the same key in a
``host.submit_output`` output) or from ``host.save_artifact(...,
description=...)``. It is stored with the exact Artifact version in the
settings table (``artifact_note:<version_id>``) -- no migration -- and shown
after the file's link in the answer and under its name in the Files panel.
"""

from __future__ import annotations

import json
import posixpath
from typing import Any, Iterable, Mapping

KEY_PREFIX = "artifact_note:"
MAX_DESCRIPTION = 200


def _key(version_id: str) -> str:
    return KEY_PREFIX + str(version_id)


def clean_description(value: Any) -> str:
    """One line, at most :data:`MAX_DESCRIPTION` characters; "" for nothing."""

    text = " ".join(str(value or "").split())
    if len(text) > MAX_DESCRIPTION:
        text = text[: MAX_DESCRIPTION - 1].rstrip() + "…"
    return text


def read_note(store: Any, version_id: str | None) -> dict[str, Any]:
    if not version_id:
        return {}
    try:
        raw = store.get_setting(_key(version_id))
    except Exception:  # noqa: BLE001 - a note is decoration, never a failure
        return {}
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def description(store: Any, version_id: str | None) -> str:
    return clean_description(read_note(store, version_id).get("description"))


def write_note(store: Any, version_id: str, **fields: Any) -> None:
    """Merge ``fields`` into the version's note (``description`` is cleaned)."""

    note = read_note(store, version_id)
    for name, value in fields.items():
        if name == "description":
            value = clean_description(value)
            if not value:
                continue
        note[name] = value
    if note:
        store.set_setting(_key(version_id), json.dumps(note, ensure_ascii=False))


def with_descriptions(store: Any, rows: Iterable[dict]) -> list[dict]:
    """Copy the Files panel's rows, adding ``description`` where one is kept."""

    out: list[dict] = []
    for row in rows:
        text = description(store, row.get("version_id") or row.get("latest_version_id"))
        out.append({**row, "description": text} if text else row)
    return out


def completion_deliverables(completion: Any) -> list[dict[str, Any]]:
    """The ``deliverables`` entries of a completion's output, re-typed."""

    spec = completion if isinstance(completion, Mapping) else {}
    output = spec.get("output", completion)
    raw = output.get("deliverables") if isinstance(output, Mapping) else None
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, Any]] = []
    for item in raw[:100]:
        if not isinstance(item, Mapping):
            continue
        path = str(item.get("path") or "").strip()
        if not path:
            continue
        entry: dict[str, Any] = {"path": path}
        text = clean_description(item.get("description"))
        if text:
            entry["description"] = text
        if isinstance(item.get("primary"), bool):
            # G-106: the model's mark of a file the answer leads with.
            entry["primary"] = item["primary"]
        entries.append(entry)
    return entries


def _normal(path: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return posixpath.normpath(text) if text else ""


def match_deliverables(
    entries: list[dict[str, Any]], rows: Iterable[dict]
) -> dict[int, dict[str, Any]]:
    """``row index -> entry``: by exact path, id or version id, else by a
    basename that names exactly one row."""

    rows = list(rows)
    by_path: dict[str, int] = {}
    by_base: dict[str, list[int]] = {}
    by_id: dict[str, int] = {}
    for index, row in enumerate(rows):
        name = _normal(str(row.get("filename") or ""))
        if name:
            by_path.setdefault(name, index)
            by_base.setdefault(posixpath.basename(name), []).append(index)
        for key in ("artifact_id", "id", "version_id", "latest_version_id"):
            if row.get(key):
                by_id.setdefault(str(row[key]), index)
    matched: dict[int, dict[str, Any]] = {}
    for entry in entries:
        path = _normal(entry["path"])
        index = by_path.get(path)
        if index is None:
            index = by_id.get(entry["path"])
        if index is None:
            candidates = by_base.get(posixpath.basename(path), [])
            index = candidates[0] if len(candidates) == 1 else None
        if index is not None and index not in matched:
            matched[index] = entry
    return matched


def annotate_completion_rows(
    store: Any, completion: Any, rows: Iterable[dict]
) -> list[dict]:
    """Rows for the answer's file list, each with its ``description``. A
    description the completion gives is stored with that row's version;
    otherwise a stored one is used."""

    rows = [dict(row) for row in rows]
    matched = match_deliverables(completion_deliverables(completion), rows)
    for index, row in enumerate(rows):
        version_id = row.get("version_id") or row.get("latest_version_id")
        entry = matched.get(index) or {}
        text = entry.get("description") or ""
        if text and version_id:
            try:
                write_note(store, str(version_id), description=text)
            except Exception:  # noqa: BLE001 - the answer still renders
                pass
        text = text or description(store, version_id)
        if text:
            row["description"] = text
        if "primary" in entry:
            row["primary"] = entry["primary"]
    return rows


__all__ = [
    "KEY_PREFIX",
    "MAX_DESCRIPTION",
    "annotate_completion_rows",
    "clean_description",
    "completion_deliverables",
    "description",
    "match_deliverables",
    "read_note",
    "with_descriptions",
    "write_note",
]
