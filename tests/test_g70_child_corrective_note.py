"""G-70: a delegated child gets its workspace and one corrective note.

The recorded failure: a child read `.`, then twice read
`sim_positive_rho0p5.csv` -- a file it had not produced yet -- and the
no-progress circuit stopped it after three turns (`similar_tool_error`); the
parent had to re-run it. Now the child's first message lists what is in its
working directory, and before the error or malformed rule stops a child it
receives one note naming the repeated action. A root run is unchanged.
"""

from __future__ import annotations

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import (
    MANIFEST_MAX_ENTRIES,
    DelegationRunner,
    workspace_manifest,
)
from openai4s.agent.engine import AgentEngine
from openai4s.agent.ledger import RuntimeActionLedger, restore_progress_circuit
from openai4s.agent.models import RunState
from openai4s.agent.progress_circuit import (
    CORRECTIVE_NOTE_MARKER,
    NO_PROGRESS_STOP_REASON,
    PROGRESS_REASON_MALFORMED,
    PROGRESS_REASON_TOOL_ERROR,
    ProgressCircuit,
    attach_progress_circuit,
    circuit_from_state,
)
from openai4s.agent.runtime import LocalActionExecutor
from openai4s.config import get_config
from openai4s.store import Store
from tests.test_agent_progress_circuit import (
    CountingExecutor,
    FakeModel,
    _native_replies,
    _reply,
    _tool_results,
)

pytestmark = pytest.mark.stubbed_backend

_MISSING = "no such file: sim_positive_rho0p5.csv"


class ChildExecutor(CountingExecutor):
    """A child's executor: its circuit owes one corrective note."""

    def bind_progress_circuit(self, state):
        if circuit_from_state(state) is None:
            attach_progress_circuit(state, ProgressCircuit(corrective_grace=True))


def _reads(count, *, start=0):
    return _native_replies(
        count, name="read_text_file", arguments={"path": "sim_positive_rho0p5.csv"}
    )[start:]


def test_a_child_is_told_once_before_the_error_rule_stops_it():
    model = FakeModel(_reads(5))
    executor = ChildExecutor(error=_MISSING)
    result = AgentEngine(model, executor, max_turns=10).run(
        [{"role": "user", "content": "run the simulation"}]
    )

    results = _tool_results(result)
    # The second identical failure carries the note; the third stops it.
    assert result.stop_reason == NO_PROGRESS_STOP_REASON
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert len(executor.dispatched) == 3
    assert CORRECTIVE_NOTE_MARKER not in results[0]
    assert CORRECTIVE_NOTE_MARKER in results[1]
    assert "`read_text_file`" in results[1] and _MISSING in results[1]
    assert "list_dir" in results[1]
    assert sum(CORRECTIVE_NOTE_MARKER in text for text in results) == 1


def test_a_root_run_still_stops_on_the_second_identical_error():
    model = FakeModel(_reads(4))
    executor = CountingExecutor(error=_MISSING)
    result = AgentEngine(model, executor, max_turns=10).run(
        [{"role": "user", "content": "run"}]
    )
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert len(executor.dispatched) == 2
    assert not any(CORRECTIVE_NOTE_MARKER in text for text in _tool_results(result))


def _listing():
    return _reply(
        tool_calls=[
            {
                "id": "call_ls",
                "wire_id": "call_ls",
                "name": "list_dir",
                "ordinal": 0,
                "raw_arguments": '{"path":"."}',
                "arguments": {"path": "."},
                "parse_error": None,
                "provider_meta": {"provider": "test"},
            }
        ]
    )


class OnlyReadsFail(ChildExecutor):
    def execute(self, action, reply, state):
        calls = getattr(action, "calls", None) or ()
        self.error = _MISSING if calls and calls[0].name == "read_text_file" else None
        return super().execute(action, reply, state)


def test_a_child_that_heeds_the_note_carries_on():
    replies = _reads(2) + [_listing(), _reply("done")]
    result = AgentEngine(FakeModel(replies), OnlyReadsFail(), max_turns=4).run(
        [{"role": "user", "content": "run"}]
    )
    assert result.stop_reason != NO_PROGRESS_STOP_REASON


def test_malformed_calls_get_the_note_too():
    model = FakeModel(_native_replies(4, parse_error="Expecting value"))
    executor = ChildExecutor()
    result = AgentEngine(model, executor, max_turns=10).run(
        [{"role": "user", "content": "run"}]
    )
    results = _tool_results(result)
    assert result.progress_reason == PROGRESS_REASON_MALFORMED
    assert len(model.calls) == 3
    assert CORRECTIVE_NOTE_MARKER in results[1] and "malformed" in results[1]


