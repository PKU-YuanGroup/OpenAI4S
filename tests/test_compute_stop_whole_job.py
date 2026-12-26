"""Stopping a remote job stops all of it.

A job submitted with `timeout_seconds` runs under timeout(1), which moves itself
and the command into a process group of its own. The stop signalled the group
that was recorded at submit, the wrapper's, and looked for that one alone. The
wrapper died, its group was empty, and the record said `cancelled` while the
work went on until its deadline, if it had not finished before. A command that
used timeout(1) itself, or gave its workers sessions of their own, got away in
the same way.

So nothing here takes the script's word for it. Each test asks the machine for
the processes the job had, and asks again after the stop.

A refresh finds the job with the same script. It used to go by the number of the
wrapper and by the groups on record, and so could say that a job was running
which had finished, or that nothing was left of one whose work went on.

There are two kinds of machine and the tests run on both. On Linux setsid(1)
makes the job a session, and `/proc` lists every process with its session. macOS
has no setsid(1), a job shares the group of the shell that submitted it, and
`ps` knows no sessions. Whichever of the two this computer is, `_Machine` makes
up the other.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from openai4s.compute import registry, states
from openai4s.compute.manager import ComputeError, ComputeManager
from tests.test_compute_cancel_ended_job import (
    SHELLS,
    _ended,
    _ends_recorded,
    _is_stop,
    _Lab,
    _refresh,
    _submit,
    _until,
    needs_timeout,
)
from tests.test_compute_task_centre import _cancel, _Client

# The machine is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

ON_LINUX = sys.platform.startswith("linux")

#: With and without the deadline that used to hide a job from its own stop.
with_and_without_a_deadline = pytest.mark.parametrize(
    "spec",
    [
        pytest.param({}, id="no deadline"),
        pytest.param({"timeout_seconds": 600}, id="deadline", marks=needs_timeout),
    ],
)


# --------------------------------------------------------------------------
# the programs of a Linux machine, for a computer that is not one
# --------------------------------------------------------------------------

#: util-linux: it forks only when it leads a process group already.
SETSID = """
import os, sys
if os.getpgrp() == os.getpid() and os.fork():
    os._exit(0)
os.setsid()
os.execvp(sys.argv[1], sys.argv[1:])
"""

#: GNU coreutils: it leads a new process group and passes on what it receives, to
#: its child and then to the group.
TIMEOUT = """
import os, signal, sys
args, grace, kind = sys.argv[1:], 0, signal.SIGTERM
while args[0].startswith("-"):
    flag, value = args.pop(0), args.pop(0)
    if flag == "-k":
        grace = float(value)
    elif flag == "-s":
        kind = signal.Signals["SIG" + value]
limit, expired, child = float(args.pop(0)), False, 0

def send(where, number):
    if where == 0 and number not in (signal.SIGKILL, signal.SIGCONT):
        signal.signal(number, signal.SIG_IGN)
    try:
        os.kill(where, number)
    except ProcessLookupError:
        pass

def pass_on(number, frame):
    global expired, grace, kind
    if number == signal.SIGALRM:
        expired, number = True, kind
    if grace:
        kind = signal.SIGKILL
        signal.setitimer(signal.ITIMER_REAL, grace)
        grace = 0
    for also in (number, signal.SIGCONT):
        send(child, also)
        send(0, also)

os.setpgid(0, 0)
child = os.fork()
if not child:
    os.execvp(args[0], args)
