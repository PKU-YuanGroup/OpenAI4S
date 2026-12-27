"""Team-mode identity storage: users, login sessions, and the audit log.

This backs `OPENAI4S_TEAM_MODE` (docs/team-server-plan.md M1). Three tables,
all additive — no existing table changes shape, so single-user installs are
untouched (INV-1):

  users           account rows. The password is stored as
                  ``pbkdf2_hmac('sha256', password, salt, iterations)`` with a
                  per-user random salt and the iteration count *recorded on the
                  row*, so a future cost bump re-hashes lazily on next login
                  instead of invalidating every account.
  auth_sessions   browser login sessions. Only ``sha256(token)`` is stored;
                  the raw token exists in the cookie and nowhere else, so a
                  database read (or backup leak) cannot mint a valid cookie.
  team_audit_log  governance-sensitive actions (INV-12): login/logout, user
                  management, admin reads of private sessions. Each row carries
                  ``(actor, delegated_by, user, project, action, target)``.

All three are in ``store.QUERY_DENYLIST``: ``host.query`` must never read
password or token material (INV-9 hygiene at the storage layer).

Verification is constant-time (`hmac.compare_digest`), and unknown usernames
burn the same PBKDF2 work as wrong passwords so the two are not separable by
timing.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import unicodedata
import uuid
from typing import Any, Callable

from openai4s.storage.migrations import apply_ddl_script

#: PBKDF2-HMAC-SHA256 iteration count for new hashes (plan M1-2). Recorded
#: per-row so this constant can move without a migration.
PBKDF2_ITERATIONS = 600_000

_ROLES = ("admin", "member", "guest")

#: Login-session lifetime (seconds). 14 days: long enough that a lab member is
#: not re-authenticating daily, short enough that a leaked cookie dies.
SESSION_TTL_S = 14 * 24 * 3600

#: How stale `auth_sessions.last_seen_at` may get before a read refreshes it.
#: It answers "when was this session last used", which nothing reads at finer
#: resolution than minutes -- and writing it per request made every read a
#: durable write. See `resolve_auth_session`.
_LAST_SEEN_RESOLUTION_MS = 60_000

TEAM_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            TEXT PRIMARY KEY,
    username      TEXT UNIQUE NOT NULL,
    display_name  TEXT,
    role          TEXT NOT NULL CHECK (role IN ('admin','member','guest')),
    password_hash BLOB NOT NULL,
    password_salt BLOB NOT NULL,
    iterations    INTEGER NOT NULL,
    disabled      INTEGER NOT NULL DEFAULT 0,
    created_at    INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash   TEXT PRIMARY KEY,
    user_id      TEXT NOT NULL,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER NOT NULL,
    last_seen_at INTEGER
);
CREATE INDEX IF NOT EXISTS ix_auth_sessions_user ON auth_sessions(user_id);
CREATE TABLE IF NOT EXISTS team_audit_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    ts           INTEGER NOT NULL,
    actor        TEXT NOT NULL,
    delegated_by TEXT,
    user_id      TEXT,
    project_id   TEXT,
    action       TEXT NOT NULL,
    target       TEXT,
    detail       TEXT
);
CREATE INDEX IF NOT EXISTS ix_team_audit_ts ON team_audit_log(ts);
CREATE INDEX IF NOT EXISTS ix_team_audit_actor ON team_audit_log(actor);
"""


SESSION_OWNERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_owners (
    session_id TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL,
    project_id TEXT,
    visibility TEXT NOT NULL DEFAULT 'project'
               CHECK (visibility IN ('project','private'))
);
CREATE INDEX IF NOT EXISTS ix_session_owners_user ON session_owners(user_id);
"""


def create_team_schema(conn: sqlite3.Connection) -> None:
    """Idempotent DDL, called from the numbered Store migration."""
    apply_ddl_script(conn, TEAM_SCHEMA)


def create_session_owners_schema(conn: sqlite3.Connection) -> None:
    """Idempotent DDL for session ownership (M1-6), its own numbered step."""
    apply_ddl_script(conn, SESSION_OWNERS_SCHEMA)


def hash_password(password: str, salt: bytes, iterations: int | None = None) -> bytes:
    """None -> the current module constant, resolved at call time so the cost
    can be tuned (tests shrink it) without the default going stale."""
    rounds = PBKDF2_ITERATIONS if iterations is None else iterations
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)


def token_digest(token: str) -> str:
    """The stored form of a login token: hex sha256 of the raw value."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _user_row(row: Any) -> dict:
    return {
        "id": row[0],
        "username": row[1],
        "display_name": row[2],
        "role": row[3],
        "disabled": bool(row[4]),
        "created_at": row[5],
    }