@pytest.mark.parametrize(
    "script, noted, reason",
    [
        # A malformed call does not end the error streak, nor undo its note.
        ("eeme", [False, True, False, False], PROGRESS_REASON_TOOL_ERROR),
        # The malformed streak is another one, and earns its own.
        ("eemmm", [False, True, False, True, False], PROGRESS_REASON_MALFORMED),
        # A call that works ends a streak, and with it what its note was for.
        (
            "mmsmmm",
            [False, True, False, False, True, False],
            PROGRESS_REASON_MALFORMED,
        ),
    ],
)
def test_each_streak_earns_one_note(script, noted, reason):
    by_kind = {
        "e": _reads(len(script)),
        "m": _native_replies(len(script), parse_error="Expecting value"),
        "s": [_listing()] * len(script),
    }
    replies = [by_kind[kind][at] for at, kind in enumerate(script)]
    result = AgentEngine(
        FakeModel(replies + _reads(1)), OnlyReadsFail(), max_turns=10
    ).run([{"role": "user", "content": "run"}])

    results = _tool_results(result)
    assert [CORRECTIVE_NOTE_MARKER in text for text in results] == noted
    assert result.progress_reason == reason


def test_the_grace_is_rebuilt_from_the_ledger(tmp_path):
    store = Store(tmp_path / "child.db")
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-child")
    user = {"role": "user", "content": "run the simulation"}
    ledger.append_user(user)
    state = RunState([user], max_turns=2)
    AgentEngine(
        FakeModel(_reads(2)), ChildExecutor(error=_MISSING), event_sink=ledger
    ).run(state)

    live = circuit_from_state(state)
    restored = restore_progress_circuit(store, root)
    # Rebuilt without the configuration, it reads the note off the results.
    assert restored == live
    assert restored.error_noted and not restored.tripped

    resumed = RunState([user], max_turns=10)
    attach_progress_circuit(resumed, restored)
    result = AgentEngine(
        FakeModel(_reads(1)), CountingExecutor(error=_MISSING), event_sink=ledger
    ).run(resumed)
    assert result.progress_reason == PROGRESS_REASON_TOOL_ERROR
    assert not any(CORRECTIVE_NOTE_MARKER in text for text in _tool_results(result))
    store.close()


def test_the_cli_executor_grants_the_grace_only_to_a_child():
    def executor(grace):
        return LocalActionExecutor(
            kernel=None,
            dispatcher=None,
            pre_exec_gate=lambda *_: None,
            execute_r=lambda *_: {},
            corrective_grace=grace,
        )

    child, root = RunState([], max_turns=1), RunState([], max_turns=1)
    executor(True).bind_progress_circuit(child)
    executor(False).bind_progress_circuit(root)
    assert circuit_from_state(child).corrective_grace is True
    assert circuit_from_state(root).corrective_grace is False


def test_the_manifest_lists_the_working_directory(tmp_path):
    (tmp_path / "sim").mkdir()
    (tmp_path / "sim" / "common.py").write_text("x = 1\n")
    (tmp_path / "spec.json").write_text("{}")
    (tmp_path / ".hidden").write_text("secret")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "a.pyc").write_bytes(b"\0")

    manifest = workspace_manifest(tmp_path)
    assert "## Working directory" in manifest
    assert "- sim/common.py (6 B)" in manifest
    assert "- spec.json (2 B)" in manifest
    assert ".hidden" not in manifest and "__pycache__" not in manifest
    assert "does not exist until you or a cell write it" in manifest

    empty = tmp_path / "empty"
    empty.mkdir()
    assert "The working directory is empty" in workspace_manifest(empty)
    assert workspace_manifest(None) == ""

    many = tmp_path / "many"
    many.mkdir()
    for index in range(MANIFEST_MAX_ENTRIES + 5):
        (many / f"f{index:03d}.csv").write_text("a")
    listed = workspace_manifest(many)
    assert listed.count("\n- f") == MANIFEST_MAX_ENTRIES
    assert "and more not listed (5+ files)" in listed


def test_a_childs_first_message_carries_the_manifest(monkeypatch, tmp_path):
    (tmp_path / "spec.json").write_text("{}")
    seen = []

    def fake_run(self, task):
        seen.append((task, self.first_turn_note))
        return {
            "stop_reason": "submitted",
            "submitted_output": {"output": {}, "completion_bullets": ["Ran it"]},
            "final_message": None,
        }

    monkeypatch.setattr(loop_mod.Agent, "run", fake_run)
    runner = DelegationRunner(get_config(), workspace=str(tmp_path))
    try:
        runner({"request": "Run the simulation."})
    finally:
        runner.close()
    task, note = seen[0]
    assert task == "Run the simulation."
    assert note.startswith("## Working directory") and "spec.json" in note


def test_the_agent_appends_the_note_to_its_first_message(monkeypatch, tmp_path):
    captured = []

    def fake_engine_run(self, messages, *args, **kwargs):
        del self, args, kwargs
        captured.append([dict(message) for message in messages])
        raise RuntimeError("stop after the first message was built")

    monkeypatch.setattr(loop_mod.AgentEngine, "run", fake_engine_run)
    agent = loop_mod.Agent(
        cfg=get_config(),
        use_skills=False,
        allow_delegate=False,
        workspace=str(tmp_path),
        first_turn_note="## Working directory\nThe working directory is empty.",
    )
    with pytest.raises(RuntimeError, match="first message"):
        agent.run("Count the reads.")
    user = [message for message in captured[0] if message["role"] == "user"][0]
    assert user["content"].startswith("Count the reads.")
    assert user["content"].endswith("The working directory is empty.")
