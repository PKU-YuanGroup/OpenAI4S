"""G-14: a plain `openai4s serve` start is three lines.

The first line of every start was "13 optional scientific package(s) are not
installed in this Python: sympy, networkx, ..." -- a long note about the
install that read as a broken one. Now the banner is the address, the data
directory and how to sign in; `openai4s doctor` reports the optional
packages, and `serve --verbose` still prints them at startup.
"""

from __future__ import annotations

import importlib
import json

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.kernel import preinstall
from openai4s.server import local_auth

_MISSING = [("sympy", "sympy"), ("networkx", "networkx")]


def _cli():
    return importlib.import_module("openai4s.cli.main")


@pytest.fixture
def no_optional_packages(monkeypatch):
    monkeypatch.setattr(preinstall, "missing_core", lambda: list(_MISSING))
    monkeypatch.setattr(
        preinstall,
        "core_plan",
        lambda: {"missing": [p for p, _ in _MISSING], "satisfied": False},
    )


def _build_server_banner(tmp_path, capsys, monkeypatch) -> str:
    from openai4s.server import gateway

    monkeypatch.setattr(gateway, "_seed_demo_session", lambda *a, **k: None)
    capsys.readouterr()
    httpd = gateway.build_app_server(Config(data_dir=tmp_path, port=0))
    httpd.server_close()
    return capsys.readouterr().err


def test_a_plain_start_prints_no_package_note(
    tmp_path, capsys, monkeypatch, no_optional_packages
):
    monkeypatch.delenv(local_auth.STARTUP_VERBOSE_ENV, raising=False)
    err = _build_server_banner(tmp_path, capsys, monkeypatch)
    assert "optional scientific package" not in err
    assert "sympy" not in err
    # the one sign-in line is still there, as one line
    banner = local_auth.startup_auth_banner("127.0.0.1", 0, team_mode=False)
    assert banner in err.splitlines()


def test_serve_verbose_still_prints_the_package_note(
    tmp_path, capsys, monkeypatch, no_optional_packages
):
    monkeypatch.setenv(local_auth.STARTUP_VERBOSE_ENV, "1")
    err = _build_server_banner(tmp_path, capsys, monkeypatch)
    assert "2 optional scientific package(s) are not installed" in err
    assert "sympy, networkx" in err


def test_the_auth_banner_is_one_line():
    single = local_auth.startup_auth_banner("127.0.0.1", 8760, team_mode=False)
    team = local_auth.startup_auth_banner("127.0.0.1", 8760, team_mode=True)
    assert "\n" not in single and "\n" not in team
    assert "openai4s url" in single


def test_the_cli_banner_is_address_and_data_dir(tmp_path, monkeypatch, capsys):
    import openai4s.server as server_pkg

    cli = _cli()
    cfg = Config(
        data_dir=tmp_path,
        host="127.0.0.1",
        port=8813,
        llm=LLMConfig(provider="deepseek", api_key="k"),
    )
    cfg.ensure_dirs()
    monkeypatch.setattr(cli, "get_config", lambda initialize_dirs=True: cfg)
    monkeypatch.setattr(server_pkg, "build_server", lambda _cfg: object())
    monkeypatch.setattr(server_pkg, "run_server", lambda _httpd: None)
    monkeypatch.setenv("OPENAI4S_NO_OPEN", "1")

    rc = cli.cmd_serve(type("A", (), {"detached": False, "no_open": True})())

    out = capsys.readouterr().out.strip().splitlines()
    assert rc == 0
    assert len(out) == 2  # + the gateway's one sign-in line on stderr = three
    assert out[0].startswith("openai4s listening at http://127.0.0.1:8813/")
    assert "Ctrl-C" in out[0]
    assert out[1] == f"data dir: {tmp_path}"


def test_serve_verbose_sets_the_switch_the_gateway_reads(tmp_path, monkeypatch):
    import openai4s.server as server_pkg

    cli = _cli()
    cfg = Config(data_dir=tmp_path, host="127.0.0.1", port=8814)
    cfg.ensure_dirs()
    seen = {}
    monkeypatch.setattr(cli, "get_config", lambda initialize_dirs=True: cfg)
    monkeypatch.setattr(
        server_pkg,
        "build_server",
        lambda _cfg: seen.setdefault("verbose", local_auth.startup_verbose()),
    )
    monkeypatch.setattr(server_pkg, "run_server", lambda _httpd: None)
    monkeypatch.delenv(local_auth.STARTUP_VERBOSE_ENV, raising=False)
    monkeypatch.setenv("OPENAI4S_NO_OPEN", "1")

    args = cli.build_parser().parse_args(["serve", "--verbose", "--no-open"])
    assert cli.cmd_serve(args) == 0
    assert seen["verbose"] is True


def test_doctor_reports_the_optional_packages(
    monkeypatch, capsys, no_optional_packages
):
    cli = _cli()
    monkeypatch.setattr(
        "openai4s.doctor.report",
        lambda *_a, **_k: {"status": "ok", "checks": []},
    )

    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert "2 optional scientific package(s) are not installed" in out
    assert "sympy, networkx" in out
    assert out.rstrip().splitlines()[-1] == "All checks passed."

    assert cli.main(["doctor", "--json"]) == 0  # never changes the verdict
    payload = json.loads(capsys.readouterr().out)
    assert payload["optional_packages_missing"] == ["sympy", "networkx"]
