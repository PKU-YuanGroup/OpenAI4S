"""The checkpoints of a session take space in proportion to its Cells.

Every Cell makes a checkpoint, and a checkpoint has the whole state of the session: the
code of all the Cells before it, the versions of all files. Each one used to be stored
whole. A session of 400 Cells took 200 MB, and a Cell in it half a second longer than
the first ones. A checkpoint is now stored as the difference from an earlier one.

What is read is the same as before. When it cannot be read, that is an error and never
an empty state, which would open a branch without its permission rules.
"""

from __future__ import annotations

import contextlib
import json
import sqlite3
import threading
from pathlib import Path

import pytest

from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import public_exception
from openai4s.server.session_package import SessionPackageError
from openai4s.storage.checkpoint_deltas import (
    STATE_COLUMNS,
    CheckpointStates,
    CheckpointUnreadable,
)
from openai4s.storage.snapshots import CHECKPOINT_STATE, SessionSnapshotRepository
from openai4s.store import Store
from tests import test_cell_numbers
from tests.test_session_package import _canonical, _repack, _source, _unpack

PROJECT = test_cell_numbers.PROJECT
session = test_cell_numbers.session


class _Writer(test_cell_numbers._Kernel):
    """A worker whose Cells each write a file, as those of an analysis do."""

    def __init__(self, labels, folder):
        super().__init__(labels)
        self.folder = Path(folder)

    def execute(self, code, *args, cell_id=None, **options):
        if cell_id is not None:
            name = f"table_{len(self.labels):03d}.csv"
            (self.folder / name).write_text(f"value\n{len(self.labels)}\n")
        return super().execute(code, *args, cell_id=cell_id, **options)


def _size(store) -> int:
    """How many bytes the rows of the checkpoints hold."""

    columns = [
        row[1] for row in store._conn.execute("PRAGMA table_info(session_checkpoints)")
    ]
    total = "+".join(f"ifnull(length(CAST({name} AS BLOB)),0)" for name in columns)
    return store._conn.execute(
        f"SELECT sum({total}) FROM session_checkpoints"
    ).fetchone()[0]


@pytest.mark.parametrize("files", [False, True], ids=["variables", "a file per Cell"])
def test_twice_the_cells_take_twice_the_space(session, monkeypatch, files):
    if files:
        monkeypatch.setattr(
            gateway_mod,
            "Kernel",
            lambda dispatcher, **options: _Writer(session.labels, options["cwd"]),
        )
    store, sizes = session.runner.store, {}
    for n in range(1, 121):
        session.run(f"v{n} = v{n - 1 if n > 1 else 'x'} + 1  # " + "word " * 200)
        sizes[n] = _size(store)
    assert 1.8 < sizes[120] / sizes[60] < 2.3, sizes

    head = store.get_session_branch(session.frame_id)["head_checkpoint_id"]
    state = store.get_session_checkpoint(head)
    assert len(state["recovery_recipe"]["steps"]) > 120
    assert len(state["artifact_versions"]) == (120 if files else 0)


# --- the repository, with states that have the shape of the real ones


@pytest.fixture
def connection(tmp_path):
    with contextlib.closing(sqlite3.connect(tmp_path / "checkpoints.db")) as opened:
        opened.row_factory = sqlite3.Row
        yield opened


def _repository(connection, **options) -> SessionSnapshotRepository:
    return SessionSnapshotRepository(
        connection, threading.RLock(), clock_ms=iter(range(10**9)).__next__, **options
    )


def _state(cells: int, start_up: str = "a hook " * 300) -> dict:
    """What a session with so many Cells is like."""

    names = [f"table_{n}.csv" for n in range(cells)]
    return {
        "artifact_versions": [f"v-{n}" for n in range(cells)],
        "generation_refs": {"python": {"generation_id": "g-1", "hooks": [start_up]}},
        "capability_state": {"states": [{"name": "PLAN", "enabled": False}]},
        "permission_state": {"conversation": [{"tool": "bash", "decision": "deny"}]},
        "recovery_recipe": {
            "steps": [
                {"cell_id": f"c-{n}", "code": f"x{n} = {n}"} for n in range(cells)
            ],
            "required_symbols": {"python": sorted(f"x{n}" for n in range(cells))},
            "artifact_hashes": {name: name[::-1] for name in names},
        },
    }


