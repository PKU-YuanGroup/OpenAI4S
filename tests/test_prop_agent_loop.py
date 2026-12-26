"""Property tests for the agent loop: which cell runs, and when a turn stops.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a fence line quoted inside a cell cuts the cell or runs the quote | ``test_a_complete_cell_is_extracted_whole`` | 91c47be85, a3e637073 |
| a completion accepted beside a cell that never ran | ``test_a_finalize_beside_a_complete_cell_is_refused`` | a5e5efb7d |
| the no-progress circuit rebuilt from the ledger differs from the live one | ``test_the_rebuilt_circuit_is_the_live_circuit`` | b64e123ad, e4be8d2e8, c334c04df, 0677aec55, 3ef973ef2 |
| a loop the circuit never stops runs the turn to max_turns | ``test_a_repeated_reply_ends_the_turn_as_no_progress`` | c334c04df, cebc0b71e, e7d7b9c07, b4fd52d7d |
| the same for two calls sent alternately | ``test_two_alternating_calls_end_the_turn_as_no_progress`` | c334c04df, cebc0b71e, and the fix that counts a cycle of two |
| two calls sent alternately stopped while one of their answers moves | ``test_alternating_calls_whose_answer_moves_never_trip`` | the same fix |
"""

from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.actions import (
    CodeCell,
    FinalizeAction,
    NativeToolBatch,
    NativeToolCall,
    extract_action,
    route_action,
)
from openai4s.agent.engine import AgentEngine
from openai4s.agent.finalize import execute_finalize_action
from openai4s.agent.ledger import RuntimeActionLedger, restore_progress_circuit
from openai4s.agent.models import ExecutionOutcome, RunState
from openai4s.agent.progress_circuit import (
    NO_PROGRESS_STOP_REASON,
    ProgressCircuit,
    attach_progress_circuit,
    circuit_from_state,
)
from openai4s.agent.recovery import progress_stop_detail
from openai4s.store import Store

# --- cells in a reply ------------------------------------------------------

#: Lines a report template or a docstring may quote inside a string literal.
_QUOTED_LINES = [
    "```",
    "```python",
    "```tool",
    "```r",
    "```json",
    "````",
    "~~~",
    "   ```",
    '{"tool": "web_fetch", "arguments": {}}',
    "| a | b |",
    "plain words",
    "",
]
_PY_CODE = [
    "x = 1",
    "print(x)",
    "def f(a):",
    "    return a + 1",
    "s = 'a ``` b'",
    "# a comment with ``` in it",
    'rows = ["```", "~~~"]',
]
_R_CODE = [
    "x <- 1",
    "print(x)",
    "f <- function(a) a + 1",
    "# a comment with ``` in it",
    "s <- 'a ``` b'",
]
_PROSE = st.lists(
    st.sampled_from(
        [
            "Here is the analysis.",
            "It reads the CSV and fits the model.",
            "# Plan",
            "- step one",
            "",
        ]
    ),
    max_size=3,
)
#: A fenced example the prose quotes; never executable. (A bare outer fence
#: is not one: a bare block is a Python cell.)
_QUOTED_EXAMPLES = [
    ["````markdown", "```python", "print('example')", "```", "````"],
    ["````md", "```", "print('example')", "```", "````"],
    ["~~~", "```python", "print('example')", "```", "~~~"],
    ["~~~", "```", "print('example')", "```", "~~~"],
    ["```text", "print('not code')", "```"],
]


@st.composite
def _python_body(draw: Any) -> list[str]:
    lines: list[str] = []
    for _ in range(draw(st.integers(1, 4))):
        if draw(st.booleans()):
            lines.append(draw(st.sampled_from(_PY_CODE)))
            continue
        quote = draw(st.sampled_from(['"""', "'''"]))
        lines.append(f"template = {quote}")
        lines.extend(draw(st.lists(st.sampled_from(_QUOTED_LINES), max_size=5)))
        lines.append(quote)
    return lines


