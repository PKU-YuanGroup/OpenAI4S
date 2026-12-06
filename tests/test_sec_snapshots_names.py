"""On POSIX a backslash is an ordinary character of a workspace file name.

`WorkspaceCAS` read every backslash in a captured name as a folder
separator. A file named `..\\x` made the whole capture raise (no checkpoint
of that workspace, and no session export), `x\\y` beside a folder `x`
holding `y` raised "duplicate snapshot path", and `a\\b` came back from a
restore as a folder `a` holding `b`. Capture, the manifests this CAS
stores and restore now keep the name as the file system gave it; only a
manifest imported from elsewhere (`put_tree`, as a session package import
calls it) still reads a backslash as a separator. A session package leaves
such a name out, as it is not portable, and lists it in the tree's
`skipped`.

Oracle: the set of regular files (relative path, bytes, mode) under the
workspace equals the set under every materialize or restore of its
capture, names compared exactly.
"""

from __future__ import annotations

import itertools
import json
import os
import stat
import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.storage.snapshots import WorkspaceCAS, _canonical_json, _digest

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file names")

Files = dict[str, tuple[bytes, int]]


def _files(root: Path) -> Files:
    found: Files = {}
    for directory, _dirnames, filenames in os.walk(root):
        rel = os.path.relpath(directory, root)
        prefix = "" if rel == "." else rel + "/"
        for name in filenames:
            info = os.lstat(os.path.join(directory, name))
            if stat.S_ISREG(info.st_mode):
                with open(os.path.join(directory, name), "rb") as handle:
                    found[prefix + name] = (handle.read(), stat.S_IMODE(info.st_mode))
    return found


def _plant(root: Path, paths: list[str]) -> Files:
    for relative in paths:
        target = root.joinpath(*relative.split("/"))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"bytes of " + relative.encode())
        os.chmod(target, 0o640)
    return {relative: (b"bytes of " + relative.encode(), 0o640) for relative in paths}


def _round_trip(cas: WorkspaceCAS, scratch: Path, paths: list[str]) -> None:
    workspace = scratch / "workspace"
    workspace.mkdir()
    expected = _plant(workspace, paths)
    assert _files(workspace) == expected, "the planted workspace is not the domain"

    tree = cas.capture(workspace)

    assert sorted(entry["path"] for entry in tree["entries"]) == sorted(paths)
    materialized = scratch / "materialized"
    cas.materialize(tree["tree_id"], materialized)
    assert _files(materialized) == expected, paths
    restored = scratch / "restored"
    restored.mkdir()
    assert cas.restore(tree["tree_id"], restored)["applied"] is True
    assert _files(restored) == expected, paths


@pytest.mark.parametrize(
    "paths",
    [["ok.txt", "..\\x"], ["ok.txt", "x\\y", "x/y"], ["ok.txt", "a\\b"]],
    ids=["dotdot-backslash", "beside-its-folder-twin", "a-backslash-b"],
)
def test_repro_a_backslash_name_round_trips_as_itself(tmp_path, paths):
    _round_trip(WorkspaceCAS(tmp_path / "cas"), tmp_path, paths)


def _components() -> list[str]:
    names = [
        "".join(letters)
        for size in (1, 2, 3)
        for letters in itertools.product("a\\.", repeat=size)
    ]
    return [name for name in names if name not in {".", ".."}]


def _twin(name: str) -> str | None:
    """The path a reader of backslash as a separator would make of ``name``."""

    parts = name.replace("\\", "/").split("/")
    if "\\" not in name or any(part in {"", ".", ".."} for part in parts):
        return None
    return "/".join(parts)


def test_sweep_every_short_name_over_a_backslash_and_dots(tmp_path):
    """37 names over {a, \\, .} of length 1-3, at the root and one folder down,
    each beside its folder twin when it has one (``a\\a`` beside ``a/a``)."""

    cas = WorkspaceCAS(tmp_path / "cas")
    names = _components()
    assert len(names) == 37
    runs = twins = 0
    for name in names:
        for prefix in ("", "d/"):
            paths = [prefix + name]
            twin = _twin(name)
            if twin is not None:
                paths.append(prefix + twin)
                twins += 1
            scratch = tmp_path / f"r{runs}"
            scratch.mkdir()
            _round_trip(cas, scratch, paths)
            runs += 1
    assert (runs, twins) == (74, 2)


