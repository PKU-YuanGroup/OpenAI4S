"""G-71: a delegation result prints as a compact table, and stays the dict.

Three children's results printed as 156 lines of JSON (`child_id`,
`stop_reason`, `environment`, `artifact_evidence` …) in the cell output.
``host.delegate`` and ``host.collect`` now answer with the same dict/list,
whose printed form is one row per child.
"""

from __future__ import annotations

import copy
import json
import pickle

import pytest

from openai4s.sdk.delegation import DelegationResult, DelegationResults, table
from openai4s.sdk.host import build_host


def _envelope(title: str, status: str, **extra) -> dict:
    envelope = {
        "child_id": f"child-{title[:3].lower()}",
        "name": "GENERAL",
        "title": title,
        "role": "GENERAL",
        "stop_reason": "submitted" if status == "completed" else "no_progress",
        "task_status": status,
        "output": {"summary": f"{title}: 1500 rows, FDR 0.049", "rows": 1500},
        "completion_bullets": ["Ran the simulation"],
        "final_message": None,
        "frame_id": "f-child",
        "turns": 3,
        "max_turns": 64,
        "environment": {"python": "/envs/sci/bin/python", "env_name": "sci"},
        "limitations": [],
        "artifacts": ["sim.csv"],
        "artifact_refs": [],
        "artifact_evidence": {"items": [{"filename": "sim.csv"}] * 5},
    }
    envelope.update(extra)
    return envelope


_RESULTS = [
    _envelope("Independent", "completed"),
    _envelope("Positive corr", "completed"),
    _envelope(
        "Negative corr",
        "failed",
        output=None,
        error="no_progress: the child kept repeating the same action",
    ),
]


def _host_answering(answer):
    calls = []

    def host_call(method, args):
        calls.append((method, args))
        return copy.deepcopy(answer)

    return build_host(host_call), calls


def test_printing_a_fanout_is_one_row_per_child():
    host, calls = _host_answering(_RESULTS)
    results = host.delegate(
        [{"request": "a"}, {"request": "b"}, {"request": "c"}], name="GENERAL"
    )
    assert calls[0][0] == "delegate"

    printed = str(results)
    lines = printed.splitlines()
    # A title, a header, three rows, the outputs' keys (R4-LEAD-4) and one
    # hint -- not 156 lines of JSON.
    assert len(lines) == 7, printed
    assert lines[5] == "output keys · Independent, Positive corr: 'summary', 'rows'"
    assert lines[0] == "3 sub-agents · 2 completed"
    assert "Independent" in lines[2] and "completed" in lines[2]
    assert "Negative corr" in lines[4] and "failed" in lines[4]
    assert "error: no_progress" in lines[4]
    assert "1500 rows" in lines[2]
    assert "artifact_evidence" not in printed and "/envs/" not in printed
    assert repr(results) == printed


def test_the_result_is_still_the_dict_and_the_list():
    host, _calls = _host_answering(_RESULTS)
    results = host.delegate(["a", "b", "c"])
    assert isinstance(results, list) and isinstance(results, DelegationResults)
    assert len(results) == 3
    first = results[0]
    assert isinstance(first, dict) and isinstance(first, DelegationResult)
    assert first["task_status"] == "completed"
    assert first.get("output")["rows"] == 1500
    assert [child["title"] for child in results] == [
        "Independent",
        "Positive corr",
        "Negative corr",
    ]
    # Serialisation is unchanged, and the full structure is one attribute away.
    assert json.loads(json.dumps(results)) == _RESULTS
    assert results.raw == _RESULTS and type(results.raw[0]) is dict
    assert first.raw == _RESULTS[0]
    assert pickle.loads(pickle.dumps(results)) == _RESULTS


def test_a_single_child_and_collect_print_compactly():
    host, _calls = _host_answering(_RESULTS[0])
    one = host.delegate("Simulate the independent case.")
    assert isinstance(one, DelegationResult)
    assert str(one).splitlines()[0] == "1 sub-agent · 1 completed"
    assert len(str(one).splitlines()) == 5

    host, calls = _host_answering(_RESULTS[1:])
    collected = host.collect(["child-pos", "child-neg"], timeout=0)
    assert calls[0][0] == "collect"
    assert len(str(collected).splitlines()) == 6


def test_an_empty_collect_is_still_the_printable_list():
    host, _calls = _host_answering([])
    collected = host.collect([])
    assert isinstance(collected, DelegationResults)
    assert collected == [] and collected.raw == []
    assert json.dumps(collected) == "[]"
    assert str(collected).splitlines()[0] == "0 sub-agents · 0 completed"
    assert repr(collected) == str(collected)


@pytest.mark.parametrize(
    ("arguments", "sent"),
    [
        ((), {}),
        ((None,), {}),
        (([],), {"childIds": []}),
        (("child-pos",), {"childIds": ["child-pos"]}),
        ((["child-pos", "child-neg"],), {"childIds": ["child-pos", "child-neg"]}),
    ],
    ids=["omitted", "none", "empty", "one", "several"],
)
def test_collect_sends_an_empty_list_and_leaves_out_none(arguments, sent):
    """The Host reads a missing `child_ids` as every child and `[]` as none,
    so the SDK must not drop an empty list the way it drops a None."""
    host, calls = _host_answering([])
    host.collect(*arguments, timeout=0)
    assert calls == [("collect", [{**sent, "timeout": 0}])]


def test_other_answers_pass_through_and_odd_rows_do_not_break_the_table():
    host, _calls = _host_answering({"error": "host.delegate not available"})
    assert type(host.delegate("x")) is dict
    printed = table([{"child_id": "c-1", "status": "running"}, "not a dict"])
    assert "c-1" in printed and "running" in printed
