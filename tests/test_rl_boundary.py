"""Local fresh continuations exercise the real engine, sink and workspace CAS."""

import json
import random

import pytest

from openai4s.agent.engine import AgentEngine
from openai4s.agent.models import ExecutionOutcome, ModelReply
from openai4s.rl import (
    BoundaryCheckpoint,
    BoundaryRestoreError,
    BudgetExceeded,
    DatasetSnapshot,
    Episode,
    RolloutDataset,
    RolloutEnvironment,
)


class Counter:
    def __init__(self):
        self.values = []

    def policy_tools(self, messages):
        return (
            {
                "name": "add",
                "description": str(len(self.values)),
                "input_schema": {"type": "object"},
            },
        )

    def execute(self, action, reply, state):
        self.values.append(reply.content)
        return ExecutionOutcome(
            history_messages=({"role": "user", "content": reply.content},)
        )

    def capture_state(self):
        return {"values": self.values}

    def restore_state(self, state):
        self.values = state["values"]

    def validate_state(self, state):
        return {"valid": self.capture_state() == state}


def environment(path, counter=Counter, **kwargs):
    return RolloutEnvironment(
        lambda reset: AgentEngine(None, counter()),
        workspace_root=path,
        state_provider=lambda engine: engine.executor,
        **kwargs,
    )


def start(env, **kwargs):
    return env.reset(
        Episode("parent", "task", "sid", 1, "policy", "v1"),
        [{"role": "user", "content": "start"}],
        initial_artifacts={"input": "v1"},
        max_turns=3,
        **kwargs,
    )


def test_boundary_freezes_next_prompt_and_running_prefix(tmp_path):
    env = environment(tmp_path)
    session = start(env)
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    session.step(ModelReply(content="first"))
    boundary = session.capture_boundary(name="first step")
    data = boundary.to_dict()
    assert data["messages"] == list(session.observe())
    assert data["tools"][0]["description"] == "1"
    assert data["mode"] == "explicit_state"
    assert boundary.prefix == session.recorder.snapshot()
    assert boundary.prefix.episode.metadata["reset"]["initial_artifacts"] == {
        "input": "v1"
    }
    data["environment"]["values"].clear()
    session.run(lambda obs: ModelReply(content="later"))
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    env.release(session)
    path = tmp_path / "checkpoint.json"
    boundary.save(path)
    loaded = BoundaryCheckpoint.load(path)
    assert loaded == boundary
    assert loaded.to_dict()["environment"] == {"values": ["first"]}
    assert len(loaded.prefix.decisions) == 1
    data["prefix"]["episode"]["status"] = "done"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="nonterminal"):
        BoundaryCheckpoint.load(path)


def test_cannot_capture_during_or_after_failed_execution(tmp_path):
    class Broken(Counter):
        def execute(self, action, reply, state):
            with pytest.raises(RuntimeError, match="in progress"):
                session.capture_boundary()
            if state.turn:
                raise ValueError("execution failed")
            return super().execute(action, reply, state)

    env = environment(tmp_path, Broken)
    session = start(env)
    session.step(ModelReply(content="ok"))
    with pytest.raises(ValueError, match="execution failed"):
        session.step(ModelReply(content="fail"))
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    session.finish("failed")
    env.release(session)


def test_completion_signal_and_tripped_circuit_are_not_decision_points(tmp_path):
    from openai4s.agent.runtime import CompletionSignal

    env = environment(tmp_path)
    session = start(env)
    session.step(ModelReply(content="ok"))
    data = session.capture_boundary().to_dict()
    data["circuit"]["trip_reason"] = "same_action"
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="stable"):
        BoundaryCheckpoint.load(path)
    session.engine.completion = CompletionSignal(lambda: {"output": 1})
    with pytest.raises(RuntimeError, match="stable"):
        session.capture_boundary()
    session.finish()
    env.release(session)


