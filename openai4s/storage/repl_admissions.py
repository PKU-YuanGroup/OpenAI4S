"""Submission receipts for manual Notebook Cells, on a Store-owned SQLite connection.

A browser whose `POST /frames/{fid}/kernel/execute` answer is lost knows only
that it sent some code. Sending it again runs the Cell twice -- twice the
compute, and twice whatever the Cell writes; giving up may lose a Cell that is
running. The receipt is what it asks instead: the client mints a 128-bit id,
stores it before dispatch, and the server claims ``(session root, initiating
identity, id)`` before it takes a ticket. Every later request naming the same
key reads that row and never submits again.

The key, the states and the reading rules are the plain-message receipts'
(:mod:`openai4s.storage.message_admissions`), imported rather than copied, so
the two families cannot drift apart. What differs is the columns:

``language`` and ``branch_id``
    Frozen when the key is claimed. A replay after a branch switch still names
    the branch the Cell was submitted for, and the queue refuses a Cell whose
    session moved to another branch before it was queued.
``job_id`` / ``execution_id``
    Correlated before the worker thread starts; a manual Cell has no model
    binding and no request id.
``producing_cell_id``
    Written once, best-effort, when the Cell's durable attempt is allocated --
    which happens only inside the admitted lease, after the worker started --
    and only by the receipt's own ticket (its job, in the daemon that claimed
    it), never by another request naming the same execution id. It is the
    one fact a later daemon can read as proof that the Cell ran, so a
    ``pending`` row carrying it reads ``accepted`` rather than
    ``indeterminate``, and it is how a client finds the Cell in
    `GET /frames/{fid}/execution-log` once it has left the queue.

The constructor is passive. DDL is applied by the numbered Store migration.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any, Callable, Mapping

from openai4s.storage.message_admissions import (
    ACCEPTED,
    CLIENT_REQUEST_ID,
    INDETERMINATE,
    MAX_CODE_CHARS,
    NOT_STARTED_CODE,
    PENDING,
    REFUSED,
    STATES,
    LocalOutcomes,
    MessageAdmissionRepository,
    _bounded,
    effective_state,
)
from openai4s.storage.migrations import apply_ddl_script

#: The two languages a manual Cell can run in, as the route normalizes them.
LANGUAGES = frozenset({"python", "r"})

RECEIPT_SCHEMA = """
CREATE TABLE IF NOT EXISTS repl_admissions (
    root_frame_id TEXT NOT NULL,
    initiator TEXT NOT NULL,
    client_request_id TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    language TEXT NOT NULL CHECK(language IN ('python','r')),
    branch_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN (
        'pending','accepted','refused','indeterminate'
    )),
    daemon_instance TEXT NOT NULL,
    job_id TEXT,
    execution_id TEXT,
    producing_cell_id TEXT,
    refusal_code TEXT,
    refusal_status INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    PRIMARY KEY (root_frame_id, initiator, client_request_id)
);
CREATE INDEX IF NOT EXISTS ix_repl_admissions_execution
    ON repl_admissions(root_frame_id, execution_id);
