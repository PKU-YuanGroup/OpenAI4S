"""Small, cohesive metadata repositories on a Store-owned SQLite connection."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from typing import Any, Callable, Mapping

# Credential reads are derivable and must never be duplicated in the audit log.
DERIVABLE_HOST_CALLS = frozenset(
    {
        "credentials_get",
        "credentials_issue",
        "credentials_redeem",
        "credentials_list",
    }
)

# Secret-bearing RPCs remain auditable by method name, but their raw arguments
# do not cross the persistence boundary.
SECRET_ARG_HOST_CALLS = frozenset(
    {
        "credentials_set",
        # Shell authorization carries the raw command and worker-reported
        # output.  A separate synthetic ``bash`` audit entry contains only the
        # bounded/redacted projection produced by BashAuthorizationService.
        "authorize_bash",
        "consume_bash_authorization",
        "record_bash_result",
    }
)

# ``host.judge`` keeps its replay-tape recording, and its result digest
# unless the result is a soft-fail error (see ``_result_audit``). The
# argument preview is replaced before the generic json.dumps, so every
# writer of host_call_log is covered. Schema v33 only rewrites rows already
# stored; new rows are projected here.
REDACTED_JUDGE_STATE = "<redacted judge state>"
REDACTED_JUDGE_PARAMS = "<redacted judge params>"
_INVALID_JUDGE_TEMPLATE = "<invalid template>"
_UNKNOWN_JUDGE_TEMPLATE = "<unknown template>"
_JUDGE_TEMPLATE_BODY = r"[A-Za-z0-9_.:\-]{1,100}"
_JUDGE_TEMPLATE_ID = re.compile("^" + _JUDGE_TEMPLATE_BODY + "$")
_JUDGE_PREVIEW_KEYS = frozenset({"template", "state", "params"})
# Historical previews are ``json.dumps`` (spaces after ":" and ",") cut at
# 500 characters, so they are usually not valid JSON. The template id is
# read from that prefix only.
_STORED_JUDGE_TEMPLATE = re.compile(
    r'^\[\{"template": "(' + _JUDGE_TEMPLATE_BODY + r')"'
)


def _bounded_audit_json(value: Any) -> str:
    text = json.dumps(value, ensure_ascii=False)
    # R9-LOG-1: a lone surrogate (half an emoji from a model cut off
    # mid-character) is a character to Python and to JSON and no text to
    # SQLite, so the row's INSERT raised out of the dispatcher's `finally`.
    # Written as the escape JSON has for it; every other character is kept.
    return text.encode("utf-8", "backslashreplace").decode("utf-8")[:500]


def _registered_judge_template(template_id: str) -> bool:
    """Whether ``template_id`` is a template this process can run.

    Imported lazily so opening the store does not import the judgment
    package, and so a build that has removed that package still redacts.
    Any failure -- a missing package, an unknown id, or an error while the
    bundled templates load -- answers False. The projection then keeps no
    caller text, and migration 33 cannot fail on the experimental package.
    """

    try:
        from openai4s.judgment.registry import get_template

        get_template(template_id)
    except Exception:  # noqa: BLE001 - an unreadable registry keeps nothing
        return False
    return True


def judge_audit_args(args: Any) -> list:
    """Project one ``host.judge`` call for ``host_call_log.args_preview``.

    A template id is kept only when :func:`openai4s.judgment.registry.get_template`
    resolves it. A charset-safe id the registry does not know is
    ``<unknown template>``. Any other template string is
    ``<invalid template>``. State is the fixed marker. Params, when the
    call carried them, are the fixed params marker. Any other shape
    collapses to the state marker alone. This function never serializes
    the original arguments.
    """

    if isinstance(args, list) and len(args) == 1 and isinstance(args[0], dict):
        spec = args[0]
        template = spec.get("template")
        if isinstance(template, str) and _JUDGE_TEMPLATE_ID.fullmatch(template):
            kept = (
                template
                if _registered_judge_template(template)
                else _UNKNOWN_JUDGE_TEMPLATE
            )
            projected: dict[str, str] = {
                "template": kept,
                "state": REDACTED_JUDGE_STATE,
            }
        else:
            projected = {
                "template": _INVALID_JUDGE_TEMPLATE,
                "state": REDACTED_JUDGE_STATE,
            }
        if "params" in spec:
            projected["params"] = REDACTED_JUDGE_PARAMS
        return [projected]
    return [{"state": REDACTED_JUDGE_STATE}]


def _is_projected_judge_preview(text: str) -> bool:
    """Whether ``text`` is exactly what :func:`judge_audit_args` stores.

    The text has to be the projection's own serialization, byte for byte,
    and a template it names has to be one of the two markers or an id the
    registry resolves. A raw preview that only parses into the same shape
    -- a charset-safe id that is no template, another key order, other
    separators, a duplicated key -- is still raw and gets projected.
    """

    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        return False
    if (
        not isinstance(parsed, list)
        or len(parsed) != 1
        or not isinstance(parsed[0], dict)
    ):
        return False
    item = parsed[0]
    if not set(item).issubset(_JUDGE_PREVIEW_KEYS):
        return False
    if item.get("state") != REDACTED_JUDGE_STATE:
        return False
    if "params" in item and (
        item.get("params") != REDACTED_JUDGE_PARAMS or "template" not in item
    ):
        return False
    if "template" in item:
        template = item.get("template")
        if template not in (_INVALID_JUDGE_TEMPLATE, _UNKNOWN_JUDGE_TEMPLATE) and not (
            isinstance(template, str)
            and _JUDGE_TEMPLATE_ID.fullmatch(template)
            and _registered_judge_template(template)
        ):
            return False
    canonical = {
        key: item[key] for key in ("template", "state", "params") if key in item
    }
    return text == _bounded_audit_json([canonical])


def redact_stored_judge_args_preview(preview: Any) -> str:
    """Rewrite one stored ``args_preview``.

    A preview that is byte for byte what :func:`judge_audit_args` stores
    (see :func:`_is_projected_judge_preview`) is returned unchanged.

    Anything else is still raw. A charset-safe template id is read from the
    prefix and passed through :func:`judge_audit_args`: an id the registry
    resolves is kept, any other becomes ``<unknown template>``, and params
    from the raw preview are not copied. A raw preview that does not begin
    with such an id becomes the state-only projection.
    """

    text = preview if isinstance(preview, str) else ""
    if _is_projected_judge_preview(text):
        return text
    match = _STORED_JUDGE_TEMPLATE.match(text)
    if match:
        projected = judge_audit_args([{"template": match.group(1)}])
    else:
        projected = judge_audit_args(None)
    return _bounded_audit_json(projected)


AUDIT_ARG_PROJECTIONS: dict[str, Callable[[Any], list]] = {
    "judge": judge_audit_args,
}


class NotesRepository:
    """Persist project notes and expose their legacy API projection."""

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

    def add(
        self,
        *,
        project_id: str,
        content: str,
        title: str | None = None,
    ) -> dict:
        now = self._clock_ms()
        note_id = f"note_{uuid.uuid4().hex[:12]}"
        self._execute(
            "INSERT INTO notes(note_id,project_id,title,body,created_at) "
            "VALUES(?,?,?,?,?)",
            (note_id, project_id, title, content, now),
        )
        return {
            "note_id": note_id,
            "project_id": project_id,
            "content": content,
            "created_at": now,
            "updated_at": now,
        }

    def list(self, project_id: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT note_id,project_id,title,body,created_at FROM notes "
                "WHERE project_id=? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [
            {
                "note_id": row["note_id"],
                "project_id": row["project_id"],
                "content": row["body"],
                "title": row["title"],
                "created_at": row["created_at"],
                "updated_at": row["created_at"],
            }
            for row in rows
        ]

    def project_of(self, note_id: str) -> str | None:
        """Which project owns a note. A note is addressed by its own id, so a
        route that only has that id cannot ask the project guard anything
        without this."""
        with self._lock:
            row = self._connection.execute(
                "SELECT project_id FROM notes WHERE note_id=?", (note_id,)
            ).fetchone()
        return str(row["project_id"]) if row and row["project_id"] else None

    def delete(self, note_id: str) -> None:
        self._execute("DELETE FROM notes WHERE note_id=?", (note_id,))

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._connection.execute(sql, params)
            self._connection.commit()


class FolderRepository:
    """Persist project folders and frame-to-folder assignments."""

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

    def create(self, *, project_id: str, name: str) -> dict:
        now = self._clock_ms()
        folder_id = f"fold_{uuid.uuid4().hex[:10]}"
        self._execute(
            "INSERT INTO folders(folder_id,project_id,name,created_at) "
            "VALUES(?,?,?,?)",
            (folder_id, project_id, name, now),
        )
        return {
            "folder_id": folder_id,
            "project_id": project_id,
            "name": name,
            "created_at": now,
        }

    def list(self, project_id: str) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT folder_id,project_id,name,created_at FROM folders "
                "WHERE project_id=? ORDER BY name",
                (project_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def project_of(self, folder_id: str) -> str | None:
        """Which project owns a folder — see `NoteRepository.project_of`."""
        with self._lock:
            row = self._connection.execute(
                "SELECT project_id FROM folders WHERE folder_id=?", (folder_id,)
            ).fetchone()
        return str(row["project_id"]) if row and row["project_id"] else None

    def rename(self, folder_id: str, name: str) -> bool:
        """False when no folder has that id -- the UPDATE matched nothing."""
        with self._lock:
            cursor = self._connection.execute(
                "UPDATE folders SET name=? WHERE folder_id=?",
                (name, folder_id),
            )
            self._connection.commit()
        return cursor.rowcount > 0

    def delete(self, folder_id: str) -> None:
        # Keep the historical two-transaction boundary: frames are un-filed and
        # committed before the folder row is removed in a second transaction.
        self._execute(
            "UPDATE frames SET folder_id=NULL WHERE folder_id=?",
            (folder_id,),
        )
        self._execute(
            "DELETE FROM folders WHERE folder_id=?",
            (folder_id,),
        )

    def set_frame_folder(self, frame_id: str, folder_id: str | None) -> None:
        self._execute(
            "UPDATE frames SET folder_id=? WHERE frame_id=?",
            (folder_id, frame_id),
        )

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._connection.execute(sql, params)
            self._connection.commit()


class EndpointRepository:
    """Persist managed endpoint metadata with legacy dynamic-field upserts."""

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

    def upsert(self, name: str, **fields: Any) -> None:
        now = self._clock_ms()
        with self._lock:
            exists = self._connection.execute(
                "SELECT 1 FROM managed_endpoints WHERE name=?",
                (name,),
            ).fetchone()
            if exists:
                fields["updated_at"] = now
                columns = ", ".join(f"{key}=?" for key in fields)
                self._connection.execute(
                    f"UPDATE managed_endpoints SET {columns} WHERE name=?",
                    (*fields.values(), name),
                )
            else:
                fields.setdefault("created_at", now)
                fields["updated_at"] = now
                fields["name"] = name
                columns = ", ".join(fields)
                placeholders = ", ".join("?" for _ in fields)
                self._connection.execute(
                    f"INSERT INTO managed_endpoints({columns}) "
                    f"VALUES({placeholders})",
                    tuple(fields.values()),
                )
            self._connection.commit()

    def list(self) -> list[dict]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM managed_endpoints ORDER BY created_at"
            ).fetchall()
        return [dict(row) for row in rows]


class CompactionRepository:
    """Archive compacted conversation slices for later inspection."""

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

    def archive(
        self,
        *,
        frame_id: str | None,
        summary: str,
        compacted: list[dict],
        project_id: str = "default",
        branch_id: str | None = None,
        ledger_cursor: Any = None,
        recovery_pointer: Any = None,
        generation_id: Any = None,
        metadata: Mapping[str, Any] | None = None,
        handoff: str | None = None,
        context_before: Mapping[str, Any] | None = None,
        context_after: Mapping[str, Any] | None = None,
        artifact_refs: list[dict] | None = None,
    ) -> str:
        archive_id = f"ca-{uuid.uuid4().hex[:12]}"
        self._execute(
            "INSERT INTO compaction_archives("
            "archive_id,frame_id,project_id,branch_id,ledger_cursor,"
            "recovery_pointer,generation_id,metadata,summary,handoff,compacted,"
            "n_messages,context_before,context_after,artifact_refs,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                archive_id,
                frame_id,
                project_id,
                branch_id,
                self._json(ledger_cursor),
                self._json(recovery_pointer),
                None if generation_id is None else str(generation_id),
                self._json(dict(metadata or {})),
                summary,
                handoff,
                json.dumps(compacted, ensure_ascii=False),
                len(compacted),
                self._json(dict(context_before or {})),
                self._json(dict(context_after or {})),
                self._json(list(artifact_refs or [])),
                self._clock_ms(),
            ),
        )
        return archive_id

    def list(self, frame_id: str, *, limit: int = 50) -> list[dict]:
        limit = max(1, min(int(limit), 500))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM compaction_archives WHERE frame_id=? "
                "ORDER BY created_at DESC,archive_id DESC LIMIT ?",
                (frame_id, limit),
            ).fetchall()
        result: list[dict] = []
        for row in rows:
            item = dict(row)
            for key in (
                "ledger_cursor",
                "recovery_pointer",
                "metadata",
                "context_before",
                "context_after",
                "artifact_refs",
            ):
                try:
                    item[key] = json.loads(item.get(key) or "null")
                except (TypeError, ValueError):
                    item[key] = None
            try:
                item["compacted"] = json.loads(item.get("compacted") or "[]")
            except (TypeError, ValueError):
                item["compacted"] = []
            result.append(item)
        return result

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._connection.execute(sql, params)
            self._connection.commit()


class HostCallRepository:
    """Persist scrubbed host-RPC audit records."""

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

    def log(
        self,
        *,
        method: str,
        args: list,
        ok: bool,
        frame_id: str | None = None,
        result: Any = None,
        action_group_id: str | None = None,
        action_id: str | None = None,
        permission_decision_id: str | None = None,
        side_effect_class: str | None = None,
        resource_keys: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        if method in DERIVABLE_HOST_CALLS:
            return
        if method in SECRET_ARG_HOST_CALLS:
            preview = "<redacted secret args>"
        else:
            # Projections run before the generic dumps. A hit replaces the
            # arguments in full; there is no fallback that serializes them.
            project = AUDIT_ARG_PROJECTIONS.get(method)
            payload = project(args) if project is not None else args
            try:
                preview = _bounded_audit_json(payload)
            except (TypeError, ValueError, RecursionError):
                # R5-ROB-4: this runs in `HostDispatcher.__call__`'s
                # `finally`; arguments the manager could decode can still be
                # too deep to encode there, a few stack levels further down.
                preview = "<unserializable>"
        result_preview, result_digest = self._result_audit(method, result)
        self._execute(
            "INSERT INTO host_call_log("
            "call_id,frame_id,action_group_id,action_id,permission_decision_id,"
            "method,args_preview,result_preview,result_digest,"
            "side_effect_class,resource_keys,ok,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f"hc-{uuid.uuid4().hex[:12]}",
                frame_id,
                action_group_id,
                action_id,
                permission_decision_id,
                method,
                preview,
                result_preview,
                result_digest,
                side_effect_class,
                json.dumps(list(resource_keys or ()), separators=(",", ":")),
                1 if ok else 0,
                self._clock_ms(),
            ),
        )

    #: Every column except none: the row is already a scrubbed audit record.
    _SESSION_COLUMNS = (
        "h.call_id,h.frame_id,h.action_group_id,h.action_id,"
        "h.permission_decision_id,h.method,h.args_preview,h.result_preview,"
        "h.result_digest,h.side_effect_class,h.resource_keys,h.ok,h.created_at"
    )
    #: The frames of one Session: the root and everything recorded under it.
    _SESSION_FRAMES = (
        "h.frame_id IN (SELECT frame_id FROM frames "
        "WHERE root_frame_id=? OR frame_id=?)"
    )

    def list_for_session(self, root_frame_id: str, *, limit: int) -> list[dict]:
        """The newest ``limit`` audit rows of one Session, oldest first.

        Newest, because a report is about how a session *ended*: when a long
        run has to be cut, the calls that led into the failure are the ones
        worth keeping. ``totals_for_session`` still counts every row.
        """
        limit = max(0, int(limit))
        if limit == 0:
            return []
        with self._lock:
            rows = self._connection.execute(
                f"SELECT {self._SESSION_COLUMNS} FROM host_call_log AS h "
                f"WHERE {self._SESSION_FRAMES} "
                "ORDER BY h.created_at DESC,h.rowid DESC LIMIT ?",
                (root_frame_id, root_frame_id, limit),
            ).fetchall()
        result = []
        for row in reversed(rows):
            item = dict(row)
            try:
                keys = json.loads(item.get("resource_keys") or "[]")
            except (TypeError, ValueError):
                keys = []
            item["resource_keys"] = keys if isinstance(keys, list) else []
            try:
                item["result_preview"] = json.loads(
                    item.get("result_preview") or "null"
                )
            except (TypeError, ValueError):
                pass
            item["ok"] = bool(item.get("ok"))
            result.append(item)
        return result

    def totals_for_session(self, root_frame_id: str) -> list[dict]:
        """Per-method call and failure counts over every row of one Session."""
        with self._lock:
            rows = self._connection.execute(
                "SELECT h.method AS method,COUNT(*) AS calls,"
                "SUM(CASE WHEN h.ok=0 THEN 1 ELSE 0 END) AS failed,"
                "MIN(h.created_at) AS first_at,MAX(h.created_at) AS last_at "
                f"FROM host_call_log AS h WHERE {self._SESSION_FRAMES} "
                "GROUP BY h.method ORDER BY h.method",
                (root_frame_id, root_frame_id),
            ).fetchall()
        return [
            {
                "method": row["method"],
                "calls": int(row["calls"] or 0),
                "failed": int(row["failed"] or 0),
                "first_at": row["first_at"],
                "last_at": row["last_at"],
            }
            for row in rows
        ]

    def has_successful_bash_receipt(
        self,
        *,
        producing_cell_id: str,
        command_sha256: str,
        root_frame_id: str,
        branch_id: str,
        turn_id: str,
    ) -> bool:
        """Whether one exact Cell ran one exact command successfully.

        A receipt is intentionally the intersection of three independently
        durable records:

        * the Cell's successful append-only execution row;
        * its completed attempt in the current turn/branch action group; and
        * the synthetic ``bash`` audit emitted only after a consumed Host
          capability reported ``status=completed`` and ``exit_code=0``.

        The command is matched through an exact resource key, not the bounded
        ``args_preview``. Long commands therefore remain verifiable without
        persisting their plaintext or relying on a truncation-prone prefix.
        """

        wanted = f"command-sha256:{command_sha256}"
        with self._lock:
            rows = self._connection.execute(
                "SELECT h.resource_keys FROM host_call_log AS h "
                "JOIN execution_attempts AS a "
                "ON a.group_id=h.action_group_id "
                "JOIN action_groups AS g ON g.group_id=a.group_id "
                "JOIN execution_log AS e "
                "ON e.producing_cell_id=a.producing_cell_id "
                "WHERE a.producing_cell_id=? AND g.root_frame_id=? "
                "AND g.branch_id=? AND g.turn_id=? AND g.kind='code' "
                "AND e.root_frame_id=? AND e.status='ok' "
                "AND a.finished_at IS NOT NULL "
                "AND a.terminal_state IN ('completed','succeeded','ok') "
                "AND h.method='bash' AND h.ok=1 "
                "AND h.created_at>=a.started_at "
                "AND h.created_at<=a.finished_at",
                (
                    producing_cell_id,
                    root_frame_id,
                    branch_id,
                    turn_id,
                    root_frame_id,
                ),
            ).fetchall()
        for row in rows:
            try:
                resources = json.loads(row["resource_keys"] or "[]")
            except (TypeError, ValueError):
                continue
            if isinstance(resources, list) and wanted in resources:
                return True
        return False

    @staticmethod
    def _result_audit(method: str, result: Any) -> tuple[str, str | None]:
        """Return a bounded shape preview plus a content-integrity digest.

        Raw Host results may contain research data or credential material.  The
        audit row records that an output existed and whether it later changed,
        without becoming a second plaintext data store.
        """

        if method in SECRET_ARG_HOST_CALLS:
            return "<redacted secret-bearing result>", None
        # A soft-fail error from a method whose arguments are projected can
        # repeat those arguments ("unknown template: <id>"), and a short id
        # is recoverable from a SHA-256 by trying candidates. Such a row
        # records that an error happened, not a digest of its text.
        error_echoes_arguments = (
            method in AUDIT_ARG_PROJECTIONS
            and isinstance(result, dict)
            and bool(result.get("error"))
        )
        try:
            encoded = json.dumps(
                result,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
                default=repr,
            )
            digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        except Exception:  # noqa: BLE001 - audit must never break execution
            try:
                encoded = repr(result)
                digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            except Exception:  # noqa: BLE001 - R5-ROB-4: nor may its fallback
                # `repr` recurses as `json.dumps` does. No digest rather than
                # the digest of a placeholder every such result would share.
                digest = None
        if isinstance(result, dict):
            shape = {
                "type": "object",
                "keys": sorted(str(key)[:80] for key in result)[:64],
                "size": len(result),
                "error": bool(result.get("error")),
            }
        elif isinstance(result, (list, tuple)):
            shape = {"type": "array", "size": len(result)}
        elif isinstance(result, str):
            shape = {"type": "string", "length": len(result)}
        elif result is None:
            shape = {"type": "null"}
        else:
            shape = {"type": type(result).__name__}
        if error_echoes_arguments:
            return json.dumps(shape, separators=(",", ":")), None
        return json.dumps(shape, separators=(",", ":")), digest

    def _execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._connection.execute(sql, params)
            self._connection.commit()


__all__ = [
    "AUDIT_ARG_PROJECTIONS",
    "CompactionRepository",
    "DERIVABLE_HOST_CALLS",
    "EndpointRepository",
    "FolderRepository",
    "HostCallRepository",
    "NotesRepository",
    "REDACTED_JUDGE_PARAMS",
    "REDACTED_JUDGE_STATE",
    "SECRET_ARG_HOST_CALLS",
    "judge_audit_args",
    "redact_stored_judge_args_preview",
]
