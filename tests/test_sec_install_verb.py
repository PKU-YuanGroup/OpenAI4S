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
import sys
import threading
import time
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.permissions import suggest_patterns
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
    ),
)
def test_what_is_no_install_stays_no_install(command: str) -> None:
    assert installs_packages("bash", command) is False


#: Commands whose verb the shell makes from a file name or a command's
#: output: in a folder holding a file called ``install`` the first four run
#: as ``pip install requests``.
_EXPANDED_INSTALLS = (
    "pip insta* requests",
    "pip ins[t]all requests",
    "pip insta?l requests",
    "pip * requests",
    "pip `echo install` requests",
    "uv pip insta* requests",
    "python3 -m pip ins[t]all requests",
    'pip "insta"* requests',
)


@pytest.mark.parametrize("command", _EXPANDED_INSTALLS)
def test_a_verb_the_shell_expands_is_an_install(command: str) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize("command", _EXPANDED_INSTALLS)
def test_a_standing_allow_does_not_answer_an_expanded_install(command: str) -> None:
    repository = _repository()
    manager = command.split()[0]
    for pattern in ("*", f"{manager} *"):
        repository.set_rule(
            scope="global", tool="bash", pattern=pattern, decision="allow"
        )
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
def test_the_shell_reads_a_globbed_verb_as_install_where_a_file_is_so_named(
    tmp_path: Path,
) -> None:
    """The oracle for the glob rows: bash itself, in a folder where a Cell
    made a file called ``install``."""

    (tmp_path / "install").write_text("", encoding="utf-8")
    script = "".join(
        f"set -- {command}\nprintf '%s\\037' \"$@\"; printf '\\036'\n"
        for command in _EXPANDED_INSTALLS[:4]
    )
    completed = subprocess.run(
        [_BASH or "bash", "-c", script],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=True,
    )
    records = completed.stdout.decode("utf-8").split("\x1e")[:-1]
    assert [record.split("\x1f")[:-1] for record in records] == [
        ["pip", "install", "requests"]
    ] * 4


#: Commands whose package manager the shell makes from a file name, a
#: variable or a command's output: beside a file called ``pip`` (the globs)
#: each runs ``pip install requests``.
_EXPANDED_MANAGERS = (
    "p?p install requests",
    "pi[p] install requests",
    "{pip,} install requests",
    "$(echo pip) install requests",
    "`echo pip` install requests",
    "$(printf '%s' pip) install requests",
    "${m:-pip} install requests",
    "x=pip; $x install requests",
    "python3 -m ${m:-pip} install requests",
    "$m -q install requests",
    "$c env create -f environment.yml",
    "ls -l; $m install requests",
)
#: Commands whose install verb ends the command inside its word.
_VERBS_ENDING_A_COMMAND = (
    "(npm ci)",
    "npm ci;ls",
    "uv sync&&echo done",
    "npm i|tee npm.log",
)


@pytest.mark.parametrize("command", _EXPANDED_MANAGERS + _VERBS_ENDING_A_COMMAND)
def test_an_install_the_shell_spells_another_way_is_an_install(command: str) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize("command", _EXPANDED_MANAGERS + _VERBS_ENDING_A_COMMAND)
def test_the_allow_everything_rule_does_not_answer_it(command: str) -> None:
    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern="*", decision="allow")
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
def test_the_shell_reads_an_expanded_manager_as_pip_where_a_file_is_so_named(
    tmp_path: Path,
) -> None:
    """The oracle for the manager rows that are one command: bash itself, in a
    folder where a Cell made a file called ``pip``."""

    (tmp_path / "pip").write_text("", encoding="utf-8")
    commands = [c for c in _EXPANDED_MANAGERS if ";" not in c and " -" not in c]
    commands = [c for c in commands if not c.startswith(("python3", "$c"))]
    script = "unset m\n" + "".join(
        f"set -- {command}\nprintf '%s\\037' \"$@\"; printf '\\036'\n"
        for command in commands
    )
    completed = subprocess.run(
        [_BASH or "bash", "-c", script],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=True,
    )
    records = completed.stdout.decode("utf-8").split("\x1e")[:-1]
    assert len(commands) == 7
    assert [record.split("\x1f")[:-1] for record in records] == [
        ["pip", "install", "requests"]
    ] * len(commands)


