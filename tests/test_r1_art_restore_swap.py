"""R1-ART-16: a checkpoint restore never writes or deletes through a swapped folder.

`WorkspaceCAS.restore` (revert, branch switch, recovery) and `materialize`
(fork, a child's scratch) checked that each destination resolved inside the
workspace and then wrote it by name: `tempfile.mkstemp(dir=parent)` and
`os.replace(temp, path)`, or `path.unlink()`. A Cell process still running
could swap a folder above the file for a link to anywhere between that check
and the write, and the daemon (outside the kernel sandbox) then replaced or
deleted a file there. Each destination is now written or removed inside its
folder opened without following a link and held, so the swap only moves the
folder the daemon already holds.

How the tests force the interleaving: ``os.open`` / ``os.unlink`` are
wrapped so the swap runs inside the call that creates the temporary file (or
removes the file), just before the real call; the resolve-and-contain check
ran earlier and saw an ordinary folder. Each test asserts the swap ran.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from openai4s.storage.snapshots import WorkspaceCAS

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")


def _setup(tmp_path: Path) -> tuple[WorkspaceCAS, Path, Path]:
    cas = WorkspaceCAS(tmp_path / "cas")
    workspace = tmp_path / "ws"
    (workspace / "data").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    return cas, workspace, outside


def _swap_folder(workspace: Path, outside: Path) -> None:
    os.rename(workspace / "data", workspace / "data.moved")
    os.symlink(outside, workspace / "data")


def _swap_inside(monkeypatch, name: str, call: str, swap) -> list[bool]:
    """Run ``swap`` inside the first ``os.<call>`` whose name starts with ``name``."""

    fired: list[bool] = []
    real = getattr(os, call)

    def hooked(target, *args, **kwargs):
        if not fired and os.path.basename(os.fspath(target)).startswith(name):
            fired.append(True)
            swap()
        return real(target, *args, **kwargs)

    monkeypatch.setattr(os, call, hooked)
    return fired


def test_a_restored_file_is_not_written_through_a_swapped_folder(tmp_path, monkeypatch):
    cas, workspace, outside = _setup(tmp_path)
    (workspace / "data" / "result.csv").write_text("v1", encoding="utf-8")
    checkpoint = cas.capture(workspace)
    (workspace / "data" / "result.csv").write_text("v2 local", encoding="utf-8")
    (outside / "result.csv").write_text("keep me", encoding="utf-8")

    fired = _swap_inside(
        monkeypatch, ".result.csv.", "open", lambda: _swap_folder(workspace, outside)
    )
    try:
        cas.restore(checkpoint["tree_id"], workspace)
    except OSError:
        pass  # refusing is fine; writing outside is not

    assert fired, "the swap did not run; the test proves nothing"
    assert (outside / "result.csv").read_text(encoding="utf-8") == "keep me"
    assert sorted(p.name for p in outside.iterdir()) == ["result.csv"]


def test_a_file_the_restore_deletes_is_not_deleted_through_a_swapped_folder(
    tmp_path, monkeypatch
):
    cas, workspace, outside = _setup(tmp_path)
    (workspace / "data" / "old.csv").write_text("old", encoding="utf-8")
    baseline = cas.capture(workspace)
    (workspace / "data" / "old.csv").unlink()
    (workspace / "data" / "keep.csv").write_text("k", encoding="utf-8")
    target = cas.capture(workspace)
    (workspace / "data" / "keep.csv").unlink()
    (workspace / "data" / "old.csv").write_text("old", encoding="utf-8")
    (outside / "old.csv").write_text("keep me", encoding="utf-8")

    fired = _swap_inside(
        monkeypatch, "old.csv", "unlink", lambda: _swap_folder(workspace, outside)
    )
    try:
        cas.restore(target["tree_id"], workspace, baseline_tree_id=baseline["tree_id"])
    except OSError:
        pass

    assert fired, "the swap did not run; the test proves nothing"
    assert (outside / "old.csv").read_text(encoding="utf-8") == "keep me"


def test_materialize_is_not_written_through_a_swapped_folder(tmp_path, monkeypatch):
    cas, workspace, outside = _setup(tmp_path)
    (workspace / "data" / "result.csv").write_text("v1", encoding="utf-8")
    tree = cas.capture(workspace)
    child = tmp_path / "child"
    (child / "data").mkdir(parents=True)
    (outside / "result.csv").write_text("keep me", encoding="utf-8")

    fired = _swap_inside(
        monkeypatch, ".result.csv.", "open", lambda: _swap_folder(child, outside)
    )
    try:
        cas.materialize(tree["tree_id"], child)
    except OSError:
        pass

    assert fired, "the swap did not run; the test proves nothing"
    assert (outside / "result.csv").read_text(encoding="utf-8") == "keep me"
    assert sorted(p.name for p in outside.iterdir()) == ["result.csv"]


def test_a_restore_without_a_swap_still_writes_creates_and_deletes(tmp_path):
    cas, workspace, _outside = _setup(tmp_path)
    (workspace / "data" / "result.csv").write_text("v1", encoding="utf-8")
    (workspace / "data" / "old.csv").write_text("old", encoding="utf-8")
    baseline = cas.capture(workspace)
    (workspace / "data" / "old.csv").unlink()
    (workspace / "new" / "deep").mkdir(parents=True)
    (workspace / "new" / "deep" / "made.txt").write_text("m", encoding="utf-8")
    target = cas.capture(workspace)
    # Put the workspace back to the baseline, then restore the target.
    (workspace / "data" / "old.csv").write_text("old", encoding="utf-8")
    (workspace / "new" / "deep" / "made.txt").unlink()
    (workspace / "new" / "deep").rmdir()
    (workspace / "new").rmdir()
    (workspace / "data" / "result.csv").write_text("v1", encoding="utf-8")

    result = cas.restore(
        target["tree_id"], workspace, baseline_tree_id=baseline["tree_id"]
    )

    assert result["applied"] is True
    assert not (workspace / "data" / "old.csv").exists()
    assert (workspace / "new" / "deep" / "made.txt").read_text() == "m"
    assert sorted(p.name for p in (workspace / "data").iterdir()) == ["result.csv"]