for number in (signal.SIGALRM, signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
    signal.signal(number, pass_on)
signal.setitimer(signal.ITIMER_REAL, limit)
_, ended = os.waitpid(child, 0)
if os.WIFSIGNALED(ended) and not expired:
    if os.WTERMSIG(ended) != signal.SIGKILL:
        signal.signal(os.WTERMSIG(ended), signal.SIG_DFL)
    os.kill(os.getpid(), os.WTERMSIG(ended))
if expired:
    killed = os.WIFSIGNALED(ended) and os.WTERMSIG(ended) == signal.SIGKILL
    sys.exit(137 if killed else 124)
sys.exit(os.WEXITSTATUS(ended))
"""

#: cat(1) and grep(1), and what these would read under `/proc`.
READER = """
import os, re, subprocess, sys
me, asked = os.path.basename(sys.argv[0]), sys.argv[1:]
file = asked[-1] if asked else ""

def ps(*options):
    return subprocess.run(["/bin/ps", *options], stdout=subprocess.PIPE).stdout

if file == PROC + "/1/stat":
    table = ps("-A", "-o", "pid=,ppid=,pgid=,stat=,args=").decode("utf-8", "replace")
    for row in table.splitlines():
        pid, parent, group, state, words = row.split(None, 4)
        # Linux names a script after its file, macOS after its interpreter.
        script = re.search(re.escape(BIN) + "/([a-z]+|.*)( |$)", words)
        name = script[1] if script else os.path.basename(words)
        name = name.replace("\\\\012", "\\n")[:15]
        try:
            session = os.getsid(int(pid))
        except OSError:
            session = 0
        stat = f"{pid} ({name}) {state[0]} {parent} {group} {session} 0 -1 {'0 ' * 11}1 0"
        for line in stat.split("\\n"):
            print(f"{PROC}/{pid}/stat:{line}" if me == "grep" else line)
elif re.fullmatch(re.escape(PROC) + "/[0-9]+/cmdline", file):
    args = ps("-o", "args=", "-p", file.split("/")[-2])
    if not args:
        sys.exit(1)
    if args != b"<defunct>\\n":  # Linux has no words for a zombie
        sys.stdout.buffer.write(args.rstrip().replace(b" ", b"\\0") + b"\\0")
else:
    os.execv({"cat": "/bin/cat", "grep": "/usr/bin/grep"}[me], [me, *asked])
"""

#: readlink(1), for the directory that a process works in.
READLINK = """
import os, re, subprocess, sys
asked = re.fullmatch(re.escape(PROC) + "/([0-9]+)/cwd", sys.argv[-1])
if not asked:
    os.execv("/usr/bin/readlink", sys.argv)
listing = ["/usr/sbin/lsof", "-a", "-p", asked[1], "-d", "cwd", "-Fn"]
rows = subprocess.run(listing, capture_output=True, text=True).stdout.splitlines()
names = [row[1:] for row in rows if row.startswith("n")]
print("\\n".join(names))
sys.exit(not names)
"""

#: A timeout(1) that dies of the signal and leaves its command behind.
SILENT_TIMEOUT = """
import os, subprocess, sys
os.setpgid(0, 0)
sys.exit(subprocess.run(sys.argv[sys.argv.index("bash"):]).returncode)
"""

#: A program of that name that heeds nothing and stays when its command is gone.
LASTING_TIMEOUT = """
import os, signal, subprocess, sys, time
os.setpgid(0, 0)
signal.signal(signal.SIGTERM, signal.SIG_IGN)
subprocess.run(sys.argv[sys.argv.index("bash"):])
while True:
    time.sleep(1)
"""


class _Machine(_Lab):
    """The machine behind `ssh lab`, of one of the two kinds."""

    def __init__(self, home: Path, kind: str, monkeypatch):
        super().__init__(home)
        self.kind = kind
        self.seen: set[int] = set()
        self.bin = home.parent / f"{home.name}-bin"
        self.bin.mkdir()
        self._path = monkeypatch
        #: Applied in order to every script on its way to the machine.
        self.changes = []
        if kind == "linux" and not ON_LINUX:
            proc = self.bin / "proc"
            for one in ("self", "1"):
                (proc / one).mkdir(parents=True)
                (proc / one / "stat").touch()
            self.install("setsid", SETSID)
            self.install("timeout", TIMEOUT)
            where = f"BIN, PROC = {str(self.bin)!r}, {str(proc)!r}"
            for name in ("cat", "grep"):
                self.install(name, f"{where}{READER}")
            self.install("readlink", f"{where}{READLINK}")
            self.changes = [lambda script: script.replace("/proc/", f"{proc}/")]
        elif kind == "mac" and (ON_LINUX or shutil.which("setsid")):
            self.changes = [
                lambda script: script.replace("/proc/", "/there-is-no-proc/"),
                lambda script: script.replace("command -v setsid", "command -v no-s"),
            ]

    def install(self, name: str, text: str) -> None:
        """Put a program of this name before the computer's own."""
        program = self.bin / name
        program.write_text(f"#!{sys.executable} -IS\n{text}")
        program.chmod(0o755)
        self._path.setenv("PATH", str(self.bin), prepend=os.pathsep)

    def __call__(self, argv, **kw):
        if argv[0] == "ssh":
            script = argv[2]
            for change in self.changes:
                script = change(script)
            argv = [*argv[:2], script]
        return super().__call__(argv, **kw)

    def sweep(self) -> None:
        """No test may leave a process behind on the computer that runs it."""
        for file in self.home.glob(".openai4s-jobs/*/*.pid"):
            self.seen.add(int(file.read_text()))
        for file in self.home.glob(".openai4s-jobs/*/.pgid"):
            self.seen.update(int(number) for number in file.read_text().split())
        for pid in _still_there(self.seen):
            os.kill(pid, signal.SIGKILL)


#: Which of the two machines a test runs on. The list of the second is ps(1)'s.
MAC = pytest.param(
    "mac", marks=pytest.mark.skipif(not shutil.which("ps"), reason="needs ps(1)")
)


@pytest.fixture(params=["linux", MAC])
def lab(request, tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("lab-home")
    machine = _Machine(home, request.param, monkeypatch)
    monkeypatch.setattr("openai4s.compute.manager.subprocess.Popen", machine)
    yield machine
    machine.sweep()


@pytest.fixture
def client(tmp_path):
    made = _Client(tmp_path)
    registry.add_host("lab", data_dir=made.cfg.data_dir)
    return made


# --------------------------------------------------------------------------
# a workload, and the questions asked about it
# --------------------------------------------------------------------------

#: It notes each SIGTERM and needs a moment to save its work, as a training loop
#: does with a checkpoint. A second signal would arrive in the middle of that.
WORKER = """
import os, signal, sys, time

def stop(number, frame):
    with open(sys.argv[1] + ".asked", "a") as log:
        log.write("TERM ")
    time.sleep(0.3)
    with open(sys.argv[1] + ".saved", "a") as log:
        log.write("whole ")
    os._exit(0)

signal.signal(signal.SIGTERM, signal.SIG_IGN if sys.argv[2:] else stop)
with open(sys.argv[1] + ".tmp", "w") as mine:
    mine.write(str(os.getpid()))
os.rename(sys.argv[1] + ".tmp", sys.argv[1] + ".pid")
while True:
    time.sleep(0.02)
"""


@pytest.fixture
def worker(tmp_path):
    """The command line of one worker, by its name. A second word makes it stubborn."""
    program = tmp_path / "worker.py"
    program.write_text(WORKER)
    return lambda name: f"{sys.executable} -IS {program} {name}"


def _table() -> dict[int, tuple[int, str]]:
    """Every process of this computer: its parent and its state."""
    table = {}
    if ON_LINUX:  # where a slim image has no ps(1)
        for file in Path("/proc").glob("[0-9]*/stat"):
            with contextlib.suppress(OSError):
                state, parent = file.read_text("latin-1").rpartition(")")[2].split()[:2]
                table[int(file.parent.name)] = (int(parent), state)
        return table
    listing = ["/bin/ps", "-A", "-o", "pid=", "-o", "ppid=", "-o", "stat="]
    rows = subprocess.run(listing, capture_output=True, text=True).stdout
    for row in rows.splitlines():
        pid, parent, state = row.split()
        table[int(pid)] = (int(parent), state)
    return table


def _still_there(pids) -> set[int]:
    """Those of them that still run. One that only waits to be reaped does not."""
    table = _table()
    return {pid for pid in pids if pid in table and table[pid][1][0] != "Z"}


def _started(client, lab, frame, command, *names, **spec) -> tuple[str, set[int]]:
    """Submit the job, and list its processes once its workers have started."""
    job_id = _submit(client, frame, command, **spec)
    for name in names:
        _until((lab.job_dir(job_id) / f"{name}.pid").exists, f"{name} to start")
    table = _table()
    family = {int(client.store.get_compute_job(job_id)["pid"])}
    while more := {p for p, (up, _state) in table.items() if up in family} - family:
        family |= more
    workers = {int((lab.job_dir(job_id) / f"{name}.pid").read_text()) for name in names}
    assert workers <= family, "the test lost sight of a worker"
    lab.seen |= family
    return job_id, family


def _manager(client, frame) -> ComputeManager:
    """The session's jobs, as the agent of that session reaches them."""
    workspace = client.runner.active_workspace_for(frame)
    return ComputeManager(client.cfg, store=client.store, workspace=workspace)


def _stop(client, frame, job_id, how="cancel") -> bool:
    """Cancel as the page does, or close as the agent does. Was it confirmed?"""
    if how == "cancel":
        status, body = _cancel(client, frame, job_id)
        assert status in (200, 202), body
        assert (body["outcome"] == "cancel_confirmed") == (status == 200)
        return status == 200
    reply = _manager(client, frame).close({"provider": "ssh:lab", "job_ids": [job_id]})
    unreleased = [item["job_id"] for item in reply.get("unreleased", [])]
    assert reply["released"] + unreleased == [job_id], reply
    return reply["released"] == [job_id]


def _killed_by_hand(client, lab, job_id, processes) -> None:
    """All of it, and the wrapper first, so that it leaves no exit code."""
    wrapper = int(client.store.get_compute_job(job_id)["pid"])
    for pid in sorted(processes, key=lambda pid: pid != wrapper):
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    _until(lambda: not _still_there(processes), "the killed job to go")
    assert not (lab.job_dir(job_id) / ".rc").exists()


def _in_a_hurry(script: str) -> str:
    """The seconds of a stop, shortened."""
    return script.replace("sleep 1", "sleep 0.05") if _is_stop(script) else script


def _listed_too(pid, name, state, parent, group, threads=1, unless="false"):
    """One more line in the list of processes, in the format of either machine."""
    row = f"{pid} {parent} {group} {state} {name}"
    stat = (
        f"{pid} ({name}) {state} {parent} {group} {group} 0 -1 {'0 ' * 11}{threads} 0"
    )
    return lambda script: (
        f'ps() {{ command ps "$@"; [ "$1" != -A ] || {unless} || echo "{row}"; }}; '
        f'grep() {{ command grep "$@"; {unless} || echo "/proc/{pid}/stat:{stat}"; }}; '
        f"{script}"
    )


def _not_listed(*pids):
    """The list of processes without these, in the format of either machine."""
    listed = "|".join(str(pid) for pid in pids)
    return lambda script: (
        f'ps() {{ command ps "$@" | command grep -Ev "^ *({listed}) "; }}; '
        f'grep() {{ command grep "$@" | command grep -aEv "/({listed})/stat:"; }}; '
        f"{script}"
    )


def _given_the_number(client, lab, job_id, number) -> None:
    """The job's record names a process of today, as after a restart of its host."""
    client.store.update_compute_job(job_id, pid=str(number), pgid=str(number))
    (lab.job_dir(job_id) / ".pgid").write_text(f"{number} {number}")


def _asked_once(lab, job_id, *names) -> None:
    for name in names:
        asked, saved = (lab.job_dir(job_id) / f"{name}.{w}" for w in ("asked", "saved"))
        assert asked.exists(), f"{name} was never asked to stop"
        assert asked.read_text() == "TERM ", f"{name} was interrupted while saving"
        assert saved.exists(), f"{name} was not given the time to save"
        assert saved.read_text() == "whole "


# --------------------------------------------------------------------------
# cancelled means that nothing of the job is left
# --------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["cancel", "close"])
@with_and_without_a_deadline
def test_a_stopped_job_has_no_process_left(client, lab, worker, spec, how):
    """The defect: `timeout_seconds` made the answer `cancelled` untrue."""
    frame = client.session()
    command = f"{worker('one')} & {worker('two')}; wait"
    job_id, processes = _started(client, lab, frame, command, "one", "two", **spec)

    assert _stop(client, frame, job_id, how) is True

    assert _still_there(processes) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED
    _asked_once(lab, job_id, "one", "two")
    # Killed, so it left no exit code; and the deadline had no part in it.
    left = {path.name for path in lab.job_dir(job_id).iterdir()}
    assert not left & {".rc", ".timeout"}


#: What 1.0.4 sends to submit a job. Every release since 0.2.0 starts the same
#: wrapper, and a job may have been running under it for days.
SUBMITTED_BY_1_0_4 = (
    "mkdir -p {dir} && cd {dir} && {guard}cat > run.sh && "
    "rm -f .rc .rc.tmp .pgid .pgid.tmp .timeout && "
    "{{ _o4s_ss=; command -v setsid >/dev/null 2>&1 && _o4s_ss=setsid; "
    "nohup $_o4s_ss bash -c '"
    "_o4s_pg=$(ps -o pgid= -p $$ 2>/dev/null | tr -d '\"'\"' \\t\\n'\"'\"'); "
    'printf "%s %s" "$$" "$_o4s_pg" > .pgid.tmp; mv -f .pgid.tmp .pgid; '
    "_o4s_t0=$(date +%s); {body} > stdout.log 2> stderr.log; rc=$?; "
    "_o4s_wall=$(( $(date +%s) - _o4s_t0 )); {marker}"
    'printf "%s" "$rc" > .rc.tmp; mv -f .rc.tmp .rc\' >/dev/null 2>&1 & '
    '_o4s_bg=$!; _o4s_n=0; while [ ! -s .pgid ] && [ "$_o4s_n" -lt 10 ]; do '
    "sleep 1; _o4s_n=$(( _o4s_n + 1 )); done; set -- $(cat .pgid 2>/dev/null); "
    'printf "OPENAI4S_JOB %s %s\\n" "${{1:-$_o4s_bg}}" "${{2:-}}"; }}'
)
WITH_A_DEADLINE = {
    "guard": "{ command -v timeout >/dev/null 2>&1 || command -v gtimeout "
    ">/dev/null 2>&1; } || { echo 'openai4s: neither timeout(1) nor gtimeout(1) "
    "is on this host, so timeout_seconds cannot be honoured' >&2; exit 127; } && ",
    "body": "_o4s_to=$(command -v timeout || command -v gtimeout); "
    '"$_o4s_to" -k 10 -s TERM 600 bash run.sh',
    "marker": 'if { [ "$rc" -eq 124 ] || [ "$rc" -eq 137 ]; } '
    '&& [ "$_o4s_wall" -ge 599 ]; then : > .timeout; fi; ',
}
WITHOUT_ONE = {"guard": "", "body": "bash run.sh", "marker": ""}


def _started_by_1_0_4(client, lab, frame, command, *names, **spec):
    def as_1_0_4(script):
        if "cat > run.sh" not in script:
            return script
        parts = WITH_A_DEADLINE if spec else WITHOUT_ONE
        directory = re.match(r"mkdir -p (\S+) &&", script)[1]
        return SUBMITTED_BY_1_0_4.format(dir=directory, **parts)

    lab.changes.insert(0, as_1_0_4)
    job_id, processes = _started(client, lab, frame, command, *names, **spec)
    assert len((lab.job_dir(job_id) / ".pgid").read_text().split()) == 2
    return job_id, processes


@with_and_without_a_deadline
def test_a_job_submitted_by_an_earlier_release_is_stopped_too(
    client, lab, worker, spec
):
    """It is running now, and nothing about it can be recorded any more."""
    frame = client.session()
    command = f"{worker('one')} & {worker('two')}; wait"
    job_id, processes = _started_by_1_0_4(
        client, lab, frame, command, "one", "two", **spec
    )
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one", "two")


@needs_timeout
@pytest.mark.parametrize(
    "shell", [*SHELLS, *(shell for shell in ("zsh", "ksh") if shutil.which(shell))]
)
def test_every_login_shell_stops_the_whole_job(client, lab, worker, shell):
    """The stop runs in whatever shell the account has. macOS gives it zsh,
    which does not split an unquoted variable into words."""
    lab.shell = shell
    frame = client.session()
    job_id, processes = _started(
        client, lab, frame, worker("one"), "one", timeout_seconds=600
    )
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one")


#: Its child gets a session of its own, as torchrun gives one to each worker.
IN_A_SESSION = (
    f"{sys.executable} -IS -c 'import subprocess, sys; "
    "subprocess.run(sys.argv[1:], start_new_session=True)' "
)


@pytest.mark.parametrize(
    "before",
    [pytest.param("timeout 600 ", marks=needs_timeout), IN_A_SESSION],
    ids=["timeout", "session"],
)
def test_a_command_that_makes_groups_of_its_own_is_stopped_whole(
    client, lab, worker, before
):
    """No deadline was asked for: the command did this by itself."""
    if before.startswith("timeout") and not shutil.which("timeout"):
        before = f"g{before}"
    frame = client.session()
    command = f"{worker('one')} & {before}{worker('two')}; wait"
    job_id, processes = _started(client, lab, frame, command, "one", "two")
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one", "two")


def _stopped_without_its_wrapper(client, lab, frame, job_id, processes) -> None:
    wrapper = int(client.store.get_compute_job(job_id)["pid"])
    os.kill(wrapper, signal.SIGKILL)
    _until(lambda: not _still_there({wrapper}), "the wrapper to go")
    assert _still_there(processes)

    assert _stop(client, frame, job_id) is True

    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one")


@with_and_without_a_deadline
def test_the_work_is_stopped_when_only_its_wrapper_is_gone(client, lab, worker, spec):
    """The page shows the pid of the wrapper, and somebody killed that."""
    frame = client.session()
    command = f"{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one", **spec)
    _stopped_without_its_wrapper(client, lab, frame, job_id, processes)


@needs_timeout
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_session_leads_to_the_work_of_an_earlier_release(client, lab, worker):
    """1.0.4 noted the wrapper alone, and with that gone the work has only its
    session in common with the record. On macOS there is not even that."""
    frame = client.session()
    command = f"{worker('one')}; true"
    job_id, processes = _started_by_1_0_4(
        client, lab, frame, command, "one", timeout_seconds=600
    )
    _stopped_without_its_wrapper(client, lab, frame, job_id, processes)


@needs_timeout
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_one_process_in_the_jobs_directory_vouches_for_its_session(client, lab, worker):
    """The work may go wherever it likes: `timeout` stays where it was started."""
    frame = client.session()
    command = f"cd /; {worker('$OLDPWD/one')}; true"
    job_id, processes = _started_by_1_0_4(
        client, lab, frame, command, "one", timeout_seconds=600
    )
    _stopped_without_its_wrapper(client, lab, frame, job_id, processes)


@with_and_without_a_deadline
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_machine_without_ps(client, lab, worker, spec):
    """A slim container has none, so the submit could not read the group back.
    The stop then signalled the wrapper alone, and confirmed that."""
    lab.install("ps", "raise SystemExit(127)")
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one", **spec)
    assert not client.store.get_compute_job(job_id)["pgid"]
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one")


@needs_timeout
def test_the_work_is_asked_when_timeout_passes_nothing_on(client, lab, worker):
    """Not every timeout(1) forwards a signal, so the stop must not count on it."""
    lab.install("timeout", SILENT_TIMEOUT)
    frame = client.session()
    job_id, processes = _started(
        client, lab, frame, worker("one"), "one", timeout_seconds=600
    )
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one")


@with_and_without_a_deadline
def test_a_job_may_clean_up_after_itself(client, lab, spec):
    """What a job starts in answer to the signal is not signalled as well."""
    frame = client.session()
    command = (
        "trap 'sleep 0.5 && echo done > cleaned; exit 0' TERM; echo $$ > one.tmp; "
        "mv one.tmp one.pid; while :; do sleep 0.05; done"
    )
    job_id, processes = _started(client, lab, frame, command, "one", **spec)
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    assert (lab.job_dir(job_id) / "cleaned").exists()


@with_and_without_a_deadline
def test_work_that_ignores_the_signal_is_killed(client, lab, spec):
    lab.changes.append(_in_a_hurry)
    frame = client.session()
    command = (
        "trap '' TERM; echo $$ > one.tmp; mv one.tmp one.pid; "
        "while :; do sleep 0.05; done"
    )
    job_id, processes = _started(client, lab, frame, command, "one", **spec)
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED


@with_and_without_a_deadline
def test_a_suspended_job_is_stopped_too(client, lab, worker, spec):
    """SIGTERM waits until a process goes on. SIGKILL does not."""
    lab.changes.append(_in_a_hurry)
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one", **spec)
    for pid in processes:
        os.kill(pid, signal.SIGSTOP)
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


def test_a_timeout_that_does_not_end_with_its_command_is_killed(client, lab, worker):
    """By its name it is spared the SIGTERM, but anything can have that name."""
    lab.changes.append(_in_a_hurry)
    lab.install("timeout", LASTING_TIMEOUT)
    frame = client.session()
    job_id, processes = _started(
        client, lab, frame, worker("one"), "one", timeout_seconds=600
    )
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


def test_a_process_that_takes_its_time_to_die_is_waited_for(client, lab, worker):
    """One that waits for a disk or a driver ends when that has answered. The
    stand-in holds SIGKILL back until the stop has waited for it twice."""
    busy = (
        'kill() { [ "$1" != -KILL ] || [ "${waited:-0}" -ge 2 ] || '
        '{ asked=yes; return 0; }; command kill "$@"; }; '
        'sleep() { [ -z "${asked:-}" ] || waited=$((${waited:-0} + 1)); '
        'command sleep "$@"; }; '
    )
    lab.changes.append(
        lambda script: busy + _in_a_hurry(script) if _is_stop(script) else script
    )
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one stubborn"), "one")
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


@needs_timeout
def test_the_wrapper_does_not_outlive_the_work(client, lab, worker):
    """It writes the exit code of its command. Were it still there when the
    command dies of the stop, the job would seem to have ended by itself."""
    slowly = (
        'kill() { sent=$1; shift; none=1; for to; do command kill "$sent" "$to" '
        '&& none=0; sleep 0.5; done; return "$none"; }; '
    )
    lab.changes.append(lambda script: slowly + script if _is_stop(script) else script)
    frame = client.session()
    job_id, processes = _started(
        client, lab, frame, worker("one"), "one", timeout_seconds=600
    )
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED
    _asked_once(lab, job_id, "one")


# --------------------------------------------------------------------------
# what cannot be confirmed is not called cancelled
# --------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["cancel", "close"])
@with_and_without_a_deadline
def test_work_that_cannot_be_stopped_is_not_called_cancelled(
    client, lab, worker, spec, how
):
    """A process stuck in the kernel outlives SIGKILL. It still holds its GPU,
    the record stays open, and the next attempt is asked the same question."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one", **spec)

    lab.changes.append(lambda script: "kill() { return 0; }; " + _in_a_hurry(script))
    for _attempt in range(2):
        assert _stop(client, frame, job_id, how) is False
        row = client.store.get_compute_job(job_id)
        assert row["status"] == states.RUNNING
        assert _ends_recorded(client, job_id) == []
    assert _still_there(processes) == processes

    lab.changes.pop()
    assert _stop(client, frame, job_id, how) is True
    assert _still_there(processes) == set()


def test_a_machine_that_cannot_list_its_processes_confirms_nothing(client, lab, worker):
    """Without the list nobody can say that the job is gone."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    lab.changes.append(
        lambda script: "ps() { return 127; }; grep() { return 127; }; " + script
    )
    with pytest.raises(ComputeError, match="does not list its processes") as refused:
        _manager(client, frame).cancel({"job_id": job_id})
    assert refused.value.error_kind == "receipt_unconfirmed"
    assert _stop(client, frame, job_id) is False
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING

    lab.changes.pop()
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


