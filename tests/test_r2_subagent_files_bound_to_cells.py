"""R2-8: a file a sub-agent wrote is bound to the Cells that produced it.

H-76 registers a file a delegated child's kernel wrote as the child's
Artifact: the parent Cell's sweep mints the version with the parent Cell as
``producing_cell_id`` and the child as ``frame_id``. On a scripted session
that delegated one child which wrote ``kid_out.csv``:

* the root Notebook's delegating Cell listed ``kid_out.csv`` under "files
  written" but bound no Artifact to it -- the projection dropped every
  version whose ``frame_id`` was not the viewed frame itself;
* the child's own page showed its Cell with no file at all -- the child
  Cell's row never stored the ``files_written`` its worker reported, and no
  version names a child Cell as its producer.

The delegating Cell now binds a version produced under a frame delegated from
its own; a child's Cell stores what it wrote and binds the version attributed
to its frame for the file it wrote last. A frame outside the tree, a sibling,
and a file the parent kept still bind nothing.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.agent.cell_record import DelegatedCellRecorder
from openai4s.artifact_restore import backfill_version_snapshot
from openai4s.config import get_config
from openai4s.server.execution_sources import ExecutionSourcesService
from openai4s.server.execution_views import ExecutionViewService
from openai4s.store import get_store


def _store():
    return get_store(get_config().db_path)


def _root_cell(store, root, cell_id, *, index, files_written=()):
    store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code="results = host.delegate(tasks)",
        result={"id": cell_id, "stdout": "", "stderr": "", "error": None},
        origin="agent",
        cell_index=index,
        kernel_id="python",
        language="python",
        files_written=list(files_written),
    )


def _child_cell(store, frame, cell_id, *, files_written=None, code="df.to_csv(out)"):
    result = {"id": cell_id, "stdout": "", "stderr": "", "error": None}
    if files_written is not None:
        result["files_written"] = files_written
    DelegatedCellRecorder(store, frame).after(
        SimpleNamespace(language="python", code=code), None, result
    )


def _version(store, tmp_path, root, *, filename, text, cell_id, frame_id):
    path = tmp_path / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return store.record_cell_artifact(
        path=str(path),
        filename=filename,
        content_type="text/csv",
        size_bytes=len(text),
        checksum=hashlib.sha256(text.encode()).hexdigest(),
        producing_cell_id=cell_id,
        frame_id=frame_id,
        root_frame_id=root,
    )["version_id"]


def _entries(store, frame):
    view = ExecutionViewService(store=store, format_timestamp=str)
    return {
        row["producing_cell_id"]: row for row in view.execution_log(frame)["entries"]
    }


def _bound(entry):
    return [
        (item["filename"], item["version_id"]) for item in entry["output_artifacts"]
    ]


def _delegation(store, *, depth=1, parent=None, name="kid"):
    return store.new_frame(
        parent_id=parent, kind="delegate", name=name, depth=depth, status="done"
    )


def test_a_child_cell_keeps_the_files_its_worker_said_it_wrote():
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    child = _delegation(store, parent=root)
    _child_cell(
        store,
        child,
        "kid-1",
        files_written=["kid_out.csv", "", 7, "kid_out.csv", "out/b.txt"],
    )
    _child_cell(store, child, "kid-2")
    _child_cell(store, child, "kid-3", files_written="kid_out.csv")

    written = {
        cell["producing_cell_id"]: cell["files_written"]
        for cell in store.list_cells(child)
    }
    assert written == {"kid-1": ["kid_out.csv", "out/b.txt"], "kid-2": [], "kid-3": []}


def test_the_delegating_cell_binds_the_file_its_sub_agent_wrote(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["kid_out.csv", "sim.py"])
    child = _delegation(store, parent=root)
    _child_cell(store, child, "kid-1", files_written=["kid_out.csv"])
    kept = _version(
        store,
        tmp_path,
        root,
        filename="sim.py",
        text="x",
        cell_id="root-1",
        frame_id=root,
    )
    # As H-76 registers it: the parent Cell's sweep, under the child frame.
    kids = _version(
        store,
        tmp_path,
        root,
        filename="kid_out.csv",
        text="a,b\n1,2\n",
        cell_id="root-1",
        frame_id=child,
    )

    assert _bound(_entries(store, root)["root-1"]) == [
        ("kid_out.csv", kids),
        ("sim.py", kept),
    ]


def test_the_sub_agents_cell_binds_the_file_it_wrote_last(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["kid_out.csv"])
    child = _delegation(store, parent=root)
    _child_cell(store, child, "kid-1", files_written=["kid_out.csv"])
    _child_cell(store, child, "kid-2", files_written=["notes.txt"])
    _child_cell(store, child, "kid-3", files_written=["kid_out.csv"])
    kids = _version(
        store,
        tmp_path,
        root,
        filename="kid_out.csv",
        text="a,b\n1,2\n",
        cell_id="root-1",
        frame_id=child,
    )

    entries = _entries(store, child)
    assert entries["kid-3"]["files_written"] == ["kid_out.csv"]
    assert _bound(entries["kid-3"]) == [("kid_out.csv", kids)]
    # The bytes are what its last writer left; an earlier writer, and a Cell
    # that wrote another file, bind nothing.
    assert _bound(entries["kid-1"]) == []
    assert _bound(entries["kid-2"]) == []


def test_a_frame_outside_the_session_tree_binds_nothing(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["a.csv"])
    other_root = store.new_frame(kind="turn", status="ready")
    other_child = _delegation(store, parent=other_root)

    def under(frame, text):
        return _version(
            store,
            tmp_path,
            root,
            filename="a.csv",
            text=text,
            cell_id="root-1",
            frame_id=frame,
        )

    # A frame of another session cannot produce into this one at all; a
    # frame id the store does not know is recorded, and binds nothing.
    for frame in (other_root, other_child):
        with pytest.raises(ValueError, match="conflicts with producer frame"):
            under(frame, "other")
    under("no-such-frame", "unknown")

    assert _bound(_entries(store, root)["root-1"]) == []


def _kids(store, tmp_path, wrote, *, unlisted=()):
    """A sub-agent whose Cells each wrote one file, swept and frozen as the
    default capture does; returns its frame and the version of each file."""
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=list(wrote.values()))
    child = _delegation(store, parent=root)
    saved = {}
    for cell, name in wrote.items():
        _child_cell(
            store, child, cell, files_written=[] if cell in unlisted else [name]
        )
        saved[cell] = _version(
            store,
            tmp_path,
            root,
            filename=name,
            text=cell,
            cell_id="root-1",
            frame_id=child,
        )
        backfill_version_snapshot(
            store, tmp_path, saved[cell], name, data=cell.encode()
        )
    return child, saved


def _renamed(store, version_id, filename):
    """What renaming a file in the workbench does to the record: the live file
    moves, and every version takes its new name and path."""
    time.sleep(0.002)  # the record keeps milliseconds
    row = store.version_meta(version_id)
    old = Path(row["path"])
    store.move_artifact(
        row["artifact_id"],
        filename,
        old_path=str(old),
        new_path=str(old.with_name(Path(filename).name)),
    )


def test_a_renamed_file_stays_with_the_cell_that_wrote_it(tmp_path):
    """The sub-agent's Cells wrote it under its old name, which by now may be
    another file's."""
    store = _store()
    deep = "results_by_dose/" * 14  # a copy's name is cut at 200 bytes
    wrote = {
        "kid-1": "fig1.png",
        "kid-2": "fig2.png",
        "kid-3": "d/图.png",
        "kid-4": deep + "a.png",
        "kid-5": deep + "b.png",
    }
    child, saved = _kids(store, tmp_path, wrote)

    since = {
        "kid-1": "old.png",
        "kid-2": "fig1.png",
        "kid-3": "d/fig.png",
        "kid-4": deep + "old.png",
        "kid-5": deep + "a.png",
    }
    for now in (wrote, since):
        if now is since:
            for cell, name in now.items():
                _renamed(store, saved[cell], name)
        entries = _entries(store, child)
        assert {cell: _bound(entries[cell]) for cell in wrote} == {
            cell: [(name, saved[cell])] for cell, name in now.items()
        }


