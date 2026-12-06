"""Property tests for the history a session resumes from after a run.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a restored history that lacks the stop note the live one carries, or keeps a cancelled reply | ``test_the_restored_history_is_the_live_history`` | c0faf4e5d, b8aa9abca |
| a compaction the restored history forgets, or restores without its framing | ``test_a_compacted_history_restores_as_it_ran`` | f0da38c85, 6beae6106 |
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path
from typing import Any, Iterator
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import openai4s.agent.compaction as comp
from openai4s.agent.actions import NO_CODE_NUDGE, CodeCell
from openai4s.agent.engine import AgentEngine
from openai4s.agent.ledger import RuntimeActionLedger, restore_action_history
from openai4s.agent.models import ExecutionOutcome, RunState
from openai4s.agent.recovery import recovery_message
from openai4s.agent.runtime import CompactionPolicy
from openai4s.config import get_config
from openai4s.store import Store
from tests.test_prop_agent_loop import _STEP, _reply, _ScriptedExecutor

pytestmark = pytest.mark.stubbed_backend

_CANCELLED = "PARTIAL REPLY THE USER STOPPED"
# The runtime's system prompt: live history starts with it, the ledger has none.
_SYSTEM = {"role": "system", "content": "You are a careful scientist."}
_KEYS = ("role", "content", "tool_call_id", "is_error", "compaction_handoff")


@pytest.fixture(scope="module")
def ledger_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Store]:
    """One ledger database per module; every example runs in its own session."""
    store = Store(tmp_path_factory.mktemp("history") / "ledger.db")
    try:
        yield store
    finally:
        store.close()


def _view(messages: list[dict]) -> list[dict]:
    """What a provider is sent from each message, and its tool-call ids."""
    view = []
    for message in messages:
        entry = {key: message.get(key) for key in _KEYS}
        entry["is_error"] = bool(entry["is_error"])
        entry["compaction_handoff"] = bool(entry["compaction_handoff"])
        entry["calls"] = [call.get("id") for call in message.get("tool_calls") or ()]
        view.append(entry)
    return view


class _Model:
    def __init__(self, steps: list[tuple]) -> None:
        self.steps = steps
        self.calls = 0

    def complete(self, messages: Any, on_delta: Any, **_offer: Any) -> dict:
        spec = self.steps[self.calls]
        self.calls += 1
        if spec[0] == "cancelled":
            reply = _reply(self.calls, ("prose", _CANCELLED))
            reply["finish_reason"] = "cancelled"
            return reply
        return _reply(self.calls, spec)


class _Executor(_ScriptedExecutor):
    """The scripted executor, answering a cell or no action as the runtime's does.

    ``LocalActionExecutor`` leaves an observation for a cell and the no-code
    nudge for a reply with no action; the ledger replays exactly those.
    """

    def execute(self, action: Any, reply: Any, state: Any) -> ExecutionOutcome:
        if isinstance(action, CodeCell):
            observation = {"role": "user", "content": "[Observation]\n1"}
            return ExecutionOutcome((observation,), observation="1")
        if action is None:
            nudge = {"role": "user", "content": NO_CODE_NUDGE}
            return ExecutionOutcome((nudge,), observation=NO_CODE_NUDGE)
        return super().execute(action, reply, state)


def _session(store: Store) -> tuple[str, RuntimeActionLedger, dict]:
    root = store.new_frame(project_id="default", status="ready")
    ledger = RuntimeActionLedger(store, root, "turn-1")
    user = {"role": "user", "content": "Analyse the table."}
    ledger.append_user(user)
    return root, ledger, user


@given(
    steps=st.lists(_STEP, min_size=1, max_size=8),
    results=st.lists(st.sampled_from(["ok", "[Tool error] not found"]), max_size=8),
    cancelled=st.booleans(),
)
@example(steps=[("call", "list", "", 0)] * 4, results=[], cancelled=False).via(
    "c0faf4e5d"
)
@example(steps=[("malformed", "query")] * 4, results=[], cancelled=False).via(
    "c0faf4e5d"
)
@example(steps=[("call", "list", "", 0)], results=["ok"], cancelled=True).via(
    "b8aa9abca"
)
def test_the_restored_history_is_the_live_history(
    ledger_store: Store, steps: list[tuple], results: list[str], cancelled: bool
) -> None:
    """The history rebuilt from the Action Ledger is the one the run ended with.

    For any script of native calls, malformed calls, finalize attempts,
    cells and prose -- ended by the script, by the no-progress circuit with
    its note on why the turn stopped, or by a reply the user cancelled
    mid-stream -- ``restore_action_history`` gives every message the live
    history holds after its system prompt, in order (after a manual stop,
    with the note the runtime appends for it), and the cancelled reply is in
    neither.

    Generalises: c0faf4e5d, b8aa9abca.
    """
    script = [*steps, ("cancelled",)] if cancelled else steps
    root, ledger, user = _session(ledger_store)
    state = RunState([dict(_SYSTEM), user], max_turns=len(script))
    result = AgentEngine(
        _Model(script), _Executor(list(results)), event_sink=ledger
    ).run(state)
    restored = restore_action_history(ledger_store, root)
    live = state.messages[1:]
    if result.stop_reason == "cancelled":
        # What the Web runtime appends after a manual stop (H-85, gateway).
        live = [*live, recovery_message("cancelled")]
    assert _view(restored) == _view(live)
    for message in (*restored, *state.messages):
        assert _CANCELLED not in str(message.get("content"))


# --- a run that compacts its context ----------------------------------------

_FULL = "\n\n".join(f"## {field}\n- recorded." for field in comp.HANDOFF_FIELDS)


@given(
    turns=st.integers(4, 8),
    size=st.sampled_from([900, 1_400, 2_000]),
    banner=st.booleans(),
)
@example(turns=6, size=900, banner=False).via("f0da38c85")
@example(turns=6, size=900, banner=True).via("6beae6106")
def test_a_compacted_history_restores_as_it_ran(
    ledger_store: Store, turns: int, size: int, banner: bool
) -> None:
    """A run that compacted its context restores to the compacted history.

    A run whose context outgrows its window compacts it (the handoff note
    replacing the middle, recorded on the Action Ledger the way the Web
    runtime records it). The history restored from the ledger is the one
    the run went on with: the same messages in order, and a handoff note
    framed once as compacted history whether or not the summarizer echoed
    the framing itself.

    Generalises: f0da38c85, 6beae6106.
    """
    summary = (comp.COMPACTION_NOTE_PREFIX if banner else "") + _FULL
    steps = [("call", "query", f"Step {n}: " + "r" * size, 0) for n in range(turns)]
    root, ledger, user = _session(ledger_store)

    def sink(payload: Any) -> None:
        ledger.append_compaction(
            handoff=str(payload.get("handoff") or ""),
            covered_through_group_id=ledger.covered_through_group_id(
                payload.get("compacted_messages") or []
            ),
        )

    with tempfile.TemporaryDirectory() as directory:
        cfg = dataclasses.replace(
            get_config(),
            data_dir=Path(directory),
            context_window_tokens=1_000,
            compaction_trigger_ratio=0.5,
        )
        policy = CompactionPolicy(cfg, archive_sink=sink, max_low_yield_attempts=9)
        state = RunState([dict(_SYSTEM), user], max_turns=turns)
        engine = AgentEngine(
            _Model(steps),
            _ScriptedExecutor(["q" * size] * turns),
            event_sink=ledger,
            context_policy=policy,
        )
        with mock.patch.object(
            comp, "chat", lambda *a, **k: {"content": summary, "usage": {}}
        ):
            engine.run(state)
    restored = restore_action_history(ledger_store, root)
    assert any(m.get("compaction_handoff") for m in state.messages), "never compacted"
    assert _view(restored) == _view(state.messages[1:])
    for note in (m for m in restored if m.get("compaction_handoff")):
        assert note["content"].startswith(comp.COMPACTION_NOTE_PREFIX)
        assert comp.COMPACTION_NOTE_PREFIX not in note["content"][1:]
