"""Team-mode governance storage: membership, invites, usage, quotas (M2).

Four tables, all additive (INV-1), all behind the same numbered-migration
discipline as storage/team.py:

  project_members  who belongs to which project, with a per-project role.
                   Admins are implicit members of everything and have no
                   rows here; a row's role is 'member' or 'guest'.
  invites          project-scoped, expiring guest invitations. Only
                   ``sha256(token)`` is stored — the raw invite token is
                   printed once by whoever created it (D4-adjacent hygiene:
                   a database read must not mint a working invite).
  usage_ledger     append-only metering rows (M2-5): LLM tokens and kernel
                   CPU seconds, attributed ``(user, project, kind, amount,
                   ref)``. Aggregation happens in SQL here, not in callers.
  quotas           per-user/per-project limits by kind and window (M2-6).
                   The *check* lives here beside the ledger it reads;
                   callers get a verdict, never raw rows.

All four are agent-invisible through ``host.query`` (QUERY_DENYLIST):
invites hold credential digests, and the rest is governance state.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
import time
from typing import Any, Callable

from openai4s.storage.migrations import apply_ddl_script

#: Invite lifetime default (seconds): one week.
INVITE_TTL_S = 7 * 24 * 3600

#: The metering kinds the ledger understands today. Free-form on disk —
#: new kinds must not need a migration — but named here so callers and
#: aggregators cannot drift on spelling.
KIND_LLM_INPUT_TOKENS = "llm_input_tokens"
KIND_LLM_OUTPUT_TOKENS = "llm_output_tokens"
KIND_KERNEL_CPU_S = "kernel_cpu_s"
KIND_SESSIONS_CREATED = "sessions_created"

#: The kinds a *quota* may name. Deliberately narrower than what the ledger
#: records: `kernel_cpu_s` is metered but has no enforcement point yet, and a
#: limit nothing consults is worse than no limit — an admin sets it, believes
#: the resource is capped, and it is not. Refusing the write is what makes the
#: gap visible. Widen this set in the same commit that adds the check.
ENFORCED_QUOTA_KINDS = frozenset(
    {KIND_LLM_INPUT_TOKENS, KIND_LLM_OUTPUT_TOKENS, KIND_SESSIONS_CREATED}
)

_QUOTA_WINDOWS_MS = {
    "day": 24 * 3600 * 1000,
    "week": 7 * 24 * 3600 * 1000,
    "month": 30 * 24 * 3600 * 1000,
}

GOVERNANCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS project_members (
    project_id TEXT NOT NULL,
    user_id    TEXT NOT NULL,
    role       TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('member','guest')),
    UNIQUE (project_id, user_id)
);
CREATE INDEX IF NOT EXISTS ix_project_members_user ON project_members(user_id);
CREATE TABLE IF NOT EXISTS invites (
    token_hash TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    used_at    INTEGER
);
CREATE TABLE IF NOT EXISTS usage_ledger (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    ts         INTEGER NOT NULL,
    user_id    TEXT NOT NULL,
    project_id TEXT,
    kind       TEXT NOT NULL,
    amount     REAL NOT NULL,
    ref        TEXT
);
CREATE INDEX IF NOT EXISTS ix_usage_user_kind_ts ON usage_ledger(user_id, kind, ts);
-- `kind` first, exactly like the user index above. Without it `check_quota`'s
-- `WHERE kind=? AND ts>=? AND project_id=?` could only range-scan on ts and
-- then visit every row to test kind -- and `enforce_llm_quota` runs that twice
-- (once per token kind) before *every* provider request, over a ledger with a
-- 30-day window and no pruning. Dropped by its old name because
-- `CREATE INDEX IF NOT EXISTS` will not redefine an index that already exists.
DROP INDEX IF EXISTS ix_usage_project_ts;
CREATE INDEX IF NOT EXISTS ix_usage_project_kind_ts
    ON usage_ledger(project_id, kind, ts);
CREATE TABLE IF NOT EXISTS quotas (
    scope        TEXT NOT NULL CHECK (scope IN ('user','project')),
    scope_id     TEXT NOT NULL,
    kind         TEXT NOT NULL,
    limit_amount REAL NOT NULL,
    window       TEXT NOT NULL CHECK (window IN ('day','week','month')),
    UNIQUE (scope, scope_id, kind, window)
);
"""


def create_governance_schema(conn: sqlite3.Connection) -> None:
    """Idempotent DDL, called from the numbered Store migration."""
    apply_ddl_script(conn, GOVERNANCE_SCHEMA)


#: H-57: what each metered model call was spent on. Free-form on disk; named
#: here so the call sites and the Usage page cannot drift on spelling.
PURPOSE_AGENT = "agent"
PURPOSE_DELEGATION = "delegation"
PURPOSE_REVIEW = "review"
PURPOSE_REVIEW_RECHECK = "review_recheck"
PURPOSE_REVIEW_FOLLOWUP = "review_followup"
PURPOSE_MEMORY = "memory"
PURPOSE_TITLE = "title"
PURPOSE_SIDE_QUESTION = "side_question"
PURPOSE_COMPACTION = "compaction"
PURPOSE_SCREENING = "screening"
PURPOSE_KERNEL_LLM = "kernel_llm"
PURPOSE_CONTINUATION = "continuation"
PURPOSE_REPRODUCTION = "reproduction"
#: A call that reached the meter without saying what it was for.
PURPOSE_OTHER = "other"
#: An agent call recorded before calls carried a purpose.
PURPOSE_UNATTRIBUTED = "unattributed"

#: H-57 (migration 49). The Action Ledger already holds one row per agent
#: model call; these two tables add what it lacked:
#:   llm_usage_calls   one row per metered model call that is NOT an agent
#:                     call (title, review, memory capture, side question,
#:                     summarizer, screeners, in-kernel ``host.llm``...), which
#:                     until now reached no per-call record at all, and one
#:                     for each send of any call that got no answer and was
#:                     asked again, which no Action Ledger row stands for;
#:   llm_turn_purposes the purpose of each agent turn's calls, keyed like the
#:                     Action Ledger rows they describe. A turn recorded
#:                     before this table existed has no row: "unattributed".
USAGE_PURPOSE_SCHEMA = """
CREATE TABLE IF NOT EXISTS llm_usage_calls (
    call_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    root_frame_id TEXT NOT NULL,
    frame_id      TEXT,
    purpose       TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    usage         TEXT,
    created_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_llm_usage_calls_created
    ON llm_usage_calls(created_at);
CREATE TABLE IF NOT EXISTS llm_turn_purposes (
    root_frame_id TEXT NOT NULL,
    turn_id       TEXT NOT NULL,
    purpose       TEXT NOT NULL,
    PRIMARY KEY (root_frame_id, turn_id)
);
"""


