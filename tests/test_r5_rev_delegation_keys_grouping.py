"""R5-REV-9: the keys line of a delegation result groups children by their keys.

R4-LEAD-4 added a line under the table naming the keys of each child's
output, one line per shape, with no names when every row answered alike. The
children were grouped by the line's *cut* text: two outputs that shared their
first twelve keys (or their first six inner keys, or their first 40
characters of a key, or their first 320 characters of a line) and differed
after the cut printed as one nameless line, the form that says they are the
same. Grouping is now by every key, typed, and one level into a dict; a line
whose cut text repeats one above it says that they differ in what was cut.

The same round said that each cut came "with a count of what was left out".
Cuts of keys, inner keys, shapes and names do; a long key and a long line are
marked by "…" with no count, and a long key lost its closing quote. It keeps
it now.

Offline: the host call is a stand-in, nothing is delegated.
"""

from __future__ import annotations

import copy

import pytest

from openai4s.sdk.delegation import table
from openai4s.sdk.host import build_host

DIFFERS = " (differs from a line above in what was cut)"
TWELVE = ", ".join(f"'k{index:02d}'" for index in range(12))
SIX = ", ".join(f"'m{index}'" for index in range(6))


def _child(title: str, output) -> dict:
    return {
        "child_id": f"child-{title.lower()}",
        "title": title,
        "task_status": "completed",
        "stop_reason": "submitted",
        "turns": 1,
        "max_turns": 64,
        "artifacts": [],
        "output": output,
    }


def _key_lines(printed: str) -> list[str]:
    return [line for line in printed.splitlines() if line.startswith("output keys")]


def _twelve_and(last: str) -> dict:
    output: dict = {f"k{index:02d}": index for index in range(12)}
    output[last] = True
    return output


def _six_inner_and(last: str) -> dict:
    inner: dict = {f"m{index}": index for index in range(6)}
    inner[last] = True
    return {"metrics": inner}


def test_outputs_that_differ_after_the_twelfth_key_are_not_one_line():
    # The reviewer's case: the 13th key is the one the parent will read.
    printed = table(
        [_child("A", _twelve_and("answer_for_a")), _child("B", _twelve_and("b"))]
    )
    assert _key_lines(printed) == [
        f"output keys · A: {TWELVE}, … +1",
        f"output keys · B: {TWELVE}, … +1" + DIFFERS,
    ]


def test_outputs_that_differ_after_the_sixth_inner_key_are_not_one_line():
    printed = table(
        [_child("A", _six_inner_and("extra_a")), _child("B", _six_inner_and("b"))]
    )
    assert _key_lines(printed) == [
        f"output keys · A: 'metrics' {{{SIX}, … +1}}",
        f"output keys · B: 'metrics' {{{SIX}, … +1}}" + DIFFERS,
    ]


@pytest.mark.parametrize(
    "first, second",
    [
        # The same keys past the cut, in another order.
        (
            {**_twelve_and("x"), "y": 1},
            {**_twelve_and("y"), "x": 1},
        ),
        # Two long keys that are the same for their first 40 characters.
        ({"k" * 100 + "_a": 1}, {"k" * 100 + "_b": 1}),
        # Two lines that are the same for their first 320 characters.
        (
            {f"key_number_{index:02d}_of_a_long_line": 1 for index in range(11)},
            {
                **{f"key_number_{index:02d}_of_a_long_line": 1 for index in range(10)},
                "key_number_10_of_a_long_line_too": 1,
            },
        ),
    ],
    ids=["order past the cut", "a long key", "a long line"],
)
def test_any_difference_hidden_by_a_cut_names_both_children(first, second):
    lines = _key_lines(table([_child("A", first), _child("B", second)]))

    assert len(lines) == 2
    assert lines[0].startswith("output keys · A: ")
    assert lines[1].startswith("output keys · B: ") and lines[1].endswith(DIFFERS)
    # What each line shows is the same: only the note tells them apart.
    assert lines[0][len("output keys · A: ") :] == (
        lines[1][len("output keys · B: ") : -len(DIFFERS)]
    )


def test_children_alike_in_every_key_still_share_their_line():
    # Alike past the cut too: A and C share a line, B has its own.
    printed = table(
        [
            _child("A", _twelve_and("answer")),
            _child("B", _twelve_and("other")),
            _child("C", _twelve_and("answer")),
        ]
    )
    assert _key_lines(printed) == [
        f"output keys · A, C: {TWELVE}, … +1",
        f"output keys · B: {TWELVE}, … +1" + DIFFERS,
    ]


def test_keys_that_are_equal_and_typed_differently_are_not_one_line():
    """R6-REV-10: the decision R5-REV-9 wrote down, which no test held.

    ``1``, ``True`` and ``1.0`` are one key to a dict and three to whoever
    reads an output by the key printed here. Children are grouped by their
    keys as typed: grouped by the key objects, these three would share one
    nameless line showing the first child's spelling.
    """

    printed = table(
        [_child("A", {1: "x"}), _child("B", {True: "x"}), _child("C", {1.0: "x"})]
    )
    assert _key_lines(printed) == [
        "output keys · A: 1",
        "output keys · B: True",
        "output keys · C: 1.0",
    ]
    # One level down as well.
    printed = table([_child("A", {"m": {1: 0}}), _child("B", {"m": {True: 0}})])
    assert _key_lines(printed) == [
        "output keys · A: 'm' {1}",
        "output keys · B: 'm' {True}",
    ]
    # And typed alike, they still share their line.
    printed = table([_child("A", {1: "x"}), _child("B", {1: "y"})])
    assert _key_lines(printed) == ["output keys: 1"]


def test_a_cut_key_keeps_its_closing_quote():
    output = {"k" * 200: 1, "it's " * 20: 2, ("a tuple", "key " * 20): 3, "after": 4}
    (line,) = _key_lines(table([_child("Long keys", output)]))

    # 40 characters each, the last of them the key's own closing character.
    assert line == (
        "output keys: "
        "'kkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkkk…', "
        "\"it's it's it's it's it's it's it's it…\", "
        "('a tuple', 'key key key key key key k…), "
        "'after'"
    )


def test_printing_what_host_delegate_returned_names_both_children():
    answers = [
        _child("A", _twelve_and("answer_for_a")),
        _child("B", _twelve_and("answer_for_b")),
    ]
    host = build_host(lambda method, args: copy.deepcopy(answers))
    results = host.delegate([{"task": "a"}, {"task": "b"}])

    assert _key_lines(str(results)) == [
        f"output keys · A: {TWELVE}, … +1",
        f"output keys · B: {TWELVE}, … +1" + DIFFERS,
    ]
    assert results.raw == answers
