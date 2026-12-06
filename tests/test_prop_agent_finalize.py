"""Property tests for the finalize door: what a completion may claim and show.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a claim of executed work accepted from a run that executed nothing | ``test_zero_execution_refuses_every_claim_in_any_spelling`` | 67bfe094e, 983572104, 65a1b89a3 |
| the same for a verb carrying an invisible or dash character | ``test_zero_execution_refuses_a_verb_with_an_invisible_mark`` | 983572104, and the fix that folds them |
| a main table that cannot be drawn as given, at the top or in ``fields`` | ``test_a_main_table_is_judged_by_its_shape_wherever_it_sits`` | 746ba2569, 950fff824, 65a1b89a3 |
"""

from __future__ import annotations

from typing import Any

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.actions import (
    FINALIZE_RESPONSE_NAME,
    FinalizeAction,
    NativeToolCall,
)
from openai4s.agent.finalize import (
    _EXECUTION_CLAIM_STARTERS,
    execute_finalize_action,
    validate_finalize_arguments,
)

_EXECUTION_VERBS = sorted(_EXECUTION_CLAIM_STARTERS)
#: Verbs that describe reasoning over what is in context; no run needed.
_REFLECTIVE_VERBS = [
    "explained",
    "summarised",
    "compared",
    "reviewed",
    "answered",
    "described",
    "outlined",
]
#: The hyphens the bullet reader folds into the ASCII one.
_HYPHENS = ["-", "‐", "‑"]
_OPENERS = ["", "**", '"', "'", "`", "(", "_"]
_CLOSERS = ["", "**", ",", ":", ".", ")", '"', "!"]
_RESTS = ["the stats", "the index", "a summary of the reads", "it"]


@st.composite
def _spelled(draw: Any, verbs: list[str]) -> tuple[str, str]:
    """A bullet opening with ``verb`` as a model may write it, and the verb."""

    verb = draw(st.sampled_from(verbs))
    upper = draw(st.lists(st.booleans(), min_size=len(verb), max_size=len(verb)))
    word = "".join(c.upper() if up else c for c, up in zip(verb, upper))
    if draw(st.booleans()):
        cut = draw(st.integers(1, len(word) - 1))
        word = word[:cut] + draw(st.sampled_from(_HYPHENS)) + word[cut:]
    word = draw(st.sampled_from(_OPENERS)) + word + draw(st.sampled_from(_CLOSERS))
    return f"{word} {draw(st.sampled_from(_RESTS))}", verb


_ARTIFACTS = st.lists(st.sampled_from(["report.md", "fit.png", "art_12"]), min_size=1)
_METRICS = st.dictionaries(
    st.sampled_from(["AUC", "IL6 fold change", "n"]),
    st.floats(-10, 10, allow_nan=False),
    min_size=1,
)
#: Weighted towards no claim, so a single claim alone is drawn often.
_PLACES = st.sampled_from(["absent", "absent", "absent", "top", "fields"])
_COUNT = st.sampled_from([0, 0, 0, 1, 2])


def _call(arguments: dict) -> FinalizeAction:
    return FinalizeAction(
        NativeToolCall(
            id="call_f",
            wire_id="call_f",
            name=FINALIZE_RESPONSE_NAME,
            ordinal=0,
            raw_arguments="{}",
            arguments=arguments,
        )
    )


def _accepted(arguments: dict, evidence: dict) -> bool:
    outcome = execute_finalize_action(_call(arguments), evidence=evidence)
    return outcome.completion is not None


@given(
    bullets=st.lists(
        st.one_of(
            _spelled(_EXECUTION_VERBS),
            _spelled(_REFLECTIVE_VERBS),
            _spelled(_REFLECTIVE_VERBS),
        ),
        min_size=1,
        max_size=4,
    ),
    artifacts=st.tuples(_PLACES, _ARTIFACTS),
    metrics=st.tuples(_PLACES, _METRICS),
    cells=_COUNT,
    tool_calls=_COUNT,
)
@example(
    bullets=[("Re-ran the stats", "reran")],
    artifacts=("absent", ["x"]),
    metrics=("absent", {"n": 1.0}),
    cells=0,
    tool_calls=0,
).via("983572104")
@example(
    bullets=[("Explained the result", "explained")],
    artifacts=("absent", ["x"]),
    metrics=("fields", {"AUC": 0.9}),
    cells=0,
    tool_calls=0,
).via("65a1b89a3")
def test_zero_execution_refuses_every_claim_in_any_spelling(
    bullets, artifacts, metrics, cells, tool_calls
):
    """A run that executed nothing may claim nothing executed, however spelled.

    For any otherwise valid completion, the finalize door refuses it when the
    run recorded no cell and no tool call and any bullet opens with an
    execution verb (in any case, behind any Markdown or quote mark, hyphenated
    anywhere with any hyphen the bullet reader folds), or artifacts or metrics
    are given at the top level or in ``fields``; otherwise it accepts, and any
    recorded cell or tool call makes every such claim acceptable.

    Generalises: 67bfe094e, 983572104, 65a1b89a3.
    """

    arguments: dict[str, Any] = {
        "summary": "The answer.",
        "completion_bullets": [text for text, _verb in bullets],
    }
    fields: dict[str, Any] = {}
    for key, (place, value) in (("artifacts", artifacts), ("metrics", metrics)):
        if place == "top":
            arguments[key] = value
        elif place == "fields":
            fields[key] = value
    if fields:
        arguments["fields"] = fields

    claims = (
        any(verb in _EXECUTION_CLAIM_STARTERS for _text, verb in bullets)
        or artifacts[0] != "absent"
        or metrics[0] != "absent"
    )
    executed = cells + tool_calls > 0
    evidence = {"cells": cells, "tool_calls": tool_calls}

    assert validate_finalize_arguments(arguments) is None
    assert _accepted(arguments, evidence) == (executed or not claims)