def test_live_siblings_have_independent_state_rng_and_workspaces(tmp_path):
    from openai4s.config import Config
    from openai4s.store import get_store

    store = get_store(Config(data_dir=tmp_path / "store").db_path)
    try:
        env = environment(tmp_path / "work", repository=store.rl)
        root = start(env, config={"precision": 6}, budget={"turns": 3})
        root.state.metadata["nested"] = {"n": [1]}
        root.step(ModelReply(content="prefix"))
        (root.workspace / "file").write_text("frozen")
        checkpoint = root.capture_boundary()
        root.state.metadata["nested"]["n"].append(9)
        (root.workspace / "file").write_text("future")
        root.step(ModelReply(content="parent"))
        before = random.getstate()
        a = env.fork_from_boundary(checkpoint, seed=101)
        b = env.fork_from_boundary(checkpoint, seed=102)
        assert env.active and a.workspace != b.workspace != root.workspace
        assert a.restore_report.status == "complete"
        assert a.restore_report.kernel_restored is None
        assert a.state.turn == 0 and a.state.max_turns == 2
        assert a.state.last_reply.content == "prefix"
        assert a.state.metadata["nested"] == {"n": [1]}
        assert a.rng.random() == random.Random(101).random()
        assert b.rng.random() == random.Random(102).random()
        assert random.getstate() == before
        assert a.observe() == b.observe() == tuple(checkpoint.to_dict()["messages"])
        assert a.current_tools == b.current_tools
        assert (a.workspace / "file").read_text() == "frozen"
        (a.workspace / "file").write_text("branch a")
        a.step(ModelReply(content="left"))
        assert (b.workspace / "file").read_text() == "frozen"
        assert (root.workspace / "file").read_text() == "future"
        assert b.state_provider.values == ["prefix"]
        assert root.state_provider.values == ["prefix", "parent"]
        for session in (root, b, a):
            result = session.run(lambda obs: ModelReply(content="end"))
            assert session.release() == result
            assert not session.workspace.exists()
            assert store.rl.load_trajectory(result.episode.episode_id) == result
            if session is not root:
                assert result.episode.parent_episode_id == "parent"
                assert result.episode.metadata["reset"]["config"] == {"precision": 6}
                assert result.episode.metadata["boundary_id"] == checkpoint.boundary_id
                assert len(result.decisions) == 2
                assert (
                    result.decisions[0].parent_decision_id
                    == checkpoint.prefix.decisions[-1].decision_id
                )
    finally:
        store.close()


def test_restore_failure_is_strict_and_cleanup_is_local(tmp_path):
    class Invalid(Counter):
        def validate_state(self, state):
            return {"valid": False}

    class NoOp(Counter):
        def restore_state(self, state):
            pass

        def validate_state(self, state):
            return {"valid": True}

    class Broken(Counter):
        def restore_state(self, state):
            raise ValueError("bad state")

    env = environment(tmp_path)
    root = start(env)
    root.step(ModelReply(content="prefix"))
    point = root.capture_boundary()
    for other, status in [
        (environment(tmp_path, Invalid), "partial"),
        (environment(tmp_path, NoOp), "partial"),
        (environment(tmp_path, Broken), "failed"),
        (
            RolloutEnvironment(
                lambda reset: AgentEngine(None, Counter()), workspace_root=tmp_path
            ),
            "unsupported",
        ),
    ]:
        with pytest.raises(BoundaryRestoreError) as err:
            other.fork_from_boundary(point, seed=1)
        assert err.value.report.status == status
        assert err.value.report.workspace_restored
        assert list(tmp_path.glob("episode-*")) == [root.workspace]
    root.finish()
    root.release()


def test_workspace_only_reopens_after_release_and_rejects_skipped_paths(tmp_path):
    class Files:
        def execute(self, action, reply, state):
            return ExecutionOutcome()

    def build(reset):
        if reset.branch_seed is not None:
            assert (reset.workspace / "data").read_bytes() == b"abc"
        return AgentEngine(None, Files())

    env = RolloutEnvironment(build, workspace_root=tmp_path)
    root = start(env)
    (root.workspace / "data").write_bytes(b"abc")
    root.step(ModelReply(content="read"))
    path = tmp_path / "point.json"
    root.capture_boundary().save(path)
    (root.workspace / "link").symlink_to(root.workspace / "data")
    skipped = root.capture_boundary()
    root.finish()
    root.release()
    other = RolloutEnvironment(build, workspace_root=tmp_path)
    with pytest.raises(BoundaryRestoreError) as err:
        other.fork_from_boundary(skipped, seed=2)
    assert err.value.report.status == "partial"
    branch = other.fork_from_boundary(BoundaryCheckpoint.load(path), seed=1)
    assert branch.restore_report.mode == "workspace"
    assert branch.restore_report.environment_restored is None
    branch.finish()
    branch.release()


