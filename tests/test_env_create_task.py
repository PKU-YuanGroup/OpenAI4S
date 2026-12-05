"""G-21: a session can create an environment for its task, with approval.

``env_use`` only switched between existing environments, so a task that needed
a package no environment had either changed a shared environment or did
without. ``env_create_task`` builds ``task-<name>`` in the data directory from
an explicit conda-forge package list (``--override-channels``), then queues
the switch. It asks every time, no standing rule answers for it, and an
unattended run is refused before anyone is asked. No package manager runs
here: the build command is a fake runner.
"""

from __future__ import annotations

import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

from openai4s.kernel import env_provision
from openai4s.kernel import environments as E
from openai4s.tools import env_create_task as task_tool
from openai4s.tools.env_create_task import EnvCreateTaskTool, task_build_argv, validate


@pytest.fixture
def generations(tmp_path, monkeypatch):
    root = tmp_path / "data" / "environments"
    monkeypatch.setenv("OPENAI4S_ENV_GENERATIONS_ROOT", str(root))
    for var in (
        "OPENAI4S_ENV_ROOTS",
        "CONDA_ENVS_DIRS",
        "MAMBA_ROOT_PREFIX",
        "CONDA_PREFIX",
    ):
        monkeypatch.delenv(var, raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(E.sys, "base_prefix", str(tmp_path / "no-system-python"))
    monkeypatch.setattr(
        env_provision,
        "resolve_build_tool",
        lambda provisioner: ("/opt/fake/bin/micromamba", "path"),
    )
    monkeypatch.setattr(
        task_tool,
        "VERIFY",
        lambda prefix: (str(prefix / "bin" / "python"), []),
    )
    E.invalidate_cache()
    yield root
    E.invalidate_cache()


def _runner(calls: list, *, fail: bool = False):
    def factory(env):
        def run(argv, cwd):
            calls.append({"argv": list(argv), "env": dict(env)})
            if fail:
                return subprocess.CompletedProcess(
                    argv, 1, b"", b"LibMambaUnsatisfiableError: nothing provides nope\n"
                )
            prefix = Path(argv[argv.index("--prefix") + 1])
            (prefix / "bin").mkdir(parents=True)
            (prefix / "bin" / "python").symlink_to(sys.executable)
            return subprocess.CompletedProcess(argv, 0, b"", b"done\n")

        return run

    return factory


def _runtime():
    switched: list[str] = []
    return switched, types.SimpleNamespace(
        active_env_bin=None, active_r_env=None, on_env_switch=switched.append
    )


def test_the_package_list_is_conda_forge_names_only():
    assert validate({"name": "ml-regression", "packages": ["scikit-learn>=1.5"]}) == (
        "task-ml-regression",
        ["scikit-learn>=1.5"],
        "3.11",
    )
    for bad in (
        "conda-forge::numpy",
        "https://example.test/pkg.tar.bz2",
        "./local",
        "numpy; rm -rf /",
        "",
    ):
        assert isinstance(validate({"name": "x", "packages": [bad]}), str), bad
    assert "python" in validate({"name": "x", "packages": ["python=3.12"]})
    assert isinstance(validate({"name": "Bad Name", "packages": ["numpy"]}), str)
    assert isinstance(validate({"name": "x", "packages": []}), str)
    assert isinstance(
        validate({"name": "x", "packages": ["numpy"], "python": "2"}), str
    )
    # A model that already wrote the prefix does not get task-task-x.
    assert validate({"name": "task-x", "packages": ["numpy"]})[0] == "task-x"


def test_the_build_ignores_every_channel_but_conda_forge():
    argv = task_build_argv("micromamba", "/p", ["numpy", "scipy"], "3.12")
    assert argv[:5] == ["micromamba", "create", "--yes", "--prefix", "/p"]
    assert argv[5:8] == ["--override-channels", "-c", "conda-forge"]
    assert argv[8:] == ["python=3.12", "numpy", "scipy"]


def test_it_builds_task_env_in_the_data_dir_and_switches_to_it(
    generations, monkeypatch
):
    calls: list = []
    monkeypatch.setattr(task_tool, "RUNNER_FACTORY", _runner(calls))
    switched, runtime = _runtime()
    result = EnvCreateTaskTool().execute(
        runtime, {"name": "ml-regression", "packages": ["scikit-learn"]}
    )
    assert result["ok"] is True, result
    assert result["environment"] == "task-ml-regression"
    assert switched == ["task-ml-regression"]
    argv = calls[0]["argv"]
    assert "--override-channels" in argv and argv[argv.index("-c") + 1] == "conda-forge"
    prefix = Path(argv[argv.index("--prefix") + 1])
    assert generations in prefix.parents
    environment = E.get_environment("task-ml-regression")
    assert environment is not None
    assert environment.generation_id == result["generation_id"]
    assert E.is_task_environment(environment.name)
    # The same request again reuses the verified generation instead of rebuilding.
    again = EnvCreateTaskTool().execute(
        runtime, {"name": "ml-regression", "packages": ["scikit-learn"]}
    )
    assert again["ok"] is True and again["reused"] is True
    assert len(calls) == 1


def test_a_failed_build_switches_nothing_and_quotes_the_package_manager(
    generations, monkeypatch
):
    calls: list = []
    monkeypatch.setattr(task_tool, "RUNNER_FACTORY", _runner(calls, fail=True))
    switched, runtime = _runtime()
    result = EnvCreateTaskTool().execute(
        runtime, {"name": "broken", "packages": ["nope"]}
    )
    assert result["ok"] is False
    assert any("LibMambaUnsatisfiableError" in line for line in result["output_tail"])
    assert switched == []
    assert E.get_environment("task-broken") is None


def test_a_runtime_that_cannot_switch_is_refused_before_building(
    generations, monkeypatch
):
    monkeypatch.setattr(
        task_tool, "RUNNER_FACTORY", lambda env: pytest.fail("built anyway")
    )
    runtime = types.SimpleNamespace(active_env_bin=None, on_env_switch=None)
    result = EnvCreateTaskTool().execute(runtime, {"name": "x", "packages": ["numpy"]})
    assert "not available" in result["error"]


def test_it_is_a_registered_tool_that_asks_every_time():
    from openai4s.storage.permissions import installs_packages
    from openai4s.tools.registry import get_tool

    tool = get_tool("env_create_task")
    assert isinstance(tool, EnvCreateTaskTool)
    assert tool.requires_approval is True
    assert installs_packages("env_create_task", "task-x: numpy") is True


def test_a_standing_allow_rule_does_not_answer_for_it(tmp_path):
    from openai4s.config import Config
    from openai4s.store import get_store

    store = get_store(Config(data_dir=tmp_path).db_path)
    store.set_permission_rule(tool="*", pattern="*", decision="allow", scope="global")
    assert (
        store.resolve_permission(tool="env_create_task", pattern_input="task-x: numpy")
        == "ask"
    )


@pytest.mark.stubbed_backend
def test_an_unattended_run_is_refused_and_an_attended_one_sees_the_card(
    tmp_path, monkeypatch
):
    from openai4s.config import Config, LLMConfig
    from openai4s.host_dispatch import build_dispatcher
    from openai4s.permissions import broker

    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    dispatcher = build_dispatcher(cfg=cfg, workspace=tmp_path)
    dispatcher.on_step = lambda event: None
    gate = Mock(return_value={"allow": False, "message": "denied"})
    monkeypatch.setattr(broker(), "gate", gate)
    monkeypatch.setattr(
        task_tool, "RUNNER_FACTORY", lambda env: pytest.fail("built without approval")
    )
    spec = {"name": "survival", "packages": ["r-survival"], "reason": "Cox model"}

    monkeypatch.setattr(type(broker()), "human_reachable", lambda self, **kw: False)
    refused = dispatcher("env_create_task", [spec])
    assert refused["error"].endswith(task_tool.UNATTENDED_REFUSAL)
    gate.assert_not_called()

    monkeypatch.setattr(type(broker()), "human_reachable", lambda self, **kw: True)
    denied = dispatcher("env_create_task", [spec])
    assert "denied" in denied["error"]
    view = gate.call_args.kwargs["view"]
    assert view[1] == "Creating environment task-survival with r-survival"
    assert view[2]["packages"] == ["r-survival"]
    assert view[2]["target_env_name"] == "task-survival"
    assert view[2]["channel"] == "conda-forge"
    assert view[2]["affects_all_sessions"] is False
    assert view[2]["reason"] == "Cox model"
