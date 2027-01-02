"""Atomic durable projection for activating one checkpoint branch.

Branch activation changes several pieces of *conversation-scoped* current
state together: the selected branch, the visible Artifact-version heads, the
selected Python environment and, in a revert, the session's own capability
switches and permission rules.  Keeping that transaction in one repository
prevents a daemon crash from publishing a branch id whose surrounding policy
and data projections still describe another branch.

Project/global capability and permission rows are deliberately never touched,
nor are the values that a checkpoint recorded for them ever copied into the
session.  They remain live organization policy below the session's own.

Switching between branches is not a revert. The session's own switches and
permission rules belong to the session, not to a branch, so a switch leaves them
alone, and the Artifact versions registered in the branch's folder after its
checkpoint are part of the branch as well.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from collections.abc import Mapping, Sequence
from typing import Any, Callable

from openai4s.storage.capabilities import is_copy_of_settings
from openai4s.storage.checkpoint_deltas import with_state
from openai4s.storage.permissions import normalise_network_rules

ACTIVATION_SCHEMA = """
CREATE TABLE IF NOT EXISTS session_branch_selection (
    root_frame_id       TEXT PRIMARY KEY,
    current_branch_id   TEXT NOT NULL,
    updated_at          INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_session_branch_selection_branch
    ON session_branch_selection(current_branch_id);
"""


class SessionActivationRepository:
    """Publish the active checkpoint projection in one SQLite transaction."""

    def __init__(
        self,
        connection: sqlite3.Connection,
        lock: Any,
        *,
        clock_ms: Callable[[], int],
        checkpoint_state: Any | None = None,
    ) -> None:
        self._connection = connection
        self._lock = lock
        self._clock_ms = clock_ms
        self._checkpoint_state = checkpoint_state
        with self._lock:
            self._connection.executescript(ACTIVATION_SCHEMA)
            self._connection.commit()

    def ensure(self, root_frame_id: str) -> str:
        """Persist the canonical root as the initial active branch."""

        root_frame_id = self._text("root_frame_id", root_frame_id)
        now = self._clock_ms()
        with self._lock:
            frame = self._connection.execute(
                "SELECT frame_id,root_frame_id FROM frames WHERE frame_id=?",
                (root_frame_id,),
            ).fetchone()
            if (
                frame is None
                or (frame["root_frame_id"] or root_frame_id) != root_frame_id
            ):
                raise ValueError("active branch selection requires a root frame")
            self._connection.execute(
                "INSERT OR IGNORE INTO session_branches("
                "branch_id,root_frame_id,created_at,updated_at) VALUES(?,?,?,?)",
                (root_frame_id, root_frame_id, now, now),
            )
            self._connection.execute(
                "INSERT OR IGNORE INTO session_branch_selection("
                "root_frame_id,current_branch_id,updated_at) VALUES(?,?,?)",
                (root_frame_id, root_frame_id, now),
            )
            self._connection.commit()
            row = self._connection.execute(
                "SELECT current_branch_id FROM session_branch_selection "
                "WHERE root_frame_id=?",
                (root_frame_id,),
            ).fetchone()
        return str(row["current_branch_id"])

    def current(self, root_frame_id: str) -> str:
        root_frame_id = self._text("root_frame_id", root_frame_id)
        with self._lock:
            row = self._connection.execute(
                "SELECT current_branch_id FROM session_branch_selection "
                "WHERE root_frame_id=?",
                (root_frame_id,),
            ).fetchone()
        return str(row["current_branch_id"]) if row else root_frame_id

    def export_guard(
        self,
        root_frame_id: str,
        *,
        recovery_setting_key: str,
    ) -> dict[str, Any]:
        """Read the export/revert consistency boundary in one SQL snapshot.

        A package exporter needs more than three individually consistent
        lookups: it needs the recovery-marker row, active branch, and that
        branch's head to describe the *same instant*.  One SELECT provides that
        guarantee even when another Store instance has its own Python lock.
        """

        root_frame_id = self._text("root_frame_id", root_frame_id)
        recovery_setting_key = self._text("recovery_setting_key", recovery_setting_key)
        with self._lock:
            row = self._connection.execute(
                "WITH active(current_branch_id) AS ("
                "SELECT COALESCE((SELECT current_branch_id FROM "
                "session_branch_selection WHERE root_frame_id=?), ?)) "
                "SELECT active.current_branch_id AS active_branch_id,"
                "b.head_checkpoint_id AS head_checkpoint_id,"
                "CASE WHEN b.branch_id IS NULL THEN 0 ELSE 1 END "
                "AS branch_present,"
                "EXISTS(SELECT 1 FROM settings WHERE key=?) "
                "AS recovery_marker_present "
                "FROM active LEFT JOIN session_branches AS b "
                "ON b.branch_id=active.current_branch_id "
                "AND b.root_frame_id=?",
                (
                    root_frame_id,
                    root_frame_id,
                    recovery_setting_key,
                    root_frame_id,
                ),
            ).fetchone()
        if row is None:  # A constant-row CTE must always return one row.
            raise RuntimeError("session export guard could not be read")
        return {
            "active_branch_id": str(row["active_branch_id"]),
            "head_checkpoint_id": (
                str(row["head_checkpoint_id"])
                if row["head_checkpoint_id"] is not None
                else None
            ),
            "branch_present": bool(row["branch_present"]),
            "recovery_marker_present": bool(row["recovery_marker_present"]),
        }

    def activate_checkpoint(
        self,
        *,
        root_frame_id: str,
        branch_id: str,
        checkpoint_id: str,
        expected_current_branch_id: str | None = None,
        restore_settings: bool = True,
        workspace: str | os.PathLike[str] | None = None,
    ) -> dict[str, Any]:
        """Restore checkpoint-backed current projections and select its branch.

        All target records are validated before the first mutation.  A failure
        therefore leaves the previously active branch and its projections
        untouched.

        With ``restore_settings=False`` the session keeps its own switches and
        permission rules as they are. A switch to another branch passes it, and
        the branch's folder as ``workspace``: the Artifact versions registered
        there after the checkpoint are then current as well. An import passes it
        too, because the package says what they are. A revert passes neither,
        because it goes back to exactly what the checkpoint recorded.

        A version that was deleted since the checkpoint is left out and
        reported by name under ``artifacts.missing``.
        """

        root_frame_id = self._text("root_frame_id", root_frame_id)
        branch_id = self._text("branch_id", branch_id)
        checkpoint_id = self._text("checkpoint_id", checkpoint_id)
        now = self._clock_ms()
        with self._lock:
            branch = self._connection.execute(
                "SELECT * FROM session_branches WHERE branch_id=?",
                (branch_id,),
            ).fetchone()
            if (
                branch is None
                or branch["root_frame_id"] != root_frame_id
                # M-73: a deleted branch is gone for every purpose but the
                # history its descendants inherit.
                or ("deleted_at" in branch.keys() and branch["deleted_at"] is not None)
            ):
                raise KeyError(f"unknown branch {branch_id!r} for this session")
            checkpoint = self._connection.execute(
                "SELECT * FROM session_checkpoints WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            if (
                checkpoint is None
                or checkpoint["root_frame_id"] != root_frame_id
                or branch["head_checkpoint_id"] != checkpoint_id
            ):
                raise ValueError(
                    "activation requires the selected branch head checkpoint"
                )
            checkpoint = with_state(self._connection, self._lock, checkpoint)

            current = self._connection.execute(
                "SELECT current_branch_id FROM session_branch_selection "
                "WHERE root_frame_id=?",
                (root_frame_id,),
            ).fetchone()
            previous_branch = (
                str(current["current_branch_id"]) if current else root_frame_id
            )
            if (
                expected_current_branch_id is not None
                and previous_branch != expected_current_branch_id
            ):
                raise RuntimeError(
                    "active branch changed: expected "
                    f"{expected_current_branch_id!r}, got {previous_branch!r}"
                )

            environment_pins = self._json(checkpoint["environment_pins"], {})
            artifact_versions = self._json(checkpoint["artifact_versions"], [])
            frame = self._connection.execute(
                "SELECT project_id FROM frames WHERE frame_id=?",
                (root_frame_id,),
            ).fetchone()
            project_id = str((frame or {})["project_id"] if frame else "default")
            session_switches = (
                self._session_switches(
                    self._json(checkpoint["capability_state"], {}),
                    root_frame_id,
                    project_id,
                )
                if restore_settings
                else None
            )
            conversation_rules = (
                self._conversation_rules(
                    self._json(checkpoint["permission_state"], {}), root_frame_id
                )
                if restore_settings
                else None
            )
            recorded_heads, deleted_versions = self._artifact_heads(
                root_frame_id, artifact_versions
            )
            deleted_names = (
                self._deleted_names(checkpoint, recorded_heads, deleted_versions)
                if deleted_versions
                else []
            )
            version_heads = {
                **recorded_heads,
                **(
                    self._later_heads(
                        root_frame_id, checkpoint, workspace, recorded_heads
                    )
                    if workspace is not None
                    else {}
                ),
            }
            python_env = environment_pins.get("python")
            if python_env is not None and not isinstance(python_env, str):
                raise ValueError("checkpoint Python environment pin is invalid")

            state_projection: dict[str, Any] | None = None
            try:
                if self._checkpoint_state is not None:
                    state_projection = self._checkpoint_state.restore_checkpoint(
                        checkpoint_id=checkpoint_id,
                        root_frame_id=root_frame_id,
                        project_id=project_id,
                        commit=False,
                    )
                if session_switches is not None:
                    self._replace_session_switches(root_frame_id, session_switches, now)
                switch_count = int(
                    self._connection.execute(
                        "SELECT COUNT(*) FROM capability_states "
                        "WHERE scope='session' AND scope_id=?",
                        (root_frame_id,),
                    ).fetchone()[0]
                )

                if conversation_rules is not None:
                    self._replace_conversation_rules(
                        root_frame_id, conversation_rules, now
                    )
                rule_count = int(
                    self._connection.execute(
                        "SELECT COUNT(*) FROM permission_rules "
                        "WHERE scope='conversation' AND scope_id=?",
                        (root_frame_id,),
                    ).fetchone()[0]
                )

                self._connection.execute(
                    "UPDATE artifacts SET latest_version_id=NULL,updated_at=? "
                    "WHERE root_frame_id=?",
                    (now, root_frame_id),
                )
                for artifact_id, version_id in version_heads.items():
                    self._connection.execute(
                        "UPDATE artifacts SET latest_version_id=?,updated_at=? "
                        "WHERE artifact_id=? AND root_frame_id=?",
                        (version_id, now, artifact_id, root_frame_id),
                    )

                self._connection.execute(
                    "UPDATE frames SET runtime_env=?,updated_at=? WHERE frame_id=?",
                    (python_env, now, root_frame_id),
                )
                self._connection.execute(
                    "INSERT INTO session_branch_selection("
                    "root_frame_id,current_branch_id,updated_at) VALUES(?,?,?) "
                    "ON CONFLICT(root_frame_id) DO UPDATE SET "
                    "current_branch_id=excluded.current_branch_id,"
                    "updated_at=excluded.updated_at",
                    (root_frame_id, branch_id, now),
                )
            except Exception:
                self._connection.rollback()
                raise
            self._connection.commit()
        result = {
            "root_frame_id": root_frame_id,
            "previous_branch_id": previous_branch,
            "current_branch_id": branch_id,
            "checkpoint_id": checkpoint_id,
            "environment": {
                "python": python_env,
                "applied": True,
            },
            "artifacts": {
                "applied": True,
                "version_count": len(version_heads),
                # Registered in the branch's folder after its checkpoint.
                "added_count": sum(
                    recorded_heads.get(artifact_id) != version_id
                    for artifact_id, version_id in version_heads.items()
                ),
                # Deleted since the checkpoint. An older checkpoint may not
                # tell the names, so the count stands on its own.
                "missing_count": len(deleted_versions),
                "missing": deleted_names,
            },
            "capabilities": {
                "applied": restore_settings,
                "session_override_count": switch_count,
            },
            "permissions": {
                "applied": restore_settings,
                "conversation_rule_count": rule_count,
            },
        }
        if state_projection is not None:
            result["session_state"] = state_projection
            result["partial"] = bool(state_projection.get("partial"))
        return result

    def _replace_session_switches(
        self, root_frame_id: str, switches: list[dict[str, Any]], now: int
    ) -> None:
        self._connection.execute(
            "DELETE FROM capability_states WHERE scope='session' AND scope_id=?",
            (root_frame_id,),
        )
        for item in switches:
            encoded = json.dumps(
                item["metadata"], sort_keys=True, separators=(",", ":")
            )
            normalized = item["name"].casefold()
            enabled = 1 if item["enabled"] else 0
            self._connection.execute(
                "INSERT INTO capability_states("
                "kind,name,normalized_name,scope,scope_id,enabled,metadata,"
                "created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    item["kind"],
                    item["name"],
                    normalized,
                    "session",
                    root_frame_id,
                    enabled,
                    encoded,
                    now,
                    now,
                ),
            )
            self._connection.execute(
                "INSERT INTO capability_events("
                "event_id,kind,name,normalized_name,scope,scope_id,event,"
                "enabled,metadata,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    f"ce-{uuid.uuid4().hex}",
                    item["kind"],
                    item["name"],
                    normalized,
                    "session",
                    root_frame_id,
                    "checkpoint_restored",
                    enabled,
                    encoded,
                    now,
                ),
            )

    def _replace_conversation_rules(
        self, root_frame_id: str, rules: list[dict[str, str]], now: int
    ) -> None:
        self._connection.execute(
            "DELETE FROM permission_rules WHERE scope='conversation' AND scope_id=?",
            (root_frame_id,),
        )
        for item in rules:
            self._connection.execute(
                "INSERT INTO permission_rules("
                "rule_id,scope,scope_id,tool,pattern,decision,created_at,"
                "updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (
                    f"perm_{uuid.uuid4().hex[:12]}",
                    "conversation",
                    root_frame_id,
                    item["tool"],
                    item["pattern"],
                    item["decision"],
                    now,
                    now,
                ),
            )
        # Owner decision 9: a checkpoint holds the conversation's rules
        # as they stood when it was taken, and one taken before
        # migration 52 holds a network rule as an earlier release kept
        # it (``Example.ORG:443``, an allow that opened nothing). Each
        # is stored as that migration stores a saved rule.
        normalise_network_rules(self._connection, only=("conversation", root_frame_id))

    def _artifact_heads(
        self, root_frame_id: str, raw_versions: Any
    ) -> tuple[dict[str, str], list[str]]:
        """The checkpoint's heads that still exist, and the versions that do not.

        Deleting a file removes every version of it, also from what the other
        branches had recorded. Refusing the checkpoint for that would lock each
        of them for good.
        """
        if not isinstance(raw_versions, Sequence) or isinstance(
            raw_versions, (str, bytes)
        ):
            raise ValueError("checkpoint artifact version set is invalid")
        heads: dict[str, str] = {}
        deleted: list[str] = []
        for value in raw_versions:
            version_id = self._text("version_id", str(value))
            row = self._connection.execute(
                "SELECT v.artifact_id,a.root_frame_id FROM artifact_versions AS v "
                "JOIN artifacts AS a ON a.artifact_id=v.artifact_id "
                "WHERE v.version_id=?",
                (version_id,),
            ).fetchone()
            if row is None:
                deleted.append(version_id)
                continue
            if row["root_frame_id"] != root_frame_id:
                raise ValueError(
                    f"checkpoint Artifact version is unavailable: {version_id}"
                )
            artifact_id = str(row["artifact_id"])
            if artifact_id in heads and heads[artifact_id] != version_id:
                raise ValueError("checkpoint contains multiple heads for one Artifact")
            heads[artifact_id] = version_id
        return heads, deleted

    def _deleted_names(
        self,
        checkpoint: Mapping[str, Any],
        heads: Mapping[str, str],
        deleted: Sequence[str],
    ) -> list[str]:
        """What the deleted files were called, or nothing when that is not sure.

        Their rows are gone. The recovery recipe has the name and the bytes of
        every file that the checkpoint listed, so the names that no remaining
        head accounts for are theirs.
        """
        recipe = self._json(checkpoint["recovery_recipe"], {})
        recorded = recipe.get("artifact_hashes") if isinstance(recipe, Mapping) else {}
        if not isinstance(recorded, Mapping):
            return []
        names: dict[str, set[str]] = {}
        for name, checksum in recorded.items():
            names.setdefault(str(checksum), set()).add(str(name))
        unsure: list[str] = []
        for version_id in heads.values():
            row = self._connection.execute(
                "SELECT a.filename,v.path,v.checksum FROM artifact_versions AS v "
                "JOIN artifacts AS a ON a.artifact_id=v.artifact_id "
                "WHERE v.version_id=?",
                (version_id,),
            ).fetchone()
            checksum = str(row["checksum"] or "")
            if not checksum:
                continue
            path = str(row["path"] or "").replace(os.sep, "/")
            # A file goes by its place in the folder, or else by its name.
            same = names.get(checksum, set())
            known = [
                name
                for name in same
                if name == row["filename"] or path.endswith("/" + name)
            ]
            if known:
                same.remove(max(known, key=len))
            else:
                unsure.append(checksum)
        for checksum in unsure:
            same = names.get(checksum, set())
            if len(same) != 1:
                return []
            same.clear()
        left = [name for same in names.values() for name in same]
        return sorted(left) if len(left) == len(deleted) else []

    def _later_heads(
        self,
        root_frame_id: str,
        checkpoint: sqlite3.Row,
        workspace: str | os.PathLike[str],
        recorded: Mapping[str, str],
    ) -> dict[str, str]:
        """The newest version of each file registered in ``workspace`` since.

        Every change of a file's current version adds a version, with the path
        it was registered at, so the folder tells which branch it belongs to. A
        remote job's files can arrive after the branch was left, and a switch
        whose own checkpoint failed left none at all.
        """
        metadata = self._json(checkpoint["metadata"], {})
        read_at = (
            metadata.get("state_read_at") if isinstance(metadata, Mapping) else None
        )
        # The state is read before the folder is copied and the row written, and
        # a version from in between is not in it. A checkpoint that does not say
        # when it was read is taken to hold everything up to its own time.
        since = (
            read_at
            if isinstance(read_at, int) and not isinstance(read_at, bool)
            else int(checkpoint["created_at"] or 0) + 1
        )
        folder = os.path.realpath(workspace)
        later: dict[str, str] = {}
        for row in self._connection.execute(
            "SELECT v.artifact_id,v.version_id,v.path FROM artifact_versions AS v "
            "JOIN artifacts AS a ON a.artifact_id=v.artifact_id "
            "WHERE a.root_frame_id=? AND v.created_at>=? ORDER BY v.rowid",
            (root_frame_id, since),
        ).fetchall():
            artifact_id, version_id = str(row["artifact_id"]), str(row["version_id"])
            # A clock that was set back gives an older version a later time.
            older = self._connection.execute(
                "SELECT 1 FROM artifact_versions AS v, artifact_versions AS head "
                "WHERE v.version_id=? AND head.version_id=? AND v.rowid<=head.rowid",
                (version_id, recorded.get(artifact_id)),
            ).fetchone()
            if older is None and _is_below(str(row["path"] or ""), folder):
                later[artifact_id] = version_id
        return later

    @staticmethod
    def _session_switches(
        raw: Any, root_frame_id: str, project_id: str
    ) -> list[dict[str, Any]]:
        """The switches that the checkpoint recorded for the session itself.

        It holds those of Settings and of the project as well, and one from before
        migration 54 can hold copies of them. None of these is the session's: put
        into it, they would hold there whatever is decided later.
        """
        rows = raw.get("states") if isinstance(raw, Mapping) else []
        if not isinstance(rows, list):
            raise ValueError("checkpoint capability snapshot is invalid")
        switches: dict[tuple[str, str], dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, Mapping):
                raise ValueError("checkpoint capability row is invalid")
            scope = str(row.get("scope") or "")
            if scope not in {"global", "project", "session"}:
                continue
            scope_id = str(row.get("scope_id") or "")
            if scope == "session" and scope_id != root_frame_id:
                raise ValueError("checkpoint contains another session's capability")
            if scope == "project" and scope_id != project_id:
                raise ValueError("checkpoint contains another project's capability")
            if scope == "global" and scope_id:
                raise ValueError("checkpoint global capability has an invalid scope id")
            kind = str(row.get("kind") or "").strip().lower()
            name = str(row.get("name") or "").strip()
            if not kind or not name:
                raise ValueError("checkpoint capability row is incomplete")
            metadata = row.get("metadata")
            if scope != "session" or is_copy_of_settings(metadata):
                continue
            switches[(kind, name.casefold())] = {
                "kind": kind,
                "name": name,
                "enabled": bool(row.get("enabled")),
                "metadata": dict(metadata) if isinstance(metadata, Mapping) else {},
            }
        return [switches[key] for key in sorted(switches)]

    @staticmethod
    def _conversation_rules(raw: Any, root_frame_id: str) -> list[dict[str, str]]:
        rows = raw.get("conversation") if isinstance(raw, Mapping) else []
        if not isinstance(rows, list):
            raise ValueError("checkpoint permission snapshot is invalid")
        output = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise ValueError("checkpoint permission row is invalid")
            if str(row.get("scope_id") or root_frame_id) != root_frame_id:
                raise ValueError(
                    "checkpoint contains another conversation's permission"
                )
            decision = str(row.get("decision") or "").lower()
            if decision not in {"allow", "ask", "deny"}:
                raise ValueError("checkpoint permission decision is invalid")
            output.append(
                {
                    "tool": str(row.get("tool") or "*") or "*",
                    "pattern": str(row.get("pattern") or "*") or "*",
                    "decision": decision,
                }
            )
        return output

    @staticmethod
    def _json(raw: Any, fallback: Any) -> Any:
        if raw in (None, ""):
            return fallback
        try:
            return json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            raise ValueError("checkpoint JSON projection is corrupt") from None

    @staticmethod
    def _text(name: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
        return value


def _is_below(path: str, folder: str) -> bool:
    """Whether ``path`` names a file in ``folder``, which is already resolved.

    A path is stored as it was spelled, and the data directory may be behind a
    link. Only the file's folder is resolved: the file itself may be gone.
    """
    if not os.path.isabs(path):
        return False
    parent = os.path.realpath(os.path.dirname(path))
    try:
        return os.path.commonpath([parent, folder]) == folder
    except ValueError:  # another drive
        return False


__all__ = ["ACTIVATION_SCHEMA", "SessionActivationRepository"]
