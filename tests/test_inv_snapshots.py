"""Invariants of the workspace CAS and the checkpoint table, settled by enumeration.

Every check runs the real ``WorkspaceCAS`` against real files in ``tmp_path``
and the real ``SessionSnapshotRepository`` of a real ``Store``. Bounds widen
with ``OPENAI4S_INV_DEPTH`` (default 0).

| id | class | domain (size) |
|---|---|---|
| CAS-PATH-ROUNDTRIP | P | (a) every workspace over the names {a, b} nesting at most 3 deep with at most 3 files (852; depth 1: all 1,444, and 1,000 over {a, b, c} at most 2 deep); (b) every workspace of one or two root files over 20 listed names (210) x 3 modes |
| CAS-BLOB-ADDRESS | P | every byte string of length <= 2 over {00, 0a, 5c, ff} (21 blobs) x 11 kinds of damage to the stored file; 31 malformed ids |
| CAS-TREE-ID | P | every manifest over paths {a, b, c/d} x blob {B0, B1} x mode {600, 755} (125 trees), every order of their entries, and 9 kinds of edit to the stored manifest |
| CAS-GC-SAFETY | P | every set of stored trees over {T0={B0}, T1={B1}, T2={B0,B1}} x candidates (incl. an unknown id) x retained set x {no, one} unreadable manifest (500 configurations; depth 1: R also via the provider, 1,000) |
| CAS-RESTORE-CONFINED | P | 9 trees over {a, b, a/a, a/b} x destination states of a and b in {absent, file, folder, link to an outside folder, link to an outside file, dangling outside link} (36) x {materialize, restore} (648 runs; depth 1 adds restore against a baseline, 972) |
| SNAP-CHECKPOINT-SOURCE-UNIQUE | P | every sequence of 2 create_checkpoint calls (3 at depth 1) over root {r1, r2} x source {(cell, s), (message, s), none} x lookup {current, stale} (156 sequences) |
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import shutil
import sqlite3
import stat
from pathlib import Path
from typing import Any

import pytest

from openai4s.storage.snapshots import WorkspaceCAS

_DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH") or 0)
_FILE = "file"


# --------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------


def _shapes(names: tuple[str, ...], depth: int) -> list[dict[str, Any]]:
    """Every assignment of each name to absent / a file / a folder of shapes.

    A folder is only offered while ``depth > 1``; an empty folder is a shape
    too (all its names absent).
    """

    options: list[Any] = [None, _FILE]
    if depth > 1:
        options.extend(_shapes(names, depth - 1))
    return [
        {name: choice for name, choice in zip(names, combo) if choice is not None}
        for combo in itertools.product(options, repeat=len(names))
    ]


def _count_files(shape: dict[str, Any]) -> int:
    return sum(1 if child == _FILE else _count_files(child) for child in shape.values())


def _content(relative: str) -> bytes:
    # Files named "a" are empty so several entries share one blob.
    return b"" if relative.rsplit("/", 1)[-1] == "a" else relative.encode()


def _build(base: Path, shape: dict[str, Any], prefix: str = "") -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for name, child in shape.items():
        relative = f"{prefix}{name}"
        if child == _FILE:
            (base / relative).write_bytes(_content(relative))
            files[relative] = _content(relative)
        else:
            (base / relative).mkdir()
            files.update(_build(base, child, relative + "/"))
    return files


def _regular_files(base: Path) -> dict[str, tuple[bytes, int]]:
    found: dict[str, tuple[bytes, int]] = {}
    for directory, _dirs, names in os.walk(base):
        for name in names:
            path = Path(directory) / name
            info = path.lstat()
            assert stat.S_ISREG(info.st_mode), path
            found[path.relative_to(base).as_posix()] = (
                path.read_bytes(),
                stat.S_IMODE(info.st_mode),
            )
    return found


def _image(root: Path) -> dict[str, tuple[str, Any]]:
    """Names, kinds, bytes and link targets of everything below ``root``."""

    image: dict[str, tuple[str, Any]] = {}
    for directory, dirs, names in os.walk(root):
        for name in dirs + names:
            path = Path(directory) / name
            info = path.lstat()
            key = path.relative_to(root).as_posix()
            if stat.S_ISLNK(info.st_mode):
                image[key] = ("link", os.readlink(path))
            elif stat.S_ISDIR(info.st_mode):
                image[key] = ("dir", None)
            else:
                image[key] = ("file", path.read_bytes())
    return image


# --------------------------------------------------------------------------
# CAS-PATH-ROUNDTRIP
# --------------------------------------------------------------------------


def test_cas_roundtrip_every_nested_workspace(tmp_path):
    """P: materialize(capture(W)) recreates every file of W, byte for byte.

    Domain: every workspace whose entries over the names {a, b} nest at most
    three deep (each name absent, a file, or a folder of the same; empty
    folders included) holding at most three files: 852 workspaces. With
    ``OPENAI4S_INV_DEPTH>=1``: all 1,444 such workspaces, and the 1,000 over
    {a, b, c} nesting at most two deep. Files named
    ``a`` are empty, so blobs are shared across entries and workspaces. The
    capture must not raise, must list exactly the files built, and the
    materialized folder must hold exactly those files with those bytes.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    # (names, nesting, most files); the gate keeps the run under ~2 s.
    domains = [(("a", "b"), 3, 3)]
    if _DEPTH >= 1:
        domains = [(("a", "b"), 3, 99), (("a", "b", "c"), 2, 99)]
    count = 0
    for names, depth, most in domains:
        for shape in _shapes(names, depth):
            if _count_files(shape) > most:
                continue
            workspace = tmp_path / f"w{count}"
            workspace.mkdir()
            built = _build(workspace, shape)
            tree = cas.capture(workspace)
            assert {e["path"] for e in tree["entries"]} == set(built), shape
            assert tree["skipped"] == []
            out = tmp_path / f"o{count}"
            cas.materialize(tree["tree_id"], out)
            restored = {
                path: data for path, (data, _mode) in _regular_files(out).items()
            }
            assert restored == built, shape
            count += 1
    assert count == (1444 + 1000 if _DEPTH >= 1 else 852)


