"""Durable records for remote compute jobs.

A remote job outlives the process that submitted it. An ssh job keeps running
under ``nohup``; a byoc sandbox keeps billing. ``ComputeManager`` held its jobs
in a plain dict, so a daemon restart stranded every one of them: the work
carried on remotely with nothing left in the app that could find it, harvest it,
or cancel it — and the session's concurrency count reset to zero while the
provider was still busy.

Two tables, because they answer different questions:

* ``compute_jobs`` — where a job is now, and the handles needed to reach it.
* ``compute_job_events`` — append-only and monotonically sequenced, how it got
  there. A status alone cannot distinguish "we never submitted" from "we
  submitted and lost the response before we could record the handle", and those
  two demand opposite actions on restart: retry, or reconcile and do NOT retry.

The idempotency key is what makes that safe. It is recorded *before* the submit
is attempted, so a crash anywhere in the submit path leaves a row to find. On
restart, reconciliation looks the job up by key rather than assuming — which is
the difference between recovering a job and paying for it twice.
"""

from __future__ import annotations

import json
import os
import sqlite3
from typing import Any, Callable

from openai4s.storage.artifacts import same_file_path

# Everything a submit needs to reach the job again after a restart.
_FIELDS = (
    "job_id",
    "idempotency_key",
    "provider",
    "status",
    "alias",
    "workdir",
    "pid",
    # The remote *process group* the job actually landed in, read back from the
    # host rather than assumed. `$!` is a pid; in a non-interactive login shell
    # (dash/ash, and bash without job control) it is emphatically not the pgid,
    # so a cancel that signalled `-$!` found no group and reported success over
    # a job that was still running. See ComputeManager._submit_ssh.
    "pgid",
    "sandbox_id",
    # A PROVIDER HANDLE -- a remote pid or a sandbox id (`ComputeManager`:
    # `receipt = sandbox_id or pid`). Not a receipt in `jobs.py`'s sense, where
    # the word means the durable record that lets the next boot name a job this
    # daemon did not start. Two unrelated nouns, one column name; renaming it
    # costs a migration and closes nothing, so the collision is corrected here,
    # in the prose, which is where it actually misleads.
    "receipt",
    "outputs",
    "input_versions",
    # Which session/workspace owns this job. `_rehydrate` filters on it so a
    # restart does not hand one session's live jobs to another. NULL = CLI.
    "owner_key",
    "exit_code",
    "reason",
    # Why a job reached its terminal state, when the status alone would lose
    # something worth keeping — `failed` because outputs could not be verified
    # is a different fact from `failed` because the command exited non-zero.
    "termination_reason",
    # What the harvest actually produced: [{path, size, sha256}], plus one
    # digest over the whole record. Without these a job that declared outputs
    # and produced none of them still reported success.
    "artifact_manifest",
    "integrity_sha256",
    "created_at",
    "updated_at",
    "submitted_at",
    "terminal_at",
)

# Re-exported from the state machine so the SQL that rehydrates jobs and the
# runtime that counts them cannot drift apart again — they used to disagree
# about `staging`, which is how a crashed claim stayed reportable forever
# while holding no slot.
from openai4s.compute.states import (  # noqa: E402
    LIVE_STATES,
    IllegalTransition,
    check_transition,
)


