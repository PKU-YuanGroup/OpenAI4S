"""Implicit invariants of the agent loop and tool batching, settled as tests.

Each test names the invariant it settles and its class: **P** proven by
exhausting a stated finite domain through the real code, **S** a Hypothesis
search (a search, never a proof), **C** a counterexample, pinned and marked
``xfail(strict=True)``. ``OPENAI4S_INV_DEPTH`` raises the exhaustive bounds.

| id  | class | domain (size) or counterexample |
|-----|-------|---------------------------------|
| A01 | P + C | P: CLI and Web loops make the same number of model calls for ``max_turns`` in {1, 2, 3}; C: ``max_turns=0`` gives 0 calls in the CLI and 12 in the Web gateway (``cfg.max_turns or 12``) |
| A02 | P | every sequence of <= 3 replies over 10 reply kinds, with ``run_cell`` offered or not, through the real ``AgentEngine`` and ``LocalActionExecutor`` (2,222 runs) |
| A03 | P | every role sequence of length <= 6 over 6 message kinds (55,987) |
| A04 | P | both keep-recent cuts land on segment boundaries, same 9,331 sequences of length <= 5 x every minimum x 6 budgets; and no cut keeps a result whose batch it drops, 9,331 sequences over a batch, its two results, a note mid-batch, plain text and a user message |
| A05 | P + C | P: 11 lengths around the 12,000 budget x 3 contents x 2 streams; C: a lone surrogate is spilled as ``?``, so the file differs from the section |
| A06 | P | every text over {a, b} of length <= 6 x limits -2..8 x every marker over {a, m} of length <= 3 (20,955) |
| A07 | P | limits -3..9 x texts over {a, b, space, LF} of length <= 6 (below 3, as much of the marker as fits) |
| A08 | P | limits -3..12 x 44 values (704); below 1, ``""`` |
| A09 | P + S | P: every concatenation of <= 3 of 14 error pieces (2,955) is a fixed point after one pass; S: the same over <= 8 pieces |
| A10 | P | every ``BaseException`` subclass loaded in the process, plus a cancel that is also a timeout; 9 non-mapping worker results and 11 x 11 mappings of ``interrupted`` x ``error`` |
| A11 | P | stdout <= the budget, any stderr/error, including adversarial copies of the section; and a budgeted stdout whose tail repeats a marker's ending, saved or not, with or without a copy in stderr (16) |
| A12 | P | 39 batches of 1-3 uniquely named calls, and 252 batches of 2-3 calls whose ids repeat (every assignment from {a, b}), live transcript == restored (two calls sharing one id used to restore as the second result twice) |
| B01 | P | every batch of <= 3 calls over 4 behaviours x 3 schedulings x 2 limits (3,769 runs); and a ``KeyboardInterrupt`` or ``SystemExit`` from any call of 1..3 under every scheduling (204 runs) propagates carrying one result per call, which the real Engine records first |
| B02 | P | symmetry/reflexivity/wildcards over 17 keys, overlap over canonical paths of depth <= 3; and overlap decided by the lexically normalised paths over 72 spellings of 12 paths (5,184 pairs) |
| B03 | P | every completion order of a parallel wave of 2, 3 and 4 calls (32 orders) |
"""

from __future__ import annotations

import itertools
import json
import os
import posixpath
import threading

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.actions import NativeToolBatch, NativeToolCall
from openai4s.agent.control import _resources_conflict, execute_native_batch

_EXTRA = max(0, int(os.environ.get("OPENAI4S_INV_DEPTH", "0") or 0))


# ---------------------------------------------------------------------------
# A01 the CLI loop and the Web loop run the same number of turns
# ---------------------------------------------------------------------------


def _listing_chat(calls: list[int]):
    """A model that lists a fresh directory on every turn and never ends."""

    def chat(messages, cfg, on_delta=None, **kwargs):
        index = len(calls)
        calls.append(index)
        arguments = {"path": f"d{index}"}
        call = {
            "id": f"call-{index}",
            "wire_id": f"call-{index}",
            "name": "list_dir",
            "ordinal": 0,
            "raw_arguments": json.dumps(arguments),
            "arguments": arguments,
            "parse_error": None,
            "provider_meta": {},
        }
        assistant = {
            "role": "assistant",
            "content": f"step {index}",
            "tool_calls": [call],
        }
        return {
            "content": f"step {index}",
            "usage": {},
            "tool_calls": [call],
            "assistant_message": assistant,
        }

    return chat


def _turn_cfg(data_dir, max_turns: int):
    from openai4s.config import Config, LLMConfig

    return Config(
        data_dir=data_dir,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=max_turns,
    )


def _cli_model_calls(monkeypatch, tmp_path, max_turns: int) -> int:
    import openai4s.agent.loop as loop_mod

    calls: list[int] = []
    workspace = tmp_path / f"cli-{max_turns}"
    for index in range(16):
        (workspace / f"d{index}").mkdir(parents=True)
    monkeypatch.setattr(loop_mod, "chat", _listing_chat(calls))
    monkeypatch.chdir(workspace)
    agent = loop_mod.Agent(
        cfg=_turn_cfg(tmp_path / f"cli-data-{max_turns}", max_turns),
        use_skills=False,
        allow_delegate=False,
    )
    agent.run("list the directories")
    return len(calls)


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        pass


def _web_runner(monkeypatch, tmp_path):
    from openai4s.prompts import SkillSuggestion
    from openai4s.server import gateway as gateway_mod
    from openai4s.server import skill_match_step

    runner = gateway_mod.SessionRunner(_turn_cfg(tmp_path / "web-data", 1), _Hub())
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *args, **kwargs: None)
    # The skill ranking scans the bundled skill library (~0.5 s a turn) and
    # suggests nothing to a turn cap; an empty suggestion keeps A01 fast.
    monkeypatch.setattr(
        skill_match_step,
        "skill_suggestion",
        lambda *args, **kwargs: SkillSuggestion(),
    )
    return runner


def _web_model_calls(monkeypatch, runner, max_turns: int) -> int:
    """One fresh Web session's first turn under ``OPENAI4S_MAX_TURNS``."""
    from openai4s.server import gateway as gateway_mod

    calls: list[int] = []
    runner.cfg.max_turns = max_turns
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    state = runner._state(frame_id, "default")
    for index in range(16):
        (state.workspace / f"d{index}").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(gateway_mod, "chat", _listing_chat(calls))
    runner.run_message(frame_id, "default", "list the directories")
    return len(calls)