@pytest.mark.parametrize(
    "command",
    (
        "awk '{print $1}' data.txt",
        "echo $a $b",
        'cp "$src" "$dst"',
        "ls *.csv",
        "for f in *.txt; do echo $f; done",
        "echo $(date) done",
        "printf '%s\\n' {a,b}",
        "python3 -c 'print(1)' > out.txt",
    ),
)
def test_an_expansion_with_no_install_verb_after_it_stays_no_install(
    command: str,
) -> None:
    """After a word the shell expands only a verb written out is an install,
    so commands made of expansions and arguments still need no card."""

    assert installs_packages("bash", command) is False


#: Outside quotes, what an expansion inside a word makes is split at spaces
#: (``$IFS`` holds three), so the manager and the verb may be one word as
#: written: bash runs each of these as ``pip install requests`` (``m=pip``,
#: ``v=install``).
_GLUED_INSTALLS = (
    "pip$IFS'install' requests",
    "pip$IFS$v requests",
    "pip${IFS}install requests",
    "pip$(printf ' ')install requests",
    "pip$(printf ' install') requests",
    "pip`printf ' '`install requests",
    "x=' '; pip${x}install requests",
    "/usr/bin/pip$IFS'install' requests",
    "$m$IFS'install' requests",
    "${m}${IFS}install requests",
)
#: Code given inline that runs a package manager, its words held apart by the
#: code's punctuation rather than by spaces.
_CODE_INSTALLS = (
    "python3 -c \"import os; os.system('pip install requests')\"",
    'python3 -c \'import subprocess; subprocess.run(["pip", "install", "x"])\'',
    'python3 -c "import subprocess, sys; subprocess.check_call('
    "[sys.executable, '-m', 'pip', 'install', 'requests'])\"",
    "node -e \"require('child_process').execSync('npm i left-pad')\"",
)


@pytest.mark.parametrize("command", _GLUED_INSTALLS + _CODE_INSTALLS)
def test_an_install_glued_by_an_expansion_or_held_in_code_is_an_install(
    command: str,
) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize(
    ("command", "pattern"),
    [(command, "*") for command in _GLUED_INSTALLS + _CODE_INSTALLS]
    + [
        (command, pattern)
        for command in _CODE_INSTALLS[:3]
        for pattern in ("python3 *", "python3 -c *")
    ]
    + [(_CODE_INSTALLS[3], "node -e *")],
)
def test_the_allow_rule_that_covers_it_does_not_answer_it(
    command: str, pattern: str
) -> None:
    """Each rule covers the command (it allows a sibling with no install), yet
    the install still asks."""

    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern=pattern, decision="allow")
    sibling = command.split(" ", 2)[:2] + ["'print(1)'"] if " -" in command else ["ls"]
    assert repository.resolve(tool="bash", pattern_input=" ".join(sibling)) == "allow"
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


#: The code of ``-c`` or ``-e`` however the option is spelled: glued to it, at
#: the end of a group of one-letter options, or in a word quoted in parts,
#: escaped, or in ``$'...'``. Python and perl read each as code
#: (``test_python_and_perl_read_the_code_glued_to_its_option``).
_SPELLED_CODE_INSTALLS = (
    "python3 -c\"import os; os.system('pip install requests')\"",
    "python3 -Ic \"import os; os.system('pip'+' install requests')\"",
    "python3 -Ic\"import os; os.system('pip'+' install requests')\"",
    "perl -ne 'system(\"pip install requests\")'",
    'python3 -c "import os;"\'os.system("pip"+" install requests")\'',
    'python3 -c import\\ os\\;os.system\\(\\"pip\\"+\\"\\ install\\ requests\\"\\)',
    'python3 -c $\'import os\\nos.system("pip"+" install requests")\'',
)
#: A command in a string of code given some other way: after another option,
#: in a here-string, a pipe or a here-document, as a program's operand, or in
#: R's ``system2``; and a command a variable holds.
_CODE_ELSEWHERE_INSTALLS = (
    "node --eval \"require('child_process').execSync('npm i left-pad')\"",
    "python3 <<< \"import os; os.system('pip install requests')\"",
    "echo \"import os; os.system('pip install requests')\" | python3",
    "python3 - <<'EOF'\nimport subprocess\n"
    'subprocess.run(["pip", "install", "requests"])\nEOF',
    "awk 'BEGIN { system(\"pip install requests\") }'",
    'Rscript -e \'system2("pip", c("install", "requests"))\'',
    'Rscript -e \'system2("pip", args = c("install", "requests"))\'',
    "x='pip install requests'; $x",
    "x=pip\\ install; $x requests",
)


