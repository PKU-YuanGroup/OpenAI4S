"""A command ``bash_command_is_simple`` calls simple runs as one simple command.

A saved wildcard allow for bash (``python3 -c *``, the prefix the approval
card offers) answers only a command that is one simple command
(``_rule_widens_compound_bash``). The scanner that decides that read three
spellings differently from the shell, and each let a second command run
under the rule:

* ANSI-C quoting: in ``$'\\''`` the ``\\'`` is a quote inside the string, so
  ``python3 -c $'\\'' ; touch PWNED ; echo '\\'`` ran ``touch``;
* a comment: a quote after ``#`` is text to the shell and the newline ends
  the comment, so ``python3 -c 1 #'<newline>touch PWNED #'`` ran ``touch``;
* a quote inside ``${...}`` within double quotes, which bash and dash read
  as a quote of its own: ``true "${x#'"'}" ; true P ; '\\'`` ran three.

Every text the scanner calls simple is run here under the real shells the
bash tool uses (``bash``, else ``/bin/sh``; dash where present), with a
harmless probe: ``set -x`` with a marker in ``PS4`` counts the simple
commands that ran.
"""

from __future__ import annotations

import concurrent.futures
import itertools
import os
import shutil
import sqlite3
import subprocess
import tempfile
import threading

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.storage.permissions import (
    PermissionRuleRepository,
    bash_command_is_simple,
)
from openai4s.store import _SCHEMA

_MARK = "@@SIMPLE-COMMAND-RAN@@"


def _shells() -> list[str]:
    found = [shutil.which("bash"), "/bin/sh", shutil.which("dash")]
    shells: list[str] = []
    for shell in found:
        if shell and os.path.exists(shell) and shell not in shells:
            shells.append(shell)
    return shells


_SHELLS = _shells()


def _commands_run(shell: str, command: str) -> int:
    """How many simple commands ``shell -c command`` ran (by ``set -x``).

    ``PS4`` is set in the script, not the environment: bash run as root
    ignores a ``PS4`` it inherits.
    """

    with tempfile.TemporaryDirectory() as scratch:
        script = f"PS4='{_MARK} '\nset -x\n{command}"
        completed = subprocess.run(
            [shell, "-c", script],
            cwd=scratch,
            env={"PATH": "/usr/bin:/bin", "HOME": scratch, "LC_ALL": "C"},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
        )
    return completed.stderr.count(_MARK.encode())


def _overruns(commands: list[str]) -> list[tuple[str, str, int]]:
    """(shell, command, count) for each simple command that ran more than one."""

    jobs = [(shell, command) for command in commands for shell in _SHELLS]
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        counts = list(pool.map(lambda job: _commands_run(*job), jobs))
    return [
        (shell, command, count)
        for (shell, command), count in zip(jobs, counts)
        if count > 1
    ]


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


#: The repro inputs and their spellings: each runs a second command.
_SMUGGLED = (
    "python3 -c $'\\'' ; touch PWNED ; echo '\\'",
    "python3 -c 1 #'\ntouch PWNED #'",
    "python3 -c 1\t#'\ntouch PWNED #'",
    "python3 -c 1 \\\n#'\ntouch PWNED #'",
    "python3 -c 1 #?\\\ntouch PWNED",
    "#'\ntouch PWNED #'",
    "python3 -c \"${x#'\"'}\" ; touch PWNED ; '\\'",
    "python3 -c \"${x%'\"'}\" ; touch PWNED ; '\\'",
    "python3 -c \"${x:-$'\"'}\" ; touch PWNED ; '\\'",
    "python3 -c \"${x#\\'}\"'}\" ; touch PWNED ; '\\'",
)


@pytest.mark.parametrize("command", _SMUGGLED)
def test_a_command_the_shell_reads_as_two_is_not_simple(command: str) -> None:
    assert bash_command_is_simple(command) is False


@pytest.mark.parametrize("command", _SMUGGLED)
def test_a_saved_prefix_allow_does_not_answer_a_smuggled_command(command: str) -> None:
    repository = _repository()
    repository.set_rule(
        scope="global", tool="bash", pattern="python3 -c *", decision="allow"
    )
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


def test_locale_quoting_is_not_simple() -> None:
    """``$"..."`` is looked up in a message catalogue and the text found
    there is read again as in double quotes, so what runs is not what is
    written: like ``$'...'``, never one plain command."""

    assert bash_command_is_simple('python3 -c $"print(1)"') is False
    assert bash_command_is_simple('python3 -c "$"') is True  # a ``$`` before ``"``