def test_two_files_whose_copies_have_one_name_are_told_apart_until_a_rename(tmp_path):
    store = _store()
    wrote = {"kid-1": "剂量.png", "kid-2": "生存.png"}  # both copied as "<id>___.png"
    child, saved = _kids(store, tmp_path, wrote)
    entries = _entries(store, child)
    assert {cell: _bound(entries[cell]) for cell in wrote} == {
        cell: [(name, saved[cell])] for cell, name in wrote.items()
    }

    # Nothing on record says which of the two this one was; the other has not
    # changed since it was saved, so its name of today is the one it had.
    _renamed(store, saved["kid-1"], "旧.png")
    entries = _entries(store, child)
    assert _bound(entries["kid-1"]) == []
    assert _bound(entries["kid-2"]) == [("生存.png", saved["kid-2"])]

    # Now it has the name the first one was written under.
    _renamed(store, saved["kid-2"], "剂量.png")
    entries = _entries(store, child)
    assert _bound(entries["kid-1"]) == _bound(entries["kid-2"]) == []


def test_files_whose_copies_have_one_name_stay_bound_when_they_are_starred(tmp_path):
    """A star changes the record as a rename does, but every name they were
    written under is still a file's."""
    store = _store()
    wrote = {"kid-1": "剂量.png", "kid-2": "生存.png"}
    child, saved = _kids(store, tmp_path, wrote)
    time.sleep(0.002)  # the record keeps milliseconds
    for version_id in saved.values():
        store.set_priority(store.version_meta(version_id)["artifact_id"], 1)

    entries = _entries(store, child)
    assert {cell: _bound(entries[cell]) for cell in wrote} == {
        cell: [(name, saved[cell])] for cell, name in wrote.items()
    }