@st.composite
def _r_body(draw: Any) -> list[str]:
    lines: list[str] = []
    for _ in range(draw(st.integers(1, 4))):
        kind = draw(st.sampled_from(["code", "string", "raw"]))
        if kind == "code":
            lines.append(draw(st.sampled_from(_R_CODE)))
            continue
        opener, closer = (
            ('template <- "', '"') if kind == "string" else ('t <- r"(', ')"')
        )
        lines.append(opener)
        lines.extend(draw(st.lists(st.sampled_from(_QUOTED_LINES), max_size=5)))
        lines.append(closer)
    return lines


@st.composite
def _reply_with_cell(draw: Any) -> tuple[str, CodeCell]:
    """A reply carrying one complete cell, and that cell."""

    info, language, body = draw(
        st.one_of(
            st.tuples(
                st.sampled_from(["python", "py", ""]), st.just("python"), _python_body()
            ),
            st.tuples(st.just("r"), st.just("r"), _r_body()),
        )
    )
    lines = list(draw(_PROSE))
    if draw(st.booleans()):
        lines.extend(draw(st.sampled_from(_QUOTED_EXAMPLES)))
    lines += [f"```{info}", *body, "```"]
    lines += draw(_PROSE)
    if draw(st.booleans()):
        # A second cell: one cell runs per step, the first.
        lines += ["```python", "print('second')", "```"]
    return "\n".join(lines), CodeCell(language, "\n".join(body) + "\n")


@given(reply=_reply_with_cell())
@example(
    reply=(
        '```python\nreport = """\n```\ncode\n```\n"""\nprint(report)\n```',
        CodeCell("python", 'report = """\n```\ncode\n```\n"""\nprint(report)\n'),
    )
).via("91c47be85")
@example(
    reply=(
        "```python\ndoc = '''\n```tool\n{}\n```\n'''\n```",
        CodeCell("python", "doc = '''\n```tool\n{}\n```\n'''\n"),
    )
).via("a3e637073")
def test_a_complete_cell_is_extracted_whole(reply):
    """The first complete cell of a reply runs exactly as written.

    For any reply of prose, fenced examples quoted under a longer or tilde
    fence, and a complete Python or R cell whose string literals hold fence
    lines of any kind (followed perhaps by a second cell), the cell routed
    for execution is that first cell, byte for byte.

    Generalises: 91c47be85, a3e637073.
    """

    text, cell = reply
    assert extract_action(text) == cell
    assert route_action(text, ()) == cell


@pytest.mark.stubbed_backend
@given(reply=_reply_with_cell(), prose=_PROSE, example_lines=st.booleans())
@example(
    reply=(
        "Plotting it now.\n```python\nprint(1)\n```",
        CodeCell("python", "print(1)\n"),
    ),
    prose=["The growth curves differ."],
    example_lines=False,
).via("a5e5efb7d")
def test_a_finalize_beside_a_complete_cell_is_refused(reply, prose, example_lines):
    """A completion is never accepted from a reply whose cell did not run.

    For any reply carrying a complete cell beside a valid
    ``finalize_response`` call, the finalize is refused as a repairable
    error and no completion is recorded; the same finalize beside prose that
    only quotes fenced examples is accepted.

    Generalises: a5e5efb7d.
    """

    text, _cell = reply
    arguments = {"summary": "The answer.", "completion_bullets": ["Explained it."]}
    call = NativeToolCall(
        id="call_f",
        wire_id="call_f",
        name="finalize_response",
        ordinal=0,
        raw_arguments=json.dumps(arguments),
        arguments=arguments,
    )
    action = route_action(text, (call,))
    assert isinstance(action, FinalizeAction)

    beside_cell = execute_finalize_action(action, reply_content=text)
    assert beside_cell.completion is None
    assert beside_cell.history_messages[0]["is_error"] is True

    quoted = list(prose)
    if example_lines:
        quoted += _QUOTED_EXAMPLES[0]
    beside_prose = execute_finalize_action(action, reply_content="\n".join(quoted))
    assert beside_prose.completion is not None


