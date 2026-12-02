"""G-12: `openai4s service` keeps the daemon running under the OS supervisor.

Nothing restarted a crashed daemon or started one after a reboot. `service
install|uninstall|status|print` writes a user-level launchd agent (macOS) or
systemd user unit (Linux) that restarts on a crash with a throttle and logs
to `<data_dir>/logs/`. These tests check the generated text and the argv on
both platforms, whichever one runs them, and never load a unit.
"""

from __future__ import annotations

import importlib
import io
import plistlib
import shlex
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.cli import service


def _cfg(tmp_path, name="data dir & more"):
    return SimpleNamespace(data_dir=tmp_path / name, host="127.0.0.1", port=8811)


class _Recorder:
    def __init__(self, code=0):
        self.calls: list[list[str]] = []
        self.code = code

    def __call__(self, argv):
        self.calls.append(list(argv))
        return subprocess.CompletedProcess(argv, self.code, "", "")


def test_one_unit_per_data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert service.unit_name(tmp_path / ".openai4s") == "openai4s"
    other = service.unit_name(tmp_path / "second")
    assert other.startswith("openai4s-") and len(other) == len("openai4s-") + 8
    assert service.unit_name(tmp_path / "second") == other
    assert service.unit_name(tmp_path / "third") != other


def test_the_command_serves_this_data_dir_port_and_host(tmp_path):
    spec = service.spec_for(_cfg(tmp_path), python="/opt/py/bin/python3")
    assert spec.command == (
        "/opt/py/bin/python3",
        "-m",
        "openai4s",
        "serve",
        "--no-browser",
        "--host",
        "127.0.0.1",
        "--port",
        "8811",
        "--data-dir",
        str(tmp_path / "data dir & more"),
    )
    assert spec.log_path == tmp_path / "data dir & more" / "logs" / "service.out"


def test_the_launchd_agent_restarts_after_a_crash_only(tmp_path):
    spec = service.spec_for(_cfg(tmp_path), python="/opt/py/bin/python3")
    agent = plistlib.loads(service.launchd_plist(spec).encode("utf-8"))
    assert agent["Label"] == spec.label and agent["Label"].startswith(
        "org.openai4s.daemon"
    )
    assert agent["ProgramArguments"] == list(spec.command)  # escaped `&` survives
    assert agent["RunAtLoad"] is True
    # restart on a crash, not after `openai4s stop` (a clean exit)
    assert agent["KeepAlive"] == {"SuccessfulExit": False}
    assert agent["ThrottleInterval"] == service.THROTTLE_S
    assert agent["StandardOutPath"] == agent["StandardErrorPath"] == str(spec.log_path)
    assert agent["EnvironmentVariables"] == {"OPENAI4S_NO_OPEN": "1"}


