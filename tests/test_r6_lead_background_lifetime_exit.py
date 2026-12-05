"""R6-LEAD-1: a background job's capture lifetime ends without ``return`` in ``finally``.

``BackgroundCaptureLifetime.__exit__`` ended

    finally:
        return self._lease.__exit__(*exc_info)

Two things followed from that one line.

* Python 3.14 compiles it with ``SyntaxWarning: 'return' in a 'finally'
  block`` (PEP 765). It was the only such line in the repository, and it is in
  ``openai4s/server/artifacts.py``, which the daemon imports when it starts:
  compiled with warnings as errors (``-W error``, ``PYTHONWARNINGS=error``) the
  module does not import on 3.14.
* The ``return`` discarded whatever was being raised. A ``KeyboardInterrupt``
  or ``SystemExit`` that arrived while the finished job's Notebook cell was
  being written ended there, and nothing above it saw one.

Now the lease is released in ``finally`` and its answer is returned after it.

Offline: no kernel, no model, no network.
"""

from __future__ import annotations

import ast
import warnings
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.server import artifacts

REPO = Path(__file__).resolve().parents[1]
#: What the wheel ships, and what CI and operators run beside it.
TREES = (
    "openai4s",
    "openai4s_compute_provider",
    "openai4s_worker_runtime",
    "harness",
    "scripts",
    "skills",
)
#: Pinned upstream payloads, byte-exact: not this repository's code to edit.
PINNED = ("skills/bioskills/",)


def _sources() -> list[Path]:
    found = []
    for tree in TREES:
        for path in sorted((REPO / tree).rglob("*.py")):
            relative = path.relative_to(REPO).as_posix()
            if not relative.startswith(PINNED):
                found.append(path)
    return found


def _jumps_out_of_finally(tree: ast.AST) -> list[tuple[int, str]]:
    """PEP 765: ``return``, ``break`` or ``continue`` that leaves a ``finally``."""

    found: list[tuple[int, str]] = []
    scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    loops = (ast.For, ast.AsyncFor, ast.While)
    tries = (ast.Try, getattr(ast, "TryStar", ast.Try))

    def walk(node: ast.AST, in_finally: bool, loops_inside: int) -> None:
        if isinstance(node, scopes):
            in_finally, loops_inside = False, 0
        if in_finally and isinstance(node, ast.Return):
            found.append((node.lineno, "return"))
        if in_finally and loops_inside == 0:
            if isinstance(node, (ast.Break, ast.Continue)):
                found.append((node.lineno, type(node).__name__.lower()))
        if isinstance(node, tries):
            for child in [*node.body, *node.handlers, *node.orelse]:
                walk(child, in_finally, loops_inside)
            for child in node.finalbody:
                walk(child, True, 0)
            return
        deeper = loops_inside + 1 if isinstance(node, loops) else loops_inside
        for child in ast.iter_child_nodes(node):
            walk(child, in_finally, deeper)

    walk(tree, False, 0)
    return found


def test_the_reader_of_finally_blocks_finds_what_pep_765_names():
    """The check below is only as good as this reader: show it both ways."""

    leaves = """
def f(lease):
    try:
        pass
    finally:
        return lease
for item in ():
    try:
        pass
    finally:
        break
while True:
    try:
        pass
    finally:
        continue
"""
    stays = """
def f(lease):
    try:
        return 1
    finally:
        for item in ():
            break
        def g():
            return lease
        released = lease
    return released
"""
    assert _jumps_out_of_finally(ast.parse(leaves)) == [
        (6, "return"),
        (11, "break"),
        (16, "continue"),
    ]
    assert _jumps_out_of_finally(ast.parse(stays)) == []


def test_no_source_jumps_out_of_a_finally_block():
    found = []
    for path in _sources():
        tree = ast.parse(path.read_text(encoding="utf-8"), str(path))
        for lineno, kind in _jumps_out_of_finally(tree):
            found.append(f"{path.relative_to(REPO).as_posix()}:{lineno}: {kind}")

    assert found == []


def test_every_source_compiles_with_syntax_warnings_as_errors():
    """What ``python -W error`` meets on the first import of each module.

    On 3.14 this is where the ``return`` in ``finally`` showed; on every
    version it also holds the tree free of invalid escape sequences.
    """

    refused = []
    for path in _sources():
        with warnings.catch_warnings():
            warnings.simplefilter("error", SyntaxWarning)
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
            except SyntaxError as error:  # a SyntaxWarning raised as an error
                where = f"{path.relative_to(REPO).as_posix()}:{error.lineno}"
                refused.append(f"{where}: {error.msg}")

    assert refused == []


class _Lease:
    def __init__(self, answer: object = None) -> None:
        self.answer = answer
        self.exits: list[tuple] = []

    def __enter__(self) -> "_Lease":
        return self

    def __exit__(self, *exc_info: object) -> object:
        self.exits.append(exc_info)
        return self.answer


def _lifetime(lease: _Lease) -> artifacts.BackgroundCaptureLifetime:
    """A lifetime whose job has finished and has a Notebook cell to record."""

    lifetime = artifacts.BackgroundCaptureLifetime(
        SimpleNamespace(store=None), object(), lease, lambda event: None
    )
    lifetime.bind_background_exec("bg-1")
    lifetime.record_background_outcome({"status": "ok"})
    return lifetime


@pytest.mark.parametrize("raised", [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_what_arrives_while_the_cell_is_recorded_is_raised_after_the_release(
    monkeypatch, raised
):
    lease = _Lease()

    def interrupted(*_args, **_kwargs):
        raise raised()

    monkeypatch.setattr(artifacts, "record_background_cell", interrupted)

    with pytest.raises(raised):
        _lifetime(lease).__exit__(None, None, None)

    # Released once, with what the block ended on: no other writer waits on it.
    assert lease.exits == [(None, None, None)]


@pytest.mark.parametrize("answer", [None, False, True])
def test_an_ordinary_failure_to_record_keeps_the_jobs_outcome(monkeypatch, answer):
    lease = _Lease(answer)
    recorded = []

    def failing(*_args, **_kwargs):
        raise RuntimeError("the cell could not be written")

    monkeypatch.setattr(artifacts, "record_background_cell", failing)
    monkeypatch.setattr(
        artifacts,
        "record_diagnostic",
        lambda error, surface: recorded.append((str(error), surface)),
    )
    error = ValueError("the job's own error")
    exc_info = (ValueError, error, None)

    # The lease decides whether the job's own exception goes on: its answer
    # is this exit's answer, and the failure to record is a diagnostic.
    assert _lifetime(lease).__exit__(*exc_info) is answer
    assert lease.exits == [exc_info]
    assert recorded == [
        ("the cell could not be written", "artifacts:record:background")
    ]


def test_a_recorded_cell_ends_with_the_leases_answer(monkeypatch):
    lease = _Lease("released")
    calls = []
    monkeypatch.setattr(
        artifacts, "record_background_cell", lambda *args: calls.append(args)
    )

    assert _lifetime(lease).__exit__(None, None, None) == "released"
    assert len(calls) == 1 and calls[0][2] == "bg-1"
    assert lease.exits == [(None, None, None)]
