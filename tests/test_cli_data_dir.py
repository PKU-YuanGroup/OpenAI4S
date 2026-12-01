"""G-11: a global `--data-dir PATH`, before or after the command.

The only way to point the CLI at another data directory was the
`OPENAI4S_DATA_DIR` environment variable, which is easy to forget in one of
two terminals when two instances run side by side. The flag is applied before
any command reads its config, wins over the variable, and nothing touches the
real `~/.openai4s`.
"""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openai4s import config as config_module

_REPO = Path(__file__).resolve().parents[1]


def _cli():
    return importlib.import_module("openai4s.cli.main")


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    """A fake HOME, a data dir named by the variable, and one by the flag."""
    home = tmp_path / "home"
    home.mkdir()
    env_dir = tmp_path / "from-env"
    flag_dir = tmp_path / "from-flag"
    monkeypatch.setenv("HOME", str(home))
    # setenv records the original, so the CLI's own write is undone too.
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(env_dir))
    monkeypatch.setattr(config_module, "_CONFIG", None)
    return home, env_dir, flag_dir


def _status_json(capsys, argv) -> dict:
    assert _cli().main(argv) == 1  # not running
    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    "shape",
    ["before", "after", "equals-before", "equals-after"],
)
def test_the_flag_wins_over_the_environment_variable(dirs, capsys, shape):
    home, env_dir, flag_dir = dirs
    flag = {
        "before": ["--data-dir", str(flag_dir), "status", "--json"],
        "after": ["status", "--json", "--data-dir", str(flag_dir)],
        "equals-before": [f"--data-dir={flag_dir}", "status", "--json"],
        "equals-after": ["status", f"--data-dir={flag_dir}", "--json"],
    }[shape]

    payload = _status_json(capsys, flag)

    assert payload["running"] is False
    assert Path(payload["data_dir"]) == flag_dir
    assert os.environ["OPENAI4S_DATA_DIR"] == str(flag_dir)
    assert not env_dir.exists()
    assert not (home / ".openai4s").exists()


def test_a_command_that_writes_writes_into_the_flag_dir(dirs, capsys):
    home, env_dir, flag_dir = dirs

    assert _cli().main(["--data-dir", str(flag_dir), "user", "list", "--json"]) == 0
    capsys.readouterr()

    assert (flag_dir / "openai4s.db").is_file()
    assert not env_dir.exists()
    assert not (home / ".openai4s").exists()


def test_a_relative_path_is_made_absolute(dirs, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    payload = _status_json(capsys, ["--data-dir", "rel/data", "status", "--json"])
    assert Path(payload["data_dir"]) == tmp_path / "rel" / "data"
    assert Path(os.environ["OPENAI4S_DATA_DIR"]).is_absolute()


def test_a_config_resolved_earlier_is_not_reused(dirs, capsys):
    """An in-process caller that resolved the config before `main` ran (a
    test, the macOS app's launcher) must not keep the old directory."""
    _, env_dir, flag_dir = dirs
    config_module._CONFIG = config_module.get_config(initialize_dirs=False)
    assert Path(config_module._CONFIG.data_dir) == env_dir

    assert _cli().main(["--data-dir", str(flag_dir), "user", "list", "--json"]) == 0
    capsys.readouterr()
    assert (flag_dir / "openai4s.db").is_file()
    assert not (env_dir / "openai4s.db").exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["--data-dir", "{d}", "lab", "status", "--json"],
        ["lab", "status", "--data-dir", "{d}", "--json"],
        ["lab", "--data-dir={d}", "status", "--json"],
    ],
)
def test_lab_takes_the_flag_out_of_its_own_tail(dirs, monkeypatch, argv):
    _, _, flag_dir = dirs
    seen = {}

    def fake_lab_main(lab_args):
        seen["args"] = list(lab_args)
        seen["data_dir"] = os.environ["OPENAI4S_DATA_DIR"]
        return 0

    monkeypatch.setattr("openai4s.mhs_lab.cli.main", fake_lab_main)
    argv = [part.replace("{d}", str(flag_dir)) for part in argv]

    assert _cli().main(argv) == 0
    assert seen["args"] == ["status", "--json"]
    assert seen["data_dir"] == str(flag_dir)


def test_without_the_flag_the_variable_still_decides(dirs, capsys):
    _, env_dir, _ = dirs
    payload = _status_json(capsys, ["status", "--json"])
    assert Path(payload["data_dir"]) == env_dir


def test_every_subcommand_accepts_the_flag_after_it(dirs):
    import argparse

    parser = _cli().build_parser()
    (action,) = [
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    ]
    for name, sub in action.choices.items():
        if name == "lab":
            continue
        assert "--data-dir" in sub._option_string_actions, name


def test_a_fresh_process_never_touches_the_real_home(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    flag_dir = tmp_path / "flag"
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("OPENAI4S_")
    }
    env.update(
        HOME=str(home),
        OPENAI4S_DATA_DIR=str(tmp_path / "from-env"),
        OPENAI4S_SKIP_DOTENV="1",
        OPENAI4S_LANG="en",
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "openai4s",
            "--data-dir",
            str(flag_dir),
            "status",
            "--json",
        ],
        cwd=_REPO,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 1, proc.stderr
    assert Path(json.loads(proc.stdout)["data_dir"]) == flag_dir
    assert not (home / ".openai4s").exists()
    assert not (tmp_path / "from-env").exists()