_USER_COLS = "id, username, display_name, role, disabled, created_at"

#: A username is not only a login: the file area names each member's personal
#: directory `<root>/users/<username>/`, so the name has to survive being a
#: path segment. Validating it here -- at the one place accounts are made --
#: is what keeps that true for the CLI, the invite redemption and the admin
#: route alike. The alternative, sanitizing at the point of use, was what let
#: a write land in a directory the read side then refused, and let a name of
#: `..` resolve back to the shared root.
_USERNAME_MAX = 64
_USERNAME_ALLOWED = "-_."


#: The shortest password a person may choose (CLI-16). Eight is NIST
#: SP 800-63B's floor for a memorized secret; a generated one is 16.
MIN_PASSWORD_LENGTH = 8


def check_new_password(password: str) -> str:
    """``password`` if a person may choose it, else ValueError saying why.

    Applied wherever a person *chooses* a password: `openai4s user add` and
    `reset-password` with `--password-stdin`, the admin routes that take
    one, invite redemption, and the self-service change. Not inside
    `create_user` / `set_password`, whose generated passwords already pass
    and whose callers include test fixtures with deliberately short ones.
    """
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    return password


def validate_username(username: str) -> str:
    """The stripped name, or ValueError naming what is wrong with it."""
    name = username.strip()
    if not name:
        raise ValueError("username must be non-empty")
    if len(name) > _USERNAME_MAX:
        raise ValueError(f"username must be at most {_USERNAME_MAX} characters")
    if name in (".", ".."):
        raise ValueError("username must not be '.' or '..'")
    bad = sorted({ch for ch in name if not (ch.isalnum() or ch in _USERNAME_ALLOWED)})
    if bad:
        raise ValueError(
            "username may contain only letters, digits, '-', '_' and '.'; "
            f"found {''.join(bad)!r}"
        )
    return name


def _username_key(username: str) -> str:
    """Portable account identity for collision checks, not display/storage."""

    return unicodedata.normalize("NFKC", username).casefold()


def username_key(username: str) -> str:
    """The one identity a typed username names: stripped, NFKC, casefolded.

    Creation refuses a second account with the same key, so the key is also
    what a login and every by-name lookup match on -- `BOB` (a phone's
    auto-capitalized first letter) signs in as `bob` rather than being told
    the password is wrong. Anything keyed by "which account is this attempt
    against", such as the login rate limiter, must use it too, or each
    spelling would get a bucket of its own.
    """

    return _username_key(username.strip())


def _may_see_session(
    user: dict | None, owner: dict | None, is_member: Callable[[Any], bool]
) -> bool:
    """The rule of `TeamRepository.session_visible_to`, on rows already read."""
    if user is None:
        return False
    if user.get("role") == "admin" or user.get("kind") == "service":
        return True
    if owner is None:
        return False
    if owner["user_id"] == user.get("id"):
        return True
    if owner["visibility"] != "project" or not owner["project_id"]:
        return False
    if user.get("role") == "guest":
        return False
    return is_member(user.get("id"))


class LastAdminError(ValueError):
    """Disabling this account would leave the instance with no enabled admin."""