@pytest.mark.stubbed_backend
def test_a01_cli_and_web_loops_make_the_same_number_of_model_calls(
    monkeypatch, tmp_path
):
    """P. For ``max_turns`` in {1, 2, 3} the CLI ``Agent`` and the Web
    ``SessionRunner`` each make exactly ``max_turns`` model calls when the
    model never finishes (a fresh ``list_dir`` every turn)."""
    runner = _web_runner(monkeypatch, tmp_path)
    for max_turns in range(1, 4 + _EXTRA):
        cli = _cli_model_calls(monkeypatch, tmp_path, max_turns)
        web = _web_model_calls(monkeypatch, runner, max_turns)
        assert cli == web == max_turns, (max_turns, cli, web)


@pytest.mark.stubbed_backend
@pytest.mark.xfail(
    strict=True,
    reason="A01: server/gateway._loop reads max_turns as `cfg.max_turns or 12`; the CLI engine honours 0",
)
def test_a01_zero_turns_means_zero_model_calls_in_both_loops(monkeypatch, tmp_path):
    """C. ``OPENAI4S_MAX_TURNS=0``: the CLI makes no model call and stops
    ``max_turns``; the Web gateway substitutes 12 and makes 12."""
    cli = _cli_model_calls(monkeypatch, tmp_path, 0)
    web = _web_model_calls(monkeypatch, _web_runner(monkeypatch, tmp_path), 0)
    assert cli == web, (cli, web)


# ---------------------------------------------------------------------------
# A02 every call is answered before the next model request
# ---------------------------------------------------------------------------


def _wire_call(call_id: str, name: str, arguments, *, ordinal=0, raw=None) -> dict:
    return {
        "id": call_id,
        "wire_id": call_id,
        "name": name,
        "ordinal": ordinal,
        "raw_arguments": raw if raw is not None else json.dumps(arguments),
        "arguments": arguments if raw is None else None,
        "parse_error": None if raw is None else "invalid JSON arguments",
        "provider_meta": {},
    }


_CELL = {"language": "python", "code": "print(1)"}
_REPLY_KINDS = (
    "prose",
    "fenced_cell",
    "one_call",
    "two_calls",
    "unknown_tool",
    "bad_json",
    "dispatch_raises",
    "run_cell",
    "run_cell_and_another",
    "finalize",
)


def _reply(kind: str, turn: int) -> dict:
    if kind == "prose":
        return {"content": "thinking about it", "tool_calls": []}
    if kind == "fenced_cell":
        return {"content": "```python\nprint(1)\n```", "tool_calls": []}
    a, b = f"t{turn}-a", f"t{turn}-b"
    calls = {
        "one_call": [_wire_call(a, "list_dir", {"path": "a"})],
        "two_calls": [
            _wire_call(a, "list_dir", {"path": "a"}),
            _wire_call(b, "list_dir", {"path": "b"}),
        ],
        "unknown_tool": [
            _wire_call(a, "no_such_tool", {}),
            _wire_call(b, "list_dir", {"path": "b"}),
        ],
        "bad_json": [_wire_call(a, "list_dir", None, raw="{oops")],
        "dispatch_raises": [_wire_call(a, "list_dir", {"path": "boom"})],
        "run_cell": [_wire_call(a, "run_cell", _CELL)],
        "run_cell_and_another": [
            _wire_call(a, "run_cell", _CELL),
            _wire_call(b, "list_dir", {"path": "a"}),
        ],
        "finalize": [_wire_call(a, "finalize_response", {"summary": "done"})],
    }[kind]
    for ordinal, call in enumerate(calls):
        call["ordinal"] = ordinal
    return {"content": "", "tool_calls": calls}


def _unanswered_batches(messages) -> list:
    """Assistant tool batches not followed at once by exactly their results."""
    bad = []
    for index, message in enumerate(messages):
        calls = (
            message.get("tool_calls") if message.get("role") == "assistant" else None
        )
        if not calls:
            continue
        ids = [call["id"] for call in calls]
        after = list(messages[index + 1 : index + 1 + len(ids)])
        answered = [m.get("tool_call_id") for m in after if m.get("role") == "tool"]
        if answered != ids:
            bad.append(
                (index, ids, [(m.get("role"), m.get("tool_call_id")) for m in after])
            )
    return bad


def _dispatcher(method, args):
    spec = args[0] if args else {}
    if isinstance(spec, dict) and spec.get("path") == "boom":
        raise RuntimeError("dispatch exploded")
    return {"entries": [{"name": "x", "type": "file"}]}


def test_a02_every_tool_call_is_answered_before_the_next_model_request():
    """P. Before every model request, each assistant tool batch in the
    transcript is followed at once by exactly one result per call, same id,
    same order; the final transcript too.

    Domain: every sequence of 0..3 replies (1,111) over 10 kinds -- prose, a
    fenced cell, one call, two calls, an unknown tool beside a known one,
    unparsable arguments, a dispatch that raises, a valid ``run_cell``,
    ``run_cell`` beside another call, ``finalize_response`` -- with the
    model offering ``run_cell`` or not: 2,222 runs of the real
    ``AgentEngine`` driving the CLI's real ``LocalActionExecutor`` (cells
    are refused by its safety gate, so no kernel starts).
    """
    from openai4s.agent.engine import AgentEngine
    from openai4s.agent.runtime import LocalActionExecutor

    class Model:
        def __init__(self, kinds, offers_run_cell):
            self.kinds = list(kinds)
            self.offers_run_cell = offers_run_cell
            self.turn = 0
            self.violations: list = []

        def complete(self, messages, on_delta, **kwargs):
            self.violations.extend(_unanswered_batches(messages))
            kind = self.kinds[self.turn] if self.turn < len(self.kinds) else "prose"
            self.turn += 1
            return _reply(kind, self.turn)

    runs = 0
    depth = 3 + _EXTRA
    for length in range(depth + 1):
        for kinds in itertools.product(_REPLY_KINDS, repeat=length):
            for offers in (False, True):
                runs += 1
                executor = LocalActionExecutor(
                    kernel=None,
                    dispatcher=_dispatcher,
                    pre_exec_gate=lambda code, messages: "refused by the test gate",
                    execute_r=lambda code: {},
                )
                model = Model(kinds, offers)
                result = AgentEngine(model, executor, max_turns=length).run(
                    [{"role": "user", "content": "go"}]
                )
                assert model.violations == [], (kinds, offers)
                assert _unanswered_batches(result.messages) == [], (kinds, offers)
    assert runs == 2 * sum(10**n for n in range(depth + 1))


# ---------------------------------------------------------------------------
# A03 / A04 compaction segments and the keep-recent cut
# ---------------------------------------------------------------------------

