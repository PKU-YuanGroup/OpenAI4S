"""G-19: `openai4s setup` builds managed generations in the data dir by default.

`setup --dry-run` showed it would create global conda envs named python, r,
phylo and struct in the user's own conda -- names that easily collide with
environments the user already has. Applied managed generations are what
discovery resolves first (they win a name collision), so `setup` now runs
the same transaction as `openai4s env apply` for its profile, under
`<data_dir>/environments`, and the old in-place behaviour is `--in-place`.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

from openai4s.config import get_config
from openai4s.kernel import env_generations as eg


def _cli():
    return importlib.import_module("openai4s.cli.main")


class _Completed:
    def __init__(self, code=0):
        self.returncode = code
        self.stderr = b""
        self.stdout = b""


@pytest.fixture
def managed(monkeypatch):
    """A fake conda that builds a prefix with bin/python, recorded."""
    cli = _cli()
    built: list[list[str]] = []

    def runner(argv, cwd):
        built.append([str(part) for part in argv])
        prefix = Path(argv[argv.index("--prefix") + 1])
        (prefix / "bin").mkdir(parents=True, exist_ok=True)
        (prefix / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
        return _Completed()

    def in_place_run(cmd, *args, **kwargs):  # never reached in managed mode
        raise AssertionError(f"setup ran an in-place command: {cmd}")

    monkeypatch.setattr(cli, "_find_conda_tool", lambda: "micromamba")
    monkeypatch.setattr("openai4s.kernel.env_generations._default_runner", runner)
    monkeypatch.setattr(
        cli,
        "_env_verify",
        lambda prefix, *, name=None: (str(prefix / "bin" / "python"), []),
    )
    monkeypatch.setattr(cli.subprocess, "run", in_place_run)
    return cli, built


def test_setup_builds_managed_generations_in_the_data_dir(managed, capsys):
    cli, built = managed
    data = Path(get_config().data_dir)

    assert cli.main(["setup", "--profile", "standard"]) == 0
    out = capsys.readouterr().out

    store = eg.EnvironmentStore(data / "environments")
    assert store.current_id("python") and store.current_id("r")
    assert store.current_id("phylo") is None
    for argv in built:
        prefix = Path(argv[argv.index("--prefix") + 1])
        assert data / "environments" in prefix.parents
        # never a named env in the conda tool's own envs directory
        assert "-n" not in argv and "--name" not in argv
    assert "build managed environments under" in out
    assert "`openai4s setup --in-place`" in out


def test_the_managed_generation_wins_over_a_same_named_conda_env(
    managed, tmp_path, monkeypatch, capsys
):
    """Why the default could change: discovery resolves an applied generation
    first, so a user's own conda env named `python` no longer decides."""
    from openai4s.kernel import environments

    cli, _built = managed
    theirs = tmp_path / "their-conda" / "envs" / "python"
    (theirs / "bin").mkdir(parents=True)
    (theirs / "bin" / "python").write_text("#!/bin/sh\n", encoding="utf-8")
    monkeypatch.setenv("OPENAI4S_ENV_ROOTS", str(theirs.parent))
    assert cli.main(["setup", "--only", "python"]) == 0
    capsys.readouterr()

    found = {e.name: e for e in environments.discover_environments(force=True)}
    resolved = found["python"]
    assert resolved.generation_id is not None
    assert Path(get_config().data_dir) / "environments" in Path(resolved.root).parents


def test_dry_run_changes_nothing(managed, capsys):
    cli, built = managed
    assert cli.main(["setup", "--profile", "standard", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "[python] would create" in out and "[r] would create" in out
    assert built == []
    assert not (
        Path(get_config().data_dir) / "environments" / "python" / "current"
    ).exists()


def test_update_builds_a_fresh_generation_even_when_the_spec_is_unchanged(
    managed, capsys
):
    cli, _built = managed
    assert cli.main(["setup", "--only", "python"]) == 0
    store = eg.EnvironmentStore(Path(get_config().data_dir) / "environments")
    first = store.current_id("python")
    assert cli.main(["setup", "--only", "python"]) == 0  # unchanged: no-op
    assert store.current_id("python") == first
    assert cli.main(["setup", "--only", "python", "--update"]) == 0
    assert store.current_id("python") != first
    assert len(store.list("python")) == 2  # the previous one stays for rollback
    capsys.readouterr()


def test_in_place_keeps_the_old_behaviour(tmp_path, monkeypatch, capsys):
    cli = _cli()
    (tmp_path / "python.yml").write_text("name: python\n", encoding="utf-8")
    ran: list[list[str]] = []
    monkeypatch.setattr(cli, "_find_conda_tool", lambda: "micromamba")
    monkeypatch.setattr(cli, "_envs_dir", lambda: tmp_path)
    monkeypatch.setattr(cli, "_existing_envs", lambda: {})
    monkeypatch.setattr(
        cli.subprocess,
        "run",
        lambda cmd, *a, **k: ran.append(cmd) or type("R", (), {"returncode": 0})(),
    )
    assert cli.main(["setup", "--in-place", "--only", "python"]) == 0
    assert ran and ran[0][:3] == ["micromamba", "env", "create"]
    assert "--prefix" not in ran[0]
    capsys.readouterr()


def test_managed_setup_speaks_chinese(managed, monkeypatch, capsys):
    cli, _built = managed
    monkeypatch.setenv("OPENAI4S_LANG", "zh")
    assert cli.main(["setup", "--only", "python", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "下构建托管环境" in out and "`openai4s setup --in-place`" in out


def test_help_says_where_setup_builds(capsys):
    with pytest.raises(SystemExit):
        _cli().build_parser().parse_args(["setup", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "<data dir>/environments" in text and "--in-place" in text
