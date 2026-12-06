"""Property tests for a trainer-driven rollout: what it records and how it ends.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a turn's context or tool projection prepared twice, or a decision recorded with the tools of another observation | ``test_a_turn_is_prepared_once_and_recorded_as_the_policy_saw_it`` | 7b8354edc, 6745cb2cc, b2290184f |
| a prompt hash that names the messages but not the tools offered with them | ``test_a_prompt_hash_names_the_messages_and_the_tools`` | 726f3dd4b |
| a rollout ended by ``finish`` or a failing sampler whose trace is incomplete, or a fact projected afterwards that breaks it | ``test_however_a_rollout_ends_its_trace_is_complete`` | 15f37f87a, 05131ae0f, 9ae3cf057 |
| (open, xfail) the same for ``finish("plan")``, which the session accepts | ``test_a_plan_finish_is_a_status_the_contract_knows`` | 15f37f87a |
| a reward citing a decision, segment or evidence id the trajectory lacks, or refused for one it holds | ``test_a_reward_cites_exactly_the_evidence_the_trajectory_holds`` | a75f3f227, 59d21bf8b, 494b169c1 |
| a budget wrapper that keeps a reservation the Store refused after losing a revision race | ``test_a_budget_wrapper_is_the_store_after_every_operation`` | db1221467 |
"""

from __future__ import annotations

import json
import uuid
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.engine import AgentEngine
from openai4s.agent.models import ExecutionOutcome, ModelReply, RunState
from openai4s.config import Config
from openai4s.rl import (
    CostRecord,
    Episode,
    ExecutionEvent,
    Observation,
    PolicyDecision,
    RewardAnnotation,
    RolloutSession,
    Segment,
    TrajectoryRecorder,
    apply_verifier,
    completion_contract,
)
from openai4s.storage.rl_runs import EPISODE_TERMINAL_STATUSES
from openai4s.store import get_store

# --- a rollout over a real AgentEngine --------------------------------------


def _tools_for(messages: Any) -> list[dict[str, Any]]:
    """The tool projection of one context: it differs whenever the length does."""
    return [
        {
            "name": f"tool_{len(list(messages))}",
            "description": "d",
            "input_schema": {"type": "object"},
            "strict": False,
        }
    ]


def _key(messages: Any) -> str:
    return json.dumps([dict(m) for m in messages], sort_keys=True)


class _Rig:
    """Context policy, tool provider and executor that count what they did."""

    def __init__(self, extra_tools: tuple[str, ...] = ()) -> None:
        self.prepares: Counter[int] = Counter()
        self.projections: Counter[tuple[int, str]] = Counter()
        self.extra_tools = extra_tools

    def prepare(self, state: RunState) -> list[dict[str, Any]]:
        self.prepares[state.turn] += 1
        return state.messages

    def tools(self, state: RunState) -> list[dict[str, Any]]:
        self.projections[(state.turn, _key(state.messages))] += 1
        extra = [
            {"name": name, "description": "d", "input_schema": {"type": "object"}}
            for name in self.extra_tools
        ]
        return [*_tools_for(state.messages), *extra]

    def execute(self, action: Any, reply: Any, state: RunState) -> ExecutionOutcome:
        return ExecutionOutcome(observation={"stdout": f"ran {state.turn}"})


class _NoModel:
    def complete(self, *args: Any, **kwargs: Any) -> ModelReply:
        raise AssertionError("a rollout samples externally")


def _session(
    rig: _Rig, episode: str = "ep-roll"
) -> tuple[RolloutSession, TrajectoryRecorder]:
    engine = AgentEngine(
        _NoModel(),
        rig,
        context_policy=rig,
        tool_schema_provider=rig.tools,
        max_turns=16,
    )
    recorder = TrajectoryRecorder(Episode(episode, "task", "session", 1))
    return RolloutSession(engine, recorder), recorder


def _reply(turn: int) -> ModelReply:
    return ModelReply(content=f"```python\nx = {turn}\n```")


_TURN = st.tuples(st.integers(0, 2), st.sampled_from([None, "same", "other"]))