#: A number that no process has: Linux and macOS both count less far.
NO_PROCESS = 4194999


def test_what_only_waits_to_be_reaped_is_not_running(client, lab, worker):
    """In a container whose first process reaps nobody, it waits for ever."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    group = client.store.get_compute_job(job_id)["pgid"]
    lab.changes += [_in_a_hurry, _listed_too(NO_PROCESS, "bash", "Z", 1, group)]
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_process_whose_other_threads_still_run_is_running(client, lab, worker):
    """Linux shows it as a zombie once its first thread has ended."""
    frame = client.session()
    job_id, _processes = _started(client, lab, frame, worker("one"), "one")
    group = client.store.get_compute_job(job_id)["pgid"]
    lab.changes += [_in_a_hurry, _listed_too(NO_PROCESS, "train", "Z", 1, group, 8)]
    assert _stop(client, frame, job_id) is False
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING


# --------------------------------------------------------------------------
# what the list of processes does not show
# --------------------------------------------------------------------------


@with_and_without_a_deadline
def test_a_process_that_the_list_hides_is_stopped_all_the_same(
    client, lab, worker, spec
):
    """With hidepid, Linux shows its user no process that has another group id, as
    after `sg` or `newgrp`. The kernel still knows whether its group is there."""
    lab.changes.append(_in_a_hurry)
    frame = client.session()
    command = f"{worker('one stubborn')}; true"
    job_id, processes = _started(client, lab, frame, command, "one", **spec)
    lab.changes.append(_not_listed((lab.job_dir(job_id) / "one.pid").read_text()))
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


def test_a_process_that_the_list_hides_is_given_the_time_to_save(client, lab, worker):
    frame = client.session()
    command = f"{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    lab.changes.append(_not_listed((lab.job_dir(job_id) / "one.pid").read_text()))
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one")


#: `one` starts `two`, in a group of its own, and ends: when SIGTERM asks it to, or
#: when the file `go` is there. `two` gives its number once `one` has gone, and ends
#: when the file `seen` is there. With a second word, `one` does not heed SIGTERM
#: and `two` goes on.
HANDS_OVER = """
import os, signal, subprocess, sys, time
name, *goes_on = sys.argv[1:]
asked = []