@pytest.mark.parametrize("command", _SPELLED_CODE_INSTALLS + _CODE_ELSEWHERE_INSTALLS)
def test_code_that_runs_a_package_manager_is_an_install_however_it_is_given(
    command: str,
) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize(
    ("command", "pattern", "sibling"),
    [(command, "*", "ls") for command in _SPELLED_CODE_INSTALLS]
    + [(command, "*", "ls") for command in _CODE_ELSEWHERE_INSTALLS]
    + [
        (command, "python3 *", "python3 -c 'print(1)'")
        for command in _SPELLED_CODE_INSTALLS
        if command.startswith("python3") and "$'" not in command
    ]
    + [
        (_SPELLED_CODE_INSTALLS[3], "perl *", "perl -ne 'print'"),
        (_CODE_ELSEWHERE_INSTALLS[0], "node *", "node --eval 'console.log(1)'"),
        (_CODE_ELSEWHERE_INSTALLS[4], "awk *", "awk '{print $1}' data.txt"),
        (_CODE_ELSEWHERE_INSTALLS[5], "Rscript *", "Rscript -e 'print(1)'"),
        (_CODE_ELSEWHERE_INSTALLS[6], "Rscript *", "Rscript -e 'print(1)'"),
    ],
)
def test_no_allow_rule_answers_code_that_installs(
    command: str, pattern: str, sibling: str
) -> None:
    """Each rule allows the sibling, which installs nothing, yet the install
    still asks."""

    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern=pattern, decision="allow")
    assert repository.resolve(tool="bash", pattern_input=sibling) == "allow"
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