class TeamRepository:
    """Accounts, login sessions, and the team audit log."""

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
        self._assert_portable_username_keys()

    def _assert_portable_username_keys(self) -> None:
        """Fail closed when an upgraded database already contains a clash.

        New account creation prevents these pairs, but databases created by
        an older release may already contain them.  Continuing would map two
        authenticated identities onto one case/compatibility-normalizing
        personal-directory path on common filesystems.  Refusing startup is
        safer than guessing which account owns the shared files.
        """

        seen: dict[str, str] = {}
        with self._lock:
            rows = self._connection.execute(
                "SELECT username FROM users ORDER BY created_at, username"
            ).fetchall()
        for row in rows:
            username = str(row[0])
            key = _username_key(username)
            previous = seen.get(key)
            if previous is not None:
                raise RuntimeError(
                    "team database contains usernames with the same portable "
                    f"filesystem identity: {previous!r} and {username!r}; "
                    "rename or remove one account before starting the daemon"
                )
            seen[key] = username

    # --- users -----------------------------------------------------------

    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str = "member",
        display_name: str | None = None,
    ) -> dict:
        username = validate_username(username)
        if role not in _ROLES:
            raise ValueError(f"role must be one of {_ROLES}, got {role!r}")
        if not password:
            raise ValueError("password must be non-empty")
        salt = secrets.token_bytes(16)
        digest = hash_password(password, salt)
        user_id = f"user_{uuid.uuid4().hex[:12]}"
        now = self._clock_ms()
        with self._lock:
            # Compatibility- and case-insensitively unique, not just `UNIQUE`
            # on the column.
            #
            # SQLite NOCASE is ASCII-only, so it catches `Alice`/`alice` but
            # not Unicode pairs such as `K`/`K`. The file area names each
            # member's personal directory `<root>/users/<username>/`, and
            # compatibility/case normalization is common in filesystems and
            # identity providers. NFKC + casefold is therefore the one account
            # key, while the original spelling remains the displayed/stored
            # username.
            #
            # Refused at creation rather than papered over at comparison:
            # casefolding the *guard* would make the collision permitted
            # rather than impossible.
            key = _username_key(username)
            clash = next(
                (
                    row
                    for row in self._connection.execute("SELECT username FROM users")
                    if _username_key(str(row[0])) == key
                ),
                None,
            )
            if clash is not None:
                raise ValueError(
                    f"username {username!r} already exists "
                    f"(as {str(clash[0])!r}; usernames have the same canonical key)"
                )
            try:
                self._connection.execute(
                    "INSERT INTO users(id, username, display_name, role,"
                    " password_hash, password_salt, iterations, disabled,"
                    " created_at) VALUES(?,?,?,?,?,?,?,0,?)",
                    (
                        user_id,
                        username,
                        display_name,
                        role,
                        digest,
                        salt,
                        PBKDF2_ITERATIONS,
                        now,
                    ),
                )
                self._connection.commit()
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"username {username!r} already exists") from exc
        return {
            "id": user_id,
            "username": username,
            "display_name": display_name,
            "role": role,
            "disabled": False,
            "created_at": now,
        }

    def get_user(self, user_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                f"SELECT {_USER_COLS} FROM users WHERE id=?", (user_id,)
            ).fetchone()
        return _user_row(row) if row else None

    def _user_id_by_name(self, username: str) -> str | None:
        """The id of the account `username` names, matched on
        :func:`username_key`. The caller holds the lock.

        The exact spelling is tried first (the common case, one indexed
        read); otherwise every row is compared by key -- SQLite's NOCASE is
        ASCII-only, and a lab instance has tens of accounts, not millions.
        Creation keeps keys unique, so at most one row can match.
        """
        name = username.strip()
        row = self._connection.execute(
            "SELECT id FROM users WHERE username=?", (name,)
        ).fetchone()
        if row is not None:
            return str(row[0])
        key = _username_key(name)
        for user_id, stored in self._connection.execute(
            "SELECT id, username FROM users"
        ).fetchall():
            if _username_key(str(stored)) == key:
                return str(user_id)
        return None

    def get_user_by_username(self, username: str) -> dict | None:
        """The account `username` names, in any case or compatibility form."""
        with self._lock:
            user_id = self._user_id_by_name(username)
            row = (
                self._connection.execute(
                    f"SELECT {_USER_COLS} FROM users WHERE id=?", (user_id,)
                ).fetchone()
                if user_id is not None
                else None
            )
        return _user_row(row) if row else None

    def list_users(self) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {_USER_COLS} FROM users ORDER BY created_at, username"
            ).fetchall()
        return [_user_row(r) for r in rows]

    def count_users(self) -> int:
        with self._lock:
            return int(
                self._connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
            )

    def set_disabled(self, user_id: str, disabled: bool) -> bool:
        """Disable also revokes every live login session — a disabled account
        must not keep riding an already-issued cookie.

        Disabling the last enabled admin is refused with
        :class:`LastAdminError`. With no admin left nobody can sign in to
        manage the instance, and the way back is the host's CLI. The check
        and the write share one lock, so two admins disabling each other at
        the same moment cannot both pass it.
        """
        with self._lock:
            if disabled:
                target = self._connection.execute(
                    "SELECT role, disabled FROM users WHERE id=?", (user_id,)
                ).fetchone()
                if target and str(target[0]) == "admin" and not target[1]:
                    others = self._connection.execute(
                        "SELECT COUNT(*) FROM users WHERE role='admin'"
                        " AND disabled=0 AND id<>?",
                        (user_id,),
                    ).fetchone()[0]
                    if not others:
                        raise LastAdminError(
                            "refusing to disable the last enabled admin; "
                            "create or enable another admin first"
                        )
            cur = self._connection.execute(
                "UPDATE users SET disabled=? WHERE id=?",
                (1 if disabled else 0, user_id),
            )
            if disabled:
                self._connection.execute(
                    "DELETE FROM auth_sessions WHERE user_id=?", (user_id,)
                )
            self._connection.commit()
        return cur.rowcount > 0

    def set_password(self, user_id: str, password: str) -> bool:
        """Reset also revokes live sessions: the reset is the recovery move
        after a suspected compromise, so old cookies must die with it."""
        if not password:
            raise ValueError("password must be non-empty")
        salt = secrets.token_bytes(16)
        digest = hash_password(password, salt)
        with self._lock:
            cur = self._connection.execute(
                "UPDATE users SET password_hash=?, password_salt=?, iterations=?"
                " WHERE id=?",
                (digest, salt, PBKDF2_ITERATIONS, user_id),
            )
            self._connection.execute(
                "DELETE FROM auth_sessions WHERE user_id=?", (user_id,)
            )
            self._connection.commit()
        return cur.rowcount > 0

    def verify_password(self, username: str, password: str) -> dict | None:
        """The user row on success; None for wrong password, unknown user, or
        a disabled account — indistinguishably, and in constant-ish time."""
        outcome, user = self.authenticate(username, password)
        return user if outcome == "ok" else None

    def authenticate(self, username: str, password: str) -> tuple[str, dict | None]:
        """``("ok", user)``, ``("disabled", None)`` or ``("invalid", None)``.

        ``disabled`` is answered only for the *right* password. With a wrong
        one a disabled account is ``invalid`` like an unknown name, so the
        distinction tells nothing to somebody guessing -- only the account's
        owner learns that a new password will not help and an administrator
        has to enable the account. The PBKDF2 work is the same either way.
        """
        with self._lock:
            user_id = self._user_id_by_name(username)
            row = (
                self._connection.execute(
                    "SELECT id, password_hash, password_salt, iterations, disabled"
                    " FROM users WHERE id=?",
                    (user_id,),
                ).fetchone()
                if user_id is not None
                else None
            )
        if row is None:
            # Burn the same PBKDF2 work an existing user costs, so "no such
            # user" and "wrong password" have the same timing profile.
            hash_password(password, b"timing-equalizer-salt")
            return "invalid", None
        user_id, stored, salt, iterations, disabled = row
        candidate = hash_password(password, bytes(salt), int(iterations))
        if not hmac.compare_digest(candidate, bytes(stored)):
            return "invalid", None
        if disabled:
            return "disabled", None
        user = self.get_user(str(user_id))
        return ("ok", user) if user is not None else ("invalid", None)

    # --- login sessions --------------------------------------------------

    def create_auth_session(self, user_id: str, *, ttl_s: int = SESSION_TTL_S) -> str:
        """Mint a login session; returns the raw token exactly once."""
        token = secrets.token_urlsafe(32)
        now = self._clock_ms()
        with self._lock:
            self._connection.execute(
                "INSERT INTO auth_sessions(token_hash, user_id, created_at,"
                " expires_at, last_seen_at) VALUES(?,?,?,?,?)",
                (token_digest(token), user_id, now, now + ttl_s * 1000, now),
            )
            self._connection.commit()
        return token

    def resolve_auth_session(self, token: str | None) -> dict | None:
        """The live user for a cookie token, or None (expired, revoked,
        unknown, or the account is disabled)."""
        if not token:
            return None
        digest = token_digest(token)
        now = self._clock_ms()
        with self._lock:
            row = self._connection.execute(
                "SELECT s.user_id, s.expires_at, s.last_seen_at FROM auth_sessions s"
                " JOIN users u ON u.id = s.user_id"
                " WHERE s.token_hash=? AND u.disabled=0",
                (digest,),
            ).fetchone()
            if row is None:
                return None
            user_id, expires_at, last_seen = row
            if int(expires_at) <= now:
                self._connection.execute(
                    "DELETE FROM auth_sessions WHERE token_hash=?", (digest,)
                )
                self._connection.commit()
                return None
            # Coarsened deliberately. This runs on *every* request in team
            # mode -- `_team_admit` resolves the identity before it even
            # consults the exempt-path list, so each static asset paid for it
            # too -- and it was an UPDATE plus a durable `commit()` on the
            # daemon's single shared connection, behind the same lock a turn
            # needs to append frames. A page load is a dozen requests and an
            # idle dashboard polls every four seconds, so a handful of users
            # produced a steady stream of fsync-bearing write transactions to
            # maintain a field whose value is measured in minutes.
            if int(last_seen or 0) < now - _LAST_SEEN_RESOLUTION_MS:
                self._connection.execute(
                    "UPDATE auth_sessions SET last_seen_at=? WHERE token_hash=?",
                    (now, digest),
                )
                self._connection.commit()
        return self.get_user(str(user_id))

    def revoke_auth_session(self, token: str | None) -> bool:
        if not token:
            return False
        with self._lock:
            cur = self._connection.execute(
                "DELETE FROM auth_sessions WHERE token_hash=?",
                (token_digest(token),),
            )
            self._connection.commit()
        return cur.rowcount > 0

    def purge_expired_sessions(self) -> int:
        with self._lock:
            cur = self._connection.execute(
                "DELETE FROM auth_sessions WHERE expires_at<=?",
                (self._clock_ms(),),
            )
            self._connection.commit()
        return cur.rowcount

    # --- session ownership (M1-6, INV-13) --------------------------------

    def set_session_owner(
        self,
        session_id: str,
        user_id: str,
        *,
        project_id: str | None = None,
        visibility: str = "project",
    ) -> None:
        """Record who a session belongs to. Idempotent upsert: an import or a
        recovery replay may record the same ownership twice, and the second
        write must not fail or silently change the owner to someone else."""
        if visibility not in ("project", "private"):
            raise ValueError("visibility must be 'project' or 'private'")
        with self._lock:
            self._connection.execute(
                "INSERT INTO session_owners(session_id, user_id, project_id,"
                " visibility) VALUES(?,?,?,?)"
                " ON CONFLICT(session_id) DO UPDATE SET"
                " project_id=excluded.project_id",
                (session_id, user_id, project_id, visibility),
            )
            self._connection.commit()

    def session_owner(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT session_id, user_id, project_id, visibility"
                " FROM session_owners WHERE session_id=?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            "session_id": row[0],
            "user_id": row[1],
            "project_id": row[2],
            "visibility": row[3],
        }

    def set_session_visibility(
        self, session_id: str, visibility: str, *, user_id: str
    ) -> bool:
        """Owner-only toggle between 'project' and 'private' (M2-2, D4)."""
        if visibility not in ("project", "private"):
            raise ValueError("visibility must be 'project' or 'private'")
        with self._lock:
            cur = self._connection.execute(
                "UPDATE session_owners SET visibility=? WHERE session_id=?"
                " AND user_id=?",
                (visibility, session_id, user_id),
            )
            self._connection.commit()
        return cur.rowcount > 0

    def session_visible_to(self, session_id: str, user: dict | None) -> bool:
        """May this user read/operate this session (D4 semantics)?

        Admins see everything (INV-13 carves them out; the per-view audit
        for private sessions is the gateway's job). A session with no
        ownership row — pre-team history, demo seeds, CLI runs — is
        admin-only rather than everyone's: fail closed, not open. Beyond
        the owner, a 'project'-visibility session is open to the project's
        *members* (not guests — replay is their only surface, authorized
        separately); a 'private' one is the owner's alone. A session whose
        ownership row names no project is private by construction (D4:
        无项目 → private).
        """
        owner = self.session_owner(session_id)

        def is_member(user_id: Any) -> bool:
            with self._lock:
                row = self._connection.execute(
                    "SELECT role FROM project_members WHERE project_id=? AND user_id=?",
                    ((owner or {}).get("project_id"), user_id),
                ).fetchone()
            return row is not None and str(row[0]) == "member"

        return _may_see_session(user, owner, is_member)

    def session_visibility(self, session_id: str) -> Callable[[dict | None], bool]:
        """:meth:`session_visible_to` for one session, with the rows of now.

        A deletion takes the rows that say who may see a session, and it is these
        people who have to be told about it afterwards.
        """
        owner = self.session_owner(session_id)
        with self._lock:
            rows = self._connection.execute(
                "SELECT user_id FROM project_members"
                " WHERE project_id=? AND role='member'",
                ((owner or {}).get("project_id"),),
            ).fetchall()
        members = {str(row[0]) for row in rows}
        return lambda user: _may_see_session(user, owner, members.__contains__)

    def session_replayable_by(self, session_id: str, user: dict | None) -> bool:
        """May this user open the read-only replay (M2-3/D3)?

        Everyone who can see a session can replay it. A *guest* — who can
        see nothing through :meth:`session_visible_to` — may additionally
        replay a 'project'-visibility session of a project they were
        invited into. Private stays private.
        """
        if self.session_visible_to(session_id, user):
            return True
        if not user or user.get("role") != "guest":
            return False
        owner = self.session_owner(session_id)
        if owner is None or owner["visibility"] != "project" or not owner["project_id"]:
            return False
        with self._lock:
            row = self._connection.execute(
                "SELECT 1 FROM project_members WHERE project_id=? AND user_id=?",
                (owner["project_id"], user.get("id")),
            ).fetchone()
        return row is not None

    def replay_candidates(self, user: dict | None, *, limit: int = 500) -> list[str]:
        """Session ids worth offering this user in the replay viewer (TEAM-28).

        Their own sessions, and the project-visible sessions of projects they
        belong to -- which is where a guest's invitation puts them. A list to
        choose from, not an authorization: the caller still asks
        :meth:`session_replayable_by` for every id, so this can only ever
        narrow what replay already allows.
        """
        if not user or not user.get("id"):
            return []
        with self._lock:
            rows = self._connection.execute(
                "SELECT s.session_id FROM session_owners s"
                " WHERE s.user_id=?"
                " OR (s.visibility='project' AND s.project_id IS NOT NULL"
                " AND s.project_id IN"
                " (SELECT project_id FROM project_members WHERE user_id=?))"
                " LIMIT ?",
                (user.get("id"), user.get("id"), max(1, int(limit))),
            ).fetchall()
        return [str(r[0]) for r in rows]

    # --- audit (INV-12) --------------------------------------------------

    def audit(
        self,
        *,
        actor: str,
        action: str,
        delegated_by: str | None = None,
        user_id: str | None = None,
        project_id: str | None = None,
        target: str | None = None,
        detail: str | None = None,
    ) -> None:
        with self._lock:
            self._connection.execute(
                "INSERT INTO team_audit_log(ts, actor, delegated_by, user_id,"
                " project_id, action, target, detail) VALUES(?,?,?,?,?,?,?,?)",
                (
                    self._clock_ms(),
                    actor,
                    delegated_by,
                    user_id,
                    project_id,
                    action,
                    target,
                    detail,
                ),
            )
            self._connection.commit()

    def list_audit(self, *, limit: int = 200, action: str | None = None) -> list[dict]:
        sql = (
            "SELECT id, ts, actor, delegated_by, user_id, project_id, action,"
            " target, detail FROM team_audit_log"
        )
        params: tuple = ()
        if action:
            sql += " WHERE action=?"
            params = (action,)
        sql += " ORDER BY id DESC LIMIT ?"
        params += (max(1, min(int(limit), 1000)),)
        with self._lock:
            rows = self._connection.execute(sql, params).fetchall()
        return [
            {
                "id": r[0],
                "ts": r[1],
                "actor": r[2],
                "delegated_by": r[3],
                "user_id": r[4],
                "project_id": r[5],
                "action": r[6],
                "target": r[7],
                "detail": r[8],
            }
            for r in rows
        ]


__all__ = [
    "LastAdminError",
    "MIN_PASSWORD_LENGTH",
    "PBKDF2_ITERATIONS",
    "SESSION_TTL_S",
    "TeamRepository",
    "check_new_password",
    "create_team_schema",
    "hash_password",
    "token_digest",
    "username_key",
    "validate_username",
]
