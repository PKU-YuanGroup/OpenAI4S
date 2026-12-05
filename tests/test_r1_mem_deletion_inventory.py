"""R1-MEM: the deletion inventory -- what names a session, and what happens to it.

Deleting a session removes its rows table by table
(``openai4s/storage/deletion.py``). A table or a settings key added later
without a line there outlives the session it names, and nothing notices
(H-59's ``memory:session:<root>`` switch, the sub-agent model choice and the
continuation record all did). This file is the inventory:

- ``TABLES`` gives every table in the schema a decision. A new table fails
  ``test_every_table_has_a_deletion_decision`` until someone writes one.
- ``SETTING_KEYS`` does the same for every place that writes a settings key
  built from a variable (an id, a name). Fixed keys are not session data.
- ``test_deleting_a_session_leaves_nothing_naming_it`` builds a session that
  touches as much as the store allows, deletes it, then reads every column of
  every table for the ids the session owned, both as an exact value and as a
  substring of text. Anything found must be on the commented ``KEPT`` list.
"""

from __future__ import annotations

import ast
import json
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

from openai4s import memory_prefs
from openai4s.config import Config
from openai4s.llm.usage import UsageMetrics, usage_evidence
from openai4s.server import (
    artifact_notes,
    continuation,
    guardian_shadow,
    model_options,
    session_pin_routes,
)
from openai4s.server.artifact_reproduction import KEY_PREFIX as REPRO_PREFIX
from openai4s.server.completion_gate import REVIEW_GATE_SETTING
from openai4s.storage.checkpoint_state import MEMORY_TRAIL_KEY
from openai4s.storage.governance import record_session_llm_usage
from openai4s.store import get_store

PACKAGE = Path(__file__).resolve().parents[1] / "openai4s"

