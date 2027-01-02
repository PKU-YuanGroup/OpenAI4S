"""Kernel boundaries bind only trusted local bootstraps to fresh candidates."""

import json
import sys

import pytest

from openai4s.agent.engine import AgentEngine
from openai4s.agent.models import ExecutionOutcome, ModelReply
from openai4s.kernel import Kernel
from openai4s.kernel.recovery import (
    REPLAY_SAFE,
    BootstrapManifest,
    KernelRecoveryOrchestrator,
    RecoveryRecipe,
    RecoveryStep,
)
from openai4s.rl import (
    BoundaryCheckpoint,
    BoundaryRestoreError,
    Episode,
    KernelReplay,
    RolloutEnvironment,
)


class Notebook:
    def __init__(self, reset):
        self.reset = reset
        self.history = []
        self.kernel = None

    def candidate(self, manifest):
        kernel = Kernel(cwd=manifest.working_directory)
        kernel.generation_id = self.reset.episode.episode_id
        return kernel

    def execute(self, action, reply, state):
        if self.kernel is None:
            self.kernel = self.candidate(self.binding().manifest)
        response = self.kernel.execute(action.code)
        assert not response["error"]
        self.history.append(
            RecoveryStep("replay_cell", {"code": action.code}, REPLAY_SAFE)
        )
        return ExecutionOutcome(observation=response["stdout"])

    def binding(self):
        version = sys.version.split()[0]

        def replay(kernel, code, language, payload):
            self.history.append(RecoveryStep("replay_cell", payload, REPLAY_SAFE))
            return kernel.execute(code)

        def publish(kernel):
            self.kernel = kernel

        return KernelReplay(
            BootstrapManifest(
                "python", sys.executable, version, str(self.reset.workspace)
            ),
            capture_recipe=lambda: RecoveryRecipe(
                tuple(self.history), {"python": ("x",)}, namespace_coverage="verified"
            ),
            approve_recipe=lambda recipe: all(
                s.payload["code"].strip() == "x = 41" for s in recipe.steps
            ),
            orchestrator=KernelRecoveryOrchestrator(
                build_candidate=self.candidate,
                bootstrap_candidate=lambda k, m: None,
                hydrate_workspace=lambda k, p: pytest.fail("unexpected hydration"),
                hydrate_artifact=lambda k, p: pytest.fail("unexpected hydration"),
                execute_cell=replay,
                inspect_symbols=lambda k, lang: [
                    v["name"] for v in k.inspect_variables()["variables"]
                ],
                artifact_digest=lambda k, name: None,
                inspect_environment=lambda k: {"runtime_version": version},
                publish=publish,
            ),
        )

    def close(self):
        if self.kernel is not None:
            self.kernel.shutdown()


def notebook(tmp_path, replay=True):
    return RolloutEnvironment(
        lambda reset: AgentEngine(None, Notebook(reset)),
        workspace_root=tmp_path,
        kernel_replay=(lambda engine: engine.executor.binding()) if replay else None,
        close_engine=lambda engine: engine.executor.close(),
    )


def cell(code):
    return ModelReply(content=f"```python\n{code}\n```")


def test_verified_replay_into_real_fresh_kernel(tmp_path):
    env = notebook(tmp_path)
    root = env.reset(Episode("root", "compute", "frame", 1), [], max_turns=3)
    root.step(cell("x = 41"))
    path = tmp_path / "boundary.json"
    root.capture_boundary().save(path)
    root.step(cell("x = 0"))
    saved = BoundaryCheckpoint.load(path)
    branch = env.fork_from_boundary(saved, seed=2)
    try:
        assert branch.restore_report.kernel_restored is True
        assert branch.step(cell("print(x + 1)")).outcome.observation == "42\n"
        assert root.step(cell("print(x)")).outcome.observation == "0\n"
    finally:
        for session in (branch, root):
            session.finish()
            session.release()
    with pytest.raises(BoundaryRestoreError) as err:
        notebook(tmp_path, False).fork_from_boundary(saved, seed=3)
    assert err.value.report.status == "unsupported"
    malformed = saved.to_dict()
    malformed["kernel"] = {}
    with pytest.raises(BoundaryRestoreError) as err:
        env.fork_from_boundary(BoundaryCheckpoint(json.dumps(malformed)), seed=4)
    assert err.value.report.status == "failed"
    for code in ["x = 9", "open('side-effect', 'w')", "x = 41"]:
        data = saved.to_dict()
        recipe = data["kernel"]["recipe"]
        recipe["steps"][0]["payload"]["code"] = code
        if code == "x = 41":
            recipe["required_symbols"]["python"].append("absent")
        with pytest.raises(BoundaryRestoreError) as err:
            env.fork_from_boundary(BoundaryCheckpoint(json.dumps(data)), seed=4)
        assert err.value.report.status == "partial"
        assert err.value.report.kernel_restored is False
    assert not list(tmp_path.glob("episode-*"))


def test_workspace_cannot_silently_drop_notebook_state(tmp_path):
    env = notebook(tmp_path, False)
    root = env.reset(Episode("root", "compute", "frame", 1), [], max_turns=2)
    root.step(cell("x = 41"))
    checkpoint = root.capture_boundary()
    root.finish()
    root.release()
    with pytest.raises(BoundaryRestoreError) as err:
        env.fork_from_boundary(checkpoint, seed=8)
    assert err.value.report.status == "partial"
    assert err.value.report.workspace_restored
    assert not err.value.report.kernel_restored
