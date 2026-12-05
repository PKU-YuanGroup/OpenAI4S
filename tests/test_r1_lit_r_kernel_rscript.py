"""R1-LIT-11: ``Rscript`` in an R cell's subprocess is the R the cell runs in.

``r_kernel.resolve_r_interpreter`` runs an R worker with no selected
environment on the managed ``r`` environment's Rscript, but the worker was
spawned with no environment root and no interpreter, so H-54's PATH helper
never ran for it: the worker's ``PATH`` was the host's, and
``system("Rscript ...")`` (or ``callr``, ``R CMD``) from an R cell ran the
host's R -- another version, other packages -- while the cell itself ran the
managed one. Python cells already resolved the managed Rscript (H-54).
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from openai4s.kernel import environments as environments_mod
from openai4s.kernel.environment import build_kernel_environment
from openai4s.kernel.environments import Environment
from openai4s.kernel.r_kernel import resolve_r_interpreter


def _executable(path: Path, body: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def layout(tmp_path, monkeypatch):
    system = tmp_path / "system-bin"
    _executable(system / "Rscript", "#!/bin/sh\necho system\n")
    managed = tmp_path / "environments" / "r" / "prefix"
    rscript = _executable(managed / "bin" / "Rscript", "#!/bin/sh\necho managed\n")
    r = Environment(
        name="r", language="r", root=managed, python=None, rscript=str(rscript)
    )
    monkeypatch.setattr(
        environments_mod, "discover_environments", lambda force=False: [r]
    )
    monkeypatch.setenv("PATH", str(system) + os.pathsep + "/usr/bin:/bin")
    return {"system": system / "Rscript", "managed": rscript, "r": r}


def test_an_r_cell_subprocess_runs_the_r_the_kernel_runs(layout, tmp_path):
    kernel_r = resolve_r_interpreter(None)
    assert kernel_r == str(layout["managed"])

    env = build_kernel_environment(cwd=str(tmp_path), mode="r")

    assert shutil.which("Rscript", path=env["PATH"]) == kernel_r
    # The host PATH follows, once.
    parts = env["PATH"].split(os.pathsep)
    assert parts[0] == str(layout["managed"].parent)
    assert parts.count(str(layout["managed"].parent)) == 1
    assert str(layout["system"].parent) in parts


def test_a_selected_r_environment_still_comes_first(layout, tmp_path):
    other = tmp_path / "environments" / "r-other" / "prefix"
    own = _executable(other / "bin" / "Rscript", "#!/bin/sh\necho selected\n")

    env = build_kernel_environment(
        cwd=str(tmp_path), mode="r", env_root=str(other), env_name="r-other"
    )

    assert shutil.which("Rscript", path=env["PATH"]) == str(own)


def test_without_a_managed_r_the_host_path_decides(layout, tmp_path, monkeypatch):
    monkeypatch.setattr(
        environments_mod, "discover_environments", lambda force=False: []
    )

    env = build_kernel_environment(cwd=str(tmp_path), mode="r")

    assert env["PATH"] == str(layout["system"].parent) + os.pathsep + "/usr/bin:/bin"
    assert shutil.which("Rscript", path=env["PATH"]) == str(layout["system"])
