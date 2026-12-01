"""G-9: `openai4s url` says how long the link works and how to use it remotely.

It printed one URL and nothing else: no word that the link carries a
credential, how long it lasts, or which port a person on another computer has
to forward. The hints go to stderr so `$(openai4s url)` stays one URL.
"""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

from openai4s.server import local_auth


def _cli():
    return importlib.import_module("openai4s.cli.main")


def _live_daemon(tmp_path, monkeypatch, *, port=9876, team_mode=None):
    module = _cli()
    config = SimpleNamespace(
        host="127.0.0.1",
        port=8760,
        data_dir=tmp_path,
        pidfile=tmp_path / "openai4s.pid",
        statefile=tmp_path / "daemon.json",
        team_mode=False,
    )
    config.pidfile.write_text("4321", encoding="utf-8")
    state = {
        "pid": 4321,
        "pid_start": "daemon-start",
        "host": "127.0.0.1",
        "port": port,
    }
    if team_mode is not None:
        state["team_mode"] = team_mode
    config.statefile.write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(module, "get_config", lambda **_: config)
    monkeypatch.setattr(module, "_daemon_alive", lambda _cfg, _pid: True)
    monkeypatch.setattr(module, "_process_start_token", lambda _pid: "daemon-start")
    # No daemon really answers here: never dial out for a single-use code
    # (tests/test_signin_codes.py covers that form).
    monkeypatch.setattr(module, "_signin_link", lambda *_a, **_k: None)
    return module, config


def test_stdout_is_one_url_and_stderr_says_validity_and_remote_use(
    tmp_path, monkeypatch, capsys
):
    module, _ = _live_daemon(tmp_path, monkeypatch)
    local_auth.load_or_mint(tmp_path)

    assert module.main(["url", "--token"]) == 0
    out = capsys.readouterr()

    assert len(out.out.splitlines()) == 1
    assert out.out.startswith("http://127.0.0.1:9876/")
    err = " ".join(out.err.split())
    assert "valid:" in err
    assert "do not share it" in err
    # the remote recipe names the live daemon's port, not this shell's default
    assert "remote:" in err
    assert "ssh -L 9876:127.0.0.1:9876 <this machine>" in err
    assert "8760" not in err
    assert "warning:" not in err


def test_team_mode_says_the_link_grants_nothing(tmp_path, monkeypatch, capsys):
    module, _ = _live_daemon(tmp_path, monkeypatch, team_mode=True)

    assert module.main(["url"]) == 0
    out = capsys.readouterr()

    assert out.out.strip() == "http://127.0.0.1:9876/login"
    err = " ".join(out.err.split())
    assert "asks for your account" in err
    assert "remote:" in err


def test_no_credential_reaches_stderr(tmp_path, monkeypatch, capsys):
    module, _ = _live_daemon(tmp_path, monkeypatch)
    token = local_auth.load_or_mint(tmp_path)

    assert module.main(["url", "--token"]) == 0
    assert token not in capsys.readouterr().err
