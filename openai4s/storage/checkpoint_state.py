"""Immutable plan, review, and memory state for session checkpoints.

Workspace bytes, Artifact heads, environment pins, and policy state live in
their owning checkpoint fields.  This repository owns the remaining mutable
session-domain projections that must travel with a branch: structured plans,
Reviewer activity/settings/annotations, and the project's memory blocks.

The snapshot body is canonical JSON with a SHA-256 integrity digest.  Capture
and restore accept ``commit=False`` so the checkpoint and branch-activation
repositories can include them in their own SQLite transaction.  Older
checkpoints have no row here; restore treats that as explicitly unavailable
and never guesses or clears live state.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Mapping, Sequence
from typing import Any, Callable

from openai4s.storage.annotations import settle_restored_annotation

CHECKPOINT_STATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS checkpoint_state_snapshots (
    checkpoint_id          TEXT PRIMARY KEY,
    root_frame_id          TEXT NOT NULL,
    branch_id              TEXT NOT NULL,
    project_id             TEXT NOT NULL,
    schema_version         INTEGER NOT NULL,
    state_json             TEXT NOT NULL,
    state_sha256           TEXT NOT NULL,
    source_checkpoint_id   TEXT,
    trust_state            TEXT NOT NULL DEFAULT 'local',
    import_source_sha256   TEXT,
    created_at             INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_checkpoint_state_root
    ON checkpoint_state_snapshots(root_frame_id, branch_id, created_at);
"""

SCHEMA_VERSION = 1
MAX_PLANS = 5_000
MAX_REVIEW_STEPS = 25_000
MAX_ANNOTATIONS = 25_000
MAX_MEMORIES = 50_000
MAX_STATE_BYTES = 64 << 20

_REVIEW_KINDS = ("review", "review_settings")
#: A review step as a checkpoint has it that was taken before the review ended.
_UNFINISHED_REVIEW = {
    "status": "error",
    "summary": "Review unavailable",
    "output": {"verdict": "unavailable", "reason": "saved_before_end"},
}
_REVIEW_SETTING_NAMES = {
    "auto_review": "review:auto:{root_frame_id}",
    "reviewer_model": "review:model:{root_frame_id}",
}

#: What this session's restores wrote to memories (``from`` -> ``to`` state
#: per row), so a later undo or switch back can tell that change as its own.
MEMORY_TRAIL_KEY = "memory:restore-trail:{root_frame_id}"
MAX_MEMORY_TRAIL = 1_000


def _evidence(raw: Any) -> list[str]:
    try:
        values = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    except (TypeError, ValueError):
        return []
    return [str(v) for v in values if v] if isinstance(values, list) else []


def _status_class(status: Any) -> str:
    # A memory forgotten by an older build is stored `dismissed`.
    text = str(status or "confirmed")
    return "forgotten" if text == "dismissed" else text


def _memory_state(row: Mapping[str, Any] | None) -> tuple[Any, Any, str] | None:
    """What a restore compares and writes: wording, category and state."""
    if row is None:
        return None
    return (row.get("content"), row.get("block"), _status_class(row.get("status")))


def _change_state(snapshot: Mapping[str, Any], status: str) -> tuple[Any, Any, str]:
    return (snapshot.get("content"), snapshot.get("block"), status)


def _state_from_json(value: Any) -> tuple[Any, Any, str] | None:
    if isinstance(value, (list, tuple)) and len(value) == 3:
        return (value[0], value[1], _status_class(value[2]))
    return None


def _reachable(start: Any, goal: Any, moves: set[tuple[Any, Any]]) -> bool:
    """Whether this session's own changes lead from ``start`` to ``goal``."""
    seen, frontier = {start}, [start]
    while frontier:
        state = frontier.pop()
        for before, after in moves:
            if before == state and after not in seen:
                if after == goal:
                    return True
                seen.add(after)
                frontier.append(after)
    return False


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_value(raw: Any, fallback: Any) -> Any:
    if raw in (None, ""):
        return fallback
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return fallback