_MESSAGES = {
    "tool_batch": {"role": "assistant", "content": "x", "tool_calls": [{"id": "1"}]},
    "code": {"role": "assistant", "content": "```python\nprint(1)\n```"},
    "assistant": {"role": "assistant", "content": "plain"},
    "tool": {"role": "tool", "content": "r"},
    "system": {"role": "system", "content": "s"},
    "user": {"role": "user", "content": "u" * 40},
}


def _sequences(max_len: int):
    for length in range(max_len + 1):
        for kinds in itertools.product(_MESSAGES, repeat=length):
            yield [dict(_MESSAGES[kind]) for kind in kinds]


def test_a03_segments_partition_the_transcript():
    """P. ``segment_messages`` returns non-empty, contiguous, non-overlapping
    segments covering ``[0, len)`` exactly.

    Domain: every sequence of length 0..6 over 6 message kinds (an assistant
    tool batch, a fenced code reply, plain assistant text, a tool result, a
    system note, a user message): 55,987 sequences.
    """
    from openai4s.agent.compaction import segment_messages

    count = 0
    for messages in _sequences(6 + _EXTRA):
        count += 1
        position = 0
        for segment in segment_messages(messages):
            assert segment.start == position < segment.end, messages
            position = segment.end
        assert position == len(messages), messages
    assert count >= 55987


def test_a04_keep_recent_cuts_only_at_segment_boundaries():
    """P. ``safe_keep_recent(m, k)`` and ``keep_recent_by_tokens(m, b)``
    return a tail length in ``[0, len]`` whose cut is a segment boundary,
    and ``safe_keep_recent`` keeps at least ``min(k, len)``.

    Domain: every sequence of length 0..5 over the 6 kinds of A03 (9,331),
    every minimum 0..len+1, and token budgets {0, 1, 10, 25, 60, 500}.
    """
    from openai4s.agent.compaction import (
        keep_recent_by_tokens,
        safe_keep_recent,
        segment_messages,
    )

    for messages in _sequences(5 + _EXTRA):
        size = len(messages)
        boundaries = {segment.start for segment in segment_messages(messages)}
        boundaries.add(size)
        for minimum in range(size + 2):
            kept = safe_keep_recent(messages, minimum)
            assert 0 <= kept <= size and size - kept in boundaries, (messages, minimum)
            assert kept >= min(minimum, size), (messages, minimum)
        for budget in (0, 1, 10, 25, 60, 500):
            kept = keep_recent_by_tokens(messages, budget)
            assert 0 <= kept <= size and size - kept in boundaries, (messages, budget)


def test_a04_kept_tail_never_opens_with_a_result_whose_call_was_cut():
    """P (the stronger reading of "atomic"). History: user, assistant calls
    a+b, result a, system note, result b. Keeping one message keeps the
    whole batch: the note recorded mid-batch no longer splits it."""
    from openai4s.agent.compaction import safe_keep_recent

    messages = [
        {"role": "user", "content": "go"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "a"}, {"id": "b"}],
        },
        {"role": "tool", "tool_call_id": "a", "content": "ra"},
        {"role": "system", "content": "permission granted for b"},
        {"role": "tool", "tool_call_id": "b", "content": "rb"},
    ]
    tail = messages[len(messages) - safe_keep_recent(messages, 1) :]
    declared = {
        call["id"] for message in tail for call in message.get("tool_calls") or ()
    }
    answered = {m["tool_call_id"] for m in tail if m["role"] == "tool"}
    assert answered <= declared, tail


_ID_MESSAGES = {
    "batch": {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "a"}, {"id": "b"}],
    },
    "plain": {"role": "assistant", "content": "plain"},
    "ra": {"role": "tool", "tool_call_id": "a", "content": "ra"},
    "rb": {"role": "tool", "tool_call_id": "b", "content": "rb"},
    "note": {"role": "system", "content": "note"},
    "user": {"role": "user", "content": "u" * 40},
}


def test_a04_no_cut_keeps_a_result_and_drops_its_batch():
    """P. Every tool result in a kept tail whose call the nearest preceding
    assistant message declares is kept with that message: notes and user
    messages recorded between a batch's results stay inside the batch.

    Domain: every sequence of length 0..5 over a batch declaring ``a`` and
    ``b``, plain assistant text, results ``a`` and ``b``, a system note and
    a user message (9,331), cut by ``safe_keep_recent`` at every minimum
    0..len+1 and by ``keep_recent_by_tokens`` at budgets {0, 1, 10, 25, 60,
    500}.
    """
    from openai4s.agent.compaction import (
        keep_recent_by_tokens,
        safe_keep_recent,
        segment_messages,
    )

    count = 0
    for length in range(6 + _EXTRA):
        for kinds in itertools.product(_ID_MESSAGES, repeat=length):
            count += 1
            messages = [dict(_ID_MESSAGES[kind]) for kind in kinds]
            owner: dict[int, int] = {}
            nearest = None
            for index, message in enumerate(messages):
                if message["role"] == "assistant":
                    nearest = index if message.get("tool_calls") else None
                elif message["role"] == "tool" and nearest is not None:
                    owner[index] = nearest
            boundaries = {segment.start for segment in segment_messages(messages)}
            boundaries.add(length)
            kept_counts = [safe_keep_recent(messages, m) for m in range(length + 2)]
            kept_counts += [
                keep_recent_by_tokens(messages, b) for b in (0, 1, 10, 25, 60, 500)
            ]
            for kept in kept_counts:
                cut = length - kept
                assert cut in boundaries, (kinds, kept)
                for index, call_index in owner.items():
                    assert not call_index < cut <= index, (kinds, kept)
    assert count == 9331


# ---------------------------------------------------------------------------
# A05 / A11 observation budget, spill files, and the trace's stdout removal
# ---------------------------------------------------------------------------