def test_python_and_perl_read_the_code_glued_to_its_option() -> None:
    """The oracle for the spellings: python runs the code glued to ``-c``,
    also at the end of ``-Ic``, and perl the code glued to ``-e``."""

    def output(*argv: str) -> str:
        return subprocess.run(
            list(argv),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout

    assert output(sys.executable, "-I", "-cprint('glued')") == "glued\n"
    assert output(sys.executable, "-Ic", "print('grouped')") == "grouped\n"
    assert output(sys.executable, "-Icprint('both')") == "both\n"
    perl = shutil.which("perl")
    if perl is not None:
        assert output(perl, "-eprint 'glued'") == "glued"


#: Two strings of code joined into one command: ``+`` in python, JavaScript
#: and ruby, ``.`` in perl and PHP, ``..`` in lua; wherever the code is
#: given, after an option the code reading does not know as well
#: (``node --eval``, ``php -r``).
_JOINED_STRING_INSTALLS = (
    "node --eval \"require('child_process').execSync('npm'+' i left-pad')\"",
    'php -r \'system("pip"." install requests");\'',
    'php -r \'system("pip" . " install requests");\'',
    "python3 <<< \"import os; os.system('pip'+' install requests')\"",
    "python3 -c \"import os; os.system('pi'+'p install requests')\"",
    "python3 -c \"import os; os.system('pip' + ' install requests')\"",
    'perl -e \'system("pip" . " install requests")\'',
    'lua -e \'os.execute("pip".." install requests")\'',
    # As the shell hands the code over: in ``$'...'`` and escaped
    # (``test_the_shell_hands_over_the_joined_strings_as_code``).
    r"python3 -c $'import os\nos.system(\'pi\'+\'p install requests\')'",
    r"python3 -c import\ os\;os.system\(\"pi\"+\"p\ install\ requests\"\)",
)
#: A package manager named with a suffix after a dot, a module or a program,
#: or glued to python's ``-m``
#: (``test_python_runs_the_module_glued_to_m_and_joins_the_strings``).
_NAMED_ANOTHER_WAY_INSTALLS = (
    "python3 -m pip.__main__ install requests",
    "python3 -m pip._internal.cli.main install requests",
    "python3 -mpip install requests",
    "python3 -Impip install requests",
    "python3 -mpip._internal.cli.main install requests",
    "pip.exe install requests",
    "npm.cmd i left-pad",
)


@pytest.mark.parametrize(
    "command", _JOINED_STRING_INSTALLS + _NAMED_ANOTHER_WAY_INSTALLS
)
def test_strings_joined_into_an_install_or_a_manager_named_another_way_install(
    command: str,
) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize(
    ("command", "pattern", "sibling"),
    [
        (command, "*", "ls")
        for command in _JOINED_STRING_INSTALLS + _NAMED_ANOTHER_WAY_INSTALLS
    ]
    + [
        (command, "python3 *", "python3 -c 'print(1)'")
        for command in _JOINED_STRING_INSTALLS + _NAMED_ANOTHER_WAY_INSTALLS
        if command.startswith("python3")
    ]
    + [
        (_JOINED_STRING_INSTALLS[0], "node *", "node --eval 'console.log(1)'"),
        (_JOINED_STRING_INSTALLS[1], "php *", "php -r 'echo 1;'"),
        (_JOINED_STRING_INSTALLS[2], "php *", "php -r 'echo 1;'"),
        (_JOINED_STRING_INSTALLS[6], "perl *", "perl -e 'print 1'"),
        (_JOINED_STRING_INSTALLS[7], "lua *", "lua -e 'print(1)'"),
        (_NAMED_ANOTHER_WAY_INSTALLS[5], "pip.exe *", "pip.exe list"),
        (_NAMED_ANOTHER_WAY_INSTALLS[6], "npm.cmd *", "npm.cmd ls"),
    ],
)
def test_no_allow_rule_answers_joined_strings_or_a_manager_named_another_way(
    command: str, pattern: str, sibling: str
) -> None:
    """Each rule allows the sibling, which installs nothing, yet the install
    still asks."""

    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern=pattern, decision="allow")
    assert repository.resolve(tool="bash", pattern_input=sibling) == "allow"
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