# --- the no-progress circuit ----------------------------------------------

_PROMISE = "Now I will run Python in the kernel to compute it."
_LONG = ("The same long analysis paragraph continues here. " * 12).strip()
_CALLS = {
    "list": ("list_dir", {"path": "."}),
    "query": ("query", {"sql": "SELECT 1"}),
    "glob": ("glob_files", {"pattern": "*.csv"}),
    "skills": ("search_skills", {"query": "plot"}),
}
_RESULTS = [
    "ok",
    "ok",
    "listing: a.csv b.csv",
    "[Tool error] not found: notes.txt",
    "[Tool error] timed out after 12 s",
    "[Tool error] timed out after 31 s",
]
_FINALIZE_ARGUMENTS = {
    "valid": {"summary": "Done.", "completion_bullets": ["Explained the result."]},
    "invalid": {"output": "x"},
}


def _call(turn: int, name: str, arguments: dict | None, parse_error=None) -> dict:
    raw = "{bad" if parse_error else json.dumps(arguments)
    return {
        "id": f"call_{turn}",
        "wire_id": f"call_{turn}",
        "name": name,
        "ordinal": 0,
        "raw_arguments": raw,
        "arguments": None if parse_error else arguments,
        "parse_error": parse_error,
        "provider_meta": {},
    }


def _reply(turn: int, spec: tuple) -> dict:
    """The model reply a script step describes."""

    kind = spec[0]
    content = ""
    calls: list[dict] = []
    if kind == "call":
        _kind, key, text, offset = spec
        name, arguments = _CALLS.get(key, ("read_text_file", {"path": "notes.txt"}))
        if key == "read":
            arguments = {**arguments, "offset": offset}
        content = text
        calls = [_call(turn, name, arguments)]
    elif kind == "malformed":
        calls = [_call(turn, spec[1], None, parse_error="invalid JSON in arguments")]
    elif kind == "finalize":
        if spec[1] == "malformed":
            calls = [_call(turn, "finalize_response", None, "invalid JSON")]
        else:
            calls = [_call(turn, "finalize_response", _FINALIZE_ARGUMENTS[spec[1]])]
    elif kind == "cell":
        content = "```python\nprint(1)\n```"
    elif kind == "run_cell":
        calls = [_call(turn, "run_cell", {"language": "python", "code": "print(1)"})]
    else:
        content = spec[1]
    message: dict = {"role": "assistant", "content": content}
    if calls:
        message["tool_calls"] = calls
    return {
        "content": content,
        "reasoning": None,
        "usage": {"input_tokens": 10, "output_tokens": 2},
        "finish_reason": "tool_calls" if calls else "stop",
        "raw": {},
        "tool_calls": calls,
        "assistant_message": message,
    }


class _ScriptedModel:
    def __init__(self, steps: list[tuple], *, cycle: bool = False) -> None:
        self.steps = steps
        self.cycle = cycle
        self.calls = 0

    def complete(self, messages, on_delta, **_offer):
        del messages, on_delta
        if not self.cycle and self.calls >= len(self.steps):
            raise AssertionError("called after the script ended")
        spec = self.steps[self.calls % len(self.steps)]
        self.calls += 1
        return _reply(self.calls, spec)


