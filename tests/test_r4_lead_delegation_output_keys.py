"""R4-LEAD-4: a delegation result's table names the keys of each output.

The compact table (G-71) shows one line of each child's output and says to
read ``['output']`` by key. It did not say which keys. In a real-model run a
parent asked one child for ``twentieth_prime`` and got the report shape
instead (``summary``, ``findings``, ``metrics`` {``'Twentieth prime'``} ...).
Its next cell read ``output["twentieth_prime"]`` and failed; the one after
read ``output["metrics"]["Twentieth_prime"]`` and failed again. Two failed
cells, each a model call, to learn what one line could have said.

Offline: the host call is a stand-in, nothing is delegated.
"""

from __future__ import annotations

import copy

from openai4s.sdk.delegation import table
from openai4s.sdk.host import build_host


def _child(title: str, output, status: str = "completed", **extra) -> dict:
    child = {
        "child_id": f"child-{title[:4].lower()}",
        "title": title,
        "task_status": status,
        "stop_reason": "submitted",
        "turns": 1,
        "max_turns": 64,
        "artifacts": [],
        "output": output,
    }
    child.update(extra)
    return child


#: The two outputs of the run this was seen in, shortened.
_PRIMES = {
    "summary": "Computed the first 20 primes. The 20th prime is 71.",
    "findings": ["First 20 primes: 2, 3, 5, 7 ...", "20th prime: 71"],
    "metrics": {"Number of primes": 20, "Twentieth prime": 71},
    "main_table": {"title": "First 20 primes", "columns": ["i", "p"], "rows": []},
    "limitations": [],
}
_FACTORIAL = {
    "summary": "20! is exactly 2432902008176640000.",
    "factorial_20": 2432902008176640000,
    "digit_count": 19,
    "method": "math.factorial(20)",
}


def _key_lines(printed: str) -> list[str]:
    return [line for line in printed.splitlines() if line.startswith("output keys")]


def test_each_output_shape_is_named_with_the_child_it_belongs_to():
    printed = table(
        [_child("First 20 primes", _PRIMES), _child("20 factorial", _FACTORIAL)]
    )
    lines = _key_lines(printed)

    assert lines == [
        "output keys · First 20 primes: 'summary', 'findings', "
        "'metrics' {'Number of primes', 'Twentieth prime'}, "
        "'main_table' {'title', 'columns', 'rows'}, 'limitations'",
        "output keys · 20 factorial: 'summary', 'factorial_20', "
        "'digit_count', 'method'",
    ]
    # What the parent asked for is visibly not there, and the key that is
    # there is spelled as it must be typed: with its space.
    assert "twentieth_prime" not in printed
    assert "'Twentieth prime'" in printed
    # The keys sit between the rows and the closing hint.
    rows = printed.splitlines()
    assert rows[-1].startswith("(each row is a dict")
    assert rows[-3:-1] == lines


def test_children_that_answered_alike_share_one_line_with_no_names():
    printed = table([_child(name, dict(_FACTORIAL)) for name in ("A", "B", "C")])
    assert _key_lines(printed) == [
        "output keys: 'summary', 'factorial_20', 'digit_count', 'method'"
    ]


def test_a_child_with_no_keyed_output_gets_no_line_and_the_rest_are_named():
    children = [
        _child("Answered", {"summary": "done", "rows": 3}),
        _child("Failed", None, status="failed", error="no_progress"),
        _child("Plain", "just a sentence"),
        _child("Empty", {}),
        _child("Listed", [{"a": 1}]),
    ]
    assert _key_lines(table(children)) == ["output keys · Answered: 'summary', 'rows'"]
    # Nothing keyed at all: no line, and the table is as it was.
    assert _key_lines(table(children[1:])) == []


def test_a_key_is_shown_the_way_it_is_typed():
    output = {
        "with space": 1,
        "under_score": 2,
        "two  spaces": 3,
        "line\nbreak": 4,
        "it's": 5,
        7: "a key that is not text",
    }
    (line,) = _key_lines(table([_child("Odd keys", output)]))
    assert line == (
        "output keys: 'with space', 'under_score', 'two  spaces', "
        "'line\\nbreak', \"it's\", 7"
    )


def test_a_wide_output_is_cut_with_a_count_of_what_was_left_out():
    wide = {f"key_{index:02d}": index for index in range(30)}
    wide["nested"] = {f"inner_{index:02d}": index for index in range(20)}
    wide = {"nested": wide.pop("nested"), **wide}
    (line,) = _key_lines(table([_child("Wide", wide)]))

    assert "'nested' {'inner_00', 'inner_01', 'inner_02', 'inner_03', " in line
    assert "'inner_05', … +14}" in line and "'inner_06'" not in line
    assert "'key_10', … +19" in line and "'key_11'" not in line

    long_key = {"k" * 200: 1, "after": 2}
    (line,) = _key_lines(table([_child("Long key", long_key)]))
    assert "k" * 60 not in line and "…" in line and "'after'" in line
    assert len(line) < 200


def test_only_one_level_below_a_key_is_named():
    output = {"outer": {"middle": {"inner": {"deepest": 1}}, "flat": 2}}
    (line,) = _key_lines(table([_child("Nested", output)]))
    assert line == "output keys: 'outer' {'middle', 'flat'}"


def test_a_line_of_keys_has_a_longest_length():
    inner = {
        f"inner_key_number_{index:02d}_of_this_output": index for index in range(6)
    }
    output = {
        f"outer_key_number_{index:02d}_of_this_output": dict(inner)
        for index in range(12)
    }
    (line,) = _key_lines(table([_child("Long line", output)]))
    assert len(line) == len("output keys: ") + 320
    assert line.endswith("…")


def test_many_shapes_and_many_names_are_cut_too():
    six = [_child(f"Child {index}", {f"only_{index}": index}) for index in range(6)]
    lines = _key_lines(table(six))
    assert lines[:4] == [
        f"output keys · Child {index}: 'only_{index}'" for index in range(4)
    ]
    assert lines[4:] == ["output keys: … +2 more shapes (read each row's ['output'])"]

    alike = [_child(f"Same {index}", {"value": index}) for index in range(5)]
    other = [_child("Other", {"different": 1})]
    lines = _key_lines(table(alike + other))
    assert lines == [
        "output keys · Same 0, Same 1, Same 2, +2: 'value'",
        "output keys · Other: 'different'",
    ]


def test_printing_what_host_delegate_returned_shows_the_keys():
    answers = [_child("First 20 primes", _PRIMES), _child("20 factorial", _FACTORIAL)]
    host = build_host(lambda method, args: copy.deepcopy(answers))
    results = host.delegate([{"task": "primes"}, {"task": "factorial"}])

    assert len(_key_lines(str(results))) == 2
    # One child printed by itself: its keys, no name (it is the only row).
    assert _key_lines(str(results[1])) == [
        "output keys: 'summary', 'factorial_20', 'digit_count', 'method'"
    ]
    # The result is the same data: the keys were read, nothing was changed.
    assert results.raw == answers
    assert results[0]["output"]["metrics"]["Twentieth prime"] == 71