def until(there):
    end = time.monotonic() + 60
    while not there() and time.monotonic() < end:
        time.sleep(0.01)

if name == "one":
    signal.signal(signal.SIGTERM, lambda *_: asked.append(not goes_on))
else:
    until(lambda: os.getppid() != int(open("one.pid").read()))
with open(name + ".tmp", "w") as mine:
    mine.write(str(os.getpid()))
os.rename(name + ".tmp", name + ".pid")
if name == "one":
    until(lambda: any(asked) or os.path.exists("go"))
    again = [sys.executable, "-IS", sys.argv[0], "two", *goes_on]
    subprocess.Popen(again, process_group=0)
else:
    until(lambda: not goes_on and os.path.exists("seen"))
    open("finished", "w").close()
"""


def _hands_over(here, during):
    """The list takes the names first and looks at each process afterwards. So one
    is missing that starts in between, once its parent has ended too. The next list
    has it. The change makes that happen to the list of this number, and it leaves
    `seen` only two lists later: a stop that ends before that has missed `two`."""
    return lambda script: (
        f"grep() {{ echo >> {here}/lists; case $(($(wc -l < {here}/lists))) in "
        f"{during}) touch {here}/go; "
        f"until [ -s {here}/two.pid ]; do command sleep 0.01; done; "
        f'command grep "$@" | command grep -av "/$(cat {here}/two.pid)/stat:" ;; '
        f'{during + 2}) command grep "$@"; touch {here}/seen ;; '
        f'*) command grep "$@" ;; esac; }}; {script}'
    )


@pytest.fixture
def hands_over(tmp_path):
    program = tmp_path / "hands_over.py"
    program.write_text(HANDS_OVER)
    return f"{sys.executable} -IS {program} one"


@pytest.mark.parametrize("before", ["", IN_A_SESSION], ids=["job", "child"])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_what_a_job_starts_when_it_is_asked_is_left_to_finish(
    client, lab, hands_over, before
):
    """A copy of its results, for instance. The first list after the signal does not
    have it, and nothing but a session, the job's or one that it made, leads there."""
    frame = client.session()
    command = f"{before}{hands_over}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    here = lab.job_dir(job_id)
    lab.changes += [
        lambda script: script.replace("sleep 1", "sleep 0.3"),
        _hands_over(here, during=3),
    ]

    assert _stop(client, frame, job_id) is True

    assert (here / "finished").exists(), "the copy was still at work"
    assert _still_there({*processes, int((here / "two.pid").read_text())}) == set()