def _add(repository, state, *, root="root", **fields) -> str:
    fields = {"reason": "cell", "workspace_tree_id": None, **fields}
    made = repository.create_checkpoint(root_frame_id=root, **state, **fields)
    assert _held(made) == state
    return made["checkpoint_id"]


def _held(checkpoint) -> dict:
    return {column: checkpoint[column] for column in STATE_COLUMNS}


def _rows(connection) -> dict[str, tuple]:
    rows = connection.execute("SELECT * FROM session_checkpoints")
    return {row["checkpoint_id"]: tuple(row) for row in rows}


def _built_on(connection, checkpoint_id: str) -> str | None:
    return connection.execute(
        "SELECT state_base_id FROM session_checkpoints WHERE checkpoint_id=?",
        (checkpoint_id,),
    ).fetchone()[0]


def test_a_checkpoint_is_not_written_again(connection):
    repository, seen = _repository(connection), {}
    for cells in range(1, 12):
        _add(repository, _state(cells))
        rows = _rows(connection)
        assert {key: rows[key] for key in seen} == seen
        seen = rows


def test_a_revert_builds_on_the_checkpoint_that_it_goes_back_to(connection):
    """Its state is the same, and that before the revert can be quite another one."""

    repository = _repository(connection)
    target = _add(repository, _state(3))
    before = _add(repository, _state(40))
    reverted = _add(repository, _state(3), metadata={"reverted_to": target})
    undone = _add(repository, _state(40), metadata={"reverted_to": before})
    after = _add(repository, _state(41))

    assert _built_on(connection, reverted) == target
    assert _built_on(connection, undone) == before
    assert _built_on(connection, after) == undone


def test_a_checkpoint_never_builds_on_one_of_another_session(connection):
    """Each session is deleted on its own."""

    repository = _repository(connection)
    other = _add(repository, _state(5), root="other")
    own = _add(repository, _state(5), metadata={"reverted_to": other})
    child = _add(repository, _state(6), metadata={"reverted_to": other})
    assert _built_on(connection, own) is None
    assert _built_on(connection, child) == own

    connection.execute("DELETE FROM session_checkpoints WHERE root_frame_id='other'")
    assert _held(_repository(connection).get_checkpoint(child)) == _state(6)


def test_no_checkpoint_needs_many_others(connection):
    """A chat makes checkpoints too, and nothing in the state changes with them.

    Neither the time to read one nor the space may go up with their number.
    """

    repository, state = _repository(connection), _state(20, "a hook " * 3000)
    ids = [_add(repository, state) for _ in range(300)]
    whole = len(json.dumps(state))
    needed = []
    for checkpoint_id in ids:
        needed.append(0)
        while checkpoint_id := _built_on(connection, checkpoint_id):
            needed[-1] += 1
    assert 20 < max(needed) <= 2 * whole / CheckpointStates._ROW_COST
    assert needed.count(0) < 10


def test_what_was_read_belongs_to_the_reader(connection):
    repository = _repository(connection)
    _add(repository, _state(3))
    checkpoint_id = _add(repository, _state(4))
    for _ in range(2):
        read = repository.get_checkpoint(checkpoint_id)
        assert _held(read) == _state(4)
        read["artifact_versions"].clear()
        read["recovery_recipe"]["steps"][0]["code"] = "changed"
        read["permission_state"]["conversation"].append("changed")
    assert _held(repository.get_checkpoint(_add(repository, _state(5)))) == _state(5)


def test_an_id_can_come_again(connection):
    """After its session was deleted, or when the first one was not committed."""

    def refuse(*, revert_checkpoint_id, **_):
        assert _held(repository.get_checkpoint(revert_checkpoint_id)) == _state(4)
        raise RuntimeError("not now")

    repository = _repository(connection, revert_commit_hook=refuse)
    _add(repository, _state(3), checkpoint_id="cp-1")
    for state in (_state(5), _state(6)):
        with pytest.raises(RuntimeError, match="not now"):
            _add(
                repository,
                _state(4),
                checkpoint_id="cp-2",
                metadata={"reverted_to": "cp-1"},
            )
        _add(repository, state, checkpoint_id="cp-2")
        _add(repository, _state(7), checkpoint_id="cp-3")
        assert _built_on(connection, "cp-3") == "cp-2"
        for table in ("session_checkpoints", "session_branches"):
            connection.execute(f"DELETE FROM {table}")
        connection.commit()
        _add(repository, _state(9), checkpoint_id="cp-1")


