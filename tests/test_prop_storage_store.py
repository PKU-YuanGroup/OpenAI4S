"""Property tests for the Store's repositories, each generalising fixed bugs.

Every property builds a real SQLite Store in a fresh temporary directory
inside its own body (function-scoped fixtures do not reset between
Hypothesis examples) and talks to it through the same facade the daemon
uses.

| bug class | property | fixes |
|---|---|---|
| deleting a session left rows that named it, or took rows it did not own | `test_deleting_one_session_removes_its_rows_and_nothing_else` | 3c4f52311, 8961e0dc0, c402c8f31, 45baeea3c, 16ab78771, aa9fd481b, c061c6ca3, 17b6c3eef |
| same-millisecond rows came back in insertion order, and keyset pages skipped or repeated one | `test_children_and_session_pages_follow_one_total_order` | 76de0f496 |
| the session list read a field from somewhere other than the frame it lists | `test_a_session_list_row_agrees_with_the_frame_it_lists` | c8410f38e |
| the notebook list, cell detail and kernel monitor disagreed about one cell | `test_every_reader_of_a_cell_tells_the_same_story` | 10b9ef50e, 4d4f8992e |
| the list's newest-message read named a different message than the listing's last | `test_the_newest_message_head_is_the_newest_message` | 1c8229579 |
| a project card counted sessions its list hides | `test_a_project_card_counts_the_sessions_its_list_shows` | 9695039a4 |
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
    "rl",
    "admission",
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
    elif writer == "rl":
        # An RL episode of this frame, with a run admitted, claimed and
        # stepped: requests, results and step receipts carry no episode id.
        from openai4s.rl.models import Episode
        from openai4s.rl.requests import normalize_request, request_fingerprint

        episode = Episode(f"ep-{uuid.uuid4().hex[:10]}", "analyze", frame, now)
        store.rl.ensure_episode(episode)
        request = normalize_request(
            episode, [{"role": "user", "content": "go"}], max_turns=2
        )
        request_id = f"req-{uuid.uuid4().hex[:10]}"
        store.rl.runs.admit(request_id, request)
        store.rl.runs.claim(request_id, request_fingerprint(request), "owner-1")
        store.rl.runs.claim_step(request_id, "owner-1", "step-0", 0, "fp-0")
        return [episode.episode_id, request_id]
    elif writer == "admission":
        # A follow-up's admission of a pin; written against a child frame
        # only by rows older than the routes' guard, and swept all the same.
        pin = store.add_annotation(
            root_frame_id=root,
            artifact_id=f"fig-{uuid.uuid4().hex[:10]}",
            artifact_name="fig.png",
            rel_x=0.5,
            rel_y=0.5,
            body="look here",
        )
        reservation = f"resv-{uuid.uuid4().hex[:24]}"
        store.reserve_with_admission(
            reservation_id=reservation,
            root_frame_id=frame,
            annotation_ids=[pin["annotation_id"]],
        )
        return [reservation]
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

    Generalises: 3c4f52311, 8961e0dc0, c402c8f31, 45baeea3c, 16ab78771,
    aa9fd481b, c061c6ca3, 17b6c3eef.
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


# ---------------------------------------------------------------------------
# ordering under timestamp ties
# ---------------------------------------------------------------------------


def _tick_clock(store: Store, stamps: list[int]) -> None:
    """Make the frames repository read its clock from ``stamps`` in turn."""

    queue = list(stamps)
    last = [stamps[-1] if stamps else 0]

    def clock() -> int:
        if queue:
            last[0] = queue.pop(0)
        return last[0]

    store._frames._clock_ms = clock


@given(
    stamps=st.lists(st.integers(0, 3), min_size=1, max_size=8),
    page=st.integers(1, 4),
)
def test_children_and_session_pages_follow_one_total_order(stamps, page):
    """Same-millisecond siblings and sessions come back in one total order,
    (created_at, frame_id), whatever order they were inserted in; paging the
    session list by its keyset cursor visits every root exactly once.

    Generalises: 76de0f496.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = _fresh_store(tmp)
        _tick_clock(store, [0])
        parent = store.new_frame(project_id=PROJECT)
        _tick_clock(store, stamps)
        children = [
            store.new_frame(project_id=PROJECT, parent_id=parent, kind="delegate")
            for _ in stamps
        ]
        _tick_clock(store, stamps)
        roots = [store.new_frame(project_id=PROJECT) for _ in stamps]

        created = {
            fid: (store.get_frame(fid) or {})["created_at"]
            for fid in [parent, *children, *roots]
        }
        detail = store.frame_detail(parent)
        assert detail is not None
        listed = [child["frame_id"] for child in detail["children"]]
        assert listed == sorted(children, key=lambda fid: (created[fid], fid))

        walked: list[str] = []
        cursor = None
        while True:
            rows = store.browse_frames(project_id=PROJECT, limit=page, before=cursor)
            if not rows:
                break
            walked.extend(row["frame_id"] for row in rows)
            cursor = (rows[-1]["created_at"], rows[-1]["frame_id"])
        expected = sorted(
            [parent, *roots], key=lambda fid: (created[fid], fid), reverse=True
        )
        assert walked == expected
        store.close()


