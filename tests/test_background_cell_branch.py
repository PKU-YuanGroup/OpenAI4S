"""A background Cell belongs to the branch that its job ran on.

The branch of a Cell is read from its execution attempt. A job of
``host.exec_background`` has none, because it becomes a Cell when it ends. Every Cell
without an attempt was taken for one of the first branch. A job that ran on a second
branch was therefore in the Notebook of the first one and missing from its own. The
exports, a share, the evidence for a review and the Cell at which a checkpoint ends
come from the same list.

The execution log now says it for such a Cell. The tests use the real session with a
worker that runs nothing. Cell 1 and job 2 come before the fork, Cell 3 and job 4 are
on the second branch.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from openai4s.server.errors import GatewayError
from openai4s.server.evidence_snapshot import collect_turn_evidence
from openai4s.server.execution_sources import ExecutionSourcesService
from openai4s.server.execution_views import ExecutionViewService
from openai4s.server.notebook_export import NotebookExportService
from openai4s.server.reviews import _turn_cells
from openai4s.server.session_package import SessionPackageError
from openai4s.server.turn_context import user_kernel_note
from openai4s.store import Store
from tests import test_cell_numbers
from tests.test_session_package import _canonical, _repack, _unpack

PROJECT = test_cell_numbers.PROJECT
session = test_cell_numbers.session


def _open(session, branch_id):
    """Switch the session to a branch, as the page does."""

    session.runner.activate_session_branch(session.frame_id, PROJECT, branch_id)
    session.state = session.runner._state(session.frame_id, PROJECT)
    # Building the real prompt takes half a second, and no Cell here needs it.
    session.state.messages = [{"role": "system", "content": "a prompt"}]


def _fork(session, name):
    """A new branch, not opened yet, and the checkpoint of the open one it is from."""

    domain = session.runner.session_domain
    checkpoint = domain.create_checkpoint(session.frame_id)
    branch = domain.fork_branch(
        session.frame_id, from_checkpoint_id=checkpoint["checkpoint_id"], name=name
    )
    return branch["branch_id"], checkpoint


@pytest.fixture
def second(session):
    """The id of the second branch, which is the open one."""

    session.run()
    session.job()()
    branch_id, _ = _fork(session, "second")
    _open(session, branch_id)
    session.run()
    session.job()()
    return branch_id


# --- which Cells a branch has. Each reader answers with their ids, in order.


def _notebook(session, branch_id):
    view = ExecutionViewService(store=session.runner.store, format_timestamp=str)
    entries = view.execution_log(session.frame_id, branch_id=branch_id)["entries"]
    return [entry["producing_cell_id"] for entry in entries]


def _jupyter_export(session, branch_id):
    book = NotebookExportService(session.runner.store).notebook(
        session.frame_id, "python", branch_id=branch_id
    )
    cells = [cell for cell in book["cells"] if cell["cell_type"] == "code"]
    return [cell["metadata"]["openai4s"]["producing_cell_id"] for cell in cells]


def _executed_code(session, branch_id):
    sources = ExecutionSourcesService(session.runner.store)
    frames = sources.projection(session.frame_id, branch_id=branch_id)["frames"]
    return [cell["id"] for cell in frames[0]["cells"]]


def _share(session, branch_id):
    share = session.runner.shares.builder.build(session.frame_id, branch_id)
    return [cell["producing_cell_id"] for cell in share.cells]


def _reviewer(session, branch_id):
    cells, _ = _turn_cells(session.runner.store, session.frame_id, branch_id, 0)
    return [cell["producing_cell_id"] for cell in cells]


def _numbers(session, ids):
    rows = session.runner.store.list_cells(session.frame_id)
    number = {row["producing_cell_id"]: row["state_revision"] for row in rows}
    return [number[cell_id] for cell_id in ids]


READERS = [_notebook, _jupyter_export, _executed_code, _share, _reviewer]


@pytest.mark.parametrize("read", READERS)
def test_a_branch_has_the_jobs_that_ran_on_it(session, second, read):
    assert _numbers(session, read(session, session.frame_id)) == [1, 2]
    assert _numbers(session, read(session, second)) == [1, 2, 3, 4]


def test_the_project_folder_has_the_jobs_of_the_open_branch(session, second):
    runner, root = session.runner, session.frame_id
    folder = runner.cfg.data_dir.parent / "project"
    folder.mkdir()
    runner.store.update_project(PROJECT, folder_path=str(folder.resolve()))

    saved = runner.project_history.sync_session(root, workspace=session.state.workspace)
    assert saved["state"] == "saved", saved

    cells = runner.project_history.read_session(PROJECT, root)["cells"]
    assert [cell["state_revision"] for cell in cells] == [1, 2, 3, 4]


def test_a_checkpoint_ends_at_a_cell_of_its_own_branch(session):
    root = session.frame_id
    session.run()
    second, _ = _fork(session, "second")
    _open(session, second)
    session.job()()

    # Back on the first branch, whose only Cell is the first one.
    _open(session, root)
    third, checkpoint = _fork(session, "third")
    assert checkpoint["cell_cursor"] == 1
    assert _numbers(session, _notebook(session, third)) == [1]

    # A branch from the second one has the job, and the next job is its own.
    _open(session, second)
    fourth, checkpoint = _fork(session, "fourth")
    assert checkpoint["cell_cursor"] == 2
    _open(session, fourth)
    session.job()()
    assert _numbers(session, _notebook(session, fourth)) == [1, 2, 3]
    assert _numbers(session, _notebook(session, second)) == [1, 2]
    assert _numbers(session, _notebook(session, root)) == [1]


def test_a_revert_takes_back_the_jobs_after_its_checkpoint(session, second):
    domain, root = session.runner.session_domain, session.frame_id
    kept = domain.create_checkpoint(root, branch_id=second)
    session.run()
    session.job()()
    assert _numbers(session, _notebook(session, second)) == [1, 2, 3, 4, 5, 6]

    reverted = domain.revert_apply(
        root, branch_id=second, target_checkpoint_id=kept["checkpoint_id"]
    )
    session.job()()
    assert _numbers(session, _notebook(session, second)) == [1, 2, 3, 4, 7]

    domain.revert_undo(
        root,
        branch_id=second,
        revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"],
    )
    assert _numbers(session, _notebook(session, second)) == [1, 2, 3, 4, 5, 6]


def test_the_evidence_for_a_review_has_the_cells_of_the_turn(session, second):
    store, root = session.runner.store, session.frame_id

    def evidence(branch_id, count):
        frozen = collect_turn_evidence(
            store,
            root_frame_id=root,
            branch_id=branch_id,
            turn_id="turn-1",
            execution_id="run-1",
            user_request="How much is it?",
            candidate_answer="It is 1.",
            cell_count_before=count,
        )
        return [cell["cell_index"] for cell in frozen["cells"]]

    # When a turn begins, the daemon counts the Cells of all branches.
    count = store.cell_count(root)
    session.run()
    session.job()()
    assert evidence(second, count) == [5, 6]
    assert evidence(root, count) == []

    _open(session, root)
    count = store.cell_count(root)
    session.run()
    assert evidence(root, count) == [7]


# --- a job ends, and its branch is left


def _left_with(store, branch_id):
    """The checkpoint that a branch was left with, which is what it is opened from."""

    head = store.get_session_branch(branch_id)["head_checkpoint_id"]
    return store.get_session_checkpoint(head)


@pytest.mark.parametrize("origin", ["agent", "user"])
def test_a_branch_is_left_when_its_job_is_on_record(session, second, origin):
    """Somebody asks for the other branch at every moment of the end of a job.

    It does not open before the Cell is on record. From then on it does, and the
    checkpoint of the branch that is left has the Cell. If a person started the job,
    the Cell is all that is new there: no message tells of the end.
    """

    store, root = session.runner.store, session.frame_id
    cells = {root: [1, 2], second: [1, 2, 3, 4]}
    opened = []

    def open_the_other():
        _open(session, root if session.state.branch_id == second else second)

    def ask():
        try:
            open_the_other()
            opened.append(True)
        except GatewayError as error:
            assert error.error_code == "trusted_capture_busy"
            opened.append(False)

    for moment in range(1_000):
        branch_id, end = session.state.branch_id, session.job(origin=origin)
        with session.coming_in(ask, at=moment) as came:
            end()
        cells[branch_id].append(store.latest_state_revision(root))
        if session.state.branch_id == branch_id:
            open_the_other()
        assert _left_with(store, branch_id)["cell_cursor"] == cells[branch_id][-1]
        if not came:
            break

    # First no, then yes. The message is what comes after the Cell.
    assert opened == sorted(opened) and not opened[0]
    assert opened[-1] == (origin == "agent")
    assert _notebooks(store, root) == {"first": cells[root], "second": cells[second]}


@pytest.mark.parametrize("ends", ["before", "meanwhile", "after"])
def test_a_job_that_the_session_does_not_know_of(session, second, monkeypatch, ends):
    """It ends before its branch is left, while it is left, or after that.

    A session that is to be deleted is stopped first. If the deletion then fails, the
    session goes on with a new state, and nothing there knows of a job that did not
    stop in time. This is how a branch can be left before its job has ended.
    """

    runner, store, root = session.runner, session.runner.store, session.frame_id
    end = session.job()
    (session.state.workspace / "made.txt").write_text("by the job")

    def fail(_root_frame_id):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(store, "delete_frame", fail)
        with pytest.raises(sqlite3.OperationalError):
            runner.delete_session(root)
    session.state = runner._state(root, PROJECT)

    write = store.create_session_checkpoint
    meanwhile = [end] if ends == "meanwhile" else []

    def create(**checkpoint):
        # The Cells of the branch are counted, and the checkpoint is not written yet.
        if checkpoint["branch_id"] == second and meanwhile:
            test_cell_numbers._on_a_thread(meanwhile.pop())
        return write(**checkpoint)

    monkeypatch.setattr(store, "create_session_checkpoint", create)
    if ends == "before":
        end()
    _open(session, root)
    if ends == "after":
        end()
    assert not meanwhile

    left = _left_with(store, second)["checkpoint_id"]
    runner.session_domain.fork_branch(root, from_checkpoint_id=left, name="third")
    third = [1, 2, 3, 4, 5] if ends == "before" else [1, 2, 3, 4]
    assert _notebooks(store, root) == {
        "first": [1, 2],
        "second": [1, 2, 3, 4, 5],
        "third": third,
    }
    # The file of the job is where its Cell is.
    [made] = store.list_artifacts({"root_frame_id": root})
    assert made["latest_version_id"] is None
    session.run()

    _open(session, second)
    [made] = store.list_artifacts({"root_frame_id": root})
    assert (
        store.version_meta(made["latest_version_id"])["producing_cell_id"] == "exec-3"
    )
    session.job()()
    assert _notebooks(store, root) == {
        "first": [1, 2, 6],
        "second": [1, 2, 3, 4, 5, 7],
        "third": third,
    }
    session.check(cells=7)


# --- a job runs in a kernel of its own, so the variables of the session stay


def test_a_job_changes_nothing_about_restoring_the_variables(session):
    domain, root = session.runner.session_domain, session.frame_id
    session.run("x = 41")
    recipe = domain.create_checkpoint(root)["recovery_recipe"]
    assert recipe["required_symbols"] == {"python": ["x"]}

    session.job("x = y = 2")()

    assert domain.create_checkpoint(root)["recovery_recipe"] == recipe


def test_a_job_makes_no_cell_out_of_date(session):
    session.run("x = 41")
    session.run("print(x)")
    session.job("x = 2")()
    session.job("print(x)")()
    session.run("y = 1")

    view = ExecutionViewService(store=session.runner.store, format_timestamp=str)
    entries = view.execution_log(session.frame_id)["entries"]
    assert [entry["stale"] for entry in entries] == [False] * 5

    session.run("x = 3")
    entries = view.execution_log(session.frame_id)["entries"]
    assert [entry["stale"] for entry in entries] == [False, True] + [False] * 4


def test_the_agent_is_not_told_that_a_job_changed_its_kernel(session):
    store, root = session.runner.store, session.frame_id
    session.job("x = 2", origin="user")()
    assert user_kernel_note(store, root, branch_id=root, since_ms=None) == ""

    session.run("y = 1")
    note = user_kernel_note(store, root, branch_id=root, since_ms=None)
    assert "1 cell of their own" in note and "They assigned: y." in note


def test_a_cell_in_an_environment_named_background_is_no_job(session, monkeypatch):
    """It has the same label as a job, and it ran in the kernel of the session."""

    domain, root = session.runner.session_domain, session.frame_id
    label = session.runner._env_label("background")
    monkeypatch.setattr(session.runner, "_kernel_id", lambda _state: label)
    session.run("x = 41")
    session.run("print(x)")
    session.run("x = 5")
    session.job("x = 2")()
    cells = session.runner.store.list_cells(root)
    assert {cell["kernel_id"] for cell in cells} == {"python — background"}

    recipe = domain.create_checkpoint(root)["recovery_recipe"]
    assert recipe["required_symbols"] == {"python": ["x"]}
    view = ExecutionViewService(store=session.runner.store, format_timestamp=str)
    entries = view.execution_log(root)["entries"]
    assert [entry["stale"] for entry in entries] == [False, True, False, False]
    note = user_kernel_note(session.runner.store, root, branch_id=root, since_ms=None)
    assert "3 cells of their own" in note


# --- records without a branch


def _notebooks(store, root):
    """The numbers of the Cells of every branch of a session."""

    view = ExecutionViewService(store=store, format_timestamp=str)
    return {
        branch["name"]
        or "first": [
            entry["state_revision"]
            for entry in view.execution_log(root, branch_id=branch["branch_id"])[
                "entries"
            ]
        ]
        for branch in store.list_session_branches(root)
    }


def test_a_cell_that_no_record_places_is_one_of_the_first_branch(session, second):
    store, root = session.runner.store, session.frame_id
    # What the releases before the action ledger wrote.
    store.log_cell(
        frame_id=root, root_frame_id=root, code="5", result={}, next_revision=True
    )

    assert _notebooks(store, root) == {"first": [1, 2, 5], "second": [1, 2, 3, 4]}


def _as_schema_52(path):
    """Leave a closed database as 1.0.4 had it: no Cell says on which branch it ran."""

    with sqlite3.connect(path) as conn:
        [table] = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='execution_log'"
        ).fetchone()
        indexes = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL "
            "AND tbl_name='execution_log'"
        ).fetchall()
        # A rebuild. An older SQLite cannot drop the last column of this table.
        table = table.split(",\n    -- v53:")[0].rstrip().rstrip(")") + ")"
        conn.execute("ALTER TABLE execution_log RENAME TO newer")
        conn.execute(table)
        names = [row[1] for row in conn.execute("PRAGMA table_info(execution_log)")]
        assert "branch_id" not in names
        names = ",".join(names)
        conn.execute(f"INSERT INTO execution_log({names}) SELECT {names} FROM newer")
        conn.execute("DROP TABLE newer")
        for (index,) in indexes:
            conn.execute(index)
        conn.execute("DELETE FROM schema_migrations WHERE version>52")
        conn.execute("PRAGMA user_version=52")


def _change(path, statement, value):
    with sqlite3.connect(path) as conn:
        assert conn.execute(statement, (value,)).rowcount == 1


def test_an_upgrade_finds_the_branch_of_the_jobs_on_record(session, second):
    root, path = session.frame_id, session.runner.store.db_path
    session.job(origin="user")()  # 5, on the second branch like job 4
    session.job()()  # 6, and nothing says where it ran
    _open(session, root)
    session.job()()  # 7, on the first branch, before any Cell of it
    session.run()
    session.job(origin="user")()  # 9
    session.runner.close()
    # 1.0.2 wrote no message about the end of a job, and the attempts of the first
    # releases have no number.
    _change(path, "DELETE FROM messages WHERE metadata LIKE ?", "%exec-4%")
    _change(
        path,
        "UPDATE execution_attempts SET state_revision=NULL WHERE state_revision=?",
        1,
    )
    _as_schema_52(path)

    for _ in range(2):  # an upgrade, and the start after it
        store = Store(path)
        try:
            assert _notebooks(store, root) == {
                "first": [1, 2, 6, 7, 8, 9],
                "second": [1, 2, 3, 4, 5],
            }
            # Only these five say it. The row of every other Cell is as it was.
            cells = [
                store.cell_detail(cell["producing_cell_id"])
                for cell in store.list_cells(root)
            ]
            assert {
                cell["state_revision"]: cell["branch_id"]
                for cell in cells
                if cell["branch_id"] is not None
            } == {2: root, 4: second, 5: second, 7: root, 9: root}
        finally:
            store.close()


@pytest.fixture
def older(session, monkeypatch):
    """The session writes what 1.0.4 wrote. A job names no branch there, so the first
    branch has the jobs of all of them, and the checkpoints go by that."""

    store = session.runner.store
    log_cell = store.log_cell

    def write(**cell):
        if cell["result"]["id"] in session.jobs:
            del cell["branch_id"]
        return log_cell(**cell)

    monkeypatch.setattr(store, "log_cell", write)
    return session


def _history(session):
    """Reverts and new branches around jobs on a second branch.

    The answer has the Cells of every branch, and the checkpoints by name with the
    number of the last Cell that each of them really has.
    """

    domain, root = session.runner.session_domain, session.frame_id
    session.run()  # 1
    second, _ = _fork(session, "second")
    _open(session, second)
    session.run()  # 2
    session.job(origin="user")()  # 3
    kept = domain.create_checkpoint(root, branch_id=second)
    session.run()  # 4
    session.job()()  # 5
    taken_back = domain.revert_apply(
        root, branch_id=second, target_checkpoint_id=kept["checkpoint_id"]
    )["checkpoint"]
    session.job(origin="user")()  # 6
    session.run()  # 7
    session.job()()  # 8
    later = domain.create_checkpoint(root, branch_id=second)
    domain.fork_branch(root, from_checkpoint_id=kept["checkpoint_id"], name="third")
    domain.fork_branch(root, from_checkpoint_id=later["checkpoint_id"], name="fourth")
    _open(session, root)
    first = domain.create_checkpoint(root)
    session.job()()  # 9
    on_branches = {
        "first": [1, 9],
        "second": [1, 2, 3, 6, 7, 8],
        "third": [1, 2, 3],
        "fourth": [1, 2, 3, 6, 7, 8],
    }
    ends = [(kept, 3), (taken_back, 3), (later, 8), (first, 1)]
    return on_branches, {item["checkpoint_id"]: cell for item, cell in ends}


def _checkpoint_ends(store, ids):
    return {item: store.get_session_checkpoint(item)["cell_cursor"] for item in ids}


def test_the_history_as_it_is_written_now(session):
    on_branches, ends = _history(session)

    assert _notebooks(session.runner.store, session.frame_id) == on_branches
    assert _checkpoint_ends(session.runner.store, ends) == ends


def test_an_upgrade_corrects_the_checkpoints(older):
    root, path = older.frame_id, older.runner.store.db_path
    on_branches, ends = _history(older)
    assert _checkpoint_ends(older.runner.store, ends) != ends
    older.runner.close()
    _as_schema_52(path)

    store = Store(path)
    try:
        assert _notebooks(store, root) == on_branches
        assert _checkpoint_ends(store, ends) == ends
    finally:
        store.close()


# --- session packages


def _exported(session, root):
    return session.runner.session_domain.session_export(root)["data"]


def _imported(session, package):
    imported = session.runner.session_domain.session_import(package)
    return imported["root_frame_id"]


def test_a_package_keeps_the_branch_of_a_job(session, second):
    """Also the package of an imported session. A job has a new id there, which the
    message about its end does not have, so only the Cell says where it ran."""

    root = session.frame_id
    for _ in range(2):
        root = _imported(session, _exported(session, root))
        assert _notebooks(session.runner.store, root) == {
            "first": [1, 2],
            "second": [1, 2, 3, 4],
        }


def test_a_package_of_an_older_release(session, second):
    """Its Cells name no branch. The other records of the package still say it, also
    beside a message without metadata and an attempt without a number."""

    session.job(origin="user")()
    session.runner.store.add_message(
        root_frame_id=session.frame_id, role="user", content="a question"
    )
    files = _unpack(_exported(session, session.frame_id))
    notebook = json.loads(files["notebook.json"])
    for cell in notebook["cells"]:
        cell.pop("branch_id", None)
    files["notebook.json"] = _canonical(notebook)
    ledger = json.loads(files["ledger.json"])
    [of_cell_1] = [a for a in ledger["execution_attempts"] if a["state_revision"] == 1]
    of_cell_1["state_revision"] = None
    files["ledger.json"] = _canonical(ledger)
    assert None in [
        message["metadata"] for message in json.loads(files["session.json"])["messages"]
    ]

    root = _imported(session, _repack(files))

    assert _notebooks(session.runner.store, root) == {
        "first": [1, 2],
        "second": [1, 2, 3, 4, 5],
    }


def _as_1_0_4_wrote_it(package):
    files = _unpack(package)
    notebook = json.loads(files["notebook.json"])
    for cell in notebook["cells"]:
        del cell["branch_id"]
    files["notebook.json"] = _canonical(notebook)
    return _repack(files)


def test_the_checkpoints_in_a_package_of_an_older_release(older):
    on_branches, _ = _history(older)
    package = _as_1_0_4_wrote_it(_exported(older, older.frame_id))

    root = _imported(older, package)

    assert _notebooks(older.runner.store, root) == on_branches


def test_a_session_that_was_imported_before_stays_as_it_was(older):
    """1.0.4 gave its jobs new ids, and its checkpoints the time of the import."""

    path, store = older.runner.store.db_path, older.runner.store
    _history(older)
    # Its Cells say that no branch is known, so the import does what 1.0.4 did.
    root = _imported(older, _exported(older, older.frame_id))
    before = _notebooks(store, root)
    assert before["first"] == [1, 3, 5, 6, 8, 9]

    again = _imported(older, _as_1_0_4_wrote_it(_exported(older, root)))
    assert _notebooks(store, again) == before

    older.runner.close()
    _as_schema_52(path)
    store = Store(path)
    try:
        assert _notebooks(store, root) == before
    finally:
        store.close()


def test_a_package_with_a_cell_on_an_unknown_branch_is_refused(session, second):
    files = _unpack(_exported(session, session.frame_id))
    notebook = json.loads(files["notebook.json"])
    notebook["cells"][-1]["branch_id"] = "br-elsewhere"
    files["notebook.json"] = _canonical(notebook)

    with pytest.raises(SessionPackageError, match="cell"):
        _imported(session, _repack(files))


def test_a_share_does_not_name_the_branch(session, second):
    share = session.runner.shares.builder.build(session.frame_id, second)

    assert [cell["cell_index"] for cell in share.cells] == [1, 2, 3, 4]
    assert not any("branch_id" in cell for cell in share.cells)
