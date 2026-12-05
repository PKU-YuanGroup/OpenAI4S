"""H-76: the files a delegated child wrote, so they become the child's Artifacts.

A child in the default shared working directory writes into its parent's
workspace, and the parent Cell's sweep used to register every new file under
the parent frame: three children each wrote a CSV and every card read
``"artifacts": []``.

Attribution comes from the child's own kernel, not from a workspace diff.  The
Python worker reports the workspace files each Cell opened for writing
(``files_written``, by the same audit-hook and caller-stack proof as
``files_read``).  Each child runs its own kernel process, so concurrent
siblings cannot be confused with each other -- the reason a snapshot diff could
not do this and the Stage 1 capture refuses parallel delegation.

:class:`ChildWriteCollector` is a duck-typed cell hook that reads that list
after each child Cell; :class:`ChildWriteRegistry` (one per delegation tree)
remembers which child frame last wrote each file and the file's identity at
that moment.  The Web parent's Artifact sweep asks :meth:`producer_for` for each
changed file: the child frame when the file is still exactly what that child
left, otherwise ``None`` and the parent keeps it.

Not attributed, and left with the parent: files written by a subprocess, an R
Cell, ``host.write_file``, or a thread the child left running; a file two
children both wrote; a file changed again after the child wrote it.
"""

from __future__ import annotations

import os
import stat
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

FILES_WRITTEN_LIMIT = 50
_REGISTRY_LIMIT = 2000

_Fingerprint = tuple[int, int, int]


def _fingerprint(path: str) -> _Fingerprint | None:
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    if not stat.S_ISREG(info.st_mode):
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


def _resolved(path: str | os.PathLike[str]) -> str | None:
    try:
        return os.path.realpath(os.fspath(path))
    except (OSError, ValueError, TypeError):
        return None


class ChildWriteRegistry:
    """Which child frame last wrote each workspace file, for one tree."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # resolved path -> (child frame, or None once two children wrote it;
        # the file's identity right after that child's Cell)
        self._writers: OrderedDict[str, tuple[str | None, _Fingerprint]] = OrderedDict()

    def record(self, frame_id: str, path: str) -> bool:
        """Remember that ``frame_id`` wrote ``path``; False when not a file."""
        resolved = _resolved(path)
        if resolved is None:
            return False
        fingerprint = _fingerprint(resolved)
        if fingerprint is None:
            return False
        with self._lock:
            previous = self._writers.pop(resolved, None)
            owner: str | None = frame_id
            if previous is not None and previous[0] != frame_id:
                owner = None
            self._writers[resolved] = (owner, fingerprint)
            while len(self._writers) > _REGISTRY_LIMIT:
                self._writers.popitem(last=False)
        return True

    def producer_for(self, path: str | os.PathLike[str]) -> str | None:
        """The child frame that wrote ``path`` if it is unchanged since; once."""
        resolved = _resolved(path)
        if resolved is None:
            return None
        with self._lock:
            entry = self._writers.pop(resolved, None)
        if entry is None or entry[0] is None:
            return None
        if _fingerprint(resolved) != entry[1]:
            return None
        return entry[0]


class ChildWriteCollector:
    """Cell hook: read the worker's ``files_written`` after each child Cell."""

    def __init__(
        self,
        registry: ChildWriteRegistry,
        frame_id: str,
        workspace: str | os.PathLike[str] | None,
    ) -> None:
        self._registry = registry
        self._frame_id = str(frame_id)
        self._workspace = Path(workspace) if workspace else Path.cwd()
        self._lock = threading.Lock()
        self._files: list[str] = []

    def before(self, _action: object) -> None:
        return None

    def after(self, _action: object, _token: object, result: object) -> None:
        if not isinstance(result, dict):
            return
        written = result.get("files_written")
        if not isinstance(written, list):
            return
        for relative in written:
            if type(relative) is not str or not relative:
                continue
            if not self._registry.record(
                self._frame_id, str(self._workspace / relative)
            ):
                continue
            with self._lock:
                if relative in self._files:
                    continue
                if len(self._files) < FILES_WRITTEN_LIMIT:
                    self._files.append(relative)

    def files(self) -> list[str]:
        """The files this child wrote that still exist, in first-write order."""
        with self._lock:
            listed = list(self._files)
        return [path for path in listed if (self._workspace / path).is_file()]


def files_written_field(collector: Any) -> dict[str, Any]:
    """The envelope's ``files_written`` key, present only when non-empty."""
    if collector is None:
        return {}
    try:
        files = collector.files()
    except Exception:  # noqa: BLE001 - observation never fails the child
        return {}
    return {"files_written": files} if files else {}


__all__ = [
    "FILES_WRITTEN_LIMIT",
    "ChildWriteCollector",
    "ChildWriteRegistry",
    "files_written_field",
]