def test_python_runs_the_module_glued_to_m_and_joins_the_strings() -> None:
    """The oracle for those rows: python reads ``-mjson.tool`` as ``-m
    json.tool``, a module after a dot, also at the end of ``-Im``; and
    python and perl join the strings into the install."""

    def output(*argv: str, stdin: str = "") -> str:
        return subprocess.run(
            list(argv),
            input=stdin,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout

    assert output(sys.executable, "-mjson.tool", stdin="[1]") == "[\n    1\n]\n"
    assert output(sys.executable, "-Imjson.tool", stdin="[1]") == "[\n    1\n]\n"
    joined = output(sys.executable, "-c", "print('pi'+'p install requests')")
    assert joined == "pip install requests\n"
    perl = shutil.which("perl")
    if perl is not None:
        joined = output(perl, "-e", 'print "pip" . " install requests"')
        assert joined == "pip install requests"


@pytest.mark.parametrize(
    "command",
    (
        "python3 -c \"print('pip' + 'x')\"",
        "node -e \"console.log('npm' + ' list')\"",
        'perl -e \'print "a" . "b"\'',
        "jq '.\"npm\"' x.json",
        "git add uv.lock poetry.lock",
        "cat pip.conf",
        "ls npm.cmd",
        "find . -mtime -1 -name '*.py'",
        "python3 -mjson.tool x.json",
        "python3 -mmpip install x",
        "cd build;-mpip install x",
    ),
)
def test_joined_strings_and_dotted_names_that_install_nothing_stay_no_install(
    command: str,
) -> None:
    """Joined strings that make no install, a lock file or a config named
    after a manager, an option that starts with ``m``, a module that is no
    manager's (``-mmpip`` runs ``mpip``) and a command named ``-mpip`` need
    no card."""

    assert installs_packages("bash", command) is False


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
def test_the_shell_hands_over_the_joined_strings_as_code() -> None:
    """The oracle for the last two joined rows: bash hands python the code
    with its strings joined by ``+``."""

    words = _bash_words(list(_JOINED_STRING_INSTALLS[-2:]))
    assert [command[2] for command in words] == [
        "import os\nos.system('pi'+'p install requests')",
        'import os;os.system("pi"+"p install requests")',
    ]


#: An option between the manager and its verb that takes the next word as
#: its value, after ``env`` or ``tool`` too.
_VALUED_OPTION_INSTALLS = (
    "pip --index-url https://pypi.org/simple install requests",
    "pip --retries 3 install requests",
    "npm --prefix /tmp install left-pad",
    "pip -i https://pypi.org/simple install requests",
    "python3 -m pip --proxy http://proxy:3128 install requests",
    "uv --directory proj sync",
    "yarn --cwd app add left-pad",
    "pnpm -C packages/a install",
    "poetry -C proj add requests",
    "conda env --name analysis create",
    "conda env -q create",
    "uv tool --python 3.12 install ruff",
    "apt-get -o Dpkg::Options::=--force-confold install curl",
    "cargo --config net.retry=3 install ripgrep",
)


@pytest.mark.parametrize("command", _VALUED_OPTION_INSTALLS)
def test_an_install_after_an_option_and_its_value_is_an_install(command: str) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize(
    ("command", "pattern", "sibling"),
    [(command, "*", "ls") for command in _VALUED_OPTION_INSTALLS]
    + [
        (_VALUED_OPTION_INSTALLS[0], "pip *", "pip --index-url https://x download y"),
        (_VALUED_OPTION_INSTALLS[1], "pip *", "pip --retries 3 list"),
        (_VALUED_OPTION_INSTALLS[2], "npm *", "npm --prefix /tmp run build"),
        (_VALUED_OPTION_INSTALLS[4], "python3 *", "python3 -m pip --version"),
        (_VALUED_OPTION_INSTALLS[5], "uv *", "uv --directory proj run pytest"),
        (_VALUED_OPTION_INSTALLS[6], "yarn *", "yarn --cwd app test"),
        (_VALUED_OPTION_INSTALLS[9], "conda *", "conda env --name analysis export"),
        (_VALUED_OPTION_INSTALLS[11], "uv *", "uv tool --python 3.12 list"),
    ],
)
def test_no_allow_rule_answers_an_install_after_an_option_and_its_value(
    command: str, pattern: str, sibling: str
) -> None:
    """Each rule allows the sibling, which installs nothing, yet the install
    still asks."""

    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern=pattern, decision="allow")
    assert repository.resolve(tool="bash", pattern_input=sibling) == "allow"
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


@pytest.mark.parametrize(
    "command",
    (
        "npm --prefix /tmp run build",
        "pip --index-url https://pypi.org/simple download requests",
        "uv --directory proj run pytest -k install",
        "brew --prefix python",
        "pip --retries 3; install -m 644 a.txt /usr/local/share",
        "-x/pip - add x",
    ),
)
def test_an_option_and_its_value_before_no_install_verb_stay_no_install(
    command: str,
) -> None:
    """Another subcommand after the option and its value, an install verb
    that is the value of an option after it, the verb of a command after the
    one that ended (``;``), and a word after the manager's own word, which
    is no option of its, need no card."""

    assert installs_packages("bash", command) is False


