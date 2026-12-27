"""Property tests for the Notebook's Stale flags, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated Cell histories; the fixes it generalises are named in its
docstring. `compute_stale_cells` is pure: a history is a list of Cell rows
with the reads and writes the kernel recorded, and every Cell carries its
own id, so a reason names the same Cell wherever it sits.

| bug class | property | fixes |
|-----------|----------|-------|
| a Cell that changed nothing in a namespace marks Cells there stale | `test_a_cell_that_changed_nothing_here_changes_no_stale_flag_here` | a92b335b3 |
| overwriting a name stales Cells that never read it | `test_overwriting_a_name_stales_its_readers_and_only_cells_downstream_of_them` | 2493cf201 |
"""

from __future__ import annotations

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.execution.dependencies import compute_stale_cells

_NAMES = ["a", "b", "c", "d", "np"]


def _cell(ident, *, reads=(), writes=(), **extra):
    return {
        "producing_cell_id": ident,
        "language": "python",
        "status": "ok",
        "code": "",
        "origin": "agent",
        "variable_reads": list(reads),
        "variable_writes": list(writes),
        "mutation_uncertain": False,
        **extra,
    }


@st.composite
def _histories(draw, prefix, *, writable=tuple(_NAMES), max_size=6):
    cells = []
    for index in range(draw(st.integers(0, max_size))):
        cells.append(
            _cell(
                f"{prefix}{index}",
                reads=draw(st.lists(st.sampled_from(_NAMES), max_size=3, unique=True)),
                writes=draw(
                    st.lists(st.sampled_from(writable), max_size=2, unique=True)
                ),
                origin=draw(st.sampled_from(["agent", "user"])),
                mutation_uncertain=draw(st.booleans()),
            )
        )
    return cells


@st.composite
def _no_op_cells(draw, index):
    """A Cell that changed nothing in the Python namespace."""
    kind = draw(st.sampled_from(["syntax", "parse", "cancelled", "r"]))
    reads = draw(st.lists(st.sampled_from(_NAMES), max_size=3, unique=True))
    writes = draw(st.lists(st.sampled_from(_NAMES), max_size=3, unique=True))
    uncertain = draw(st.booleans())
    if kind == "r":
        return _cell(
            f"r{index}",
            reads=reads,
            writes=writes,
            language="r",
            origin="user",
            mutation_uncertain=uncertain,
        )
    error = {
        "syntax": '  File "<kernel:3>", line 1\n    a b\nSyntaxError: invalid syntax',
        "parse": "ParseError: unexpected symbol",
        "cancelled": "the cell was cancelled before it started",
    }[kind]
    return _cell(
        f"x{index}",
        reads=reads,
        writes=writes,
        status=draw(st.sampled_from(["error", "interrupted"])),
        error=error,
        origin="user",
        mutation_uncertain=uncertain,
    )


_IMPORT = "import numpy as np"


@given(
    head=_histories("h"),
    tail=_histories("t", writable=("a", "b", "c", "d")),
    noise=st.lists(st.tuples(st.integers(0, 20), st.integers(0, 10**6)), max_size=4),
    data=st.data(),
)
def test_a_cell_that_changed_nothing_here_changes_no_stale_flag_here(
    head, tail, noise, data
):
    """A Cell that changed nothing in the Python namespace -- one that failed
    to compile, was cancelled before it started, ran in the R kernel, or
    re-imported the module a name already holds -- leaves every Python Cell's
    Stale flag and reasons as they were, and is not itself stale.

    Generalises: a92b335b3.
    """
    imported = _cell("imp", writes=["np"], code=_IMPORT)
    history = [*head, imported, *tail]
    before = compute_stale_cells(history)

    changed = list(history)
    for position, seed in noise:
        cell = data.draw(_no_op_cells(seed))
        changed.insert(min(position, len(changed)), cell)
    changed.append(_cell("again", writes=["np"], code=_IMPORT))
    after = compute_stale_cells(changed)

    by_id = {cell["producing_cell_id"]: flags for cell, flags in zip(changed, after)}
    for cell, flags in zip(history, before):
        assert by_id[cell["producing_cell_id"]] == flags, cell["producing_cell_id"]
    for cell, flags in zip(changed, after):
        if (
            cell["producing_cell_id"].startswith("x")
            or cell["producing_cell_id"] == "again"
        ):
            assert flags == {"stale": False, "stale_reasons": []}, cell


def _downstream_of_readers(history, name):
    """Every Cell that read ``name``, and every Cell after one of those that
    read anything such a Cell wrote: a superset of what overwriting ``name``
    can make stale."""
    reached = {i for i, cell in enumerate(history) if name in cell["variable_reads"]}
    grew = True
    while grew:
        grew = False
        for i, cell in enumerate(history):
            if i in reached:
                continue
            if any(
                j < i
                and set(history[j]["variable_writes"]) & set(cell["variable_reads"])
                for j in reached
            ):
                reached.add(i)
                grew = True
    return reached


@given(history=_histories("c", max_size=7), name=st.sampled_from(_NAMES[:4]))
@example(
    history=[
        _cell("c0", writes=["data", "tmp"]),
        _cell("c1", reads=["data"]),
    ],
    name="tmp",
)
def test_overwriting_a_name_stales_its_readers_and_only_cells_downstream_of_them(
    history, name
):
    """Overwriting a name makes stale every Cell that read the value it had,
    and otherwise only Cells downstream of such a read: a Cell that read
    another name its producer also wrote stays valid, and so does the
    producer itself.

    Generalises: 2493cf201.
    """
    writer = _cell("w", writes=[name])
    flags = compute_stale_cells([*history, writer])
    by_writer = {
        index
        for index, item in enumerate(flags)
        if any(reason.endswith("superseded by w") for reason in item["stale_reasons"])
    }

    assert by_writer <= _downstream_of_readers(history, name)
    last = max(
        (i for i, cell in enumerate(history) if name in cell["variable_writes"]),
        default=-1,
    )
    readers = {
        i
        for i, cell in enumerate(history)
        if i > last and name in cell["variable_reads"]
    }
    assert readers <= by_writer
    assert last not in by_writer
    assert not flags[-1]["stale"]