# What happens to each table's rows that name a deleted session.
#   delete -- the rows go with the session (the reason is the key used).
#   keep   -- the rows stay on purpose; why.
#   none   -- the table never names a session.
TABLES = {
    "action_events": "delete: by the session's action groups",
    "action_groups": "delete: root_frame_id is the root or a sub-agent's frame",
    "agents": "none: specialist definitions",
    "allocations": "keep: compute workload lifecycle, released by its reconciler",
    "annotation_admissions": "delete: root_frame_id (root or member frame)",
    "annotations": "delete: root_frame_id, or an artifact of the session",
    "artifact_capture_observations": "delete: by the session's artifacts",
    "artifact_versions": "delete: by the session's artifacts",
    "artifacts": "delete: root_frame_id",
    "auth_sessions": "none: sign-in tokens",
    "auto_mode_budget_events": "delete: by the session's Auto Mode runs",
    "auto_mode_budget_reservations": "delete: by the session's Auto Mode runs",
    "auto_mode_budget_state": "delete: by the session's Auto Mode runs",
    "auto_mode_events": "delete: root_frame_id",
    "auto_mode_runs": "delete: root_frame_id",
    "auto_mode_selections": "delete: scope_kind='frame'",
    "background_exec_receipts": "delete: root_frame_id / frame_id",
    "capability_events": "delete: scope='session'",
    "capability_manifests": "delete: session_id",
    "capability_states": "delete: scope='session'",
    "checkpoint_state_snapshots": "delete: root_frame_id",
    "compaction_archives": "delete: frame_id",
    "completion_deliveries": "delete: root_frame_id",
    "completion_delivery_artifacts": "delete: by the session's deliveries",
    "compute_job_events": "keep: a remote job's history, found through its job",
    "compute_jobs": "keep: a remote job may still be running; its record is "
    "how it is reached and stopped",
    "connectors": "none: MCP connector definitions",
    "custom_skills": "none: a person's skills",
    "datapro_index_batches": "delete: root_frame_id / artifact_id",
    "datapro_index_entries": "delete: by the session's batches",
    "dataset_verification_receipts": "delete: cascades from artifact_versions",
    "delegation_attempts": "delete: by the session's delegation requests",
    "delegation_children": "delete: root_frame_id",
    "delegation_requests": "delete: root_frame_id",
    "delegation_sessions": "delete: root_frame_id",
    "delegation_steering": "delete: root_frame_id",
    "env_snapshots": "delete: when no surviving version or observation uses it",
    "execution_attempts": "delete: by the session's action groups",
    "execution_log": "delete: root_frame_id / frame_id",
    "folders": "none: project folders",
    "frame_steps": "delete: frame_id",
    "frames": "delete: the root and every frame under it",
    "host_call_log": "delete: frame_id",
    "invites": "none: project invitations",
    "kernel_generations": "delete: root_frame_id is the root or a sub-agent's frame",
    "leases": "keep: compute workload lifecycle, released by its reconciler",
    "lineage_edges": "delete: frame_id, cell or version",
    "llm_turn_purposes": "delete: root_frame_id is the root or a sub-agent's frame",
    "llm_usage_calls": "delete: root_frame_id is the root or a sub-agent's frame",
    "managed_endpoints": "none: endpoint definitions",
    "memories": "delete: a proposal only this session made; the session's id "
    "leaves every other row's evidence (the row itself is a person's decision)",
    "message_admissions": "delete: root_frame_id",
    "messages": "delete: root_frame_id",
    "model_capability_receipts": "none: model probes",
    "notes": "none: project notes",
    "permission_requests": "delete: root_frame_id / frame_id",
    "permission_review_assessments": "delete: root_frame_id",
    "permission_rules": "delete: scope='conversation'",
    "plans": "delete: frame_id",
    "project_members": "none: team membership",
    "projects": "none: projects",
    "quotas": "none: team quotas",
    "recovery_journal": "delete: root_frame_id",
    "repair_execution_groups": "delete: root_frame_id / action group",
    "repair_runs": "delete: root_frame_id",
    "repl_admissions": "delete: root_frame_id",
    "review_findings": "delete: root_frame_id",
    "review_runs": "delete: root_frame_id",
    "rl_budget_allocations": "none: RL budget, not session-keyed",
    "rl_budget_ledgers": "none: RL budget, not session-keyed",
    "rl_cost_records": "delete: by the session's RL episodes",
    "rl_dataset_snapshots": "delete: by the session's RL episodes",
    "rl_decisions": "delete: by the session's RL episodes",
    "rl_episodes": "delete: session_id, then child episodes",
    "rl_execution_events": "delete: by the session's RL episodes",
    "rl_observations": "delete: by the session's RL episodes",
    "rl_phase_bindings": "delete: by the session's RL episodes",
    "rl_resource_admissions": "none: RL capacity, not session-keyed",
    "rl_resource_allocations": "none: RL capacity, not session-keyed",
    "rl_reward_annotations": "delete: by the session's RL episodes",
    "rl_run_receipts": "delete: by the session's RL episodes",
    "rl_run_requests": "delete: by the episodes' run receipts",
    "rl_run_results": "delete: by the episodes' run receipts",
    "rl_segments": "delete: by the session's RL episodes",
    "rl_step_receipts": "delete: by the episodes' run receipts",
    "schema_migrations": "none: schema history",
    "session_branch_selection": "delete: root_frame_id",
    "session_branches": "delete: root_frame_id",
    "session_checkpoints": "delete: root_frame_id",
    "session_owners": "delete: session_id",
    "session_seen_marks": "delete: frame_id (a person's 'seen' mark of it)",
    "session_workloads": "keep: the durable stop intent of a cluster job; the "
    "reconciler removes it once the job is released",
    "settings": "delete / keep per key: see SETTING_KEYS",
    "shares": "delete: root_frame_id",
    "skill_blobs": "none: skill content",
    "skill_installation_events": "none: skill installs",
    "skill_installations": "none: skill installs (global/project scope)",
    "skill_version_files": "none: skill content",
    "skill_versions": "none: skill content",
    "snapshot_operations": "delete: root_frame_id",
    "sqlite_sequence": "none: SQLite's own counters",
    "team_audit_log": "keep: the audit record, which names what was deleted",
    "usage_ledger": "keep: quota accounting; deleting a session must not "
    "refund what it spent",
    "user_llm_keys": "none: a person's model keys",
    "users": "none: team accounts",
    "workloads": "keep: compute workload lifecycle, released by its reconciler",
}

