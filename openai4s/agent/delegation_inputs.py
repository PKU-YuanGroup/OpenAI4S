"""H-77: files a delegation brief attaches, by hash, and what the child did with them.

Three children told to "run the same script" each got a text brief; nothing
showed that they ran the same bytes. A ``delegate`` call (or one fan-out item)
may now name ``inputs``: workspace-relative files (a script, a data table).
Before any child starts, the runner hashes each one once (``resolve_inputs``)
and the brief lists them with their sha256 and the rule: use them as given,
never edit them, and report any departure in a ``deviations`` list instead.
When the child ends, the runner hashes them again where the child ran
(``check_inputs``) -- measured by the runner, never taken from the child --
and keeps what the child declared (``declared_deviations``). For a fan-out,
``compare_inputs`` says whether every child had the same bytes, unchanged.

Stdlib only; every function is pure apart from reading the named files.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any, Mapping, Sequence

#: Files one delegation may attach.
INPUT_LIMIT = 20
#: Declared deviations kept per child, and characters per deviation.
DEVIATION_LIMIT = 20
DEVIATION_CHARS = 300


class InputError(ValueError):
    """An attached input cannot be hashed where the child will run."""


def _sha256(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
    return digest.hexdigest(), size


def _entries(raw: Any) -> list[Any]:
    if isinstance(raw, (str, Mapping)):
        return [raw]
    if isinstance(raw, (list, tuple)):
        return list(raw)
    raise InputError("inputs must be a list of workspace-relative file paths")


def resolve_inputs(raw: Any, workspace: str | os.PathLike[str] | None) -> list[dict]:
    """Hash each attached file once, before any child runs.

    Each entry is a path string or ``{"path": …}``, relative to the working
    directory the children share (an absolute path must lie inside it). A
    path outside it, a directory, or a missing file is refused: a brief that
    promises bytes it cannot name would make the later comparison a fiction.
    """

    entries = _entries(raw)
    if len(entries) > INPUT_LIMIT:
        raise InputError(f"at most {INPUT_LIMIT} inputs may be attached")
    root = Path(workspace or os.getcwd()).resolve()
    resolved: list[dict] = []
    seen: set[str] = set()
    for entry in entries:
        name = entry.get("path") if isinstance(entry, Mapping) else entry
        if not isinstance(name, str) or not name.strip():
            raise InputError("each input must name a file path")
        candidate = (root / name.strip()).resolve()
        try:
            relative = candidate.relative_to(root).as_posix()
        except ValueError as error:
            raise InputError(
                f"input {name!r} is outside the working directory"
            ) from error
        if not candidate.is_file():
            raise InputError(f"input {name!r} is not a file in the working directory")
        if relative in seen:
            continue
        seen.add(relative)
        try:
            digest, size = _sha256(candidate)
        except OSError as error:
            raise InputError(f"input {name!r} cannot be read: {error}") from error
        resolved.append({"path": relative, "sha256": digest, "bytes": size})
    return resolved


def inputs_brief(inputs: Sequence[Mapping[str, Any]]) -> str:
    """The section a child's first message gets for its attached inputs."""

    lines = ["Attached inputs (the parent recorded these exact bytes):"]
    for item in inputs:
        lines.append(
            f"- {item['path']} (sha256 {item['sha256']}, {item['bytes']} bytes)"
        )
    lines.append(
        "Use these files exactly as given: do not edit, rewrite or regenerate "
        "them, and do not run a modified copy. If something has to differ from "
        "them or from this brief, leave the files unchanged and report it in a "
        "`deviations` list in the output you submit (`deviations: []` when "
        "there are none). The runner re-checks the hashes when you finish."
    )
    return "\n".join(lines)


def check_inputs(
    inputs: Sequence[Mapping[str, Any]], workspace: str | os.PathLike[str] | None
) -> list[dict]:
    """Hash each attached file again where the child ran, after it finished."""

    root = Path(workspace or os.getcwd())
    checked: list[dict] = []
    for item in inputs:
        expected = str(item.get("sha256") or "")
        row = {
            "path": str(item.get("path") or ""),
            "sha256": expected,
            "bytes": item.get("bytes"),
        }
        target = root / row["path"]
        try:
            after, _size = _sha256(target) if target.is_file() else (None, 0)
        except OSError:
            after = None
        row["sha256_after"] = after
        row["unchanged"] = after is not None and after == expected
        checked.append(row)
    return checked


def declared_deviations(output: Any) -> list[str] | None:
    """What the child said it did differently; None when it said nothing.

    ``[]`` is a declaration ("no deviations"), distinct from silence.
    """

    if not isinstance(output, Mapping) or "deviations" not in output:
        return None
    value = output.get("deviations")
    if value is None:
        return []
    if isinstance(value, str):
        items: list[Any] = [value]
    elif isinstance(value, (list, tuple)):
        items = list(value)
    else:
        items = [value]
    kept = [" ".join(str(item).split())[:DEVIATION_CHARS] for item in items]
    return [item for item in kept if item][:DEVIATION_LIMIT]


def compare_inputs(results: Sequence[Any]) -> dict | None:
    """Across one call's children: the same bytes, unchanged, in every one?

    None when no child carries an input check. ``same_bytes`` is true only
    when every child that was given a file was given the same hash and left
    it unchanged; ``deviations`` counts the children that declared one and
    ``silent`` those that were given inputs and declared nothing.
    """

    by_path: dict[str, list[Mapping[str, Any]]] = {}
    checked = 0
    deviating = 0
    silent = 0
    for result in results:
        if not isinstance(result, Mapping):
            continue
        rows = result.get("inputs")
        if not isinstance(rows, list) or not rows:
            continue
        checked += 1
        for row in rows:
            if isinstance(row, Mapping) and row.get("path"):
                by_path.setdefault(str(row["path"]), []).append(row)
        declared = result.get("deviations")
        if declared is None:
            silent += 1
        elif declared:
            deviating += 1
    if not checked:
        return None
    files = []
    for path, rows in by_path.items():
        hashes = {str(row.get("sha256") or "") for row in rows}
        unchanged = sum(1 for row in rows if row.get("unchanged") is True)
        files.append(
            {
                "path": path,
                "sha256": next(iter(hashes)) if len(hashes) == 1 else None,
                "children": len(rows),
                "unchanged": unchanged,
                "same": len(hashes) == 1 and unchanged == len(rows),
            }
        )
    return {
        "children": checked,
        "files": files,
        "same_bytes": all(item["same"] for item in files),
        "deviations": deviating,
        "silent": silent,
    }


__all__ = [
    "INPUT_LIMIT",
    "InputError",
    "check_inputs",
    "compare_inputs",
    "declared_deviations",
    "inputs_brief",
    "resolve_inputs",
]