@given(plan=st.lists(_TURN, min_size=1, max_size=3))
@example(plan=[(1, None)]).via("7b8354edc")
@example(plan=[(1, "other")]).via("6745cb2cc")
@example(plan=[(0, None)]).via("b2290184f")
def test_a_turn_is_prepared_once_and_recorded_as_the_policy_saw_it(
    plan: list[tuple[int, str | None]],
) -> None:
    """A turn's context and tools are prepared once, and recorded as sampled.

    However a trainer interleaves ``observe()`` and ``step()`` -- observing
    zero, one or two times, then stepping on no observation, the observed one,
    or one of its own -- the context policy runs at most once per turn, the
    tool projection at most once per context, and the observation recorded for
    the decision is the context the step ran on with the tools projected from
    that context, never the tools of another.

    Generalises: 7b8354edc, 6745cb2cc, b2290184f.
    """
    rig = _Rig()
    session, recorder = _session(rig)
    session.reset([{"role": "user", "content": "start"}], max_turns=len(plan) + 1)
    assert session.state is not None
    expected: dict[int, str] = {}
    for turn, (observes, mode) in enumerate(plan):
        if mode == "same":
            observes = max(observes, 1)
        seen = None
        for _ in range(observes):
            seen = session.observe()
        explicit: Any = None
        if mode == "other":
            base = seen if seen is not None else tuple(session.state.messages)
            explicit = (*base, {"role": "user", "content": f"trainer note {turn}"})
        elif mode == "same":
            explicit = seen
        before = explicit or seen or tuple(session.state.messages)
        expected[turn] = _key(before)
        session.step(_reply(turn), observation=explicit)

    assert all(count <= 1 for count in rig.prepares.values()), rig.prepares
    assert all(count <= 1 for count in rig.projections.values()), rig.projections
    observations = recorder.snapshot().observations
    assert len(observations) == len(plan)
    for observation in observations:
        turn = int(observation.observation_id.rsplit("-", 1)[1])
        assert _key(observation.messages) == expected[turn]
        names = [tool["name"] for tool in observation.tools]
        assert names == [tool["name"] for tool in _tools_for(observation.messages)]


_EXTRAS = st.sampled_from([(), ("web_search",), ("list_dir", "web_search")])


@given(
    first=st.tuples(st.sampled_from(["fit", "plot"]), _EXTRAS),
    second=st.tuples(st.sampled_from(["fit", "plot"]), _EXTRAS),
)
@example(first=("fit", ()), second=("fit", ("web_search",))).via("726f3dd4b")
def test_a_prompt_hash_names_the_messages_and_the_tools(
    first: tuple[str, tuple[str, ...]], second: tuple[str, tuple[str, ...]]
) -> None:
    """Two decisions share a prompt hash exactly when they saw the same input.

    The policy input is the messages and the tools offered with them: two
    rollouts whose first decision saw the same messages but different tools
    record different prompt hashes, and the same messages and tools the same.

    Generalises: 726f3dd4b.
    """
    hashes = []
    for n, (task, extras) in enumerate((first, second)):
        session, recorder = _session(_Rig(extras), episode=f"ep-hash-{n}")
        session.reset([{"role": "user", "content": task}], max_turns=2)
        seen = session.observe()
        session.step(_reply(0), observation=seen)
        (decision,) = recorder.snapshot().decisions
        hashes.append(decision.prompt_hash)
    assert (hashes[0] == hashes[1]) == (first == second)


# --- how a rollout ends -----------------------------------------------------

_PROJECTED = ["artifact.version", "compute.job", "compute.job_event"]
# completed/success need positive completion evidence by design; plan is the
# open case below.
_ENDINGS = sorted(EPISODE_TERMINAL_STATUSES - {"completed", "success", "plan"})


def _end(
    steps: int, ending: str, refuse_running: bool
) -> tuple[RolloutSession, TrajectoryRecorder]:
    session, recorder = _session(_Rig())
    session.reset([{"role": "user", "content": "start"}], max_turns=steps + 2)
    for turn in range(steps):
        session.step(_reply(turn))
    if refuse_running:
        with pytest.raises(ValueError):
            recorder.finish("running")
        assert recorder.episode.status == "running"
        assert not session.finished
    if ending == "sampler raises":

        def sampler(observation: Any) -> ModelReply:
            raise RuntimeError("sampler broke")

        with pytest.raises(RuntimeError, match="sampler broke"):
            session.run(sampler)
    else:
        session.finish(ending)
    return session, recorder


