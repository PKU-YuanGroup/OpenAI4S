"""R4-LEAD-5: printing a delegation result does not raise on a deep output.

The compact table (G-71) shows one line of each child's output. For an
output with no ``summary``-like key it serialised the whole output to JSON to
keep 72 characters of it. An output nested deeper than the interpreter
recurses made that raise RecursionError, and ``print(result)`` -- or a cell
that ends in ``result`` -- raised with it: the parent could not look at what
its children returned.

Found by this round's own test of the keys line (R4-LEAD-4) on Python 3.10
and 3.11, where 5000 levels are enough. 3.12 and later take more, so the
depth here is one every supported interpreter refuses.

Offline: the host call is a stand-in, nothing is delegated.
"""

from __future__ import annotations

import json

import pytest

from openai4s.sdk.delegation import table
from openai4s.sdk.host import build_host

#: json.dumps and str() raise RecursionError at this depth on 3.10 .. 3.14.
DEPTH = 200_000
TOO_DEEP = "(nested too deep to show on one line)"


def _deep(depth: int = DEPTH) -> dict:
    deep: dict = {}
    for _ in range(depth):
        deep = {"down": deep}
    return deep


def _child(title: str, output) -> dict:
    return {
        "child_id": f"child-{title[:4].lower()}",
        "title": title,
        "task_status": "completed",
        "stop_reason": "submitted",
        "turns": 2,
        "max_turns": 64,
        "artifacts": [],
        "output": output,
    }


def test_the_depth_is_one_the_interpreter_refuses():
    deep = _deep()
    with pytest.raises(RecursionError):
        json.dumps(deep, default=str)
    with pytest.raises(RecursionError):
        str(deep)


@pytest.mark.parametrize(
    "output",
    [
        {"top": _deep()},
        [1, _deep()],
        # A key JSON refuses sends the line to str(), which is as deep.
        {("not", "a json key"): _deep()},
    ],
    ids=["a dict", "a list", "a dict json refuses"],
)
def test_a_deep_output_prints_as_a_row_that_says_so(output):
    printed = table([_child("Deep", output), _child("Flat", {"summary": "done"})])
    lines = printed.splitlines()

    assert lines[0] == "2 sub-agents · 2 completed"
    assert lines[2].startswith("Deep") and lines[2].endswith(TOO_DEEP)
    assert lines[3].startswith("Flat") and lines[3].endswith("done")


def test_the_keys_of_a_deep_output_are_still_named_two_levels_down():
    printed = table([_child("Deep", {"top": _deep()})])
    assert "output keys: 'top' {'down'}" in printed.splitlines()


def test_a_deep_output_with_a_summary_shows_its_summary():
    output = {"summary": "71 is the twentieth prime", "detail": _deep()}
    printed = table([_child("Deep", output)])
    assert printed.splitlines()[2].endswith("71 is the twentieth prime")
    assert TOO_DEEP not in printed


def test_printing_what_host_delegate_returned_does_not_raise(capsys):
    answer = [_child("Deep", {"top": _deep()}), _child("Flat", {"value": 1})]
    host = build_host(lambda method, args: answer)
    results = host.delegate([{"task": "deep"}, {"task": "flat"}])

    print(results)
    assert TOO_DEEP in capsys.readouterr().out
    assert TOO_DEEP in repr(results) and TOO_DEEP in str(results[0])
    # The data is untouched: only the one-line view gave up.
    assert results[0]["output"]["top"]["down"]["down"] is not None


def test_an_output_that_holds_itself_still_prints():
    # Not deep: json refuses a cycle with ValueError and str() shows "{...}".
    output: dict = {"name": "loop"}
    output["self"] = output
    printed = table([_child("Cycle", output)])
    assert "{...}" in printed.splitlines()[2]
    assert TOO_DEEP not in printed
