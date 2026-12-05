"""H-53: an opt-in deep-learning environment, added in one step.

The managed ``python`` environment has no torch, xgboost, lightgbm, pysam or
PyMuPDF, packages stay uninstallable from inside a session, and the only way
to get them was to rebuild an environment by hand in a terminal. A
``deep-learning`` spec now exists that ``openai4s setup --profile
deep-learning`` and the browser's build job add when asked -- and that
nothing builds unless asked.

No build runs here: setup is a dry run over a fake conda, and the browser
job runs through an injected ``popen`` that writes a fake prefix.
"""

from __future__ import annotations

import importlib
import os
import subprocess
from pathlib import Path

import pytest

from openai4s.kernel import conda_argv
from openai4s.kernel import env_provision as ep
from openai4s.kernel.readiness import manifest_direct_dependencies

ROOT = Path(__file__).resolve().parents[1]
SPEC = ROOT / "envs" / "deep-learning.yml"


def _cli():
    return importlib.import_module("openai4s.cli.main")


def test_the_spec_carries_cpu_torch_and_the_named_packages():
    text = SPEC.read_text(encoding="utf-8")
    assert "name: deep-learning\n" in text
    deps = set(manifest_direct_dependencies("deep-learning", specs_dir=ROOT / "envs"))
    for package in ("pytorch", "xgboost", "lightgbm", "pysam", "pymupdf"):
        assert package in deps, package
    # CPU only: a CUDA build of PyTorch is gigabytes more and needs a GPU.
    assert "  - pytorch=*=cpu*\n" in text
    channels = conda_argv.spec_channels(SPEC)
    assert channels and "conda-forge" in channels and "defaults" not in channels
    assert "  - nodefaults\n" in text


def test_nothing_builds_it_unless_it_is_named():
    cli = _cli()
    assert "deep-learning" not in cli._DEFAULT_ENVS
    assert "deep-learning" not in cli._ENV_PROFILES["standard"]
    assert "deep-learning" not in cli._ENV_PROFILES["full"]
    assert cli._ENV_PROFILES["deep-learning"] == ["deep-learning"]
    assert "deep-learning" not in ep.STANDARD_ENVIRONMENTS


@pytest.fixture
def fake_conda(monkeypatch):
    cli = _cli()
    built: list[list[str]] = []

    def runner(argv, cwd):  # pragma: no cover - a dry run never builds
        built.append([str(part) for part in argv])
        raise AssertionError("a dry run ran the package manager")

    def no_run(cmd, *args, **kwargs):  # pragma: no cover
        raise AssertionError(f"setup ran a command: {cmd}")

    monkeypatch.setattr(cli, "_find_conda_tool", lambda: "micromamba")
    monkeypatch.setattr("openai4s.kernel.env_generations._default_runner", runner)
    monkeypatch.setattr(cli.subprocess, "run", no_run)
    return cli, built


def test_setup_adds_it_in_one_step_as_a_dry_run(fake_conda, capsys):
    cli, built = fake_conda
    assert cli.main(["setup", "--profile", "deep-learning", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "[deep-learning] would create" in out
    assert "[python]" not in out and "[r]" not in out
    assert built == []


def test_setup_only_and_env_plan_know_the_name(fake_conda, capsys):
    cli, built = fake_conda
    assert cli.main(["setup", "--only", "deep-learning", "--dry-run"]) == 0
    assert "[deep-learning] would create" in capsys.readouterr().out
    assert cli.main(["env", "plan", "nosuch"]) == 1
    assert "deep-learning" in capsys.readouterr().err
    assert built == []


class _FakeProc:
    def __init__(self, returncode: int) -> None:
        self.returncode = returncode
        self.pid = os.getpid() + 100000

    def wait(self, timeout=None):
        return self.returncode

    def poll(self):
        return self.returncode


def _provisioner(tmp_path: Path, calls: list) -> ep.Provisioner:
    specs = tmp_path / "specs"
    specs.mkdir()
    for name in ("python", "r", "deep-learning"):
        (specs / f"{name}.yml").write_text(
            f"name: {name}\nchannels:\n  - conda-forge\n  - nodefaults\n"
            "dependencies:\n  - numpy\n",
            encoding="utf-8",
        )

    def popen(argv, *, cwd, stdout, stderr, stdin, env, start_new_session):
        assert stderr is subprocess.STDOUT
        prefix = Path(argv[argv.index("--prefix") + 1])
        calls.append(prefix.parents[2].name)
        (prefix / "bin").mkdir(parents=True)
        (prefix / "bin" / "python").write_text("")
        return _FakeProc(0)

    return ep.Provisioner(
        tmp_path / "data",
        resolve_tool=lambda _p: ("/opt/fake/bin/micromamba", "path"),
        verify=lambda prefix, name: (str(prefix / "bin" / "python"), []),
        specs=specs,
        base_env={"PATH": "/usr/bin", "HOME": "/home/someone"},
        popen=popen,
    )


def test_the_browser_job_builds_it_when_named_and_only_then(tmp_path):
    calls: list = []
    provisioner = _provisioner(tmp_path, calls)
    started = provisioner.start(["deep-learning"])
    assert started["environments"] == ["deep-learning"]
    assert provisioner.wait(10)
    status = provisioner.status()
    assert status["state"] == ep.SUCCEEDED, status
    assert status["results"]["deep-learning"]["state"] == ep.READY
    assert calls == ["deep-learning"]

    # A request that names nothing still builds the standard pair alone.
    calls.clear()
    assert provisioner.start()["environments"] == ["python", "r"]
    assert provisioner.wait(10)
    assert calls == ["python", "r"]

    with pytest.raises(ep.ProvisionRefused):
        provisioner.start(["struct"])