# ---------------------------------------------------------------------------
# two readers of one row agree
# ---------------------------------------------------------------------------

#: The fields a session-list row is read for (the sidebar groups by folder,
#: titles by name/summary, badges by status and model).
_LIST_FIELDS = (
    "frame_id",
    "parent_id",
    "root_frame_id",
    "project_id",
    "folder_id",
    "kind",
    "name",
    "task_summary",
    "model",
    "model_profile_id",
    "status",
    "depth",
    "created_at",
    "updated_at",
)

_maybe_text = st.one_of(st.none(), st.text(max_size=6))


@given(
    frames=st.lists(
        st.fixed_dictionaries(
            {
                "name": _maybe_text,
                "summary": _maybe_text,
                "status": st.sampled_from(["processing", "done", "failed"]),
                "folder": st.one_of(st.none(), st.integers(0, 1)),
                "model": _maybe_text,
            }
        ),
        min_size=1,
        max_size=5,
    )
)
def test_a_session_list_row_agrees_with_the_frame_it_lists(frames):
    """Every field a session-list row is read for equals the frame's own row
    and the detail read of it.

    Generalises: c8410f38e.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = _fresh_store(tmp)
        folders = [
            store.create_folder(project_id=PROJECT, name=f"folder {i}")["folder_id"]
            for i in range(2)
        ]
        for shape in frames:
            fid = store.new_frame(
                project_id=PROJECT, name=shape["name"], model=shape["model"]
            )
            store.update_frame(
                fid, task_summary=shape["summary"], status=shape["status"]
            )
            if shape["folder"] is not None:
                store.set_frame_folder(fid, folders[shape["folder"]])
        for row in store.browse_frames(project_id=PROJECT, limit=50):
            own = store.get_frame(row["frame_id"])
            detail = store.frame_detail(row["frame_id"])
            assert own is not None and detail is not None
            for field in _LIST_FIELDS:
                assert row.get(field) == own.get(field), field
                assert detail["frame"].get(field) == own.get(field), field
        store.close()


_cell_st = st.fixed_dictionaries(
    {
        "interrupted": st.booleans(),
        "error": st.one_of(st.none(), st.just("Boom")),
        "pin": st.booleans(),
        "visibility": st.sampled_from(["scientific", "scratch", "recovery"]),
        # Where the kernel generation was recorded: the log row (an agent
        # Cell), the attempt row (a Web Cell), both, or neither.
        "generation": st.sampled_from(["log", "attempt", "both", "none"]),
        "gen": st.integers(0, 1),
    }
)


@given(cells=st.lists(_cell_st, min_size=1, max_size=6))
def test_every_reader_of_a_cell_tells_the_same_story(cells):
    """The notebook list, the cell detail and the kernel monitor's summary
    read one Cell the same way: interrupted, status, pin and the kernel
    generation (the attempt's, else the log row's).

    Generalises: 10b9ef50e, 4d4f8992e.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = _fresh_store(tmp)
        root = store.new_frame(project_id=PROJECT)
        generations = ["gen-a", "gen-b"]
        expected_gen = {}
        for index, shape in enumerate(cells):
            gen = generations[shape["gen"]]
            on_log = shape["generation"] in ("log", "both")
            on_attempt = shape["generation"] in ("attempt", "both")
            logged = ("old-" + gen if on_attempt else gen) if on_log else None
            cell_id = store.log_cell(
                frame_id=root,
                root_frame_id=root,
                project_id=PROJECT,
                code=f"x = {index}",
                result={
                    "stdout": "",
                    "interrupted": shape["interrupted"],
                    "error": shape["error"],
                },
                pin=shape["pin"],
                visibility=shape["visibility"],
                generation_id=logged,
            )
            if on_attempt:
                with store._lock:
                    store._conn.execute(
                        "INSERT INTO execution_attempts(attempt_id,group_id,"
                        "producing_cell_id,attempt_ordinal,generation_id,"
                        "allocated_at) VALUES(?,?,?,?,?,?)",
                        (f"xa-{index}", f"g-{index}", cell_id, 0, gen, 1),
                    )
                    store._conn.commit()
            expected_gen[cell_id] = gen if (on_log or on_attempt) else None

        listed = store.list_cells(root)
        assert {cell["producing_cell_id"] for cell in listed} == set(expected_gen)
        for cell in listed:
            detail = store.cell_detail(cell["producing_cell_id"])
            assert detail is not None
            for field, value in cell.items():
                if field in ("started_at", "finished_at"):
                    continue
                other = detail.get(field)
                if field == "interrupted":
                    value, other = bool(value), bool(other)
                assert value == other, field
            assert cell["generation_id"] == expected_gen[cell["producing_cell_id"]]
            assert (cell["status"] == "interrupted") == cell["interrupted"]
        for gen in generations:
            summary = store.kernel_cell_summary(root, gen)
            assert summary["cells_run"] == sum(
                1
                for cell in listed
                if cell["generation_id"] == gen and cell["visibility"] == "scientific"
            )
        store.close()