#: Two strings of code side by side, which python and ruby read as one; and
#: a string spelled with escapes, as python, perl, ruby, JavaScript, R, PHP
#: and lua read them (``test_the_languages_read_the_strings_as_the_install``).
_SIDE_BY_SIDE_INSTALLS = (
    "python3 -c \"os.system('p' 'ip install requests')\"",
    'python3 -c \'import os; os.system("pi" "p install requests")\'',
    'python3 -c "import os; os.system(\'pi\' \\"p install requests\\")"',
    "ruby -e \"system('pi' 'p install requests')\"",
)
_ESCAPED_INSTALLS = (
    # As the shell hands it over from double quotes
    # (``test_the_shell_hands_over_the_escape_and_splits_at_a_tab``).
    "python3 -c \"os.system('pip\\\\x20install requests')\"",
    "python3 -c 'import os; os.system(\"pip\\x20install requests\")'",
    "python3 -c 'import os; os.system(\"\\x70ip install requests\")'",
    "python3 -c 'import os; os.system(\"pip\\040install requests\")'",
    "python3 -c 'import os; os.system(\"pip\\u0020install requests\")'",
    "python3 -c 'import os; os.system(\"pip\\U00000020install requests\")'",
    "python3 -c 'import os; os.system(\"pip\\N{SPACE}install requests\")'",
    "python3 -c 'import os; os.system(\"pip\\tinstall requests\")'",
    'node -e \'require("child_process").execSync("npm\\u{20}i left-pad")\'',
    "perl -e 'system(\"pip\\x{20}install requests\")'",
    "perl -e 'system(\"pip\\N{U+20}install requests\")'",
    "ruby -e 'system(\"pip\\u{20}install requests\")'",
    "Rscript -e 'system(\"pip\\x20install requests\")'",
    "php -r 'system(\"pip\\x20install requests\");'",
    "lua -e 'os.execute(\"pip\\32install requests\")'",
    # The shell halves the backslashes of a here-document whose delimiter is
    # not quoted (``test_the_shell_hands_over_the_escape_and_splits_at_a_tab``).
    "python3 <<EOF\nimport os; os.system('pip\\\\x20install requests')\nEOF",
)
#: For each interpreter, a command a rule for it allows.
_ALLOWED_SIBLINGS = {
    "python3": "python3 -c 'print(1)'",
    "ruby": "ruby -e 'print 1'",
    "node": "node -e 'console.log(1)'",
    "perl": "perl -e 'print 1'",
    "Rscript": "Rscript -e 'cat(1)'",
    "php": "php -r 'echo 1;'",
    "lua": "lua -e 'print(1)'",
}


@pytest.mark.parametrize("command", _SIDE_BY_SIDE_INSTALLS + _ESCAPED_INSTALLS)
def test_strings_side_by_side_or_escaped_into_an_install_install(command: str) -> None:
    assert installs_packages("bash", command) is True


@pytest.mark.parametrize(
    ("command", "pattern", "sibling"),
    [(command, "*", "ls") for command in _SIDE_BY_SIDE_INSTALLS + _ESCAPED_INSTALLS]
    + [
        (command, f"{command.split()[0]} *", _ALLOWED_SIBLINGS[command.split()[0]])
        for command in _SIDE_BY_SIDE_INSTALLS + _ESCAPED_INSTALLS
    ],
)
def test_no_allow_rule_answers_strings_side_by_side_or_escaped(
    command: str, pattern: str, sibling: str
) -> None:
    """Each rule allows the sibling, which installs nothing, yet the install
    still asks."""

    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern=pattern, decision="allow")
    assert repository.resolve(tool="bash", pattern_input=sibling) == "allow"
    assert repository.resolve(tool="bash", pattern_input=command) == "ask"