def create_usage_purpose_schema(conn: sqlite3.Connection) -> None:
    """Idempotent DDL for migration 49 (H-57)."""
    apply_ddl_script(conn, USAGE_PURPOSE_SCHEMA)


def invite_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class QuotaExceeded(Exception):
    """A metered action was refused (M2-6). Carries the standard code."""

    code = "QUOTA_EXCEEDED"

    llm_not_started = True

    def __init__(self, message: str, *, scope: str, kind: str, window: str):
        super().__init__(message)
        self.scope = scope
        self.kind = kind
        self.window = window


class GovernanceRepository:
    """Membership, invites, metering, and quota verdicts."""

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

    # --- project membership (M2-1) ---------------------------------------

    def set_member(self, project_id: str, user_id: str, role: str = "member") -> None:
        if role not in ("member", "guest"):
            raise ValueError("role must be 'member' or 'guest'")
        with self._lock:
            self._connection.execute(
                "INSERT INTO project_members(project_id, user_id, role)"
                " VALUES(?,?,?)"
                " ON CONFLICT(project_id, user_id) DO UPDATE SET role=excluded.role",
                (project_id, user_id, role),
            )
            self._connection.commit()

    def remove_member(self, project_id: str, user_id: str) -> bool:
        with self._lock:
            cur = self._connection.execute(
                "DELETE FROM project_members WHERE project_id=? AND user_id=?",
                (project_id, user_id),
            )
            self._connection.commit()
        return cur.rowcount > 0

    def list_members(self, project_id: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT project_id, user_id, role FROM project_members"
                " WHERE project_id=? ORDER BY user_id",
                (project_id,),
            ).fetchall()
        return [dict(zip(("project_id", "user_id", "role"), r)) for r in rows]

    def member_role(self, project_id: str | None, user_id: str) -> str | None:
        if not project_id:
            return None
        with self._lock:
            row = self._connection.execute(
                "SELECT role FROM project_members WHERE project_id=? AND user_id=?",
                (project_id, user_id),
            ).fetchone()
        return str(row[0]) if row else None

    def projects_of(self, user_id: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT project_id, role FROM project_members WHERE user_id=?"
                " ORDER BY project_id",
                (user_id,),
            ).fetchall()
        return [{"project_id": r[0], "role": r[1]} for r in rows]

    def project_is_claimed(self, project_id: str | None) -> bool:
        """Has anybody made this project theirs yet?

        Claimed means it has a **membership** row -- deliberately not "has
        somebody's session in it". Every project a user creates gets a
        creator membership row, so the ones that belong to someone are
        exactly the ones this returns True for. The seeded `default` and
        example projects have no members and never will unless somebody
        adds one, so they stay open: they are the shared scratch space a
        fresh install hands everybody, and closing them behind the first
        person to use them would make team mode arrive broken.

        Using session ownership here instead would also defeat the purpose.
        Session ownership is half of the participation union that creating a
        session grants, so treating it as a claim would let the first
        unauthorized join lock the project for everyone after it.
        """
        if not project_id:
            return False
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM project_members WHERE project_id=? LIMIT 1",
                (project_id,),
            ).fetchone()
        return row is not None

    def is_project_participant(self, project_id: str | None, user_id: str) -> bool:
        """May this user address a project at all (M2-1 authz)?

        A participant is a member (``project_members`` row) OR the owner of
        at least one session in the project (``session_owners``). The second
        clause keeps a member's own project reachable before an admin has
        added a membership row — and keeps single-user 'default'/'proj_example'
        sessions reachable by whoever created them.
        """
        if not project_id or not user_id:
            return False
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM project_members WHERE project_id=? AND user_id=?"
                " UNION SELECT 1 FROM session_owners WHERE project_id=?"
                " AND user_id=? LIMIT 1",
                (project_id, user_id, project_id, user_id),
            ).fetchone()
        return row is not None

    def participant_project_ids(self, user_id: str) -> set[str]:
        """Every project id this user participates in (member or session
        owner) — the filter for a non-admin's project list."""
        if not user_id:
            return set()
        with self._lock:
            rows = self._connection.execute(
                "SELECT project_id FROM project_members WHERE user_id=?"
                " UNION SELECT project_id FROM session_owners WHERE user_id=?"
                " AND project_id IS NOT NULL",
                (user_id, user_id),
            ).fetchall()
        return {str(r[0]) for r in rows if r[0]}

    # --- invites (M2-4) ---------------------------------------------------

    def create_invite(
        self, project_id: str, created_by: str, *, ttl_s: int = INVITE_TTL_S
    ) -> str:
        """Mint an invite; the raw token is returned exactly once."""
        token = secrets.token_urlsafe(24)
        now = self._clock_ms()
        with self._lock:
            self._connection.execute(
                "INSERT INTO invites(token_hash, project_id, created_by,"
                " expires_at, used_at) VALUES(?,?,?,?,NULL)",
                (invite_digest(token), project_id, created_by, now + ttl_s * 1000),
            )
            self._connection.commit()
        return token

    def redeem_invite(self, token: str) -> dict | None:
        """Consume a live invite; None when unknown, expired, or used.

        Single UPDATE with the liveness predicate in its WHERE — two racing
        redemptions cannot both win.
        """
        digest = invite_digest(token or "")
        now = self._clock_ms()
        with self._lock:
            cur = self._connection.execute(
                "UPDATE invites SET used_at=? WHERE token_hash=? AND used_at IS"
                " NULL AND expires_at>?",
                (now, digest, now),
            )
            if cur.rowcount == 0:
                self._connection.commit()
                return None
            row = self._connection.execute(
                "SELECT project_id, created_by FROM invites WHERE token_hash=?",
                (digest,),
            ).fetchone()
            self._connection.commit()
        return {"project_id": row[0], "created_by": row[1]}

    def invite_is_live(self, token: str) -> bool:
        """Is this invite redeemable right now? Consumes nothing.

        `POST /auth/redeem-invite` is unauthenticated, and it answered
        "username 'alice' already exists" before it looked at the token at
        all -- so anyone who could reach the port could enumerate every
        account on the instance for free, and hand the login limiter a
        confirmed target list. The route needs to know the invite is real
        before it says anything about who exists, and it still must not burn
        the token on a username typo. Hence a separate, read-only question.
        """
        digest = invite_digest(token or "")
        now = self._clock_ms()
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM invites WHERE token_hash=? AND used_at IS NULL"
                " AND expires_at>?",
                (digest, now),
            ).fetchone()
        return row is not None

    def reinstate_invite(self, token: str) -> bool:
        """Undo a redemption whose follow-up work failed.

        Redemption marks `used_at` before the account exists, because the
        mark is what makes it single-use under concurrency. If account
        creation then fails (a username race), the invite was consumed for
        nothing — so it is handed back rather than left burnt. Only an
        unexpired invite is reinstated: an expired one stays consumed.
        """
        digest = invite_digest(token or "")
        with self._lock:
            cur = self._connection.execute(
                "UPDATE invites SET used_at=NULL WHERE token_hash=? AND"
                " used_at IS NOT NULL AND expires_at>?",
                (digest, self._clock_ms()),
            )
            self._connection.commit()
        return cur.rowcount > 0

    def list_invites(self, *, project_id: str | None = None) -> list[dict]:
        """Digest-prefixed metadata only — never anything a client could
        turn back into a working token."""
        sql = (
            "SELECT token_hash, project_id, created_by, expires_at, used_at"
            " FROM invites"
        )
        params: tuple = ()
        if project_id:
            sql += " WHERE project_id=?"
            params = (project_id,)
        sql += " ORDER BY expires_at DESC"
        with self._lock:
            rows = self._connection.execute(sql, params).fetchall()
        now = self._clock_ms()
        return [
            {
                "token_prefix": r[0][:12],
                "project_id": r[1],
                "created_by": r[2],
                "expires_at": r[3],
                "used_at": r[4],
                "live": r[4] is None and r[3] > now,
            }
            for r in rows
        ]

    def revoke_invite(self, token_prefix: str) -> bool:
        """Revocation by the listed prefix (the raw token is long gone).

        Prefix-matched with ``substr`` rather than ``LIKE``: ``LIKE`` would
        read ``%`` / ``_`` in the admin-supplied prefix as wildcards, so a
        ``DELETE /team/invites/%`` would revoke *every* live invite at once.
        ``substr(token_hash, 1, len)`` compares literal characters only.
        """
        prefix = str(token_prefix or "")
        if not prefix:
            return False
        with self._lock:
            cur = self._connection.execute(
                "UPDATE invites SET used_at=? WHERE"
                " substr(token_hash, 1, ?) = ? AND used_at IS NULL",
                (self._clock_ms(), len(prefix), prefix),
            )
            self._connection.commit()
        return cur.rowcount > 0

    # --- usage ledger (M2-5) ---------------------------------------------

    def record_usage(
        self,
        *,
        user_id: str,
        kind: str,
        amount: float,
        project_id: str | None = None,
        ref: str | None = None,
    ) -> None:
        if not user_id or amount is None:
            return
        with self._lock:
            self._connection.execute(
                "INSERT INTO usage_ledger(ts, user_id, project_id, kind,"
                " amount, ref) VALUES(?,?,?,?,?,?)",
                (self._clock_ms(), user_id, project_id, kind, float(amount), ref),
            )
            self._connection.commit()

    def usage_summary(
        self,
        *,
        since_ms: int | None = None,
        user_id: str | None = None,
        project_id: str | None = None,
    ) -> list[dict]:
        clauses, params = [], []
        if since_ms is not None:
            clauses.append("ts>=?")
            params.append(since_ms)
        if user_id:
            clauses.append("user_id=?")
            params.append(user_id)
        if project_id:
            clauses.append("project_id=?")
            params.append(project_id)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        with self._lock:
            rows = self._connection.execute(
                "SELECT user_id, project_id, kind, SUM(amount) AS total,"
                " COUNT(*) AS events FROM usage_ledger"
                + where
                + " GROUP BY user_id, project_id, kind"
                " ORDER BY user_id, project_id, kind",
                params,
            ).fetchall()
        return [
            {
                "user_id": r[0],
                "project_id": r[1],
                "kind": r[2],
                "total": r[3],
                "events": r[4],
            }
            for r in rows
        ]

    # --- personal usage page (G-128) -------------------------------------

    def personal_usage(
        self,
        *,
        since_ms: int,
        until_ms: int | None = None,
        user_id: str | None = None,
        tz_offset_minutes: int = 0,
        cost_of: Callable[[str, dict[str, int]], float | None] | None = None,
    ) -> dict[str, Any]:
        """Token use from the model calls already recorded, by day, session and model.

        Read from the Action Ledger (``action_groups``): one row per model call
        the Engine made, with the provider's usage as it was reported. Nothing
        here meters anything new. ``user_id`` limits the read to the sessions
        that person owns (team mode); ``None`` reads every session (a
        single-user install). Sessions imported from a package are left out:
        their calls were spent on another installation.

        Each bucket carries ``calls``, ``fresh_input`` (input not read from the
        provider's cache), ``cached_input``, ``output``, ``reasoning`` (part of
        ``output``) and ``unknown_calls``: calls whose usage the provider did
        not report, which are counted but add no tokens.

        G-129: with ``cost_of(model, tokens)`` -- the user's own prices --
        each bucket also carries ``cost`` (the estimate over the calls it could
        price) and ``unpriced_calls`` (calls of a model without a price, or
        without reported usage).

        H-57: ``llm_usage_calls`` is read too: one row per model call that is
        not an agent call (titles, reviews, memory capture, side questions,
        the summarizer, the screeners, ``host.llm``), and one with unknown
        usage per send that any call abandoned unanswered and asked again, an
        agent or a delegation call's included, which no Action Ledger row
        stands for. ``purposes`` splits every call by what it was spent on.
        The day, session and model tables count the same calls, so all four
        add up to the same total. An agent call recorded before purposes
        existed is ``unattributed``; a call that reached the meter without a
        purpose is ``other``.
        """
        until = self._clock_ms() if until_ms is None else int(until_ms)
        params: list[Any] = []
        owner = ""
        if user_id:
            owner = (
                " JOIN session_owners o ON o.session_id ="
                " COALESCE(f.root_frame_id, g.root_frame_id) AND o.user_id = ?"
            )
            params.append(user_id)
        params += [int(since_ms), until]
        sql = (
            "SELECT COALESCE(f.root_frame_id, g.root_frame_id), g.model, g.usage,"
            " g.created_at, r.frame_id, r.name, r.task_summary, r.project_id,"
            " p.purpose"
            " FROM action_groups g"
            " LEFT JOIN frames f ON f.frame_id = g.root_frame_id"
            " LEFT JOIN frames r ON r.frame_id ="
            " COALESCE(f.root_frame_id, g.root_frame_id)"
            " LEFT JOIN llm_turn_purposes p ON p.root_frame_id = g.root_frame_id"
            " AND p.turn_id = g.turn_id"
            + owner
            + " WHERE g.created_at >= ? AND g.created_at <= ?"
            " AND g.kind IN ('code','native_tools','finalize','no_action')"
            " AND g.root_frame_id NOT IN (SELECT root_frame_id FROM action_groups"
            " WHERE kind = 'session_import')"
            " ORDER BY g.created_at"
        )
        side_params: list[Any] = []
        side_owner = ""
        if user_id:
            side_owner = (
                " JOIN session_owners o ON o.session_id = c.root_frame_id"
                " AND o.user_id = ?"
            )
            side_params.append(user_id)
        side_params += [int(since_ms), until]
        side_sql = (
            "SELECT c.root_frame_id, c.model, c.usage, c.created_at, r.frame_id,"
            " r.name, r.task_summary, r.project_id, c.purpose"
            " FROM llm_usage_calls c"
            " LEFT JOIN frames r ON r.frame_id = c.root_frame_id"
            + side_owner
            + " WHERE c.created_at >= ? AND c.created_at <= ?"
            " ORDER BY c.created_at"
        )
        with self._lock:
            agent_rows = [
                (*row[:8], row[8] or PURPOSE_UNATTRIBUTED)
                for row in self._connection.execute(sql, params).fetchall()
            ]
            side_rows = [
                (*row[:8], row[8] or PURPOSE_OTHER)
                for row in self._connection.execute(side_sql, side_params).fetchall()
            ]
        rows = sorted(agent_rows + side_rows, key=lambda row: int(row[3] or 0))

        def bucket() -> dict[str, Any]:
            row: dict[str, Any] = {
                "calls": 0,
                "fresh_input": 0,
                "cached_input": 0,
                "output": 0,
                "reasoning": 0,
                "unknown_calls": 0,
            }
            if cost_of is not None:
                row.update(cost=0.0, unpriced_calls=0)
            return row

        def add(
            target: dict[str, Any], tokens: dict[str, int] | None, cost: float | None
        ) -> None:
            target["calls"] += 1
            if cost_of is not None:
                if cost is None:
                    target["unpriced_calls"] += 1
                else:
                    target["cost"] += cost
            if tokens is None:
                target["unknown_calls"] += 1
                return
            for key, value in tokens.items():
                target[key] += value

        shift_s = int(tz_offset_minutes) * 60

        def day_of(ms: int) -> str:
            return time.strftime("%Y-%m-%d", time.gmtime(ms / 1000 + shift_s))

        days: dict[str, dict[str, Any]] = {}
        cursor = int(since_ms)
        while cursor <= until:
            days.setdefault(day_of(cursor), bucket())
            cursor += 86_400_000
        days.setdefault(day_of(until), bucket())
        sessions: dict[str, dict[str, Any]] = {}
        models: dict[str, dict[str, Any]] = {}
        purposes: dict[str, dict[str, Any]] = {}
        total = bucket()
        for (
            session_id,
            model,
            raw,
            created,
            live,
            name,
            summary,
            project,
            purpose,
        ) in rows:
            tokens = _call_tokens(raw)
            model_key = str(model or "")
            cost = (
                cost_of(model_key, tokens)
                if cost_of is not None and tokens is not None
                else None
            )
            add(total, tokens, cost)
            add(days.setdefault(day_of(int(created)), bucket()), tokens, cost)
            model_row = models.get(model_key)
            if model_row is None:
                model_row = models[model_key] = {"model": model_key, **bucket()}
            add(model_row, tokens, cost)
            session = sessions.get(session_id)
            if session is None:
                session = sessions[session_id] = {
                    "session_id": session_id,
                    "name": str(name or summary or ""),
                    "project_id": project,
                    "deleted": live is None,
                    "last_call_at": 0,
                    "models": {},
                    **bucket(),
                }
            add(session, tokens, cost)
            session["last_call_at"] = max(session["last_call_at"], int(created))
            per_model = session["models"].setdefault(model_key, bucket())
            add(per_model, tokens, cost)
            purpose_key = str(purpose or PURPOSE_OTHER)
            purpose_row = purposes.get(purpose_key)
            if purpose_row is None:
                purpose_row = purposes[purpose_key] = {
                    "purpose": purpose_key,
                    **bucket(),
                }
            add(purpose_row, tokens, cost)

        def size(row: dict[str, Any]) -> int:
            return int(row["fresh_input"] + row["cached_input"] + row["output"])

        return {
            "since_ms": int(since_ms),
            "until_ms": until,
            "total": total,
            "days": [{"day": day, **row} for day, row in sorted(days.items())],
            "sessions": sorted(
                sessions.values(), key=lambda row: (-size(row), -row["last_call_at"])
            ),
            "models": sorted(models.values(), key=lambda row: -size(row)),
            "purposes": sorted(
                purposes.values(), key=lambda row: (-size(row), -row["calls"])
            ),
        }

    # --- per-call purpose (H-57) -------------------------------------------

    def record_llm_call(
        self,
        *,
        root_frame_id: str,
        frame_id: str | None,
        purpose: str,
        model: str,
        usage: dict[str, int] | None,
    ) -> None:
        """One metered model call that is not an agent call, with its purpose."""
        with self._lock:
            self._connection.execute(
                "INSERT INTO llm_usage_calls(root_frame_id, frame_id, purpose,"
                " model, usage, created_at) VALUES(?,?,?,?,?,?)",
                (
                    root_frame_id,
                    frame_id,
                    purpose,
                    model,
                    json.dumps(usage) if usage else None,
                    self._clock_ms(),
                ),
            )
            self._connection.commit()

    def record_turn_purpose(self, frame_id: str, turn_id: str, purpose: str) -> None:
        """What one agent turn's calls were for; the first answer stands."""
        with self._lock:
            self._connection.execute(
                "INSERT OR IGNORE INTO llm_turn_purposes(root_frame_id, turn_id,"
                " purpose) VALUES(?,?,?)",
                (frame_id, turn_id, purpose),
            )
            self._connection.commit()

    # --- quotas (M2-6) ----------------------------------------------------

    def set_quota(
        self,
        *,
        scope: str,
        scope_id: str,
        kind: str,
        limit_amount: float,
        window: str,
    ) -> None:
        if scope not in ("user", "project"):
            raise ValueError("scope must be 'user' or 'project'")
        if window not in _QUOTA_WINDOWS_MS:
            raise ValueError(f"window must be one of {sorted(_QUOTA_WINDOWS_MS)}")
        if kind not in ENFORCED_QUOTA_KINDS:
            raise ValueError(
                f"kind must be one of {sorted(ENFORCED_QUOTA_KINDS)}; a quota "
                f"on {kind!r} would be recorded and never consulted"
            )
        with self._lock:
            self._connection.execute(
                "INSERT INTO quotas(scope, scope_id, kind, limit_amount, window)"
                " VALUES(?,?,?,?,?)"
                " ON CONFLICT(scope, scope_id, kind, window)"
                " DO UPDATE SET limit_amount=excluded.limit_amount",
                (scope, scope_id, kind, float(limit_amount), window),
            )
            self._connection.commit()

    def clear_unknown_usage(
        self,
        *,
        scope: str,
        scope_id: str,
        kind: str,
        window: str,
        actor: str = "system",
    ) -> int:
        """Retire the ``*_unknown`` rows that are refusing one quota window.

        ``check_quota`` refuses on the mere PRESENCE of an ``llm_*_unknown``
        row, which is the correct fail-closed answer to "we billed something
        and cannot say how much" — but the ledger is append-only and nothing
        else deletes from it, so a single unattested reply closed a window for
        as long as ``window`` lasts. The only escape was ``delete_quota``:
        removing the cap to clear a bookkeeping artifact, which is the one
        outcome a quota exists to prevent.

        This does not forgive spend. It deletes only the ``_unknown`` markers
        inside the window; every measured row stays, so the numeric limit still
        applies immediately afterwards. The audit row commits with the clear:
        an audit failure must leave the unknown-spend evidence and its quota
        refusal intact. The operator's assertion that they investigated the
        unmeasured spend is the durable evidence that replaces the markers.
        """
        if scope not in ("user", "project"):
            raise ValueError("scope must be 'user' or 'project'")
        if window not in _QUOTA_WINDOWS_MS:
            raise ValueError(f"window must be one of {sorted(_QUOTA_WINDOWS_MS)}")
        if kind not in (KIND_LLM_INPUT_TOKENS, KIND_LLM_OUTPUT_TOKENS):
            raise ValueError(
                f"kind must be one of "
                f"{sorted((KIND_LLM_INPUT_TOKENS, KIND_LLM_OUTPUT_TOKENS))}; "
                f"no other kind records an unknown marker"
            )
        # The same WHERE `check_quota` refuses on, so clearing cannot leave a
        # row the gate would still see.
        column = "user_id" if scope == "user" else "project_id"
        with self._lock:
            now = self._clock_ms()
            since = now - _QUOTA_WINDOWS_MS[window]
            # Only roll back a transaction this operation successfully began.
            self._connection.execute("BEGIN IMMEDIATE")
            try:
                cur = self._connection.execute(
                    f"DELETE FROM usage_ledger WHERE kind=? AND ts>=? AND {column}=?",
                    (f"{kind}_unknown", since, scope_id),
                )
                cleared = int(cur.rowcount or 0)
                self._connection.execute(
                    "INSERT INTO team_audit_log(ts, actor, action, target, detail)"
                    " VALUES(?,?,?,?,?)",
                    (
                        now,
                        actor,
                        "usage_unknown_cleared",
                        f"{scope}:{scope_id}",
                        f"{kind}/{window} cleared={cleared}",
                    ),
                )
                self._connection.commit()
            except BaseException:
                self._connection.rollback()
                raise
        return cleared

    def delete_quota(
        self, *, scope: str, scope_id: str, kind: str, window: str
    ) -> bool:
        with self._lock:
            cur = self._connection.execute(
                "DELETE FROM quotas WHERE scope=? AND scope_id=? AND kind=?"
                " AND window=?",
                (scope, scope_id, kind, window),
            )
            self._connection.commit()
        return cur.rowcount > 0

    def list_quotas(self) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT scope, scope_id, kind, limit_amount, window FROM quotas"
                " ORDER BY scope, scope_id, kind, window"
            ).fetchall()
        return [
            dict(zip(("scope", "scope_id", "kind", "limit_amount", "window"), r))
            for r in rows
        ]

    def check_quota(
        self,
        *,
        user_id: str,
        project_id: str | None,
        kind: str,
        projected: float = 0.0,
    ) -> None:
        """Raise :class:`QuotaExceeded` when a metered action must be refused.

        Consumption is measured from the ledger over a sliding window. A
        limit of 0 means "none allowed". No quota rows -> allowed.

        ``projected`` is spend a caller is ABOUT to commit and that no ledger
        row can describe yet, counted as though it were already recorded. The
        ledger is written only after a call returns, so without it a caller
        that starts N requests concurrently gets N independent "yes" answers
        from the same pre-spend state: measured at 32 concurrent `host.llm`
        fan-out items putting 1280 tokens through a 100-token window, where a
        serialised caller is refused on its fourth. Defaults to 0, which is
        exactly the previous behaviour.
        """
        with self._lock:
            rows = self._connection.execute(
                "SELECT scope, scope_id, limit_amount, window FROM quotas"
                " WHERE kind=? AND ((scope='user' AND scope_id=?)"
                " OR (scope='project' AND scope_id=?))",
                (kind, user_id, project_id or ""),
            ).fetchall()
            if not rows:
                return
            now = self._clock_ms()
            for scope, scope_id, limit_amount, window in rows:
                since = now - _QUOTA_WINDOWS_MS[str(window)]
                if scope == "user":
                    where, param = "user_id=?", user_id
                else:
                    where, param = "project_id=?", scope_id
                if kind in (KIND_LLM_INPUT_TOKENS, KIND_LLM_OUTPUT_TOKENS):
                    unknown = self._connection.execute(
                        f"SELECT 1 FROM usage_ledger WHERE kind=? AND ts>=? AND {where} LIMIT 1",
                        (f"{kind}_unknown", since, param),
                    ).fetchone()
                    if unknown:
                        raise QuotaExceeded(
                            f"{scope} {kind} usage is unknown for this quota window",
                            scope=str(scope),
                            kind=str(kind),
                            window=str(window),
                        )
                used = self._connection.execute(
                    f"SELECT COALESCE(SUM(amount), 0) FROM usage_ledger"
                    f" WHERE kind=? AND ts>=? AND {where}",
                    (kind, since, param),
                ).fetchone()[0]
                if float(used) + float(projected) >= float(limit_amount):
                    raise QuotaExceeded(
                        f"{scope} {kind} quota exhausted"
                        f" ({used:g}/{limit_amount:g} per {window})",
                        scope=str(scope),
                        kind=str(kind),
                        window=str(window),
                    )