def test_the_systemd_unit_restarts_on_failure_and_gives_up_on_a_loop(tmp_path):
    spec = service.spec_for(
        _cfg(tmp_path, name="50% data"), python="/opt/my py/bin/python3"
    )
    unit = service.systemd_unit(spec)
    lines = dict(line.split("=", 1) for line in unit.splitlines() if "=" in line)
    assert lines["Restart"] == "on-failure"
    assert lines["RestartSec"] == str(service.RESTART_DELAY_S)
    assert lines["StartLimitBurst"] == str(service.START_LIMIT_BURST)
    assert lines["StartLimitIntervalSec"] == "3600"
    assert lines["WantedBy"] == "default.target"
    assert lines["StandardOutput"] == f"append:{tmp_path}/50%% data/logs/service.out"
    # ExecStart words survive spaces, and `%` is not taken as a specifier
    words = shlex.split(lines["ExecStart"].replace("%%", "%"))
    assert words == list(spec.command)
    assert '"/opt/my py/bin/python3"' in lines["ExecStart"]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_install_writes_the_unit_and_loads_it(tmp_path, platform):
    runner = _Recorder()
    out = io.StringIO()
    home = tmp_path / "home"
    code = service.run(
        "install",
        _cfg(tmp_path),
        platform=platform,
        home=home,
        uid=501,
        runner=runner,
        out=out,
        err=io.StringIO(),
    )
    assert code == 0
    spec = service.spec_for(_cfg(tmp_path))
    if platform == "darwin":
        path = home / "Library" / "LaunchAgents" / f"{spec.label}.plist"
        assert runner.calls == [["launchctl", "bootstrap", "gui/501", str(path)]]
    else:
        path = home / ".config" / "systemd" / "user" / f"{spec.name}.service"
        assert runner.calls == [
            ["systemctl", "--user", "daemon-reload"],
            ["systemctl", "--user", "enable", "--now", f"{spec.name}.service"],
        ]
    assert path.is_file() and "openai4s" in path.read_text()
    assert spec.log_path.parent.is_dir()
    assert "restarts after a crash" in out.getvalue()


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_uninstall_unloads_then_removes(tmp_path, platform):
    home = tmp_path / "home"
    kwargs = dict(
        platform=platform, home=home, uid=501, out=io.StringIO(), err=io.StringIO()
    )
    service.run("install", _cfg(tmp_path), runner=_Recorder(), **kwargs)
    runner = _Recorder()
    assert service.run("uninstall", _cfg(tmp_path), runner=runner, **kwargs) == 0
    found = service.plan(
        service.spec_for(_cfg(tmp_path)), platform=platform, home=home, uid=501
    )
    assert not found.path.exists()
    assert runner.calls == found.commands["uninstall"]


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_print_and_dry_run_touch_nothing(tmp_path, platform):
    home = tmp_path / "home"
    runner = _Recorder()
    out = io.StringIO()
    for action, dry in (("print", False), ("install", True)):
        assert (
            service.run(
                action,
                _cfg(tmp_path),
                platform=platform,
                home=home,
                uid=501,
                runner=runner,
                dry_run=dry,
                out=out,
                err=io.StringIO(),
            )
            == 0
        )
    assert runner.calls == [] and not home.exists()
    assert "ExecStart=" in out.getvalue() or "<plist" in out.getvalue()


def test_status_of_a_missing_unit_asks_no_supervisor(tmp_path):
    runner = _Recorder()
    out = io.StringIO()
    code = service.run(
        "status",
        _cfg(tmp_path),
        platform="linux",
        home=tmp_path,
        runner=runner,
        out=out,
    )
    assert code == 1 and runner.calls == [] and "not installed" in out.getvalue()


def test_install_refuses_while_a_daemon_already_runs(tmp_path):
    runner = _Recorder()
    err = io.StringIO()
    code = service.run(
        "install",
        _cfg(tmp_path),
        platform="linux",
        home=tmp_path / "home",
        runner=runner,
        daemon_running=True,
        out=io.StringIO(),
        err=err,
    )
    assert code == 1 and runner.calls == []
    assert "openai4s stop" in err.getvalue()


def test_a_failed_load_is_reported(tmp_path):
    err = io.StringIO()
    code = service.run(
        "install",
        _cfg(tmp_path),
        platform="darwin",
        home=tmp_path / "home",
        uid=501,
        runner=_Recorder(code=5),
        out=io.StringIO(),
        err=err,
    )
    assert code == 5 and "exited 5" in err.getvalue()


def test_other_platforms_are_told_what_to_use(tmp_path):
    err = io.StringIO()
    assert service.run("install", _cfg(tmp_path), platform="win32", err=err) == 2
    assert "WSL2" in err.getvalue()


def test_the_cli_command_prints_without_loading(tmp_path, monkeypatch, capsys):
    cli = importlib.import_module("openai4s.cli.main")

    def refuse(_argv):
        raise AssertionError("`service print` must not call the supervisor")

    monkeypatch.setattr(service, "_default_runner", refuse)
    assert cli.main(["service", "print"]) == (0 if service.flavor() else 2)
    assert "service" in dict(cli._COMMAND_GROUPS)["maintenance"]