@given(
    steps=st.integers(0, 2),
    ending=st.sampled_from([*_ENDINGS, "sampler raises"]),
    refuse_running=st.booleans(),
    projected=st.lists(st.sampled_from(_PROJECTED), max_size=3),
)
@example(steps=1, ending="failed", refuse_running=False, projected=[]).via("15f37f87a")
@example(steps=0, ending="cancelled", refuse_running=True, projected=[]).via(
    "05131ae0f"
)
@example(
    steps=1, ending="max_turns", refuse_running=False, projected=["artifact.version"]
).via("9ae3cf057")
def test_however_a_rollout_ends_its_trace_is_complete(
    steps: int, ending: str, refuse_running: bool, projected: list[str]
) -> None:
    """Every way a rollout ends leaves one complete, terminal trace.

    After zero or more steps, a session ended by ``finish(status)`` for any
    terminal status that needs no completion evidence, or by a sampler that
    raises inside ``run``, records exactly one ``episode.finished`` and its
    completion contract is terminal with a complete trace. ``"running"`` is
    never a finish status: the recorder refuses it and the episode stays
    open. Artifact and Compute facts projected after the end leave the
    contract as it was.

    Generalises: 15f37f87a, 05131ae0f, 9ae3cf057.
    """
    session, recorder = _end(steps, ending, refuse_running)
    assert session.finished
    trajectory = recorder.snapshot()
    finished = [e for e in trajectory.execution_events if e.kind == "episode.finished"]
    assert len(finished) == 1
    contract = completion_contract(trajectory)
    assert contract.terminal and contract.trace_complete, contract.failure
    for n, kind in enumerate(projected):
        recorder.add_event(
            ExecutionEvent(
                f"projected:{kind}:{n}",
                recorder.episode.episode_id,
                kind,
                recorder.now_ms(),
                payload={"version_id": f"v{n}"},
            )
        )
    assert completion_contract(recorder.snapshot()) == contract


@pytest.mark.xfail(
    strict=True,
    reason=(
        "RolloutSession.finish('plan') is accepted (rl_runs maps plan to a "
        "completed receipt) but atif.completion_contract has no 'plan' status, "
        "so the trace reads 'unknown terminal status'"
    ),
)
@given(steps=st.integers(0, 1))
@example(steps=0)
def test_a_plan_finish_is_a_status_the_contract_knows(steps: int) -> None:
    """A status ``finish`` accepts is one the completion contract can judge.

    Generalises: 15f37f87a.
    """
    _, recorder = _end(steps, "plan", False)
    contract = completion_contract(recorder.snapshot())
    assert contract.failure is None or "unknown" not in contract.failure


# --- what a reward may cite -------------------------------------------------

_EP = "ep-verify"
_KNOWN = [
    "o0",
    "d0",
    "s0",
    "e0",
    "c0",
    "v-out",
    "job-1",
    "job-2",
    "v-in",
    "src-1",
]
_UNKNOWN = ["o9", "v-zz", "job-9", "src-2", "d0 ", "e1"]


def _verifiable() -> TrajectoryRecorder:
    recorder = TrajectoryRecorder(Episode(_EP, "task", "session", 1))
    recorder.add_observation(
        Observation("o0", _EP, "d0", [{"role": "user", "content": "t"}], 1)
    )
    recorder.add_decision(
        PolicyDecision(
            "d0", _EP, 0, "o0", "h", "policy", "v1", {"type": "python", "code": ""}, 2
        )
    )
    recorder.add_segment(Segment("s0", _EP, "phase", 3, decision_id="d0"))
    recorder.add_event(
        ExecutionEvent(
            "e0",
            _EP,
            "cell.completed",
            4,
            payload={
                "version_id": "v-out",
                "inputs": {"input_versions": ["v-in"]},
                "jobs": [{"job_ids": ["job-1", "job-2"]}],
            },
            decision_id="d0",
            source_id="src-1",
        )
    )
    recorder.add_cost(CostRecord("c0", _EP, 5, wall_time_ms=1, decision_id="d0"))
    recorder.finish("failed")
    return recorder