# Every place a settings key is built from a variable: (file, key shape) ->
# decision. Shapes come from ``_key_shape``; f-strings keep their text and
# name their fields in braces.
SETTING_KEYS = {
    ("compute/credentials.py", "setting_key(name)"): "none: a named credential",
    ("credentials_inventory.py", "setting_key(cid)"): "none: a named credential",
    ("judgment/settings.py", "name"): "none: fixed judgment setting names",
    ("memory_prefs.py", "{SESSION_KEY}:{root_frame_id}"): "delete: the "
    "session's memory switch (H-59)",
    ("memory_prefs.py", "_key(AUTO_KEY, user_id)"): "none: per person",
    ("memory_prefs.py", "_key(CALLS_KEY, user_id)"): "none: per person",
    # R1-MEM-22: refused capture lines per day, counted like the calls.
    ("memory_prefs.py", "_key(REFUSED_KEY, user_id)"): "none: per person",
    ("network_prefs.py", "key"): "none: fixed network fields",
    ("onboarding_profile.py", "setting_key(user_id)"): "none: per person",
    ("search_settings.py", "setting"): "none: fixed search fields",
    ("security/secret_broker.py", "self._key(namespace, scope, name)"): "none: "
    "a stored secret",
    ("security/secret_migration.py", "key"): "none: fixed secret settings",
    ("server/artifact_notes.py", "_key(version_id)"): "delete: with the "
    "artifact version (its description and use)",
    ("server/artifact_notes.py", "ROLE_KEY_PREFIX + str(artifact_id)"): "delete: "
    "with the artifact",
    ("server/artifact_reproduction.py", "_cache_key(p.version_id)"): "delete: "
    "with the artifact version (a script made from the session's cells)",
    ("server/completion_gate.py", "REVIEW_GATE_SETTING + str(root_frame_id)"): (
        "delete: the session's review gate"
    ),
    ("server/continuation.py", "setting_key(new_root)"): "delete: with the "
    "new session; kept when the session it came from is deleted (KEPT)",
    ("server/gateway.py", "review:auto:{fid}"): "delete",
    ("server/gateway.py", "review:model:{fid}"): "delete",
    ("server/gateway.py", "delegation:{fid}"): "delete",
    ("server/gateway.py", "review:followup:{fid}"): "delete (G-103)",
    ("server/gateway.py", "key"): "none: fixed llm_* settings",
    ("server/guardian_shadow.py", "guardian-shadow:{decision_id}"): "delete: "
    "with the session's permission request",
    ("server/model_options.py", "_session_subagent_key(frame_id)"): "delete: the "
    "session's sub-agent model",
    ("server/model_options.py", "key"): "none: fixed default-model settings",
    ("server/model_profiles.py", "setting"): "none: fixed model settings",
    ("server/object_storage.py", "setting"): "none: fixed storage settings",
    ("server/project_history_autosave.py", "self._STATUS_PREFIX + project_id"): (
        "none: per project"
    ),
    ("server/session_branching.py", "key"): "delete: revert recovery state",
    ("server/session_package.py", "session_import_quarantine_key(new_root)"): (
        "delete: import quarantine"
    ),
    ("server/session_pin_routes.py", "pins_key(identity)"): "per person; the "
    "deleted session leaves every pin list",
    ("store.py", "key"): "none: secret-backed fixed settings",
    ("storage/checkpoint_state.py", "SQL"): "delete: restored review switches "
    "and memory:restore-trail:<root>",
    # Item 9: migration 52's report, one fixed key. A project's or a
    # conversation's rule is named there by its id, scope and decision alone.
    ("storage/permissions.py", "SQL"): "none: network_rules_v52, which keeps "
    "no project's or session's id and no text of their rules",
    ("storage/session_imports.py", "SQL"): "delete: import quarantine",
    ("storage/settings.py", "SQL"): "the generic writer, and fb:<frame>:<key> "
    "feedback (delete)",
}