"""


def create_repl_admissions_schema(conn: sqlite3.Connection) -> None:
    """Idempotent DDL, called from the numbered Store migration."""
    apply_ddl_script(conn, RECEIPT_SCHEMA)


def request_digest(*, code: str, language: str) -> str:
    """Canonical SHA-256 of what the client asked to run.

    The code exactly as sent -- whitespace is meaning in Python -- and the
    language as the route normalized it. Nothing the server derives (branch,
    kernel generation, environment), so a replay after any of those changed
    still matches its first send.
    """
    if not isinstance(code, str):
        raise ValueError("code must be a string")
    if language not in LANGUAGES:
        raise ValueError("language must be python or r")
    encoded = json.dumps(
        {"code": code, "language": language},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def repl_effective_state(
    row: Mapping[str, Any],
    *,
    current_instance: str,
    local: Mapping[str, Any] | None = None,
) -> tuple[str, str | None]:
    """``(state, refusal_code)`` a reader is told. Pure; it never writes.

    The plain-message reading (:func:`effective_state`), plus the one piece of
    evidence only a Cell can leave: a linked ``producing_cell_id`` is written
    inside the admitted lease, so a ``pending`` row carrying one started, even
    when the write that should have said ``accepted`` failed or the daemon
    that knew is gone.
    """
    if str(row.get("state") or "") == PENDING and row.get("producing_cell_id"):
        return ACCEPTED, None
    return effective_state(row, current_instance=current_instance, local=local)


_KEY_SQL = "root_frame_id=? AND initiator=? AND client_request_id=?"


class ReplAdmissionRepository:
    """One receipt per (session root, initiator, client id) for a manual Cell.

    Shares ``Store``'s connection and re-entrant lock. Every state transition
    is a compare-and-set on ``state='pending'``, so nothing that happens later
    -- a late correlation, a retry, a replay -- rewrites a recorded outcome.
    """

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

    @staticmethod
    def _key(
        root_frame_id: str, initiator: str, client_request_id: str
    ) -> tuple[str, str, str]:
        # The plain-message receipts' validation, unchanged: one shape of key
        # for both families.
        return MessageAdmissionRepository._key(
            root_frame_id, initiator, client_request_id
        )

    def claim(
        self,
        *,
        root_frame_id: str,
        initiator: str,
        client_request_id: str,
        request_digest: str,
        language: str,
        branch_id: str,
        daemon_instance: str,
    ) -> tuple[bool, dict]:
        """Insert the ``pending`` row, or return the one already there.

        ``(True, row)`` for the request that claimed the key; ``(False, row)``
        for every other. One write transaction, so two connections racing for
        one key cannot both see themselves as the claimer. The language and
        branch are the claimer's; a later request never rewrites them.
        """
        key = self._key(root_frame_id, initiator, client_request_id)
        digest = _bounded("request_digest", request_digest, 64)
        if not digest:
            raise ValueError("request_digest is required")
        if language not in LANGUAGES:
            raise ValueError("language must be python or r")
        branch = _bounded("branch_id", branch_id)
        if not branch:
            raise ValueError("branch_id is required")
        instance = _bounded("daemon_instance", daemon_instance)
        if not instance:
            raise ValueError("daemon_instance is required")
        now = self._clock_ms()
        with self._lock:
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                cursor = self._connection.execute(
                    "INSERT OR IGNORE INTO repl_admissions(root_frame_id,"
                    "initiator,client_request_id,request_digest,language,"
                    "branch_id,state,daemon_instance,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (*key, digest, language, branch, PENDING, instance, now, now),
                )
                created = bool(cursor.rowcount)
                row = self._connection.execute(
                    f"SELECT * FROM repl_admissions WHERE {_KEY_SQL}", key
                ).fetchone()
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        return created, dict(row)

    def correlate(
        self,
        *,
        root_frame_id: str,
        initiator: str,
        client_request_id: str,
        job_id: str,
        execution_id: str,
    ) -> bool:
        """Name the ticket a still-pending receipt belongs to.

        Written before the worker starts; a False return or a raise aborts
        that start. Once only: a row already correlated is not re-pointed.
        """
        key = self._key(root_frame_id, initiator, client_request_id)
        job = _bounded("job_id", job_id)
        execution = _bounded("execution_id", execution_id)
        if not job or not execution:
            raise ValueError("job_id and execution_id are required")
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE repl_admissions SET job_id=?, execution_id=?, updated_at=? "
                f"WHERE {_KEY_SQL} AND state='pending' AND job_id IS NULL",
                (job, execution, self._clock_ms(), *key),
            )
            self._connection.commit()
            return bool(cursor.rowcount)

    def accept(
        self,
        *,
        root_frame_id: str,
        initiator: str,
        client_request_id: str,
        job_id: str,
    ) -> bool:
        """The worker for exactly this job started."""
        key = self._key(root_frame_id, initiator, client_request_id)
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE repl_admissions SET state='accepted', updated_at=? "
                f"WHERE {_KEY_SQL} AND state='pending' AND job_id=?",
                (self._clock_ms(), *key, job_id),
            )
            self._connection.commit()
            return bool(cursor.rowcount)

    def refuse(
        self,
        *,
        root_frame_id: str,
        initiator: str,
        client_request_id: str,
        code: str,
        status: int | None = None,
    ) -> bool:
        """The Cell was not started. Its correlation goes with it.

        A refused row keeping a job or an execution id would send a client
        looking for an execution that never ran, so they are cleared in the
        same statement that records the refusal. The frozen language and
        branch stay: they say what was asked, not what ran.
        """
        key = self._key(root_frame_id, initiator, client_request_id)
        refusal = str(code or "refused")[:MAX_CODE_CHARS]
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE repl_admissions SET state='refused', refusal_code=?, "
                "refusal_status=?, job_id=NULL, execution_id=NULL, "
                "producing_cell_id=NULL, updated_at=? "
                f"WHERE {_KEY_SQL} AND state='pending'",
                (
                    refusal,
                    int(status) if status is not None else None,
                    self._clock_ms(),
                    *key,
                ),
            )
            self._connection.commit()
            return bool(cursor.rowcount)

    def link_cell(
        self,
        *,
        root_frame_id: str,
        execution_id: str,
        job_id: str,
        daemon_instance: str,
        producing_cell_id: str,
    ) -> bool:
        """Record the Cell the receipted execution produced. Once only.

        Matched to the receipt's own ticket: the execution id, the job its
        correlation named, and the daemon that claimed it -- and only on a
        row that was never refused. An execution id alone is not enough: a
        legacy request still chooses its own, and the coordinator refuses a
        reused one only while the process that saw it is alive, so a restart
        let another Cell claim a previous daemon's receipt. A second Cell on
        the same ticket, a legacy ticket, or another daemon's matches nothing.
        """
        root = _bounded("root_frame_id", root_frame_id)
        execution = _bounded("execution_id", execution_id)
        job = _bounded("job_id", job_id)
        instance = _bounded("daemon_instance", daemon_instance)
        cell = _bounded("producing_cell_id", producing_cell_id)
        if not root or not execution or not job or not instance or not cell:
            return False
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE repl_admissions SET producing_cell_id=?, updated_at=? "
                "WHERE root_frame_id=? AND execution_id=? AND job_id=? "
                "AND daemon_instance=? AND producing_cell_id IS NULL "
                "AND state IN ('pending','accepted')",
                (cell, self._clock_ms(), root, execution, job, instance),
            )
            self._connection.commit()
            return bool(cursor.rowcount)

    def get(
        self, *, root_frame_id: str, initiator: str, client_request_id: str
    ) -> dict | None:
        key = self._key(root_frame_id, initiator, client_request_id)
        with self._lock:
            row = self._connection.execute(
                f"SELECT * FROM repl_admissions WHERE {_KEY_SQL}", key
            ).fetchone()
        return dict(row) if row else None


__all__ = [
    "ACCEPTED",
    "CLIENT_REQUEST_ID",
    "INDETERMINATE",
    "LANGUAGES",
    "LocalOutcomes",
    "NOT_STARTED_CODE",
    "PENDING",
    "REFUSED",
    "ReplAdmissionRepository",
    "STATES",
    "create_repl_admissions_schema",
    "repl_effective_state",
    "request_digest",
]
