"""Property tests for what a session package carries off this machine.

A package is made to be handed to someone else, so the exporter's own
directories leave it relabelled, and the paths a package names must import
elsewhere. Each property states one rule that a class of past fixes broke.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A package shipped the exporter's directories in some key, document or spelling | ``test_every_local_directory_leaves_the_package_relabelled_and_nothing_else_changes`` | 4564fbfaf, 9d8a4065d, ace66d7e9, c001db3bf |
| An artifact in a sub-directory was dropped from the package | ``test_an_artifact_path_is_kept_exactly_when_every_segment_is_a_plain_name`` | e385abcf1 |
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.server import session_package
from openai4s.server.session_package import (
    SessionPackageError,
    SessionPackageService,
    _safe_artifact_filename,
)

# ---------------------------------------------------------------------------
# Local paths
# ---------------------------------------------------------------------------

#: The exporting machine, made up so the property never depends on the real
#: one: its home, data directory, the Session's workspace, a per-account temp
#: root (two spellings, as macOS has), a CLI run's working directory outside
#: all of them, and the data directory the records were written under before
#: it was moved here.
_HOME = "/Users/alice"
_DATA = "/Users/alice/.openai4s"
_WORKSPACE = _DATA + "/agent-workspaces/root1"
_TEMP = "/var/folders/ab/cdef1234/T"
#: Its spellings: on macOS ``/var`` is a link to ``/private/var``.
_TEMPS = tuple(sorted({_TEMP, str(Path(_TEMP).resolve())}))
_WORKDIR = "/scratch/alice/run1"
_OLD_DATA = ("/Users/bob/.openai4s", "C:\\Users\\bob\\.openai4s")

#: Which strings each document rewrites (``None``: all of them) and which
#: subtree it keeps byte-exact, as the exporter declares them.
_DOCUMENTS: dict[str, tuple[frozenset[str] | None, frozenset[str]]] = {
    "environment.json": (None, frozenset()),
    "snapshots.json": (None, frozenset({"checkpoint_states"})),
    "notebook.json": (
        frozenset({"stdout", "stderr", "error", "traceback"}),
        frozenset(),
    ),
    "ledger.json": (frozenset({"observation", "messages"}), frozenset()),
}
_KEYS = (
    "stdout",
    "stderr",
    "traceback",
    "observation",
    "messages",
    "code",
    "content",
    "interpreter",
    "sandbox",
    "temp_dir",
    "argv",
    "checkpoint_states",
    "state",
    "generations",
)
_SUFFIXES = ("", "/bin/python3", "/lib/R/library", "/out dir/result.csv")
# ":" as in a PATH-style list; "=" and "-I" as in an option's value.
_SEPARATORS = (" ", '"', "'", ",", ";", "\n", ") ", ":", " --lib=", " -I")


@st.composite
def _piece(draw: st.DrawFn, workdir_recorded: bool) -> tuple[str, str]:
    """One run of text in a string: (as recorded, as the package carries it)."""

    kind = draw(
        st.sampled_from(
            ["workspace", "data", "home", "temp", "workdir", "old", "near", "text"]
        )
    )
    suffix = draw(st.sampled_from(_SUFFIXES))
    if kind == "workspace":
        return _WORKSPACE + suffix, "." + suffix
    if kind == "data":
        return _DATA + suffix, "<data_dir>" + suffix
    if kind == "home":
        return _HOME + suffix, "~" + suffix
    if kind == "temp":
        return draw(st.sampled_from(_TEMPS)) + suffix, "<tmp>" + suffix
    if kind == "workdir":
        return _WORKDIR + suffix, ("." if workdir_recorded else _WORKDIR) + suffix
    if kind == "old":
        old = draw(st.sampled_from(_OLD_DATA))
        sep = "\\" if old.startswith("C:") else "/"
        rest = sep + draw(st.sampled_from(["agent-workspaces", "tool-results"]))
        rest += sep + "r9" + sep + "x.json"
        return old + rest, "<data_dir>" + rest
    if kind == "near":
        # Not this machine's directories: another account, a shared root.
        same = draw(
            st.sampled_from(
                ["/Users/alice2/notes.txt", "/tmp/run.log", "/scratch/alice/run10"]
            )
        )
        return same, same
    word = draw(st.sampled_from(["fit", "x = 1", "R 4.3", "ok", "cohort-A"]))
    return word, word


@st.composite
def _leaf(draw: st.DrawFn, workdir_recorded: bool, active: bool) -> tuple[str, str]:
    pieces = draw(st.lists(_piece(workdir_recorded), min_size=1, max_size=3))
    recorded, carried = pieces[0]
    for raw, out in pieces[1:]:
        sep = draw(st.sampled_from(_SEPARATORS))
        recorded += sep + raw
        carried += sep + out
    return recorded, carried if active else recorded


def _tree(
    draw: st.DrawFn,
    depth: int,
    keys: frozenset[str] | None,
    keep: frozenset[str],
    workdir_recorded: bool,
    active: bool,
) -> tuple[Any, Any]:
    """A JSON value and what the exporter must turn it into."""

    shape = draw(st.sampled_from(["leaf", "map", "list"] if depth < 3 else ["leaf"]))
    if shape == "leaf":
        return draw(_leaf(workdir_recorded, active or keys is None))
    if shape == "list":
        items = [
            _tree(draw, depth + 1, keys, keep, workdir_recorded, active)
            for _ in range(draw(st.integers(0, 2)))
        ]
        return [raw for raw, _ in items], [out for _, out in items]
    raw_map: dict[str, Any] = {}
    out_map: dict[str, Any] = {}
    for key in draw(st.lists(st.sampled_from(_KEYS), max_size=3, unique=True)):
        under = active or keys is None or key in keys
        raw, out = _tree(draw, depth + 1, keys, keep, workdir_recorded, under)
        raw_map[key] = raw
        out_map[key] = raw if key in keep else out
    return raw_map, out_map


@st.composite
def _package(draw: st.DrawFn) -> tuple[dict[str, Any], dict[str, Any]]:
    workdir_recorded = draw(st.booleans())
    raw_docs: dict[str, Any] = {}
    out_docs: dict[str, Any] = {}
    for name, (keys, keep) in _DOCUMENTS.items():
        raw, out = _tree(draw, 1, keys, keep, workdir_recorded, False)
        raw_docs[name], out_docs[name] = {"body": raw}, {"body": out}
    if workdir_recorded:
        # A CLI run's kernel generation names the directory it worked in.
        where = draw(st.sampled_from(["environment.json", "snapshots.json"]))
        raw_docs[where]["generation"] = {"working_directory": _WORKDIR}
        out_docs[where]["generation"] = {"working_directory": "."}
    return raw_docs, out_docs


def _exporter() -> SessionPackageService:
    service = object.__new__(SessionPackageService)
    service.data_dir = Path(_DATA)
    service._workspace = lambda _root, _branch: _WORKSPACE  # type: ignore[method-assign]
    return service


@given(_package())
def test_every_local_directory_leaves_the_package_relabelled_and_nothing_else_changes(
    package: tuple[dict[str, Any], dict[str, Any]],
) -> None:
    """In every document a package rewrites, at any depth and under any key,
    each of the exporter's own directories -- the Session's workspace and the
    directory a CLI run worked in (``.``), the data directory (``<data_dir>``),
    a data directory the records were written under before it moved, home
    (``~``) and a per-account temp root (``<tmp>``) -- leaves relabelled with
    the rest of its path kept; another account's path, a shared root, text
    the document does not rewrite and a digest-covered checkpoint state are
    carried byte for byte.

    Generalises: 4564fbfaf, 9d8a4065d, ace66d7e9, c001db3bf
    """
    raw_docs, out_docs = package
    files = {name: json.dumps(doc).encode() for name, doc in raw_docs.items()}

    with (
        mock.patch.object(Path, "home", return_value=Path(_HOME)),
        mock.patch.object(session_package.tempfile, "gettempdir", return_value=_TEMP),
    ):
        carried = _exporter()._redact_local_paths(files, "root1", branches=("main",))

    assert {name: json.loads(carried[name]) for name in out_docs} == out_docs


# ---------------------------------------------------------------------------
# Artifact paths
# ---------------------------------------------------------------------------

_SEGMENT = st.text(
    st.characters(
        codec="utf-8",
        exclude_categories=("Cs",),
        exclude_characters='/<>:"\\|?*',
    ),
    min_size=1,
    max_size=12,
)
_PLAIN = _SEGMENT.filter(
    lambda s: s not in {".", ".."}
    and s.strip() == s
    and not any(ord(c) < 32 for c in s)
)


@st.composite
def _artifact_path(draw: st.DrawFn) -> str:
    segments = draw(st.lists(_PLAIN, min_size=1, max_size=4))
    shape = draw(
        st.sampled_from(
            ["plain", "plain", "absolute", "dotdot", "empty", "backslash", "control"]
        )
    )
    if shape == "absolute":
        return "/" + "/".join(segments)
    if shape == "dotdot":
        segments.insert(
            draw(st.integers(0, len(segments))), draw(st.sampled_from([".", ".."]))
        )
    elif shape == "empty":
        segments.insert(draw(st.integers(1, len(segments))), "")
    elif shape == "backslash":
        return "\\".join(segments)
    elif shape == "control":
        return "/".join(segments) + draw(st.sampled_from(["\x00", "\n", "\x1f"]))
    return "/".join(segments)


@given(_artifact_path())
def test_an_artifact_path_is_kept_exactly_when_every_segment_is_a_plain_name(
    path: str,
) -> None:
    """A workspace-relative artifact path whose every segment is a plain name
    -- sub-directories included -- is carried as written; an absolute path,
    a ``.`` or ``..`` or empty segment, a backslash or a control character is
    refused, never carried.

    Generalises: e385abcf1
    """
    segments = path.split("/")
    plain = (
        not path.startswith("/")
        and "\\" not in path
        and all(segment and segment not in {".", ".."} for segment in segments)
        and not any(ord(char) < 32 for char in path)
    )
    if not plain:
        with pytest.raises(SessionPackageError):
            _safe_artifact_filename(path)
        return
    if session_package._is_secret_path(path):
        return  # a secret-looking name is refused by its own rule
    assert _safe_artifact_filename(path) == path
    assert PurePosixPath(path).parts == tuple(segments)
