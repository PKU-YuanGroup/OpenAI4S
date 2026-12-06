"""Property tests for the Store's repositories, each generalising fixed bugs.

Every property builds a real SQLite Store in a fresh temporary directory
inside its own body (function-scoped fixtures do not reset between
Hypothesis examples) and talks to it through the same facade the daemon
uses.

| bug class | property | fixes |
|---|---|---|
| deleting a session left rows that named it, or took rows it did not own | `test_deleting_one_session_removes_its_rows_and_nothing_else` | 3c4f52311, 8961e0dc0, c402c8f31, 45baeea3c |
"""

from __future__ import annotations

import json
import tempfile
import time
import uuid
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

from hypothesis import given
from hypothesis import strategies as st

from openai4s.llm.usage import UsageMetrics, usage_evidence
from openai4s.server import artifact_notes, guardian_shadow, model_options
from openai4s.server.completion_gate import REVIEW_GATE_SETTING
from openai4s.storage.governance import record_session_llm_usage
from openai4s.store import Store

PROJECT = "science"


def _fresh_store(tmp: str) -> Store:
    store = Store(Path(tmp) / "openai4s.db")
    store.create_project(project_id=PROJECT, name="Science")
    return store


# ---------------------------------------------------------------------------
# session deletion
# ---------------------------------------------------------------------------

#: Rows that may still name a deleted session, each with the decision in
#: tests/test_r1_mem_deletion_inventory.py: quota accounting is kept.
_KEPT_TABLES = {"usage_ledger"}

_WRITERS = (
    "message",
    "step",
    "cell",
    "artifact",
    "plan",
    "permission",
    "host_call",
    "feedback",
    "action_group",
    "llm_usage",
    "seen",
    "settings",
)


def _usage(inp: int, out: int) -> UsageMetrics:
    counters = {"input_tokens": inp, "output_tokens": out}
    return UsageMetrics(counters, usage_evidence(counters, counters))