class _ScriptedExecutor:
    """Answers each native call with the next scripted result (or a fixed one)."""

    def __init__(self, results: list[str] | None = None) -> None:
        self.results = list(results or [])

    def execute(self, action, reply, state):
        del reply, state
        if isinstance(action, FinalizeAction):
            return execute_finalize_action(action)
        if not isinstance(action, NativeToolBatch):
            return ExecutionOutcome()
        history = []
        for call in action.calls:
            if call.parse_error is not None or call.arguments is None:
                text = f"[Tool error] {call.name}: {call.parse_error}"
            elif self.results:
                text = self.results.pop(0)
            else:
                text = f"{call.name} answered"
            history.append(
                {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "wire_id": call.wire_id,
                    "name": call.name,
                    "content": text,
                    "is_error": text.startswith("[Tool error]"),
                }
            )
        return ExecutionOutcome(tuple(history))


_STEP = st.one_of(
    st.tuples(
        st.just("call"),
        st.sampled_from([*_CALLS, "read"]),
        st.sampled_from(["", _PROMISE, "Looking around."]),
        st.integers(0, 3).map(lambda n: 40 * n),
    ),
    st.tuples(st.just("malformed"), st.sampled_from(["list_dir", "query"])),
    st.tuples(st.just("finalize"), st.sampled_from(["invalid", "malformed", "valid"])),
    st.tuples(st.just("cell")),
    st.tuples(st.just("run_cell")),
    st.tuples(
        st.just("prose"), st.sampled_from(["", "Thinking.", _LONG, _LONG + " B"])
    ),
)


@contextmanager
def _ran(
    steps, results, *, cycle=False, grace=False, max_turns=None
) -> Iterator[tuple]:
    """Run a script against a real Action Ledger in a throwaway database."""

    with tempfile.TemporaryDirectory() as directory:
        store = Store(Path(directory) / "ledger.db")
        try:
            root = store.new_frame(project_id="default", status="ready")
            ledger = RuntimeActionLedger(store, root, "turn-1")
            user = {"role": "user", "content": "Analyse the table."}
            ledger.append_user(user)
            state = RunState([user], max_turns=max_turns or len(steps))
            if grace:
                attach_progress_circuit(state, ProgressCircuit(corrective_grace=True))
            model = _ScriptedModel(steps, cycle=cycle)
            engine = AgentEngine(model, _ScriptedExecutor(results), event_sink=ledger)
            result = engine.run(state)
            yield store, root, state, model, result
        finally:
            store.close()


@pytest.mark.stubbed_backend
@given(
    steps=st.lists(_STEP, min_size=1, max_size=12),
    results=st.lists(st.sampled_from(_RESULTS), max_size=12),
    grace=st.booleans(),
)
@example(
    steps=[("call", "list", _PROMISE, 0)] * 3,
    results=[],
    grace=False,
).via("b64e123ad")
@example(
    steps=[("call", "query", "", 0)] * 4,
    results=["ok"] * 4,
    grace=False,
).via("e4be8d2e8")
@example(
    steps=[("finalize", "invalid")] * 2,
    results=[],
    grace=False,
).via("c334c04df")
@example(
    steps=[("call", "read", "", 0)] * 3,
    results=["[Tool error] not found: notes.txt"] * 3,
    grace=True,
).via("0677aec55")
@example(
    steps=[("call", "list", "", 0), ("call", "query", "", 0)] * 6,
    results=["same"] * 12,
    grace=False,
)
@example(
    steps=[
        ("call", "list", _PROMISE, 0),
        ("call", "glob", _PROMISE, 0),
        ("run_cell",),
        ("call", "query", "", 0),
    ],
    results=[],
    grace=False,
).via("3ef973ef2")
@example(
    steps=[
        ("finalize", "invalid"),
        ("finalize", "invalid"),
        ("malformed", "list_dir"),
        ("finalize", "invalid"),
    ],
    results=[],
    grace=True,
)
def test_the_rebuilt_circuit_is_the_live_circuit(steps, results, grace):
    """After any run, the circuit rebuilt from the ledger is the live one.

    For any script of native calls (with or without a promise of code, with
    any results, engine notes riding on them), malformed calls, finalize
    attempts, cells sent fenced or through ``run_cell``, and prose, and with or
    without a child's corrective grace, ``restore_progress_circuit`` reads
    back from the Action Ledger exactly the circuit the run ended with, so a
    restart neither forgets a streak, nor a session's use of ``run_cell``, nor
    counts a reply twice.

    Generalises: b64e123ad, e4be8d2e8, c334c04df, 0677aec55, 3ef973ef2.
    """

    with _ran(steps, results, grace=grace) as (store, root, state, _model, _result):
        assert restore_progress_circuit(store, root) == circuit_from_state(state)


