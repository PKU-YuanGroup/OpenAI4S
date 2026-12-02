"""H-52: a managed environment's language comes from its name and manifest.

The managed ``r`` environment holds both ``bin/Rscript`` and ``bin/python``.
Discovery classified any environment with a ``python`` as Python, so the
first-run card said "Built: python + r … ready" and, under it, that all
twelve R packages were missing; readiness had filed the environment under
"runtime mismatch" and recast that as every package missing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openai4s.kernel import environments as environments_mod
from openai4s.kernel.readiness import (
    READY,
    RUNTIME_MISMATCH,
    load_standard_profile_requirements,
    readiness_failure_message,
    standard_profile_readiness,
)


def _write_inventory(root: Path, packages) -> None:
    metadata = root / "conda-meta"
    metadata.mkdir(parents=True, exist_ok=True)
    for index, package in enumerate(packages):
        (metadata / f"{index:02d}-{package}.json").write_text(
            json.dumps({"name": package}), encoding="utf-8"
        )


def _stub_bin(prefix: Path, *names: str) -> None:
    (prefix / "bin").mkdir(parents=True, exist_ok=True)
    for name in names:
        (prefix / "bin" / name).write_text("#!/bin/sh\n", encoding="utf-8")


def _managed_generation(root: Path, name: str, binaries, packages) -> Path:
    generation = root / name / "generations" / "env-ready"
    prefix = generation / "prefix"
    _stub_bin(prefix, *binaries)
    _write_inventory(prefix, packages)
    (generation / "manifest.json").write_text(
        json.dumps(
            {
                "generation_id": "env-ready",
                "environment": name,
                "state": "ready",
                "spec_sha256": "0" * 64,
                "prefix": str(prefix),
                "created_at": 1,
                "interpreter": str(prefix / "bin" / binaries[0]),
            }
        ),
        encoding="utf-8",
    )
    (root / name / "current").write_text("env-ready\n", encoding="utf-8")
    return prefix


@pytest.fixture
def managed_root(tmp_path, monkeypatch):
    root = tmp_path / "environments"
    monkeypatch.setenv("OPENAI4S_ENV_GENERATIONS_ROOT", str(root))
    return root


def test_managed_r_generation_with_a_python_in_bin_is_an_r_environment(managed_root):
    requirements = load_standard_profile_requirements()
    _managed_generation(managed_root, "python", ("python",), requirements["python"])
    prefix = _managed_generation(
        managed_root, "r", ("Rscript", "python"), requirements["r"]
    )

    found = {env.name: env for env in environments_mod._generation_environments()}

    r = found["r"]
    assert r.language == "r"
    assert r.rscript == str(prefix / "bin" / "Rscript")
    # Its python is a toolchain dependency, not a kernel interpreter: a
    # Python kernel switched "into r" would have run there.
    assert r.python is None and r.interpreter is None
    assert found["python"].language == "python"

    result = standard_profile_readiness(
        enabled=True, discover=environments_mod._generation_environments
    )
    assert result["state"] == READY
    assert result["missing_packages"] == {}


def test_scanned_product_r_env_is_r_but_a_users_own_env_is_still_probed(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("OPENAI4S_ENV_GENERATIONS_ROOT", str(tmp_path / "none"))
    conda = tmp_path / "conda" / "envs"
    _stub_bin(conda / "r", "Rscript", "python")
    _stub_bin(conda / "lab", "Rscript", "python")
    monkeypatch.setattr(environments_mod, "_env_roots", lambda: [conda])
    monkeypatch.setattr(environments_mod, "_CACHE", None)

    found = {env.name: env for env in environments_mod.discover_environments(True)}

    assert found["r"].language == "r"
    assert found["r"].python is None
    # Not a product name: the binary probe still decides, as before.
    assert found["lab"].language == "python"
    assert found["lab"].python is not None


def test_managed_language_reads_the_shipped_manifests():
    assert environments_mod.managed_language("r") == "r"
    for name in ("python", "phylo", "struct"):
        assert environments_mod.managed_language(name) == "python"
    assert environments_mod.managed_language("lab") is None
    assert environments_mod.managed_language(None) is None


def test_runtime_mismatch_is_its_own_state_and_lists_no_packages(managed_root):
    requirements = load_standard_profile_requirements()
    _managed_generation(managed_root, "python", ("python",), requirements["python"])
    # An `r` with no Rscript at all: a real mismatch.
    _managed_generation(managed_root, "r", ("python",), requirements["r"])

    result = standard_profile_readiness(
        enabled=True, discover=environments_mod._generation_environments
    )

    assert result["state"] == RUNTIME_MISMATCH
    assert result["reason"] == "runtime_mismatch"
    assert result["ready"] is False
    # Nothing was read from it, so nothing is claimed missing or installed,
    # and no rebuild command is offered.
    assert result["missing_packages"] == {}
    assert result["missing_environments"] == []
    assert result["remediation"] is None
    row = {item["name"]: item for item in result["environments"]}["r"]
    assert row["state"] == RUNTIME_MISMATCH
    assert row["issue"] == "runtime_mismatch"
    assert row["missing_packages"] == []
    assert row["installed_required_package_count"] is None

    message = readiness_failure_message(result)
    assert "no Rscript interpreter" in message
    assert "r-base" not in message
    assert "env apply" not in message