def _only_one_left(client, lab, frame, command) -> str:
    """A job of which nothing but `one` is there, in the group on the record."""
    job_id, processes = _started(client, lab, frame, f"{command}; true", "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    for pid in processes - {one}:
        os.kill(pid, signal.SIGKILL)
    _until(lambda: _still_there(processes) == {one}, "the rest of the job to go")
    return job_id


@pytest.mark.parametrize(
    "during, confirmed",
    [(1, True), (2, True), (13, True), (16, False)],
    ids=["at first", "asking", "killing", "at last"],
)
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_one_list_that_shows_nothing_is_not_believed(
    client, lab, hands_over, during, confirmed
):
    """Each question whether anything is left is asked twice."""
    frame = client.session()
    job_id = _only_one_left(client, lab, frame, f"{hands_over} goes_on")
    here = lab.job_dir(job_id)
    lab.changes += [_in_a_hurry, _hands_over(here, during)]
    if during > 13:
        no_kill = 'kill() { [ "$1" = -KILL ] || command kill "$@"; }; '
        lab.changes.append(lambda script: no_kill + script)

    assert _stop(client, frame, job_id) is confirmed

    two = int((here / "two.pid").read_text())
    assert _still_there({two}) == (set() if confirmed else {two})


# --------------------------------------------------------------------------
# a refresh finds the same processes as a stop
# --------------------------------------------------------------------------


def _says(client, frame, job_id) -> tuple[str, bool]:
    """What a refresh says of the job, and whether it notes that nothing is left."""
    status, task = _refresh(client, frame, job_id)
    assert status == 200, task
    assert task.get("reason", "") == "" or "none of the processes" in task["reason"]
    return task["status"], bool(task.get("reason"))


@needs_timeout
@pytest.mark.parametrize(
    "shell", [*SHELLS, *(shell for shell in ("zsh", "ksh") if shutil.which(shell))]
)
def test_every_login_shell_tells_how_a_job_is_doing(client, lab, worker, shell):
    lab.shell = shell
    frame = client.session()
    job_id, processes = _started(
        client, lab, frame, f"{worker('one')}; true", "one", timeout_seconds=600
    )
    assert _says(client, frame, job_id) == (states.RUNNING, False)

    wrapper = int(client.store.get_compute_job(job_id)["pid"])
    os.kill(wrapper, signal.SIGKILL)
    _until(lambda: not _still_there({wrapper}), "the wrapper to go")
    assert _says(client, frame, job_id) == (states.RUNNING, False)

    _killed_by_hand(client, lab, job_id, processes)
    assert _says(client, frame, job_id) == (states.RUNNING, True)

    # A shared home directory can show it a while after it was written.
    (lab.job_dir(job_id) / ".rc").write_text("0")
    assert _says(client, frame, job_id) == (states.SUCCEEDED, False)


@contextlib.contextmanager
def _somebody_else(lab, worker, folder, who):
    """The number of a process that is not the job's, and whom to leave alone."""
    if who == "a zombie":
        ended = lab._popen([sys.executable, "-IS", "-c", ""], start_new_session=True)
        _until(lambda: _table()[ended.pid][1].startswith("Z"), "it to end")
        try:
            yield ended.pid, set()
        finally:
            ended.wait(timeout=10)
        return
    command = f"{worker('member')} & exec {worker('leader')}"
    leader = lab._popen(["bash", "-c", command], cwd=folder, start_new_session=True)
    try:
        for name in ("member", "leader"):
            _until((folder / f"{name}.pid").exists, f"the {name} to start")
        member = int((folder / "member.pid").read_text())
        both = {leader.pid, member}
        lab.seen |= both
        yield (member if "member" in who else leader.pid), both
    finally:
        leader.kill()
        leader.wait(timeout=10)


WHO = pytest.mark.parametrize(
    "who", ["a zombie", "the leader of a group", "a member of a group"]
)


@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
@WHO
def test_a_finished_job_is_collected_whoever_has_its_number(
    client, lab, worker, tmp_path, who, ask
):
    """The wrapper stays a zombie where nobody reaps it, as in a container whose
    first process does not care. After a restart its number is somebody else's.
    `kill -0` succeeds on all of them, and the job read as running for ever."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    with _somebody_else(lab, worker, tmp_path, who) as (number, others):
        _given_the_number(client, lab, job_id, number)
        status, answer = ask(client, frame, job_id)
        task = answer if ask is _refresh else answer["task"]
        assert status == (200 if ask is _refresh else 409), answer
        assert (task["status"], task["exit_code"]) == (states.SUCCEEDED, 0)
        assert _still_there(others) == others
        assert not list(tmp_path.glob("*.asked"))


@WHO
def test_a_killed_job_is_called_lost_whoever_has_its_number(
    client, lab, worker, tmp_path, who
):
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    with _somebody_else(lab, worker, tmp_path, who) as (number, others):
        _given_the_number(client, lab, job_id, number)
        assert _says(client, frame, job_id) == (states.RUNNING, True)
        assert _still_there(others) == others


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_finished_job_is_not_taken_for_another_that_has_its_number(
    client, lab, worker
):
    """All wrappers begin alike. The directory that one works in tells whose it is."""
    frame = client.session()
    over = _ended(client, lab, frame, "echo 42 > answer.txt")
    other, _processes = _started(client, lab, frame, worker("one"), "one")
    number = client.store.get_compute_job(other)["pid"]
    _given_the_number(client, lab, over, number)
    assert _says(client, frame, over) == (states.SUCCEEDED, False)
    assert _says(client, frame, other) == (states.RUNNING, False)


@pytest.mark.parametrize("lab", [MAC], indirect=True)
def test_a_finished_job_is_not_taken_for_one_of_another_account(client, lab, worker):
    """macOS does not tell where a wrapper works. But no signal reaches one that
    another account started, and the job of this one can be collected."""
    frame = client.session()
    over = _ended(client, lab, frame, "echo 42 > answer.txt")
    other, _processes = _started(client, lab, frame, worker("one"), "one")
    number = client.store.get_compute_job(other)["pid"]
    _given_the_number(client, lab, over, number)
    not_ours = f'kill() {{ [ "$2" != {number} ] && command kill "$@"; }}; '
    lab.changes.append(lambda script: not_ours + script)
    assert _says(client, frame, over) == (states.SUCCEEDED, False)


def test_a_command_may_write_a_file_with_the_name_of_the_exit_code(client, lab, worker):
    """The job is over when its wrapper has written one, not before."""
    frame = client.session()
    command = f"echo 0 > .rc; {worker('one')}"
    job_id, _processes = _started(client, lab, frame, command, "one")
    assert _says(client, frame, job_id) == (states.RUNNING, False)


@needs_timeout
@pytest.mark.parametrize("started_by", ["1.0.4", "this version"])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_job_is_not_called_lost_while_a_stop_would_find_its_work(
    client, lab, worker, started_by
):
    """The deadline of 1.0.4, and that of a command, lead groups that no record
    names. Somebody who reads that nothing is left submits the job once more."""
    frame = client.session()
    if started_by == "1.0.4":
        job_id, processes = _started_by_1_0_4(
            client, lab, frame, f"{worker('one')}; true", "one", timeout_seconds=600
        )
    else:
        command = f"timeout 600 {worker('one')}; true"
        job_id, processes = _started(client, lab, frame, command, "one")
    group = int(client.store.get_compute_job(job_id)["pgid"])
    os.killpg(group, signal.SIGKILL)
    _until(lambda: not _still_there({group}), "the wrapper to go")
    assert _still_there(processes)

    assert _says(client, frame, job_id) == (states.RUNNING, False)

    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


def test_a_refresh_counts_a_process_that_the_list_hides(client, lab, worker):
    frame = client.session()
    job_id = _only_one_left(client, lab, frame, worker("one"))
    lab.changes.append(_not_listed((lab.job_dir(job_id) / "one.pid").read_text()))
    assert _says(client, frame, job_id) == (states.RUNNING, False)


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_refresh_does_not_believe_one_list_that_shows_nothing(
    client, lab, hands_over
):
    frame = client.session()
    job_id = _only_one_left(client, lab, frame, f"{hands_over} goes_on")
    lab.changes.append(_hands_over(lab.job_dir(job_id), during=1))
    assert _says(client, frame, job_id) == (states.RUNNING, False)


def test_a_machine_that_cannot_list_its_processes_does_not_call_a_job_lost(
    client, lab, worker
):
    """Nobody has looked, so the record does not say that nothing was found."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    lab.changes.append(
        lambda script: "ps() { return 127; }; grep() { return 127; }; " + script
    )
    answer = _manager(client, frame).result({"job_id": job_id})
    assert answer["status"] == states.UNKNOWN
    assert "does not list its processes" in answer["reason"]
    assert not client.store.get_compute_job(job_id)["reason"]

    lab.changes.pop()
    assert _says(client, frame, job_id) == (states.RUNNING, True)