@pytest.mark.skipif(not _SHELLS, reason="no POSIX shell to compare against")
@pytest.mark.parametrize("command", _SMUGGLED[:3])
def test_the_repro_inputs_do_run_two_commands(command: str) -> None:
    """The inputs above are what the finding says: the shell runs two."""

    assert any(_commands_run(shell, command) > 1 for shell in _SHELLS), command


#: What models send under ``python3 -c *`` and stays one simple command.
_STILL_SIMPLE = (
    "python3 -c 'import sys\n# a comment\nprint(sys.argv)'",
    'python3 -c "import os\nprint(os.getcwd())  # where"',
    "python3 -c 'print(1)'",
    "python3 -c \"print('$')\"",
    'python3 -c "print(\\"${HOME}/x\\")"',
    "python3 -c a#b",
    "python3 -c \\#x",
    "python3 -c '#x'",
    "python3 script.py \\\n  --flag x",
    'grep -n "^abc$" file.txt',
)


@pytest.mark.parametrize("command", _STILL_SIMPLE)
def test_one_command_with_quotes_newlines_and_hashes_stays_simple(
    command: str,
) -> None:
    assert bash_command_is_simple(command) is True
    if _SHELLS:
        assert _overruns([command]) == []


def test_a_multi_line_python_c_stays_allowed_by_its_saved_prefix() -> None:
    repository = _repository()
    repository.set_rule(
        scope="global", tool="bash", pattern="python3 -c *", decision="allow"
    )
    command = "python3 -c 'import sys\n# read the args\nprint(sys.argv)'"
    assert repository.resolve(tool="bash", pattern_input=command) == "allow"


#: The family the shell is asked about: every text of at most three of these
#: after ``true ``. Each takes part in one of the three spellings, or ends a
#: command (``;``, a newline), or is plain text.
_FRAGMENTS = (
    "'",
    '"',
    "\\",
    "$",
    "#",
    " ",
    "\n",
    "{",
    "}",
    "${x#",
    "$'",
    "x",
    ";",
)


def _family() -> list[str]:
    commands = []
    for length in range(1, 4):
        for parts in itertools.product(_FRAGMENTS, repeat=length):
            command = "true " + "".join(parts)
            if bash_command_is_simple(command):
                commands.append(command)
    return commands


@pytest.mark.skipif(not _SHELLS, reason="no POSIX shell to compare against")
def test_every_simple_text_of_the_family_runs_one_command_in_each_shell() -> None:
    """Every text of ``true `` and at most three ``_FRAGMENTS`` (2 379 texts)
    that the scanner calls simple runs at most one simple command under
    each shell found (a syntax error runs none)."""

    family = _family()
    assert len(family) > 300  # the family is not empty by accident
    assert _overruns(family) == []


#: A spelling that may hide what follows from the scanner or from the shell,
#: a second command after a separator, and a spelling that may close it.
_OPENS = (
    "'",
    '"',
    "\\",
    "\\'",
    "$'",
    "$'\\''",
    '$"',
    "#",
    "#'",
    '#"',
    "#?\\",
    "\\\n#'",
    '"${x#\'"\'}"',
    '"${x/\'"\'/}"',
    '"${x:-$\'"\'}"',
    '"${x#\\\'}"\'}"',
    "\"${x#'",
    "${x#'",
)
_SECOND = (" ; x ; ", "\nx\n", "\nx #", ";x")
_CLOSES = ("", "'", '"', "'\\'", '"\'"', "#'", '#"', "\\'", "'\"", "'}\"")


def _hiding_family() -> list[str]:
    return [
        f"true {opened}{second}{closed}"
        for opened, second, closed in itertools.product(_OPENS, _SECOND, _CLOSES)
    ]


@pytest.mark.skipif(not _SHELLS, reason="no POSIX shell to compare against")
def test_no_spelling_hides_a_second_command_from_the_scanner() -> None:
    """Every text ``true <open><second command><close>`` over ``_OPENS`` x
    ``_SECOND`` x ``_CLOSES`` (720 texts) that the scanner calls simple
    runs at most one simple command under each shell found."""

    simple = [
        command for command in _hiding_family() if bash_command_is_simple(command)
    ]
    assert simple  # some are simple: the separator is inside a quote
    assert _overruns(simple) == []


_PIECES = (*_FRAGMENTS, "\t", "${x:-", '$"', "#'", "'\\''", " true P ", "]", "$[", "}}")


@pytest.mark.skipif(not _SHELLS, reason="no POSIX shell to compare against")
@given(st.lists(st.sampled_from(_PIECES), min_size=1, max_size=8).map("".join))
def test_a_longer_simple_text_runs_one_command_in_each_shell(tail: str) -> None:
    """Texts of ``true `` and up to eight pieces (Hypothesis, 100 examples)."""

    command = "true " + tail
    if bash_command_is_simple(command):
        assert _overruns([command]) == []