#: Loops the circuit is built to stop, each as the cycle of replies a model
#: sends again and again.
_LOOPS = st.one_of(
    # One call sent again and again, answered alike.
    st.tuples(
        st.just("call"),
        st.sampled_from(list(_CALLS)),
        st.sampled_from(["", "Looking around."]),
        st.just(0),
    ).map(lambda step: [step]),
    st.tuples(st.just("malformed"), st.sampled_from(["list_dir", "query"])).map(
        lambda step: [step]
    ),
    st.sampled_from([("finalize", "invalid"), ("finalize", "malformed")]).map(
        lambda step: [step]
    ),
    st.sampled_from([("prose", ""), ("prose", _LONG)]).map(lambda step: [step]),
    # One file read at a moving window.
    st.lists(st.integers(0, 50).map(lambda n: ("call", "read", "", 40 * n)), min_size=1)
    .filter(lambda cycle: len({step[3] for step in cycle}) == len(cycle))
    .map(
        lambda cycle: cycle if len(cycle) > 1 else cycle + [("call", "read", "", 9999)]
    ),
    # A promise of code beside a varying filler tool, prose in between.
    st.lists(
        st.one_of(
            st.sampled_from(list(_CALLS)).map(lambda key: ("call", key, _PROMISE, 0)),
            st.sampled_from([("prose", "Thinking."), ("prose", "")]),
        ),
        min_size=1,
        max_size=3,
    ).filter(lambda cycle: cycle[0][0] == "call" and cycle.count(("prose", "")) < 1),
)


def _last_call_allowed(cycle: list[tuple], errors: bool) -> int:
    """The model call by which the rule that counts this loop has stopped it.

    Each rule counts one kind of reply and stops the turn on the Nth of them:
    the second that fails (its answer, its arguments or its completion) or is
    empty, the third long one, the fifth identical call or promise of code,
    the eighth window of one file. Prose beside a call is not counted, so the
    fewer calls a cycle holds, the later its Nth one comes. The numbers are
    written out here: read from the product, a raised threshold would raise
    this bound with it.
    """

    kind, what = cycle[0][:2]
    if kind == "prose":
        return 3 if what == _LONG else 2
    if kind != "call" or errors:
        nth = 2
    else:
        nth = 8 if what == "read" else 5
    counted = [at for at, step in enumerate(cycle) if step[0] != "prose"]
    rounds, at = divmod(nth - 1, len(counted))
    return rounds * len(cycle) + counted[at] + 1


@pytest.mark.stubbed_backend
@given(cycle=_LOOPS, errors=st.booleans())
@example(cycle=[("finalize", "invalid")], errors=False).via("c334c04df")
@example(cycle=[("call", "read", "", 40 * n) for n in range(8)], errors=False).via(
    "cebc0b71e"
)
@example(
    cycle=[
        ("call", "skills", _PROMISE, 0),
        ("call", "list", _PROMISE, 0),
        ("prose", "Thinking."),
    ],
    errors=False,
).via("e7d7b9c07")
@example(cycle=[("prose", "")], errors=False).via("b4fd52d7d")
# The loop stopped last: one promise in three replies, so the fifth is call 13.
@example(
    cycle=[
        ("call", "list", _PROMISE, 0),
        ("prose", "Thinking."),
        ("prose", "Thinking."),
    ],
    errors=False,
)
def test_a_repeated_reply_ends_the_turn_as_no_progress(cycle, errors):
    """A loop the circuit is built for ends the turn long before max_turns.

    For any cycle of replies that runs no cell and learns nothing new (one
    call, malformed call, refused finalize or empty or long reply sent again
    and again; one file read at moving windows; a promise of code beside
    filler tools, prose in between), answered alike every time, the turn
    stops as ``no_progress`` no later than the reply its stop rule names
    (``_last_call_allowed``): the thirteenth model call of a 64-turn budget
    for the slowest loop, the second for a call that keeps failing.

    Generalises: c334c04df, cebc0b71e, e7d7b9c07, b4fd52d7d.
    """

    results = ["[Tool error] permission denied"] * 64 if errors else ["same"] * 64
    with _ran(cycle, results, cycle=True, max_turns=64) as ran:
        _store, _root, _state, model, result = ran
    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert model.calls <= _last_call_allowed(cycle, errors)