def _call_tokens(raw: Any) -> dict[str, int] | None:
    """One model call's usage as the usage page counts it, or None if unknown.

    ``input_tokens`` includes the part read from the provider's cache
    (``cache_read``), so new input is the difference. A call with no usage
    dict, or one whose input or output counter is missing or not a
    non-negative integer, is unknown: counted as a call, never as zero tokens.
    """
    try:
        usage = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(usage, dict):
        return None

    def count(key: str, required: bool) -> int | None:
        value = usage.get(key)
        if value is None:
            return None if required else 0
        if isinstance(value, bool):
            return None
        try:
            number = int(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return number if number >= 0 else None

    input_tokens = count("input_tokens", True)
    output = count("output_tokens", True)
    cached = count("cache_read", False)
    reasoning = count("reasoning_tokens", False)
    if input_tokens is None or output is None or cached is None or reasoning is None:
        return None
    cached = min(cached, input_tokens)
    return {
        "fresh_input": input_tokens - cached,
        "cached_input": cached,
        "output": output,
        "reasoning": min(reasoning, output),
    }


__all__ = [
    "ENFORCED_QUOTA_KINDS",
    "GovernanceRepository",
    "INVITE_TTL_S",
    "KIND_KERNEL_CPU_S",
    "KIND_LLM_INPUT_TOKENS",
    "KIND_LLM_OUTPUT_TOKENS",
    "KIND_SESSIONS_CREATED",
    "QuotaExceeded",
    "PURPOSE_AGENT",
    "PURPOSE_COMPACTION",
    "PURPOSE_CONTINUATION",
    "PURPOSE_DELEGATION",
    "PURPOSE_KERNEL_LLM",
    "PURPOSE_MEMORY",
    "PURPOSE_OTHER",
    "PURPOSE_REPRODUCTION",
    "PURPOSE_REVIEW",
    "PURPOSE_REVIEW_FOLLOWUP",
    "PURPOSE_REVIEW_RECHECK",
    "PURPOSE_SCREENING",
    "PURPOSE_SIDE_QUESTION",
    "PURPOSE_TITLE",
    "PURPOSE_UNATTRIBUTED",
    "create_governance_schema",
    "create_usage_purpose_schema",
    "invite_digest",
]


#: Pre-spend promises, keyed by the SESSION OWNER -- the same identity the
#: quota is keyed by. It lived on the `LLMService` instance first, which is a
#: different key: `host.delegate` gives every child its own dispatcher and so
#: its own service, and each one then saw an empty in-flight total and was
#: admitted against the same unspent window. Measured linear, 1/2/4/8 calls for
#: 1/2/4/8 dispatchers, up to the 48-child fanout cap.
_INFLIGHT_LOCK = threading.Lock()
_INFLIGHT: dict[tuple[str, str, str], list[list[float]]] = {}
#: A promise this old is treated as lost rather than held. Releases run in a
#: `finally`, so this is for the case a `finally` cannot cover -- a killed
#: thread. Without it a single lost release would shrink a TEAM's window until
#: the daemon restarted, which is the trade this codebase has already refused
#: once: a claim outliving its operation is worse than the overshoot it stops.
#:
#: Derived from the caller's own deadline, never fixed. It was a flat 900s,
#: and `LLMConfig.total_timeout_s` validates up to 3600: on an install that
#: raised it, a promise expired while its provider request was still running,
#: the window read as unspent, and the `finally` release then removed nothing.
#: A TTL shorter than the call it covers is not a safety net, it is the bug.
_INFLIGHT_TTL_FLOOR_S = 900.0
#: Slack between the call's deadline and its promise expiring, so the release
#: always wins the race against the sweep.
_INFLIGHT_TTL_MARGIN_S = 120.0


def _inflight_ttl(ttl_s: float | None) -> float:
    try:
        requested = float(ttl_s or 0.0)
    except (TypeError, ValueError):
        requested = 0.0
    if requested <= 0:
        return _INFLIGHT_TTL_FLOOR_S
    return max(_INFLIGHT_TTL_FLOOR_S, requested + _INFLIGHT_TTL_MARGIN_S)


#: One unpriceable call at a time per owner, for the same reason.
_SOLO_LOCK = threading.Lock()
_SOLO: dict[tuple[str, str], threading.Semaphore] = {}


def _live_total(key: tuple[str, str, str], now: float) -> float:
    entries = _INFLIGHT.get(key)
    if not entries:
        return 0.0
    entries[:] = [entry for entry in entries if entry[0] > now]
    if not entries:
        _INFLIGHT.pop(key, None)
        return 0.0
    return sum(entry[1] for entry in entries)


def _solo_slot(user_id: str, project: str) -> threading.Semaphore:
    with _SOLO_LOCK:
        return _SOLO.setdefault((user_id, project), threading.Semaphore(1))


def _resolve_owner(store: Any, frame_id: str) -> tuple[Any, Any, str, str] | None:
    """(governance, team, user_id, project) for a frame, or None when inert."""
    governance = getattr(store, "governance", None)
    team = getattr(store, "team", None)
    if governance is None or team is None:
        return None
    try:
        scope = store.resolve_frame_scope(frame_id)
        root = scope["root_frame_id"]
        owner = team.session_owner(root)
    except Exception:  # noqa: BLE001 - a broken lookup reads as unowned
        return None
    if owner is None:
        return None  # single-user and unowned sessions stay inert (INV-1)
    return (
        governance,
        team,
        str(owner["user_id"]),
        str(owner["project_id"] or scope.get("project_id") or ""),
    )


def _check(
    governance: Any,
    team: Any,
    user_id: str,
    project: str,
    amounts: tuple[float, float],
) -> None:
    """The frozen contract: a broken check admits and audits, only QuotaExceeded escapes."""
    try:
        for kind, amount in (
            (KIND_LLM_INPUT_TOKENS, amounts[0]),
            (KIND_LLM_OUTPUT_TOKENS, amounts[1]),
        ):
            governance.check_quota(
                user_id=user_id,
                project_id=project or None,
                kind=kind,
                projected=amount,
            )
    except QuotaExceeded:
        raise
    except Exception as error:  # noqa: BLE001
        try:
            team.audit(
                actor=user_id,
                action="quota_check_failed",
                detail=str(error)[:200],
            )
        except Exception:  # noqa: BLE001
            pass


def reserve_session_llm_spend(
    store: Any,
    frame_id: str,
    *,
    projected_input: float = 0.0,
    projected_output: float = 0.0,
    ttl_s: float | None = None,
) -> Callable[[], None]:
    """Gate a request against the ledger PLUS this owner's unrecorded promises.

    Returns the release, which the caller MUST run in a `finally`. Inert
    without an owner row, so a single-user daemon and the CLI are unchanged.

    The check sees what OTHER requests have promised, never the caller's own
    bound: these bounds carry a wire allowance and the transport's retry
    ceiling, so charging a call for itself would price one 40-token request at
    ~3.8k and let a 100-token window admit nothing at all.

    A request nobody could price promises nothing, so it takes this owner's
    single slot instead and runs alone -- otherwise "unpriceable" is free, and
    making a request unpriceable has been cell-controllable three times.
    """
    resolved = _resolve_owner(store, frame_id)
    if resolved is None:
        return _noop
    governance, team, user_id, project = resolved
    unpriced = not projected_input and not projected_output
    slot = _solo_slot(user_id, project) if unpriced else None
    if slot is not None:
        slot.acquire()
    try:
        now = time.monotonic()
        deadline = now + _inflight_ttl(ttl_s)
        claims: list[tuple[tuple[str, str, str], list[float]]] = []
        with _INFLIGHT_LOCK:
            # Check and claim under one lock, or two callers read the same
            # pending total and both add to it.
            _check(
                governance,
                team,
                user_id,
                project,
                (
                    _live_total((user_id, project, KIND_LLM_INPUT_TOKENS), now),
                    _live_total((user_id, project, KIND_LLM_OUTPUT_TOKENS), now),
                ),
            )
            for kind, amount in (
                (KIND_LLM_INPUT_TOKENS, float(projected_input)),
                (KIND_LLM_OUTPUT_TOKENS, float(projected_output)),
            ):
                if amount <= 0:
                    continue
                key = (user_id, project, kind)
                entry = [deadline, amount]
                _INFLIGHT.setdefault(key, []).append(entry)
                claims.append((key, entry))
    except BaseException:
        # A refusal must not keep the slot. It did, in one revision of the
        # per-instance version: every later unpriceable call then blocked
        # forever, a port dead for the life of the daemon.
        if slot is not None:
            slot.release()
        raise

    released = False

    def release() -> None:
        nonlocal released
        if released:
            return
        released = True
        with _INFLIGHT_LOCK:
            for key, entry in claims:
                entries = _INFLIGHT.get(key)
                if not entries:
                    continue
                try:
                    entries.remove(entry)
                except ValueError:
                    pass
                if not entries:
                    _INFLIGHT.pop(key, None)
        if slot is not None:
            slot.release()

    return release


def _noop() -> None:
    return None


def enforce_session_llm_quota(
    store: Any,
    frame_id: str,
    *,
    projected_input: float = 0.0,
    projected_output: float = 0.0,
) -> None:
    """The pre-call LLM quota gate, for entry points outside ``SessionRunner``.

    ``SessionRunner.enforce_llm_quota`` is bound to a Web session and looks the
    owner up by the id it is handed. This one resolves the frame to its session
    root first, because its callers -- the in-kernel ``host.llm`` loop and the
    context summarizer -- run under a *delegated child's* frame as often as
    under the root, and an unresolved child has no owner row at all. Gating on
    the resolved root is the difference between the gate applying to a fan-out
    and silently not applying to it.

    ``projected_*`` are the caller's pre-spend upper bounds for THIS request,
    charged per kind. Split per kind on purpose: a combined figure compared
    against either limit over-refuses -- a 100-byte prompt with
    ``max_tokens=4000`` would be turned away by a 1000-token INPUT quota it
    never threatened.

    Frozen decision, shared with its sibling: a *broken* check admits and
    audits -- availability over bookkeeping. Only ``QuotaExceeded`` escapes.
    """
    governance = getattr(store, "governance", None)
    team = getattr(store, "team", None)
    if governance is None or team is None:
        return
    try:
        scope = store.resolve_frame_scope(frame_id)
        root = scope["root_frame_id"]
        owner = team.session_owner(root)
    except Exception:  # noqa: BLE001 - a broken lookup reads as unowned
        return
    if owner is None:
        return  # single-user and unowned sessions stay inert (INV-1)
    project = owner["project_id"] or scope.get("project_id")
    try:
        for kind, amount in (
            (KIND_LLM_INPUT_TOKENS, projected_input),
            (KIND_LLM_OUTPUT_TOKENS, projected_output),
        ):
            governance.check_quota(
                user_id=owner["user_id"],
                project_id=project,
                kind=kind,
                projected=amount,
            )
    except QuotaExceeded:
        raise
    except Exception as error:  # noqa: BLE001
        try:
            team.audit(
                actor=owner["user_id"],
                action="quota_check_failed",
                detail=str(error)[:200],
            )
        except Exception:  # noqa: BLE001
            pass


def record_principal_llm_usage(
    store: Any, user_id: str | None, usage: Any, *, prefix: str
) -> None:
    """Attribute spend that belongs to a person but to no session.

    The capability probe is the case: a real billed request with no frame to
    charge. ``prefix`` names a kind outside ``ENFORCED_QUOTA_KINDS``, so the
    spend is visible in ``/team/usage`` and can never refuse anything -- a
    probe that could close its own window would go dark exactly when an
    operator is diagnosing what broke it.
    """
    try:
        from openai4s.llm.usage import measured_usage

        counters = measured_usage(usage)
        governance = getattr(store, "governance", None)
        if governance is None or not user_id:
            return
        for suffix, key in (
            ("input_tokens", "input_tokens"),
            ("output_tokens", "output_tokens"),
        ):
            amount = counters.get(key)
            if amount:
                governance.record_usage(
                    user_id=user_id,
                    kind=f"{prefix}_{suffix}",
                    amount=float(amount),
                )
    except Exception:  # noqa: BLE001 - metering never breaks the call it meters
        pass


def record_review_llm_usage(
    store: Any,
    root_frame_id: str,
    usage: Any,
    *,
    purpose: str = PURPOSE_REVIEW,
    model: str | None = None,
) -> None:
    """Charge a Reviewer call, without letting an unmeasurable one lock a window.

    Measured tokens go to the enforced kinds: a review is real spend, not
    cosmetic overhead like a session title. What is different is where the
    tokens come from. The Reviewer deliberately runs on a DIFFERENT model --
    independence from the producing Agent is the point -- so its provider is
    one the daemon picked, not one the member chose. A provider that answers
    without a usage block therefore writes ``llm_*_unknown`` against a member
    whose own traffic is perfectly measurable, and ``check_quota`` refuses
    their whole window on its presence. Being locked out of your session
    because the *reviewer's* endpoint is terse is not a bookkeeping
    inconvenience; it is an outage with no diagnosis attached.

    Visible and non-enforcing is the same answer the session titler got, for
    the same structural reason: the member cannot choose, refuse, or even see
    the endpoint whose silence would refuse them.
    """
    record_session_llm_usage(
        store,
        root_frame_id,
        usage,
        unmeasured_kind="llm_review_unmeasured",
        purpose=purpose,
        # A review adds up several calls, so its total no longer carries the
        # model `llm.chat` stamped on each: the caller names the Reviewer's.
        model=model,
    )


def record_screening_llm_usage(store: Any, root_frame_id: str, usage: Any) -> None:
    """Charge a security screener's tokens without letting it refuse anything.

    The three pre-execution screeners -- the code classifier, the injection
    scan and the biosecurity trajectory screen -- are real billed provider
    calls the member never asked for, and until now none of them reached a
    ledger at all. They are metered here rather than through
    ``record_session_llm_usage`` directly because of the one thing a screener
    must never be able to do.

    BOTH halves stay outside ``ENFORCED_QUOTA_KINDS``, which is the whole
    reason this is a separate function. The screeners are deliberately never
    GATED -- a quota refusal there would not save the tokens, it would execute
    the cell, or hand the model the tool output, with the screen switched off.
    A charge that can refuse but cannot be refused is the worst of both: the
    member is denied their next turn for spend they never requested and could
    not have avoided. Worse for the injection scan, whose prompt is 16 KB of
    text an attacker chose: a page that makes the agent fetch enough of it
    would consume a member's window through a control meant to protect them.

    So measured screening tokens record ``llm_screening_input_tokens`` /
    ``llm_screening_output_tokens`` -- visible in ``/team/usage``, able to
    refuse nothing -- which is the shape ``record_principal_llm_usage`` already
    uses for the capability probe, and for the same stated reason: a call that
    could close its own window would go dark exactly when an operator is
    diagnosing what broke it.

    The unmeasured case needs its own name for a second reason.
    ``check_quota`` refuses an entire window on the mere presence of an
    ``llm_*_unknown`` row, and a provider that answers without a usage block
    is enough to mint one.
    """
    record_session_llm_usage(
        store,
        root_frame_id,
        usage,
        unmeasured_kind="llm_screening_unmeasured",
        kind_prefix="llm_screening",
        purpose=PURPOSE_SCREENING,
    )


def _record_call_purpose(
    store: Any,
    frame_id: str,
    usage: Any,
    purpose: str | None,
    model: str | None,
    turn_id: str | None,
) -> None:
    """H-57: the per-call purpose record. Its own try: never fails the call.

    A send the call abandoned unanswered and asked again (``usage``'s
    ``unanswered_sends``) gets a row of its own with unknown usage. For an
    agent call too: the Action Ledger has a row for the send that answered,
    and none for the one before it.
    """
    try:
        from openai4s.llm.usage import measured_usage, unanswered_sends

        governance = getattr(store, "governance", None)
        if governance is None or not frame_id:
            return
        frame = str(frame_id)
        try:
            root = str(store.resolve_frame_scope(frame)["root_frame_id"] or frame)
        except Exception:  # noqa: BLE001 - an unresolved frame is its own root
            root = frame
        name = str(model or getattr(usage, "model", "") or "")
        if turn_id:
            call_purpose = (
                PURPOSE_DELEGATION if root != frame else (purpose or PURPOSE_AGENT)
            )
            governance.record_turn_purpose(frame, str(turn_id), call_purpose)
        else:
            call_purpose = str(purpose or PURPOSE_OTHER)
            counters = dict(measured_usage(usage))
            governance.record_llm_call(
                root_frame_id=root,
                frame_id=frame,
                purpose=call_purpose,
                model=name,
                usage=counters or None,
            )
        for _ in range(unanswered_sends(usage)):
            governance.record_llm_call(
                root_frame_id=root,
                frame_id=frame,
                purpose=call_purpose,
                model=name,
                usage=None,
            )
    except Exception:  # noqa: BLE001 - metering must not break the call
        pass


def record_session_llm_usage(
    store: Any,
    root_frame_id: str,
    usage: Any,
    *,
    unmeasured_kind: str | None = None,
    kind_prefix: str = "llm",
    purpose: str | None = None,
    model: str | None = None,
    turn_id: str | None = None,
) -> None:
    """Charge one provider call's tokens to the session's owner (M2-5).

    H-57: and record what the call was for, in every install (not only a
    team one), so the Usage page can split the spend. ``purpose`` names it;
    a call that names none is recorded as ``other`` rather than dropped. An
    agent call (``turn_id`` given, its tokens already in the Action Ledger)
    records only its turn's purpose, so nothing is counted twice; a
    delegated child's turn is ``delegation`` whatever its runner said.

    The single metering hook for every LLM call the daemon makes on a
    SESSION's behalf: the turn ledger, the reviewer, the in-kernel
    ``host.llm`` inner loop, the context summarizer and the session titler.
    A call with no session does not come here -- the capability probe
    attributes to the acting principal through ``record_principal_llm_usage``
    instead. Keep that list honest rather than letting this sentence grow
    back into a claim the code does not carry: it was false for four real,
    billed call sites before they were wired.

    It exists as a function rather than as code inside
    the turn ledger because the reviewer reaches the provider through its
    own port, and it was billing only the legacy per-frame counters -- so a
    member could run reviews forever without the ledger the quota check
    reads ever advancing. Two writers of the same fact drift; one function
    called from two places does not.

    With no ownership row it reads and never writes (INV-1). Metering must
    never break the call it meters, so every failure here is swallowed.

    One call to this can stand for more than one provider call: a send that
    got no byte of an answer is asked again once, and the provider may have
    billed the abandoned one (``unanswered_sends`` on ``usage``). Each such
    send is charged as a call whose usage is unknown, exactly as a call that
    reached the provider and brought nothing back is charged.
    """
    _record_call_purpose(store, root_frame_id, usage, purpose, model, turn_id)
    try:
        # Inside the try, not above it: reading the evidence off a
        # caller-supplied usage object is metering work like the rest, and the
        # contract above is that none of it may fail the call it meters.
        from openai4s.llm.usage import measured_usage, unanswered_sends

        counters = measured_usage(usage)
        unanswered = unanswered_sends(usage)
        governance = getattr(store, "governance", None)
        team = getattr(store, "team", None)
        if governance is None or team is None:
            return
        scope = store.resolve_frame_scope(root_frame_id)
        root = scope["root_frame_id"]
        owner = team.session_owner(root)
        if owner is None:
            return
        project = owner["project_id"] or scope.get("project_id")
        for kind, key in (
            (f"{kind_prefix}_input_tokens", "input_tokens"),
            (f"{kind_prefix}_output_tokens", "output_tokens"),
        ):
            amount = counters.get(key)
            if amount is None:
                # `*_unknown` is lockout-grade: `check_quota` refuses the whole
                # window on its presence. `unmeasured_kind` names a kind outside
                # ENFORCED_QUOTA_KINDS instead, for daemon overhead that should
                # be VISIBLE without being able to refuse a member's next turn.
                governance.record_usage(
                    user_id=owner["user_id"],
                    kind=unmeasured_kind or f"{kind}_unknown",
                    amount=1,
                    project_id=project,
                    ref=root,
                )
            elif amount:
                governance.record_usage(
                    user_id=owner["user_id"],
                    kind=kind,
                    amount=float(amount),
                    project_id=project,
                    ref=root,
                )
            for _ in range(unanswered):
                governance.record_usage(
                    user_id=owner["user_id"],
                    kind=unmeasured_kind or f"{kind}_unknown",
                    amount=1,
                    project_id=project,
                    ref=root,
                )
    except Exception:  # noqa: BLE001 — metering must not break the call
        pass
