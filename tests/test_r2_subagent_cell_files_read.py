"""R2-9: a sub-agent's Cell keeps the files its worker said it read.

A Cell of the session's own stores the worker's ``files_read`` (the opens the
kernel's audit hook observed), so its Notebook row, the execution log and an
Artifact's lineage can name what it read. A delegated child's Cell row stored
none of it -- the recorder passed only the code and the result on -- so a
sub-agent's page showed a Cell that read ``counts.csv`` and wrote
``summary.csv`` as a Cell that read nothing. R2-8 kept what such a Cell
wrote; this keeps what it read, under the same bounds the worker itself
applies.
"""

from __future__ import annotations

from types import SimpleNamespace

from openai4s.agent.cell_record import DelegatedCellRecorder
from openai4s.config import get_config
from openai4s.server.execution_views import ExecutionViewService
from openai4s.store import get_store


def _store():
    return get_store(get_config().db_path)


def _child(store):
    root = store.new_frame(kind="turn", status="ready")
    return store.new_frame(
        parent_id=root, kind="delegate", name="kid", depth=1, status="done"
    )


def _run(store, frame, cell_id, **observed):
    DelegatedCellRecorder(store, frame).after(
        SimpleNamespace(language="python", code="df = pd.read_csv('counts.csv')"),
        None,
        {"id": cell_id, "stdout": "", "stderr": "", "error": None, **observed},
    )


def test_a_child_cell_keeps_the_files_its_worker_said_it_read():
    store = _store()
    child = _child(store)
    _run(
        store,
        child,
        "kid-1",
        files_read=["counts.csv", "meta/samples.tsv", "counts.csv"],
        files_written=["summary.csv"],
    )

    (row,) = store.list_cells(child)
    assert row["files_read"] == ["counts.csv", "meta/samples.tsv"]
    assert row["files_written"] == ["summary.csv"]


def test_what_is_not_a_list_of_paths_is_evidence_of_nothing():
    store = _store()
    child = _child(store)
    # A worker that predates the field, a value that is no list, entries that
    # are no path: none of them is a read, and none fails the record.
    _run(store, child, "kid-1")
    _run(store, child, "kid-2", files_read="counts.csv")
    _run(store, child, "kid-3", files_read=["", 7, None, "x" * 1025, "ok.csv"])
    _run(store, child, "kid-4", files_read=[f"f{n}.csv" for n in range(300)])

    read = {
        cell["producing_cell_id"]: cell["files_read"]
        for cell in store.list_cells(child)
    }
    assert read["kid-1"] == [] and read["kid-2"] == []
    assert read["kid-3"] == ["ok.csv"]
    assert read["kid-4"] == [f"f{n}.csv" for n in range(256)]


def test_the_sub_agents_execution_log_says_what_its_cell_read():
    store = _store()
    child = _child(store)
    _run(store, child, "kid-1", files_read=["counts.csv"], files_written=["s.csv"])

    view = ExecutionViewService(store=store, format_timestamp=str)
    (entry,) = view.execution_log(child)["entries"]
    assert entry["files_read"] == ["counts.csv"]
    assert entry["files_written"] == ["s.csv"]
