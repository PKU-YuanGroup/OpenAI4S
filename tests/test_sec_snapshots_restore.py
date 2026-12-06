"""A restore or materialize never writes through a link inside the destination.

`WorkspaceCAS.restore` (revert, branch switch, recovery) and `materialize`
(fork, a child's scratch) checked that each destination resolved inside the
workspace and then handed the no-follow writer the *resolved* path. A link
whose target is also inside the workspace passed the check, and the write
went where the link led: with `a -> b` the tree's `a/x` landed in `b/x` and
the restore still reported `applied`; with a file link `a -> c` an untracked
`c` was overwritten; a file the restore deletes, swapped for a link after
the preview, took the link's target with it. The writer and the remover now
get the path as the tree names it, so a link above a file stops the write
and a link at the file's own name is replaced, never followed.

Oracle (`_check`): nothing outside the destination changes; a regular file
whose bytes changed is a path of the tree and holds the tree's bytes for
that path; and a run that did not refuse leaves every path of the tree as a
regular file, reached without a link, holding the tree's bytes.
"""

from __future__ import annotations

import itertools
import os
import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.storage.snapshots import WorkspaceCAS

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")

# A refusal is an exception before or instead of a write. RuntimeError is
# what ``Path.resolve`` raises for a link loop on Python 3.11 and 3.12.
_REFUSALS = (OSError, ValueError, RuntimeError)

Image = dict[str, tuple[str, object]]


def _tree_bytes(relative: str) -> bytes:
    return b"tree " + relative.encode()


def _image(root: Path) -> Image:
    """Every entry below ``root``, read without following a link."""

    image: Image = {}

    def walk(folder: str, prefix: str) -> None:
        with os.scandir(folder) as entries:
            for entry in entries:
                key = prefix + entry.name
                if entry.is_symlink():
                    image[key] = ("link", os.readlink(entry.path))
                elif entry.is_dir(follow_symlinks=False):
                    image[key] = ("dir", None)
                    walk(entry.path, key + "/")
                else:
                    with open(entry.path, "rb") as handle:
                        image[key] = ("file", handle.read())

    walk(os.fspath(root), "")
    return image


def _capture(cas: WorkspaceCAS, source: Path, paths: list[str]) -> str:
    source.mkdir(parents=True)
    for relative in paths:
        (source / relative).parent.mkdir(parents=True, exist_ok=True)
        (source / relative).write_bytes(_tree_bytes(relative))
    return cas.capture(source)["tree_id"]


def _run(cas: WorkspaceCAS, tree_id: str, dest: Path, operation: str) -> bool:
    """Run the operation; True when it refused."""

    try:
        if operation == "materialize":
            cas.materialize(tree_id, dest)
            return False
        result = cas.restore(tree_id, dest)
    except _REFUSALS:
        return True
    assert result["applied"] is True
    return False


def _check(
    paths: list[str], before: Image, after: Image, refused: bool, label: object
) -> None:
    for key, value in after.items():
        if value[0] == "file" and before.get(key) != value:
            assert key in paths and value[1] == _tree_bytes(key), (
                "a write landed on a file the tree does not name",
                label,
                key,
                value,
            )
    if not refused:
        for key in paths:
            assert after.get(key) == ("file", _tree_bytes(key)), (
                "reported done, but the tree's file is not there as a plain file",
                label,
                key,
                after.get(key),
            )


def test_repro_a_folder_link_inside_the_workspace_is_not_written_through(tmp_path):
    cas = WorkspaceCAS(tmp_path / "cas")
    tree_id = _capture(cas, tmp_path / "source", ["a/x", "b/x"])
    dest = tmp_path / "dest"
    (dest / "b").mkdir(parents=True)
    os.symlink("b", dest / "a")
    before = _image(dest)

    refused = _run(cas, tree_id, dest, "restore")

    after = _image(dest)
    _check(["a/x", "b/x"], before, after, refused, "repro")
    assert after["a"] == ("link", "b") or after.get("a/x") == ("file", b"tree a/x")


