"""G-10: `openai4s serve --base-path` now that the feature is whole.

The flag takes the same plain-segment prefix as ``OPENAI4S_BASE_PATH``,
refuses anything else before the daemon starts, and hands the value to the
gateway (and to a detached child) through that variable. Without the flag
nothing is touched, so an exported variable keeps working. Its help says what
a reverse proxy must do: forward the prefix unchanged and pass WebSocket
upgrades.
"""

from __future__ import annotations

import importlib
import os
import re
from types import SimpleNamespace

import pytest

from openai4s.server import base_path


def _cli():
    return importlib.import_module("openai4s.cli.main")


def _parse(argv):
    return _cli().build_parser().parse_args(argv)


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("/bio", "/bio"),
        ("/bio/", "/bio"),
        ("/lab/openai4s", "/lab/openai4s"),
        ("/", ""),
    ],
)
def test_the_flag_takes_a_plain_prefix(raw, expected):
    assert _parse(["serve", "--base-path", raw]).base_path == expected


@pytest.mark.parametrize("raw", ["bio", "/bio/../x", "/bio//x", "/bio?x", "/b%2fio"])
def test_the_flag_refuses_anything_else_before_starting(raw, capsys):
    with pytest.raises(SystemExit) as stopped:
        _parse(["serve", "--base-path", raw])
    assert stopped.value.code == 2
    assert "is not a path prefix" in capsys.readouterr().err


def test_without_the_flag_nothing_is_set():
    assert _parse(["serve"]).base_path is None


def test_the_flag_reaches_the_gateway_through_its_variable(monkeypatch):
    # `delenv` of an absent name records nothing to undo, so the write below
    # would outlive the test. Setting it first gives monkeypatch the variable.
    monkeypatch.setenv(base_path.ENV, "")
    monkeypatch.delenv(base_path.ENV)
    cfg = SimpleNamespace(host="127.0.0.1", port=8760)
    _cli()._apply_serve_overrides(_parse(["serve", "--base-path", "/bio/"]), cfg)
    assert os.environ[base_path.ENV] == "/bio"
    assert base_path.from_env() == "/bio"


def test_an_exported_variable_is_left_alone_without_the_flag(monkeypatch):
    monkeypatch.setenv(base_path.ENV, "/lab")
    cfg = SimpleNamespace(host="127.0.0.1", port=8760)
    _cli()._apply_serve_overrides(_parse(["serve"]), cfg)
    assert os.environ[base_path.ENV] == "/lab"


def test_the_root_flag_clears_an_exported_base(monkeypatch):
    monkeypatch.setenv(base_path.ENV, "/lab")
    cfg = SimpleNamespace(host="127.0.0.1", port=8760)
    _cli()._apply_serve_overrides(_parse(["serve", "--base-path", "/"]), cfg)
    assert base_path.from_env() == ""


def test_the_help_says_what_the_proxy_must_do(capsys):
    with pytest.raises(SystemExit):
        _parse(["serve", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    match = re.search(r"--base-path PATH (.*?) --no-open", text)
    assert match, text
    flag = match.group(1)
    assert "OPENAI4S_BASE_PATH" in flag
    assert "forward the prefix unchanged" in flag and "strips it itself" in flag
    assert "WebSocket" in flag and "/api/v1/ws" in flag
    assert "OPENAI4S_TRUSTED_PROXY_ORIGINS" in flag
