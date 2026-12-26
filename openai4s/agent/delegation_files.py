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

The registry also keeps, for each file that a child Cell surely wrote
(``host.write_file`` counts), where the results of that Cell were computed. A
child's own tool that wrote a file computed nothing elsewhere. The sweep asks
:meth:`remote_for`: the file must not name a machine that only the parent had
asked, whoever it is listed under.
"""

from __future__ import annotations

import os
import stat
import threading
from collections import OrderedDict
from pathlib import Path
from typing import Any

from openai4s.host.run_evidence import run_evidence

FILES_WRITTEN_LIMIT = 50
_REGISTRY_LIMIT = 2000
#: The tools whose ``path`` is the file that they write.
_WRITING_TOOLS = frozenset({"write_file", "edit_file", "web_download"})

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
        # resolved path -> (the file's identity right after the last child Cell
        # that wrote it; what that Cell had computed on another machine)
        self._remote: OrderedDict[str, tuple[_Fingerprint, list[dict[str, Any]]]] = (
            OrderedDict()
        )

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

    def record_remote(self, path: str, remote: list[dict[str, Any]]) -> None:
        """Remember what the child Cell that wrote ``path`` computed elsewhere.

        ``remote`` is empty when it computed nothing elsewhere, or when a tool of
        the child's wrote the file. A file that still is as another child Cell
        left it may be the work of either: then nothing is known.
        """
        resolved = _resolved(path)
        fingerprint = _fingerprint(resolved) if resolved is not None else None
        if resolved is None or fingerprint is None:
            return
        with self._lock:
            previous = self._remote.pop(resolved, None)
            either = previous is not None and previous[0] == fingerprint
            self._remote[resolved] = (fingerprint, [] if either else list(remote))
            while len(self._remote) > _REGISTRY_LIMIT:
                self._remote.popitem(last=False)

    def remote_for(self, path: str | os.PathLike[str]) -> list[dict[str, Any]] | None:
        """What the child Cell that wrote ``path`` computed elsewhere.

        ``None`` when no child wrote it, or when it has changed since.
        """
        resolved = _resolved(path)
        with self._lock:
            entry = self._remote.get(resolved) if resolved is not None else None
        if resolved is None or entry is None or _fingerprint(resolved) != entry[0]:
            return None
        return list(entry[1])


class ChildWriteCollector:
    """Cell hook: read what each child Cell or tool wrote when it is over."""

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
        evidence = run_evidence(result)
        if evidence is not None:
            for path in evidence.written:
                self._registry.record_remote(
                    str(self._workspace / path), evidence.remote
                )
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

    def after_native(self, call: object, _token: object, result: object) -> None:
        """``result`` is the tool's answer, and whether it did what it was asked."""
        done = isinstance(result, tuple) and result[1:] == (True,)
        if not done or getattr(call, "name", None) not in _WRITING_TOOLS:
            return
        path = (getattr(call, "arguments", None) or {}).get("path")
        if isinstance(path, str) and path:
            self._registry.record_remote(str(self._workspace / path), [])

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