def test_repro_a_file_link_does_not_overwrite_an_untracked_file(tmp_path):
    cas = WorkspaceCAS(tmp_path / "cas")
    tree_id = _capture(cas, tmp_path / "source", ["a"])
    for operation in ("restore", "materialize"):
        dest = tmp_path / operation
        dest.mkdir()
        (dest / "c").write_bytes(b"untracked")
        os.symlink("c", dest / "a")
        before = _image(dest)

        refused = _run(cas, tree_id, dest, operation)

        after = _image(dest)
        _check(["a"], before, after, refused, operation)
        assert after["c"] == ("file", b"untracked"), operation


_KINDS = (
    "absent",
    "folder",
    "file",
    "link-other",
    "link-untracked-file",
    "link-untracked-folder",
    "link-outside",
)
_LINK_KINDS = {kind for kind in _KINDS if kind.startswith("link")}


def _sweep_trees() -> list[list[str]]:
    trees = []
    for a_slot, b_slot in itertools.product((None, "a", "a/x"), (None, "b", "b/x")):
        chosen = [item for item in (a_slot, b_slot) if item is not None]
        if chosen:
            trees.append(chosen)
    return trees


def _plant(dest: Path, name: str, kind: str, outside: Path) -> None:
    other = "b" if name == "a" else "a"
    target = dest / name
    if kind == "folder":
        target.mkdir()
        (target / "x").write_bytes(b"planted " + name.encode())
    elif kind == "file":
        target.write_bytes(b"planted " + name.encode())
    elif kind == "link-other":
        os.symlink(other, target)
    elif kind == "link-untracked-file":
        os.symlink("c", target)
    elif kind == "link-untracked-folder":
        os.symlink("d", target)
    elif kind == "link-outside":
        os.symlink(outside, target)


def test_sweep_every_destination_state_of_two_names(tmp_path):
    """8 trees over {a, b, a/x, b/x} x 7 states of ``a`` x 7 of ``b`` x 2 ops."""

    cas = WorkspaceCAS(tmp_path / "cas")
    trees = _sweep_trees()
    assert len(trees) == 8
    tree_ids = [
        _capture(cas, tmp_path / "source" / str(number), paths)
        for number, paths in enumerate(trees)
    ]
    runs = 0
    for paths, tree_id in zip(trees, tree_ids):
        for kind_a, kind_b in itertools.product(_KINDS, repeat=2):
            for operation in ("restore", "materialize"):
                run = tmp_path / f"r{runs}"
                outside = run / "outside"
                outside.mkdir(parents=True)
                (outside / "x").write_bytes(b"outside")
                dest = run / "dest"
                dest.mkdir()
                (dest / "c").write_bytes(b"untracked c")
                (dest / "d").mkdir()
                (dest / "d" / "x").write_bytes(b"untracked d/x")
                _plant(dest, "a", kind_a, outside)
                _plant(dest, "b", kind_b, outside)
                before, outside_before = _image(dest), _image(outside)

                refused = _run(cas, tree_id, dest, operation)

                label = (paths, kind_a, kind_b, operation)
                assert _image(outside) == outside_before, label
                _check(paths, before, _image(dest), refused, label)
                if not {kind_a, kind_b} & _LINK_KINDS:
                    # Without a link, only a file where the tree needs a
                    # folder, or a folder where it needs a file, stops it.
                    blocked = any(
                        (kind == "file" and f"{name}/x" in paths)
                        or (kind == "folder" and name in paths)
                        for name, kind in (("a", kind_a), ("b", kind_b))
                    )
                    assert refused == blocked, label
                runs += 1
    assert runs == 8 * 49 * 2


_NAMES = st.sampled_from(("a", "b", "c"))
_PATHS = st.lists(_NAMES, min_size=1, max_size=3).map("/".join)


def _consistent(drawn: list[str]) -> list[str]:
    kept: list[str] = []
    for path in drawn:
        if all(
            path != other
            and not path.startswith(other + "/")
            and not other.startswith(path + "/")
            for other in kept
        ):
            kept.append(path)
    return kept


