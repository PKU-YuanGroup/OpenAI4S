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
    sys.stdout.buffer.write(args.rstrip().replace(b" ", b"\\0") + b"\\0")
else:
    os.execv({"cat": "/bin/cat", "grep": "/usr/bin/grep"}[me], [me, *asked])
"""

#: A timeout(1) that dies of the signal and leaves its command behind.
SILENT_TIMEOUT = """
import os, subprocess, sys
os.setpgid(0, 0)
sys.exit(subprocess.run(sys.argv[sys.argv.index("bash"):]).returncode)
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
            for name in ("cat", "grep"):
                self.install(
                    name, f"BIN, PROC = {str(self.bin)!r}, {str(proc)!r}{READER}"
                )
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

signal.signal(signal.SIGTERM, stop)
with open(sys.argv[1] + ".tmp", "w") as mine:
    mine.write(str(os.getpid()))
os.rename(sys.argv[1] + ".tmp", sys.argv[1] + ".pid")
while True:
    time.sleep(0.02)
"""


@pytest.fixture
def worker(tmp_path):
    """The command line of one worker, by its name."""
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


@needs_timeout
def test_the_wrapper_does_not_outlive_the_work(client, lab, worker):
    """It writes the exit code of its command. Were it still there when the
    command dies of the stop, the job would seem to have ended by itself."""
    slowly = (
        'kill() { sent=$1; shift; for to; do command kill "$sent" "$to"; '
        "sleep 0.5; done; }; "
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