_PART = st.text(alphabet="a\\.", min_size=1, max_size=4).filter(
    lambda part: part not in {".", ".."}
)


def _consistent(drawn: list[list[str]]) -> list[str]:
    kept: list[str] = []
    for parts in drawn:
        path = "/".join(parts)
        if all(
            path != other
            and not path.startswith(other + "/")
            and not other.startswith(path + "/")
            for other in kept
        ):
            kept.append(path)
    return kept


@given(
    paths=st.lists(st.lists(_PART, min_size=1, max_size=3), min_size=1, max_size=4).map(
        _consistent
    )
)
def test_property_every_name_round_trips_as_itself(paths):
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch)
        _round_trip(WorkspaceCAS(root / "cas"), root, paths)


def test_a_manifest_stored_before_this_change_still_loads_and_restores(tmp_path):
    """A stored manifest only ever held ``/`` separators: it loads unchanged."""

    root = tmp_path / "cas"
    cas = WorkspaceCAS(root)
    entries = []
    for relative in ("a/b", "c", "d/e/f"):
        data = b"stored " + relative.encode()
        entries.append(
            {
                "path": relative,
                "blob": cas.put_blob(data),
                "size": len(data),
                "mode": 420,
            }
        )
    body = {"version": 1, "entries": entries, "skipped": []}
    tree_id = _digest(_canonical_json(body))
    manifest = cas.trees_dir / f"{tree_id}.json"
    manifest.write_bytes(_canonical_json({**body, "tree_id": tree_id}))

    fresh = WorkspaceCAS(root)
    assert fresh.get_tree(tree_id)["entries"] == entries
    dest = tmp_path / "dest"
    dest.mkdir()
    assert fresh.restore(tree_id, dest)["applied"] is True
    assert _files(dest) == {
        relative: (b"stored " + relative.encode(), 0o644)
        for relative in ("a/b", "c", "d/e/f")
    }


def test_an_imported_manifest_still_reads_a_backslash_as_a_separator(tmp_path):
    cas = WorkspaceCAS(tmp_path / "cas")
    blob = cas.put_blob(b"x")

    imported = cas.put_tree([{"path": "a\\b", "blob": blob, "size": 1}])

    assert [entry["path"] for entry in imported["entries"]] == ["a/b"]
    with pytest.raises(ValueError):
        cas.put_tree([{"path": "..\\x", "blob": blob, "size": 1}])
    with pytest.raises(ValueError):
        cas.put_tree(
            [
                {"path": "x\\y", "blob": blob, "size": 1},
                {"path": "x/y", "blob": blob, "size": 1},
            ]
        )


def test_a_session_package_leaves_a_backslash_name_out_and_says_so(tmp_path):
    from tests.test_session_package import _source, _unpack

    store, domain, _project, root, _artifact, _checkpoint, workspace = _source(tmp_path)
    try:
        root_workspace = workspace(root, root)
        for name in ("..\\x", "a\\b"):
            (root_workspace / name).write_bytes(b"not portable")

        package = domain.session_export(root)["data"]
        files = _unpack(package)

        snapshot = json.loads(files["snapshots.json"])
        tree_id = snapshot["workspace"]["tree_map"][
            snapshot["workspace"]["active_source_tree_id"]
        ]
        tree = json.loads(files[f"workspace/trees/{tree_id}.json"])
        paths = {entry["path"] for entry in tree["entries"]}
        assert "analysis.txt" in paths
        assert not any("\\" in path for path in paths)
        assert {"a/b", "../x"}.isdisjoint(paths)
        left_out = {
            item["path"]
            for item in tree["skipped"]
            if item["reason"] == "session_package_not_portable"
        }
        assert left_out == {"..\\x", "a\\b"}
        # The package it makes still imports.
        assert domain.session_import(package)["root_frame_id"] != root
    finally:
        store.close()
