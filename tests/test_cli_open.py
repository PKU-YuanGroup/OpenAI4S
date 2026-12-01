"""G-2: `openai4s open` reopens the running daemon's web UI, signed in.

The browser opened once, when `serve` started. After closing that tab the
only way back was `openai4s url` and a copy-paste. `open` hands the sign-in
link to the default browser; it ignores OPENAI4S_NO_OPEN (that silences the
implicit open at startup, not an explicit request), and with no daemon it
opens nothing and says how to start one.
"""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest

from openai4s.server import local_auth


def _cli():
    return importlib.import_module("openai4s.cli.main")


def _config(tmp_path, *, port=9877, team_mode=None):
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
    return config


@pytest.fixture
def opened(monkeypatch):
    calls: list[str] = []

    def fake_open(url, *args, **kwargs):
        calls.append(url)
        return True

    monkeypatch.setattr("webbrowser.open", fake_open)
    return calls


def _live(monkeypatch, config, alive=True):
    module = _cli()
    monkeypatch.setattr(module, "get_config", lambda **_: config)
    monkeypatch.setattr(module, "_daemon_alive", lambda _cfg, _pid: alive)
    monkeypatch.setattr(module, "_process_start_token", lambda _pid: "daemon-start")
    # No daemon really answers here: an older daemon's long-lived form.
    monkeypatch.setattr(module, "_signin_link", lambda *_a, **_k: None)
    return module


def test_open_hands_the_signed_in_link_to_the_browser(
    tmp_path, monkeypatch, capsys, opened
):
    module = _live(monkeypatch, _config(tmp_path))
    local_auth.load_or_mint(tmp_path)
    monkeypatch.setenv("OPENAI4S_NO_OPEN", "1")  # explicit beats the switch

    assert module.main(["open"]) == 0
    out = capsys.readouterr()

    (url,) = opened
    assert url.startswith("http://127.0.0.1:9877/")
    assert "opened http://127.0.0.1:9877/ in your browser" in out.out
    # the credential goes to the browser, not to the terminal
    token = local_auth.read_token(tmp_path)
    assert token not in out.out + out.err


def test_team_mode_opens_the_login_page(tmp_path, monkeypatch, capsys, opened):
    module = _live(monkeypatch, _config(tmp_path, team_mode=True))

    assert module.main(["open"]) == 0
    assert opened == ["http://127.0.0.1:9877/login"]


def test_no_daemon_opens_nothing_and_says_how_to_start_one(
    tmp_path, monkeypatch, capsys, opened
):
    module = _live(monkeypatch, _config(tmp_path), alive=False)

    assert module.main(["open"]) == 1
    err = capsys.readouterr().err
    assert opened == []
    assert "no OpenAI4S daemon is running" in err
    assert "`openai4s serve`" in err and str(tmp_path) in err


def test_without_a_browser_the_link_is_printed(tmp_path, monkeypatch, capsys):
    module = _live(monkeypatch, _config(tmp_path))
    monkeypatch.setattr("webbrowser.open", lambda *_a, **_k: False)

    assert module.main(["open"]) == 1
    out = capsys.readouterr()
    assert out.out.strip().startswith("http://127.0.0.1:9877/")
    assert "could not start a browser" in out.err


def test_open_is_an_everyday_command():
    groups = dict(_cli()._COMMAND_GROUPS)
    assert "open" in groups["everyday"]