# What may still name the deleted session after it is gone, and why. A hit
# is "table.column" or, for settings, "settings.<column>[<key>]" with the
# session's ids written as <root>, <child>, <kept>.
KEPT = {
    # Another session continued from the deleted one. Its record of where it
    # came from (and the summary it was started with) is that session's own.
    "settings.value[continuation:<kept>]",
    # Quota accounting: what the session spent stays spent.
    "usage_ledger.ref",
}

_WRITERS = {"set_setting", "_set_setting", "set_secret_setting"}


def _key_shape(node: ast.expr) -> str:
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            elif isinstance(value, ast.FormattedValue):
                parts.append("{" + ast.unparse(value.value) + "}")
        return "".join(parts)
    return ast.unparse(node)


def _fixed(node: ast.expr) -> bool:
    if isinstance(node, ast.Constant):
        return True
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
    return isinstance(node, (ast.Name, ast.Attribute)) and name.isupper()


def _setting_key_sites() -> set[tuple[str, str]]:
    sites = set()
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        where = path.relative_to(PACKAGE).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and node.args:
                func = node.func
                name = func.attr if isinstance(func, ast.Attribute) else ""
                name = name or getattr(func, "id", "")
                if name in _WRITERS and not _fixed(node.args[0]):
                    sites.add((where, _key_shape(node.args[0])))
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and "INTO settings" in node.value
            ):
                sites.add((where, "SQL"))
    return sites