class ComputeJobRepository:
    """Persist compute job records and their event stream."""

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

    def _owned_by(self, owner_key: str | None) -> tuple[str, list[Any]]:
        """The SQL condition for one owner's rows, and its parameters.

        An owner is a workspace, and one workspace has several paths. The agent
        records it with every link resolved. The page asks with the path as it
        is configured. Rows from before the data directory moved name the old
        place. Compared as text those are different owners, and a session whose
        data directory is reached through a link saw none of its own jobs.

        So a recorded path counts when it leads to the asked directory today and
        ends in the same name. That name is the session's id, or the hash of a
        branch: without it, a workspace that was replaced by a link to another
        session's would bring that session's jobs with it.

        Links are followed outside the lock, where a slow file system holds up
        nobody else, and only for paths that end in the right name.
        """
        if owner_key is None:
            # NULL is the CLI / global context, and `= NULL` is never true.
            return "owner_key IS NULL", []
        paths = [owner_key]
        name = os.path.basename(owner_key)
        if name:
            with self._lock:
                recorded = self._connection.execute(
                    "SELECT DISTINCT owner_key FROM compute_jobs "
                    "WHERE substr(owner_key, -length(?)) = ?",
                    (name, name),
                ).fetchall()
            paths += [
                path
                for (path,) in recorded
                if path != owner_key
                and os.path.basename(path) == name
                and same_file_path(path, owner_key)
            ]
        return f"owner_key IN ({','.join('?' for _ in paths)})", paths

    # --- jobs ------------------------------------------------------------
    def create(
        self,
        *,
        job_id: str,
        provider: str,
        status: str = "queued",
        idempotency_key: str | None = None,
        outputs: Any = None,
        input_versions: Any = None,
        owner_key: str | None = None,
        workdir: str | None = None,
    ) -> dict:
        """Record a job before it is submitted.

        Deliberately before: a row written only on success would be absent for
        exactly the failure that matters — the provider accepted the work and
        the response never arrived. ``workdir`` is given when it is known by
        then, so that whoever follows the job up knows where to look.
        """
        now = self._clock_ms()
        with self._lock:
            try:
                self._connection.execute(
                    "INSERT INTO compute_jobs(job_id,idempotency_key,provider,"
                    "status,outputs,input_versions,owner_key,workdir,"
                    "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        job_id,
                        idempotency_key,
                        provider,
                        status,
                        json.dumps(outputs) if outputs is not None else None,
                        (
                            json.dumps(input_versions)
                            if input_versions is not None
                            else None
                        ),
                        owner_key,
                        workdir,
                        now,
                        now,
                    ),
                )
            except Exception:
                # A UNIQUE violation on the idempotency index (a concurrent
                # same-key submit) leaves the deferred transaction open on this
                # shared connection; roll it back so the caller's follow-up read
                # of the winning row is not stranded inside a poisoned txn. The
                # error propagates — the caller decides refuse-vs-degrade.
                self._connection.rollback()
                raise
            self._connection.commit()
        self.append_event(job_id, "created", {"provider": provider})
        return self.get(job_id) or {}

    def update(self, job_id: str, **fields: Any) -> dict | None:
        """Apply one status/field write, atomically with respect to the check.

        The read that validates the transition and the write that performs it
        are one critical section, guarded twice:

          * the store lock spans both, so two threads in this process cannot
            interleave read-check-write;
          * the UPDATE itself is conditional on the status that was read
            (``WHERE status IS ?``), so a writer that somehow got in anyway —
            another connection to the same file — loses instead of silently
            clobbering.

        Without this, a result thread and a cancel thread could both read
        ``running``, both pass ``check_transition``, and then overwrite each
        other's terminal state: ``cancelled`` landing on top of ``succeeded``
        (or the reverse) leaves the ledger claiming an outcome that never
        happened, and drives resource disposal off the losing one.
        """
        allowed = {k: v for k, v in fields.items() if k in _FIELDS and k != "job_id"}
        if not allowed:
            return self.get(job_id)
        for column in ("outputs", "input_versions", "artifact_manifest"):
            if column in allowed and not isinstance(allowed[column], (str, type(None))):
                allowed[column] = json.dumps(allowed[column])
        requested = str(allowed["status"]) if "status" in allowed else None
        with self._lock:
            row = self._connection.execute(
                "SELECT status FROM compute_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if row is None:
                return None
            current = row[0]
            if requested is not None:
                # The column used to accept any string, so a typo became a
                # state and a terminal job could be quietly re-opened by a
                # late probe.
                check_transition(job_id, current, requested)
            allowed["updated_at"] = self._clock_ms()
            assignments = ",".join(f"{k}=?" for k in allowed)
            if requested is None:
                cursor = self._connection.execute(
                    f"UPDATE compute_jobs SET {assignments} WHERE job_id=?",
                    (*allowed.values(), job_id),
                )
            else:
                cursor = self._connection.execute(
                    f"UPDATE compute_jobs SET {assignments} "
                    f"WHERE job_id=? AND status IS ?",
                    (*allowed.values(), job_id, current),
                )
            self._connection.commit()
            if requested is not None and cursor.rowcount == 0:
                observed = self._connection.execute(
                    "SELECT status FROM compute_jobs WHERE job_id=?", (job_id,)
                ).fetchone()
                raise IllegalTransition(
                    job_id,
                    (observed[0] if observed else None) or "<deleted>",
                    requested,
                )
            return self.get(job_id)

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                f"SELECT {','.join(_FIELDS)} FROM compute_jobs WHERE job_id=?",
                (job_id,),
            ).fetchone()
        return self._decode(row)

    def by_idempotency_key(
        self, key: str, owner_key: str | None = None, *, scoped: bool = True
    ) -> dict | None:
        """The caller's own job for this key, not the installation's.

        This was `WHERE idempotency_key=?` with no owner predicate, while
        `live(scoped=True)` and `for_owner` both scope — and `for_owner`'s own
        docstring calls an optional scope flag "exactly the shape that leaks".
        The consequence was two-sided: the duplicate refusal handed session B
        session A's `job_id` and status, and B could not use a key A happened to
        pick, for work B's own `job_history` and `reconcile` cannot even see.

        `scoped=False` is the deliberate installation-wide read, used by the
        UNIQUE-violation recovery path where the winner may legitimately be
        another owner's row and the caller only needs to know a row exists.
        """
        if not key:
            return None
        sql = f"SELECT {','.join(_FIELDS)} FROM compute_jobs WHERE idempotency_key=?"
        params: list[Any] = [key]
        if scoped:
            owner_sql, owner_params = self._owned_by(owner_key)
            sql += f" AND {owner_sql}"
            params += owner_params
        with self._lock:
            row = self._connection.execute(sql, params).fetchone()
        return self._decode(row)

    def live(self, owner_key: str | None = None, scoped: bool = False) -> list[dict]:
        """Jobs that may still be consuming a remote resource.

        With ``scoped=True`` the result is restricted to one owner (see
        `_owned_by`; ``None`` is an owner too). This is how ``_rehydrate`` keeps
        a restart from handing one session's live jobs — and their harvested
        outputs — to another. ``scoped=False`` (the default) is the
        installation-wide view reconcile and status use.
        """
        placeholders = ",".join("?" for _ in LIVE_STATES)
        sql = (
            f"SELECT {','.join(_FIELDS)} FROM compute_jobs "
            f"WHERE status IN ({placeholders})"
        )
        params: list[Any] = list(LIVE_STATES)
        if scoped:
            owner_sql, owner_params = self._owned_by(owner_key)
            sql += f" AND {owner_sql}"
            params += owner_params
        sql += " ORDER BY created_at"
        with self._lock:
            rows = self._connection.execute(sql, params).fetchall()
        return [self._decode(row) for row in rows if row is not None]

    def for_owner(self, owner_key: str | None, limit: int = 200) -> list[dict]:
        """Every job one owner submitted, live and finished, newest first.

        `live()` answers "what might still be costing money", which is what
        rehydration and reconcile need. A person looking at their remote work
        needs the finished ones too -- a job that failed an hour ago is the one
        they came to look at.

        Scoping is unconditional here, unlike `live(scoped=...)`. There is no
        caller for an installation-wide *history* view, and an optional scope
        flag on a listing is exactly the shape that leaks: it defaults to off,
        and the one caller that forgets it enumerates every session's remote
        work -- submitted commands, hosts, harvest manifests. `job_history`
        had that bug and was fixed the same way.
        """
        owner_sql, params = self._owned_by(owner_key)
        sql = (
            f"SELECT {','.join(_FIELDS)} FROM compute_jobs WHERE {owner_sql} "
            "ORDER BY created_at DESC LIMIT ?"
        )
        params.append(max(1, int(limit)))
        with self._lock:
            rows = self._connection.execute(sql, params).fetchall()
        return [self._decode(row) for row in rows if row is not None]

    def in_sandbox(
        self, owner_key: str | None, provider: str, sandbox_id: str
    ) -> list[dict]:
        """One owner's jobs that went, or may have gone, into one sandbox.

        In the order in which they were put on record. Of jobs without a ``workdir``,
        which all worked in one directory, it decides whose files are in there. So it
        goes by the row and not by ``created_at``, which is wrong once the clock has
        been set back. A row that a restart left at ``staging`` may name no sandbox.
        Its job can have gone into this one, so it is listed too. There is no limit:
        a job that is not listed looks as if it had never been there.
        """
        owner_sql, owner_params = self._owned_by(owner_key)
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {','.join(_FIELDS)} FROM compute_jobs "
                f"WHERE {owner_sql} AND provider=? "
                f"AND (sandbox_id=? OR (sandbox_id IS NULL AND status='staging')) "
                f"ORDER BY rowid",
                (*owner_params, provider, sandbox_id),
            ).fetchall()
        return [self._decode(row) for row in rows if row is not None]

    def page_for_owner(
        self,
        owner_key: str | None,
        *,
        limit: int,
        state: str,
        after: tuple[int, str] | None = None,
    ) -> tuple[list[dict], int, bool]:
        """One bounded page of one owner's jobs, plus that owner's live total.

        `for_owner` returns the newest N and nothing else, so a task older than
        the N most recent rows exists in the record and is invisible on the
        page — including the one that is still running. Two things fix that
        here, and they are one read:

          * a **keyset** position ordered by ``(created_at, job_id)``. The
            original ``ORDER BY created_at DESC LIMIT`` had no tiebreak, so two
            jobs recorded in the same millisecond had no defined order and a
            page boundary between them could repeat one and skip the other.
          * an aggregate over the *same owner scope*, not over the page. The
            count and the rows come from one critical section, so a job
            finishing between them cannot make the response say "1 live" over a
            page that shows none — or the reverse.

        ``after`` is the last row of the previous page as ``(created_at,
        job_id)``; the server has already vouched that it belongs to this owner
        (see `owner_job_created_at`) and to the same state filter (the cursor's
        fingerprint). It is ``None`` for the first page. ``state`` is ``"all"``
        (the record) or ``"live"`` (states that may still be consuming a remote
        resource); the live total is always over all states, which is what makes
        "3 running elsewhere" sayable on a page that shows none of them.

        Returns ``(rows, total_live_count, has_more)``. Both queries run inside
        one ``with self._lock`` block, so a concurrent writer cannot finish a job
        between the page and the count.
        """
        size = max(1, int(limit))
        owner_sql, owner_params = self._owned_by(owner_key)
        where = [owner_sql]
        params: list[Any] = list(owner_params)
        if state == "live":
            placeholders = ",".join("?" for _ in LIVE_STATES)
            where.append(f"status IN ({placeholders})")
            params.extend(LIVE_STATES)
        if after is not None:
            where.append("(created_at < ? OR (created_at = ? AND job_id < ?))")
            params.extend((after[0], after[0], after[1]))

        with self._lock:
            rows = self._connection.execute(
                f"SELECT {','.join(_FIELDS)} FROM compute_jobs "
                f"WHERE {' AND '.join(where)} "
                f"ORDER BY created_at DESC, job_id DESC LIMIT ?",
                (*params, size + 1),
            ).fetchall()
            live_placeholders = ",".join("?" for _ in LIVE_STATES)
            live_row = self._connection.execute(
                f"SELECT COUNT(*) FROM compute_jobs WHERE {owner_sql} "
                f"AND status IN ({live_placeholders})",
                (*owner_params, *LIVE_STATES),
            ).fetchone()

        has_more = len(rows) > size
        rows = rows[:size]
        tasks = [decoded for decoded in (self._decode(row) for row in rows) if decoded]
        return tasks, int(live_row[0]) if live_row else 0, has_more

    def owner_job_created_at(self, owner_key: str | None, job_id: str) -> int | None:
        """The ``created_at`` of one job *if it belongs to this owner*, else None.

        The page cursor names a position as ``(created_at, job_id)`` and carries
        no owner: the owner is the authenticated session's workspace path, which
        must never be encoded into a value a client sends back. This is what
        makes the cursor owner-bound — the anchor row has to be in the caller's
        scope, and its recorded ``created_at`` has to be the one the cursor
        claims, or the cursor names a position in a listing the client is not
        looking at.
        """
        owner_sql, owner_params = self._owned_by(owner_key)
        with self._lock:
            row = self._connection.execute(
                f"SELECT created_at FROM compute_jobs WHERE job_id=? AND {owner_sql}",
                (job_id, *owner_params),
            ).fetchone()
        if row is None or row[0] is None:
            return None
        return int(row[0])

    def get_for_owner(self, owner_key: str | None, job_id: str) -> dict | None:
        """One job if it belongs to this owner, else None.

        Same predicate as `owner_job_created_at`: the workspace path is not a
        value a caller can supply to widen the query. A miss is indistinguishable
        from a job that does not exist.
        """
        if not job_id:
            return None
        owner_sql, owner_params = self._owned_by(owner_key)
        with self._lock:
            row = self._connection.execute(
                f"SELECT {','.join(_FIELDS)} FROM compute_jobs "
                f"WHERE job_id=? AND {owner_sql}",
                (job_id, *owner_params),
            ).fetchone()
        return self._decode(row)

    def list(self, limit: int = 200) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {','.join(_FIELDS)} FROM compute_jobs "
                f"ORDER BY created_at DESC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [self._decode(row) for row in rows if row is not None]

    def delete(self, job_id: str) -> None:
        with self._lock:
            self._connection.execute(
                "DELETE FROM compute_job_events WHERE job_id=?", (job_id,)
            )
            self._connection.execute(
                "DELETE FROM compute_jobs WHERE job_id=?", (job_id,)
            )
            self._connection.commit()

    # --- events ----------------------------------------------------------
    def append_event(self, job_id: str, kind: str, payload: Any = None) -> int:
        """Append one event, allocating the next sequence number.

        The sequence is allocated under the same lock as the insert, so two
        threads recording a transition cannot collide on a number.
        """
        with self._lock:
            row = self._connection.execute(
                "SELECT COALESCE(MAX(seq),0) FROM compute_job_events WHERE job_id=?",
                (job_id,),
            ).fetchone()
            seq = int(row[0]) + 1
            self._connection.execute(
                "INSERT INTO compute_job_events(job_id,seq,kind,at,payload) "
                "VALUES(?,?,?,?,?)",
                (
                    job_id,
                    seq,
                    kind,
                    self._clock_ms(),
                    json.dumps(payload) if payload is not None else None,
                ),
            )
            self._connection.commit()
        return seq

    def events(self, job_id: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT seq,kind,at,payload FROM compute_job_events "
                "WHERE job_id=? ORDER BY seq",
                (job_id,),
            ).fetchall()
        out = []
        for row in rows:
            event = {"seq": row[0], "kind": row[1], "at": row[2]}
            if row[3]:
                try:
                    event["payload"] = json.loads(row[3])
                except (ValueError, TypeError):
                    event["payload"] = row[3]
            out.append(event)
        return out

    @staticmethod
    def _decode(row) -> dict | None:
        if row is None:
            return None
        job = dict(zip(_FIELDS, row))
        for column in ("outputs", "input_versions", "artifact_manifest"):
            if job.get(column):
                try:
                    job[column] = json.loads(job[column])
                except (ValueError, TypeError):
                    pass
        return job


__all__ = ["ComputeJobRepository", "LIVE_STATES"]
