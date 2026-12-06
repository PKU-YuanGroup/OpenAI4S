"""Properties of the evidence a completion is checked against.

A finalize that claims work is accepted only on evidence: executed cells and
tool calls counted by the executor, and files the submission names that this
run can be shown to have produced. Both ends have counted what was not there:
a denied or failed tool call scored as execution, and a claim buried deep in
the output, behind decoys, or pointing outside the workspace passed unchecked.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A tool call that was refused, failed or never dispatched counts as execution evidence | `test_only_a_call_that_ran_ok_counts_as_execution_evidence` | c2b6b2243 |
| A submission is accepted with an unbacked file claim (deep, behind decoys, or outside the workspace) | `test_a_submission_is_accepted_only_when_every_claim_is_backed` | 03ead7bb8 |
"""

from __future__ import annotations

import itertools
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.actions import NativeToolBatch, NativeToolCall
from openai4s.agent.finalize import execution_evidence
from openai4s.agent.models import ModelReply, RunState
from openai4s.agent.runtime import LocalActionExecutor
from openai4s.host import completion
from openai4s.host.completion import SubmissionEvidence, reconcile_submission_claims
from openai4s.server.agent_run import WebActionExecutor, WebEventSink

# --- what an executor counts as execution -----------------------------------

_DENIAL = "Permission denied: approval required but no interactive channel is attached"

#: How one call ends. ``ok``: the dispatcher returned a result. ``denied``:
#: the permission gate refused it. ``raised``: the dispatch raised.
#: ``soft``: an ``{"error"}`` result. The rest never reach the dispatcher: a
#: no-op edit its precheck refuses, a tool name that does not exist, and
#: arguments of the wrong type.
_KINDS = ["ok", "denied", "raised", "soft", "noop-edit", "unknown", "bad-args"]


def _native_call(index: int, kind: str) -> tuple[str, dict[str, Any]]:
    if kind == "denied":
        return "write_file", {"path": f"denied-{index}.csv", "content": "x,y\n"}
    if kind == "noop-edit":
        return "edit_file", {"path": "a.txt", "old_string": "s", "new_string": "s"}
    if kind == "unknown":
        return "run_python_cell", {"code": "print(1)"}
    if kind == "bad-args":
        return "list_dir", {"path": ["not", "a", "path"]}
    return "list_dir", {"path": f"{kind}-{index}"}


class _Host:
    """A HostDispatcher double whose answer the call's own path names."""

    last_output = None

    def __init__(self) -> None:
        self.answered_ok = 0

    def __call__(self, method: str, args: Any) -> Any:
        spec = args[0] if isinstance(args, list) and args else {}
        path = str(spec.get("path", "")) if isinstance(spec, dict) else ""
        if path.startswith("raised"):
            raise RuntimeError("the dispatcher failed")
        if path.startswith("denied"):
            return {"error": _DENIAL}
        if path.startswith("soft"):
            return {"error": "no such directory"}
        self.answered_ok += 1
        return {"entries": []}


class _NeverKernel:
    generation = 0

    def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("a tool turn started a kernel")


def _executor(kind: str, host: _Host) -> Any:
    if kind == "cli":
        return LocalActionExecutor(
            _NeverKernel(),
            host,
            lambda code, messages: None,
            lambda code: {"error": "R must not start"},
        )
    return WebActionExecutor(
        dispatcher=lambda: host,
        apply_pending=lambda: None,
        execute_cell=lambda action: (_ for _ in ()).throw(
            AssertionError("a tool turn ran a cell")
        ),
        events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
        prose_nudge="nudge",
        explore_nudge="explore",
    )


@given(
    executor=st.sampled_from(["cli", "web"]),
    turns=st.lists(
        st.tuples(
            st.sampled_from(["native", "legacy"]),
            st.lists(st.sampled_from(_KINDS), min_size=1, max_size=4),
        ),
        min_size=1,
        max_size=3,
    ),
)
@example(executor="cli", turns=[("native", ["denied"])]).via("c2b6b2243")
@example(executor="web", turns=[("native", ["ok", "raised", "soft"])]).via("c2b6b2243")
@example(executor="cli", turns=[("legacy", ["denied", "ok"])]).via("c2b6b2243")
def test_only_a_call_that_ran_ok_counts_as_execution_evidence(executor, turns):
    """On either executor, over native batches and text-parsed tool calls
    alike, the execution evidence a finalize is checked against counts
    exactly the tool calls whose dispatch answered without an error: a
    denied, raised or soft-failed call, and one that never reached the
    dispatcher, counts for nothing, and no cell is counted.

    Generalises: c2b6b2243
    """

    host = _Host()
    runner = _executor(executor, host)
    state = RunState([])
    for turn, (mode, kinds) in enumerate(turns):
        calls = [_native_call(index, kind) for index, kind in enumerate(kinds)]
        if mode == "native":
            batch = tuple(
                NativeToolCall(
                    id=f"t-{turn}-{index}",
                    wire_id=f"wire-{turn}-{index}",
                    name=name,
                    ordinal=index,
                    raw_arguments=json.dumps(arguments),
                    arguments=arguments,
                    parse_error=None,
                )
                for index, (name, arguments) in enumerate(calls)
            )
            runner.execute(NativeToolBatch(batch), ModelReply(tool_calls=batch), state)
        else:
            content = "\n".join(
                "```tool\n"
                + json.dumps({"name": name, "arguments": arguments})
                + "\n```"
                for name, arguments in calls
            )
            runner.execute(None, ModelReply(content=content), state)

    assert execution_evidence(state.metadata) == {
        "cells": 0,
        "tool_calls": host.answered_ok,
    }