@given(
    messages=st.lists(
        st.tuples(
            st.sampled_from(["user", "assistant", "tool"]),
            st.booleans(),  # on a second branch
            st.one_of(
                st.none(),
                st.dictionaries(st.sampled_from(["interrupted", "k"]), st.integers()),
            ),
        ),
        max_size=6,
    ),
    page=st.integers(1, 3),
)
def test_the_newest_message_head_is_the_newest_message(messages, page):
    """The session list's one-row read of a session's newest message names the
    message the full listing ends with, on any branch; walking the listing
    newest-first by its keyset cursor visits every message once.

    Generalises: 1c8229579.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = _fresh_store(tmp)
        root = store.new_frame(project_id=PROJECT)
        for role, other_branch, metadata in messages:
            store.add_message(
                root_frame_id=root,
                branch_id=f"{root}-b" if other_branch else None,
                role=role,
                content="text",
                metadata=metadata,
            )
        head = store.newest_message_head(root)
        newest = store._frames.list_messages(root, limit=1, newest_first=True)
        if not messages:
            assert head is None and newest == []
        else:
            assert head == {
                "role": newest[0]["role"],
                "metadata": newest[0]["metadata"],
            }
        walked: list[int] = []
        before = None
        while True:
            rows = store._frames.list_messages(
                root, limit=page, newest_first=True, before_seq=before
            )
            if not rows:
                break
            walked.extend(row["seq"] for row in rows)
            before = rows[-1]["seq"]
        assert walked == list(range(len(messages) - 1, -1, -1))
        store.close()


@given(
    sessions=st.lists(
        st.fixed_dictionaries(
            {
                "name": st.one_of(st.none(), st.sampled_from(["", " ", "Run"])),
                "summary": st.one_of(st.none(), st.sampled_from(["", "sum"])),
                "message": st.booleans(),
                "cell": st.booleans(),
                "artifact": st.booleans(),
            }
        ),
        max_size=5,
    )
)
def test_a_project_card_counts_the_sessions_its_list_shows(sessions):
    """A project's conversation_count is the number of its sessions the
    session list shows (a session the list hides as unused is not counted).

    Generalises: 9695039a4.
    """

    from openai4s.server.gateway import _frame_json, _session_is_unused

    with tempfile.TemporaryDirectory() as tmp:
        store = _fresh_store(tmp)
        for shape in sessions:
            root = store.new_frame(project_id=PROJECT, name=shape["name"])
            if shape["summary"] is not None:
                store.update_frame(root, task_summary=shape["summary"])
            if shape["message"]:
                store.add_message(root_frame_id=root, role="user", content="hi")
            if shape["cell"]:
                store.log_cell(
                    frame_id=root,
                    root_frame_id=root,
                    project_id=PROJECT,
                    code="x = 1",
                    result={"stdout": ""},
                )
            if shape["artifact"]:
                _write(store, tmp, "artifact", root, root)
        shown = [
            row
            for row in store.browse_frames(project_id=PROJECT, limit=50)
            if not _session_is_unused(store, _frame_json(row, store))
        ]
        (card,) = [p for p in store.list_projects() if p["project_id"] == PROJECT]
        assert card["conversation_count"] == len(shown)
        store.close()
