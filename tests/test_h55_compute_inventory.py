"""H-55: the Compute tab's package list describes the session's environment.

`GET /environments/status` reported the daemon's own virtualenv (Python
3.13, biopython / plotly / scanpy "not installed") as the environment
sessions run in, while every session ran in the managed ``python``
environment (Python 3.11) that has them.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.kernel import environments as environments_mod
from openai4s.kernel import preinstall
from openai4s.kernel.environments import Environment
from openai4s.server import gateway as gateway_mod


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, *args, **kwargs):
        return None


def _managed_python(tmp_path: Path, packages) -> Environment:
    prefix = tmp_path / "environments" / "python" / "prefix"
    (prefix / "bin").mkdir(parents=True)
    (prefix / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    meta = prefix / "conda-meta"
    meta.mkdir()
    for index, name in enumerate(packages):
        (meta / f"{index:02d}-{name}.json").write_text(
            json.dumps({"name": name}), encoding="utf-8"
        )
    environment = Environment(
        name="python",
        language="python",
        root=prefix,
        python=str(prefix / "bin" / "python"),
        rscript=None,
    )
    # Never start the stub interpreter: its version is what discovery caches.
    environment._pyversion = "3.11.18"
    return environment


@pytest.fixture
def managed(tmp_path, monkeypatch):
    environment = _managed_python(
        tmp_path, ("python", "numpy", "biopython", "plotly", "scanpy")
    )
    monkeypatch.setattr(
        environments_mod, "default_kernel_environment", lambda: environment
    )
    # The daemon's own interpreter has none of them.
    monkeypatch.setattr(preinstall, "_importable", lambda name: False)
    return environment


def test_the_report_is_read_from_the_default_kernel_environment(managed):
    report = preinstall.default_environment_report()

    assert report["environment"] == "python"
    assert report["python_version"] == "3.11.18"
    assert report["source"] == "metadata"
    installed = {row["name"] for row in report["packages"] if row["installed"]}
    assert {"numpy", "biopython", "plotly", "scanpy"} <= installed
    assert "torch" not in installed
    # Read from metadata, not by running it: no version is claimed.
    assert all(row["version"] is None for row in report["packages"])


def test_an_unreadable_environment_is_reported_not_replaced(managed, monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("unreadable")

    monkeypatch.setattr("openai4s.pkgscan.collect_packages", broken)

    report = preinstall.default_environment_report()

    assert report["environment"] == "python"
    assert report["source"] == "unavailable"
    assert report["packages"] == []


def test_base_is_read_in_process_with_versions(monkeypatch):
    monkeypatch.setattr(environments_mod, "default_kernel_environment", lambda: None)
    monkeypatch.setattr(preinstall, "installed_report", lambda: [{"installed": 1}])

    report = preinstall.default_environment_report()

    assert report["environment"] == "base"
    assert report["source"] == "process"
    assert report["packages"] == [{"installed": 1}]


@pytest.mark.stubbed_backend
def test_environment_status_attributes_the_list_to_the_session_environment(
    managed, tmp_path
):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    try:
        row = handler._environments_status()["environments"][0]
    finally:
        runner.close()

    assert row["environment"] == "python"
    assert row["python_version"] == "3.11.18"
    assert row["source"] == "metadata"
    names = {item["name"] for item in row["packages"] if item["installed"]}
    assert "scanpy" in names
    assert row["package_count"] == len(names)