# Root file names a workspace may hold. The last three are secret names,
# skipped by design; an excluded folder name used for a file is captured.
_NAMES = (
    "a",
    ".hidden",
    "a b",
    "é",
    "名",
    "-",
    "#",
    "*",
    "?",
    ":",
    "~",
    "...",
    ".a.",
    "x\ty",
    "x\ny",
    "a\x01b",
    "node_modules",
    ".env",
    "id.pem",
    "credentials.json",
)
_SKIPPED_BY_DESIGN = {".env", "id.pem", "credentials.json"}


def test_cas_roundtrip_every_pair_of_listed_names(tmp_path):
    """P: one or two root files over 20 listed names round-trip with their mode.

    Domain: every non-empty set of at most two names from ``_NAMES`` (210
    workspaces) x file mode {600, 644, 755} (630 captures). Secret file names
    are skipped by design and must be reported as skipped, never captured;
    every other file must come back with the same bytes and mode.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    count = 0
    for size in (1, 2):
        for combo in itertools.combinations(_NAMES, size):
            for mode in (0o600, 0o644, 0o755):
                workspace = tmp_path / f"w{count}"
                workspace.mkdir()
                for name in combo:
                    (workspace / name).write_bytes(name.encode() + b"\x00payload")
                    os.chmod(workspace / name, mode)
                tree = cas.capture(workspace)
                expected = {
                    name: (name.encode() + b"\x00payload", mode)
                    for name in combo
                    if name not in _SKIPPED_BY_DESIGN
                }
                assert {e["path"] for e in tree["entries"]} == set(expected), combo
                assert {s["path"] for s in tree["skipped"]} == (
                    set(combo) & _SKIPPED_BY_DESIGN
                )
                out = tmp_path / f"o{count}"
                cas.materialize(tree["tree_id"], out)
                assert _regular_files(out) == expected, combo
                count += 1
    assert count == 210 * 3


# --------------------------------------------------------------------------
# CAS-BLOB-ADDRESS
# --------------------------------------------------------------------------

_BYTES = (b"\x00", b"\n", b"\\", b"\xff")
_BLOBS = [b""] + [
    b"".join(combo)
    for size in (1, 2)
    for combo in itertools.product(_BYTES, repeat=size)
]


def _damage(cas: WorkspaceCAS, blob_id: str, data: bytes, other: Path, outside: Path):
    """Every way the stored file is damaged; each yields a label."""

    path = cas.blobs_dir / blob_id[:2] / blob_id

    def write(content: bytes) -> None:
        path.unlink()
        path.write_bytes(content)

    for cut in range(len(data)):
        write(data[:cut])
        yield f"truncated to {cut}"
    write(data + b"\x00")
    yield "appended NUL"
    write(data + b"x")
    yield "appended x"
    for index in range(len(data)):
        flipped = bytearray(data)
        flipped[index] ^= 0x01
        write(bytes(flipped))
        yield f"bit flipped at {index}"
    write(other.read_bytes())
    yield "another blob's bytes"
    path.unlink()
    path.symlink_to(other)
    yield "link to another blob"
    path.unlink()
    outside.write_bytes(b"outside " + data)
    path.symlink_to(outside)
    yield "link outside the store"
    path.unlink()
    path.mkdir()
    yield "replaced by a folder"
    path.rmdir()
    yield "deleted"


def test_cas_blob_address_round_trip_and_damage(tmp_path):
    """P: get_blob(put_blob(d)) == d, and damaged bytes are never returned.

    Domain: every byte string of length <= 2 over {00, 0a, 5c, ff} (21 blobs)
    x every damage ``_damage`` applies to the stored file (truncations, two
    appends, every single bit flip of the low bit, another blob's bytes, a
    link to another blob, a link outside the store, a folder, deletion).
    After each damage ``get_blob`` must raise or return bytes whose SHA-256
    is the id, and ``verify_tree`` of a tree holding it must be False unless
    the bytes are intact.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    ids = [cas.put_blob(data) for data in _BLOBS]
    assert len(set(ids)) == len(_BLOBS)
    assert [cas.put_blob(data) for data in _BLOBS] == ids
    assert sorted(p.name for p in cas.blobs_dir.rglob("*") if p.is_file()) == sorted(
        ids
    )
    for blob_id, data in zip(ids, _BLOBS):
        assert cas.get_blob(blob_id) == data
        assert blob_id == hashlib.sha256(data).hexdigest()

    spare = WorkspaceCAS(tmp_path / "spare")
    other_id = spare.put_blob(b"another blob")
    other = spare.blobs_dir / other_id[:2] / other_id
    outside = tmp_path / "outside.bin"
    damaged = 0
    for blob_id, data in zip(ids, _BLOBS):
        tree = cas.put_tree([{"path": "f", "blob": blob_id, "size": len(data)}])
        for label in _damage(cas, blob_id, data, other, outside):
            try:
                got = cas.get_blob(blob_id)
            except (KeyError, ValueError):
                got = None
            assert got is None or hashlib.sha256(got).hexdigest() == blob_id, label
            assert cas.verify_tree(tree["tree_id"]) is False, (data, label)
            damaged += 1
        cas.put_blob(data)
        assert cas.get_blob(blob_id) == data
    assert damaged > 21 * 8