def test_workspace_rejects_symlink_added_by_branch_factory(tmp_path):
    def build(reset):
        if reset.branch_seed is not None:
            (reset.workspace / "link").symlink_to(tmp_path)
        return AgentEngine(None, Counter())

    env = RolloutEnvironment(
        build, workspace_root=tmp_path, state_provider=lambda e: e.executor
    )
    root = start(env)
    root.step(ModelReply(content="prefix"))
    with pytest.raises(BoundaryRestoreError) as err:
        env.fork_from_boundary(root.capture_boundary(), seed=1)
    assert err.value.report.status == "partial"
    assert not err.value.report.workspace_restored
    root.finish()
    root.release()


@pytest.mark.parametrize("limit", ["tool_calls", "max_tokens", "execution_seconds"])
def test_strict_root_and_fork_enforce_same_budget(tmp_path, limit):
    from openai4s.agent.actions import NativeToolCall
    from openai4s.llm.usage import RawUsage

    def reply(n):
        return ModelReply(
            content="add",
            tool_calls=tuple(
                NativeToolCall(str(i), None, "add", i, "{}", {}) for i in range(n)
            ),
            usage=RawUsage({"input_tokens": 2, "output_tokens": n}, final=True),
        )

    env = environment(tmp_path, enforce_task_budget=True)
    limits = {"tool_calls": 2, "max_tokens": 6, "execution_seconds": 0.02}
    parent = start(env, budget={limit: limits[limit]})
    parent.sink.clock_ns = iter((0, 10_000_000)).__next__
    parent.step(reply(1))
    child = env.fork_from_boundary(parent.capture_boundary(), seed=42)
    assert child.task_budget.remaining(limit) == parent.task_budget.remaining(limit)
    for session in (parent, child):
        if limit != "execution_seconds":
            with pytest.raises(BudgetExceeded):
                session.step(reply(2))
            assert session.state_provider.values == ["add"]
        session.sink.clock_ns = iter((0, 20_000_000)).__next__
        assert session.step(reply(1)).stop_reason == "budget_exhausted"
        assert session.finished and session.task_budget.remaining(limit) == 0
        assert session.state_provider.values == ["add", "add"]
        session.release()


def test_strict_root_rejects_exhausted_budget_before_dispatch(tmp_path):
    env = environment(tmp_path, enforce_task_budget=True)
    with pytest.raises(ValueError, match="exhausted"):
        start(env, budget={"tool_calls": 0})
    assert not env.active


def test_strict_root_and_fork_use_the_tighter_turn_limit(tmp_path):
    env = environment(tmp_path, enforce_task_budget=True)
    root = start(env, budget={"turns": 2})
    root.step(ModelReply(content="first"))
    branch = env.fork_from_boundary(root.capture_boundary(), seed=1)
    for session in (root, branch):
        assert session.task_budget.remaining("turns") == 1
        assert session.step(ModelReply(content="last")).stop_reason == "max_turns"
        session.release()


def test_branch_time_overrun_stops_before_next_decision(tmp_path):
    env = environment(tmp_path)
    root = start(env, budget={"max_execution_seconds": 0.01})
    root.sink.clock_ns = lambda: 0
    root.step(ModelReply(content="prefix"))
    branch = env.fork_from_boundary(root.capture_boundary(), seed=1)
    branch.sink.clock_ns = iter((0, 50_000_000)).__next__
    assert branch.step(ModelReply(content="slow")).stop_reason == "budget_exhausted"
    assert branch.task_budget.remaining("max_execution_seconds") == 0
    branch.release()
    root.finish()
    root.release()


