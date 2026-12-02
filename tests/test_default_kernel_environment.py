"""G-23: the default kernel is the managed science environment, not the app's venv.

An artifact's Environment page listed mypy, pytest, pre_commit and virtualenv
because the kernel was the daemon's own virtualenv. With a managed ``python``
generation applied, a Web session already defaulted to it, but ``openai4s
run`` still spawned ``sys.executable``, and a managed generation's ``bin``
read back as an environment called "prefix" -- so the agent's ``env_list``
said "prefix", an install card named "prefix", and the CLI never seeded the
environment at all, sending installs to the daemon's venv while the kernel
ran elsewhere.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.kernel import environments as E
from openai4s.kernel.env_generations import EnvironmentStore

_ENV_ROOT_SOURCES = (
    "OPENAI4S_ENV_ROOTS",
    "OPENAI4S_ENV_HIDE",
    "OPENAI4S_DEFAULT_ENV",
    "CONDA_ENVS_DIRS",
    "CONDA_ENVS_PATH",
    "MAMBA_ROOT_PREFIX",
    "CONDA_PREFIX",
)


@pytest.fixture(autouse=True)
def _isolated_discovery(tmp_path, monkeypatch):
    for var in _ENV_ROOT_SOURCES:
        monkeypatch.delenv(var, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(E.sys, "base_prefix", str(tmp_path / "no-system-python"))
    monkeypatch.setenv("OPENAI4S_ENV_GENERATIONS_ROOT", str(tmp_path / "generations"))
    E.invalidate_cache()
    yield
    E.invalidate_cache()


def _apply_python_generation(tmp_path: Path) -> tuple[str, Path]:
    """Apply a managed `python` generation whose interpreter is this one."""
    spec = tmp_path / "python.yml"
    spec.write_text("name: python\ndependencies:\n  - numpy\n", encoding="utf-8")

    def runner(argv, cwd):
        prefix = Path(argv[argv.index("--prefix") + 1])
        (prefix / "bin").mkdir(parents=True)
        (prefix / "bin" / "python").symlink_to(sys.executable)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    store = EnvironmentStore(tmp_path / "generations", runner=runner)
    plan = store.plan("python", spec, tool="micromamba")
    result = store.apply(
        plan,
        spec,
        tool="micromamba",
        build=lambda prefix, staged: ["micromamba", "--prefix", str(prefix)],
        verify=lambda prefix: (str(prefix / "bin" / "python"), []),
    )
    assert result.ok, result.detail
    E.invalidate_cache()
    return result.generation.id, Path(result.generation.prefix)


def test_with_no_managed_generation_the_kernel_stays_on_the_daemon_interpreter():
    assert E.default_env_name() == "base"
    assert E.default_kernel_environment() is None


def test_an_applied_managed_generation_is_the_default_kernel(tmp_path):
    generation_id, prefix = _apply_python_generation(tmp_path)
    assert E.default_env_name() == "python"
    environment = E.default_kernel_environment()
    assert environment is not None
    assert environment.generation_id == generation_id
    assert Path(environment.interpreter) == prefix / "bin" / "python"
    assert environment.interpreter != sys.executable


def test_openai4s_default_env_still_wins(tmp_path, monkeypatch):
    _apply_python_generation(tmp_path)
    monkeypatch.setenv("OPENAI4S_DEFAULT_ENV", "base")
    assert E.default_env_name() == "base"
    assert E.default_kernel_environment() is None


def test_a_managed_generation_is_named_after_its_environment_not_prefix(tmp_path):
    from openai4s.tools.env_create import install_target
    from openai4s.tools.env_list import EnvListTool

    _generation_id, prefix = _apply_python_generation(tmp_path)
    bin_dir = str(prefix / "bin")
    assert E.environment_name_for_bin(bin_dir) == "python"
    interpreter, name = install_target(bin_dir)
    assert name == "python"
    assert interpreter == str(prefix / "bin" / "python")
    runtime = SimpleNamespace(active_env_bin=bin_dir)
    assert EnvListTool.current_environment_name(runtime) == "python"
    # The layout is recognised even before discovery has seen it.
    E.invalidate_cache()
    unseen = tmp_path / "other" / "r" / "generations" / "env-x" / "prefix" / "bin"
    assert E.environment_name_for_bin(unseen) == "r"
    # An ordinary conda env keeps the old reading.
    assert E.environment_name_for_bin("/opt/conda/envs/struct/bin") == "struct"
    assert E.environment_name_for_bin(None) == "base"


def test_the_web_session_resolves_the_managed_generation(tmp_path):
    from openai4s.config import Config, LLMConfig
    from openai4s.server import gateway as gateway_mod

    generation_id, prefix = _apply_python_generation(tmp_path)

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    session = SimpleNamespace(
        desired_env=None, env_name=None, root_frame_id="frame-default-env"
    )
    environment = runner._resolve_env(session)
    assert environment.name == "python"
    assert environment.generation_id == generation_id
    assert Path(environment.interpreter) == prefix / "bin" / "python"


def test_openai4s_run_spawns_in_the_managed_generation(tmp_path, monkeypatch):
    """The CLI path: `openai4s run` hands the Agent the managed environment."""
    import openai4s.agent as agent_pkg
    import openai4s.agent.loop as loop_mod
    from openai4s.config import Config, LLMConfig
    from openai4s.llm.models import TransportError

    generation_id, prefix = _apply_python_generation(tmp_path)
    module = importlib.import_module("openai4s.cli.main")
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key", model="some-model"),
        max_turns=1,
    )
    monkeypatch.setattr(module, "get_config", lambda: cfg)

    def chat(messages, cfg, **kwargs):
        raise TransportError(
            "LLM HTTP 401: " + json.dumps({"error": {"message": "no"}}),
            status=401,
            body="",
        )

    monkeypatch.setattr(loop_mod, "chat", chat)
    monkeypatch.chdir(tmp_path)
    built = []
    real_agent = agent_pkg.Agent

    class RecordingAgent(real_agent):
        def __post_init__(self):
            super().__post_init__()
            built.append(self)

    monkeypatch.setattr(agent_pkg, "Agent", RecordingAgent)
    module.main(["run", "--quiet", "Compute 1+1."])
    assert built, "the CLI did not build an Agent"
    agent = built[0]
    assert agent.env is not None
    assert agent.env.env_name == "python"
    assert Path(agent.env.python) == prefix / "bin" / "python"
    assert Path(agent.env.env_root) == prefix
    # ...and the env tools see that environment, so an install targets it.
    assert agent.dispatcher.active_env_bin == str(prefix / "bin")


def test_the_artifact_snapshot_names_the_managed_generation(tmp_path, monkeypatch):
    """Provenance records the generation's interpreter and packages, not the daemon's."""
    from openai4s.config import Config
    from openai4s.kernel import preinstall
    from openai4s.server.artifacts import ArtifactManager
    from openai4s.store import get_store

    generation_id, prefix = _apply_python_generation(tmp_path)
    environment = E.default_kernel_environment()
    assert environment is not None
    frozen = [{"name": "numpy", "version": "2.0.0"}]
    seen = []
    monkeypatch.setattr(
        preinstall,
        "freeze_for",
        lambda interpreter: seen.append(interpreter) or frozen,
    )
    monkeypatch.setattr(
        preinstall,
        "full_freeze",
        lambda: pytest.fail("the daemon's own packages were recorded"),
    )
    cfg = Config(data_dir=tmp_path / "data")
    store = get_store(cfg.db_path)
    manager = ArtifactManager(
        data_dir=tmp_path / "data",
        store=store,
        workspace_for=lambda _frame: tmp_path,
        broadcast=lambda _frame, _event: None,
        guess_content_type=lambda _name: "text/plain",
        checksum=lambda _path: "x",
    )
    project = store.create_project(name="g23")
    root = store.new_frame(project_id=project["project_id"], kind="turn", status="done")
    store.create_kernel_generation(
        root_frame_id=root,
        branch_id=root,
        language="python",
        environment={
            "runtime": "python",
            "interpreter": environment.interpreter,
            "environment_name": environment.name,
            "environment_root": str(environment.root),
        },
        bootstrap={"status": "ok"},
        state="active",
    )
    snapshot_id = manager.capture_environment(root_frame_id=root)
    snapshot = store.get_env_snapshot(snapshot_id)
    assert snapshot["environment_name"] == "python"
    assert f"/generations/{generation_id}/prefix/" in snapshot["interpreter"]
    assert seen == [environment.interpreter]
    assert snapshot["packages"] == frozen