_INVISIBLE = ["​", "‍", "⁠", "­", "–", "−", "－"]


@given(
    verb=st.sampled_from([v for v in _EXECUTION_VERBS if v.endswith("ed")]),
    mark=st.sampled_from(_INVISIBLE),
    data=st.data(),
)
@example(verb="computed", mark="​", data=None)
def test_zero_execution_refuses_a_verb_with_an_invisible_mark(verb, mark, data):
    """The same rule for an -ed execution verb carrying an invisible mark.

    The tense rule accepts any word ending in -ed, and the claim check used
    to fold only the three hyphens, so a zero-width space, soft hyphen, word
    joiner, en dash or minus inside an -ed execution verb ("Compu<U+200B>ted")
    passed both with nothing executed. The bullet reader now drops invisible
    format characters and reads every dash and the minus sign as a hyphen
    before either rule runs.

    Generalises: 983572104.
    """

    cut = 5 if data is None else data.draw(st.integers(1, len(verb) - 2))
    bullet = f"{verb[:cut]}{mark}{verb[cut:]} the score".capitalize()
    arguments = {"summary": "The answer.", "completion_bullets": [bullet]}

    assert validate_finalize_arguments(arguments) is None
    assert not _accepted(arguments, {"cells": 0, "tool_calls": 0})


def test_zero_execution_refuses_every_verb_with_any_mark_at_any_cut():
    """The same, exhaustively: every execution verb, -ed or irregular, with
    each of the 7 marks at every position inside it, is read as that verb:
    the bullet passes the tense rule exactly when the plain verb does, and a
    run that executed nothing has it refused; any cell or tool call lets it
    through.

    Domain: the 32 execution verbs x 7 marks x every interior position.
    """

    checked = 0
    for verb in _EXECUTION_VERBS:
        plain = {"summary": "The answer.", "completion_bullets": [f"{verb} it"]}
        plain_valid = validate_finalize_arguments(plain) is None
        for mark in _INVISIBLE:
            for cut in range(1, len(verb)):
                bullet = f"{verb[:cut]}{mark}{verb[cut:]} the score".capitalize()
                arguments = {"summary": "The answer.", "completion_bullets": [bullet]}
                valid = validate_finalize_arguments(arguments) is None
                assert valid == plain_valid, bullet
                if valid:
                    checked += 1
                    assert not _accepted(arguments, {"cells": 0, "tool_calls": 0})
                    assert _accepted(arguments, {"cells": 1, "tool_calls": 0})
    assert checked > 1000


_CELL = st.text(alphabet="abc 12.", max_size=6)


@st.composite
def _table(draw: Any) -> dict:
    """A main table within the schema; its rows may or may not fit."""

    table: dict[str, Any] = {}
    width = draw(st.integers(1, 4))
    if draw(st.booleans()):
        table["columns"] = [f"col{n}" for n in range(width)]
    near = st.integers(max(0, width - 1), width + 1)
    table["rows"] = draw(
        st.lists(
            near.flatmap(lambda n: st.lists(_CELL, min_size=n, max_size=n)), max_size=4
        )
    )
    if not table["rows"] and draw(st.booleans()):
        del table["rows"]
    if draw(st.booleans()):
        table["path"] = draw(st.sampled_from(["results.csv", "out/table.tsv"]))
        if draw(st.booleans()):
            table["max_rows"] = draw(st.integers(1, 50))
    if draw(st.booleans()):
        table["title"] = "Per-sample results"
    return table


def _drawable(table: dict) -> bool:
    rows = table.get("rows") or []
    columns = table.get("columns") or []
    if rows:
        return bool(columns) and all(len(row) == len(columns) for row in rows)
    return bool(table.get("path"))


@given(table=_table())
@example(
    table={
        "columns": ["group", "n", "mean", "sd"],
        "rows": [["Treated", "8", "8", "6.125", "0.604"]],
    }
).via("950fff824")
@example(table={"title": "Results"}).via("746ba2569")
def test_a_main_table_is_judged_by_its_shape_wherever_it_sits(table):
    """A main table is accepted exactly when it can be drawn as given.

    For any table the schema admits, a completion carrying it is accepted
    iff the table has inline rows under its columns with exactly one cell per
    column, or no inline rows and the path of a file to read; and the same
    table inside ``fields`` (which a delegating parent reads lifted to the
    top) gets the same verdict.

    Generalises: 746ba2569, 950fff824, 65a1b89a3.
    """

    base = {"summary": "The table.", "completion_bullets": ["Explained the table."]}
    top = validate_finalize_arguments({**base, "main_table": table})
    nested = validate_finalize_arguments({**base, "fields": {"main_table": table}})

    assert (top is None) == _drawable(table), top
    assert (nested is None) == _drawable(table), nested
