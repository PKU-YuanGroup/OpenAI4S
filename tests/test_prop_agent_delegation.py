"""Property tests for what a delegated child is told, called and recorded as.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them. A call goes through the Host service (which
prepends a named specialist's persona) and the runner's own request expansion,
then the per-child normalisation, exactly as ``host.delegate`` does.

| bug class | property | fixes |
| --- | --- | --- |
| a child named by its specialist preamble or a shared brief, not by what it was asked | ``test_a_child_is_told_and_named_by_what_it_was_asked`` | 56d12d441, 323bb6eab |
| the same when the ask sits in ``task`` under a specialist | ``test_a_task_brief_is_named_by_its_task_not_its_persona`` | 56d12d441, and the fix that strips the persona from ``task`` too |
| a brief's sections missing, out of order, unshared or under the persona | ``test_a_brief_reaches_every_child_under_fixed_headings`` | 4a2ca3513 |
| a dict item spelled with ``prompt`` reaches its child as no task | ``test_an_item_spelled_with_prompt_reaches_its_child`` | 4a2ca3513, and the fix that reads ``prompt`` as the item's task |
| a child Cell's observed files dropped, swapped or unbounded | ``test_a_child_cell_keeps_the_files_it_read_and_wrote`` | 864fc31a8 |
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.cell_record import DelegatedCellRecorder
from openai4s.agent.delegation import (
    DelegationRunner,
    _normalize_item,
    _spec_to_task,
    _task_headline,
)
from openai4s.host.delegation import DelegationService
from openai4s.host.delegation_view import PERSONA_OPENER
from openai4s.store import Store

# --- the delegation path ----------------------------------------------------

#: Builtin specialists, and one a user saved with its own system prompt.
_SPECIALISTS = [None, None, "GENERAL", "SCOUT", "REVIEWER", "bioinfo"]


class _Profiles:
    """An agent-profile store holding one saved specialist."""

    def get_agent(self, name: str, **_scope: Any) -> dict | None:
        if name == "bioinfo":
            return {"name": "bioinfo", "system_prompt": "You study genomes."}
        return None


def _children(spec: dict[str, Any]) -> list[dict[str, Any]]:
    """The child specs ``host.delegate(spec)`` starts, built by the runtime's code.

    The Host service decorates the call; ``DelegationRunner.__call__`` expands
    it into items (a fan-out list, a task-only brief, or one request); each
    item is normalised against the decorated call as ``_call_admitted`` does.
    """
    sent: list[dict[str, Any]] = []
    DelegationService(delegate=sent.append, steering={}, store=_Profiles()).delegate(
        spec
    )
    (call,) = sent
    expanded: list[list[Any]] = []

    def admitted(_spec: dict, items: list, *, is_list: bool, wait: bool) -> None:
        del is_list, wait
        expanded.append(list(items))

    runner = SimpleNamespace(depth=0, cell_hooks_factory=None, _call_admitted=admitted)
    DelegationRunner.__call__(runner, call)  # type: ignore[arg-type]
    (items,) = expanded
    return [_normalize_item(item, call) for item in items]


# --- what was asked ---------------------------------------------------------

_WORD = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-'",
    min_size=1,
    max_size=10,
)
_GAP = st.sampled_from([" ", " ", "  ", "\n", " \t"])


@st.composite
def _sentence(draw: Any) -> tuple[str, str]:
    """One sentence as written (any spacing) and as a headline shows it."""
    words = draw(st.lists(_WORD, min_size=1, max_size=8))
    mark = draw(st.sampled_from([".", ".", "!", "?"]))
    written = words[0]
    for word in words[1:]:
        written += draw(_GAP) + word
    return written + mark, " ".join(words) + mark


@st.composite
def _ask(draw: Any) -> tuple[str, str]:
    """A request of one or more sentences, and the headline it should give."""
    first, headline = draw(_sentence())
    rest = draw(st.lists(_sentence(), max_size=3))
    text = first
    for written, _ in rest:
        text += draw(_GAP) + written
    return text, headline


@given(
    specialist=st.sampled_from(_SPECIALISTS),
    fan_out=st.booleans(),
    shared_task=st.booleans(),
    data=st.data(),
)
@example(
    specialist="GENERAL",
    fan_out=False,
    shared_task=False,
    data=None,
).via("56d12d441")
@example(
    specialist="GENERAL",
    fan_out=True,
    shared_task=True,
    data=None,
).via("323bb6eab")
def test_a_child_is_told_and_named_by_what_it_was_asked(
    specialist: str | None, fan_out: bool, shared_task: bool, data: Any
) -> None:
    """Each child is told its own ask and named by that ask's first sentence.

    A request string, a ``{"request": ...}`` item, or a ``{"task": ...}``
    item, alone or in a fan-out that may share a brief's
    ``task``: every child's task text holds its ask, holds the specialist's
    persona exactly when one was named, and its headline (the approval card's
    and frame's label) is the ask's first sentence, never the persona or the
    shared brief.

    Generalises: 56d12d441, 323bb6eab.
    """
    if data is None:  # the pinned examples
        asks = [("Count the reads. Then sum them.", "Count the reads.")]
        if fan_out:
            asks.append(("Sum it.", "Sum it."))
        shapes = ["str"] * len(asks)
    else:
        count = data.draw(st.integers(1, 4)) if fan_out else 1
        asks = [data.draw(_ask()) for _ in range(count)]
        kinds = ["str", "request", "task"]
        shapes = [data.draw(st.sampled_from(kinds)) for _ in asks]
    items: list[Any] = []
    for (text, _), shape in zip(asks, shapes):
        if shape == "str":
            items.append(text)
        elif shape == "request":
            items.append({"request": text, "title": "t"})
        else:
            items.append({"task": text})
    spec: dict[str, Any] = {"request": items if fan_out else items[0]}
    if specialist:
        spec["name"] = specialist
    if fan_out and shared_task:
        spec["task"] = "Shared brief for every child. Keep it short."

    children = _children(spec)

    assert len(children) == len(asks)
    for child, (text, headline) in zip(children, asks):
        told = _spec_to_task(child)
        assert text.strip() in told
        assert (PERSONA_OPENER in told) == bool(specialist)
        assert told.count(PERSONA_OPENER) <= 1
        assert _task_headline(child) == headline


@given(
    specialist=st.sampled_from(["GENERAL", "SCOUT", "REVIEWER", "bioinfo"]),
    door=st.sampled_from(["brief", "item", "fan-out"]),
    data=st.data(),
)
@example(specialist="GENERAL", door="brief", data=None)
def test_a_task_brief_is_named_by_its_task_not_its_persona(
    specialist: str, door: str, data: Any
) -> None:
    """A child whose ask is its ``task`` is named by it, under any specialist.

    Whether the ask is a brief's ``task`` (no request), a ``{"task": ...}``
    item, or such an item in a fan-out, under any builtin or saved
    specialist, the child's headline (its card and frame label) is the ask's
    first sentence and never the persona the Host service prepended to
    ``task``. Before the fix the persona was skipped only inside ``request``,
    so the child read "You are acting as the specialist **GENERAL**.".

    Generalises: 56d12d441.
    """
    if data is None:  # host.delegate(name="GENERAL", task=..., context="x")
        text, headline = "Count the reads.", "Count the reads."
    else:
        text, headline = data.draw(_ask())
    spec: dict[str, Any] = {"name": specialist}
    if door == "brief":
        spec.update(task=text, context="x")
    elif door == "item":
        spec["request"] = {"task": text}
    else:
        spec["request"] = ["Another ask.", {"task": text}]

    headlines = [_task_headline(child) for child in _children(spec)]

    assert headline in headlines
    assert not any(line.startswith(PERSONA_OPENER) for line in headlines)


# --- a structured brief -----------------------------------------------------

#: G-69's headings, in the order the child reads them (stated, not imported).
_HEADINGS = (
    ("context", "## Prior context"),
    ("task", "## Current task"),
    ("output_format", "## Output format"),
    ("constraints", "## Constraints"),
)
_TEXT = st.lists(_WORD, min_size=1, max_size=12).map(" ".join)
_SECTION = st.one_of(st.none(), _TEXT)


@given(
    specialist=st.sampled_from(_SPECIALISTS),
    door=st.sampled_from(["task", "request", "fan-out"]),
    context=_SECTION,
    output_format=_SECTION,
    constraints=st.one_of(st.none(), st.lists(_TEXT, min_size=1, max_size=4)),
    data=st.data(),
)
@example(
    specialist="GENERAL",
    door="task",
    context="counts.csv holds the reads",
    output_format=None,
    constraints=["Do not plot"],
    data=None,
).via("4a2ca3513")
def test_a_brief_reaches_every_child_under_fixed_headings(
    specialist: str | None,
    door: str,
    context: str | None,
    output_format: str | None,
    constraints: list[str] | None,
    data: Any,
) -> None:
    """A brief reaches every child under its fixed headings, persona above them.

    Whether the task is the call's ``task``, its ``request``, or each item of
    a fan-out, every child's first message carries exactly the given sections
    under the four fixed headings in their order, the brief's context, output
    format and constraints shared by every item, each child's own task under
    "## Current task", and a named specialist's persona once, above the first
    heading and outside every section.

    Generalises: 4a2ca3513.
    """
    if context is None and output_format is None and constraints is None:
        context = "the brief needs one section"
    if data is None:
        tasks = ["Count the reads."]
    else:
        count = data.draw(st.integers(1, 3)) if door == "fan-out" else 1
        tasks = [data.draw(_ask())[0] for _ in range(count)]
    spec: dict[str, Any] = {
        key: value
        for key, value in (
            ("context", context),
            ("output_format", output_format),
            ("constraints", constraints),
        )
        if value is not None
    }
    if specialist:
        spec["name"] = specialist
    if door == "task":
        spec["task"] = tasks[0]
    elif door == "request":
        spec["request"] = tasks[0]
    else:
        spec["request"] = [
            {"task": task} if number % 2 else task for number, task in enumerate(tasks)
        ]
    given_sections = {
        "context": context,
        "output_format": output_format,
        "constraints": (
            "\n".join(f"- {item.strip()}" for item in constraints)
            if constraints
            else None
        ),
    }

    children = _children(spec)

    assert len(children) == len(tasks)
    for child, task in zip(children, tasks):
        told = _spec_to_task(child)
        first_heading = told.find("## ")
        assert first_heading >= 0, told
        persona, body = told[:first_heading], told[first_heading:]
        if specialist:
            assert persona.startswith(f"{PERSONA_OPENER}{specialist}**.")
        else:
            assert persona == ""
        assert PERSONA_OPENER not in body
        expected = {**given_sections, "task": task}
        present = [(key, heading) for key, heading in _HEADINGS if expected[key]]
        positions = [body.find(f"{heading}\n") for _, heading in present]
        assert -1 not in positions and positions == sorted(positions), body
        assert body.count("## ") == len(present), body
        bounds = [*positions, len(body)]
        for index, (key, heading) in enumerate(present):
            section = body[bounds[index] + len(heading) + 1 : bounds[index + 1]]
            assert section.strip() == str(expected[key]).strip(), (key, body)


@given(
    specialist=st.sampled_from(_SPECIALISTS),
    fan_out=st.booleans(),
    shared_task=st.booleans(),
    ask=_ask(),
)
@example(
    specialist=None,
    fan_out=False,
    shared_task=False,
    ask=("Count the reads.", "Count the reads."),
)
def test_an_item_spelled_with_prompt_reaches_its_child(
    specialist: str | None, fan_out: bool, shared_task: bool, ask: tuple[str, str]
) -> None:
    """A dict item's ``prompt`` is its child's task and names it.

    The Host service decorates ``request``, ``task`` and ``prompt`` alike as
    the spellings a dict item may use; each must reach the child. For any
    ask, alone or in a fan-out beside a request item and a shared brief's
    ``task``, under any specialist or none, the child of ``{"prompt": ...}``
    is told its ask, with the persona exactly when a specialist was named,
    and is named by the ask's first sentence. Before the fix the item's
    ``prompt`` was spread into the child where no reader looked: it was told
    "(no task provided)" and had no name.

    Generalises: 4a2ca3513.
    """
    text, headline = ask
    item = {"prompt": text}
    spec: dict[str, Any] = {"request": ["Another ask.", item] if fan_out else item}
    if specialist:
        spec["name"] = specialist
    if fan_out and shared_task:
        spec["task"] = "Shared brief for every child. Keep it short."

    child = _children(spec)[-1]

    told = _spec_to_task(child)
    assert text.strip() in told
    assert (PERSONA_OPENER in told) == bool(specialist)
    assert _task_headline(child) == headline


# --- a child Cell's observed files ------------------------------------------

_PATH_LIMIT = 256
_PATH_CHARS = 1_024

_PATH = st.one_of(
    st.sampled_from(["counts.csv", "data/reads.tsv", "out/summary.csv", "a b.txt"]),
    st.text(alphabet="abcdef/._-", min_size=1, max_size=12),
)
_ENTRY = st.one_of(
    _PATH,
    _PATH,
    _PATH,
    st.just(""),
    st.just("p" * (_PATH_CHARS + 1)),
    st.just("q" * _PATH_CHARS),
    st.integers(0, 3),
    st.none(),
    st.lists(st.just("nested.csv"), max_size=1),
)
_REPORTED = st.one_of(
    st.lists(_ENTRY, max_size=12),
    st.lists(_PATH, min_size=_PATH_LIMIT - 4, max_size=_PATH_LIMIT + 20, unique=True),
    st.sampled_from([None, "counts.csv", {"counts.csv": 1}, 3]),
)


def _observed(reported: Any) -> list[str]:
    if not isinstance(reported, list):
        return []
    valid = (
        value
        for value in reported[:_PATH_LIMIT]
        if isinstance(value, str) and 0 < len(value) <= _PATH_CHARS
    )
    return list(dict.fromkeys(valid))


@given(
    cells=st.lists(
        st.fixed_dictionaries(
            {},
            optional={"files_read": _REPORTED, "files_written": _REPORTED},
        ),
        min_size=1,
        max_size=4,
    ),
)
@example(
    cells=[{"files_read": ["counts.csv", "counts.csv"], "files_written": ["s.csv"]}],
).via("864fc31a8")
def test_a_child_cell_keeps_the_files_it_read_and_wrote(cells: list[dict]) -> None:
    """A child's Cell row keeps the paths the worker saw it read and write.

    Whatever a delegated Cell's result reports under ``files_read`` and
    ``files_written`` (duplicates, blanks, over-long paths, non-strings, a
    value that is not a list, more entries than the worker keeps), its stored
    row holds, under each key, that key's distinct paths from the worker's
    first 256 entries in order, each at most 1,024 characters, and nothing
    else; the rows are numbered in the order the Cells ran.

    Generalises: 864fc31a8.
    """
    with tempfile.TemporaryDirectory() as tmpdir:
        store = Store(Path(tmpdir) / "cells.db")
        try:
            frame = store.new_frame(kind="delegate", name="child")
            recorder = DelegatedCellRecorder(store, frame)
            for number, reported in enumerate(cells):
                action = SimpleNamespace(language="python", code=f"step_{number} = 1")
                recorder.after(action, None, {"stdout": "", **reported})
            rows = store.list_cells(frame)
        finally:
            store.close()

    assert [row["code"] for row in rows] == [
        f"step_{number} = 1" for number in range(len(cells))
    ]
    for row, reported in zip(rows, cells):
        assert row["files_read"] == _observed(reported.get("files_read"))
        assert row["files_written"] == _observed(reported.get("files_written"))