def test_cas_blob_ids_outside_the_hex_alphabet_are_refused(tmp_path):
    """P: an id that is not 64 lowercase hex digits names no file.

    Domain: a valid id with position 0, 1, 2 or 63 replaced by each of
    {"/", ".", "\\\\", "A", "g", NUL, " "} (28 ids), plus the id cut to 63
    characters, the id with one more character, and "../" + id[3:] (31).
    Each must raise ``ValueError`` from ``get_blob`` and ``put_tree``, even
    with a file planted where a naive join of the id would lead.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    valid = cas.put_blob(b"payload")
    bad = [
        valid[:position] + char + valid[position + 1 :]
        for position in (0, 1, 2, 63)
        for char in ("/", ".", "\\", "A", "g", "\x00", " ")
    ]
    bad += [valid[:63], valid + "0", "../" + valid[3:]]
    assert len(bad) == 31
    (cas.root / "planted").write_bytes(b"payload")
    for blob_id in bad:
        with pytest.raises(ValueError):
            cas.get_blob(blob_id)
        with pytest.raises(ValueError):
            cas.put_tree([{"path": "f", "blob": blob_id, "size": 7}])


# --------------------------------------------------------------------------
# CAS-TREE-ID
# --------------------------------------------------------------------------


def _tree_domain(cas: WorkspaceCAS) -> list[list[dict[str, Any]]]:
    blobs = [cas.put_blob(b"B0"), cas.put_blob(b"B1-")]
    choices = [None] + [(blob, mode) for blob in blobs for mode in (0o600, 0o755)]
    trees = []
    for combo in itertools.product(choices, repeat=3):
        entries = []
        for path, choice in zip(("a", "b", "c/d"), combo):
            if choice is None:
                continue
            blob, mode = choice
            size = 2 if blob == blobs[0] else 3
            entries.append({"path": path, "blob": blob, "size": size, "mode": mode})
        trees.append(entries)
    return trees


def test_cas_tree_id_is_a_function_of_the_normalised_body(tmp_path):
    """P: same body -> same id in every entry order; different body -> different id.

    Domain: every manifest over paths {a, b, c/d} x blob {B0, B1} x mode
    {600, 755} (125 trees) x every order of its entries, each also written
    with sizes as strings, an unknown extra key, and modes with high bits
    set. ``get_tree`` must give back exactly what ``put_tree`` returned.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    trees = _tree_domain(cas)
    assert len(trees) == 125
    ids: dict[str, list] = {}
    for entries in trees:
        manifest = cas.put_tree(entries)
        for order in itertools.permutations(entries):
            assert cas.put_tree(list(order))["tree_id"] == manifest["tree_id"]
            noisy = [
                {
                    **entry,
                    "size": str(entry["size"]),
                    "mode": entry["mode"] | 0o100000,
                    "note": "ignored",
                }
                for entry in order
            ]
            assert cas.put_tree(noisy) == manifest
        assert cas.get_tree(manifest["tree_id"]) == manifest
        ids.setdefault(manifest["tree_id"], []).append(entries)
    assert len(ids) == 125


