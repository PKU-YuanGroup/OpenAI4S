"""A child's output is copied into the parent workspace without following a link.

`materialize_outputs_into_parent` (the parent's `materialize_child`) resolved
each output path, checked it was inside the parent workspace, and then wrote
the resolved path by name: `write_bytes` to a temporary file beside it and
`os.replace`. A Cell in the parent's kernel could make a link in the
workspace and have the daemon write where it led (`results -> other` put a
child's `results/out.txt` over `other/out.txt`), or swap a folder for a
link to anywhere between the check and the write and have the daemon,
outside the kernel's sandbox, write a file there. The write now goes
through folders opened below the workspace without following a link and
held (`fsprobe.write_file_nofollow`, as checkpoint restore does since
R1-ART-16), by the path as the output names it.

Oracle (`_check`): nothing outside the workspace changes; a regular file
whose bytes changed is the output's path holding the output's bytes; and
an output reported as written is a plain file there with those bytes.
"""

from __future__ import annotations

import hashlib
import itertools
import os
from pathlib import Path

import pytest

from openai4s.agent.delegation_workspace import materialize_outputs_into_parent

pytestmark = pytest.mark.skipif(not hasattr(os, "symlink"), reason="needs symlinks")

_DATA = b"child output"
_REFUSALS = (OSError, ValueError, RuntimeError)


def _image(root: Path) -> dict[str, tuple[str, object]]:
    image: dict[str, tuple[str, object]] = {}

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


def _ref(tmp_path: Path, relative: str) -> dict[str, str]:
    durable = tmp_path / "durable.bin"
    durable.write_bytes(_DATA)
    return {
        "path": relative,
        "durable_path": str(durable),
        "checksum": hashlib.sha256(_DATA).hexdigest(),
    }


def _materialize(parent: Path, ref: dict[str, str]) -> list[str] | None:
    try:
        result = materialize_outputs_into_parent(
            parent_workspace=parent, artifact_refs=[ref]
        )
    except _REFUSALS:
        return None
    return result["written"]


def _check(relative, before, after, written, label) -> None:
    for key, value in after.items():
        if value[0] == "file" and before.get(key) != value:
            assert key == relative and value[1] == _DATA, (
                "a write landed on a file the output does not name",
                label,
                key,
                value,
            )
    if written:
        assert written == [relative], label
        assert after.get(relative) == ("file", _DATA), (
            "reported written, but the output is not there as a plain file",
            label,
            after.get(relative),
        )


def test_repro_a_folder_link_inside_the_workspace_is_not_written_through(tmp_path):
    parent = tmp_path / "parent"
    (parent / "other").mkdir(parents=True)
    (parent / "other" / "out.txt").write_bytes(b"untracked")
    os.symlink("other", parent / "results")
    before = _image(parent)

    written = _materialize(parent, _ref(tmp_path, "results/out.txt"))

    _check("results/out.txt", before, _image(parent), written, "repro")
    assert (parent / "other" / "out.txt").read_bytes() == b"untracked"


def test_a_folder_swapped_for_an_outside_link_after_the_check_is_not_written(
    tmp_path, monkeypatch
):
    parent = tmp_path / "parent"
    (parent / "results").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "out.txt").write_bytes(b"keep me")

    real_resolve = Path.resolve
    swapped: list[bool] = []

    def resolve_then_swap(self, *args, **kwargs):
        resolved = real_resolve(self, *args, **kwargs)
        if self.name == "out.txt" and not swapped:
            os.rename(parent / "results", parent / "results.moved")
            os.symlink(outside, parent / "results")
            swapped.append(True)
        return resolved

    monkeypatch.setattr(Path, "resolve", resolve_then_swap)
    _materialize(parent, _ref(tmp_path, "results/out.txt"))
    monkeypatch.undo()

    assert swapped == [True], "the swap did not run; the test proves nothing"
    assert (outside / "out.txt").read_bytes() == b"keep me"
    assert sorted(path.name for path in outside.iterdir()) == ["out.txt"]


_NAME_KINDS = ("absent", "file", "link-tracked", "link-outside", "link-folder")
_FOLDER_KINDS = ("absent", "folder", "link-inside", "link-outside", "file")


def _plant(parent: Path, outside: Path, name_kind: str, folder_kind: str) -> None:
    (parent / "keep.txt").write_bytes(b"untracked keep")
    (parent / "other").mkdir()
    (parent / "other" / "out.txt").write_bytes(b"untracked other")
    results = parent / "results"
    if folder_kind == "folder":
        results.mkdir()
    elif folder_kind == "link-inside":
        os.symlink("other", results)
    elif folder_kind == "link-outside":
        os.symlink(outside, results)
    elif folder_kind == "file":
        results.write_bytes(b"untracked results")
    for folder in (parent, results):
        if not (folder.is_dir() and not folder.is_symlink()):
            continue
        name = folder / "out.txt"
        hop = "" if folder == parent else "../"
        if name_kind == "file":
            name.write_bytes(b"old out")
        elif name_kind == "link-tracked":
            os.symlink(hop + "keep.txt", name)
        elif name_kind == "link-outside":
            os.symlink(outside / "out.txt", name)
        elif name_kind == "link-folder":
            os.symlink(hop + "other", name)


def test_sweep_every_state_of_the_output_name_and_its_folder(tmp_path):
    """2 output paths x 5 states of the name x 5 of its folder (50 runs)."""

    runs = 0
    for relative, name_kind, folder_kind in itertools.product(
        ("out.txt", "results/out.txt"), _NAME_KINDS, _FOLDER_KINDS
    ):
        run = tmp_path / f"r{runs}"
        outside = run / "outside"
        outside.mkdir(parents=True)
        (outside / "out.txt").write_bytes(b"outside")
        parent = run / "parent"
        parent.mkdir()
        _plant(parent, outside, name_kind, folder_kind)
        before, outside_before = _image(parent), _image(outside)

        written = _materialize(parent, _ref(run, relative))

        label = (relative, name_kind, folder_kind)
        assert _image(outside) == outside_before, label
        _check(relative, before, _image(parent), written, label)
        plain = name_kind in ("absent", "file") and (
            relative == "out.txt" or folder_kind in ("absent", "folder")
        )
        if plain:
            assert written == [relative], label
        runs += 1
    assert runs == 50