def test_the_languages_read_the_strings_as_the_install() -> None:
    """The oracle for those rows: each language reads its strings side by
    side, or its escapes, as the install. Python is checked everywhere; an
    interpreter this machine lacks is left out (lua and PHP often are)."""

    checks = {
        sys.executable: (
            "-c",
            (
                "print('pi' 'p install requests')",
                "print(\"pi\" 'p install requests')",
                "print('pip\\x20install requests')",
                "print('\\x70ip install requests')",
                "print('pip\\040install requests')",
                "print('pip\\u0020install requests')",
                "print('pip\\U00000020install requests')",
                "print('pip\\N{SPACE}install requests')",
                "print('pip\\tinstall requests'.split())",
            ),
        ),
        "perl": (
            "-e",
            (
                'print "pip\\x{20}install requests\\n"',
                'print "pip\\N{U+20}install requests\\n"',
            ),
        ),
        "ruby": (
            "-e",
            ("puts 'pi' 'p install requests'", 'puts "pip\\u{20}install requests"'),
        ),
        "node": ("-e", ('console.log("npm\\u{20}i left-pad")',)),
        "Rscript": ("-e", ('cat("pip\\x20install requests\\n")',)),
        "php": ("-r", ('echo "pip\\x20install requests\\n";',)),
        "lua": ("-e", ('print("pip\\32install requests")',)),
    }
    checked = []
    for program, (option, codes) in checks.items():
        path = shutil.which(program)
        if path is None:
            continue
        for code in codes:
            read = subprocess.run(
                [path, option, code],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            ).stdout.strip()
            assert read in (
                "pip install requests",
                "npm i left-pad",
                "['pip', 'install', 'requests']",
            ), (program, code, read)
        checked.append(program)
    assert sys.executable in checked


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
def test_the_shell_hands_over_the_escape_and_splits_at_a_tab() -> None:
    """The oracle for the first and the last escaped rows and the tab: from
    double quotes, and from a here-document whose delimiter is not quoted,
    bash hands python ``\\x20``, and it splits ``pip<tab>install`` into two
    words, as the shell ``os.system`` runs would."""

    words = _bash_words([_ESCAPED_INSTALLS[0], "pip\tinstall requests"])
    assert words[0][2] == "os.system('pip\\x20install requests')"
    assert words[1] == ["pip", "install", "requests"]
    here = _ESCAPED_INSTALLS[-1].replace("python3", "cat", 1)
    completed = subprocess.run(
        [_BASH or "bash", "-c", here],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    assert completed.stdout == "import os; os.system('pip\\x20install requests')\n"


@pytest.mark.parametrize(
    "command",
    (
        "python3 -c \"print('a' 'b')\"",
        "python3 -c \"print('pip' 'x')\"",
        "printf 'col\\tcol\\n'",
        "echo -e 'pip\\x20list'",
        "python3 -c 'print(\"\\x70ip freeze\")'",
        "sed 's/\\x20/_/g' notes.txt",
        "python3 -c 'print(\"\\N{NO SUCH NAME}\")'",
        "python3 -c 'print(\"\\U00110000\")'",
    ),
)
def test_strings_side_by_side_or_escaped_that_install_nothing_stay_no_install(
    command: str,
) -> None:
    """Strings that make no install, escapes that make none, and escapes
    that stand for no character need no card."""

    assert installs_packages("bash", command) is False


@pytest.mark.parametrize(
    "command",
    (
        "python3 -c \"print('pip')\"",
        'grep -n "npm" package.json',
        "jq '.[\"npm\"]' x.json",
        "env FOO=bar npm run build",
        'git commit -m "Use uv for envs" -m "docs only"',
        "curl -d '{\"a\": 1}' https://example.org",
        "docker run -e NODE_ENV=production img",
        'export PATH="$HOME/.local/bin:$PATH"',
        "python3 -Ic 'print(1)'",
        "perl -ne 'print if /x/' f",
        "python3 -c \"import json; print(json.load(open('package.json'))['name'])\"",
    ),
)
def test_quoted_text_and_code_that_run_no_install_stay_no_install(
    command: str,
) -> None:
    """A manager's name in quotes with no verb after it, an assignment, and
    code that runs nothing, need no card."""

    assert installs_packages("bash", command) is False


@pytest.mark.skipif(_BASH is None, reason="no bash to compare against")
def test_the_shell_splits_each_glued_install_into_pip_install() -> None:
    """The oracle for the glued rows: bash itself hands back ``pip install
    requests`` for each, and one word for the same text in quotes."""

    script = "m=pip\nv=install\n" + "".join(
        f"{setup}\nset -- {words}\nprintf '%s\\037' \"$@\"; printf '\\036'\n"
        for setup, _, words in (c.rpartition("; ") for c in _GLUED_INSTALLS)
    )
    script += 'set -- pip"$IFS"install requests\nprintf \'%s\\037\' "$@"\n'
    completed = subprocess.run(
        [_BASH or "bash", "-c", script],
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=60,
        check=True,
    )
    *records, quoted = completed.stdout.decode("utf-8").split("\x1e")
    read = [record.split("\x1f")[:-1] for record in records]
    assert len(read) == len(_GLUED_INSTALLS) == 10
    assert [[Path(words[0]).name, *words[1:]] for words in read] == [
        ["pip", "install", "requests"]
    ] * len(read)
    assert quoted.split("\x1f")[:-1] == ["pip \t\ninstall", "requests"]
    assert installs_packages("bash", 'pip"$IFS"install requests') is False


@pytest.mark.parametrize(
    "command",
    (
        "make -j$(nproc) install",
        "git --git-dir=$A/$B add x",
        "git -C $HOME/$REPO add x",
        "git -C $top'add' x",
        "pip'$IFS'install x",
        "echo 'a pip$IFS b'",
        'echo "a pip$IFS b"',
        'python3 -c "print(1 + 2)"',
        'git commit -m "deps: update npm, add lint"',
        "echo $HOME/x",
    ),
)
def test_an_option_or_its_value_or_a_quoted_expansion_stays_no_install(
    command: str,
) -> None:
    """An option is no manager, nor is its value; an expansion in quotes does
    not split its word; and code that names no manager, like a quoted message
    that is no code, is no install."""

    assert installs_packages("bash", command) is False


@pytest.mark.parametrize(
    "command", ("source venv/bin/activate", ". ./env.sh", "source install.sh")
)
def test_remember_offers_no_prefix_rule_for_a_command_that_runs_a_script(
    command: str,
) -> None:
    """``source *`` or ``. *`` would allow any script, and what a script does
    is not read: remember offers the command itself or ``*``, as it does for
    ``bash setup.sh``."""

    assert suggest_patterns("bash", "bash setup.sh") == ["bash setup.sh", "*"]
    assert suggest_patterns("bash", command) == [command, "*"]


@pytest.mark.parametrize("pattern", ("pip *", "*", "uv pip *", "conda *"))
def test_a_rule_pattern_reads_its_star_as_the_rule_wildcard(pattern: str) -> None:
    """In a rule ``*`` is the rule's wildcard, not a file name: such an allow
    is still saved, and an install it would match still asks."""

    assert installs_packages("bash", pattern, rule_pattern=True) is False
    repository = _repository()
    repository.set_rule(scope="global", tool="bash", pattern=pattern, decision="allow")
    assert repository.resolve(tool="bash", pattern_input="pip install x") == "ask"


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
        "$(" * 100_000,
        "${" * 100_000,
        "$(x) " * 50_000,
        "$x" * 100_000,
        "`" * 100_000,
        "'a" * 100_000,
        "pip$" * 50_000,
        "$x'install'" * 30_000,
        " -c '" * 50_000,
        " -c" * 50_000,
        " -" + "c" * 100_000,
        "', (" * 50_000,
        '", args = c("' * 10_000,
        "x=" * 100_000,
        "'+'" * 60_000,
        "' + " * 50_000,
        "'.." * 60_000,
        "pip" + ".a" * 100_000,
        " -" + "I" * 100_000 + "mpip",
        " -mpip" * 50_000,
        "pip" + " --x v" * 50_000,
        "conda env" + " -q v" * 50_000,
        "'a' " * 50_000,
        "\\" * 100_000,
        "\\N{" * 50_000,
        "\\N{" + "A" * 100_000,
        "\\u{" * 50_000,
        "\\777" * 50_000,
    ],
    ids=[
        "empty-quotes",
        "escaped-quotes",
        "hex",
        "unicode",
        "options",
        "joins",
        "open-substitutions",
        "open-parameters",
        "substitutions",
        "parameters",
        "backquotes",
        "open-quotes",
        "glued-managers",
        "glued-verbs",
        "inline-code",
        "code-options",
        "option-groups",
        "string-separators",
        "named-separators",
        "assignments",
        "joined-strings",
        "spaced-joins",
        "lua-joins",
        "dotted-suffixes",
        "glued-module-group",
        "glued-modules",
        "valued-options",
        "valued-options-after-env",
        "side-by-side",
        "backslashes",
        "open-names",
        "long-name",
        "open-braces",
        "digit-escapes",
    ],
)
def test_reading_the_quotes_stays_linear(command: str) -> None:
    # Each row takes twice as long when it is twice as long. The slowest takes
    # 0.7 s on a laptop and took 2.6 s on a busy CI runner; the budget only
    # has to tell that from a quadratic reading of 100,000-300,000 characters.
    started = time.perf_counter()
    installs_packages("bash", command)
    elapsed = time.perf_counter() - started
    assert elapsed < 5.0, f"{elapsed:.2f} s"
