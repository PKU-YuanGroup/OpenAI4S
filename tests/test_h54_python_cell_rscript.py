"""H-54: ``Rscript`` in a Python cell is the managed R, not the host's.

``which Rscript`` inside a Python kernel answered ``/opt/homebrew/bin/Rscript``:
the managed ``python`` environment has no R, so the host ``PATH`` decided,
and a model calling ``subprocess.run(["Rscript", ...])`` ran another R, with
another version and other packages, than the one R cells use.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from openai4s.kernel import environments as environments_mod
from openai4s.kernel.environment import build_kernel_environment
from openai4s.kernel.environments import Environment


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def layout(tmp_path, monkeypatch):
    system = tmp_path / "system-bin"
    _executable(system / "Rscript", "#!/bin/sh\necho system\n")
    managed_r = tmp_path / "environments" / "r" / "prefix"
    rscript = _executable(managed_r / "bin" / "Rscript", "#!/bin/sh\necho managed\n")
    # The managed r environment carries a python of its own (H-52).
    _executable(managed_r / "bin" / "python", "#!/bin/sh\necho r-env-python\n")
    python_env = tmp_path / "environments" / "python" / "prefix"
    _executable(python_env / "bin" / "python", "#!/bin/sh\necho python-env\n")
    r = Environment(
        name="r", language="r", root=managed_r, python=None, rscript=str(rscript)
    )
    monkeypatch.setattr(
        environments_mod, "discover_environments", lambda force=False: [r]
    )
    monkeypatch.setenv("PATH", str(system) + os.pathsep + "/usr/bin:/bin")
    return {
        "system": system,
        "managed_r_bin": managed_r / "bin",
        "python_env": python_env,
    }


def test_a_python_kernel_in_a_managed_env_resolves_the_managed_rscript(
    layout, tmp_path
):
    env = build_kernel_environment(
        cwd=str(tmp_path),
        env_root=str(layout["python_env"]),
        env_name="python",
        interpreter=str(layout["python_env"] / "bin" / "python"),
    )

    parts = env["PATH"].split(os.pathsep)
    assert parts[:2] == [
        str(layout["python_env"] / "bin"),
        str(layout["managed_r_bin"]),
    ]
    assert shutil.which("Rscript", path=env["PATH"]) == str(
        layout["managed_r_bin"] / "Rscript"
    )
    # The kernel's own environment still wins for every other name.
    assert shutil.which("python", path=env["PATH"]) == str(
        layout["python_env"] / "bin" / "python"
    )


def test_the_base_kernel_also_resolves_the_managed_rscript(layout, tmp_path):
    venv = tmp_path / "venv" / "bin"
    _executable(venv / "python", "#!/bin/sh\necho venv\n")

    env = build_kernel_environment(cwd=str(tmp_path), interpreter=str(venv / "python"))

    assert shutil.which("Rscript", path=env["PATH"]) == str(
        layout["managed_r_bin"] / "Rscript"
    )
    assert shutil.which("python", path=env["PATH"]) == str(venv / "python")


def test_nothing_changes_without_a_kernel_directory_or_a_managed_r(
    layout, tmp_path, monkeypatch
):
    # No leading kernel directory (a daemon job, an R worker on the host R):
    # the r environment's python must not take over `python`.
    bare = build_kernel_environment(cwd=str(tmp_path))
    assert str(layout["managed_r_bin"]) not in bare["PATH"].split(os.pathsep)

    # The R worker of the managed environment itself: no duplicate entry.
    r_worker = build_kernel_environment(
        cwd=str(tmp_path), env_root=str(layout["managed_r_bin"].parent)
    )
    assert r_worker["PATH"].split(os.pathsep).count(str(layout["managed_r_bin"])) == 1

    # No managed r: the host PATH decides, as before.
    monkeypatch.setattr(
        environments_mod, "discover_environments", lambda force=False: []
    )
    env = build_kernel_environment(
        cwd=str(tmp_path),
        env_root=str(layout["python_env"]),
        interpreter=str(layout["python_env"] / "bin" / "python"),
    )
    assert shutil.which("Rscript", path=env["PATH"]) == str(
        layout["system"] / "Rscript"
    )
