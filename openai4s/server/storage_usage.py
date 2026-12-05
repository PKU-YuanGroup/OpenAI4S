"""What the data directory holds, by category, and the one cache that may go (G-85).

The data directory could only be found and sized from a shell. This scans it
once per request (cached for a minute) and reports the bytes and files in each
category:

* ``artifacts``    -- uploads, imported session packages and ``save_artifact``
  copies (shown as "Uploads and imports": the Artifacts a session produces
  live in ``versions``);
* ``versions``     -- every Artifact version, the latest included, and the
  workspace CAS;
* ``workspaces``   -- session, cluster, connector and compute working folders;
* ``environments`` -- managed Python/R generations, micromamba and its tools;
* ``cache``        -- regenerable caches (the kernel font list);
* ``logs``         -- the daemon's and orchestration logs;
* ``history``      -- archived conversation slices and spilled tool output;
* ``database``     -- ``openai4s.db`` and its journal, WAL and SHM;
* ``other``        -- everything else at the top level.

The walk never follows a symlink, counts a hard-linked file once (a managed
environment links its packages from micromamba's cache), and stops at a time
and entry budget, reporting ``truncated`` rather than a wrong total.

Only ``cache`` can be cleared: it is rebuilt on demand, and nothing refers to
it. Everything else stays read-only here.
"""

from __future__ import annotations

import os
import shutil
import stat
import threading
import time
from pathlib import Path
from typing import Any, Callable

#: category -> top-level names (directories or files) it owns.
CATEGORIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("artifacts", ("artifacts", "uploads", "session-imports")),
    ("versions", ("artifact-versions", "workspace-cas")),
    (
        "workspaces",
        (
            "agent-workspaces",
            "cluster-workspaces",
            "connector-workspaces",
            "delegation-scratch",
            "compute-jobs",
            "hpc",
            "hpc-stage",
        ),
    ),
    ("environments", ("environments", "micromamba", "env-provision", "bin")),
    ("cache", ("cache",)),
    ("logs", ("logs", "orchestration-logs")),
    ("history", ("compaction-history", "tool-results")),
    (
        "database",
        ("openai4s.db", "openai4s.db-journal", "openai4s.db-wal", "openai4s.db-shm"),
    ),
)
CATEGORY_IDS: tuple[str, ...] = tuple(name for name, _ in CATEGORIES) + ("other",)
CLEARABLE = "cache"

SCAN_BUDGET_S = 10.0
SCAN_MAX_ENTRIES = 1_000_000
CACHE_TTL_S = 60.0


class _Walk:
    def __init__(self, deadline: float, max_entries: int, clock: Callable[[], float]):
        self.deadline = deadline
        self.max_entries = max_entries
        self.clock = clock
        self.entries = 0
        self.truncated = False
        self.seen: set[tuple[int, int]] = set()

    def size(self, path: Path) -> tuple[int, int]:
        """``(bytes, files)`` under ``path``, without following a symlink."""

        total = files = 0
        pending = [str(path)]
        while pending:
            current = pending.pop()
            try:
                info = os.lstat(current)
            except OSError:
                continue
            self.entries += 1
            if self.entries > self.max_entries or self.clock() > self.deadline:
                self.truncated = True
                return total, files
            if stat.S_ISDIR(info.st_mode):
                try:
                    with os.scandir(current) as listing:
                        pending.extend(entry.path for entry in listing)
                except OSError:
                    continue
                continue
            if not stat.S_ISREG(info.st_mode):
                continue
            if info.st_nlink > 1:
                key = (info.st_dev, info.st_ino)
                if key in self.seen:
                    continue
                self.seen.add(key)
            total += info.st_size
            files += 1
        return total, files


def scan(
    data_dir: str | os.PathLike[str],
    *,
    budget_s: float = SCAN_BUDGET_S,
    max_entries: int = SCAN_MAX_ENTRIES,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    root = Path(data_dir)
    walk = _Walk(clock() + budget_s, max_entries, clock)
    owned = {name: category for category, names in CATEGORIES for name in names}
    sizes = {category: [0, 0] for category in CATEGORY_IDS}
    try:
        top = sorted(os.listdir(root))
    except OSError:
        top = []
    for name in top:
        category = owned.get(name, "other")
        size, files = walk.size(root / name)
        sizes[category][0] += size
        sizes[category][1] += files
        if walk.truncated:
            break
    return {
        "data_dir": str(root),
        "total_bytes": sum(value[0] for value in sizes.values()),
        "categories": [
            {
                "id": category,
                "bytes": sizes[category][0],
                "files": sizes[category][1],
                "clearable": category == CLEARABLE,
            }
            for category in CATEGORY_IDS
        ],
        "truncated": walk.truncated,
        "scanned_at": int(time.time() * 1000),
    }


def clear_cache(data_dir: str | os.PathLike[str]) -> dict[str, Any]:
    """Delete what ``<data_dir>/cache`` holds; keep the directory.

    A symlink inside is unlinked, never followed, and a ``cache`` that is
    itself a symlink is refused: the walk would otherwise delete wherever it
    points.
    """

    cache = Path(data_dir) / "cache"
    if cache.is_symlink():
        return {
            "ok": False,
            "error": "the cache folder is a symbolic link",
            "freed_bytes": 0,
        }
    if not cache.is_dir():
        return {"ok": True, "freed_bytes": 0, "removed": 0}
    freed, _files = _Walk(float("inf"), 10**9, time.monotonic).size(cache)
    removed = 0
    errors: list[str] = []
    for entry in sorted(cache.iterdir()):
        try:
            if entry.is_symlink() or not entry.is_dir():
                entry.unlink()
            else:
                shutil.rmtree(entry)
            removed += 1
        except OSError as exc:
            errors.append(f"{entry.name}: {exc.strerror or exc}")
    left, _ = _Walk(float("inf"), 10**9, time.monotonic).size(cache)
    result: dict[str, Any] = {
        "ok": not errors,
        "freed_bytes": max(0, freed - left),
        "removed": removed,
    }
    if errors:
        result["error"] = "; ".join(errors[:5])
    return result


class UsageCache:
    """The last scan of one data directory, reused for ``CACHE_TTL_S``."""

    def __init__(
        self, *, clock: Callable[[], float] = time.monotonic, ttl_s: float = CACHE_TTL_S
    ):
        self._clock = clock
        self._ttl_s = ttl_s
        self._lock = threading.Lock()
        self._last: tuple[float, str, dict[str, Any]] | None = None

    def get(
        self, data_dir: str | os.PathLike[str], *, refresh: bool = False, scanner=scan
    ) -> dict[str, Any]:
        key = str(data_dir)
        with self._lock:
            now = self._clock()
            if (
                not refresh
                and self._last is not None
                and self._last[1] == key
                and now - self._last[0] < self._ttl_s
            ):
                return dict(self._last[2], cached=True)
            result = scanner(data_dir)
            self._last = (now, key, result)
            return dict(result, cached=False)

    def forget(self) -> None:
        with self._lock:
            self._last = None


__all__ = ["CATEGORIES", "CATEGORY_IDS", "UsageCache", "clear_cache", "scan"]