def test_a_list_can_leave_out_what_is_large(connection):
    repository = _repository(connection)
    for cells in range(1, 8):
        _add(repository, _state(cells), environment_pins={"python": "base"})
    whole = repository.list_checkpoints("root")
    assert [len(item["artifact_versions"]) for item in whole] == [7, 6, 5, 4, 3, 2, 1]
    for without in (CHECKPOINT_STATE, ("recovery_recipe", "generation_refs")):
        assert repository.list_checkpoints("root", limit=5, without=without) == [
            {key: value for key, value in item.items() if key not in without}
            for item in whole[:5]
        ]


# --- one that cannot be read

DAMAGE = {
    "it is gone": "DELETE FROM session_checkpoints WHERE checkpoint_id=?",
    "it is no JSON": (
        "UPDATE session_checkpoints SET permission_state='{' WHERE checkpoint_id=?"
    ),
    "it is no change": (
        "UPDATE session_checkpoints SET permission_state='{}' WHERE checkpoint_id=?"
    ),
    "it takes what is not there": (
        "UPDATE session_checkpoints SET artifact_versions='{\"items\":[[90,1]]}' "
        "WHERE checkpoint_id=?"
    ),
    "it builds on itself": (
        "UPDATE session_checkpoints SET state_base_id=checkpoint_id "
        "WHERE checkpoint_id=?"
    ),
}


@pytest.mark.parametrize("damage", DAMAGE.values(), ids=DAMAGE)
def test_what_builds_on_a_damaged_checkpoint_is_refused(connection, damage):
    repository = _repository(connection)
    ids = [_add(repository, _state(cells)) for cells in (10, 11, 12, 13)]
    assert [_built_on(connection, one) for one in ids] == [None, *ids[:3]]
    connection.execute(damage, (ids[1],))
    connection.commit()

    repository = _repository(connection)  # the daemon was started again
    for checkpoint_id in ids[2:]:
        with pytest.raises(CheckpointUnreadable, match=ids[1]):
            repository.get_checkpoint(checkpoint_id)
    with pytest.raises(CheckpointUnreadable, match=ids[1]):
        repository.list_checkpoints("root")

    # The session goes on: what does not need the damaged one is there.
    assert _held(repository.get_checkpoint(ids[0])) == _state(10)
    assert repository.list_checkpoints("root", without=CHECKPOINT_STATE)
    after = [_add(repository, _state(cells)) for cells in (14, 15)]
    assert [_built_on(connection, one) for one in after] == [None, after[0]]


@pytest.mark.parametrize("leaves", [False, True], ids=["a Cell", "another branch"])
def test_a_session_goes_on_after_the_damage(session, leaves):
    for n in range(5):
        session.run(f"v{n} = {n}")
    store, frame_id = session.runner.store, session.frame_id
    head, *_, damaged, first = store.list_session_checkpoints(frame_id)
    store._conn.execute(DAMAGE["it is no JSON"], (damaged["checkpoint_id"],))
    store._conn.commit()
    store._session_snapshots._states._kept.clear()  # the daemon was started again

    with pytest.raises(CheckpointUnreadable) as refused:
        store.get_session_checkpoint(head["checkpoint_id"])
    body, status = public_exception(refused.value, surface="http:POST")
    assert (status, body["code"]) == (409, "checkpoint_unreadable")
    assert "damaged or missing" in body["error"]
    restore = session.runner.session_domain.recovery_actions(frame_id)["actions"][0]
    assert restore["id"] == "restore" and restore["enabled"] is False
    assert damaged["checkpoint_id"] in restore["reason"]

    if leaves:  # else it runs a Cell
        branch = session.runner.session_domain.fork_branch(
            frame_id, from_checkpoint_id=first["checkpoint_id"]
        )
        session.runner.activate_session_branch(frame_id, PROJECT, branch["branch_id"])
    else:
        session.run("v5 = 5")
    newest = store.get_session_branch(frame_id)["head_checkpoint_id"]
    newest = store.get_session_checkpoint(newest)
    assert newest["reason"] == ("branch_left" if leaves else "cursor_cell")
    assert newest["cell_cursor"] == (5 if leaves else 6)
    assert len(newest["recovery_recipe"]["steps"]) == newest["cell_cursor"] + 1
    assert store.get_session_checkpoint(first["checkpoint_id"]) == first