@pytest.mark.stubbed_backend
@given(
    first=st.sampled_from(list(_CALLS)),
    second=st.sampled_from(list(_CALLS)),
)
@example(first="list", second="query")
def test_two_alternating_calls_end_the_turn_as_no_progress(first, second):
    """The same rule for two calls sent alternately.

    For any two different calls sent one after the other again and again,
    each answered as it was the last time, the turn stops as ``no_progress``
    (``same_action``) once each call has come back alike five times -- the
    count one call repeated in a row is stopped at -- so within twelve model
    calls of a 64-turn budget; the circuit rebuilt from the ledger is the
    live one, and the stop notice names both calls. Before the fix neither repeat rule saw the loop (no call
    repeated the one right before it) and the turn ran to ``max_turns``.

    Generalises: c334c04df, cebc0b71e.
    """

    if first == second:
        second = "glob" if first != "glob" else "list"
    cycle = [("call", first, "", 0), ("call", second, "", 0)]
    with _ran(cycle, ["same"] * 64, cycle=True, max_turns=64) as ran:
        store, root, state, model, result = ran
        rebuilt = restore_progress_circuit(store, root)
    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == "same_action"
    assert model.calls <= 12
    assert rebuilt == circuit_from_state(state)
    # The stop notice names both calls, not only the last reply's one.
    detail = progress_stop_detail("same_action", rebuilt, [_CALLS[second][0]])
    assert detail is not None
    assert detail["tools"] == [_CALLS[first][0], _CALLS[second][0]]
    assert detail["count"] == 5


def _observe_call(circuit: ProgressCircuit, key: str, answer: str) -> None:
    name, arguments = _CALLS[key]
    call = NativeToolCall(
        id="call_x",
        wire_id="call_x",
        name=name,
        ordinal=0,
        raw_arguments=json.dumps(arguments),
        arguments=arguments,
    )
    result = {"role": "tool", "name": name, "content": answer, "is_error": False}
    circuit.observe_native_batch((call,), [result])


@given(
    first=st.sampled_from(list(_CALLS)),
    second=st.sampled_from(list(_CALLS)),
    moving=st.sampled_from(["first", "second", "both"]),
    rounds=st.integers(1, 40),
)
@example(first="list", second="query", moving="second", rounds=40)
@example(first="list", second="list", moving="first", rounds=40)
def test_alternating_calls_whose_answer_moves_never_trip(first, second, moving, rounds):
    """Two calls sent alternately while one of their answers moves are progress.

    For any two calls (the same call twice included) sent alternately for up
    to forty rounds, where the first, the second or both answers change every
    round (a poll's "10%" then "55%"), the circuit never trips: the cycle rule
    counts a call only when it came back as it did the last time.
    """

    circuit = ProgressCircuit()
    for round_ in range(rounds):
        for which, key in (("first", first), ("second", second)):
            answer = f"{round_}% done" if moving in {which, "both"} else "same"
            _observe_call(circuit, key, answer)
    assert not circuit.tripped