def _comment_place(item: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """The kind and locator of a comment; one from a package may be anything."""
    kind, locator = item.get("kind"), item.get("locator")
    try:
        located = isinstance(json.loads(locator), dict)  # type: ignore[arg-type]
    except (TypeError, ValueError, RecursionError):
        located = False
    return (kind if isinstance(kind, str) else None, locator if located else None)


class CheckpointStateRepository:
    """Capture and restore immutable checkpoint-owned domain state."""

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
        with self._lock:
            self._connection.executescript(CHECKPOINT_STATE_SCHEMA)
            self._migrate_schema()
            self._connection.commit()

    def _migrate_schema(self) -> None:
        columns = {
            str(row["name"])
            for row in self._connection.execute(
                "PRAGMA table_info(checkpoint_state_snapshots)"
            ).fetchall()
        }
        for name, declaration in (
            ("trust_state", "TEXT NOT NULL DEFAULT 'local'"),
            ("import_source_sha256", "TEXT"),
        ):
            if name not in columns:
                self._connection.execute(
                    f"ALTER TABLE checkpoint_state_snapshots ADD COLUMN "
                    f"{name} {declaration}"
                )

    def capture_checkpoint(
        self,
        *,
        checkpoint_id: str,
        root_frame_id: str,
        branch_id: str,
        source_checkpoint_id: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any] | None:
        """Capture live state or clone an exact historical snapshot.

        Revert checkpoints pass ``source_checkpoint_id``.  If that older
        checkpoint predates structured state snapshots, no row is created:
        capturing the current live projection would falsely claim it belonged
        to the historical target.
        """

        checkpoint_id = self._text("checkpoint_id", checkpoint_id)
        root_frame_id = self._text("root_frame_id", root_frame_id)
        branch_id = self._text("branch_id", branch_id)
        with self._lock:
            existing = self._row(checkpoint_id)
            if existing is not None:
                return self._decode(existing, include_state=False)

            source = None
            if source_checkpoint_id is not None:
                source_checkpoint_id = self._text(
                    "source_checkpoint_id", source_checkpoint_id
                )
                source = self._row(source_checkpoint_id)
                if source is None:
                    return None
                if source["root_frame_id"] != root_frame_id:
                    raise ValueError(
                        "checkpoint state source belongs to another session"
                    )
                project_id = str(source["project_id"])
                state_json = str(source["state_json"])
                state_sha256 = str(source["state_sha256"])
                self._validated_state(source)
            else:
                frame = self._connection.execute(
                    "SELECT project_id,root_frame_id FROM frames WHERE frame_id=?",
                    (root_frame_id,),
                ).fetchone()
                if frame is None:
                    # Compatibility callers can create low-level checkpoint rows
                    # before a frame exists.  Such rows are not falsely upgraded
                    # to a restorable plan/review/memory snapshot.
                    return None
                canonical_root = str(frame["root_frame_id"] or root_frame_id)
                if canonical_root != root_frame_id:
                    raise ValueError("checkpoint state requires a root frame")
                project_id = str(frame["project_id"] or "default")
                state = self._capture_state(root_frame_id, project_id)
                encoded = _canonical_json(state)
                if len(encoded) > MAX_STATE_BYTES:
                    raise ValueError("checkpoint domain state exceeds the size limit")
                state_json = encoded.decode("utf-8")
                state_sha256 = _sha256(encoded)

            now = self._clock_ms()
            self._connection.execute(
                "INSERT INTO checkpoint_state_snapshots("
                "checkpoint_id,root_frame_id,branch_id,project_id,schema_version,"
                "state_json,state_sha256,source_checkpoint_id,trust_state,"
                "import_source_sha256,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    checkpoint_id,
                    root_frame_id,
                    branch_id,
                    project_id,
                    SCHEMA_VERSION,
                    state_json,
                    state_sha256,
                    source_checkpoint_id,
                    "local",
                    None,
                    now,
                ),
            )
            if commit:
                self._connection.commit()
            row = self._row(checkpoint_id)
        if row is None:
            raise RuntimeError("checkpoint domain state did not persist")
        return self._decode(row, include_state=False)

    def get(
        self,
        checkpoint_id: str,
        *,
        include_state: bool = False,
    ) -> dict[str, Any] | None:
        checkpoint_id = self._text("checkpoint_id", checkpoint_id)
        with self._lock:
            row = self._row(checkpoint_id)
            if row is None:
                return None
            # Integrity is checked even for a summary read.  A corrupt snapshot
            # must never be advertised as available for activation.
            self._validated_state(row)
            return self._decode(row, include_state=include_state)

    def is_current(self, checkpoint_id: str) -> bool:
        """Whether a checkpoint has the plans, reviews and memories as they are now."""

        with self._lock:
            row = self._row(self._text("checkpoint_id", checkpoint_id))
            if row is None:
                return False
            state = self._capture_state(
                str(row["root_frame_id"]), str(row["project_id"])
            )
        return _sha256(_canonical_json(state)) == row["state_sha256"]

    def list(
        self,
        root_frame_id: str,
        *,
        branch_id: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Return integrity-checked summaries without plan/memory bodies."""

        root_frame_id = self._text("root_frame_id", root_frame_id)
        clauses = ["root_frame_id=?"]
        params: list[Any] = [root_frame_id]
        if branch_id is not None:
            clauses.append("branch_id=?")
            params.append(self._text("branch_id", branch_id))
        params.append(max(1, min(int(limit), 1_000)))
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM checkpoint_state_snapshots WHERE "
                + " AND ".join(clauses)
                + " ORDER BY created_at DESC,checkpoint_id DESC LIMIT ?",
                tuple(params),
            ).fetchall()
            return [self._decode(row, include_state=False) for row in rows]

    def validate_checkpoint_state_import(
        self,
        source: Mapping[str, Any],
        *,
        include_state: bool = False,
    ) -> dict[str, Any]:
        """Pure preflight for an untrusted checkpoint-state envelope.

        This method performs no SQL read or write.  Package preflight can call
        it before creating a project, frame, Artifact, branch, or checkpoint.
        Artifact *existence* is deliberately left to the package-level manifest
        validator; this boundary validates only reference shape and scope.
        """

        if not isinstance(source, Mapping):
            raise ValueError("checkpoint state import envelope must be an object")
        identities = {
            name: self._text(name, str(source.get(name) or ""))
            for name in (
                "checkpoint_id",
                "root_frame_id",
                "branch_id",
                "project_id",
            )
        }
        state = self._source_state(source)
        self._validate_scope(
            state,
            identities["root_frame_id"],
            identities["project_id"],
        )
        object_ids = [
            *(str(item["plan_id"]) for item in state["plans"]),
            *(str(item["step_id"]) for item in state["review"]["steps"]),
            *(str(item["annotation_id"]) for item in state["review"]["annotations"]),
            *(str(item["memory_id"]) for item in state["memory"]["entries"]),
        ]
        if len(object_ids) != len(set(object_ids)):
            raise ValueError("checkpoint state identities are not globally unique")
        reserved = {
            identities["checkpoint_id"],
            identities["root_frame_id"],
            identities["project_id"],
        }
        if reserved & set(object_ids):
            raise ValueError("checkpoint state object identity collides with its scope")
        artifact_ids = sorted(
            {
                str(item.get("artifact_id"))
                for item in state["plans"]
                if item.get("artifact_id")
            }
            | {
                str(item.get("artifact_id"))
                for item in state["review"]["annotations"]
                if item.get("artifact_id")
            }
        )
        result = {
            **identities,
            "schema_version": SCHEMA_VERSION,
            "state_sha256": str(source["state_sha256"]),
            "counts": {
                "plans": len(state["plans"]),
                "review_steps": len(state["review"]["steps"]),
                "annotations": len(state["review"]["annotations"]),
                "memories": len(state["memory"]["entries"]),
            },
            "artifact_ids": artifact_ids,
            "valid": True,
            "contains_bodies": bool(include_state),
        }
        if source.get("source_checkpoint_id"):
            result["source_checkpoint_id"] = self._text(
                "source_checkpoint_id", str(source["source_checkpoint_id"])
            )
        if include_state:
            result["state"] = state
        return result

    def import_quarantined_snapshot(
        self,
        source: Mapping[str, Any],
        *,
        checkpoint_id: str,
        root_frame_id: str,
        branch_id: str,
        project_id: str,
        artifact_id_map: Mapping[str, str] | None = None,
        source_checkpoint_id: str | None = None,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Validate, remap, and persist an untrusted package snapshot.

        Database identities are derived from the new root plus each source ID,
        so the same logical object maps consistently across every imported
        checkpoint without retaining the source identity.  Artifact references
        use the package importer's already-validated map.  Review automation is
        always materialized as an explicit local ``off`` override.
        """

        validated = self.validate_checkpoint_state_import(
            source,
            include_state=True,
        )
        checkpoint_id = self._text("checkpoint_id", checkpoint_id)
        root_frame_id = self._text("root_frame_id", root_frame_id)
        branch_id = self._text("branch_id", branch_id)
        project_id = self._text("project_id", project_id)
        if source_checkpoint_id is not None:
            source_checkpoint_id = self._text(
                "source_checkpoint_id", source_checkpoint_id
            )
        source_state = validated["state"]
        source_digest = str(validated["state_sha256"])
        source_identity = {
            name: str(validated[name])
            for name in (
                "checkpoint_id",
                "root_frame_id",
                "branch_id",
                "project_id",
            )
        }
        artifact_map = {
            self._text("source artifact_id", str(old)): self._text(
                "artifact_id", str(new)
            )
            for old, new in dict(artifact_id_map or {}).items()
        }
        identity_replacements = {
            source_identity["checkpoint_id"]: checkpoint_id,
            source_identity["branch_id"]: branch_id,
            source_identity["project_id"]: project_id,
        }
        # A canonical root branch commonly uses the same source string for
        # root_frame_id and branch_id.  Session identity wins in generic nested
        # references; explicit branch fields are assigned separately below.
        identity_replacements[source_identity["root_frame_id"]] = root_frame_id
        old_parent = str(source.get("source_checkpoint_id") or "")
        if old_parent and source_checkpoint_id:
            identity_replacements[old_parent] = source_checkpoint_id
        remapped, old_ids = self._remap_import_state(
            source_state,
            root_frame_id=root_frame_id,
            project_id=project_id,
            identity_seed=root_frame_id,
            artifact_id_map=artifact_map,
            identity_replacements=identity_replacements,
        )
        encoded = _canonical_json(remapped)
        if len(encoded) > MAX_STATE_BYTES:
            raise ValueError("imported checkpoint domain state exceeds the size limit")
        digest = _sha256(encoded)
        self._validated_state(
            {
                "schema_version": SCHEMA_VERSION,
                "state_json": encoded.decode("utf-8"),
                "state_sha256": digest,
            }
        )
        self._validate_scope(remapped, root_frame_id, project_id)
        residual = self._identity_residuals(remapped) & old_ids
        if residual:
            raise ValueError("imported checkpoint state retains a source identity")

        with self._lock:
            if self._row(checkpoint_id) is not None:
                raise ValueError("checkpoint domain state already exists")
            checkpoint = self._connection.execute(
                "SELECT root_frame_id,branch_id FROM session_checkpoints "
                "WHERE checkpoint_id=?",
                (checkpoint_id,),
            ).fetchone()
            if (
                checkpoint is None
                or checkpoint["root_frame_id"] != root_frame_id
                or checkpoint["branch_id"] != branch_id
            ):
                raise ValueError("imported state target checkpoint scope is invalid")
            frame = self._connection.execute(
                "SELECT project_id,root_frame_id FROM frames WHERE frame_id=?",
                (root_frame_id,),
            ).fetchone()
            if (
                frame is None
                or str(frame["root_frame_id"] or root_frame_id) != root_frame_id
                or frame["project_id"] != project_id
            ):
                raise ValueError("imported state target session scope is invalid")
            if source_checkpoint_id is not None:
                parent = self._connection.execute(
                    "SELECT root_frame_id FROM checkpoint_state_snapshots "
                    "WHERE checkpoint_id=?",
                    (source_checkpoint_id,),
                ).fetchone()
                if parent is None or parent["root_frame_id"] != root_frame_id:
                    raise ValueError("imported state parent snapshot is unavailable")
            self._validate_import_artifacts(remapped, root_frame_id)
            try:
                self._connection.execute(
                    "INSERT INTO checkpoint_state_snapshots("
                    "checkpoint_id,root_frame_id,branch_id,project_id,"
                    "schema_version,state_json,state_sha256,source_checkpoint_id,"
                    "trust_state,import_source_sha256,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        checkpoint_id,
                        root_frame_id,
                        branch_id,
                        project_id,
                        SCHEMA_VERSION,
                        encoded.decode("utf-8"),
                        digest,
                        source_checkpoint_id,
                        "quarantined_import",
                        source_digest,
                        self._clock_ms(),
                    ),
                )
            except Exception:
                if commit:
                    self._connection.rollback()
                raise
            if commit:
                self._connection.commit()
            row = self._row(checkpoint_id)
        if row is None:
            raise RuntimeError("imported checkpoint domain state did not persist")
        return self._decode(row, include_state=False)

    def restore_checkpoint(
        self,
        *,
        checkpoint_id: str,
        root_frame_id: str,
        project_id: str,
        commit: bool = True,
    ) -> dict[str, Any]:
        """Replace live projections with one verified immutable snapshot."""

        checkpoint_id = self._text("checkpoint_id", checkpoint_id)
        root_frame_id = self._text("root_frame_id", root_frame_id)
        project_id = self._text("project_id", project_id)
        with self._lock:
            row = self._row(checkpoint_id)
            if row is None:
                return self.unavailable_projection(checkpoint_id)
            if row["root_frame_id"] != root_frame_id:
                raise ValueError("checkpoint domain state belongs to another session")
            if row["project_id"] != project_id:
                raise ValueError("checkpoint domain state belongs to another project")
            state = self._validated_state(row)
            self._validate_scope(state, root_frame_id, project_id)
            try:
                self._restore_plans(state["plans"], root_frame_id)
                review = state["review"]
                self._restore_review_steps(review["steps"], root_frame_id)
                annotation_count = self._restore_annotations(
                    review["annotations"], root_frame_id
                )
                self._restore_review_settings(review["settings"], root_frame_id)
                memory = self._restore_memories(
                    state["memory"]["entries"], project_id, root_frame_id
                )
            except Exception:
                if commit:
                    self._connection.rollback()
                raise
            if commit:
                self._connection.commit()
        return {
            "checkpoint_id": checkpoint_id,
            "available": True,
            "applied": True,
            "partial": False,
            "state_sha256": str(row["state_sha256"]),
            "trust_state": str(row["trust_state"] or "local"),
            "plans": {"applied": True, "count": len(state["plans"])},
            "review": {
                "applied": True,
                "step_count": len(state["review"]["steps"]),
                "annotation_count": annotation_count,
                "settings_count": sum(
                    1
                    for item in state["review"]["settings"].values()
                    if item.get("present")
                ),
            },
            # Only this session's own memory changes are undone; what other
            # sessions or a person did since is left as it is, and counted.
            "memory": {
                "applied": True,
                "count": len(state["memory"]["entries"]),
                **memory,
            },
        }

    @staticmethod
    def unavailable_projection(checkpoint_id: str) -> dict[str, Any]:
        return {
            "checkpoint_id": checkpoint_id,
            "available": False,
            "applied": False,
            "partial": True,
            "reason": "legacy_checkpoint_without_domain_state_snapshot",
            "plans": {"applied": False, "preserved_live_state": True},
            "review": {"applied": False, "preserved_live_state": True},
            "memory": {"applied": False, "preserved_live_state": True},
        }

    def _source_state(self, source: Mapping[str, Any]) -> dict[str, Any]:
        if int(source.get("schema_version") or 0) != SCHEMA_VERSION:
            raise ValueError("unsupported imported checkpoint state version")
        raw_state = source.get("state")
        if isinstance(raw_state, Mapping):
            encoded = _canonical_json(dict(raw_state))
        elif isinstance(source.get("state_json"), str):
            try:
                decoded = json.loads(str(source["state_json"]))
            except (TypeError, ValueError):
                raise ValueError("imported checkpoint state JSON is corrupt") from None
            encoded = _canonical_json(decoded)
        else:
            raise ValueError("imported checkpoint state body is missing")
        expected = str(source.get("state_sha256") or "")
        if len(expected) != 64 or _sha256(encoded) != expected:
            raise ValueError("imported checkpoint state checksum mismatch")
        return self._validated_state(
            {
                "schema_version": SCHEMA_VERSION,
                "state_json": encoded.decode("utf-8"),
                "state_sha256": expected,
            }
        )

    def _remap_import_state(
        self,
        source: Mapping[str, Any],
        *,
        root_frame_id: str,
        project_id: str,
        identity_seed: str,
        artifact_id_map: Mapping[str, str],
        identity_replacements: Mapping[str, str],
    ) -> tuple[dict[str, Any], set[str]]:
        plan_map = self._derived_identity_map(
            source["plans"],
            key="plan_id",
            prefix="plan-i-",
            kind="plan",
            seed=identity_seed,
        )
        review = source["review"]
        step_map = self._derived_identity_map(
            review["steps"],
            key="step_id",
            prefix="review-i-",
            kind="review-step",
            seed=identity_seed,
        )
        annotation_map = self._derived_identity_map(
            review["annotations"],
            key="annotation_id",
            prefix="ann_i_",
            kind="annotation",
            seed=identity_seed,
        )
        memory_map = self._derived_identity_map(
            source["memory"]["entries"],
            key="memory_id",
            prefix="mem_i_",
            kind="memory",
            seed=identity_seed,
        )
        if any(old == new for old, new in artifact_id_map.items()):
            raise ValueError("imported Artifact identity was not remapped")
        replacements = {
            **dict(identity_replacements),
            **dict(artifact_id_map),
            **plan_map,
            **step_map,
            **annotation_map,
            **memory_map,
        }
        old_ids = set(replacements)

        plans = []
        for raw in source["plans"]:
            old_plan_id = str(raw["plan_id"])
            item = self._remap_refs(dict(raw), replacements)
            item["plan_id"] = plan_map[old_plan_id]
            item["frame_id"] = root_frame_id
            item["project_id"] = project_id
            old_artifact = str(raw.get("artifact_id") or "")
            item["artifact_id"] = artifact_id_map.get(old_artifact)
            plans.append(item)

        review_steps = []
        for raw in review["steps"]:
            old_step_id = str(raw["step_id"])
            item = self._remap_refs(dict(raw), replacements)
            item["step_id"] = step_map[old_step_id]
            item["frame_id"] = root_frame_id
            if str(item.get("kind") or "").casefold() == "review_settings":
                for key in ("input", "output"):
                    value = item.get(key)
                    payload = dict(value) if isinstance(value, Mapping) else {}
                    payload.update(
                        {
                            "active": False,
                            "reason": "quarantined_session_import",
                        }
                    )
                    if key == "input" and "requested_auto_review" in payload:
                        payload["requested_auto_review"] = False
                    item[key] = payload
            review_steps.append(item)

        annotations = []
        for raw in review["annotations"]:
            old_artifact = str(raw.get("artifact_id") or "")
            mapped_artifact = artifact_id_map.get(old_artifact)
            if not mapped_artifact:
                continue
            old_annotation_id = str(raw["annotation_id"])
            item = self._remap_refs(dict(raw), replacements)
            item["annotation_id"] = annotation_map[old_annotation_id]
            item["root_frame_id"] = root_frame_id
            item["artifact_id"] = mapped_artifact
            annotations.append(item)

        memories = []
        for raw in source["memory"]["entries"]:
            old_memory_id = str(raw["memory_id"])
            item = self._remap_refs(dict(raw), replacements)
            item["memory_id"] = memory_map[old_memory_id]
            item["project_id"] = project_id
            memories.append(item)

        now = self._clock_ms()
        return (
            {
                "version": SCHEMA_VERSION,
                "plans": plans,
                "review": {
                    "steps": review_steps,
                    "annotations": annotations,
                    "settings": {
                        "auto_review": {
                            "present": True,
                            "value": "0",
                            "updated_at": now,
                        },
                        "reviewer_model": {
                            "present": False,
                            "value": None,
                            "updated_at": None,
                        },
                    },
                },
                "memory": {"project_id": project_id, "entries": memories},
            },
            old_ids,
        )

    @staticmethod
    def _derived_identity_map(
        rows: Sequence[Mapping[str, Any]],
        *,
        key: str,
        prefix: str,
        kind: str,
        seed: str,
    ) -> dict[str, str]:
        output: dict[str, str] = {}
        for row in rows:
            old = str(row.get(key) or "")
            if not old or old in output:
                raise ValueError(f"imported checkpoint has invalid {kind} identities")
            digest = hashlib.sha256(
                f"{seed}\0{kind}\0{old}".encode("utf-8")
            ).hexdigest()[:20]
            output[old] = f"{prefix}{digest}"
        return output

    @classmethod
    def _remap_refs(cls, value: Any, replacements: Mapping[str, str]) -> Any:
        if isinstance(value, str):
            return replacements.get(value, value)
        if isinstance(value, list):
            return [cls._remap_refs(item, replacements) for item in value]
        if isinstance(value, Mapping):
            return {
                replacements.get(str(key), str(key)): cls._remap_refs(
                    item, replacements
                )
                for key, item in value.items()
            }
        return value

    @classmethod
    def _identity_residuals(
        cls,
        value: Any,
        *,
        key: str | None = None,
    ) -> set[str]:
        found: set[str] = set()
        if isinstance(value, Mapping):
            for child_key, child in value.items():
                name = str(child_key)
                found.update(cls._identity_residuals(child, key=name))
        elif isinstance(value, list):
            for child in value:
                found.update(cls._identity_residuals(child, key=key))
        elif isinstance(value, str) and key is not None:
            normalized = key.casefold()
            if normalized.endswith("_id") or normalized.endswith("_ids"):
                found.add(value)
        return found

    def _validate_import_artifacts(
        self, state: Mapping[str, Any], root_frame_id: str
    ) -> None:
        artifact_ids = {
            str(plan.get("artifact_id"))
            for plan in state["plans"]
            if plan.get("artifact_id")
        }
        artifact_ids.update(
            str(annotation.get("artifact_id"))
            for annotation in state["review"]["annotations"]
            if annotation.get("artifact_id")
        )
        for artifact_id in sorted(artifact_ids):
            row = self._connection.execute(
                "SELECT root_frame_id FROM artifacts WHERE artifact_id=?",
                (artifact_id,),
            ).fetchone()
            if row is None or row["root_frame_id"] != root_frame_id:
                raise ValueError("imported checkpoint Artifact mapping is unavailable")

    def _capture_state(self, root_frame_id: str, project_id: str) -> dict[str, Any]:
        plans = [
            self._plan_row(row)
            for row in self._bounded_rows(
                "SELECT * FROM plans WHERE frame_id=? "
                "ORDER BY created_at,plan_id LIMIT ?",
                (root_frame_id, MAX_PLANS + 1),
                limit=MAX_PLANS,
                label="plans",
            )
        ]
        review_steps = [
            self._review_step_row(row)
            for row in self._bounded_rows(
                "SELECT * FROM frame_steps WHERE frame_id=? "
                "AND lower(kind) IN (?,?) ORDER BY seq,step_id LIMIT ?",
                (root_frame_id, *_REVIEW_KINDS, MAX_REVIEW_STEPS + 1),
                limit=MAX_REVIEW_STEPS,
                label="review steps",
            )
        ]
        annotations = [
            dict(row)
            for row in self._bounded_rows(
                "SELECT * FROM annotations WHERE root_frame_id=? "
                "ORDER BY created_at,annotation_id LIMIT ?",
                (root_frame_id, MAX_ANNOTATIONS + 1),
                limit=MAX_ANNOTATIONS,
                label="review annotations",
            )
        ]
        memories = [
            dict(row)
            for row in self._bounded_rows(
                # H-40: the review state travels too, or restoring a checkpoint
                # would turn a pending capture into a confirmed memory; and
                # R1-MEM-12 what a proposed correction would replace.
                "SELECT memory_id,project_id,block,content,created_at,updated_at,"
                "status,evidence,replaces "
                "FROM memories WHERE project_id=? ORDER BY created_at,memory_id "
                "LIMIT ?",
                (project_id, MAX_MEMORIES + 1),
                limit=MAX_MEMORIES,
                label="memories",
            )
        ]
        setting_keys = {
            name: template.format(root_frame_id=root_frame_id)
            for name, template in _REVIEW_SETTING_NAMES.items()
        }
        rows = self._connection.execute(
            "SELECT key,value,updated_at FROM settings WHERE key IN (?,?)",
            tuple(setting_keys.values()),
        ).fetchall()
        settings_by_key = {str(row["key"]): dict(row) for row in rows}
        settings = {}
        for name, key in setting_keys.items():
            row = settings_by_key.get(key)
            settings[name] = {
                "present": row is not None,
                "value": row.get("value") if row else None,
                "updated_at": row.get("updated_at") if row else None,
            }
        return {
            "version": SCHEMA_VERSION,
            "plans": plans,
            "review": {
                "steps": review_steps,
                "annotations": annotations,
                "settings": settings,
            },
            "memory": {"project_id": project_id, "entries": memories},
        }

    def _bounded_rows(
        self,
        sql: str,
        params: Sequence[Any],
        *,
        limit: int,
        label: str,
    ) -> list[sqlite3.Row]:
        rows = self._connection.execute(sql, tuple(params)).fetchall()
        if len(rows) > limit:
            raise ValueError(f"checkpoint has too many {label} to snapshot safely")
        return list(rows)

    @staticmethod
    def _plan_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        item["steps"] = _json_value(item.get("steps"), [])
        item["step_status"] = _json_value(item.get("step_status"), {})
        if not isinstance(item["steps"], list):
            item["steps"] = []
        if not isinstance(item["step_status"], Mapping):
            item["step_status"] = {}
        return item

    @staticmethod
    def _review_step_row(row: sqlite3.Row) -> dict[str, Any]:
        item = dict(row)
        for key in ("input", "output"):
            item[key] = _json_value(item.get(key), None)
        return item

    def _validated_state(self, row: Mapping[str, Any]) -> dict[str, Any]:
        if int(row["schema_version"] or 0) != SCHEMA_VERSION:
            raise ValueError("unsupported checkpoint domain state version")
        try:
            state = json.loads(str(row["state_json"]))
        except (TypeError, ValueError):
            raise ValueError("checkpoint domain state JSON is corrupt") from None
        if not isinstance(state, dict) or state.get("version") != SCHEMA_VERSION:
            raise ValueError("checkpoint domain state body is invalid")
        encoded = _canonical_json(state)
        if len(encoded) > MAX_STATE_BYTES:
            raise ValueError("checkpoint domain state exceeds the size limit")
        if _sha256(encoded) != row["state_sha256"]:
            raise ValueError("checkpoint domain state checksum mismatch")
        plans = state.get("plans")
        review = state.get("review")
        memory = state.get("memory")
        if not isinstance(plans, list) or len(plans) > MAX_PLANS:
            raise ValueError("checkpoint plan snapshot is invalid")
        if not isinstance(review, Mapping):
            raise ValueError("checkpoint review snapshot is invalid")
        if (
            not isinstance(review.get("steps"), list)
            or len(review["steps"]) > MAX_REVIEW_STEPS
        ):
            raise ValueError("checkpoint review steps snapshot is invalid")
        if (
            not isinstance(review.get("annotations"), list)
            or len(review["annotations"]) > MAX_ANNOTATIONS
        ):
            raise ValueError("checkpoint review annotations snapshot is invalid")
        if not isinstance(review.get("settings"), Mapping):
            raise ValueError("checkpoint review settings snapshot is invalid")
        if not isinstance(memory, Mapping):
            raise ValueError("checkpoint memory snapshot is invalid")
        if (
            not isinstance(memory.get("entries"), list)
            or len(memory["entries"]) > MAX_MEMORIES
        ):
            raise ValueError("checkpoint memory entries snapshot is invalid")
        return state

    @staticmethod
    def _validate_scope(
        state: Mapping[str, Any], root_frame_id: str, project_id: str
    ) -> None:
        seen: dict[str, set[str]] = {
            "plans": set(),
            "review steps": set(),
            "annotations": set(),
            "memories": set(),
        }

        def unique(bucket: str, value: Any) -> str:
            text = str(value or "")
            if not text or text in seen[bucket]:
                raise ValueError(f"checkpoint {bucket} contain invalid identities")
            seen[bucket].add(text)
            return text

        for plan in state["plans"]:
            if not isinstance(plan, Mapping):
                raise ValueError("checkpoint plan row is invalid")
            unique("plans", plan.get("plan_id"))
            if (
                plan.get("frame_id") != root_frame_id
                or plan.get("project_id") != project_id
            ):
                raise ValueError("checkpoint plan row escaped its session scope")
        review = state["review"]
        for step in review["steps"]:
            if not isinstance(step, Mapping):
                raise ValueError("checkpoint review step row is invalid")
            unique("review steps", step.get("step_id"))
            if (
                step.get("frame_id") != root_frame_id
                or str(step.get("kind") or "").casefold() not in _REVIEW_KINDS
            ):
                raise ValueError("checkpoint review step escaped its session scope")
        for annotation in review["annotations"]:
            if not isinstance(annotation, Mapping):
                raise ValueError("checkpoint annotation row is invalid")
            unique("annotations", annotation.get("annotation_id"))
            if annotation.get("root_frame_id") != root_frame_id:
                raise ValueError("checkpoint annotation escaped its session scope")
        memory = state["memory"]
        if memory.get("project_id") != project_id:
            raise ValueError("checkpoint memory snapshot escaped its project scope")
        for item in memory["entries"]:
            if not isinstance(item, Mapping):
                raise ValueError("checkpoint memory row is invalid")
            unique("memories", item.get("memory_id"))
            if item.get("project_id") != project_id:
                raise ValueError("checkpoint memory row escaped its project scope")
        for name in _REVIEW_SETTING_NAMES:
            item = review["settings"].get(name)
            if not isinstance(item, Mapping) or not isinstance(
                item.get("present"), bool
            ):
                raise ValueError("checkpoint review setting is invalid")

    def _restore_plans(self, plans: list[dict[str, Any]], root_frame_id: str) -> None:
        self._reject_foreign_ids("plans", "plan_id", "frame_id", root_frame_id, plans)
        self._connection.execute("DELETE FROM plans WHERE frame_id=?", (root_frame_id,))
        for item in plans:
            # As deleting the file does: the plan stays, without the link to it.
            artifact_id = item.get("artifact_id")
            if (
                self._connection.execute(
                    "SELECT 1 FROM artifacts WHERE artifact_id=?", (artifact_id,)
                ).fetchone()
                is None
            ):
                artifact_id = None
            self._connection.execute(
                "INSERT INTO plans(plan_id,frame_id,project_id,title,rationale,"
                "confidence,steps,status,step_status,artifact_id,created_at,"
                "updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item["plan_id"],
                    root_frame_id,
                    item["project_id"],
                    item.get("title"),
                    item.get("rationale"),
                    item.get("confidence"),
                    _canonical_json(item.get("steps") or []).decode("utf-8"),
                    item.get("status") or "draft",
                    _canonical_json(item.get("step_status") or {}).decode("utf-8"),
                    artifact_id,
                    int(item.get("created_at") or 0),
                    int(item.get("updated_at") or 0),
                ),
            )

    def _restore_review_steps(
        self, steps: list[dict[str, Any]], root_frame_id: str
    ) -> None:
        self._reject_foreign_ids(
            "frame_steps", "step_id", "frame_id", root_frame_id, steps
        )
        self._connection.execute(
            "DELETE FROM frame_steps WHERE frame_id=? AND lower(kind) IN (?,?)",
            (root_frame_id, *_REVIEW_KINDS),
        )
        for item in steps:
            if item.get("status") == "running":
                # Its end was written where it ran, or nowhere, and it would go on
                # for good. A review that still runs writes its result over this.
                item = {**item, **_UNFINISHED_REVIEW}
            self._connection.execute(
                "INSERT INTO frame_steps(step_id,frame_id,seq,kind,title,summary,"
                "input,output,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item["step_id"],
                    root_frame_id,
                    int(item.get("seq") or 0),
                    str(item.get("kind") or "review"),
                    item.get("title"),
                    item.get("summary"),
                    self._optional_json(item.get("input")),
                    self._optional_json(item.get("output")),
                    item.get("status"),
                    int(item.get("created_at") or 0),
                    int(item.get("updated_at") or item.get("created_at") or 0),
                ),
            )

    def _restore_annotations(
        self, annotations: list[dict[str, Any]], root_frame_id: str
    ) -> int:
        """Put the snapshot's comments back and return how many there are."""
        self._reject_foreign_ids(
            "annotations",
            "annotation_id",
            "root_frame_id",
            root_frame_id,
            annotations,
        )
        # The holders that are about to be overwritten, read BEFORE the delete.
        #
        # The snapshot's own holders are not the whole set. A checkpoint taken
        # while a pin was `open` records no holder for it -- and if a turn
        # reserves that pin afterwards and the session is then reverted to that
        # older checkpoint, the delete below destroys the live `reserved` row
        # while its ledger entry, which the snapshot never mentioned, stays
        # `reserved` forever. Reserved against a pin that no longer exists:
        # unreachable by any UI action, and permanently in flight to every
        # recovery pass that goes looking.
        live_holders = {
            str(row["reservation_id"])
            for row in self._connection.execute(
                "SELECT DISTINCT reservation_id FROM annotations "
                "WHERE root_frame_id=? AND reservation_id IS NOT NULL",
                (root_frame_id,),
            ).fetchall()
            if row["reservation_id"]
        }
        self._connection.execute(
            "DELETE FROM annotations WHERE root_frame_id=?", (root_frame_id,)
        )
        # Every holder the snapshot names, settled in the same transaction as
        # the pins.
        #
        # Normalising the pin alone left its ledger row at `reserved` or
        # `pending`, so the two disagreed about the same admission: the pin was
        # `open` and the record said a turn was still holding it. Reconcile
        # derives from the rows while the ledger is non-terminal, so it said
        # `released` -- correctly -- and then the moment a user resolved or
        # dismissed that pin the derivation flipped to `sent`. The same
        # reservation, two contradictory answers, the second one arrived at by
        # an ordinary review action.
        #
        # A CAS, not an assignment: an admission that really was `sent` before
        # the checkpoint was taken keeps saying so. `_stamp_admission_locked`
        # would do this, but it belongs to the annotations repository and this
        # transaction is already open here.
        holders = live_holders | {
            str(item.get("reservation_id"))
            for item in annotations
            if item.get("reservation_id")
        }
        # Scoped twice, in the read above and in the CAS below, and the pair is
        # what holds: a neighbouring session's in-flight turn is none of this
        # restore's business. Removing either alone changes nothing observable
        # because the other still catches it -- removing both lets a revert in
        # one session free a pin held by a live turn in another, which is what
        # the scope test drives.
        for holder in sorted(holders):
            self._connection.execute(
                "UPDATE annotation_admissions SET state='released', updated_at=? "
                "WHERE reservation_id=? AND root_frame_id=? "
                "AND state IN ('reserved','pending')",
                (self._clock_ms(), holder, root_frame_id),
            )
        restored = 0
        for item in annotations:
            artifact = self._connection.execute(
                "SELECT root_frame_id FROM artifacts WHERE artifact_id=?",
                (item.get("artifact_id"),),
            ).fetchone()
            if artifact is None:
                # The file was deleted, and its comments with it.
                continue
            if artifact["root_frame_id"] != root_frame_id:
                raise ValueError("checkpoint annotation Artifact is unavailable")
            settled = settle_restored_annotation(item)
            self._connection.execute(
                # `version_id` and `checksum` travel. They were added by
                # migration 12 because an annotation that names only the
                # artifact lets a re-plot between the pin and the send change
                # what the model is shown -- and the capture above is
                # `SELECT *`, so they were being read and then dropped here.
                # Every restore silently unbound every pin in the session and
                # put the "resolve to latest" behaviour back.
                # `reservation_id` travels too, and `status` is normalised
                # through the same rule import uses. A checkpoint taken
                # mid-flight captures `reserved` plus a holder; the request
                # that held it did not survive the restore, so writing the raw
                # pair back produced a pin that is `reserved` with a holder no
                # live request answers for -- and the earlier code wrote the
                # status without the id, leaving `reserved` + NULL, which
                # `recover_stranded_admissions` cannot even find because it
                # matches on the holder. Unresolvable by any UI action.
                "INSERT INTO annotations(annotation_id,root_frame_id,artifact_id,"
                "artifact_name,rel_x,rel_y,number,body,status,created_at,"
                "updated_at,version_id,checksum,reservation_id,kind,locator) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    item["annotation_id"],
                    root_frame_id,
                    item["artifact_id"],
                    item.get("artifact_name"),
                    float(item.get("rel_x") or 0),
                    float(item.get("rel_y") or 0),
                    int(item.get("number") or 0),
                    str(item.get("body") or ""),
                    str(settled.get("status") or "open"),
                    int(item.get("created_at") or 0),
                    int(item.get("updated_at") or item.get("created_at") or 0),
                    item.get("version_id"),
                    item.get("checksum"),
                    settled.get("reservation_id"),
                    # Without them a comment on a PDF or a page has no place.
                    *_comment_place(item),
                ),
            )
            restored += 1
        return restored

    def _restore_review_settings(
        self, settings: Mapping[str, Any], root_frame_id: str
    ) -> None:
        for name, template in _REVIEW_SETTING_NAMES.items():
            key = template.format(root_frame_id=root_frame_id)
            self._connection.execute("DELETE FROM settings WHERE key=?", (key,))
            item = settings[name]
            if item.get("present"):
                self._connection.execute(
                    "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?)",
                    (
                        key,
                        item.get("value"),
                        int(item.get("updated_at") or self._clock_ms()),
                    ),
                )

    def _restore_memories(
        self, memories: list[dict[str, Any]], project_id: str, root_frame_id: str
    ) -> dict[str, int]:
        """Undo this session's own memory changes since the snapshot; only those.

        The project's memories are shared: other sessions propose into them
        and a person keeps, types, corrects, moves and deletes them on the
        Memory page. Putting the whole snapshot back deleted and rewrote all
        of that on one session's revert. A memory is now set back to its
        snapshot state only when the difference is provably this session's
        doing (`_own_memory_moves`); every other difference is left as it is
        and counted in ``left_as_is``. A memory moved to another scope
        (H-47) or deleted by a person is never written back.

        R1-MEM-28: nor is a memory that is forgotten now. A revert to before
        the ``memory_forget`` put it back in effect; it now stays forgotten
        (left as it is, its undo still the way back) -- and is not deleted
        either, so the capture keeps comparing against it.
        """

        snapshot = {str(item["memory_id"]): item for item in memories}
        current = {
            str(row["memory_id"]): dict(row)
            for row in self._connection.execute(
                "SELECT memory_id,block,content,created_at,updated_at,status,"
                "evidence FROM memories WHERE project_id=?",
                (project_id,),
            ).fetchall()
        }
        trail = self._memory_trail(root_frame_id)
        moves = self._own_memory_moves(root_frame_id, project_id, current, trail)
        undone = left = 0
        written: list[dict[str, Any]] = []
        for memory_id in sorted(set(snapshot) | set(current)):
            then = _memory_state(snapshot.get(memory_id))
            now = _memory_state(current.get(memory_id))
            if then == now:
                continue
            if now is not None and now[2] == "forgotten":
                left += 1
                continue
            if not _reachable(then, now, moves.get(memory_id, set())):
                left += 1
                continue
            item = snapshot.get(memory_id)
            if item is None:
                self._connection.execute(
                    "DELETE FROM memories WHERE memory_id=?", (memory_id,)
                )
            elif memory_id not in current:
                elsewhere = self._connection.execute(
                    "SELECT 1 FROM memories WHERE memory_id=?", (memory_id,)
                ).fetchone()
                if elsewhere is not None:
                    left += 1
                    continue
                self._connection.execute(
                    # `updated_at` too: retention asks when a memory was last
                    # touched, so restoring a corrected memory without it would
                    # re-expire the correction on the original's clock.
                    # A checkpoint from before H-40 has no status: its rows
                    # were in effect, so they come back confirmed.
                    "INSERT INTO memories(memory_id,project_id,block,content,"
                    "created_at,updated_at,status,evidence,replaces) "
                    "VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        memory_id,
                        project_id,
                        item.get("block"),
                        item.get("content"),
                        int(item.get("created_at") or 0),
                        item.get("updated_at"),
                        item.get("status") or "confirmed",
                        item.get("evidence"),
                        item.get("replaces"),
                    ),
                )
            else:
                # The sessions behind the row stay as they are now.
                self._connection.execute(
                    "UPDATE memories SET block=?, content=?, updated_at=?, "
                    "status=? WHERE memory_id=?",
                    (
                        item.get("block"),
                        item.get("content"),
                        item.get("updated_at"),
                        item.get("status") or "confirmed",
                        memory_id,
                    ),
                )
            written.append({"memory_id": memory_id, "from": now, "to": then})
            undone += 1
        if written:
            self._save_memory_trail(root_frame_id, trail + written)
        return {"undone": undone, "left_as_is": left}

    def _own_memory_moves(
        self,
        root_frame_id: str,
        project_id: str,
        current: Mapping[str, Mapping[str, Any]],
        trail: Sequence[Mapping[str, Any]],
    ) -> dict[str, set[tuple[Any, Any]]]:
        """Each memory's state changes this session made, as (from, to) pairs.

        Three sources, all this session's own: its agent's changes, recorded
        as ``memory`` steps under its frames (H-45); its undecided proposals
        (``pending`` / ``held`` with this session alone in ``evidence``); and
        what an earlier restore of this session wrote (the trail), so an undo
        or a switch back can put it back. A person's Keep, Dismiss, edit,
        move or delete is in none of them.
        """

        moves: dict[str, set[tuple[Any, Any]]] = {}

        def add(memory_id: Any, before: Any, after: Any) -> None:
            moves.setdefault(str(memory_id), set()).add((before, after))

        rows = self._connection.execute(
            "SELECT output FROM frame_steps WHERE kind='memory' AND frame_id IN "
            "(SELECT frame_id FROM frames WHERE frame_id=? OR root_frame_id=?) "
            "ORDER BY created_at, seq",
            (root_frame_id, root_frame_id),
        ).fetchall()
        for row in rows:
            try:
                change = (json.loads(row["output"] or "{}") or {}).get("memory")
            except (TypeError, ValueError, AttributeError):
                continue
            if not isinstance(change, Mapping):
                continue
            if change.get("project_id") != project_id or not change.get("memory_id"):
                continue
            before, after = change.get("before"), change.get("after")
            action = change.get("action")
            if action == "remember" and isinstance(after, Mapping):
                add(change["memory_id"], None, _change_state(after, "confirmed"))
            elif action == "update" and isinstance(before, Mapping):
                if isinstance(after, Mapping):
                    add(
                        change["memory_id"],
                        _change_state(before, "confirmed"),
                        _change_state(after, "confirmed"),
                    )
            elif action == "forget" and isinstance(before, Mapping):
                add(
                    change["memory_id"],
                    _change_state(before, "confirmed"),
                    _change_state(before, "forgotten"),
                )
        for memory_id, row in current.items():
            if str(row.get("status")) in ("pending", "held") and _evidence(
                row.get("evidence")
            ) == [root_frame_id]:
                add(memory_id, None, _memory_state(row))
        for entry in trail:
            add(
                entry.get("memory_id"),
                _state_from_json(entry.get("from")),
                _state_from_json(entry.get("to")),
            )
        return moves

    def _memory_trail(self, root_frame_id: str) -> list[dict[str, Any]]:
        row = self._connection.execute(
            "SELECT value FROM settings WHERE key=?",
            (MEMORY_TRAIL_KEY.format(root_frame_id=root_frame_id),),
        ).fetchone()
        try:
            trail = json.loads(row["value"]) if row is not None else []
        except (TypeError, ValueError):
            return []
        return [entry for entry in trail if isinstance(entry, dict)]

    def _save_memory_trail(
        self, root_frame_id: str, trail: Sequence[Mapping[str, Any]]
    ) -> None:
        self._connection.execute(
            "INSERT INTO settings(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
            "updated_at=excluded.updated_at",
            (
                MEMORY_TRAIL_KEY.format(root_frame_id=root_frame_id),
                json.dumps(list(trail)[-MAX_MEMORY_TRAIL:]),
                self._clock_ms(),
            ),
        )

    def _reject_foreign_ids(
        self,
        table: str,
        id_column: str,
        scope_column: str,
        scope_id: str,
        rows: Sequence[Mapping[str, Any]],
    ) -> None:
        ids = [str(item[id_column]) for item in rows]
        if not ids:
            return
        placeholders = ",".join("?" for _ in ids)
        foreign = self._connection.execute(
            f"SELECT {id_column} FROM {table} WHERE {id_column} IN ({placeholders}) "
            f"AND {scope_column}!=? LIMIT 1",
            (*ids, scope_id),
        ).fetchone()
        if foreign is not None:
            raise ValueError(f"checkpoint {table} identity belongs to another scope")

    @staticmethod
    def _optional_json(value: Any) -> str | None:
        if value is None:
            return None
        return _canonical_json(value).decode("utf-8")

    def _row(self, checkpoint_id: str) -> sqlite3.Row | None:
        return self._connection.execute(
            "SELECT * FROM checkpoint_state_snapshots WHERE checkpoint_id=?",
            (checkpoint_id,),
        ).fetchone()

    def _decode(self, row: sqlite3.Row, *, include_state: bool) -> dict[str, Any]:
        state = self._validated_state(row)
        result = {
            key: row[key]
            for key in (
                "checkpoint_id",
                "root_frame_id",
                "branch_id",
                "project_id",
                "schema_version",
                "state_sha256",
                "source_checkpoint_id",
                "trust_state",
                "import_source_sha256",
                "created_at",
            )
        }
        result["counts"] = {
            "plans": len(state["plans"]),
            "review_steps": len(state["review"]["steps"]),
            "annotations": len(state["review"]["annotations"]),
            "memories": len(state["memory"]["entries"]),
        }
        result["available"] = True
        result["restorable"] = True
        result["quarantined"] = result["trust_state"] != "local"
        result["contains_bodies"] = bool(include_state)
        if include_state:
            result["state"] = state
        return result

    @staticmethod
    def _text(name: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
        return value


__all__ = [
    "CHECKPOINT_STATE_SCHEMA",
    "CheckpointStateRepository",
    "SCHEMA_VERSION",
]