# --- a database of an older release


def _as_schema_54(path) -> None:
    """Leave a closed database as 1.0.5 had it: each checkpoint holds its state."""

    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.row_factory = sqlite3.Row
        repository = SessionSnapshotRepository(
            conn, threading.RLock(), clock_ms=lambda: 1
        )
        states = {
            checkpoint_id: _held(repository.get_checkpoint(checkpoint_id))
            for checkpoint_id in _rows(conn)
        }
        for checkpoint_id, state in states.items():
            conn.execute(
                f"UPDATE session_checkpoints SET {'=?,'.join(state)}=? "
                "WHERE checkpoint_id=?",
                (*map(repository._json, state.values()), checkpoint_id),
            )
        # A rebuild. An older SQLite cannot drop a column.
        [table] = conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='session_checkpoints'"
        ).fetchone()
        conn.execute("ALTER TABLE session_checkpoints RENAME TO newer")
        conn.execute(table.rsplit(",", 1)[0] + ")")  # without the last column
        names = [row[1] for row in conn.execute("PRAGMA table_info(newer)")]
        assert names.pop() == "state_base_id"
        conn.execute(
            f"INSERT INTO session_checkpoints SELECT {','.join(names)} FROM newer"
        )
        conn.execute("DROP TABLE newer")
        conn.execute("DELETE FROM schema_migrations WHERE version>54")
        conn.execute("PRAGMA user_version=54")


def test_the_checkpoints_of_an_older_release_stay_as_they_are(session):
    for n in range(8):
        session.run(f"v{n} = {n}  # " + "word " * 200)
    store, frame_id = session.runner.store, session.frame_id
    path, states = store.db_path, store.list_session_checkpoints(frame_id)
    small = _size(store)
    session.runner.close()
    _as_schema_54(path)
    with contextlib.closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        old = _rows(conn)
        assert (
            "state_base_id"
            not in conn.execute("SELECT * FROM session_checkpoints").fetchone().keys()
        )

    new = 0
    for _ in range(2):  # an upgrade, and the start after it
        store = Store(path)
        try:
            assert _size(store) > 2 * small
            rows = _rows(store._conn)
            assert {key: rows[key] for key in old} == {
                key: (*row, None) for key, row in old.items()
            }
            assert store.list_session_checkpoints(frame_id)[new:] == states
            # The next one is stored as what it changes in the last old one.
            head = store.get_session_branch(frame_id)["head_checkpoint_id"]
            state = _held(store.get_session_checkpoint(head))
            state["artifact_versions"].append(f"v-{new}")
            made = store.create_session_checkpoint(
                root_frame_id=frame_id, reason="cell", workspace_tree_id=None, **state
            )
            new += 1
            assert _built_on(store._conn, made["checkpoint_id"]) == head
            assert _held(made) == state
        finally:
            store.close()


# --- what lists the checkpoints


@pytest.mark.stubbed_backend
def test_the_page_can_ask_for_the_branches_without_what_is_large(session):
    for _ in range(3):
        session.run()
    replies = []
    handler_class = gateway_mod.make_handler(
        session.runner.cfg, session.runner.hub, session.runner
    )
    handler = object.__new__(handler_class)
    handler._json = lambda value, code=200: replies.append((code, value))
    for query in ({}, {"outline": ["0"]}, {"outline": ["1"]}):
        handler._query = lambda query=query: query
        handler._api("GET", f"/frames/{session.frame_id}/branches")
    (_, whole), (_, also_whole), (code, outline) = replies

    assert code == 200 and also_whole == whole
    [checkpoints] = [branch["checkpoints"] for branch in whole["branches"]]
    assert len(checkpoints) == 3 and checkpoints[0]["recovery_recipe"]["steps"]
    for checkpoint in checkpoints:
        for name in CHECKPOINT_STATE:
            del checkpoint[name]
    assert outline == whole


