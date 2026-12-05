"""G-1: `openai4s --help` is grouped, says each command once, in plain words.

It listed every subcommand flat in definition order -- `verify-package`,
`inspect-package`, `benchmark`, `relay`, `lab` and `user` beside `serve` --
as argparse's `{serve,status,doctor,...}` with no sign of which ones a
scientist runs every day.
"""

from __future__ import annotations

import argparse
import importlib
import re

import pytest


def _cli():
    return importlib.import_module("openai4s.cli.main")


def _help(capsys, monkeypatch, language="en") -> str:
    monkeypatch.setenv("OPENAI4S_LANG", language)
    with pytest.raises(SystemExit) as stopped:
        _cli().build_parser().parse_args(["--help"])
    assert stopped.value.code == 0
    return capsys.readouterr().out


def _subcommands() -> list[str]:
    parser = _cli().build_parser()
    (action,) = [
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    ]
    return list(action.choices)


def test_every_subcommand_is_in_exactly_one_group():
    grouped = [name for _, names in _cli()._COMMAND_GROUPS for name in names]
    assert sorted(grouped) == sorted(_subcommands())
    assert len(grouped) == len(set(grouped))
    assert [group for group, _ in _cli()._COMMAND_GROUPS] == [
        "everyday",
        "maintenance",
        "advanced",
    ]


def _section(text: str, header: str) -> list[str]:
    block = text.split(f"\n{header}\n", 1)[1].split("\n\n", 1)[0]
    return [line.split()[0] for line in block.splitlines() if line.startswith("  ")]


def test_the_overview_has_three_groups_and_plain_lines(capsys, monkeypatch):
    text = _help(capsys, monkeypatch)

    assert "{serve,status" not in text  # the flat argparse list is gone
    everyday = _section(text, "Everyday:")
    maintenance = _section(text, "Setup and maintenance:")
    advanced = _section(text, "Advanced:")
    assert everyday[0] == "serve"
    assert {"serve", "url", "status", "stop", "run"} <= set(everyday)
    assert {"init", "doctor", "setup", "env"} <= set(maintenance)
    assert {"verify-package", "inspect-package", "benchmark", "relay", "lab"} <= set(
        advanced
    )
    assert "serve" not in advanced and "verify-package" not in everyday
    # one plain line per command
    assert re.search(r"\n  serve +start the daemon and the web UI", text)
    assert re.search(r"\n  url +print the link that signs you in", text)


def test_the_overview_ends_with_examples(capsys, monkeypatch):
    text = _help(capsys, monkeypatch)
    examples = text.split("\nExamples:\n", 1)[1]
    lines = [line for line in examples.splitlines() if line.startswith("  openai4s")]
    assert 3 <= len(lines) <= 4
    assert any(line.split()[1] == "init" for line in lines)
    assert "`openai4s <command> --help` shows a command's options." in examples


def test_the_overview_speaks_chinese_when_the_cli_does(capsys, monkeypatch):
    text = _help(capsys, monkeypatch, language="zh")
    for header in ("日常：", "安装与维护：", "高级："):
        assert f"\n{header}\n" in text
    assert re.search(r"\n  serve +启动守护进程和网页界面", text)
    assert "示例：" in text
    # command names, flags and examples are the same in both languages
    assert "  openai4s serve --detached" in text


@pytest.mark.parametrize(
    "argv",
    [["relay", "gen-token", "--help"], ["verify-package", "--help"]],
)
def test_advanced_commands_stay_reachable(capsys, argv):
    with pytest.raises(SystemExit) as stopped:
        _cli().build_parser().parse_args(argv)
    assert stopped.value.code == 0
    assert "usage: openai4s " in capsys.readouterr().out


@pytest.mark.parametrize("argv", [["serve"], ["env", "apply"], ["relay", "serve"]])
def test_subcommand_usage_lines_name_only_the_command(capsys, argv):
    """The custom top-level usage must not leak into every subcommand's own
    usage line (`usage: openai4s [-h] [-V] <command> [options] serve ...`)."""
    with pytest.raises(SystemExit):
        _cli().build_parser().parse_args([*argv, "--help"])
    out = capsys.readouterr().out
    assert out.startswith(f"usage: openai4s {' '.join(argv)} ")
    assert "<command>" not in out.splitlines()[0]
