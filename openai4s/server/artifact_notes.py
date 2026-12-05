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
import re
from typing import Any, Iterable, Mapping

from openai4s.server.pipeline_wrapup import declared_script
from openai4s.storage.artifacts import file_kind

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


#: H-28: the settings key that records a file as a deliverable whatever its
#: name (`Store.artifact_role_marks` reads it).
ROLE_KEY_PREFIX = "artifact_role:"

#: H-28: words a request uses for a kind of file, and that kind's suffixes.
_REQUESTED_KINDS: tuple[tuple[re.Pattern[str], tuple[str, ...]], ...] = (
    (
        re.compile(r"power\s*point|\bpptx?\b|\bslides?\b|\bdeck\b|幻灯片|演示文稿"),
        (".pptx", ".ppt", ".odp", ".key"),
    ),
    (re.compile(r"\bnotebooks?\b|\bipynb\b|笔记本"), (".ipynb",)),
    (
        re.compile(r"\bscripts?\b|\bsource code\b|脚本|源代码|代码"),
        (".py", ".r", ".sh", ".bash", ".jl", ".m", ".sql", ".js", ".ts"),
    ),
    (re.compile(r"\blogs?\b|日志"), (".log",)),
)
#: H-28: a request for every file the run wrote ("list all files").
_ALL_FILES = re.compile(
    r"\b(?:all|every)\s+(?:the\s+|of\s+the\s+)?(?:output\s+|generated\s+)?files?\b"
    r"|全部(?:的)?(?:输出)?文件|所有(?:的)?(?:输出)?文件|每个文件|逐个列出"
)


def _named_in(text: str, name: str) -> bool:
    """Whether ``text`` names the file: its path or its basename as a word."""

    base = posixpath.basename(name)
    if len(base) < 3:
        return False
    for needle in {name, base}:
        pattern = r"(?<![\w./-])" + re.escape(needle) + r"(?![\w/-]|\.\w)"
        if re.search(pattern, text, re.IGNORECASE):
            return True
    return False


def cited_or_requested(
    completion: Any,
    rows: Iterable[dict],
    *,
    request_text: str = "",
    answer_text: str = "",
    exclude: Iterable[str] = (),
) -> set[int]:
    """H-28: indices of the rows the answer cites or the user asked for.

    Cited: a completion ``deliverables`` or ``main_table`` path, or a file
    the answer text names. Requested: a file the request names, a kind of
    file it names (a PowerPoint, a notebook, the scripts, the logs), or every
    file when it asks for all of them. The ``pipeline_script`` keeps its own
    line (H-22) and is left out, as is any path in ``exclude``.
    """

    rows = list(rows)
    spec = completion if isinstance(completion, Mapping) else {}
    output = spec.get("output", completion)
    entries = completion_deliverables(completion)
    table = output.get("main_table") if isinstance(output, Mapping) else None
    if isinstance(table, Mapping) and str(table.get("path") or "").strip():
        entries.append({"path": str(table["path"]).strip()})
    picked = set(match_deliverables(entries, rows))
    request = str(request_text or "")
    # The completion's own text (summary, findings) cites files too.
    answer = (
        str(answer_text or "")
        + "\n"
        + json.dumps(output, ensure_ascii=False, default=str)
    )
    everything = bool(_ALL_FILES.search(request.lower()))
    kinds = tuple(
        suffix
        for pattern, suffixes in _REQUESTED_KINDS
        if pattern.search(request.lower())
        for suffix in suffixes
    )
    script = declared_script(output)
    skip = {_normal(path) for path in [*exclude, script or ""] if path}
    skip |= {posixpath.basename(path) for path in skip}
    for index, row in enumerate(rows):
        name = _normal(str(row.get("filename") or ""))
        if not name or name in skip or posixpath.basename(name) in skip:
            picked.discard(index)
            continue
        if (
            everything
            or name.lower().endswith(kinds or ("\0",))
            or _named_in(request, name)
            or _named_in(answer, name)
        ):
            picked.add(index)
    return picked


def mark_deliverables(store: Any, artifact_ids: Iterable[str]) -> None:
    """Record each artifact as a deliverable whatever its name (H-28)."""

    for artifact_id in artifact_ids:
        if not artifact_id:
            continue
        try:
            store.set_setting(ROLE_KEY_PREFIX + str(artifact_id), "deliverable")
        except Exception:  # noqa: BLE001 - the answer still renders
            pass


def annotate_completion_rows(
    store: Any,
    completion: Any,
    rows: Iterable[dict],
    *,
    request_text: str = "",
    answer_text: str = "",
    exclude: Iterable[str] = (),
) -> list[dict]:
    """Rows for the answer's file list, each with its ``description``. A
    description the completion gives is stored with that row's version;
    otherwise a stored one is used. H-28: a row the answer cites or the
    request asks for is recorded as a deliverable (`mark_deliverables`)."""

    rows = [dict(row) for row in rows]
    mark_deliverables(
        store,
        (
            str(rows[index].get("artifact_id") or rows[index].get("id") or "")
            for index in cited_or_requested(
                completion,
                rows,
                request_text=request_text,
                answer_text=answer_text,
                exclude=exclude,
            )
        ),
    )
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
        kind = content_kind(store, row)
        if kind:
            row["kind"] = kind
    return rows


def content_kind(store: Any, row: Mapping[str, Any]) -> str | None:
    """H-28: the row's category where its content decides it (an empty file,
    a PDF figure or document), else None and the name decides."""

    name = str(row.get("filename") or "")
    size = row.get("size_bytes")
    if size != 0 and not name.lower().endswith(".pdf"):
        return None
    version_id = row.get("version_id") or row.get("latest_version_id")
    path = row.get("snapshot_path") or row.get("path")
    if not path and version_id:
        try:
            meta = store.version_meta(str(version_id)) or {}
        except Exception:  # noqa: BLE001 - the name still decides
            meta = {}
        path = meta.get("snapshot_path") or meta.get("path")
    return file_kind(
        name,
        row.get("content_type"),
        path=path,
        size_bytes=size if isinstance(size, int) else None,
    )


__all__ = [
    "KEY_PREFIX",
    "MAX_DESCRIPTION",
    "ROLE_KEY_PREFIX",
    "annotate_completion_rows",
    "cited_or_requested",
    "content_kind",
    "clean_description",
    "completion_deliverables",
    "description",
    "mark_deliverables",
    "match_deliverables",
    "read_note",
    "with_descriptions",
    "write_note",
]