def _texts_around_the_budget():
    from openai4s.agent.runtime import OBSERVATION_SECTION_BUDGET as budget

    lengths = (0, 1, 2, budget - 2, budget - 1, budget, budget + 1, budget + 2)
    lengths += (2 * budget, 3 * budget + 7, 10_001)
    cycles = ("a", "é中\U0001f600x", "line\n")
    for length in lengths:
        for cycle in cycles:
            text = (cycle * (length // len(cycle) + 1))[:length]
            yield text


def test_a05_sections_are_budgeted_and_spill_the_whole_section(tmp_path):
    """P. Each stdout/stderr section is at most the budget plus its marker;
    a section over the budget keeps its first 6,000 and last 4,000
    characters and its marker names a workspace-relative file holding the
    whole section.

    Domain: 11 lengths (0, 1, 2, budget-2..budget+2, 2x, 3x+7 and 10,001)
    x 3 contents (ASCII, mixed-width Unicode, lines) x {stdout, stderr}: 66
    observations, each formatted twice (the second reuses the file).
    """
    from openai4s.agent.runtime import OBSERVATION_SECTION_BUDGET as budget
    from openai4s.agent.runtime import format_observation

    for text in _texts_around_the_budget():
        for stream in ("stdout", "stderr"):
            section = text.rstrip()
            for _ in range(2):
                observation = format_observation({stream: text, "cwd": str(tmp_path)})
                if not section:
                    assert observation == "[Observation]\n(no output)"
                    continue
                body = observation.removeprefix(f"[Observation]\n{stream}:\n")
                if len(section) <= budget:
                    assert body == section
                    continue
                head, marker, tail = body[:6000], body[6000:-4000], body[-4000:]
                assert len(body) <= budget + len(marker)
                assert (head, tail) == (section[:6000], section[-4000:])
                assert f"{len(section) - 10_000:,} characters omitted" in marker
                ref = marker.split("content ref=", 1)[1].split(" ", 1)[0]
                assert not os.path.isabs(ref) and ".." not in ref.split("/")
                assert (tmp_path / ref).read_text(encoding="utf-8") == section


@pytest.mark.xfail(
    strict=True,
    reason="A05: agent/runtime._spill_observation hashes and writes with errors='replace'",
)
def test_a05_spilled_file_equals_a_section_with_a_lone_surrogate(tmp_path):
    """C. A section holding a lone surrogate spills as ``?``: the file the
    marker names is not the section. (Unreachable from the Python worker,
    which K03 stops first; any other producer of such text reaches it.)"""
    from openai4s.agent.runtime import format_observation

    text = "x" * 12_001 + "\ud800"
    observation = format_observation({"stdout": text, "cwd": str(tmp_path)})
    ref = observation.split("content ref=", 1)[1].split(" ", 1)[0]
    spilled = (tmp_path / ref).read_text(encoding="utf-8")
    # Compared as bytes: a failure report that carries the surrogate itself
    # cannot be sent from a pytest-xdist worker, which ends the whole run.
    assert spilled.encode("utf-8", "surrogatepass") == text.encode(
        "utf-8", "surrogatepass"
    )


_ADVERSARIAL = ("", "plain", "stdout:\n{out}", "x stdout:\n{out} y")


def test_a11_trace_removes_exactly_the_stdout_section(tmp_path):
    """P. ``_without_printed_stdout(format_observation(r), r["stdout"])``
    replaces the stdout section, and only it, by the placeholder.

    Domain: stdout in {"o", "two\\nlines", 100 x "ab", 12,000 x "z"} (all
    within the budget) x stderr and error each in {none, plain, a copy of
    the stdout section, a copy inside other text}: 64 observations.
    """
    from openai4s.agent.runtime import _without_printed_stdout, format_observation

    placeholder = "stdout: (shown above as the cell ran)"
    for out in ("o", "two\nlines", "ab" * 100, "z" * 12_000):
        for err, error in itertools.product(_ADVERSARIAL, repeat=2):
            result = {
                "stdout": out,
                "stderr": err.format(out=out),
                "error": error.format(out=out) or None,
                "cwd": str(tmp_path),
            }
            observation = format_observation(result)
            start = len("[Observation]\n")
            section = "stdout:\n" + out
            assert observation[start : start + len(section)] == section
            expected = (
                observation[:start] + placeholder + observation[start + len(section) :]
            )
            assert _without_printed_stdout(observation, out) == expected, result


def test_a11_trace_removes_a_budgeted_stdout_section_entirely(tmp_path):
    """P (found here, beyond the inventory). A stdout over the budget whose
    last 4,000 characters repeat the marker's ending (`` it.\\n\\n``) used
    to be matched 6 characters early, so ``\\n\\n it.`` of the section
    survived. The marker is now rebuilt where it must start and the tail
    must follow it exactly, whether the spill file was saved or not.

    Domain: 4 tails that repeat the endings of the two marker forms or
    the start of the tail itself x saved or not (no workspace) x stderr
    none or a copy of the whole stdout: 16 observations.
    """
    from openai4s.agent.runtime import _without_printed_stdout, format_observation

    placeholder = "stdout: (shown above as the cell ran)"
    tails = (" it.\n\n", " gap.\n\n", "\n\n[... ", "ab")
    for piece in tails:
        out = "x" * 9000 + (piece * 4000)[:4000]
        for workspace in (str(tmp_path), None):
            for err in ("", out):
                result = {"stdout": out, "stderr": err, "cwd": workspace}
                observation = format_observation(result)
                expected = "[Observation]\n" + placeholder
                if err:
                    rest = format_observation({"stderr": err, "cwd": workspace})
                    expected += "\n" + rest.removeprefix("[Observation]\n")
                trimmed = _without_printed_stdout(observation, out)
                assert trimmed == expected, (piece, workspace, bool(err))


# ---------------------------------------------------------------------------
# A06 / A07 / A08 the truncation helpers
# ---------------------------------------------------------------------------


def _words(alphabet: str, max_len: int):
    for length in range(max_len + 1):
        for letters in itertools.product(alphabet, repeat=length):
            yield "".join(letters)


def test_a06_truncate_with_marker_is_bounded_and_idempotent():
    """P. ``_truncate_with_marker(t, limit, marker)`` is at most
    ``max(limit, 0)`` long, leaves a fitting text alone, and is idempotent.

    Domain: every text over {a, b} of length <= 6 (127) x limits -2..8 x
    every marker over {a, m} of length <= 3 (15): 20,955 cases.
    """
    from openai4s.tools.registry import _truncate_with_marker

    markers = list(_words("am", 3))
    for text in _words("ab", 6 + _EXTRA):
        for limit in range(-2, 9):
            for marker in markers:
                once = _truncate_with_marker(text, limit, marker)
                assert len(once) <= max(limit, 0), (text, limit, marker)
                if len(text) <= limit:
                    assert once == text
                assert _truncate_with_marker(once, limit, marker) == once


def test_a07_clip_text_is_bounded_and_idempotent_for_caller_limits():
    """P. For every limit >= 3 (the callers pass ``MAX_DESCRIPTION_CHARS``),
    ``clip_text`` is at most ``limit`` long and idempotent.

    Domain: every text over {a, b, space, LF} of length <= 6 (5,461) x
    limits 3..9.
    """
    from openai4s.judgment.templates.skills import clip_text

    for text in _words("ab \n", 6 + _EXTRA):
        for limit in range(3, 10):
            once = clip_text(text, limit)
            assert len(once) <= limit and clip_text(once, limit) == once, (text, limit)


def test_a07_clip_text_is_bounded_for_every_limit():
    """P. Below 3 there is no room for a prefix: ``clip_text`` keeps as much
    of the ``...`` marker as fits, so it is at most ``max(limit, 0)`` long
    and idempotent (``clip_text("abcd", 2) == ".."``). No caller passes a
    limit below 3.

    Domain: every text over {a, b, space, LF} of length <= 6 (5,461) x
    limits -3..2.
    """
    from openai4s.judgment.templates.skills import clip_text

    assert clip_text("abcd", 2) == ".."
    for text in _words("ab \n", 6 + _EXTRA):
        for limit in range(-3, 3):
            once = clip_text(text, limit)
            assert len(once) <= max(limit, 0), (text, limit)
            assert clip_text(once, limit) == once, (text, limit)


def test_a08_mcp_clip_is_bounded_for_positive_limits():
    """P. ``host.mcp._clip(value, limit)`` is at most ``limit`` long.

    Domain: limits 1..12 x 44 values (the 40 strings over {a, é, "} of
    length <= 3, two integers, a dict, a list): 528 cases.
    """
    from openai4s.host.mcp import _clip

    values = [*_words('aé"', 3), 0, 12345678901234, {"k": "v" * 20}, ["x"] * 9]
    for limit in range(1, 13):
        for value in values:
            assert len(_clip(value, limit)) <= limit, (value, limit)


def test_a08_mcp_clip_is_bounded_for_every_limit():
    """P. A limit below one leaves no room even for the marker: ``_clip``
    returns ``""`` (``_clip("abc", 0)`` used to be ``'"abc…'``). Callers
    pass positive constants.

    Domain: limits -3..0 x the 44 values of the test above.
    """
    from openai4s.host.mcp import _clip

    assert _clip("abc", 0) == ""
    values = [*_words('aé"', 3), 0, 12345678901234, {"k": "v" * 20}, ["x"] * 9]
    for limit in range(-3, 1):
        for value in values:
            assert len(_clip(value, limit)) <= max(limit, 0), (value, limit)


# ---------------------------------------------------------------------------
# A09 the no-progress circuit's error normaliser
# ---------------------------------------------------------------------------

_ERROR_PIECES = (
    "[tool error]",
    "[Tool Error] ",
    "0x",
    "ff",
    "1",
    "2024",
    " ",
    "\n",
    "-",
    ":",
    "deadbeefdeadbeef",
    "123e4567-e89b-12d3-a456-426614174000",
    "Err",
    "x",
)


@given(st.lists(st.sampled_from(_ERROR_PIECES), max_size=8).map("".join))
@example("[tool error] [tool error] boom")
@example("[tool\nerror] x")
@example("[tool error]\n[TOOL  ERROR] 12 x")
def test_a09_normalize_tool_error_is_idempotent(text):
    """S. Normalising a normalised error changes nothing. A message that
    itself starts with a tool-error prefix, or one whose prefix is split by
    a newline (``"[tool\\nerror] x"``), used to lose a prefix on each pass;
    whitespace is now collapsed first and every leading prefix stripped at
    once."""
    from openai4s.agent.progress_circuit import normalize_tool_error

    once = normalize_tool_error(text)
    assert normalize_tool_error(once) == once


def test_a09_normalize_tool_error_is_idempotent_on_short_concatenations():
    """P. The same, exhaustively: every concatenation of at most 3 of the 14
    pieces above (2,955 texts)."""
    from openai4s.agent.progress_circuit import normalize_tool_error

    count = 0
    for length in range(4 + _EXTRA):
        for pieces in itertools.product(_ERROR_PIECES, repeat=length):
            count += 1
            once = normalize_tool_error("".join(pieces))
            assert normalize_tool_error(once) == once, pieces
    assert count >= 2955


# ---------------------------------------------------------------------------
# A10 Cell attempt states
# ---------------------------------------------------------------------------


def _all_exception_classes():
    import openai4s.execution.attempts  # noqa: F401 - loads the watchdog types
    import openai4s.kernel.manager  # noqa: F401 - and the kernel's own

    seen: list[type] = []
    pending = [BaseException]
    while pending:
        cls = pending.pop()
        if cls in seen:
            continue
        seen.append(cls)
        try:
            pending.extend(cls.__subclasses__())
        except TypeError:
            pending.extend(type.__subclasses__(cls))
    return seen


def test_a10_attempt_states_are_total_and_cancellation_wins():
    """P. ``attempt_state_for_exception`` maps every exception type to
    ``cancelled`` (a watchdog cancellation, even one that is also a
    ``TimeoutError``), ``timed_out`` (any other ``TimeoutError``) or the
    caller's ``otherwise``, whatever its message says; and
    ``attempt_state_for_result`` maps every worker result to ``completed``,
    ``failed`` or ``interrupted``, ``interrupted`` winning over an error.

    Domain: every ``BaseException`` subclass loaded in the process (several
    hundred) plus a synthetic cancel-that-is-a-timeout, each with the message
    "timeout cancelled"; 9 non-mapping results; mappings with ``interrupted``
    and ``error`` each absent or one of 10 JSON values (121).
    """
    from openai4s.execution.attempts import (
        attempt_state_for_exception,
        attempt_state_for_result,
    )
    from openai4s.execution.watchdog import KernelCancellation

    class CancelledByTimeout(KernelCancellation, TimeoutError):
        pass

    def build(cls):
        # The constructor first: a class with two built-in bases (the
        # synthetic one) refuses ``__new__`` alone.
        try:
            return cls("timeout cancelled")
        except Exception:  # noqa: BLE001 - needs other arguments
            pass
        try:
            exc = cls.__new__(cls)
            exc.args = ("timeout cancelled",)
            return exc
        except Exception:  # noqa: BLE001 - a type that cannot be built bare
            return None

    classes = [*_all_exception_classes(), CancelledByTimeout]
    assert len(classes) > 100
    assert isinstance(build(CancelledByTimeout), TimeoutError)
    checked = 0
    for cls in classes:
        exc = build(cls)
        if exc is None:
            continue
        checked += 1
        state = attempt_state_for_exception(exc, otherwise="worker_died")
        if issubclass(cls, KernelCancellation):
            assert state == "cancelled", cls
        elif issubclass(cls, TimeoutError):
            assert state == "timed_out", cls
        else:
            assert state == "worker_died", cls
    assert checked > 100

    values = [None, False, True, 0, 1, "", "x", "0", [], {}]
    missing = object()
    for result in [None, 0, 1, "", "x", [], [1], 1.5, True]:
        assert attempt_state_for_result(result) == "failed"
    for interrupted, error in itertools.product([missing, *values], repeat=2):
        result = {}
        if interrupted is not missing:
            result["interrupted"] = interrupted
        if error is not missing:
            result["error"] = error
        state = attempt_state_for_result(result)
        if interrupted is not missing and interrupted:
            assert state == "interrupted", result
        elif error is not missing and error:
            assert state == "failed", result
        else:
            assert state == "completed", result


# ---------------------------------------------------------------------------
# A12 the live transcript and the restored ledger agree
# ---------------------------------------------------------------------------


def _native(call_id: str, name: str, query: str, ordinal: int) -> NativeToolCall:
    arguments = {"query": query}
    return NativeToolCall(
        id=call_id,
        wire_id=call_id,
        name=name,
        ordinal=ordinal,
        raw_arguments=json.dumps(arguments),
        arguments=arguments,
    )


def _record_batch(store, root: str, calls, behaviours):
    """Run ``calls`` through the real batch executor and the real ledger.

    Returns the live transcript the engine would hold: the assistant
    message, then the outcome's results.
    """
    from openai4s.agent.events import (
        ActionRouted,
        OutcomeProduced,
        ReplyReceived,
        RunFinished,
    )
    from openai4s.agent.ledger import RuntimeActionLedger
    from openai4s.agent.models import EngineResult, ModelReply

    def invoke(call):
        behaviour = behaviours[call.ordinal]
        if behaviour == "raises":
            raise RuntimeError(f"failed {call.ordinal}")
        return f"result {call.ordinal}", behaviour == "ok"

    batch = NativeToolBatch(tuple(calls))
    outcome = execute_native_batch(batch, invoke, validate=lambda name, args: None)
    reply = ModelReply(content="", tool_calls=tuple(calls))
    ledger = RuntimeActionLedger(store, root, "turn-1")
    ledger.append_user({"role": "user", "content": "go"})
    ledger.emit(ReplyReceived(reply, 0))
    ledger.emit(ActionRouted(batch, 0))
    ledger.emit(OutcomeProduced(outcome, 0))
    ledger.emit(RunFinished(EngineResult((), None, "max_turns", 1, reply)))
    return [dict(reply.assistant_message), *outcome.history_messages]


def _same_outcomes(live, restored) -> bool:
    if len(live) != len(restored):
        return False
    keys = ("role", "tool_call_id", "content", "is_error")
    return all(
        {k: a.get(k) for k in keys} == {k: b.get(k) for k in keys}
        for a, b in zip(live[1:], restored[1:])
    )


def test_a12_restored_ledger_maps_each_call_to_its_live_outcome(tmp_path):
    """P. For uniquely named calls, the history restored from the ledger
    gives every call the result the live transcript gave it.

    Domain: batches of 1, 2 and 3 calls, each call answering ok, with an
    error result, or by raising (3 + 9 + 27 = 39 batches), through the real
    ``execute_native_batch``, ``RuntimeActionLedger`` and
    ``restore_action_history`` on a scratch SQLite store.
    """
    from openai4s.agent.ledger import restore_action_history
    from openai4s.store import Store

    store = Store(tmp_path / "ledger.db")
    count = 0
    for size in (1, 2, 3):
        for behaviours in itertools.product(("ok", "error", "raises"), repeat=size):
            count += 1
            root = f"root-{count}"
            calls = [_native(f"c{i}", "web_search", f"q{i}", i) for i in range(size)]
            live = _record_batch(store, root, calls, behaviours)
            restored = restore_action_history(store, root)
            assert restored[0]["role"] == "user"
            assert _same_outcomes(live, restored[1:]), behaviours
    assert count == 39


def test_a12_restored_ledger_agrees_when_a_reply_repeats_a_call_id(tmp_path):
    """P. A provider that repeats a call id in one reply: live, the two calls
    get "result 0" and "result 1", and so do they restored. (They used to
    restore as "result 1" twice: the writer kept the last result per id and
    the reducer the first event per id.)

    Domain: batches of 2 and 3 calls whose ids range over every assignment
    from {a, b} (4 + 8), each call answering ok, with an error result, or by
    raising: 4 x 9 + 8 x 27 = 252 batches through the real writer and
    reducer.
    """
    from openai4s.agent.ledger import restore_action_history
    from openai4s.store import Store

    store = Store(tmp_path / "ledger.db")
    calls = [
        _native("dup", "web_search", "q0", 0),
        _native("dup", "web_search", "q1", 1),
    ]
    live = _record_batch(store, "root-dup", calls, ("ok", "ok"))
    restored = restore_action_history(store, "root-dup")
    assert _same_outcomes(live, restored[1:])
    assert [m["content"] for m in restored[2:]] == ["result 0", "result 1"]
    count = 0
    for size in (2, 3):
        for ids in itertools.product("ab", repeat=size):
            for behaviours in itertools.product(("ok", "error", "raises"), repeat=size):
                count += 1
                root = f"root-{count}"
                calls = [
                    _native(call_id, "web_search", f"q{i}", i)
                    for i, call_id in enumerate(ids)
                ]
                live = _record_batch(store, root, calls, behaviours)
                restored = restore_action_history(store, root)
                assert _same_outcomes(live, restored[1:]), (ids, behaviours)
    assert count == 252


# ---------------------------------------------------------------------------
# B01 / B03 one canonical result per declaration, in declaration order
# ---------------------------------------------------------------------------

_BEHAVIOURS = ("ok", "raises", "parse_error", "invalid")
_SCHEDULING = ("read_distinct", "read_shared", "mutating")


def _batch_case(behaviours, scheduling):
    calls = []
    for index, behaviour in enumerate(behaviours):
        calls.append(
            NativeToolCall(
                id=f"id-{index}",
                wire_id=f"w-{index}",
                name=f"tool_{index}",
                ordinal=index,
                raw_arguments="{}",
                arguments=None if behaviour == "parse_error" else {"i": index},
                parse_error="bad JSON" if behaviour == "parse_error" else None,
            )
        )

    def invoke(call):
        if behaviours[call.ordinal] == "raises":
            raise ValueError(f"boom {call.ordinal}")
        return f"answer {call.ordinal}", True

    def validate(name, arguments):
        index = int(name.rsplit("_", 1)[1])
        return f"invalid {index}" if behaviours[index] == "invalid" else None

    def policy(call):
        kind = scheduling[call.ordinal]
        if kind == "mutating":
            return (False, ())
        key = "r:shared" if kind == "read_shared" else f"r:{call.ordinal}"
        return (True, (key,))

    return NativeToolBatch(tuple(calls)), invoke, validate, policy


def test_b01_every_declared_call_gets_exactly_one_result_in_order():
    """P. ``execute_native_batch`` returns one result per declared call, in
    declaration order, with the call's own id, whatever each call does.

    Domain: every batch of 0..3 calls where each call answers, raises an
    ``Exception``, has unparsable arguments or fails validation (4), and is
    scheduled read-only with its own resource key, read-only on a shared
    key, or mutating (3) -- 1,885 batches -- under a per-turn limit equal
    to the batch size and one below it: 3,769 runs (parallel waves run on
    real threads).
    """
    count = 0
    cases = [(b, s) for b in _BEHAVIOURS for s in _SCHEDULING]
    for size in range(4 + _EXTRA):
        for combo in itertools.product(cases, repeat=size):
            behaviours = [b for b, _ in combo]
            scheduling = [s for _, s in combo]
            for limit in sorted({size, max(size - 1, 0)}):
                count += 1
                batch, invoke, validate, policy = _batch_case(behaviours, scheduling)
                outcome = execute_native_batch(
                    batch,
                    invoke,
                    limit=limit,
                    validate=validate,
                    parallel_policy=policy,
                )
                history = outcome.history_messages
                assert [m["tool_call_id"] for m in history] == [
                    c.id for c in batch.calls
                ], combo
                for index, message in enumerate(history):
                    expect_ok = index < limit and behaviours[index] == "ok"
                    assert message["is_error"] is (not expect_ok), (combo, limit)
                    if expect_ok:
                        assert message["content"] == f"answer {index}"
    assert count >= 3769


def _interrupted_batch(batch, invoke, **kwargs):
    """Run a batch that must re-raise its interrupt; return it and its outcome."""
    from openai4s.agent.models import interrupted_outcome

    try:
        execute_native_batch(batch, invoke, **kwargs)
    except (KeyboardInterrupt, SystemExit) as exc:
        outcome = interrupted_outcome(exc)
        assert outcome is not None, exc
        return exc, outcome
    pytest.fail("the batch swallowed its interrupt")


def test_b01_a_call_raising_a_base_exception_still_closes_the_batch():
    """P. Two read-only calls in one parallel wave; the second raises
    ``KeyboardInterrupt`` (Ctrl-C in a CLI tool). The interrupt still
    propagates, and it carries the closed batch: the first call's answer
    and the second's interruption, so no id goes to the next request
    without a result."""
    batch, _invoke, validate, policy = _batch_case(["ok", "ok"], ["read_distinct"] * 2)

    def invoke(call):
        if call.ordinal == 1:
            raise KeyboardInterrupt
        return "answer 0", True

    _exc, outcome = _interrupted_batch(
        batch, invoke, validate=validate, parallel_policy=policy
    )
    history = outcome.history_messages
    assert [m["tool_call_id"] for m in history] == ["id-0", "id-1"]
    assert (history[0]["content"], history[0]["is_error"]) == ("answer 0", False)
    assert history[1]["is_error"] and "interrupted" in history[1]["content"]


def test_b01_an_interrupt_answers_every_call_and_starts_no_later_one():
    """P. Whatever call raises ``KeyboardInterrupt`` or ``SystemExit``, and
    however the batch is scheduled, the same exception propagates carrying
    one result per declared call in order; a call that ran keeps its
    answer; the interrupted call and every call not run are errors; and in
    a sequential batch no call after the interrupted one starts.

    Domain: batches of 1..3 calls x the interrupting position x 2 exception
    types x each call scheduled read-only with its own key, read-only on a
    shared key, or mutating (204 runs); plus an interrupt from the
    cancellation check itself, before any call runs.
    """
    runs = 0
    for size in range(1, 4):
        for scheduling in itertools.product(_SCHEDULING, repeat=size):
            for position in range(size):
                for kind in (KeyboardInterrupt, SystemExit):
                    runs += 1
                    batch, _invoke, validate, policy = _batch_case(
                        ["ok"] * size, list(scheduling)
                    )
                    invoked: list[int] = []

                    def invoke(call, position=position, kind=kind, invoked=invoked):
                        invoked.append(call.ordinal)
                        if call.ordinal == position:
                            raise kind()
                        return f"answer {call.ordinal}", True

                    exc, outcome = _interrupted_batch(
                        batch, invoke, validate=validate, parallel_policy=policy
                    )
                    case = (scheduling, position, kind.__name__)
                    assert type(exc) is kind, case
                    history = outcome.history_messages
                    assert [m["tool_call_id"] for m in history] == [
                        c.id for c in batch.calls
                    ], case
                    for index, message in enumerate(history):
                        if index in invoked and index != position:
                            assert message["content"] == f"answer {index}", case
                        else:
                            assert message["is_error"], case
                            assert "interrupted" in message["content"], case
                    if all(kind_ == "mutating" for kind_ in scheduling):
                        assert sorted(invoked) == list(range(position + 1)), case
    assert runs == 204

    batch, invoke, validate, policy = _batch_case(["ok", "ok"], ["mutating"] * 2)

    def interrupted_check():
        raise KeyboardInterrupt

    _exc, outcome = _interrupted_batch(
        batch,
        invoke,
        validate=validate,
        parallel_policy=policy,
        cancelled=interrupted_check,
    )
    assert [m["is_error"] for m in outcome.history_messages] == [True, True]


def test_b01_the_engine_records_an_interrupted_batch_before_it_propagates():
    """P. Through the real ``AgentEngine`` and the CLI's real
    ``LocalActionExecutor``: a ``list_dir`` call whose dispatch raises
    ``KeyboardInterrupt`` beside one that answers. The run still raises
    ``KeyboardInterrupt``; before it does, the transcript and the event
    sink (the ledger's input) hold one result per declared call."""
    from openai4s.agent.engine import AgentEngine
    from openai4s.agent.events import OutcomeProduced
    from openai4s.agent.models import RunState
    from openai4s.agent.runtime import LocalActionExecutor

    def dispatcher(method, args):
        spec = args[0] if args else {}
        if isinstance(spec, dict) and spec.get("path") == "stop":
            raise KeyboardInterrupt
        return {"entries": [{"name": "x", "type": "file"}]}

    class Model:
        def complete(self, messages, on_delta, **kwargs):
            calls = [
                _wire_call("c0", "list_dir", {"path": "a"}),
                _wire_call("c1", "list_dir", {"path": "stop"}, ordinal=1),
            ]
            return {"content": "", "tool_calls": calls}

    class Sink:
        def __init__(self):
            self.events: list = []

        def emit(self, event):
            self.events.append(event)

    executor = LocalActionExecutor(
        kernel=None,
        dispatcher=dispatcher,
        pre_exec_gate=lambda code, messages: "refused by the test gate",
        execute_r=lambda code: {},
    )
    sink = Sink()
    state = RunState([{"role": "user", "content": "go"}], max_turns=3)
    with pytest.raises(KeyboardInterrupt):
        AgentEngine(Model(), executor, event_sink=sink).run(state)
    produced = [e for e in sink.events if isinstance(e, OutcomeProduced)]
    assert len(produced) == 1
    history = produced[0].outcome.history_messages
    assert [m["tool_call_id"] for m in history] == ["c0", "c1"]
    assert not history[0]["is_error"] and history[1]["is_error"]
    assert _unanswered_batches(state.messages) == []


def test_b03_parallel_results_follow_declaration_order_not_completion_order():
    """P. In one parallel wave the results are written back by ordinal.

    Domain: every completion order of a wave of 2, 3 and 4 concurrent
    read-only calls with distinct resource keys (2 + 6 + 24 = 32 orders);
    each call blocks until every call before it in the chosen order has
    finished, so the physical completion order is exactly the permutation.
    """
    orders = 0
    for size in (2, 3, 4):
        for order in itertools.permutations(range(size)):
            orders += 1
            finished: list[int] = []
            condition = threading.Condition()

            def invoke(call, order=order, finished=finished, condition=condition):
                position = order.index(call.ordinal)
                with condition:
                    condition.wait_for(lambda: len(finished) >= position, timeout=5)
                    finished.append(call.ordinal)
                    condition.notify_all()
                return f"answer {call.ordinal}", True

            batch, _invoke, validate, policy = _batch_case(
                ["ok"] * size, ["read_distinct"] * size
            )
            outcome = execute_native_batch(
                batch, invoke, validate=validate, parallel_policy=policy
            )
            assert finished == list(order)
            assert [m["content"] for m in outcome.history_messages] == [
                f"answer {i}" for i in range(size)
            ], order
    assert orders == 32


# ---------------------------------------------------------------------------
# B02 the resource-conflict relation
# ---------------------------------------------------------------------------

_KEYS = (
    "workspace:a",
    "workspace:a/b",
    "workspace:a/b/c",
    "workspace:ab",
    "workspace:b",
    "workspace:.",
    "workspace:*",
    "workspace:",
    "web:x",
    "web:y",
    "web:*",
    "web:",
    "kernel:python",
    "kernel:r",
    "kernel",
    "a",
    "workspace:a/bc",
)


def test_b02_resource_conflict_is_symmetric_reflexive_and_cautious():
    """P. Over 17 resource keys (every pair, and every pair of 2-key tuples):
    the relation is symmetric; a non-empty tuple conflicts with itself; an
    empty tuple conflicts with everything; a wildcard or empty target
    conflicts with its whole namespace; distinct namespaces never conflict.
    And for canonical workspace paths over segments {a, b, ab} of depth
    1..3 (39 paths), two keys conflict iff one path is the other or an
    ancestor of it."""
    tuples = [()] + [(k,) for k in _KEYS] + list(itertools.combinations(_KEYS, 2))
    for left in tuples:
        for right in tuples:
            assert _resources_conflict(left, right) == _resources_conflict(right, left)
        assert _resources_conflict(left, left), left
        assert _resources_conflict(left, ()) and _resources_conflict((), left)
    for first in _KEYS:
        for second in _KEYS:
            space1, _, target1 = first.partition(":")
            space2, _, target2 = second.partition(":")
            verdict = _resources_conflict((first,), (second,))
            if space1 != space2:
                assert not verdict, (first, second)
            elif {target1, target2} & {"", "*"}:
                assert verdict, (first, second)
    paths = [
        "/".join(segments)
        for depth in range(1, 4)
        for segments in itertools.product(("a", "b", "ab"), repeat=depth)
    ]
    for first in paths:
        for second in paths:
            overlap = (
                first == second
                or second.startswith(first + "/")
                or first.startswith(second + "/")
            )
            assert (
                _resources_conflict((f"workspace:{first}",), (f"workspace:{second}",))
                == overlap
            ), (first, second)


@pytest.mark.parametrize("other", ["workspace:a/", "workspace:./a", "workspace:a//"])
def test_b02_one_directory_spelled_two_ways_conflicts_with_itself(other):
    """P. The same directory with a trailing slash, a ``./`` prefix or a
    doubled slash conflicts with itself: targets are compared after lexical
    normalisation, so two writes to it never share a parallel wave.
    (``project_files`` already normalises the keys it emits.)"""
    assert posixpath.normpath(other.partition(":")[2]) == "a"
    assert _resources_conflict(("workspace:a",), (other,))


def test_b02_conflict_is_decided_by_the_normalised_paths():
    """P. Two workspace keys conflict iff their lexically normalised paths
    are equal or one is an ancestor of the other, however each is spelled;
    the root and anything above it conflict with every workspace key.

    Domain: 12 canonical paths over segments {a, b, ab} of depth 1..2, each
    spelled 6 ways (as is, trailing ``/``, leading ``./``, doubled slashes,
    trailing ``/.``, behind ``x/../``): every pair of the 72 keys (5,184),
    and each key against 6 spellings of the root or a parent of it.
    """
    canonical = [
        "/".join(segments)
        for depth in (1, 2)
        for segments in itertools.product(("a", "b", "ab"), repeat=depth)
    ]

    def spellings(path):
        return (
            path,
            path + "/",
            "./" + path,
            path.replace("/", "//") + "//",
            path + "/.",
            "x/../" + path,
        )

    keys = [
        (path, f"workspace:{spelled}")
        for path in canonical
        for spelled in spellings(path)
    ]
    assert len(keys) == 72
    for first, first_key in keys:
        for second, second_key in keys:
            overlap = (
                first == second
                or second.startswith(first + "/")
                or first.startswith(second + "/")
            )
            assert _resources_conflict((first_key,), (second_key,)) == overlap, (
                first_key,
                second_key,
            )
        for root in ("./", "a/..", "..", "../..", "./../", "a/../.."):
            assert _resources_conflict((first_key,), (f"workspace:{root}",)), root