def _write(store: Store, tmp: str, writer: str, root: str, frame: str) -> list[str]:
    """Run one writer for ``frame`` (in session ``root``); return new ids."""

    now = int(time.time() * 1000)
    if writer == "message":
        store.add_message(
            root_frame_id=root,
            frame_id=None if frame == root else frame,
            role="user",
            content=f"note from {frame}",
        )
    elif writer == "step":
        store.add_step(
            step_id=f"step-{uuid.uuid4().hex[:10]}", frame_id=frame, kind="tool"
        )
    elif writer == "cell":
        store.log_cell(
            frame_id=frame,
            root_frame_id=root,
            project_id=PROJECT,
            code="x = 1",
            result={"stdout": "", "stderr": "", "error": None},
        )
    elif writer == "artifact":
        path = Path(tmp) / f"{uuid.uuid4().hex[:10]}.csv"
        path.write_text("a,b\n", "utf-8")
        saved = store.save_artifact(
            path=str(path),
            filename=path.name,
            content_type="text/csv",
            size_bytes=4,
            checksum="c",
            frame_id=frame,
            root_frame_id=root,
            project_id=PROJECT,
        )
        artifact = store.get_artifact(saved["artifact_id"])
        assert artifact is not None
        version = artifact["latest_version_id"]
        store.add_annotation(
            root_frame_id=root,
            artifact_id=artifact["artifact_id"],
            artifact_name=path.name,
            rel_x=0.1,
            rel_y=0.2,
            body="check this",
            version_id=version,
        )
        artifact_notes.write_note(store, version, description="counts")
        artifact_notes.mark_deliverables(store, [artifact["artifact_id"]])
        return [artifact["artifact_id"], version]
    elif writer == "plan":
        store.create_plan(
            frame_id=frame,
            project_id=PROJECT,
            title="plan",
            rationale="why",
            confidence="high",
            steps=[{"title": "load"}],
        )
    elif writer == "permission":
        decision = f"decision-{uuid.uuid4().hex[:12]}"
        request = store.create_permission_request(
            decision_id=decision,
            tool="bash",
            root_frame_id=root,
            frame_id=frame,
            project_id=PROJECT,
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
        return [decision]
    elif writer == "host_call":
        store.log_host_call(method="query", args=["x"], ok=True, frame_id=frame)
    elif writer == "feedback":
        store.set_feedback(frame, f"cell-{uuid.uuid4().hex[:6]}", "up")
    elif writer == "action_group":
        store.append_action_group(
            root_frame_id=frame,
            turn_id=f"turn-{uuid.uuid4().hex[:10]}",
            kind="native_tools",
            model="model-a",
            provider="chatgpt",
            assistant_content="text",
            usage={"input_tokens": 10, "output_tokens": 1},
            created_at=now,
        )
    elif writer == "llm_usage":
        record_session_llm_usage(store, frame, _usage(10, 1), purpose="title")
    elif writer == "seen":
        store.session_seen.mark_seen(root, "user:u1")
    elif writer == "settings":
        model_options.patch_session(store, root, {"subagent_model": "model-b"})
        for name in ("review:auto", "review:followup", "delegation"):
            store.set_setting(f"{name}:{root}", "0")
        store.set_setting(REVIEW_GATE_SETTING + root, json.dumps({"ok": 1}))
    return []


def _snapshot(store: Store) -> dict[str, Counter]:
    """Every row of every table, as a multiset of value tuples."""

    rows: dict[str, Counter] = {}
    with store._lock:
        tables = [
            str(row[0])
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        ]
        for table in tables:
            cursor = store._conn.execute(f'SELECT * FROM "{table}"')
            rows[table] = Counter(tuple(row) for row in cursor.fetchall())
    return rows


def _names(row: tuple, ids: set[str]) -> bool:
    for value in row:
        if isinstance(value, bytes):
            value = value.decode("utf-8", "replace")
        if isinstance(value, str) and any(raw in value for raw in ids):
            return True
    return False


_session_shape = st.fixed_dictionaries(
    {
        # Each child hangs under the root or under the child before it.
        "children": st.lists(st.booleans(), max_size=2),
        "root_writers": st.sets(st.sampled_from(_WRITERS), max_size=5),
        "child_writers": st.sets(st.sampled_from(_WRITERS), max_size=4),
    }
)


@given(
    sessions=st.lists(_session_shape, min_size=2, max_size=3),
    memories=st.lists(
        st.tuples(
            st.sampled_from(["pending", "held", "confirmed"]),
            st.sets(st.integers(0, 2), min_size=1),
        ),
        max_size=4,
    ),
    victim=st.integers(0, 2),
)
def test_deleting_one_session_removes_its_rows_and_nothing_else(
    sessions, memories, victim
):
    """Deleting a session leaves no row naming it (bar the decided kept ones),
    takes a memory proposal only it made, and leaves every row that does not
    name it exactly as it was.

    Generalises: 3c4f52311, 8961e0dc0, c402c8f31, 45baeea3c.
    """

    victim %= len(sessions)
    with tempfile.TemporaryDirectory() as tmp:
        store = _fresh_store(tmp)
        owned: list[set[str]] = []
        roots: list[str] = []
        for shape in sessions:
            root = store.new_frame(project_id=PROJECT, status="done")
            ids = {root}
            frames = [root]
            for under_last in shape["children"]:
                parent = frames[-1] if under_last else root
                child = store.new_frame(
                    project_id=PROJECT, parent_id=parent, kind="delegate"
                )
                frames.append(child)
                ids.add(child)
            for writer in sorted(shape["root_writers"]):
                ids.update(_write(store, tmp, writer, root, root))
            for frame in frames[1:]:
                for writer in sorted(shape["child_writers"]):
                    ids.update(_write(store, tmp, writer, root, frame))
            owned.append(ids)
            roots.append(root)
        made = []
        for status, evidence in memories:
            backers = sorted({roots[i % len(roots)] for i in evidence})
            row = store.add_memory(
                content=f"fact {uuid.uuid4().hex[:8]}",
                project_id=PROJECT,
                source="auto",
                status=status,
                evidence=backers,
            )
            made.append((row["memory_id"], status, backers))

        gone = owned[victim]
        before = _snapshot(store)
        store.delete_frame(roots[victim])
        after = _snapshot(store)

        for table, rows in after.items():
            if table in _KEPT_TABLES:
                continue
            naming = [row for row in rows if _names(row, gone)]
            assert not naming, (table, naming[:2])
        for table, rows in before.items():
            untouched = Counter(
                {row: n for row, n in rows.items() if not _names(row, gone)}
            )
            missing = untouched - after.get(table, Counter())
            assert not missing, (table, list(missing)[:2])

        victim_root = roots[victim]
        with store._lock:
            stored = {
                str(row["memory_id"]): row
                for row in store._conn.execute(
                    "SELECT memory_id,status,evidence FROM memories"
                ).fetchall()
            }
        for memory_id, status, backers in made:
            left = [root for root in backers if root != victim_root]
            if status in ("pending", "held") and not left:
                assert memory_id not in stored
                continue
            assert memory_id in stored
            assert json.loads(stored[memory_id]["evidence"]) == left
        store.close()
