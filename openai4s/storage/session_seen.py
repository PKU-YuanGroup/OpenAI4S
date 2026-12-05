"""When a person last looked at a session, and when its last turn ended (H-88/H-89).

The home page's "Needs attention" board did not list a session that failed or
was stopped overnight, nor one that finished while the user was away: such a
session became an ordinary row under Recent sessions. Two facts make "ended
and not looked at since" answerable:

``frames.ended_at``
    Stamped by :meth:`FrameRepository.update_frame` whenever a frame's status
    is written as one of :data:`TERMINAL_STATUSES`, by whichever writer ends
    the turn (the turn itself, a Stop, a branch switch, a review). NULL for a
    frame that never ended a turn since this column exists.
``session_seen_marks``
    One row per (session, person): the last time that person had the session
    open. ``user_key`` is the team user's id, or ``""`` for the single user of
    an install without team mode, so in team mode each person's board clears
    only for them. A mark only moves forward.

A session is unseen for a person when ``ended_at`` is set and later than that
person's mark (or there is no mark). The migration adds ``ended_at`` without
a backfill, which is the upgrade cut-off: a session whose last turn ended
before the upgrade has no ``ended_at`` and never shows as unseen, so the first
start after the upgrade does not flood the board with every old session.

The constructor is passive. DDL is applied by the numbered Store migration.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from openai4s.storage.migrations import _is_duplicate_column

#: Statuses a turn ends in. `processing`, `awaiting_user_response` and
#: `ready` are not ends.
TERMINAL_STATUSES = frozenset({"done", "failed", "cancelled", "blocked_by_guardian"})

#: Ids per `IN (...)` read, well under SQLite's oldest parameter limit (999).
_CHUNK = 400

SESSION_SEEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_seen_marks (
  frame_id TEXT NOT NULL,
  user_key TEXT NOT NULL DEFAULT '',
  seen_at  INTEGER NOT NULL,
  PRIMARY KEY (frame_id, user_key)
)
"""


def create_session_seen_schema(conn: sqlite3.Connection) -> None:
    """Migration step: the marks table and the nullable ``frames.ended_at``.

    Additive only. ``ADD COLUMN`` with no default (NULL) is accepted by every
    SQLite this project supports; a re-run tolerates the column already being
    there. Nothing is backfilled (see the module docstring).
    """
    conn.execute(SESSION_SEEN_SCHEMA)
    try:
        conn.execute("ALTER TABLE frames ADD COLUMN ended_at INTEGER")
    except sqlite3.OperationalError as error:
        if not _is_duplicate_column(error):
            raise


class SessionSeenRepository:
    """Read and move a person's seen marks; share Store's connection and lock."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: Any,
        *,
        clock_ms: Callable[[], int],
    ) -> None:
        self._connection = connection
        self._lock = lock
        self._clock_ms = clock_ms

    def mark_seen(self, frame_id: str, user_key: str = "") -> int:
        """Record that ``user_key`` has ``frame_id`` open now; return the mark."""
        now = int(self._clock_ms())
        with self._lock:
            self._connection.execute(
                "INSERT INTO session_seen_marks(frame_id,user_key,seen_at) "
                "VALUES(?,?,?) ON CONFLICT(frame_id,user_key) DO UPDATE SET "
                "seen_at=MAX(seen_at, excluded.seen_at)",
                (str(frame_id), str(user_key or ""), now),
            )
            self._connection.commit()
        return now

    def seen_at(self, frame_id: str, user_key: str = "") -> int | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT seen_at FROM session_seen_marks "
                "WHERE frame_id=? AND user_key=?",
                (str(frame_id), str(user_key or "")),
            ).fetchone()
        return int(row[0]) if row else None

    def unseen_endings(
        self, frame_ids: Iterable[str], user_key: str = ""
    ) -> dict[str, int]:
        """``{frame_id: ended_at}`` for the frames whose end ``user_key`` has
        not seen: ``ended_at`` set and later than the person's mark."""
        ids = sorted({str(fid) for fid in frame_ids if fid})
        out: dict[str, int] = {}
        if not ids:
            return out
        with self._lock:
            for start in range(0, len(ids), _CHUNK):
                chunk = ids[start : start + _CHUNK]
                marks = ",".join("?" for _ in chunk)
                rows = self._connection.execute(
                    "SELECT f.frame_id, f.ended_at FROM frames f "
                    "LEFT JOIN session_seen_marks m "
                    "ON m.frame_id=f.frame_id AND m.user_key=? "
                    f"WHERE f.frame_id IN ({marks}) AND f.ended_at IS NOT NULL "
                    "AND (m.seen_at IS NULL OR m.seen_at < f.ended_at)",
                    (str(user_key or ""), *chunk),
                ).fetchall()
                out.update({str(row[0]): int(row[1]) for row in rows})
        return out


__all__ = [
    "SESSION_SEEN_SCHEMA",
    "SessionSeenRepository",
    "TERMINAL_STATUSES",
    "create_session_seen_schema",
]