def _edits(raw: dict[str, Any], other: dict[str, Any]):
    entries = raw["entries"]
    yield "version 2", {**raw, "version": 2}
    yield "no version", {k: v for k, v in raw.items() if k != "version"}
    yield "another tree", other
    if not entries:
        yield "one entry added", {**raw, "entries": other["entries"][:1]}
        return
    first = entries[0]
    yield "entry dropped", {**raw, "entries": entries[1:]}
    yield "entry duplicated", {**raw, "entries": entries + entries[:1]}
    yield "size changed", {
        **raw,
        "entries": [{**first, "size": first["size"] + 1}] + entries[1:],
    }
    yield "path changed", {
        **raw,
        "entries": [{**first, "path": first["path"] + "x"}] + entries[1:],
    }
    yield "path escapes", {
        **raw,
        "entries": [{**first, "path": "../" + first["path"]}] + entries[1:],
    }
    flipped = 0o755 if first["mode"] == 0o600 else 0o600
    yield "mode changed", {
        **raw,
        "entries": [{**first, "mode": flipped}] + entries[1:],
    }


def test_cas_get_tree_rederives_its_id_or_raises(tmp_path):
    """P: an edited manifest file is refused or reads back as the original.

    Domain: the 125 trees of ``_tree_domain`` x every edit of ``_edits``
    (version changed or dropped, another tree's body, an entry dropped,
    duplicated or added, a size, path or mode changed, a path made to escape)
    plus a truncated file. ``get_tree`` must raise ``ValueError`` or return
    exactly the manifest ``put_tree`` returned.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    trees = _tree_domain(cas)
    manifests = [cas.put_tree(entries) for entries in trees]
    edits = 0
    for index, manifest in enumerate(manifests):
        path = cas.trees_dir / f"{manifest['tree_id']}.json"
        original = path.read_bytes()
        other = json.loads(
            (cas.trees_dir / f"{manifests[index - 1]['tree_id']}.json").read_text()
        )
        raw = json.loads(original)
        candidates = list(_edits(raw, other))
        candidates.append(("truncated", None))
        for label, edited in candidates:
            if edited is None:
                path.write_bytes(original[: len(original) // 2])
            else:
                path.write_text(json.dumps(edited))
            try:
                got = cas.get_tree(manifest["tree_id"])
            except ValueError:
                got = None
            assert got is None or got == manifest, label
            edits += 1
        path.write_bytes(original)
    assert edits > 125 * 3


# --------------------------------------------------------------------------
# CAS-GC-SAFETY
# --------------------------------------------------------------------------


def _manifest_blobs(cas: WorkspaceCAS) -> tuple[dict[str, set[str]], bool]:
    """Blob ids every manifest on disk references, and whether one is unreadable."""

    referenced: dict[str, set[str]] = {}
    unreadable = False
    for path in cas.trees_dir.glob("*.json"):
        try:
            raw = json.loads(path.read_text())
            referenced[path.stem] = {entry["blob"] for entry in raw["entries"]}
        except (ValueError, KeyError, TypeError):
            unreadable = True
    return referenced, unreadable


def test_cas_gc_never_deletes_a_referenced_blob(tmp_path):
    """P: release_trees keeps every blob a remaining or retained tree needs.

    Domain: blobs B0, B1 and trees T0={B0}, T1={B1}, T2={B0,B1}; every set S
    of stored trees x every candidate set C within S plus an id never stored
    x every retained set R within S x no or one unreadable manifest in the
    store, R passed as the argument (500 configurations); with
    ``OPENAI4S_INV_DEPTH>=1`` R is also passed by the provider (1,000).
    Afterwards: every blob of a manifest still on disk, and
    every tree and blob of R, exists; with an unreadable manifest present no
    blob is deleted; and every candidate outside R is gone (the collector
    does work).
    """

    template_root = tmp_path / "templates"
    unknown = "f" * 64
    configurations = 0
    trees_by_set: dict[tuple[int, ...], tuple[Path, list[str], list[str]]] = {}
    for size in range(4):
        for stored in itertools.combinations(range(3), size):
            root = template_root / ("s" + "".join(map(str, stored)))
            cas = WorkspaceCAS(root)
            blobs = [cas.put_blob(b"B0"), cas.put_blob(b"B1")]
            spec = {0: [blobs[0]], 1: [blobs[1]], 2: blobs}
            tree_ids = []
            for number in stored:
                tree = cas.put_tree(
                    [
                        {"path": f"p{i}", "blob": blob, "size": 2}
                        for i, blob in enumerate(spec[number])
                    ]
                )
                tree_ids.append(tree["tree_id"])
            trees_by_set[stored] = (root, tree_ids, blobs)

    for stored, (template, tree_ids, blobs) in trees_by_set.items():
        candidate_pool = tree_ids + [unknown]
        for c_mask in range(1 << len(candidate_pool)):
            candidates = [t for i, t in enumerate(candidate_pool) if c_mask >> i & 1]
            for r_mask in range(1 << len(tree_ids)):
                retained = [t for i, t in enumerate(tree_ids) if r_mask >> i & 1]
                for via_provider in (False, True) if _DEPTH >= 1 else (False,):
                    for corrupt in (False, True):
                        root = tmp_path / f"c{configurations}"
                        shutil.copytree(template, root)
                        cas = WorkspaceCAS(root)
                        if corrupt:
                            (cas.trees_dir / ("e" * 64 + ".json")).write_text(
                                "{not json"
                            )
                        before_blobs = {
                            p.name for p in cas.blobs_dir.rglob("*") if p.is_file()
                        }
                        retained_needs: set[str] = set()
                        for tree_id in retained:
                            raw = json.loads(
                                (cas.trees_dir / f"{tree_id}.json").read_text()
                            )
                            retained_needs |= {e["blob"] for e in raw["entries"]}
                        if via_provider:
                            cas.release_trees(
                                candidates,
                                retained_tree_ids_provider=lambda r=retained: r,
                            )
                        else:
                            cas.release_trees(candidates, retained_tree_ids=retained)
                        after_blobs = {
                            p.name for p in cas.blobs_dir.rglob("*") if p.is_file()
                        }
                        referenced, _unreadable = _manifest_blobs(cas)
                        label = (stored, candidates, retained, via_provider, corrupt)
                        for tree_id, needs in referenced.items():
                            assert needs <= after_blobs, label
                        for tree_id in retained:
                            assert (cas.trees_dir / f"{tree_id}.json").is_file(), label
                        assert retained_needs <= after_blobs, label
                        if corrupt:
                            assert after_blobs == before_blobs, label
                        for tree_id in set(candidates) - set(retained) - {unknown}:
                            assert not (cas.trees_dir / f"{tree_id}.json").exists()
                        configurations += 1
    assert configurations == (1000 if _DEPTH >= 1 else 500)


# --------------------------------------------------------------------------
# CAS-RESTORE-CONFINED
# --------------------------------------------------------------------------

_DEST_KINDS = ("absent", "file", "folder", "link-dir", "link-file", "dangling")
_OPERATIONS = ("materialize", "restore") + (
    ("restore-baseline",) if _DEPTH >= 1 else ()
)


def _confined_trees() -> list[frozenset[str]]:
    paths = ("a", "b", "a/a", "a/b")
    trees = []
    for size in range(1, 5):
        for combo in itertools.combinations(paths, size):
            chosen = frozenset(combo)
            if "a" in chosen and chosen & {"a/a", "a/b"}:
                continue
            trees.append(chosen)
    return trees


def _plant(dest: Path, name: str, kind: str, outside: Path) -> None:
    target = dest / name
    if kind == "file":
        target.write_bytes(b"planted " + name.encode())
    elif kind == "folder":
        target.mkdir()
        (target / "kept").write_bytes(b"kept")
    elif kind == "link-dir":
        target.symlink_to(outside / "dir", target_is_directory=True)
    elif kind == "link-file":
        target.symlink_to(outside / "file")
    elif kind == "dangling":
        target.symlink_to(outside / "missing")


def test_cas_restore_and_materialize_write_nothing_outside_the_base(tmp_path):
    """P: nothing outside the destination changes, and no link is written through.

    Domain: 9 trees over {a, b, a/a, a/b} x the destination's ``a`` and ``b``
    each in {absent, file, folder, link to a folder outside, link to a file
    outside, dangling link outside} (36 states) x {materialize, restore}
    (648 runs; ``OPENAI4S_INV_DEPTH>=1`` adds restore with the tree as its
    own baseline, 972). The outside folder's
    names, bytes and links must be unchanged after every run (a refusal is
    allowed), and every link planted in the destination must still be the
    same link, or have been replaced (not followed) by the tree's file of
    that name.
    """

    cas = WorkspaceCAS(tmp_path / "cas")
    source = tmp_path / "source"
    trees = {}
    for number, chosen in enumerate(_confined_trees()):
        workspace = source / str(number)
        workspace.mkdir(parents=True)
        for relative in sorted(chosen):
            (workspace / relative).parent.mkdir(parents=True, exist_ok=True)
            (workspace / relative).write_bytes(b"tree " + relative.encode())
        trees[chosen] = cas.capture(workspace)["tree_id"]
    assert len(trees) == 9

    runs = 0
    for chosen, tree_id in trees.items():
        for kind_a, kind_b in itertools.product(_DEST_KINDS, repeat=2):
            for operation in _OPERATIONS:
                run = tmp_path / f"r{runs}"
                outside = run / "outside"
                (outside / "dir").mkdir(parents=True)
                (outside / "dir" / "a").write_bytes(b"outside a")
                (outside / "file").write_bytes(b"outside file")
                dest = run / "dest"
                dest.mkdir()
                _plant(dest, "a", kind_a, outside)
                _plant(dest, "b", kind_b, outside)
                outside_before = _image(outside)
                links_before = {
                    key: value
                    for key, value in _image(dest).items()
                    if value[0] == "link"
                }
                try:
                    if operation == "materialize":
                        cas.materialize(tree_id, dest)
                    elif operation == "restore":
                        cas.restore(tree_id, dest)
                    else:
                        cas.restore(tree_id, dest, baseline_tree_id=tree_id)
                except (ValueError, OSError):
                    pass
                label = (sorted(chosen), kind_a, kind_b, operation)
                assert _image(outside) == outside_before, label
                after = _image(dest)
                for key, link in links_before.items():
                    # Renaming a new file over the link replaces it without
                    # following it; anything else must leave the link alone.
                    replaced = ("file", b"tree " + key.encode())
                    assert after.get(key) == link or (
                        key in chosen and after.get(key) == replaced
                    ), label
                runs += 1
    assert runs == 9 * 36 * len(_OPERATIONS)


# --------------------------------------------------------------------------
# SNAP-CHECKPOINT-SOURCE-UNIQUE
# --------------------------------------------------------------------------


def test_snap_at_most_one_checkpoint_per_source(tmp_path, monkeypatch):
    """P: a (session, source kind, source id) never has two checkpoints.

    Domain: every sequence of 2 ``create_checkpoint`` calls (3 with
    ``OPENAI4S_INV_DEPTH>=1``) over root {r1, r2} x source {(cell, s),
    (message, s), none} x lookup {current, stale} (12 letters; 156
    sequences, 1,884 at depth 1). A stale lookup is the interleaving in which
    another caller inserted between this call's read and its insert: the
    repository's read of an existing checkpoint answers "none". After each
    sequence: at most one row per source, every call with a source either
    returned the first checkpoint made for it or was refused with an
    integrity error (stale lookups only), and every call without a source
    made a new checkpoint.
    """

    from openai4s.store import Store

    store = Store(tmp_path / "db" / "openai4s.db")
    repo = store._session_snapshots
    real_lookup = repo.get_checkpoint_for_source
    stale = [False]

    def lookup(*args, **kwargs):
        return None if stale[0] else real_lookup(*args, **kwargs)

    monkeypatch.setattr(repo, "get_checkpoint_for_source", lookup)
    letters = list(
        itertools.product(
            ("r1", "r2"), (("cell", "s"), ("message", "s"), None), (False, True)
        )
    )
    lengths = (1, 2, 3) if _DEPTH >= 1 else (1, 2)
    sequences = 0
    try:
        for length in lengths:
            for sequence in itertools.product(letters, repeat=length):
                prefix = f"q{sequences}-"
                first: dict[tuple, str] = {}
                made_without_source: set[str] = set()
                for root, source, is_stale in sequence:
                    root_id = prefix + root
                    kwargs: dict[str, Any] = {}
                    if source is not None:
                        kwargs = {"source_kind": source[0], "source_id": source[1]}
                    stale[0] = is_stale
                    try:
                        checkpoint = repo.create_checkpoint(
                            root_frame_id=root_id,
                            reason="inv",
                            workspace_tree_id=None,
                            **kwargs,
                        )
                    except sqlite3.IntegrityError:
                        assert is_stale and (root_id, source) in first, sequence
                        continue
                    finally:
                        stale[0] = False
                    if source is None:
                        assert checkpoint["checkpoint_id"] not in made_without_source
                        made_without_source.add(checkpoint["checkpoint_id"])
                        continue
                    key = (root_id, source)
                    assert first.setdefault(key, checkpoint["checkpoint_id"]) == (
                        checkpoint["checkpoint_id"]
                    ), sequence
                duplicates = store._conn.execute(
                    "SELECT root_frame_id, source_kind, source_id, COUNT(*) "
                    "FROM session_checkpoints WHERE root_frame_id LIKE ? "
                    "AND source_kind IS NOT NULL GROUP BY 1, 2, 3 HAVING COUNT(*) > 1",
                    (prefix + "%",),
                ).fetchall()
                assert duplicates == [], sequence
                sequences += 1
    finally:
        store.close()
    assert sequences == (12 + 144 + (1728 if _DEPTH >= 1 else 0))