# --- the file claims a submission makes --------------------------------------

#: The node budget lowered from 65,536 so that a decoy wall that overruns it
#: fits in a test; the rule (an output too large to walk is refused) is the
#: same at any budget.
_NODE_BUDGET = 64
_BACKED = ["made.csv", "sub/plot.png", "artifact-1", "<root>/made.csv"]
_UNBACKED = [
    "fabricated.csv",
    "../outside/secret.csv",
    "sub/../../outside/secret.csv",
    "<outside>/secret.csv",
]
_KEYS = ["files", "figures", "artifacts"]


@pytest.fixture(scope="module")
def claim_roots(tmp_path_factory):
    base = tmp_path_factory.mktemp("prop-evidence")
    root = base / "ws"
    (root / "sub").mkdir(parents=True)
    (root / "made.csv").write_text("a,b\n1,2\n", encoding="utf-8")
    (root / "sub" / "plot.png").write_bytes(b"\x89PNG")
    outside = base / "outside"
    outside.mkdir()
    (outside / "secret.csv").write_text("not this run's\n", encoding="utf-8")
    return root, outside


def _wrap(value: Any, depth: int) -> Any:
    for level in range(depth):
        value = {"more": value} if level % 2 else [value]
    return value


def _shape(value: Any, depth: int = 0) -> tuple[int, int]:
    """(containers, deepest container depth) of ``value``."""

    if isinstance(value, dict):
        children: Any = value.values()
    elif isinstance(value, (list, tuple)):
        children = value
    else:
        return 0, -1
    count, deepest = 1, depth
    for child in children:
        child_count, child_deepest = _shape(child, depth + 1)
        count += child_count
        deepest = max(deepest, child_deepest)
    return count, deepest


_CLAIM = st.tuples(
    st.sampled_from(_KEYS),
    st.sampled_from(_BACKED + _UNBACKED),
    st.sampled_from([0, 1, 3, 22, 23, 24, 30]),
)


@given(
    claims=st.lists(_CLAIM, min_size=1, max_size=3),
    decoys=st.sampled_from([0, 3, 70]),
)
@example(claims=[("files", "fabricated.csv", 30)], decoys=0).via("03ead7bb8")
@example(claims=[("files", "fabricated.csv", 1)], decoys=70).via("03ead7bb8")
@example(claims=[("files", "<outside>/secret.csv", 0)], decoys=0).via("03ead7bb8")
@example(claims=[("figures", "../outside/secret.csv", 0)], decoys=0).via("03ead7bb8")
def test_a_submission_is_accepted_only_when_every_claim_is_backed(
    claim_roots, claims, decoys
):
    """A submitted output is refused while any file or artifact it names is
    not backed by this run (the artifact store, or a file that resolves
    inside the workspace), wherever the claim sits and however many
    containers come before it; an output too large or too deep to walk is
    refused; a small, shallow output whose every claim is backed is accepted.

    Generalises: 03ead7bb8
    """

    root, outside = claim_roots

    def spelled(claim: str) -> str:
        return claim.replace("<root>", str(root)).replace("<outside>", str(outside))

    output = {
        "summary": "The analysis is done.",
        "decoys": [{} for _ in range(decoys)],
        "details": [
            _wrap({key: [spelled(claim)]}, depth) for key, claim, depth in claims
        ],
    }
    evidence = SubmissionEvidence(frozenset({"artifact-1"}), (root,))
    with patch.object(completion, "_CLAIM_WALK_MAX_NODES", _NODE_BUDGET):
        verdict = reconcile_submission_claims({"output": output}, evidence)

    containers, deepest = _shape(output)
    if any(claim in _UNBACKED for _key, claim, _depth in claims):
        assert verdict is not None
    elif containers <= _NODE_BUDGET and deepest <= completion._CLAIM_WALK_MAX_DEPTH:
        assert verdict is None
    else:
        assert verdict is not None


def test_the_claim_roots_are_what_the_property_assumes(claim_roots):
    root, outside = claim_roots
    assert (root / "made.csv").is_file()
    assert (root / "sub/../../outside/secret.csv").resolve() == (
        outside / "secret.csv"
    ).resolve()
    assert not Path(root, "fabricated.csv").exists()