def test_restore_preserves_routed_cell_even_without_projected_tools(tmp_path):
    from openai4s.agent.actions import CodeCell, NativeToolCall

    class CellModel:
        offers_run_cell = True

    class NoTools(Counter):
        def policy_tools(self, messages):
            return ()

    env = RolloutEnvironment(
        lambda reset: AgentEngine(CellModel(), NoTools()),
        workspace_root=tmp_path,
        state_provider=lambda engine: engine.executor,
    )
    root = start(env)
    call = NativeToolCall("c", None, "run_cell", 0, '{"code":"x=1"}', {"code": "x=1"})
    root.step(ModelReply(tool_calls=(call,)))
    assert isinstance(root.state.last_action, CodeCell)
    branch = env.fork_from_boundary(root.capture_boundary(), seed=1)
    assert branch.state.last_action == root.state.last_action
    assert branch.state.last_action.tool_call == call
    for session in (branch, root):
        session.finish()
        session.release()


def test_intercepted_batch_cannot_exceed_branch_budget(tmp_path):
    from openai4s.agent.actions import NativeToolCall

    class Expand:
        def intercept(self, reply, state):
            if reply.content == "expand":
                calls = tuple(
                    NativeToolCall(str(i), None, "add", i, "{}", {}) for i in range(2)
                )
                return ModelReply(content="expanded", tool_calls=calls)
            return reply

    env = RolloutEnvironment(
        lambda reset: AgentEngine(None, Counter(), reply_interceptor=Expand()),
        workspace_root=tmp_path,
        state_provider=lambda engine: engine.executor,
    )
    root = start(env, budget={"tool_calls": 1})
    root.step(ModelReply(content="prefix"))
    branch = env.fork_from_boundary(root.capture_boundary(), seed=1)
    with pytest.raises(BudgetExceeded):
        branch.step(ModelReply(content="expand"))
    assert branch.state_provider.values == ["prefix"]
    assert branch.finished
    assert not branch.release().decisions
    root.finish()
    root.release()


def test_prefix_budget_and_independent_suffix_usage(tmp_path):
    from openai4s.agent.actions import NativeToolCall
    from openai4s.llm.usage import RawUsage

    def reply(n):
        return ModelReply(
            content="call",
            tool_calls=tuple(
                NativeToolCall(str(i), None, "add", i, "{}", {}) for i in range(n)
            ),
            usage=RawUsage({"input_tokens": 12, "output_tokens": 3}, final=True),
        )

    env = environment(tmp_path)
    root = start(
        env,
        budget={
            "max_turns": 3,
            "max_tool_calls": 3,
            "max_tokens": 50,
            "max_execution_seconds": 20,
        },
    )
    root.step(reply(2))
    checkpoint = root.capture_boundary()
    for seed in (2, 3):
        branch = env.fork_from_boundary(checkpoint, seed=seed)
        limits = branch.task_budget.limits
        assert limits["max_tool_calls"] == 1
        assert limits["max_tokens"] == 35
        assert limits["max_turns"] == 2
        assert limits["max_execution_seconds"] == root.task_budget.remaining(
            "max_execution_seconds"
        )
        with pytest.raises(BudgetExceeded):
            branch.step(reply(2))
        assert branch.state_provider.values == ["call"]
        assert branch.step(reply(1)).stop_reason == "budget_exhausted"
        assert branch.task_budget.used["max_tokens"] == 15
        assert len(branch.release().decisions) == 1
    assert root.task_budget.remaining("max_tool_calls") == 1
    root.finish()
    root.release()


def test_unmeasured_tokens_and_unrecognized_quotas_do_not_fork(tmp_path):
    for budget in [{"max_tokens": 42}, {"global_api_quota": 100}]:
        env = environment(tmp_path)
        root = start(env, budget=budget)
        root.step(ModelReply(content="unmeasured"))
        with pytest.raises(ValueError, match="budget"):
            root.capture_boundary()
        root.finish()
        root.release()


def test_failing_provider_releases_raw_engine(tmp_path):
    closed = []

    def fail(engine):
        raise RuntimeError("no provider")

    env = RolloutEnvironment(
        lambda reset: AgentEngine(None, Counter()),
        workspace_root=tmp_path,
        state_provider=fail,
        close_engine=closed.append,
    )
    with pytest.raises(RuntimeError, match="no provider"):
        start(env)
    assert len(closed) == 1 and not env.active
    assert not list(tmp_path.glob("episode-*"))


