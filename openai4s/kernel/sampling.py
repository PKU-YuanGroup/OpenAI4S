"""Out-of-band resource sampling of kernel worker processes (G-72).

The kernel monitor reports, per live worker, how much memory and CPU it uses.
None of it comes from the worker: a ``Kernel`` keeps its single synchronous
protocol reader, and the supervisor never reads a frame, so this module looks
at the processes from outside, by pid.

* One process-table read per sample covers every kernel: procfs on Linux
  (``/proc/<pid>/stat`` and ``statm``), one ``ps`` call elsewhere. No
  third-party module.
* A worker counts with its descendants. Under bubblewrap the pid the daemon
  spawned is bubblewrap and the interpreter is its child; a Cell's
  ``host.bash``, ``multiprocessing`` pool or ``Rscript`` are descendants too,
  and they are what a user wants to see when memory climbs.
* CPU is the change in cumulative CPU time between two samples over the wall
  time between them, in percent of one core (``top``'s unit: 250 is two and a
  half cores busy). A first sample has no previous one and reports none.
* Sampling is rate-limited: a caller inside ``min_interval_s`` of the last
  read gets that read again, so a page polling fast cannot turn into a
  process-table scan per request.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

#: Samples kept per kernel: five minutes at the monitor's five-second poll.
HISTORY_POINTS = 60
#: The fastest the process table is read, whatever the callers ask.
MIN_INTERVAL_S = 2.0
#: "Growing": the last GROWTH_POINTS samples never drop by more than
#: GROWTH_DIP and gain at least GROWTH_MIN_BYTES and GROWTH_MIN_RATIO.
GROWTH_POINTS = 6
GROWTH_DIP = 0.02
GROWTH_MIN_BYTES = 64 * 1024 * 1024
GROWTH_MIN_RATIO = 0.10


@dataclass(frozen=True)
class ProcessRow:
    pid: int
    ppid: int
    rss_bytes: int
    cpu_seconds: float


ProcessTable = Mapping[int, ProcessRow]
Reader = Callable[[], "tuple[str, ProcessTable]"]


def parse_ps_time(text: str) -> float:
    """Seconds from ``ps -o time``: ``[[dd-]hh:]mm:ss[.cc]``."""

    text = text.strip()
    days = 0
    if "-" in text:
        day_text, text = text.split("-", 1)
        days = int(day_text)
    seconds = 0.0
    for part in text.split(":"):
        seconds = seconds * 60 + float(part)
    return days * 86400 + seconds


def parse_ps_output(text: str) -> dict[int, ProcessRow]:
    """Rows of ``ps -A -o pid=,ppid=,rss=,time=`` (``rss`` in KiB)."""

    table: dict[int, ProcessRow] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        try:
            pid, ppid, rss_kib = int(fields[0]), int(fields[1]), int(fields[2])
            cpu = parse_ps_time(fields[3])
        except ValueError:
            continue
        table[pid] = ProcessRow(pid, ppid, rss_kib * 1024, cpu)
    return table


def parse_proc_stat(text: str) -> tuple[int, int] | None:
    """``(ppid, utime + stime in clock ticks)`` from ``/proc/<pid>/stat``.

    The command name is in parentheses and may itself hold spaces or
    parentheses, so the fields are counted from the last ``)``.
    """

    end = text.rfind(")")
    if end < 0:
        return None
    fields = text[end + 1 :].split()
    # fields[0] is the state (field 3); ppid is field 4, utime 14, stime 15.
    try:
        return int(fields[1]), int(fields[11]) + int(fields[12])
    except (IndexError, ValueError):
        return None


def read_procfs(root: str | os.PathLike[str] = "/proc") -> dict[int, ProcessRow]:
    base = Path(root)
    ticks = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
    page = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
    table: dict[int, ProcessRow] = {}
    for entry in base.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            stat = parse_proc_stat((entry / "stat").read_text(errors="replace"))
            statm = (entry / "statm").read_text().split()
        except OSError:
            continue  # exited between the listing and the read
        if stat is None or len(statm) < 2:
            continue
        pid = int(entry.name)
        table[pid] = ProcessRow(
            pid, stat[0], int(statm[1]) * int(page), stat[1] / float(ticks)
        )
    return table


def read_ps(
    run: Callable[..., Any] = subprocess.run,
) -> dict[int, ProcessRow]:
    completed = run(
        ["ps", "-A", "-o", "pid=,ppid=,rss=,time="],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    if completed.returncode != 0:
        raise OSError(f"ps exited {completed.returncode}")
    return parse_ps_output(completed.stdout or "")


def read_process_table(
    proc_root: str | os.PathLike[str] = "/proc",
    run: Callable[..., Any] = subprocess.run,
) -> tuple[str, ProcessTable]:
    """``(source, table)``; ``("unavailable", {})`` when neither way works."""

    if Path(proc_root, "self", "stat").exists():
        try:
            return "procfs", read_procfs(proc_root)
        except OSError:
            pass
    try:
        return "ps", read_ps(run)
    except (OSError, subprocess.SubprocessError):
        return "unavailable", {}


def tree_usage(table: ProcessTable, root: int) -> tuple[int, float, int] | None:
    """``(rss_bytes, cpu_seconds, process_count)`` of ``root`` and descendants."""

    if root not in table:
        return None
    children: dict[int, list[int]] = {}
    for row in table.values():
        children.setdefault(row.ppid, []).append(row.pid)
    rss, cpu, count = 0, 0.0, 0
    pending, seen = [root], set()
    while pending:
        pid = pending.pop()
        if pid in seen:
            continue
        seen.add(pid)
        row = table.get(pid)
        if row is None:
            continue
        rss += row.rss_bytes
        cpu += row.cpu_seconds
        count += 1
        pending.extend(children.get(pid, ()))
    return rss, cpu, count


def memory_growing(rss_points: Iterable[int]) -> bool:
    """Whether memory has climbed steadily over the last few samples."""

    window = [int(value) for value in rss_points][-GROWTH_POINTS:]
    if len(window) < GROWTH_POINTS or window[0] <= 0:
        return False
    if any(
        later < earlier * (1 - GROWTH_DIP) for earlier, later in zip(window, window[1:])
    ):
        return False
    growth = window[-1] - window[0]
    return growth >= GROWTH_MIN_BYTES and growth >= window[0] * GROWTH_MIN_RATIO


@dataclass
class _Track:
    pid: int
    at: float
    cpu_seconds: float
    points: deque


class KernelSampler:
    """Rate-limited samples, with a short history, of a set of worker pids.

    ``sample`` takes ``{key: pid}`` (a key names one kernel, for example its
    generation id) and answers ``{key: usage}``. A key whose pid changed (the
    worker was replaced) starts a new history.
    """

    def __init__(
        self,
        *,
        reader: Reader = read_process_table,
        clock: Callable[[], float] = time.monotonic,
        wall_ms: Callable[[], int] = lambda: int(time.time() * 1000),
        min_interval_s: float = MIN_INTERVAL_S,
        history: int = HISTORY_POINTS,
    ) -> None:
        self._reader = reader
        self._clock = clock
        self._wall_ms = wall_ms
        self._min_interval_s = float(min_interval_s)
        self._history = int(history)
        self._lock = threading.Lock()
        self._tracks: dict[str, _Track] = {}
        self._last_at: float | None = None
        self._last: dict[str, dict[str, Any]] = {}
        self._source = "unavailable"
        self.reads = 0

    @property
    def source(self) -> str:
        return self._source

    def sample(self, targets: Mapping[str, int]) -> dict[str, dict[str, Any]]:
        wanted = {str(key): int(pid) for key, pid in targets.items() if pid}
        with self._lock:
            now = self._clock()
            fresh = (
                self._last_at is not None
                and now - self._last_at < self._min_interval_s
                and all(
                    key in self._last and self._tracks[key].pid == pid
                    for key, pid in wanted.items()
                )
            )
            if not fresh:
                self._read(wanted, now)
            return {key: dict(self._last[key]) for key in wanted if key in self._last}

    def _read(self, wanted: Mapping[str, int], now: float) -> None:
        source, table = self._reader()
        self.reads += 1
        self._source = source
        self._last_at = now
        stamp = self._wall_ms()
        results: dict[str, dict[str, Any]] = {}
        for key, pid in wanted.items():
            usage = tree_usage(table, pid)
            track = self._tracks.get(key)
            if track is None or track.pid != pid:
                track = _Track(pid, now, 0.0, deque(maxlen=self._history))
                previous = None
            else:
                previous = track
            if usage is None:
                results[key] = {
                    "rss_bytes": None,
                    "cpu_percent": None,
                    "process_count": 0,
                    "growing": False,
                    "history": [dict(point) for point in track.points],
                }
                self._tracks[key] = track
                continue
            rss, cpu_seconds, count = usage
            cpu_percent = None
            if previous is not None and now > previous.at and previous.points:
                delta = max(0.0, cpu_seconds - previous.cpu_seconds)
                cpu_percent = round(100.0 * delta / (now - previous.at), 1)
            track.at = now
            track.cpu_seconds = cpu_seconds
            track.points.append({"t": stamp, "rss": rss, "cpu": cpu_percent})
            self._tracks[key] = track
            results[key] = {
                "rss_bytes": rss,
                "cpu_percent": cpu_percent,
                "process_count": count,
                "growing": memory_growing(point["rss"] for point in track.points),
                "history": [dict(point) for point in track.points],
            }
        for key in list(self._tracks):
            if key not in wanted:
                del self._tracks[key]
        self._last = results


def _total_memory() -> int | None:
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (AttributeError, ValueError, OSError):
        return None


def host_resources(path: str | os.PathLike[str] | None = None) -> dict[str, Any]:
    """This machine's cores and memory, and the disk ``path`` is on."""

    disk: dict[str, Any] = {"total_bytes": None, "free_bytes": None}
    if path is not None:
        try:
            usage = shutil.disk_usage(str(path))
            disk = {"total_bytes": usage.total, "free_bytes": usage.free}
        except OSError:
            pass
    return {
        "cpu_count": os.cpu_count(),
        "memory_total_bytes": _total_memory(),
        "disk": disk,
    }


__all__ = [
    "HISTORY_POINTS",
    "KernelSampler",
    "MIN_INTERVAL_S",
    "ProcessRow",
    "host_resources",
    "memory_growing",
    "parse_proc_stat",
    "parse_ps_output",
    "parse_ps_time",
    "read_process_table",
    "tree_usage",
]
