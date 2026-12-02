"""Read-only evidence access for the Reviewer's tools (H-7).

The automatic Reviewer was one model call with no tools: whatever its packet
left out, it could only report as "no evidence". These tools let it fetch
what the packet cut, by itself and bounded:

- ``list_cells`` / ``read_cell``: the session's execution record, by Cell
  index, any field, with offset + limit;
- ``list_files`` / ``read_file``: the session's Artifacts and the text files
  of its workspace, with offset + limit.

Every tool reads; none writes, executes or opens a connection. The Cell
record is the list the review was built from (no second query), Artifacts
are this session's only, workspace paths must resolve inside the workspace,
dot-files are not listed or read, and a file is opened non-blocking and read
only when it is a regular file. A tool never raises: a refusal is an
``{"error": ...}`` result the model can read.

Bounded: ``OPENAI4S_REVIEW_MAX_STEPS`` model rounds with tool calls (default
4; 0 turns the tools off) and ``OPENAI4S_REVIEW_DEADLINE_S`` seconds before
the Reviewer must answer from what it has (default 180).
"""

from __future__ import annotations

import errno
import json
import os
import stat
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from openai4s.server.artifacts import open_workspace_file

REVIEW_MAX_STEPS_ENV = "OPENAI4S_REVIEW_MAX_STEPS"
REVIEW_DEADLINE_ENV = "OPENAI4S_REVIEW_DEADLINE_S"
DEFAULT_MAX_STEPS = 4
DEFAULT_DEADLINE_S = 180.0
_MAX_STEPS_LIMIT = 16
_DEADLINE_LIMIT_S = 1_800.0

#: One read returns at most this many characters (Cells) or bytes (files).
MAX_READ = 12_000
DEFAULT_READ = 4_000
_MAX_LISTED_FILES = 2_000
_SKIPPED_DIRS = frozenset({"__pycache__", "node_modules"})
_FIELDS = ("source", "stdout", "stderr", "error")
_READ_FLAGS = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)


def review_tool_budget(
    environ: Mapping[str, str] | None = None,
) -> tuple[int, float]:
    """``(max_steps, deadline_s)`` from the environment, clamped."""

    env = os.environ if environ is None else environ
    try:
        steps = int(str(env.get(REVIEW_MAX_STEPS_ENV, "")).strip() or DEFAULT_MAX_STEPS)
    except ValueError:
        steps = DEFAULT_MAX_STEPS
    try:
        deadline = float(
            str(env.get(REVIEW_DEADLINE_ENV, "")).strip() or DEFAULT_DEADLINE_S
        )
    except ValueError:
        deadline = DEFAULT_DEADLINE_S
    if deadline != deadline:  # NaN
        deadline = DEFAULT_DEADLINE_S
    return (
        max(0, min(_MAX_STEPS_LIMIT, steps)),
        max(1.0, min(_DEADLINE_LIMIT_S, deadline)),
    )


def _int_arg(
    arguments: Mapping[str, Any], key: str, default: int, low: int, high: int
) -> int:
    value = arguments.get(key, default)
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_cells",
        "description": (
            "List this session's code Cells, oldest first: index, turn "
            "('earlier' or 'this'), status, duration, first and last output line, "
            "files written; a background job's record is marked background_job."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "read_cell",
        "description": (
            "Read one field of one Cell by its index: its source code, stdout, "
            "stderr or error, from a character offset. Use it for what the "
            "packet shows only in part (execution_overview.trimmed)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "cell_index": {"type": "integer"},
                "field": {"type": "string", "enum": list(_FIELDS)},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_READ},
            },
            "required": ["cell_index"],
            "additionalProperties": False,
        },
    },
    {
        "name": "list_files",
        "description": (
            "List this session's saved Artifacts (id, filename, type, size) and "
            "the files in its workspace (path relative to the workspace, size)."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "read_file",
        "description": (
            "Read a text file: an Artifact of this session by artifact_id, or a "
            "workspace file by its relative path, from a byte offset. Binary "
            "files are refused."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "artifact_id": {"type": "string"},
                "path": {"type": "string"},
                "offset": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": MAX_READ},
            },
            "additionalProperties": False,
        },
    },
]