def test_partial_cost_row_cannot_stand_in_for_measured_usage(tmp_path):
    from openai4s.rl import CostRecord

    root = start(environment(tmp_path), budget={"tokens": 42})
    root.step(ModelReply(content="partial"))
    root.recorder.add_cost(
        CostRecord(
            "partial",
            "parent",
            1,
            decision_id="parent:decision-0",
            source="policy_reply",
            completion_tokens=3,
        )
    )
    with pytest.raises(ValueError, match="measured"):
        root.capture_boundary()
    root.finish()
    root.release()


def test_compact_suffix_and_materialized_view_are_distinct(tmp_path):
    from openai4s.rl import RewardAnnotation

    env = environment(tmp_path)
    root = start(env)
    root.step(ModelReply(content="shared-only"))
    b = root.capture_boundary()
    other = root.capture_boundary()
    root.step(ModelReply(content="never exported"))
    root.finish()
    root.release()
    a = env.fork_from_boundary(b, seed=42, sampling_config={"temperature": 0.4})
    a.run(lambda obs: ModelReply(content="fresh"))
    a.recorder.add_reward(
        RewardAnnotation("score", a.recorder.episode.episode_id, 1, "test", "v1", 2)
    )
    suffix = a.release()
    before = suffix.canonical_json()
    compact = b.export_suffix(suffix)
    assert "shared-only" not in compact and "never exported" not in compact
    assert b.load_suffix(compact).canonical_json() == before
    with pytest.raises(ValueError, match="does not belong"):
        other.load_suffix(compact)
    changed = json.loads(compact)
    changed["suffix"]["observations"][0]["shared_messages"] = 0
    with pytest.raises(ValueError, match="prompt"):
        b.load_suffix(json.dumps(changed))
    full = b.materialize(suffix)
    assert full.episode.metadata["shared_decisions"] == 1
    assert full.episode.metadata["sampling_config"] == {"temperature": 0.4}
    assert [d.turn for d in full.decisions] == [0, 1, 2]
    assert [e.sequence for e in full.execution_events] == list(
        range(1, len(full.execution_events) + 1)
    )
    assert full.execution_events[-1].payload["turns"] == 3
    assert len(full.rewards) == 1 and len(full.costs) == 3
    snapshot = DatasetSnapshot.from_trajectory(full, "full", created_at=3)
    dataset = RolloutDataset.from_trajectory(full, snapshot)
    assert [s.decision_id for s in dataset.samples] == [
        d.decision_id for d in suffix.decisions
    ]
    assert [s.turn for s in dataset.samples] == [1, 2]
    assert dataset.samples[-1].terminal
    assert len(dataset.episode_rewards) == 1
    assert sum(len(s.costs) for s in dataset.samples) == len(suffix.costs)
    all_samples = RolloutDataset.from_trajectory(
        full, snapshot, include_shared_prefix=True
    ).samples
    assert [s.turn for s in all_samples] == [0, 1, 2]
    assert "never exported" not in full.canonical_json()
    assert suffix.canonical_json() == before and len(suffix.costs) == 2
    with pytest.raises(ValueError, match="does not belong"):
        b.materialize(full)


def test_nested_boundaries_require_ancestors(tmp_path):
    env = environment(tmp_path)
    root = start(env)
    root.step(ModelReply(content="first"))
    first = root.capture_boundary()
    a = env.fork_from_boundary(first, seed=1)
    a.step(ModelReply(content="second"))
    second = a.capture_boundary()
    b = env.fork_from_boundary(second, seed=2)
    b.run(lambda obs: ModelReply(content="third"))
    suffix = b.release()
    assert suffix.episode.metadata["root_episode_id"] == "parent"
    with pytest.raises(ValueError, match="ancestor"):
        second.materialize(suffix)
    full = second.materialize(suffix, ancestors={first.boundary_id: first})
    assert full.episode.metadata["shared_decisions"] == 2
    snapshot = DatasetSnapshot.from_trajectory(full, "nested", created_at=3)
    (sample,) = RolloutDataset.from_trajectory(full, snapshot).samples
    assert sample.decision_id == suffix.decisions[0].decision_id
    assert [d.assistant_message["content"] for d in full.decisions] == [
        "first",
        "second",
        "third",
    ]
    for session in (a, root):
        session.finish()
        session.release()
