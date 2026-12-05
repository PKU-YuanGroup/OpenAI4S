"""Exact lifecycle deletion for one scientific session or whole project.

SQLite foreign keys are intentionally absent from the compatibility schema, so
deletion must name every owned aggregate explicitly.  This repository owns that
single-transaction boundary and returns filesystem candidates to the server;
it never unlinks a path itself.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from typing import Any

from openai4s.storage.checkpoint_state import MEMORY_TRAIL_KEY
from openai4s.storage.snapshots import revert_recovery_setting_key


class SessionDeletionRepository:
    """Delete durable session aggregates without crossing ownership scopes."""

    def __init__(self, connection: sqlite3.Connection, lock: Any) -> None:
        self._connection = connection
        self._lock = lock

    def project_session_ids(self, project_id: str) -> list[str]:
        """Return only canonical roots owned by ``project_id``."""

        with self._lock:
            rows = self._connection.execute(
                "SELECT frame_id FROM frames WHERE project_id=? "
                "AND (root_frame_id=frame_id OR root_frame_id IS NULL) "
                "ORDER BY created_at,frame_id",
                (project_id,),
            ).fetchall()
        return [str(row["frame_id"]) for row in rows]

    def delete_session(self, root_frame_id: str) -> dict[str, Any]:
        """Delete exactly one root session and return safe-cleanup candidates."""

        root_frame_id = self._required("root_frame_id", root_frame_id)
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                row = self._connection.execute(
                    "SELECT frame_id,root_frame_id,project_id FROM frames "
                    "WHERE frame_id=?",
                    (root_frame_id,),
                ).fetchone()
                if row is None:
                    self._connection.commit()
                    return self._empty_result(root_frame_id=root_frame_id)
                canonical = str(row["root_frame_id"] or row["frame_id"])
                if canonical != root_frame_id:
                    raise ValueError("session deletion requires a root frame id")
                frame_ids = self._frame_ids_for_roots_locked((root_frame_id,))
                artifact_ids = self._artifact_ids_locked(
                    "root_frame_id=?", (root_frame_id,)
                )
                result = self._delete_aggregate_locked(
                    root_frame_ids=(root_frame_id,),
                    frame_ids=frame_ids,
                    artifact_ids=artifact_ids,
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return {
            **result,
            "deleted": True,
            "project_id": str(row["project_id"]),
        }

    def delete_project(self, project_id: str) -> dict[str, Any]:
        """Delete a project using the same complete session aggregate boundary."""

        project_id = self._required("project_id", project_id)
        with self._lock:
            try:
                self._connection.execute("BEGIN IMMEDIATE")
                project = self._connection.execute(
                    "SELECT project_id FROM projects WHERE project_id=?",
                    (project_id,),
                ).fetchone()
                root_frame_ids = tuple(self.project_session_ids(project_id))
                frame_ids = tuple(
                    str(row["frame_id"])
                    for row in self._connection.execute(
                        "SELECT frame_id FROM frames WHERE project_id=? "
                        "ORDER BY created_at,frame_id",
                        (project_id,),
                    ).fetchall()
                )
                artifact_ids = self._artifact_ids_locked("project_id=?", (project_id,))
                result = self._delete_aggregate_locked(
                    root_frame_ids=root_frame_ids,
                    frame_ids=frame_ids,
                    artifact_ids=artifact_ids,
                    project_id=project_id,
                )
                self._delete_counted(
                    result["deleted_rows"],
                    "permission_rules",
                    "scope='project' AND scope_id=?",
                    (project_id,),
                )
                self._delete_counted(
                    result["deleted_rows"],
                    "capability_states",
                    "scope='project' AND scope_id=?",
                    (project_id,),
                )
                self._delete_counted(
                    result["deleted_rows"],
                    "capability_events",
                    "scope='project' AND scope_id=?",
                    (project_id,),
                )
                for table in ("folders", "notes", "memories"):
                    self._delete_counted(
                        result["deleted_rows"],
                        table,
                        "project_id=?",
                        (project_id,),
                    )
                self._delete_counted(
                    result["deleted_rows"],
                    "projects",
                    "project_id=?",
                    (project_id,),
                )
                self._connection.commit()
            except Exception:
                self._connection.rollback()
                raise
        return {
            **result,
            "deleted": project is not None,
            "project_id": project_id,
        }

    def _delete_aggregate_locked(
        self,
        *,
        root_frame_ids: Iterable[str],
        frame_ids: Iterable[str],
        artifact_ids: Iterable[str],
        project_id: str | None = None,
    ) -> dict[str, Any]:
        roots = self._unique(root_frame_ids)
        frames = self._unique(frame_ids)
        artifacts = self._unique(artifact_ids)
        deleted_rows: dict[str, int] = {}

        # RL trajectories are session-owned content. Include delegated child
        # episodes through parent_episode_id before deleting their frames.
        episode_ids: set[str] = set()
        if roots or frames:
            rows = self._connection.execute(
                "SELECT episode_id FROM rl_episodes WHERE session_id IN "
                + self._marks(roots + frames),
                roots + frames,
            ).fetchall()
            episode_ids.update(str(row["episode_id"]) for row in rows)
            while episode_ids:
                children = self._connection.execute(
                    "SELECT episode_id FROM rl_episodes WHERE parent_episode_id IN "
                    + self._marks(tuple(sorted(episode_ids))),
                    tuple(sorted(episode_ids)),
                ).fetchall()
                fresh = {str(row["episode_id"]) for row in children} - episode_ids
                if not fresh:
                    break
                episode_ids.update(fresh)
            if episode_ids:
                marks = self._marks(tuple(sorted(episode_ids)))
                params = tuple(sorted(episode_ids))
                # Run requests, results and step receipts are keyed by
                # request_id, not episode_id: reach them through the
                # episode's run receipts, then delete those receipts too.
                request_ids = self._unique(
                    row["request_id"]
                    for row in self._connection.execute(
                        f"SELECT request_id FROM rl_run_receipts WHERE episode_id IN {marks}",
                        params,
                    ).fetchall()
                )
                if request_ids:
                    request_marks = self._marks(request_ids)
                    for table in (
                        "rl_step_receipts",
                        "rl_run_results",
                        "rl_run_requests",
                    ):
                        self._delete_counted(
                            deleted_rows,
                            table,
                            f"request_id IN {request_marks}",
                            request_ids,
                        )
                for table in (
                    "rl_run_receipts",
                    "rl_phase_bindings",
                    "rl_observations",
                    "rl_decisions",
                    "rl_segments",
                    "rl_execution_events",
                    "rl_reward_annotations",
                    "rl_cost_records",
                    "rl_dataset_snapshots",
                    "rl_episodes",
                ):
                    self._delete_counted(
                        deleted_rows, table, f"episode_id IN {marks}", params
                    )

        version_rows = []
        if artifacts:
            version_rows = self._connection.execute(
                "SELECT version_id,path,snapshot_path,env_snapshot_id "
                f"FROM artifact_versions WHERE artifact_id IN {self._marks(artifacts)}",
                artifacts,
            ).fetchall()
        version_ids = self._unique(row["version_id"] for row in version_rows)
        observation_env_rows = []
        if artifacts:
            observation_env_rows = self._connection.execute(
                "SELECT env_snapshot_id FROM artifact_capture_observations "
                f"WHERE artifact_id IN {self._marks(artifacts)} "
                "AND env_snapshot_id IS NOT NULL",
                artifacts,
            ).fetchall()
        cell_ids = ()
        if roots or frames:
            clauses: list[str] = []
            params: tuple[Any, ...] = ()
            if roots:
                clauses.append(f"root_frame_id IN {self._marks(roots)}")
                params += roots
            if frames:
                clauses.append(f"frame_id IN {self._marks(frames)}")
                params += frames
            cell_ids = self._unique(
                row["producing_cell_id"]
                for row in self._connection.execute(
                    "SELECT producing_cell_id FROM execution_log WHERE "
                    + " OR ".join(clauses),
                    params,
                ).fetchall()
            )
        env_snapshot_ids = self._unique(
            row["env_snapshot_id"]
            for row in (*version_rows, *observation_env_rows)
            if row["env_snapshot_id"]
        )
        path_candidates = self._unique(
            path
            for row in version_rows
            for path in (row["path"], row["snapshot_path"])
            if path
        )
        tree_ids = ()
        if roots:
            tree_ids = self._unique(
                row["workspace_tree_id"]
                for row in self._connection.execute(
                    "SELECT workspace_tree_id FROM session_checkpoints "
                    f"WHERE root_frame_id IN {self._marks(roots)} "
                    "AND workspace_tree_id IS NOT NULL",
                    roots,
                ).fetchall()
            )
        group_ids = ()
        # A delegated child runs its own Agent under its own frame, so its
        # Action Ledger and kernel generations are keyed by the child's frame
        # id, not the root's. Keyed by the root alone, they outlived the
        # session: the sub-agents' text, tool arguments and results stayed.
        ledger_keys = self._unique(roots + frames)
        if ledger_keys:
            group_ids = self._unique(
                row["group_id"]
                for row in self._connection.execute(
                    "SELECT group_id FROM action_groups "
                    f"WHERE root_frame_id IN {self._marks(ledger_keys)}",
                    ledger_keys,
                ).fetchall()
            )

        if roots:
            root_where = f"root_frame_id IN {self._marks(roots)}"
            # An Auto Mode run's budget rows are keyed by its run id only, so
            # they are reached through the runs before those go.
            run_ids = self._unique(
                row["run_id"]
                for row in self._connection.execute(
                    "SELECT run_id FROM auto_mode_runs WHERE " + root_where, roots
                ).fetchall()
            )
            if run_ids:
                run_marks = self._marks(run_ids)
                for table in (
                    "auto_mode_budget_events",
                    "auto_mode_budget_reservations",
                    "auto_mode_budget_state",
                ):
                    self._delete_counted(
                        deleted_rows,
                        table,
                        f"run_id IN {run_marks} OR root_run_id IN {run_marks}",
                        run_ids + run_ids,
                    )
            # Remove Auto Mode bindings before deleting action-ledger rows.
            # Sealed repair ledgers reject event/attempt DELETE while their
            # binding exists; aggregate deletion intentionally removes the
            # owner first in this same transaction.
            for table in (
                "review_findings",
                "repair_execution_groups",
                "repair_runs",
                "permission_review_assessments",
                "review_runs",
                "auto_mode_events",
                "auto_mode_runs",
            ):
                self._delete_counted(deleted_rows, table, root_where, roots)
            self._delete_counted(
                deleted_rows,
                "auto_mode_selections",
                "scope_kind='frame' AND scope_id IN " + self._marks(roots),
                roots,
            )
        if group_ids:
            # A repair binding of a child's group would seal its events and
            # restrict its delete; it goes first, as the root's do above.
            for table, column in (
                ("repair_execution_groups", "action_group_id"),
                ("action_events", "group_id"),
                ("execution_attempts", "group_id"),
            ):
                self._delete_counted(
                    deleted_rows,
                    table,
                    f"{column} IN {self._marks(group_ids)}",
                    group_ids,
                )
        # A saved DataPro result has the same lifecycle as its owning session,
        # project, or Artifact. Delete entries first because legacy installs
        # may have opened the database with foreign-key enforcement disabled.
        datapro_clauses: list[str] = []
        datapro_params: tuple[Any, ...] = ()
        if roots:
            datapro_clauses.append(f"root_frame_id IN {self._marks(roots)}")
            datapro_params += roots
        if artifacts:
            datapro_clauses.append(f"artifact_id IN {self._marks(artifacts)}")
            datapro_params += artifacts
        if project_id is not None:
            datapro_clauses.append("project_id=?")
            datapro_params += (project_id,)
        if datapro_clauses:
            batch_ids = self._unique(
                row["batch_id"]
                for row in self._connection.execute(
                    "SELECT batch_id FROM datapro_index_batches WHERE "
                    + " OR ".join(datapro_clauses),
                    datapro_params,
                ).fetchall()
            )
            if batch_ids:
                self._delete_counted(
                    deleted_rows,
                    "datapro_index_entries",
                    f"batch_id IN {self._marks(batch_ids)}",
                    batch_ids,
                )
                self._delete_counted(
                    deleted_rows,
                    "datapro_index_batches",
                    f"batch_id IN {self._marks(batch_ids)}",
                    batch_ids,
                )
        if roots:
            root_where = f"root_frame_id IN {self._marks(roots)}"
            # Explicit rather than relying on foreign-key cascades: older
            # databases may have been opened with enforcement disabled, and
            # the recovery ledger must never outlive the message it binds.
            delivery_ids = self._unique(
                row["delivery_id"]
                for row in self._connection.execute(
                    "SELECT delivery_id FROM completion_deliveries WHERE " + root_where,
                    roots,
                ).fetchall()
            )
            if delivery_ids:
                self._delete_counted(
                    deleted_rows,
                    "completion_delivery_artifacts",
                    f"delivery_id IN {self._marks(delivery_ids)}",
                    delivery_ids,
                )
            self._delete_counted(
                deleted_rows,
                "completion_deliveries",
                root_where,
                roots,
            )
            request_tables = {
                str(row[0])
                for row in self._connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name IN ('delegation_requests','delegation_attempts')"
                )
            }
            if "delegation_requests" in request_tables:
                request_ids = self._unique(
                    row["request_id"]
                    for row in self._connection.execute(
                        "SELECT request_id FROM delegation_requests WHERE "
                        + root_where,
                        roots,
                    ).fetchall()
                )
                if request_ids and "delegation_attempts" in request_tables:
                    self._delete_counted(
                        deleted_rows,
                        "delegation_attempts",
                        f"request_id IN {self._marks(request_ids)}",
                        request_ids,
                    )
                self._delete_counted(
                    deleted_rows, "delegation_requests", root_where, roots
                )
            for table in (
                "recovery_journal",
                "snapshot_operations",
                "checkpoint_state_snapshots",
                "session_checkpoints",
                "session_branch_selection",
                "session_branches",
                "delegation_steering",
                "delegation_children",
                "delegation_sessions",
                "messages",
                "shares",
            ):
                self._delete_counted(deleted_rows, table, root_where, roots)
        if ledger_keys:
            # H-57's per-call records go with the agent calls they sit beside:
            # left behind, the Usage page listed a nameless deleted session
            # carrying only its side calls. A purpose row is keyed by the
            # frame that ran the turn; a side call by its resolved root.
            for table in (
                "action_groups",
                "kernel_generations",
                "llm_usage_calls",
                "llm_turn_purposes",
            ):
                self._delete_counted(
                    deleted_rows,
                    table,
                    f"root_frame_id IN {self._marks(ledger_keys)}",
                    ledger_keys,
                )

        if version_ids or frames or cell_ids:
            lineage_clauses: list[str] = []
            lineage_params: tuple[Any, ...] = ()
            if version_ids:
                lineage_clauses.extend(
                    (
                        f"input_version_id IN {self._marks(version_ids)}",
                        f"output_version_id IN {self._marks(version_ids)}",
                    )
                )
                lineage_params += version_ids + version_ids
            if frames:
                lineage_clauses.append(f"frame_id IN {self._marks(frames)}")
                lineage_params += frames
            if cell_ids:
                lineage_clauses.append(f"producing_cell_id IN {self._marks(cell_ids)}")
                lineage_params += cell_ids
            self._delete_counted(
                deleted_rows,
                "lineage_edges",
                " OR ".join(lineage_clauses),
                lineage_params,
            )
        if artifacts:
            # A file's description and use (artifact_notes) and the script
            # rebuilt from the session's cells (artifact_reproduction) are
            # settings keyed by its artifact or version id.
            setting_keys = (
                *(f"artifact_role:{artifact_id}" for artifact_id in artifacts),
                *(
                    f"{prefix}{version_id}"
                    for version_id in version_ids
                    for prefix in ("artifact_note:", "artifact_repro:")
                ),
            )
            for start in range(0, len(setting_keys), 300):
                chunk = setting_keys[start : start + 300]
                self._delete_counted(
                    deleted_rows, "settings", f"key IN {self._marks(chunk)}", chunk
                )
            artifact_where = f"artifact_id IN {self._marks(artifacts)}"
            self._delete_counted(
                deleted_rows,
                "artifact_capture_observations",
                artifact_where,
                artifacts,
            )
            self._delete_counted(
                deleted_rows, "artifact_versions", artifact_where, artifacts
            )

        if roots or artifacts:
            clauses: list[str] = []
            params: tuple[Any, ...] = ()
            if roots:
                clauses.append(f"root_frame_id IN {self._marks(roots)}")
                params += roots
            if artifacts:
                clauses.append(f"artifact_id IN {self._marks(artifacts)}")
                params += artifacts
            self._delete_counted(
                deleted_rows, "annotations", " OR ".join(clauses), params
            )
        if roots or frames:
            # The admission ledger goes with the pins it correlates. It was
            # left behind entirely: `delete_session` removed the frames and the
            # annotations and kept every row naming their root, annotation,
            # request and job ids -- the correlation record outliving
            # everything it correlates.
            #
            # Scoped to the canonical roots *and* every member frame. The
            # routes now refuse to admit against a child frame, so a
            # correctly-written row always names a root; this also sweeps the
            # ones written before that guard existed, which name a child and
            # would otherwise survive a cascade that only ever looked at roots.
            # Never artifact-scoped: an admission belongs to the session that
            # admitted it.
            admission_clauses: list[str] = []
            admission_params: tuple[Any, ...] = ()
            if roots:
                admission_clauses.append(f"root_frame_id IN {self._marks(roots)}")
                admission_params += roots
            if frames:
                admission_clauses.append(f"root_frame_id IN {self._marks(frames)}")
                admission_params += frames
            self._delete_counted(
                deleted_rows,
                "annotation_admissions",
                " OR ".join(admission_clauses),
                admission_params,
            )
        if artifacts:
            self._delete_counted(
                deleted_rows,
                "artifacts",
                f"artifact_id IN {self._marks(artifacts)}",
                artifacts,
            )
        if env_snapshot_ids:
            self._delete_counted(
                deleted_rows,
                "env_snapshots",
                f"snapshot_id IN {self._marks(env_snapshot_ids)} AND NOT EXISTS "
                "(SELECT 1 FROM artifact_versions WHERE "
                "artifact_versions.env_snapshot_id=env_snapshots.snapshot_id) "
                "AND NOT EXISTS (SELECT 1 FROM artifact_capture_observations WHERE "
                "artifact_capture_observations.env_snapshot_id="
                "env_snapshots.snapshot_id)",
                env_snapshot_ids,
            )

        if frames or roots:
            if roots and frames:
                execution_where = (
                    f"root_frame_id IN {self._marks(roots)} OR "
                    f"frame_id IN {self._marks(frames)}"
                )
                execution_params = roots + frames
            elif roots:
                execution_where = f"root_frame_id IN {self._marks(roots)}"
                execution_params = roots
            else:
                execution_where = f"frame_id IN {self._marks(frames)}"
                execution_params = frames
            self._delete_counted(
                deleted_rows,
                "execution_log",
                execution_where,
                execution_params,
            )
        if roots:
            self._delete_counted(
                deleted_rows,
                "background_exec_receipts",
                f"root_frame_id IN {self._marks(roots)}",
                roots,
            )
            # Submission receipts live exactly as long as their session: the
            # route keys them on the canonical root and refuses a sub-frame,
            # so the roots are the whole scope.
            self._delete_counted(
                deleted_rows,
                "message_admissions",
                f"root_frame_id IN {self._marks(roots)}",
                roots,
            )
            # Manual Cell receipts are keyed the same way, so the same scope.
            self._delete_counted(
                deleted_rows,
                "repl_admissions",
                f"root_frame_id IN {self._marks(roots)}",
                roots,
            )
        if frames:
            frame_where = f"frame_id IN {self._marks(frames)}"
            for table in (
                "host_call_log",
                "frame_steps",
                "plans",
                "background_exec_receipts",
                "session_seen_marks",
            ):
                self._delete_counted(deleted_rows, table, frame_where, frames)
            self._delete_counted(
                deleted_rows,
                "compaction_archives",
                frame_where,
                frames,
            )

        if roots or frames:
            clauses = []
            params = ()
            if roots:
                clauses.append(f"root_frame_id IN {self._marks(roots)}")
                params += roots
            if frames:
                clauses.append(f"frame_id IN {self._marks(frames)}")
                params += frames
            # Guardian's shadow verdict on a request is keyed by its decision.
            for row in self._connection.execute(
                "SELECT decision_id FROM permission_requests WHERE "
                + " OR ".join(clauses),
                params,
            ).fetchall():
                self._delete_counted(
                    deleted_rows,
                    "settings",
                    "key=?",
                    (f"guardian-shadow:{row['decision_id']}",),
                )
            self._delete_counted(
                deleted_rows,
                "permission_requests",
                " OR ".join(clauses),
                params,
            )
            scope_ids = self._unique((*roots, *frames))
            self._delete_counted(
                deleted_rows,
                "permission_rules",
                f"scope='conversation' AND scope_id IN {self._marks(scope_ids)}",
                scope_ids,
            )
        if roots:
            for table in ("capability_states", "capability_events"):
                self._delete_counted(
                    deleted_rows,
                    table,
                    f"scope='session' AND scope_id IN {self._marks(roots)}",
                    roots,
                )
            self._delete_counted(
                deleted_rows,
                "capability_manifests",
                f"session_id IN {self._marks(roots)}",
                roots,
            )
            # Team-mode ownership rows (M1-6): deleting the session must not
            # leave an orphan claim that a future frame id collision could
            # inherit.
            self._delete_counted(
                deleted_rows,
                "session_owners",
                f"session_id IN {self._marks(roots)}",
                roots,
            )
            self._drop_proposal_evidence_locked(roots, deleted_rows)
            self._drop_pins_locked(roots)
            # Every per-session settings key; tests/test_r1_mem_deletion_
            # inventory.py holds the decision for each key a writer builds.
            for root in roots:
                for key in (
                    f"review:auto:{root}",
                    f"review:model:{root}",
                    f"review:followup:{root}",  # gateway review-settings, G-103
                    f"review-gate:{root}",  # completion_gate.REVIEW_GATE_SETTING
                    f"delegation:{root}",
                    f"memory:session:{root}",  # memory_prefs, H-59 switch
                    f"subagent_model:{root}",  # model_options, session choice
                    f"continuation:{root}",  # continuation, what it came from
                    f"session:import-quarantine:{root}",
                    revert_recovery_setting_key(root),
                    MEMORY_TRAIL_KEY.format(root_frame_id=root),
                ):
                    self._delete_counted(deleted_rows, "settings", "key=?", (key,))
        for frame_id in frames:
            escaped_frame_id = (
                frame_id.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            )
            self._delete_counted(
                deleted_rows,
                "settings",
                "key LIKE ? ESCAPE '\\'",
                (f"fb:{escaped_frame_id}:%",),
            )

        if project_id is not None:
            self._delete_counted(
                deleted_rows,
                "auto_mode_selections",
                "scope_kind='project' AND scope_id=?",
                (project_id,),
            )
            for table in (
                "compaction_archives",
                "permission_requests",
                "plans",
                "execution_log",
            ):
                self._delete_counted(deleted_rows, table, "project_id=?", (project_id,))
            self._delete_counted(
                deleted_rows,
                "capability_manifests",
                "project_id=?",
                (project_id,),
            )
        if frames:
            self._delete_counted(
                deleted_rows,
                "frames",
                f"frame_id IN {self._marks(frames)}",
                frames,
            )

        stale_paths = tuple(
            path
            for path in path_candidates
            if self._connection.execute(
                "SELECT 1 FROM artifact_versions WHERE path=? OR snapshot_path=? "
                "LIMIT 1",
                (path, path),
            ).fetchone()
            is None
        )
        retained_tree_ids = self._unique(
            row["workspace_tree_id"]
            for row in self._connection.execute(
                "SELECT DISTINCT workspace_tree_id FROM session_checkpoints "
                "WHERE workspace_tree_id IS NOT NULL"
            ).fetchall()
        )
        retained_paths = self._unique(
            path
            for row in self._connection.execute(
                "SELECT path,snapshot_path FROM artifact_versions"
            ).fetchall()
            for path in (row["path"], row["snapshot_path"])
            if path
        )
        return {
            "root_frame_ids": list(roots),
            "frame_ids": list(frames),
            "artifact_ids": list(artifacts),
            "version_ids": list(version_ids),
            "stale_paths": list(stale_paths),
            "cas_tree_ids": list(tree_ids),
            "retained_cas_tree_ids": list(retained_tree_ids),
            "retained_paths": list(retained_paths),
            "deleted_rows": deleted_rows,
        }

    def _artifact_ids_locked(
        self, where: str, params: tuple[Any, ...]
    ) -> tuple[str, ...]:
        return self._unique(
            row["artifact_id"]
            for row in self._connection.execute(
                f"SELECT artifact_id FROM artifacts WHERE {where}", params
            ).fetchall()
        )

    def _frame_ids_for_roots_locked(self, roots: tuple[str, ...]) -> tuple[str, ...]:
        if not roots:
            return ()
        return self._unique(
            row["frame_id"]
            for row in self._connection.execute(
                f"SELECT frame_id FROM frames WHERE frame_id IN {self._marks(roots)} "
                f"OR root_frame_id IN {self._marks(roots)}",
                roots + roots,
            ).fetchall()
        )

    def _drop_proposal_evidence_locked(
        self, roots: tuple[str, ...], deleted_rows: dict[str, int]
    ) -> None:
        """Take deleted sessions out of the memory review queue (H-40/H-42).

        A ``pending`` or ``held`` memory is a sentence the capture or a
        completion drew from a session, waiting for a person's decision, with
        the sessions behind it in ``evidence``. One that only a deleted session
        proposed goes with it; one that others proposed too loses that session
        (so it no longer corroborates a held profile claim). What a person kept
        or turned down stays, without the deleted session in its evidence.
        """

        gone = set(roots)
        changed: dict[str, tuple[bool, list[str]]] = {}
        for root in roots:
            rows = self._connection.execute(
                "SELECT memory_id,status,evidence FROM memories "
                "WHERE instr(evidence, ?) > 0",
                (json.dumps(root),),
            ).fetchall()
            for row in rows:
                try:
                    sessions = json.loads(row["evidence"])
                except (TypeError, ValueError):
                    continue
                if isinstance(sessions, list):
                    changed[str(row["memory_id"])] = (
                        str(row["status"]) in ("pending", "held"),
                        [str(item) for item in sessions if str(item) not in gone],
                    )
        for memory_id, (proposal, left) in changed.items():
            if left or not proposal:
                self._connection.execute(
                    "UPDATE memories SET evidence=? WHERE memory_id=?",
                    (json.dumps(left), memory_id),
                )
            else:
                self._delete_counted(
                    deleted_rows, "memories", "memory_id=?", (memory_id,)
                )

    def _drop_pins_locked(self, roots: tuple[str, ...]) -> None:
        """Take deleted sessions out of every person's pinned list (G-37).

        The sidebar hides a pin it cannot resolve, but the id kept one of the
        person's ``MAX_PINS`` places and named the session after it was gone.
        """

        for root in roots:
            rows = self._connection.execute(
                "SELECT key,value FROM settings WHERE (key='session_pins' "
                "OR key LIKE 'session\\_pins:user:%' ESCAPE '\\') "
                "AND instr(value, ?) > 0",
                (json.dumps(root),),
            ).fetchall()
            for row in rows:
                try:
                    pins = json.loads(row["value"])
                except (TypeError, ValueError):
                    continue
                if isinstance(pins, list):
                    self._connection.execute(
                        "UPDATE settings SET value=? WHERE key=?",
                        (json.dumps([p for p in pins if p != root]), row["key"]),
                    )

    def _delete_counted(
        self,
        totals: dict[str, int],
        table: str,
        where: str,
        params: tuple[Any, ...],
    ) -> None:
        cursor = self._connection.execute(f"DELETE FROM {table} WHERE {where}", params)
        totals[table] = totals.get(table, 0) + max(0, int(cursor.rowcount))

    @staticmethod
    def _marks(values: tuple[Any, ...]) -> str:
        if not values:
            raise ValueError("SQL value list must not be empty")
        return "(" + ",".join("?" for _ in values) + ")"

    @staticmethod
    def _unique(values: Iterable[Any]) -> tuple[str, ...]:
        return tuple(dict.fromkeys(str(value) for value in values if value))

    @staticmethod
    def _required(name: str, value: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
        return value.strip()

    @staticmethod
    def _empty_result(*, root_frame_id: str) -> dict[str, Any]:
        return {
            "deleted": False,
            "root_frame_ids": [root_frame_id],
            "frame_ids": [],
            "artifact_ids": [],
            "version_ids": [],
            "stale_paths": [],
            "cas_tree_ids": [],
            "retained_cas_tree_ids": [],
            "retained_paths": [],
            "deleted_rows": {},
        }


__all__ = ["SessionDeletionRepository"]