def test_every_table_has_a_deletion_decision(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    with store._lock:
        tables = {
            str(row[0])
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
    missing = sorted(tables - set(TABLES))
    gone = sorted(set(TABLES) - tables)
    assert not missing, f"tables with no deletion decision in TABLES: {missing}"
    assert not gone, f"TABLES names tables the schema no longer has: {gone}"


def test_every_settings_key_built_from_a_variable_has_a_decision():
    sites = _setting_key_sites()
    missing = sorted(sites - set(SETTING_KEYS))
    gone = sorted(set(SETTING_KEYS) - sites)
    assert not missing, f"settings keys with no deletion decision: {missing}"
    assert not gone, f"SETTING_KEYS names writers that no longer exist: {gone}"


def _usage(inp, out):
    counters = {"input_tokens": inp, "output_tokens": out}
    return UsageMetrics(counters, usage_evidence(counters, counters))


def _session(store, tmp_path, now):
    """A root with a sub-agent that touches every writer the store offers."""

    root = store.new_frame(project_id="science", status="done")
    child = store.new_frame(project_id="science", parent_id=root, kind="delegate")

    store.add_message(root_frame_id=root, role="user", content="cohort B please")
    store.add_message(
        root_frame_id=root, frame_id=child, role="assistant", content="on it"
    )
    store.add_step(step_id=f"step-{root}", frame_id=root, kind="memory", title="m")
    store.add_step(step_id=f"step-{child}", frame_id=child, kind="tool", title="t")
    store.log_cell(
        frame_id=child,
        root_frame_id=root,
        project_id="science",
        code="x = 1",
        result={"stdout": "", "stderr": "", "error": None},
    )
    snapshot = tmp_path / f"{root}.csv"
    snapshot.write_text("a,b\n", "utf-8")
    saved = store.save_artifact(
        path=str(snapshot),
        filename="cohort.csv",
        content_type="text/csv",
        size_bytes=4,
        checksum="c",
        frame_id=child,
        root_frame_id=root,
        project_id="science",
    )
    artifact = store.get_artifact(saved["artifact_id"])
    version = artifact["latest_version_id"]
    store.add_annotation(
        root_frame_id=root,
        artifact_id=artifact["artifact_id"],
        artifact_name="cohort.csv",
        rel_x=0.1,
        rel_y=0.2,
        body="check this column",
        version_id=version,
    )
    artifact_notes.write_note(store, version, description="cohort B counts")
    artifact_notes.mark_deliverables(store, [artifact["artifact_id"]])
    store.set_setting(REPRO_PREFIX + version, json.dumps({"code": "x = 1"}))
    store.create_plan(
        frame_id=root,
        project_id="science",
        title="plan",
        rationale="why",
        confidence="high",
        steps=[{"title": "load"}],
    )
    decision = f"decision-{uuid.uuid4().hex[:12]}"
    request = store.create_permission_request(
        decision_id=decision,
        tool="bash",
        root_frame_id=root,
        frame_id=child,
        project_id="science",
        canonical_arguments={"cmd": "ls"},
    )
    guardian_shadow.maybe_record_shadow(
        store,
        request,
        {"tool": "bash"},
        config=SimpleNamespace(
            roadmap_features=SimpleNamespace(stage6_guardian_shadow=True)
        ),
    )
    store.log_host_call(method="query", args=["x"], ok=True, frame_id=child)
    store.set_feedback(child, "cell-1", "up")
    store.append_action_group(
        root_frame_id=child,
        turn_id=f"turn-{child}",
        kind="native_tools",
        model="model-a",
        provider="chatgpt",
        assistant_content="sub-agent text",
        usage={"input_tokens": 10, "output_tokens": 1},
        created_at=now,
    )
    record_session_llm_usage(store, root, _usage(40, 4), purpose="title")
    record_session_llm_usage(store, child, _usage(10, 1), purpose="screening")
    run = f"run-{uuid.uuid4().hex[:12]}"
    with store._lock:
        store._conn.execute(
            "INSERT INTO auto_mode_runs(run_id,idempotency_key,root_frame_id,"
            "branch_id,turn_id,execution_id,mode,selection_json,budgets_json,"
            "request_sha256,owner_instance_id,status,created_at,updated_at,"
            "finished_at) VALUES(?,?,?,?,?,?,'review_only','{}','{}','s','i',"
            "'verified',?,?,?)",
            (run, f"idem-{root}", root, root, "t", "e", now, now, now),
        )
        store._conn.execute(
            "INSERT INTO auto_mode_budget_state(run_id,root_run_id,revision,"
            "started_at) VALUES(?,?,1,?)",
            (run, run, now),
        )
        store._conn.execute(
            "INSERT INTO auto_mode_budget_events(event_id,run_id,root_run_id,type,"
            "payload_json,created_at) VALUES(?,?,?,'reserve','{}',?)",
            (f"budget-{root}", run, run, now),
        )
        store._conn.commit()
    store.session_seen.mark_seen(root)
    store.session_seen.mark_seen(root, "user:u1")

    # The per-session switches and records kept in settings.
    memory_prefs.set_session_memory(store, root, False)
    model_options.patch_session(store, root, {"subagent_model": "model-b"})
    for name in ("review:auto", "review:model", "delegation", "review:followup"):
        store.set_setting(f"{name}:{root}", "0")
    store.set_setting(REVIEW_GATE_SETTING + root, json.dumps({"status": "passed"}))
    store.set_setting(MEMORY_TRAIL_KEY.format(root_frame_id=root), "[]")
    return root, child, artifact["artifact_id"], version, decision, run


def _hits(store, ids):
    """Every (table, column, settings key) whose value names one of ``ids``."""

    found = []
    with store._lock:
        tables = [
            str(row[0])
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        for table in tables:
            cursor = store._conn.execute(f'SELECT * FROM "{table}"')
            columns = [item[0] for item in cursor.description]
            for row in cursor.fetchall():
                values = dict(zip(columns, row))
                for column, value in values.items():
                    if isinstance(value, bytes):
                        value = value.decode("utf-8", "replace")
                    if not isinstance(value, str):
                        continue
                    for label, raw in ids.items():
                        if value == raw or raw in value:
                            key = values.get("key") if table == "settings" else None
                            found.append((table, column, key, label))
    return found


def _label(hit, names):
    table, column, key, _label_of_id = hit
    if key is None:
        return f"{table}.{column}"
    for label, raw in names.items():
        key = key.replace(raw, f"<{label}>")
    return f"{table}.{column}[{key}]"


def test_deleting_a_session_leaves_nothing_naming_it(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(project_id="science", name="Science")
    now = int(time.time() * 1000)
    root, child, artifact, version, decision, run = _session(store, tmp_path, now)
    kept, kept_child, _artifact, _version, _decision, kept_run = _session(
        store, tmp_path, now
    )

    # Memory: a proposal only this session made, one another session also
    # made, and a kept memory both sessions gave evidence for.
    store.add_memory(
        content="cohort B is excluded",
        project_id="science",
        source="auto",
        status="pending",
        evidence=[root],
    )
    shared = store.add_memory(
        content="we use hg38",
        project_id="science",
        source="auto",
        status="held",
        evidence=[root, kept],
    )
    confirmed = store.add_memory(
        content="plates are 96-well",
        project_id="science",
        source="auto",
        status="confirmed",
        evidence=[root, kept],
    )
    # The other session continued from this one; a person pinned both.
    store.set_setting(
        continuation.setting_key(kept),
        json.dumps({"from_frame_id": root, "summary": "cohort B handoff"}),
    )
    store.set_setting(
        continuation.setting_key(root),
        json.dumps({"from_frame_id": "older", "summary": "earlier handoff"}),
    )
    store.set_setting(session_pin_routes.pins_key(None), json.dumps([root, kept]))
    store.set_setting(
        session_pin_routes.pins_key(SimpleNamespace(user_id="u1")),
        json.dumps([kept, root]),
    )
    # Quota accounting for the session, as team mode records it.
    with store._lock:
        store._conn.execute(
            "INSERT INTO usage_ledger(ts,user_id,project_id,kind,amount,ref) "
            "VALUES(?,?,?,?,?,?)",
            (now, "u1", "science", "llm_tokens", 44.0, root),
        )
        store._conn.commit()

    ids = {
        "root": root,
        "child": child,
        "artifact": artifact,
        "version": version,
        "decision": decision,
        "run": run,
    }
    names = {**ids, "kept": kept, "kept_child": kept_child, "kept_run": kept_run}
    before = {_label(hit, names) for hit in _hits(store, ids)}
    # The fixture reaches the settings keys this file says go with a session.
    for expected in (
        "settings.key[memory:session:<root>]",
        "settings.key[subagent_model:<root>]",
        "settings.key[continuation:<root>]",
        "settings.key[review:followup:<root>]",
        "settings.key[review-gate:<root>]",
        "settings.key[guardian-shadow:<decision>]",
        "settings.key[artifact_note:<version>]",
        "settings.key[artifact_role:<artifact>]",
        "settings.key[artifact_repro:<version>]",
        "session_seen_marks.frame_id",
        "auto_mode_budget_state.run_id",
    ):
        assert expected in before, expected

    store.delete_frame(root)

    left = sorted({_label(hit, names) for hit in _hits(store, ids)} - KEPT)
    assert left == [], f"rows still naming the deleted session: {left}"

    # The other session keeps everything it had.
    other = {"kept": kept, "kept_child": kept_child, "kept_run": kept_run}
    assert {
        "settings.key[memory:session:<kept>]",
        "settings.key[subagent_model:<kept>]",
        "settings.key[review:followup:<kept>]",
        "settings.key[continuation:<kept>]",
        "session_seen_marks.frame_id",
        "auto_mode_budget_state.run_id",
        "messages.root_frame_id",
    } <= {_label(hit, other) for hit in _hits(store, other)}
    memories = {row["memory_id"]: row for row in store.list_memories("science")}
    assert memories[confirmed["memory_id"]]["content"] == "plates are 96-well"
    with store._lock:
        evidence = store._conn.execute(
            "SELECT evidence FROM memories WHERE memory_id=?",
            (confirmed["memory_id"],),
        ).fetchone()[0]
    assert json.loads(evidence) == [kept]
    assert shared["memory_id"] in {
        row["memory_id"] for row in store.memories.review("science")["held"]
    }
    assert json.loads(store.get_setting(session_pin_routes.pins_key(None))) == [kept]
    assert json.loads(
        store.get_setting(session_pin_routes.pins_key(SimpleNamespace(user_id="u1")))
    ) == [kept]