def test_a_copy_that_fits_no_written_name_is_not_bound_by_the_name_of_today(tmp_path):
    """A Cell's list of written files is cut at 256, so a name can be missing."""
    store = _store()
    wrote = {"kid-1": "fit.png", "kid-2": "gone.png"}
    child, saved = _kids(store, tmp_path, wrote, unlisted={"kid-2"})
    _renamed(store, saved["kid-1"], "old.png")
    _renamed(store, saved["kid-2"], "fit.png")

    entries = _entries(store, child)
    assert _bound(entries["kid-1"]) == [("old.png", saved["kid-1"])]
    assert _bound(entries["kid-2"]) == []


def test_a_file_the_parent_kept_or_a_sibling_wrote_is_not_the_childs(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["shared.csv", "b.csv"])
    child = _delegation(store, parent=root)
    sibling = _delegation(store, parent=root, name="sib")
    _child_cell(store, child, "kid-1", files_written=["shared.csv", "b.csv"])
    _child_cell(store, sibling, "sib-1", files_written=["b.csv"])
    # Two children wrote shared.csv, so H-76 left it with the parent; b.csv
    # is what the sibling left.
    _version(
        store,
        tmp_path,
        root,
        filename="shared.csv",
        text="s",
        cell_id="root-1",
        frame_id=root,
    )
    siblings = _version(
        store,
        tmp_path,
        root,
        filename="b.csv",
        text="b",
        cell_id="root-1",
        frame_id=sibling,
    )

    assert _bound(_entries(store, child)["kid-1"]) == []
    assert _bound(_entries(store, sibling)["sib-1"]) == [("b.csv", siblings)]


def test_a_version_a_child_cell_produced_itself_is_not_bound_twice(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    child = _delegation(store, parent=root)
    _child_cell(store, child, "kid-1", files_written=["f.csv"])
    _child_cell(store, child, "kid-2", files_written=["f.csv"])
    # The child's own capture (trusted delivery) named kid-1 as the producer.
    own = _version(
        store,
        tmp_path,
        root,
        filename="f.csv",
        text="f",
        cell_id="kid-1",
        frame_id=child,
    )

    entries = _entries(store, child)
    assert _bound(entries["kid-1"]) == [("f.csv", own)]
    assert _bound(entries["kid-2"]) == []


def test_a_session_of_its_own_never_joins_by_name(tmp_path):
    # Only a delegated frame has files an ancestor registered for it. In a
    # Session, a version another Cell produced (one on another branch, say)
    # is not this Cell's because this Cell wrote a file of the same name.
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["plot.txt"])
    _version(
        store,
        tmp_path,
        root,
        filename="plot.txt",
        text="p",
        cell_id="a-cell-not-shown",
        frame_id=root,
    )

    assert _bound(_entries(store, root)["root-1"]) == []


def test_two_levels_down_binds_at_the_root_and_at_the_writer(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["deep.csv"])
    child = _delegation(store, parent=root)
    _child_cell(store, child, "kid-1", code="host.delegate(more)")
    grandchild = _delegation(store, parent=child, depth=2, name="grandkid")
    _child_cell(store, grandchild, "grand-1", files_written=["deep.csv"])
    deep = _version(
        store,
        tmp_path,
        root,
        filename="deep.csv",
        text="d",
        cell_id="root-1",
        frame_id=grandchild,
    )

    assert _bound(_entries(store, root)["root-1"]) == [("deep.csv", deep)]
    assert _bound(_entries(store, grandchild)["grand-1"]) == [("deep.csv", deep)]
    assert _bound(_entries(store, child)["kid-1"]) == []


def test_the_sources_manifest_links_both_cells_to_the_version(tmp_path):
    store = _store()
    root = store.new_frame(kind="turn", status="ready")
    _root_cell(store, root, "root-1", index=1, files_written=["kid_out.csv"])
    child = _delegation(store, parent=root)
    _child_cell(store, child, "kid-1", files_written=["kid_out.csv"])
    kids = _version(
        store,
        tmp_path,
        root,
        filename="kid_out.csv",
        text="a,b\n1,2\n",
        cell_id="root-1",
        frame_id=child,
    )
    _version(
        store,
        tmp_path,
        root,
        filename="kid_out.csv",
        text="elsewhere",
        cell_id="root-1",
        frame_id="no-such-frame",
    )

    frames = ExecutionSourcesService(store).projection(root)["frames"]
    linked = {
        cell["id"]: cell["artifacts"] for frame in frames for cell in frame["cells"]
    }
    assert linked == {"root-1": [kids], "kid-1": [kids]}
    assert json.dumps(frames)  # still a plain JSON projection