# --------------------------------------------------------------------------
# and nothing else is touched
# --------------------------------------------------------------------------


@with_and_without_a_deadline
def test_numbers_that_now_belong_to_somebody_else(client, lab, worker, tmp_path, spec):
    """Process numbers are used again. A job that ended last week must not cost
    its owner whatever has its numbers today, or anything that one started."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one", **spec)
    _killed_by_hand(client, lab, job_id, processes)

    command = f"{IN_A_SESSION}{worker('child')} & exec {worker('parent')}"
    somebody = lab._popen(["bash", "-c", command], cwd=tmp_path, start_new_session=True)
    try:
        for name in ("child", "parent"):
            _until((tmp_path / f"{name}.pid").exists, f"{name} to start")
        child = int((tmp_path / "child.pid").read_text())
        lab.seen |= {somebody.pid, child}
        number = str(somebody.pid)
        client.store.update_compute_job(job_id, pid=number, pgid=number)
        (lab.job_dir(job_id) / ".pgid").write_text(f"{number} {number} {number}")

        status, body = _cancel(client, frame, job_id)

        assert status == 409, body
        assert body["task"]["status"] == states.FAILED
        assert body["task"]["termination_reason"] == "no_exit_code"
        assert _still_there({somebody.pid, child}) == {somebody.pid, child}
        assert not list(tmp_path.glob("*.asked"))
    finally:
        somebody.kill()
        somebody.wait(timeout=10)


#: A login shell that starts a program with `nohup ... &` and ends. The program
#: leads a group of its own, in a session that has the number of the shell.
LOGS_OUT = """
import os, sys
if os.fork():
    os._exit(0)