class ReviewReader:
    """The Reviewer's read-only tools over one session's evidence."""

    def __init__(
        self,
        *,
        cells: Iterable[Mapping[str, Any]],
        artifacts: Iterable[Mapping[str, Any]] = (),
        resolve_artifact_path: Callable[[str], str | None] | None = None,
        workspace: Path | str | None = None,
        max_steps: int = DEFAULT_MAX_STEPS,
        deadline_s: float = DEFAULT_DEADLINE_S,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self.cells = [dict(cell) for cell in cells if isinstance(cell, Mapping)]
        self.artifacts = [
            dict(item)
            for item in artifacts
            if isinstance(item, Mapping) and (item.get("artifact_id") or item.get("id"))
        ]
        self._resolve_artifact_path = resolve_artifact_path
        root = Path(workspace) if workspace else None
        #: The workspace as the caller spelled it (R1-REV-2): a recorded
        #: path may use this spelling rather than the resolved one.
        self._workspace_given = Path(os.path.abspath(root)) if root else None
        try:
            self.workspace = root.resolve(strict=True) if root else None
        except OSError:
            self.workspace = None
        if self.workspace is not None and not self.workspace.is_dir():
            self.workspace = None
        self.max_steps = max_steps
        self.deadline_s = deadline_s
        self._should_stop = should_stop

    def should_stop(self) -> bool:
        try:
            return bool(self._should_stop and self._should_stop())
        except Exception:  # noqa: BLE001 - a broken probe never stops a review
            return False

    @staticmethod
    def tool_specs() -> list[dict[str, Any]]:
        return [json.loads(json.dumps(spec)) for spec in TOOL_SPECS]

    def call(self, name: str, arguments: Mapping[str, Any] | None) -> str:
        """Run one tool; always a JSON text, never an exception."""

        args = dict(arguments or {})
        handlers = {
            "list_cells": self.list_cells,
            "read_cell": self.read_cell,
            "list_files": self.list_files,
            "read_file": self.read_file,
        }
        handler = handlers.get(str(name or ""))
        try:
            result = (
                handler(args)
                if handler is not None
                else {"error": f"unknown tool {name!r}; tools: {sorted(handlers)}"}
            )
        except Exception as error:  # noqa: BLE001 - a tool answers, never raises
            result = {"error": f"{type(error).__name__}: {str(error)[:300]}"}
        return json.dumps(result, ensure_ascii=False, default=str)

    # --- Cells -------------------------------------------------------------
    def _line(self, value: Any, *, last: bool = False) -> str:
        lines = [line.strip() for line in str(value or "").splitlines() if line.strip()]
        if not lines:
            return ""
        return (lines[-1] if last else lines[0])[:200]

    def list_cells(self, args: Mapping[str, Any]) -> dict[str, Any]:
        offset = _int_arg(args, "offset", 0, 0, 1_000_000)
        limit = _int_arg(args, "limit", 50, 1, 100)
        page = []
        for cell in self.cells[offset : offset + limit]:
            output = cell.get("stdout") or cell.get("error") or cell.get("stderr")
            entry = {
                "cell": cell.get("cell_index"),
                "turn": cell.get("turn") or "this",
                "status": cell.get("status"),
                "first": self._line(output),
                "last": self._line(output, last=True),
                "files_written": list(cell.get("files_written") or [])[:6],
            }
            if cell.get("wall_s") is not None:
                entry["wall_s"] = cell.get("wall_s")
            # R1-RUN-5: a background job's record is not a Cell's.
            if isinstance(cell.get("background_job"), dict):
                entry["background_job"] = dict(cell["background_job"])
            page.append(entry)
        end = offset + len(page)
        return {
            "total": len(self.cells),
            "offset": offset,
            "next_offset": end if end < len(self.cells) else None,
            "cells": page,
        }

    def read_cell(self, args: Mapping[str, Any]) -> dict[str, Any]:
        try:
            index = int(args.get("cell_index"))
        except (TypeError, ValueError):
            return {"error": "cell_index must be an integer"}
        field = str(args.get("field") or "stdout")
        if field not in _FIELDS:
            return {"error": f"field must be one of {list(_FIELDS)}"}
        matches = [cell for cell in self.cells if _same_index(cell, index)]
        if not matches:
            return {"error": f"no Cell {index} in this session"}
        text = str(matches[-1].get(field) or "")
        offset = _int_arg(args, "offset", 0, 0, max(0, len(text)))
        limit = _int_arg(args, "limit", DEFAULT_READ, 1, MAX_READ)
        end = min(len(text), offset + limit)
        result = {
            "cell_index": index,
            "field": field,
            "chars": len(text),
            "offset": offset,
            "next_offset": end if end < len(text) else None,
            "text": text[offset:end],
        }
        if len(matches) > 1:
            result["note"] = (
                f"{len(matches)} records share this index; the latest is shown"
            )
        if isinstance(matches[-1].get("background_job"), dict):
            result["background_job"] = dict(matches[-1]["background_job"])
        return result

    # --- Files -------------------------------------------------------------
    def _artifact(self, artifact_id: str) -> dict[str, Any] | None:
        return next(
            (
                item
                for item in self.artifacts
                if str(item.get("artifact_id") or item.get("id")) == artifact_id
            ),
            None,
        )

    def _workspace_files(self) -> list[dict[str, Any]]:
        if self.workspace is None:
            return []
        found: list[dict[str, Any]] = []
        for directory, dirnames, filenames in os.walk(self.workspace):
            dirnames[:] = sorted(
                name
                for name in dirnames
                if not name.startswith(".") and name not in _SKIPPED_DIRS
            )
            for filename in sorted(filenames):
                if filename.startswith("."):
                    continue
                path = Path(directory) / filename
                try:
                    info = path.lstat()
                except OSError:
                    continue
                if not stat.S_ISREG(info.st_mode):
                    continue
                found.append(
                    {
                        "path": path.relative_to(self.workspace).as_posix(),
                        "size_bytes": info.st_size,
                    }
                )
                if len(found) >= _MAX_LISTED_FILES:
                    return found
        return found

    def list_files(self, args: Mapping[str, Any]) -> dict[str, Any]:
        offset = _int_arg(args, "offset", 0, 0, 1_000_000)
        limit = _int_arg(args, "limit", 100, 1, 200)
        entries: list[dict[str, Any]] = [
            {
                "artifact_id": str(item.get("artifact_id") or item.get("id")),
                "filename": item.get("filename"),
                "content_type": item.get("content_type"),
                "size_bytes": item.get("size_bytes"),
            }
            for item in self.artifacts
        ]
        entries += self._workspace_files()
        page = entries[offset : offset + limit]
        end = offset + len(page)
        return {
            "total": len(entries),
            "offset": offset,
            "next_offset": end if end < len(entries) else None,
            "files": page,
        }

    def _workspace_path(self, raw: str) -> Path | str:
        if self.workspace is None:
            return "this session has no workspace on this machine"
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.workspace / candidate
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            return f"no file {raw!r} in the session workspace"
        try:
            relative = resolved.relative_to(self.workspace)
        except ValueError:
            return "only files inside the session workspace can be read"
        if any(part.startswith(".") for part in relative.parts):
            return "hidden files are not readable by the Reviewer"
        return resolved

    def _leaves_workspace(self, recorded: Path) -> bool:
        if self.workspace is None:
            return False
        return leaves_workspace(recorded, self._workspace_given)

    def read_file(self, args: Mapping[str, Any]) -> dict[str, Any]:
        artifact_id = str(args.get("artifact_id") or "").strip()
        raw_path = str(args.get("path") or "").strip()
        label: str
        if artifact_id:
            artifact = self._artifact(artifact_id)
            if artifact is None:
                return {"error": f"no Artifact {artifact_id!r} in this session"}
            path_text = artifact.get("path") or (
                self._resolve_artifact_path(artifact_id)
                if self._resolve_artifact_path is not None
                else None
            )
            if not path_text:
                return {"error": "this Artifact's file is not on this machine"}
            target: Path | str = Path(str(path_text))
            label = str(artifact.get("filename") or artifact_id)
        elif raw_path:
            target = self._workspace_path(raw_path)
            if isinstance(target, str):
                artifact = next(
                    (
                        item
                        for item in self.artifacts
                        if str(item.get("filename") or "") == raw_path
                    ),
                    None,
                )
                if artifact is None:
                    return {"error": target}
                return self.read_file(
                    {
                        **dict(args),
                        "artifact_id": str(
                            artifact.get("artifact_id") or artifact.get("id")
                        ),
                        "path": "",
                    }
                )
            label = raw_path
        else:
            return {"error": "give artifact_id or path"}
        offset = _int_arg(args, "offset", 0, 0, 1 << 40)
        limit = _int_arg(args, "limit", DEFAULT_READ, 1, MAX_READ)
        try:
            # R1-ART-14: open first and decide on what was opened.
            descriptor = open_for_review(
                target, self._workspace_given if self.workspace is not None else None
            )
        except OSError as error:
            return {"error": f"cannot open {label!r}: {error.strerror or error}"}
        if descriptor is None:
            return {
                "error": f"{label!r} now points outside the session "
                "workspace; it is not read"
            }
        try:
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                return {"error": f"{label!r} is not a regular file"}
            os.lseek(descriptor, offset, os.SEEK_SET)
            data = os.read(descriptor, limit)
        finally:
            os.close(descriptor)
        if b"\x00" in data:
            return {
                "error": f"{label!r} is a binary file; it cannot be read as text",
                "size_bytes": info.st_size,
            }
        end = offset + len(data)
        return {
            "file": label,
            "size_bytes": info.st_size,
            "offset": offset,
            "next_offset": end if end < info.st_size else None,
            "text": data.decode("utf-8", errors="replace"),
        }


def leaves_workspace(recorded: Path | str | None, workspace: Path | str | None) -> bool:
    """A recorded Artifact path inside ``workspace`` that now resolves outside it.

    R1-REV-2 / R1-REV-5: a Cell can replace a saved file, or a directory
    above it, with a symlink; the Reviewer reads in the daemon, outside the
    kernel sandbox, so it must not follow one out. ``O_NOFOLLOW`` guards only
    the last component. A path outside the workspace is a version snapshot in
    daemon storage, which no Cell writes, and is read as before. The one rule
    both Reviewer readers (``read_file`` and the packet's excerpt) apply.
    """

    if not recorded or not workspace:
        return False
    given = Path(os.path.abspath(workspace))
    try:
        root = given.resolve(strict=True)
    except (OSError, RuntimeError):
        return False
    absolute = Path(os.path.abspath(recorded))
    # A recorded path may use the caller's spelling rather than the resolved one.
    if not (absolute.is_relative_to(root) or absolute.is_relative_to(given)):
        return False
    try:
        resolved = absolute.resolve(strict=True)
    except (OSError, RuntimeError):
        return False  # nothing there to read; the open says so
    return not resolved.is_relative_to(root)


def open_for_review(recorded: Path | str, workspace: Path | str | None) -> int | None:
    """A descriptor for reading ``recorded``; None when it leads out of ``workspace``.

    R1-ART-14: both Reviewer readers checked ``leaves_workspace`` and then
    opened the path again by name, so a Cell process still running could
    swap a folder above the file for a link in between. Now a path under the
    workspace is opened with every folder below the workspace held and no
    link followed (``open_workspace_file``): the descriptor is of the file
    that was inside when it was opened. A link inside the workspace is
    followed by name only to somewhere still inside, and that name is then
    opened the same way, so a link swapped again in between fails the open.
    A path outside the workspace is a version snapshot in daemon storage,
    which no Cell writes, and is opened as before. Raises ``OSError`` when
    nothing readable is there.
    """

    absolute = Path(os.path.abspath(recorded))
    below = _below_workspace(absolute, workspace)
    if below is None:
        return os.open(str(absolute), _READ_FLAGS)
    root, parts = below
    try:
        return open_workspace_file(root, parts, _READ_FLAGS)
    except OSError:
        pass  # a link below the workspace, or nothing there
    try:
        resolved = absolute.resolve(strict=True)
    except RuntimeError as error:  # a link loop, before Python 3.13
        raise OSError(errno.ELOOP, str(error)) from error
    if not resolved.is_relative_to(root):
        return None
    return open_workspace_file(root, resolved.relative_to(root).parts, _READ_FLAGS)


def _below_workspace(
    absolute: Path, workspace: Path | str | None
) -> tuple[Path, tuple[str, ...]] | None:
    """The resolved workspace and ``absolute``'s parts below it, or None."""

    if not workspace:
        return None
    given = Path(os.path.abspath(workspace))
    try:
        root = given.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    # A recorded path may use the caller's spelling rather than the resolved one.
    for base in (root, given):
        if absolute.is_relative_to(base):
            return root, absolute.relative_to(base).parts
    return None


def _same_index(cell: Mapping[str, Any], index: int) -> bool:
    try:
        return int(cell.get("cell_index")) == index
    except (TypeError, ValueError):
        return False


__all__ = [
    "DEFAULT_DEADLINE_S",
    "DEFAULT_MAX_STEPS",
    "REVIEW_DEADLINE_ENV",
    "REVIEW_MAX_STEPS_ENV",
    "ReviewReader",
    "TOOL_SPECS",
    "leaves_workspace",
    "open_for_review",
    "review_tool_budget",
]
