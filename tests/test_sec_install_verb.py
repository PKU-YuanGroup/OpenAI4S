"""A package install is read as one however its words are quoted.

Installs are never answered by a standing allow (``installs_packages``):
they ask every time. The detector read the command's text as written, so
``pip "install" requests`` and ``pip ins''tall requests`` -- which the shell
runs as ``pip install requests`` -- were no install, and a saved ``pip *``
allowed them without a card. The verb is now read after the shell's quote
removal as well (quotes, backslashes, ``$'...'`` with its escapes,
``$"..."``), for every installer the detector knows, in linear time.

The oracle is the shell itself: ``set -- <command>`` makes bash hand back
the words it reads, and those words, joined by spaces, are judged by the
pattern the detector replaced (``tests/fixtures/package_install_pattern.json``).
"""

from __future__ import annotations

import itertools
import json
import re
import shutil
import sqlite3
import subprocess
import threading
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.storage.permissions import (
    InstallRuleRefused,
    PermissionRuleRepository,
    installs_packages,
)
from openai4s.store import _SCHEMA

_BASH = shutil.which("bash")
_PLAIN_INSTALL = re.compile(
    json.loads(
        (Path(__file__).parent / "fixtures" / "package_install_pattern.json").read_text(
            "utf-8"
        )
    )["pattern"]
)


def _repository() -> PermissionRuleRepository:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(_SCHEMA)
    ticks = itertools.count(1000)
    return PermissionRuleRepository(
        connection,
        threading.RLock(),
        clock_ms=lambda: next(ticks),
        get_setting=lambda key, default=None: default,
        set_setting=lambda key, value: None,
    )


_QUOTED_INSTALLS = (
    'pip "install" requests',
    "pip ins''tall requests",
    "p''ip install requests",
    "pip 'install' requests",
    "pip \\install requests",
    'pip in"st"all requests',
    "pip $'install' requests",
    "pip $'\\x69nstall' requests",
    "pip $'\\151nstall' requests",
    "pip $'\\u0069nstall' requests",
    'pip $"install" requests',
    "pip ins\\\ntall requests",
    'python3 -m "pip" install requests',
    'uv "pip" "install" requests',
    "npm 'i' left-pad",
    'conda env "create" -f env.yml',
    "uv tool 'install' ruff",
    'bash -c "pip install requests"',
    "Rscript -e 'install.p''ackages(\"x\")'",
    "pip ${x:-install} requests",
    "pip {install,} requests",
)


@pytest.mark.parametrize("command", _QUOTED_INSTALLS)
def test_a_quoted_install_is_an_install(command: str) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize("command", _QUOTED_INSTALLS)
def test_a_standing_allow_does_not_answer_a_quoted_install(command: str) -> None:
    repository = _repository()
    manager = command.split()[0]
    for pattern in ("*", f"{manager} *"):
        repository.set_rule(
            scope="global", tool="bash", pattern=pattern, decision="allow"
        )
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


def test_an_allow_rule_for_a_quoted_install_is_not_saved() -> None:
    repository = _repository()
    with pytest.raises(InstallRuleRefused):
        repository.set_rule(
            scope="global", tool="bash", pattern='pip "install" *', decision="allow"
        )


@pytest.mark.parametrize(
    "command",
    (
        "pip show numpy",
        "pip 'show' numpy",
        "git add .",
        'git -C "$REPO" add x',
        "python3 -c 'print(1)'",
        "echo 'pip' is a tool",
        "pip *",
        "*",
    ),
)
def test_what_is_no_install_stays_no_install(command: str) -> None:
    assert installs_packages("bash", command) is False


def _bash_words(commands: list[str]) -> list[list[str]]:
    """The words bash reads for each command (``set --``), in one bash."""

    script = "".join(
        f"set -- {command}\nprintf '%s\\037' \"$@\"; printf '\\036'\n"
        for command in commands
    )
    completed = subprocess.run(
        [_BASH or "bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=True,
    )
    records = completed.stdout.decode("utf-8", "surrogateescape").split("\x1e")[:-1]
    assert len(records) == len(commands), completed.stderr
    return [record.split("\x1f")[:-1] for record in records]


#: How a word can be spelled so that bash reads the same word.
_SPELLINGS = (
    lambda w: w,
    lambda w: f'"{w}"',
    lambda w: f"'{w}'",
    lambda w: f"{w[:1]}''{w[1:]}",
    lambda w: f'{w[:1]}""{w[1:]}',
    lambda w: f"\\{w}",
    lambda w: f"{w[:1]}\\{w[1:]}",
    lambda w: f"$'{w}'",
    lambda w: "$'" + "".join(f"\\x{ord(c):02x}" for c in w) + "'",
    lambda w: "$'" + "".join(f"\\{ord(c):03o}" for c in w) + "'",
    lambda w: f'$"{w}"',
    lambda w: f"{w[:1]}\\\n{w[1:]}",
    lambda w: f"\"{w[:1]}\"'{w[1:]}'",
)
_MANAGERS = ("pip", "pip3", "uv", "conda", "npm", "python3 -m pip", "apt-get")
_VERBS = ("install", "add", "sync", "create", "ci", "i")


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
def test_every_spelling_bash_reads_as_an_install_is_an_install() -> None:
    """Each manager x each verb x 13 spellings of the verb, and of the
    manager's last word (1 092 commands): where bash's words are an
    install (the replaced pattern on the words), the detector says so."""

    commands = []
    for manager, verb, spell in itertools.product(_MANAGERS, _VERBS, _SPELLINGS):
        head, _, last = manager.rpartition(" ")
        commands.append(f"{manager} {spell(verb)} pkg")
        commands.append(f"{head} {spell(last)} {verb} pkg".lstrip())
    missed = [
        command
        for command, words in zip(commands, _bash_words(commands))
        if _PLAIN_INSTALL.search(" ".join(words))
        and not installs_packages("bash", command)
    ]
    assert missed == []


_PIECES = ("pip", "install", "i", "x", "-q", "uv", "add", "npm", "env", "create")


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
@given(
    st.lists(
        st.tuples(st.sampled_from(_PIECES), st.integers(0, len(_SPELLINGS) - 1)),
        min_size=1,
        max_size=5,
    )
)
def test_a_command_bash_reads_as_an_install_is_an_install(words) -> None:
    """Random runs of words, each spelled one of the ways bash reads as that
    word (Hypothesis, 100 examples)."""

    command = " ".join(_SPELLINGS[spelling](word) for word, spelling in words)
    (read,) = _bash_words([command])
    if _PLAIN_INSTALL.search(" ".join(read)):
        assert installs_packages("bash", command), command


@pytest.mark.parametrize(
    "command",
    [
        "''" * 100_000,
        '"\\"' * 70_000,
        "$'\\x" * 50_000,
        "$'\\U" * 50_000,
        "pip " + "'-q' " * 40_000,
        "\\\n" * 100_000,
    ],
    ids=["empty-quotes", "escaped-quotes", "hex", "unicode", "options", "joins"],
)
def test_reading_the_quotes_stays_linear(command: str) -> None:
    started = time.perf_counter()
    installs_packages("bash", command)
    assert time.perf_counter() - started < 2.0
