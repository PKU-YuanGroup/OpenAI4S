"""`openai4s logs`: read the daemon's event log (G-3).

There was no way to look at what a daemon had been doing: `diagnostics`
packs a redacted bundle for a bug report, which is not something one reads in
a terminal. This prints `<data_dir>/logs/events.log` -- the always-on event
file `openai4s.observability` writes (G-4) -- oldest first across its rotated
generations, one readable line per event, and can follow it as it grows.

Pure reading: it creates nothing, needs no daemon, and prints only what the
file holds, which by construction is ids, durations and reason codes.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any, TextIO

from openai4s.observability import EVENT_LOG_NAME

#: Keys every line shows in its own columns rather than as `key=value`.
_FIXED = ("ts", "event", "pid", "correlation_id")


def generations(logs_dir: Path) -> list[Path]:
    """The event log's files, oldest first: ``events.log.N`` ... ``events.log``."""
    base = Path(logs_dir) / EVENT_LOG_NAME
    rotated = []
    for path in Path(logs_dir).glob(EVENT_LOG_NAME + ".*"):
        suffix = path.name[len(EVENT_LOG_NAME) + 1 :]
        if suffix.isdigit():
            rotated.append((int(suffix), path))
    ordered = [path for _, path in sorted(rotated, reverse=True)]
    if base.exists():
        ordered.append(base)
    return ordered


def _lines(paths: Iterable[Path]) -> Iterator[str]:
    for path in paths:
        try:
            with path.open("r", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    line = line.rstrip("\n")
                    if line:
                        yield line
        except OSError:
            continue


def tail_lines(logs_dir: Path, count: int) -> list[str]:
    """The last ``count`` lines across every generation (all when ``count`` <= 0)."""
    lines = _lines(generations(logs_dir))
    if count <= 0:
        return list(lines)
    return list(deque(lines, maxlen=count))


def _when(ts: Any) -> str:
    if not isinstance(ts, (int, float)):
        return "-"
    stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
    return f"{stamp}.{int((ts % 1) * 1000):03d}"


def _value(value: Any) -> str:
    if isinstance(value, str):
        return value if value and " " not in value else json.dumps(value)
    return json.dumps(value, ensure_ascii=False, default=str)


def render(line: str) -> str:
    """One event line as ``time  event  key=value ...  [pid N]``.

    A line that is not a JSON object is shown as it is: the file is ours, but
    a reader must not crash on a torn last line.
    """
    try:
        record = json.loads(line)
    except ValueError:
        return line
    if not isinstance(record, dict):
        return line
    fields = " ".join(
        f"{key}={_value(value)}"
        for key, value in record.items()
        if key not in _FIXED and value is not None
    )
    tail = f"  [pid {record['pid']}]" if record.get("pid") is not None else ""
    return f"{_when(record.get('ts'))}  {record.get('event', '?'):<20} {fields}{tail}"


def follow(
    path: Path,
    emit: Callable[[str], None],
    *,
    sleep: Callable[[float], None] = time.sleep,
    interval: float = 0.5,
    should_stop: Callable[[], bool] = lambda: False,
) -> None:
    """Print lines appended to ``path`` until ``should_stop()`` (or Ctrl-C).

    Starts at the current end. A rotation (a new inode, or a file shorter than
    what was read) restarts at the top of the new file, so nothing written
    after the switch is missed.
    """

    def _stat() -> os.stat_result | None:
        try:
            return path.stat()
        except OSError:
            return None

    current = _stat()
    position = current.st_size if current else 0
    inode = current.st_ino if current else None
    pending = ""
    while not should_stop():
        now = _stat()
        if now is not None and (now.st_ino != inode or now.st_size < position):
            inode, position, pending = now.st_ino, 0, ""
        if now is not None and now.st_size > position:
            try:
                with path.open("r", encoding="utf-8", errors="replace") as handle:
                    handle.seek(position)
                    chunk = handle.read()
                    position = handle.tell()
            except OSError:
                chunk = ""
            pending += chunk
            *complete, pending = pending.split("\n")
            for line in complete:
                if line:
                    emit(line)
        sleep(interval)


def run(
    logs_dir: Path,
    *,
    tail: int,
    as_json: bool,
    follow_file: bool,
    out: TextIO | None = None,
    err: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    should_stop: Callable[[], bool] = lambda: False,
) -> int:
    """The `openai4s logs` command body; returns its exit status."""
    out = out or sys.stdout
    err = err or sys.stderr
    path = Path(logs_dir) / EVENT_LOG_NAME

    def emit(line: str) -> None:
        print(line if as_json else render(line), file=out, flush=True)

    if not generations(logs_dir) and not follow_file:
        print(
            f"no events logged yet: {path} does not exist. The daemon writes it "
            "once it runs (OPENAI4S_LOG_FILE=0 turns it off); a detached "
            "daemon's own output is in "
            f"{Path(logs_dir) / 'app.out'}.",
            file=err,
        )
        return 1
    for line in tail_lines(logs_dir, tail):
        emit(line)
    if follow_file:
        try:
            follow(path, emit, sleep=sleep, should_stop=should_stop)
        except KeyboardInterrupt:
            pass
    return 0


__all__ = ["follow", "generations", "render", "run", "tail_lines"]