class _Verifier:
    name = "science"
    version = "v1"

    def __init__(self, annotation: RewardAnnotation) -> None:
        self.annotation = annotation

    def verify(self, trajectory: Any) -> list[RewardAnnotation]:
        return [self.annotation]


@given(
    refs=st.lists(st.sampled_from(_KNOWN + _UNKNOWN), max_size=3, unique=True),
    decision=st.sampled_from([None, "d0", "d9"]),
    segment=st.sampled_from([None, "s0", "s9"]),
)
@example(refs=["v-zz"], decision=None, segment=None).via("a75f3f227")
@example(refs=[], decision="d9", segment=None).via("a75f3f227")
@example(refs=["src-1"], decision="d0", segment=None).via("59d21bf8b")
@example(refs=["job-2", "v-in"], decision=None, segment="s0").via("494b169c1")
def test_a_reward_cites_exactly_the_evidence_the_trajectory_holds(
    refs: list[str], decision: str | None, segment: str | None
) -> None:
    """A verifier's reward is stored iff everything it cites is in the trajectory.

    A reward annotation that names a decision, a segment, or evidence ids
    (records, an event's source, or an Artifact version or Compute job id
    anywhere in an event payload, list-valued keys included) is accepted
    exactly when each of them exists in the trajectory it scored; a refused
    reward writes nothing.

    Generalises: a75f3f227, 59d21bf8b, 494b169c1.
    """
    recorder = _verifiable()
    annotation = RewardAnnotation(
        "r0",
        _EP,
        1.0,
        "science",
        "v1",
        6,
        decision_id=decision,
        segment_id=segment,
        evidence_refs=tuple(refs),
    )
    known = (
        all(ref in _KNOWN for ref in refs)
        and decision in (None, "d0")
        and segment in (None, "s0")
    )
    if known:
        apply_verifier(recorder, _Verifier(annotation))
        assert [r.annotation_id for r in recorder.snapshot().rewards] == ["r0"]
    else:
        with pytest.raises(ValueError, match="unknown"):
            apply_verifier(recorder, _Verifier(annotation))
        assert recorder.snapshot().rewards == ()


# --- a durable budget shared by two wrappers --------------------------------

_LIMITS = {"gpu_seconds": 3}


@pytest.fixture(scope="module")
def budget_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    # The Store itself is opened per test: conftest closes every Store after
    # each test.
    return Config(data_dir=tmp_path_factory.mktemp("budget")).db_path


_OP = st.tuples(
    st.integers(0, 1),
    st.sampled_from(["reserve", "release", "commit"]),
    st.sampled_from(["a", "b"]),
    st.integers(0, 2),
)


@given(ops=st.lists(_OP, min_size=1, max_size=6))
@example(ops=[(0, "reserve", "a", 1), (1, "reserve", "b", 1)]).via("db1221467")
def test_a_budget_wrapper_is_the_store_after_every_operation(
    budget_db: Path, ops: list[tuple[int, str, str, int]]
) -> None:
    """A durable budget wrapper never keeps a transition the Store did not take.

    Two wrappers of one Store-backed budget interleave integer reservations,
    releases and commits. After an operation that lost the revision race to
    the other wrapper, the wrapper's state is the Store's; after one that
    returned, it is the Store's or (an idempotent repeat) unchanged; after any
    other refusal it is what it was before the call.

    Generalises: db1221467.
    """
    rl_store = get_store(budget_db)
    budget_id = f"budget-{uuid.uuid4().hex}"
    wrappers = [rl_store.rl.budget_ledger(budget_id, _LIMITS) for _ in range(2)]

    def stored() -> Any:
        return rl_store.rl.budget_ledger(budget_id, _LIMITS).state()

    for who, kind, allocation, amount in ops:
        wrapper = wrappers[who]
        before = wrapper.state()
        try:
            if kind == "reserve":
                wrapper.reserve(allocation, {"gpu_seconds": amount})
            elif kind == "release":
                wrapper.release(allocation)
            else:
                wrapper.commit(allocation, {"gpu_seconds": amount})
        except Exception as error:  # noqa: BLE001 - every refusal is checked
            if "revision conflict" in str(error):
                assert wrapper.state() == stored()
            else:
                assert wrapper.state() == before
        else:
            # An idempotent repeat changes nothing and need not resync.
            assert wrapper.state() in (before, stored())
