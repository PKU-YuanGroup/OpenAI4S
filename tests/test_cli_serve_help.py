"""G-13: `openai4s serve --help` says when to use each flag and what it risks.

It was argparse's default: `--host`, `--port`, `--no-open` and `--detached`
with one terse line each ("listen host", "don't open a browser"), no word on
what exposing the port means, and no example.
"""

from __future__ import annotations

import importlib
import re

import pytest


def _serve_help(capsys) -> str:
    cli = importlib.import_module("openai4s.cli.main")
    with pytest.raises(SystemExit) as stopped:
        cli.build_parser().parse_args(["serve", "--help"])
    assert stopped.value.code == 0
    return capsys.readouterr().out


def _flag_text(text: str, flag: str) -> str:
    """The help paragraph of one flag, joined onto one line."""
    options = text.split("\noptions:\n", 1)[1].split("\n\n", 1)[0]
    blocks = re.split(r"\n(?=  -)", options)
    (block,) = [b for b in blocks if b.lstrip().startswith(flag)]
    return " ".join(block.split())


def test_every_serve_flag_says_when_to_use_it_and_its_risk(capsys):
    text = _serve_help(capsys)

    host = _flag_text(text, "--host")
    assert "127.0.0.1" in host and "this machine only" in host
    assert "SSH" in host
    assert "Risk:" in host and "0.0.0.0" in host and "only lock" in host

    port = _flag_text(text, "--port")
    assert "8760" in port and "second instance" in port
    assert "data directory" in port
    assert "below 1024" in port

    no_open = _flag_text(text, "--no-open")
    assert "OPENAI4S_NO_OPEN" in no_open and "`openai4s url`" in no_open
    assert "No risk" in no_open

    detached = _flag_text(text, "--detached")
    assert "logs/app.out" in detached and "`openai4s stop`" in detached
    assert "not restarted after a crash" in detached


def test_serve_help_ends_with_examples(capsys):
    text = _serve_help(capsys)
    examples = text.split("\nexamples:\n", 1)[1]
    commands = [line.strip() for line in examples.splitlines() if line[:3] == "  o"]
    assert "openai4s serve" in commands
    assert any("--detached" in line for line in commands)
    # the remote recipe: forward the port over SSH rather than open it
    assert "ssh -L 8760:127.0.0.1:8760 <server>" in examples


def test_serve_help_describes_the_command_first(capsys):
    text = _serve_help(capsys)
    assert text.startswith("usage: openai4s serve ")
    intro = text.split("\n\n", 2)[1]
    assert "web UI" in intro and "`openai4s stop`" in intro