# --- a session package


def _checkpoints(package) -> dict[str, dict]:
    snapshots = json.loads(_unpack(package)["snapshots.json"])
    return {item["checkpoint_id"]: item for item in snapshots["checkpoints"]}


def test_a_package_has_all_checkpoints_and_one_recipe_for_each_branch(tmp_path):
    """It had the newest thousand of them. No import accepts a part of a branch."""

    store, domain, _project, root, *_ = _source(tmp_path)
    try:
        for n in range(1001):
            store.create_session_checkpoint(
                root_frame_id=root,
                reason="cell",
                workspace_tree_id=None,
                recovery_recipe={"version": 1, "steps": [{"code": f"x = {n}"}]},
                generation_refs={"python": {"generation_id": f"g-{n}"}},
            )
        held = store.list_session_checkpoints(root, limit=2000)
        assert len(held) == 1002
        package = domain.session_export(root)["data"]
        exported = _checkpoints(package)
        assert exported.keys() == {item["checkpoint_id"] for item in held}

        heads = {
            branch["head_checkpoint_id"] for branch in store.list_session_branches(root)
        }
        assert len(heads) == 2
        for key, checkpoint in exported.items():
            assert ("recovery_recipe" in checkpoint) is (key in heads)
            assert ("generation_refs" in checkpoint) is (key in heads)
        head = store.get_session_branch(root)["head_checkpoint_id"]
        assert exported[head]["recovery_recipe"]["steps"] == [{"code": "x = 1000"}]

        imported = domain.session_import(package)["root_frame_id"]
        assert len(store.list_session_checkpoints(imported, limit=2000)) == 1002
    finally:
        store.close()


def test_a_session_that_is_deleted_during_its_export_is_a_refusal(
    tmp_path, monkeypatch
):
    """The last checkpoints of its branches are read after the list of all of them."""

    store, domain, _project, root, *_ = _source(tmp_path)
    listed = store.list_session_checkpoints

    def list_and_delete(*args, **options):
        checkpoints = listed(*args, **options)
        store.delete_frame(root)
        return checkpoints

    monkeypatch.setattr(store, "list_session_checkpoints", list_and_delete)
    try:
        with pytest.raises(SessionPackageError, match="changed during export"):
            domain.session_export(root)
    finally:
        store.close()


def test_a_package_of_an_older_release_is_imported_as_before(tmp_path):
    """It has a recipe and the generations in every checkpoint. They are not used."""

    store, domain, _project, root, *_ = _source(tmp_path)
    try:
        for n in range(3):
            store.create_session_checkpoint(
                root_frame_id=root,
                reason="cell",
                workspace_tree_id=None,
                recovery_recipe={"version": 1, "steps": [{"code": f"x = {n}"}]},
                generation_refs={"python": {"generation_id": f"g-{n}"}},
            )
        package = domain.session_export(root)["data"]
        files = _unpack(package)
        snapshots = json.loads(files["snapshots.json"])
        for item in snapshots["checkpoints"]:
            whole = store.get_session_checkpoint(item["checkpoint_id"])
            for name in ("recovery_recipe", "generation_refs"):
                item[name] = whole[name]
        files["snapshots.json"] = _canonical(snapshots)

        names = ("reason", "cell_cursor", "recovery_recipe", "generation_refs")
        seen = []
        for data in (package, _repack(files)):
            imported = domain.session_import(data)["root_frame_id"]
            checkpoints = store.list_session_checkpoints(imported)
            # Those of one millisecond can come in any order.
            seen.append(
                sorted(
                    [[item[name] for name in names] for item in checkpoints], key=repr
                )
            )
        assert seen[0] == seen[1] and len(seen[0]) == 4
        for *_, recipe, generations in seen[1]:
            assert recipe["status"] == "quarantined_import" and recipe["steps"] == []
            assert generations == {}
    finally:
        store.close()