def _plant_path(dest: Path, outside: Path, relative: str, kind: str, to: str) -> None:
    """Plant one entry, through real folders only; skip it when it cannot be."""

    parts = relative.split("/")
    folder = dest
    for part in parts[:-1]:
        folder = folder / part
        if os.path.islink(folder) or (
            os.path.lexists(folder) and not os.path.isdir(folder)
        ):
            return
        if not os.path.lexists(folder):
            os.mkdir(folder)
    target = folder / parts[-1]
    if os.path.lexists(target):
        return
    if kind == "folder":
        os.mkdir(target)
    elif kind == "file":
        target.write_bytes(b"planted " + relative.encode())
    else:
        aim = outside if to == "OUTSIDE" else dest / to
        os.symlink(os.path.relpath(aim, folder), target)


@given(
    tree=st.lists(_PATHS, min_size=1, max_size=4).map(_consistent),
    plants=st.lists(
        st.tuples(
            _PATHS,
            st.sampled_from(("folder", "file", "link")),
            st.one_of(_PATHS, st.just("OUTSIDE")),
        ),
        max_size=6,
    ),
    operation=st.sampled_from(("restore", "materialize")),
)
def test_property_no_write_lands_through_a_link(tree, plants, operation):
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        cas = WorkspaceCAS(root / "cas")
        tree_id = _capture(cas, root / "source", tree)
        outside = root / "outside"
        outside.mkdir()
        (outside / "a").write_bytes(b"outside")
        dest = root / "dest"
        dest.mkdir()
        for relative, kind, to in plants:
            _plant_path(dest, outside, relative, kind, to)
        before, outside_before = _image(dest), _image(outside)

        refused = _run(cas, tree_id, dest, operation)

        assert _image(outside) == outside_before
        _check(tree, before, _image(dest), refused, (tree, plants, operation))


def test_a_file_swapped_for_a_link_after_the_preview_deletes_only_the_link(tmp_path):
    """The delete takes the name the tree gave, not where a new link leads."""

    cas = WorkspaceCAS(tmp_path / "cas")
    baseline = _capture(cas, tmp_path / "baseline", ["a", "keep"])
    target = _capture(cas, tmp_path / "target", ["keep"])
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "a").write_bytes(_tree_bytes("a"))
    (dest / "keep").write_bytes(_tree_bytes("keep"))
    (dest / "c").write_bytes(b"untracked")

    swapped: list[bool] = []

    def preview_then_swap(*args, **kwargs):
        preview = WorkspaceCAS.preview_restore(cas, *args, **kwargs)
        os.unlink(dest / "a")
        os.symlink("c", dest / "a")
        swapped.append(True)
        return preview

    cas.preview_restore = preview_then_swap  # type: ignore[method-assign]
    try:
        cas.restore(target, dest, baseline_tree_id=baseline)
    except _REFUSALS:
        pass

    assert swapped == [True], "the swap did not run; the test proves nothing"
    assert (dest / "c").read_bytes() == b"untracked"
    assert not os.path.lexists(dest / "a") or os.path.islink(dest / "a")


def test_a_folder_swapped_for_a_link_after_the_preview_is_not_written_through(
    tmp_path,
):
    cas = WorkspaceCAS(tmp_path / "cas")
    target = _capture(cas, tmp_path / "target", ["a/x"])
    dest = tmp_path / "dest"
    (dest / "a").mkdir(parents=True)
    (dest / "a" / "x").write_bytes(b"old")
    (dest / "b").mkdir()
    (dest / "b" / "x").write_bytes(b"untracked")

    swapped: list[bool] = []

    def preview_then_swap(*args, **kwargs):
        preview = WorkspaceCAS.preview_restore(cas, *args, **kwargs)
        os.rename(dest / "a", dest / "a.moved")
        os.symlink("b", dest / "a")
        swapped.append(True)
        return preview

    cas.preview_restore = preview_then_swap  # type: ignore[method-assign]
    try:
        result = cas.restore(target, dest)
    except _REFUSALS:
        result = None

    assert swapped == [True], "the swap did not run; the test proves nothing"
    assert (dest / "b" / "x").read_bytes() == b"untracked"
    if result is not None:
        assert (dest / "a" / "x").read_bytes() == _tree_bytes("a/x")
        assert not os.path.islink(dest / "a")