os.setsid()
print(os.getpid(), flush=True)
if os.fork() == 0:
    os.setpgid(0, 0)
    nothing = os.open(os.devnull, os.O_RDWR)
    for stream in (0, 1, 2):
        os.dup2(nothing, stream)
    os.execv(sys.argv[1], sys.argv[1:])
os._exit(0)
"""


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_that_is_only_the_session_of_somebody_who_has_logged_out(
    client, lab, worker, tmp_path
):
    """No process has it any more, and what was started there runs on."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    login = [sys.executable, "-IS", "-c", LOGS_OUT, *worker("train").split()]
    said = subprocess.run(login, cwd=tmp_path, stdout=subprocess.PIPE, text=True)
    session = int(said.stdout)
    _until((tmp_path / "train.pid").exists, "the program to start")
    train = int((tmp_path / "train.pid").read_text())
    lab.seen.add(train)
    _until(lambda: not _still_there({session}), "the login shell to go")
    assert os.getsid(train) == session != os.getpgid(train)
    _given_the_number(client, lab, job_id, session)

    assert _says(client, frame, job_id) == (states.RUNNING, True)
    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["termination_reason"] == "no_exit_code"
    assert _still_there({train}) == {train}
    assert not (tmp_path / "train.asked").exists()


@needs_timeout
def test_a_number_that_another_jobs_deadline_has_now(client, lab, worker):
    """Its name alone does not tell whose deadline a `timeout` is."""
    frame = client.session()
    ours, processes = _started(
        client, lab, frame, worker("one"), "one", timeout_seconds=600
    )
    _killed_by_hand(client, lab, ours, processes)
    other, theirs = _started(
        client, lab, frame, worker("two"), "two", timeout_seconds=600
    )
    numbers = [
        (lab.job_dir(job) / ".pgid").read_text().split() for job in (ours, other)
    ]
    assert [len(three) for three in numbers] == [3, 3]
    (lab.job_dir(ours) / ".pgid").write_text(" ".join(numbers[0][:2] + numbers[1][2:]))

    status, body = _cancel(client, frame, ours)

    assert status == 409, body
    assert body["task"]["termination_reason"] == "no_exit_code"
    assert _still_there(theirs) == theirs
    assert not (lab.job_dir(other) / "two.asked").exists()


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_that_a_kernel_thread_has_now(client, lab, worker):
    """It has no command line to tell it from the wrapper, and never ends."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    wrapper = client.store.get_compute_job(job_id)["pid"]
    lab.changes += [_in_a_hurry, _listed_too(wrapper, "kworker/0:1", "S", 2, 0)]

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["termination_reason"] == "no_exit_code"


def test_a_number_that_is_used_again_while_the_stop_waits(client, lab, worker):
    """On a busy machine the wrapper's may be, a few seconds after its end."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    wrapper = client.store.get_compute_job(job_id)["pid"]
    lab.changes += [
        _in_a_hurry,
        _listed_too(
            *(wrapper, "somebody", "S", 1, NO_PROCESS),
            unless=f"kill -0 {wrapper} 2>/dev/null",
        ),
    ]
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


def test_a_name_cannot_add_a_process_to_the_job(client, lab, worker, tmp_path):
    """Linux prints a name with its line breaks. Anybody on the machine could make
    up a line that has the wrapper as the parent of some other process."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    victim = lab._popen(worker("victim").split(), cwd=tmp_path, start_new_session=True)
    name = f"\n{victim.pid} {client.store.get_compute_job(job_id)['pid']} 1"
    lab.install(name, "import time; time.sleep(600)")
    liar = lab._popen([str(lab.bin / name)], start_new_session=True)
    try:
        lab.seen |= {victim.pid, liar.pid}
        _until((tmp_path / "victim.pid").exists, "the victim to start")
        assert _stop(client, frame, job_id) is True
        assert _still_there(processes) == set()
        assert _still_there({victim.pid}) == {victim.pid}
        assert not (tmp_path / "victim.asked").exists()
    finally:
        for process in (victim, liar):
            process.kill()
            process.wait(timeout=10)


# --------------------------------------------------------------------------
# what the stop says about a job that was over keeps its meaning
# --------------------------------------------------------------------------


@with_and_without_a_deadline
def test_what_a_finished_job_left_running_is_stopped_and_its_outcome_kept(
    client, lab, worker, spec
):
    frame = client.session()
    command = (
        f"echo 42 > answer.txt; {worker('left')} >/dev/null 2>&1 & "
        "while [ ! -f left.pid ]; do sleep 0.02; done"
    )
    job_id = _submit(client, frame, command, **spec)
    _until((lab.job_dir(job_id) / ".rc").exists, "the job to end")
    left = int((lab.job_dir(job_id) / "left.pid").read_text())
    lab.seen.add(left)
    assert _still_there({left})

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["status"] == states.SUCCEEDED
    assert body["task"]["exit_code"] == 0
    assert _still_there({left}) == set()
    _asked_once(lab, job_id, "left")


@with_and_without_a_deadline
def test_a_job_that_somebody_else_killed_is_not_credited_to_the_stop(
    client, lab, worker, spec
):
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one", **spec)
    _killed_by_hand(client, lab, job_id, processes)

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["status"] == states.FAILED
    assert body["task"]["termination_reason"] == "no_exit_code"


# --------------------------------------------------------------------------
# the deadline itself
# --------------------------------------------------------------------------


@needs_timeout
@pytest.mark.parametrize(
    "command, seconds, exit_code, ended_as",
    [
        ("{worker} & wait", 1, 124, states.TIMED_OUT),
        ("trap '' TERM; {worker} & sleep 600", 1, 137, states.TIMED_OUT),
        ("exit 7", 600, 7, states.FAILED),
    ],
    ids=["obeyed", "resisted", "not reached"],
)
def test_a_deadline_ends_a_job_as_it_always_has(
    client, lab, worker, command, seconds, exit_code, ended_as
):
    """The exit code, the marker, and the outcome read from the two."""
    # The grace before SIGKILL is ten seconds, and nothing here is about its length.
    lab.changes.insert(0, lambda script: script.replace("-k 10 ", "-k 1 "))
    frame = client.session()
    job_id = _submit(
        client, frame, command.format(worker=worker("one")), timeout_seconds=seconds
    )
    job_dir = lab.job_dir(job_id)
    _until((job_dir / ".rc").exists, "the job to end")

    assert (job_dir / ".rc").read_text() == str(exit_code)
    assert (job_dir / ".timeout").exists() == (ended_as == states.TIMED_OUT)
    if ended_as == states.TIMED_OUT:
        one = int((job_dir / "one.pid").read_text())
        _until(lambda: not _still_there({one}), "the worker to go")

    status, body = _cancel(client, frame, job_id)
    assert status == 409, body
    assert body["task"]["status"] == ended_as
    assert body["task"]["exit_code"] == exit_code
    assert _refresh(client, frame, job_id)[1]["status"] == ended_as
