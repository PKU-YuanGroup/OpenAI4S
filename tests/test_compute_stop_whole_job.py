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
    _collected,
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
elif re.fullmatch(re.escape(PROC) + "/[0-9]+/stat", file):
    sys.exit(not ps("-o", "pid=", "-p", file.split("/")[-2]))
elif re.fullmatch(re.escape(PROC) + "/[0-9]+/environ", file):
    one = ("-p", file.split("/")[-2])
    words = ps("-ww", "-o", "args=", *one).rstrip()
    sys.stdout.buffer.write(ps("-Eww", "-o", "args=", *one)[len(words):])
else:
    os.execv({"cat": "/bin/cat", "grep": "/usr/bin/grep"}[me], [me, *asked])
"""

#: readlink(1), for the directory that a process works in and for what it writes to.
READLINK = """
import os, re, subprocess, sys
asked = re.fullmatch(re.escape(PROC) + "/([0-9]+)/(?:fd/)?(cwd|1|2)", sys.argv[-1])
if not asked:
    os.execv("/usr/bin/readlink", sys.argv)
listing = ["/usr/sbin/lsof", "-a", "-p", asked[1], "-d", asked[2], "-Fn"]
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

#: A timeout(1) that passes the signal on after a moment, as on a busy machine.
LATE_TIMEOUT = TIMEOUT.replace(
    "def pass_on(number, frame):\n",
    "def pass_on(number, frame):\n    time.sleep(0.1)\n",
).replace("import os, signal, sys", "import os, signal, sys, time")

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
            (proc / "sys/kernel/random").mkdir(parents=True)
            (proc / "sys/kernel/random/boot_id").write_text("5a1e-01\n")
            (proc / "self/ns").mkdir()
            (proc / "self/ns/pid").symlink_to("pid:[4026531836]")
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
        for place in (".openai4s-jobs/.state/*/pgid", ".openai4s-jobs/*/.pgid"):
            for file in self.home.glob(place):
                self.seen.update(int(number) for number in file.read_text().split())
        for pid in _still_there(self.seen):
            with contextlib.suppress(ProcessLookupError):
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
    assert not (lab.own(job_id) / "rc").exists()


def _exit_code_arrives(lab, job_id, code) -> None:
    """The last that a wrapper does."""
    (lab.own(job_id) / "rc").write_text(str(code))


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


def _not_readable(*pids, files=("cwd", "fd/*", "environ")):
    """Linux keeps these files of a process from an account whose group is not that
    of the process. `sg` and `newgrp` give it another one."""
    names = "|".join(f"*/proc/{pid}/{file}" for pid in pids for file in files)
    closed = f'case "$1" in {names}) return 1 ;; esac'
    return lambda script: (
        f'cat() {{ {closed}; command cat "$@"; }}; '
        f'readlink() {{ {closed}; command readlink "$@"; }}; '
        f"{script}"
    )


def _stuck(one, others=""):
    """It is in the kernel, and no signal ends it before it comes back."""
    there = f"command kill -0 {one} 2>/dev/null && none=0"
    cases = f"{one}|-{os.getpgid(one)}) {there} ;; {others}"
    return lambda script: (
        f'kill() {{ sent=$1; shift; none=1; for to; do case "$to" in {cases}'
        '*) command kill "$sent" "$to" && none=0 ;; esac; done; return "$none"; }; '
        f"{script}"
    )


def _started_by_sudo(one, processes):
    """No signal of this account reaches `one`. One to its group reaches the others."""
    group = os.getpgid(one)
    others = [str(pid) for pid in processes - {one} if os.getpgid(pid) == group]
    refused = "echo 'kill: Operation not permitted' >&2"
    return lambda script: (
        f'kill() {{ command kill -0 {one} 2>/dev/null || {{ command kill "$@"; return; }}; '
        'sent=$1; shift; none=1; for to; do case "$to" in '
        f"{one}) {refused} ;; "
        f'-{group}) command kill "$sent" {" ".join(others)} 2>/dev/null '
        f"&& none=0 || {refused} ;; "
        '*) command kill "$sent" "$to" && none=0 ;; esac; done; return "$none"; }; '
        f"{script}"
    )


def _not_listed(*pids):
    """The list of processes without these, in the format of either machine. What it
    does not show cannot be read under `/proc` either."""
    listed = "|".join(str(pid) for pid in pids)
    closed = _not_readable(*pids, files=("*",))
    return lambda script: (
        f'ps() {{ command ps "$@" | command grep -Ev "^ *({listed}) "; }}; '
        f'grep() {{ command grep "$@" | command grep -aEv "/({listed})/stat:"; }}; '
        f"{closed(script)}"
    )


def _given_the_number(client, lab, job_id, number, group=None) -> None:
    """The job's record names a process of today, as after a restart of its host."""
    group = group or number
    client.store.update_compute_job(job_id, pid=str(number), pgid=str(group))
    file = lab.own(job_id) / "pgid"
    if not file.exists():  # 1.0.4 has started it
        file = lab.job_dir(job_id) / ".pgid"
    file.write_text(f"{number} {group}")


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
        # That release did not wait for a word of the host before it sent the job.
        start = re.match(r"(echo; .*?)mkdir -p (\S+) \S+ &&", script)
        ready, directory = start.groups()
        return ready + SUBMITTED_BY_1_0_4.format(dir=directory, **parts)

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


def _ended_by_1_0_4(client, lab, frame, command):
    job_id, _processes = _started_by_1_0_4(client, lab, frame, command)
    lab.changes.clear()
    _until((lab.job_dir(job_id) / ".rc").exists, "the job to end")
    return job_id


@pytest.mark.parametrize("stopped", [False, True], ids=["", "a stop has left a note"])
@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
def test_a_job_of_an_earlier_release_that_has_ended_is_collected(
    client, lab, ask, stopped
):
    """Its exit code is beside its results. A stop has made the place where the host
    keeps that of a job of this release."""
    frame = client.session()
    job_id = _ended_by_1_0_4(client, lab, frame, "echo 42 > answer.txt; exit 3")
    if stopped:
        lab.own(job_id).mkdir(parents=True)
        (lab.own(job_id) / "cancel").write_text("groups  -,99999999\n")

    body = ask(client, frame, job_id)[1]

    task = body if ask is _refresh else body["task"]
    assert (task["status"], task["exit_code"]) == (states.FAILED, 3)
    assert (task.get("termination_reason"), task.get("reason")) == (None, None)
    results = ["answer.txt", "stderr.log", "stdout.log"]
    assert _collected(client, frame, job_id) == results


def test_a_deadline_of_an_earlier_release_is_told(client, lab):
    frame = client.session()
    job_id = _ended_by_1_0_4(client, lab, frame, "exit 124")
    (lab.job_dir(job_id) / ".timeout").touch()
    assert _refresh(client, frame, job_id)[1]["status"] == states.TIMED_OUT


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_job_of_an_earlier_release_may_write_an_exit_code_while_it_runs(
    client, lab, worker
):
    """That of a job of this release is where no command writes by mistake."""
    frame = client.session()
    command = f"echo 0 > .rc; {worker('one')}"
    job_id, _processes = _started_by_1_0_4(client, lab, frame, command, "one")
    assert _says(client, frame, job_id) == (states.RUNNING, False)


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_job_of_an_earlier_release_that_has_ended_and_whose_number_is_anothers(
    client, lab, worker, tmp_path
):
    frame = client.session()
    job_id = _ended_by_1_0_4(client, lab, frame, "echo 42 > answer.txt")
    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        _given_the_number(client, lab, job_id, number)
        assert _says(client, frame, job_id) == (states.SUCCEEDED, False)
        assert _still_there(others) == others


def test_a_stop_leaves_its_note_on_a_job_of_an_earlier_release(client, lab, worker):
    """There is no place for it yet."""
    frame = client.session()
    job_id, _processes = _started_by_1_0_4(client, lab, frame, worker("one"), "one")
    lab.changes.append(_cut_off)
    assert _stop(client, frame, job_id) is False
    assert (lab.own(job_id) / "cancel").read_text().startswith("groups ")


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
def test_the_group_of_the_deadline_leads_to_the_work(client, lab, worker):
    """On a host without ps and setsid, nothing else of the record is any use once
    the wrapper is gone: the session is that of a login that nobody noted."""
    lab.install("ps", "raise SystemExit(127)")
    lab.changes.append(lambda script: script.replace("-v setsid", "-v no-setsid"))
    frame = client.session()
    command = f"{worker('one')}; true"
    job_id, processes = _started(
        client, lab, frame, command, "one", timeout_seconds=600
    )
    session = os.getsid(int((lab.job_dir(job_id) / "one.pid").read_text()))
    assert str(session) not in (lab.own(job_id) / "pgid").read_text().split()
    _stopped_without_its_wrapper(client, lab, frame, job_id, processes)


#: A command in which nothing tells that `one` belongs to the job.
WITHOUT_A_TRACE = 'here="$PWD"; cd /; env -i {one} >/dev/null 2>&1; true'


@needs_timeout
@pytest.mark.parametrize("readable", [True, False])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_one_process_of_the_job_vouches_for_the_others(client, lab, worker, readable):
    """The work may go wherever it likes: `timeout` stays where it was started."""
    frame = client.session()
    command = WITHOUT_A_TRACE.format(one=worker('"$here"/one'))
    job_id, processes = _started_by_1_0_4(
        client, lab, frame, command, "one", timeout_seconds=600
    )
    if not readable:
        one = (lab.job_dir(job_id) / "one.pid").read_text()
        lab.changes.append(_not_readable(one))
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


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_the_work_is_asked_once_when_timeout_takes_its_time(client, lab, worker):
    """What it passes on would arrive while the work already saves its files."""
    lab.install("timeout", LATE_TIMEOUT)
    frame = client.session()
    job_id, processes = _started(
        client, lab, frame, worker("one"), "one", timeout_seconds=600
    )
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    _asked_once(lab, job_id, "one")


def test_a_stop_on_a_full_disk_knows_what_it_did(client, lab, worker):
    """It leaves a note beside the job before it sends a signal, for a stop that
    comes after it. Its own answer does not depend on that note. (A folder of that
    name stands in for a disk on which no file can be made.)"""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    (lab.own(job_id) / "cancel").mkdir()
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED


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


@needs_timeout
@pytest.mark.parametrize(
    "lab, command, spec",
    [
        ("linux", "cd /; timeout 600 {one}; true", {}),
        ("linux", f"{IN_A_SESSION}{{one}}; true", {}),
        ("linux", "{one}; true", {"timeout_seconds": 600}),
        pytest.param(
            *("mac", "{one}; true", {"timeout_seconds": 600}), marks=MAC.marks
        ),
    ],
    indirect=["lab"],
    ids=[
        *("linux-a timeout of its own", "linux-a session of its own"),
        *("linux-deadline", "mac-deadline"),
    ],
)
def test_what_one_stop_has_left_is_found_by_the_next(
    client, lab, worker, command, spec
):
    """The wrapper died of the first one, and nothing else led to the process that is
    stuck in the kernel. The next stop said that the job had been cancelled."""
    frame = client.session()
    command = 'here="$PWD"; ' + command.format(one=worker('"$here"/one'))
    job_id, processes = _started(client, lab, frame, command, "one", **spec)
    wrapper = int(client.store.get_compute_job(job_id)["pid"])
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _stuck(one)]
    for _attempt in range(2):
        assert _stop(client, frame, job_id) is False
        assert _still_there({wrapper, one}) == {one}
        assert client.store.get_compute_job(job_id)["status"] == states.RUNNING

    lab.changes.pop()
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


@pytest.mark.parametrize("lab", [MAC], indirect=True)
def test_macos_waits_until_what_a_stop_has_left_is_gone(client, lab, worker):
    """Nothing there tells whether the process that has the number now is still the
    same one. So it gets no signal, and nobody says that it is over either."""
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, _processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _stuck(one)]
    assert _stop(client, frame, job_id) is False

    lab.changes.pop()
    assert _stop(client, frame, job_id) is False
    assert _still_there({one}) == {one}

    os.kill(one, signal.SIGKILL)
    assert _stop(client, frame, job_id) is True


def _cut_off(script: str) -> str:
    """The stop ends as soon as it has sent its first signal. What it leaves is also
    what a refresh or a second stop finds that comes while it is still at work."""
    if not _is_stop(script):
        return script
    sent = 'kill "$@" 2>/dev/null\n'
    assert script.count(sent) == 1
    return script.replace(sent, 'kill "$@"; [ "$1" != -TERM ] || exit 1\n')


def _unheard(script: str) -> str:
    """The connection is lost, so the first word that the stop says is its last."""
    lost = "echo 'Connection to lab closed by remote host.' >&2; exit 255"
    return f"( {script}\n) 2>&1 | :; {lost}" if _is_stop(script) else script


@pytest.mark.parametrize("breaks", [_cut_off, _unheard])
def test_a_stop_that_is_cut_short_has_noted_whom_it_asked(client, lab, worker, breaks):
    """The parents have died of it, so nothing on record leads to a worker with a
    session of its own. A refresh said that nothing was left, and the next stop that
    the job had been cancelled."""
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _stuck(one), breaks]
    assert _stop(client, frame, job_id) is False
    _until(lambda: _still_there(processes) == {one}, "the parents to go")

    lab.changes.pop()
    answer = _manager(client, frame).result({"job_id": job_id})
    assert "others of the job may still be running" in answer["reason"]
    assert _stop(client, frame, job_id) is False
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING

    os.kill(one, signal.SIGKILL)
    assert _stop(client, frame, job_id) is True


def test_a_stop_that_comes_just_before_another_sees_what_that_does(client, lab, worker):
    """It has begun when the other one leaves its note and ends the parents. What it
    finds after that, nothing, must not count for it."""
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    other = lab.home / "other-stop.sh"
    begun = lab.home / "begun"
    parents = " ".join(str(pid) for pid in processes - {one})

    def meanwhile(script):
        """The other one runs when this one is about to list the processes."""
        if not _is_stop(script):
            return script
        other.write_text(_cut_off(script))
        now = (
            f"[ -f {begun} ] || {{ : > {begun}; bash {other} >/dev/null 2>&1; "
            f"for up in {parents}; do while command kill -0 $up 2>/dev/null; "
            "do command sleep 0.02; done; done; }; "
        )
        return script.replace("table() { ", f"table() {{ {now}")

    lab.changes += [_in_a_hurry, _stuck(one), meanwhile]
    assert _stop(client, frame, job_id) is False
    assert begun.exists()
    assert _still_there(processes) == {one}


def test_a_stop_forgets_nothing_that_an_earlier_one_has_noted(client, lab, worker):
    """One part hangs in the kernel, and one runs with `sudo`. The second stop could
    say of the first alone that it was still there, and the third did not look for
    the other one any more."""
    frame = client.session()
    command = " & ".join(f"{IN_A_SESSION}{worker(name)}" for name in ("one", "two"))
    job_id, processes = _started(client, lab, frame, f"{command}; true", "one", "two")
    one, two = (
        int((lab.job_dir(job_id) / f"{name}.pid").read_text())
        for name in ("one", "two")
    )
    refused = "echo 'kill: Operation not permitted' >&2"
    sudo = f"{two}|-{two}) command kill -0 {two} 2>/dev/null && {refused} ;; "
    lab.changes += [_in_a_hurry, _stuck(one, sudo), _not_readable(two)]
    for _attempt in range(2):
        assert _stop(client, frame, job_id) is False
        assert _still_there(processes) == {one, two}

    os.kill(one, signal.SIGKILL)
    _until(lambda: not _still_there({one}), "the first part to go")
    assert _stop(client, frame, job_id) is False
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING

    os.kill(two, signal.SIGKILL)
    assert _stop(client, frame, job_id) is True


def _on_a_full_disk(script: str) -> str:
    """A file can still be made or emptied there, but nothing can be written to it."""
    return f"trap '' XFSZ; ulimit -f 0; {script}" if _is_stop(script) else script


def test_a_full_disk_does_not_cost_the_note_of_an_earlier_stop(client, lab, worker):
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _stuck(one)]
    assert _stop(client, frame, job_id) is False

    lab.changes.append(_on_a_full_disk)
    assert _stop(client, frame, job_id) is False
    lab.changes.pop()

    assert _stop(client, frame, job_id) is False
    assert _still_there(processes) == {one}
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING


@pytest.mark.skipif(not shutil.which("zsh"), reason="needs zsh")
def test_a_shell_that_does_not_append_to_a_new_file_leaves_a_note(client, lab, worker):
    """zsh with `noclobber`, which somebody may have set for every shell."""
    lab.shell = "zsh"
    lab.changes += [_in_a_hurry, lambda script: f"setopt noclobber; {script}"]
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    (lab.own(job_id) / "cancel.tmp").touch()  # from a time without room
    lab.changes.append(_stuck(one))
    for _ in range(2):
        assert _stop(client, frame, job_id) is False
        assert _still_there(processes) == {one}
        [note] = (lab.own(job_id) / "cancel").read_text().splitlines()
        assert re.findall("[0-9]+", note.split(" ")[2]) == [str(one)]


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_many_sessions_do_not_need_many_lists(client, lab, worker):
    """Each list asks for every process of the host, and a refresh has 30 seconds."""
    frame = client.session()
    names = ("one", "two", "three", "four")
    command = " & ".join(f"{IN_A_SESSION}{worker(f'{name} s')}" for name in names)
    job_id, _processes = _started(client, lab, frame, f"{command}; true", *names)
    lab.changes.append(_cut_off)
    assert _stop(client, frame, job_id) is False
    lists = lab.home / "lists"
    counted = f'grep() {{ echo >> {lists}; command grep "$@"; }}; '
    lab.changes[-1] = lambda script: counted + script
    answer = _manager(client, frame).result({"job_id": job_id})
    assert "others of the job may still be running" in answer["reason"]
    # One shows whose the numbers are, and one what they lead to.
    assert len(lists.read_text()) == 2


def _another_accounts(*pids):
    """Nothing of these can be read, and they take no signal."""
    theirs = "|".join(f"{pid}|-{pid}" for pid in pids)
    refused = "echo 'kill: Operation not permitted' >&2; return 1"
    closed = _not_readable(*pids)
    return lambda script: (
        f'kill() {{ case "$2" in {theirs}) {refused} ;; esac; command kill "$@"; }}; '
        f"{closed(script)}"
    )


def test_a_stop_notes_which_start_of_the_machine_it_was(client, lab, worker):
    """Both systems have a number for that."""
    if lab.kind == "linux":
        proc = Path("/proc") if ON_LINUX else lab.bin / "proc"
        started = (proc / "sys/kernel/random/boot_id").read_text().strip()
        started += re.sub("[^0-9a-z]", "", os.readlink(proc / "self/ns/pid"))
    elif ON_LINUX:
        pytest.skip("needs a Mac")
    else:
        asked = ["sysctl", "-n", "kern.bootsessionuuid"]
        started = subprocess.run(asked, capture_output=True, text=True).stdout
    frame = client.session()
    job_id, _processes = _started(client, lab, frame, worker("one"), "one")
    lab.changes.append(_cut_off)
    assert _stop(client, frame, job_id) is False
    [note] = (lab.own(job_id) / "cancel").read_text().splitlines()
    assert started.strip()
    assert note.split(" ")[:2] == ["groups", started.strip()]


def _started_as(file):
    """What tells one start of the machine from the next is what is in `file`, with the
    list of processes behind it, as on Linux."""

    def change(script):
        told = f"boot=$(sed 's/$/pid1/' {file})"
        script, places = re.subn(r"boot=\$\([^)]*\)", lambda _: told, script)
        assert places == 1 or "cat > run.sh" not in script
        return script

    return change


@pytest.mark.parametrize("before, now", [("1a2b-01", ""), ("", "1a2b-01")])
def test_a_note_counts_if_the_machine_does_not_tell_its_start(
    client, lab, worker, tmp_path, before, now
):
    """Whether it was restarted in between is not known then."""
    machine = tmp_path / "started"
    machine.write_text(before)
    lab.changes.append(_started_as(machine))
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _stuck(one)]
    assert _stop(client, frame, job_id) is False
    assert _still_there(processes) == {one}

    machine.write_text(now)
    assert _stop(client, frame, job_id) is False


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
@pytest.mark.parametrize("when", ["at the submit", "later"])
def test_half_of_what_tells_a_start_of_the_machine_is_no_other_start(
    client, lab, worker, when
):
    """An account at its limit of processes may read the first half and not the second.
    The numbers of a job that ran seemed to be from before a restart, so it was given
    up, and ran on."""

    def half(script):
        script, places = re.subn(r"readlink \S+/self/ns/pid", "false", script)
        assert places == 1 or "cat > run.sh" not in script
        return script

    frame = client.session()
    if when == "at the submit":
        lab.changes.append(half)
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    lab.changes.append(half) if when == "later" else lab.changes.pop()
    task = _refresh(client, frame, job_id)[1]
    assert (task["status"], task.get("reason")) == (states.RUNNING, None)
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED


@pytest.mark.parametrize(
    "ended", ["all of it", "a part of it", "a group on record", "with the machine"]
)
def test_a_stop_leaves_no_number_that_may_be_somebody_elses(
    client, lab, worker, tmp_path, ended
):
    """What has ended gives its number back. Were another program asked about that,
    one of which nothing can be read, the job would stay open as long as it runs."""
    machine = tmp_path / "started"
    machine.write_text("1a2b-01\n")
    lab.changes.append(_started_as(machine))
    frame = client.session()
    command = " & ".join(f"{IN_A_SESSION}{worker(name)}" for name in ("one", "two"))
    job_id, processes = _started(client, lab, frame, f"{command}; true", "one", "two")
    here = lab.job_dir(job_id)
    one, free = (int((here / f"{name}.pid").read_text()) for name in ("one", "two"))
    if ended == "all of it":  # but the answer is lost
        broken = [lambda script: f"( {script}\n) >/dev/null 2>&1; exit 255"]
    elif ended == "a part of it":
        broken = [_in_a_hurry, _stuck(one)]
    else:
        broken = [_cut_off]
    if ended == "a group on record":
        free = int((lab.own(job_id) / "pgid").read_text().split()[1])
    lab.changes += broken
    assert _stop(client, frame, job_id) is False
    del lab.changes[-len(broken) :]
    if ended == "a part of it":
        os.kill(one, signal.SIGKILL)
    elif ended == "with the machine":
        assert re.search(rf"\b{free}\b", (lab.own(job_id) / "cancel").read_text())
        for pid in _still_there(processes):
            with contextlib.suppress(ProcessLookupError):  # it was on its way out
                os.kill(pid, signal.SIGKILL)
        machine.write_text("1a2b-02\n")
    _until(lambda: not _still_there(processes), "the job to go")

    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        note = lab.own(job_id) / "cancel"
        note.write_text(re.sub(rf"\b{free}\b", str(number), note.read_text()))
        if ended == "a group on record":
            assert f",{number}," in note.read_text()
            _given_the_number(client, lab, job_id, number)
        lab.changes += [_in_a_hurry, _another_accounts(*others)]
        assert _stop(client, frame, job_id) is True
        assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED


@pytest.mark.parametrize(
    "lab, before, hidden",
    [
        ("linux", "", _not_readable),
        ("linux", "", _not_listed),
        ("linux", IN_A_SESSION, _not_readable),
        pytest.param("mac", "", _not_readable, marks=MAC.marks),
        pytest.param("mac", IN_A_SESSION, _not_readable, marks=MAC.marks),
    ],
    indirect=["lab"],
    ids=[
        *("linux", "linux-hidepid", "linux-a session of its own"),
        *("mac", "mac-a session of its own"),
    ],
)
def test_what_a_job_runs_with_sudo_is_not_forgotten(
    client, lab, worker, before, hidden
):
    """No signal of this account ends it, and Linux says nothing about it but its
    numbers, or with hidepid not even those. The first stop had found it below the
    wrapper. The next one took it for somebody else's."""
    frame = client.session()
    command = f"{before}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _started_by_sudo(one, processes), hidden(one)]
    for _attempt in range(2):
        assert _stop(client, frame, job_id) is False
        assert _still_there(processes) == {one}
        _status, task = _refresh(client, frame, job_id)
        assert task["status"] == states.RUNNING
        assert "cancel could not be confirmed" in task["reason"]

    os.kill(one, signal.SIGKILL)
    assert _stop(client, frame, job_id) is True


def _takes_no_signal(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except ProcessLookupError:
        return False
    return False


@pytest.mark.skipif(not _takes_no_signal(1), reason="nobody else runs process 1 here")
@pytest.mark.parametrize(
    "shell", [*SHELLS, *(shell for shell in ("zsh", "ksh") if shutil.which(shell))]
)
def test_every_login_shell_tells_who_takes_no_signal(shell):
    """Each says it in words of its own. Signal 0 is sent to nobody."""
    from openai4s.compute.manager import _SSH_LOOK, _ssh_job_vars

    whom = " ".join(f"refuses {who} && echo {who};" for who in ("$$", 1, NO_PROCESS))
    script = f"{_ssh_job_vars('', '', '/nowhere')}{_SSH_LOOK}{whom} true"
    said = subprocess.run(
        [shell, "-c", script], stdout=subprocess.PIPE, text=True, check=True
    )
    assert said.stdout == "1\n"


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
path, *goes_on = sys.argv[1:]
here, name = os.path.split(path)
asked = []

def file(name):
    return os.path.join(here, name)

def until(there):
    end = time.monotonic() + 60
    while not there() and time.monotonic() < end:
        time.sleep(0.01)

if name == "one":
    signal.signal(signal.SIGTERM, lambda *_: asked.append(not goes_on))
else:
    until(lambda: os.getppid() != int(open(file("one.pid")).read()))
with open(file(name + ".tmp"), "w") as mine:
    mine.write(str(os.getpid()))
os.rename(file(name + ".tmp"), file(name + ".pid"))
if name == "one":
    until(lambda: any(asked) or os.path.exists(file("go")))
    again = [sys.executable, "-IS", sys.argv[0], file("two"), *goes_on]
    subprocess.Popen(again, process_group=0)
else:
    until(lambda: not goes_on and os.path.exists(file("seen")))
    open(file("finished"), "w").close()
"""


#: Where the two scripts ask whether anything is left of the job.
QUESTIONS = {
    "refresh": r"(?=if running;)",
    "at first": r"(?m)^(?=look \|\| )",
    "asking": r"(?=look TERM)",
    "waiting": r"(?=for _ in 1 2 3 4)",
    "killing": r"(?=look KILL)",
    "at last": r"(?<=done\n)(?=look)",
}


def _hands_over(here, question):
    """The list takes the names first and looks at each process afterwards. So one
    is missing that starts in between, once its parent has ended too. The next list
    has it. The change makes that happen to the first list that is read for this
    question, and it leaves `seen` only two lists later: a stop that ends before
    that has missed `two`."""

    def change(script):
        counted = f"[ -f {here}/lists ] || : > {here}/lists; "
        script, places = re.subn(QUESTIONS[question], counted, script, count=1)
        assert places, f"nothing is asked {question}"
        return (
            f"grep() {{ list=0; [ ! -f {here}/lists ] || "
            f"{{ echo >> {here}/lists; list=$(($(wc -l < {here}/lists))); }}; "
            f"case $list in 1) touch {here}/go; "
            f"until [ -s {here}/two.pid ]; do command sleep 0.01; done; "
            f'command grep "$@" | command grep -av "/$(cat {here}/two.pid)/stat:" ;; '
            f'3) command grep "$@"; touch {here}/seen ;; '
            f'*) command grep "$@" ;; esac; }}; {script}'
        )

    return change


@pytest.fixture
def hands_over(tmp_path):
    program = tmp_path / "hands_over.py"
    program.write_text(HANDS_OVER)
    return f"{sys.executable} -IS {program} one"


def _without_a_trace(command: str) -> str:
    """The same, but only what the stop has seen tells that it belongs to the job."""
    command = command.replace(" one", ' "$here"/one')
    return f'here="$PWD"; cd /; {command} >/dev/null 2>&1'


@pytest.mark.parametrize("traces", [True, False])
@pytest.mark.parametrize("before", ["", IN_A_SESSION], ids=["job", "child"])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_what_a_job_starts_when_it_is_asked_is_left_to_finish(
    client, lab, hands_over, before, traces
):
    """A copy of its results, for instance. The first list after the signal does not
    have it, and nothing but a session, the job's or one that it made, leads there."""
    frame = client.session()
    command = f"{before}{hands_over}"
    if not traces:
        command = _without_a_trace(f"{before}env -i {hands_over}")
    command = f"{command}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    here = lab.job_dir(job_id)
    lab.changes += [
        lambda script: script.replace("sleep 1", "sleep 0.3"),
        _hands_over(here, "waiting"),
    ]

    assert _stop(client, frame, job_id) is True

    assert (here / "finished").exists(), "the copy was still at work"
    assert _still_there({*processes, int((here / "two.pid").read_text())}) == set()


def _only_one_left(client, lab, frame, command) -> str:
    """A job of which nothing but `one` is there, in the group on the record."""
    job_id, processes = _started(client, lab, frame, f"{command}; true", "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    for pid in processes - {one}:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, signal.SIGKILL)
    _until(lambda: _still_there(processes) == {one}, "the rest of the job to go")
    return job_id


@pytest.mark.parametrize(
    "question", ["at first", "asking", "waiting", "killing", "at last"]
)
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_one_list_that_shows_nothing_is_not_believed(client, lab, hands_over, question):
    """Each question whether anything is left is asked twice."""
    frame = client.session()
    job_id = _only_one_left(client, lab, frame, f"{hands_over} goes_on")
    here = lab.job_dir(job_id)
    lab.changes += [_in_a_hurry, _hands_over(here, question)]
    confirmed = question != "at last"
    if not confirmed:
        no_kill = 'kill() { [ "$1" = -KILL ] || command kill "$@"; }; '
        lab.changes.append(lambda script: no_kill + script)

    assert _stop(client, frame, job_id) is confirmed

    two = int((here / "two.pid").read_text())
    assert _still_there({two}) == (set() if confirmed else {two})


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_list_that_shows_another_process_is_not_believed_either(
    client, lab, worker, hands_over
):
    """It has one that still saves its work, and misses the only one of a session."""
    frame = client.session()
    last = _without_a_trace(f"{IN_A_SESSION}env -i {hands_over} goes_on")
    command = f"{worker('other stubborn')} & {last}; true"
    job_id, processes = _started(client, lab, frame, command, "one", "other")
    here = lab.job_dir(job_id)
    lab.changes += [_in_a_hurry, _hands_over(here, "waiting")]

    assert _stop(client, frame, job_id) is True

    two = int((here / "two.pid").read_text())
    assert _still_there({*processes, two}) == set()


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
    _exit_code_arrives(lab, job_id, 0)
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
    if "script" in who:
        command = f"mark=_o4s_pg=; {command.replace('exec ', '')}; true"
    leader = lab._popen(["bash", "-c", command], cwd=folder, start_new_session=True)
    try:
        for name in ("member", "leader"):
            _until((folder / f"{name}.pid").exists, f"the {name} to start")
        member = int((folder / "member.pid").read_text())
        both = {leader.pid, member, int((folder / "leader.pid").read_text())}
        lab.seen |= both
        yield (member if "member" in who else leader.pid), both
    finally:
        leader.kill()
        leader.wait(timeout=10)


WHO = pytest.mark.parametrize(
    "who",
    [
        *("a zombie", "the leader of a group", "a member of a group"),
        # Its command has the word in it that the wrapper is known by.
        "a shell with a script like the stop",
    ],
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


def _nameless(script: str) -> str:
    """The wrapper of 1.0.4 and earlier does not say which job it is of."""
    return re.sub(r"_o4s_pg=job-\w+; ", "", script)


#: How to tell whose a wrapper is: by the name in its command line, or else by the
#: directory that it works in. macOS does not show that. There, the group of a wrapper
#: has another number, that of a login shell that has ended. A wrapper in a group with
#: the job's number is another job's if its own number is not the job's, name or not.
TOLD_APART = pytest.mark.parametrize(
    "lab, named, numbers",
    [
        pytest.param("linux", True, ["pid"], id="linux"),
        pytest.param("linux", False, ["pid"], id="linux-nameless"),
        pytest.param("mac", True, ["pid"], id="mac-pid", marks=MAC.marks),
        pytest.param("mac", True, ["pgid"], id="mac-group", marks=MAC.marks),
        pytest.param("mac", True, ["pid", "pgid"], id="mac-both", marks=MAC.marks),
        pytest.param("mac", False, ["pgid"], id="mac-nameless", marks=MAC.marks),
    ],
    indirect=["lab"],
)


@pytest.mark.parametrize("how", ["refresh", "cancel"])
@TOLD_APART
def test_a_finished_job_is_not_taken_for_another_that_has_its_number(
    client, lab, worker, named, numbers, how
):
    lab.changes += [] if named else [_nameless]
    frame = client.session()
    over = _ended(client, lab, frame, "echo 42 > answer.txt")
    other, others = _started(client, lab, frame, worker("one"), "one")
    today = client.store.get_compute_job(other)
    _given_the_number(client, lab, over, *(today[number] for number in numbers))
    if how == "refresh":
        assert _says(client, frame, over) == (states.SUCCEEDED, False)
    else:
        status, body = _cancel(client, frame, over)
        assert (status, body["task"]["status"]) == (409, states.SUCCEEDED)
    assert _still_there(others) == others
    assert _says(client, frame, other) == (states.RUNNING, False)


@pytest.mark.parametrize("how", ["cancel", "close"])
@with_and_without_a_deadline
@TOLD_APART
def test_a_stop_leaves_the_job_alone_that_has_the_number_now(
    client, lab, worker, named, numbers, spec, how
):
    """It was stopped in the place of one that was gone already."""
    lab.changes += [] if named else [_nameless]
    frame = client.session()
    gone, processes = _started(client, lab, frame, worker("one"), "one", **spec)
    _killed_by_hand(client, lab, gone, processes)
    other, others = _started(client, lab, frame, worker("two"), "two", **spec)
    today = client.store.get_compute_job(other)
    _given_the_number(client, lab, gone, *(today[number] for number in numbers))

    assert _says(client, frame, gone) == (states.RUNNING, True)
    if how == "cancel":
        assert _cancel(client, frame, gone)[0] == 409
    else:
        spec = {"provider": "ssh:lab", "job_ids": [gone]}
        [ended] = _manager(client, frame).close(spec)["already_terminal"]
        assert ended["job_id"] == gone
    assert client.store.get_compute_job(gone)["termination_reason"] == "no_exit_code"

    assert _still_there(others) == others
    assert not (lab.job_dir(other) / "two.asked").exists()
    assert _says(client, frame, other) == (states.RUNNING, False)


@pytest.mark.parametrize(
    "where, answer",
    [
        ("on record", (409, states.FAILED)),
        ("in the note of an earlier stop", (200, states.CANCELLED)),
    ],
    ids=["on record", "in the note of an earlier stop"],
)
def test_a_stop_leaves_a_group_alone_that_another_job_has_made(
    client, lab, worker, where, answer
):
    """Its first process has ended, so its number is nobody's own. The others there
    descend from the wrapper of that job."""
    frame = client.session()
    gone, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, gone, processes)
    command = f"set -m; true | {worker('two')}; true"
    other, others = _started(client, lab, frame, command, "two")
    group = os.getpgid(int((lab.job_dir(other) / "two.pid").read_text()))
    assert group not in others | {int(client.store.get_compute_job(other)["pgid"])}
    if where == "on record":
        _given_the_number(client, lab, gone, group)
    else:
        (lab.own(gone) / "cancel").write_text(f"groups  -,{group}\n")
    lab.changes.append(_in_a_hurry)

    status, body = _cancel(client, frame, gone)
    assert (status, body["task"]["status"]) == answer

    assert _still_there(others) == others
    assert not (lab.job_dir(other) / "two.asked").exists()
    assert _says(client, frame, other) == (states.RUNNING, False)


def test_a_shell_that_outlives_its_wrapper_is_not_another_jobs(client, lab):
    """The wrapper has forked it, so it has the same command line."""
    last = "$(date +%s) - _o4s_t0"
    waits = "touch forked; until [ -e go ]; do sleep 0.02; done; "
    lab.changes.insert(
        0, lambda script: script.replace(last, last.replace("date", f"{waits}date"))
    )
    frame = client.session()
    job_id = _submit(client, frame, "true")
    _until((lab.job_dir(job_id) / "forked").exists, "the command to end")
    wrapper = int(client.store.get_compute_job(job_id)["pid"])
    [shell] = [pid for pid, (up, _state) in _table().items() if up == wrapper]
    lab.seen.add(shell)
    os.kill(wrapper, signal.SIGKILL)
    _until(lambda: not _still_there({wrapper}), "the wrapper to go")

    assert _says(client, frame, job_id) == (states.RUNNING, False)
    assert _stop(client, frame, job_id) is True
    assert _still_there({shell}) == set()


@pytest.mark.parametrize("named", [True, False])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_wrapper_that_nobody_may_read_is_still_the_jobs(client, lab, worker, named):
    """Not to know whose it is does not make it somebody else's."""
    lab.changes += [] if named else [_nameless]
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    wrapper = client.store.get_compute_job(job_id)["pid"]
    # Its work is out of sight, so that nothing else vouches for the job.
    one = (lab.job_dir(job_id) / "one.pid").read_text()
    lab.changes += [_not_readable(wrapper), _not_listed(one)]
    assert _says(client, frame, job_id) == (states.RUNNING, False)
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


@pytest.mark.parametrize("named", [True, False])
def test_a_number_that_a_wrapper_of_another_account_has_now(client, lab, worker, named):
    """Its command begins like that of this job, and where it works cannot be read.
    But no signal would reach it, and the wrapper of the job was of this account."""
    lab.changes += [] if named else [_nameless]
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    other, theirs = _started(client, lab, frame, worker("one"), "one")
    number = client.store.get_compute_job(other)["pid"]
    _given_the_number(client, lab, job_id, number)
    lab.changes += [_in_a_hurry, _another_accounts(*theirs)]
    assert _says(client, frame, job_id) == (states.RUNNING, True)
    assert _cancel(client, frame, job_id)[0] == 409
    assert _still_there(theirs) == theirs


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


#: The mv(1) that puts the exit code in place, on a file server that takes its time.
SLOW_MV = """
import os, sys, time
if sys.argv[-1].endswith("/rc"):
    open("renaming", "w").close()
    while not os.path.exists("go"):
        time.sleep(0.01)
os.execv("/bin/mv", sys.argv)
"""


@pytest.mark.parametrize("ends", ["afterwards", "during the look"])
def test_a_job_is_not_called_lost_in_its_last_moment(client, lab, ends):
    """bash 5.1 and later does the last command of the wrapper without a process of
    its own. The number is that of `mv` then, and the exit code is not there yet."""
    lab.install("mv", SLOW_MV)
    last = """mv -f "$_o4s_own/rc.tmp" "$_o4s_own/rc"'"""
    lab.changes.insert(0, lambda script: script.replace(last, f"exec {last}"))
    frame = client.session()
    job_id = _submit(client, frame, "echo 42 > answer.txt")
    here = lab.job_dir(job_id)
    _until((here / "renaming").exists, "the wrapper to come to its end")
    wrapper = int(client.store.get_compute_job(job_id)["pid"])
    rc = lab.own(job_id) / "rc"
    assert _still_there({wrapper}) and not rc.exists()
    if ends == "afterwards":
        assert _says(client, frame, job_id) == (states.RUNNING, False)
        (here / "go").touch()
        _until(rc.exists, "the exit code")
    else:
        ended = f"touch {here}/go; until [ -f {rc} ]; do sleep 0.01; done"
        lab.changes.append(
            lambda script: (
                f'ps() {{ [ "$1" != -A ] || {{ {ended}; }}; command ps "$@"; }}; '
                f'grep() {{ {ended}; command grep "$@"; }}; {script}'
            )
        )
    assert _says(client, frame, job_id) == (states.SUCCEEDED, False)


@needs_timeout
@pytest.mark.parametrize(
    "start, command",
    [
        (_started_by_1_0_4, "{one}; true"),
        (_started, "timeout 600 {one}; true"),
        (_started, "cd /; timeout 600 {one}; true"),
        (_started, "cd /; timeout 600 {one} >/dev/null 2>&1; true"),
        (_started, "cd /; cd tmp; timeout 600 {one} >/dev/null 2>&1; true"),
        (_started, 'cd /; env -i "$(command -v timeout)" 600 {one}; true'),
        (_started, "cd /; set -m; {one} & wait"),
    ],
    ids=[
        *("the deadline of 1.0.4", "a timeout of its own", "works elsewhere"),
        *("writes elsewhere", "went twice", "no environment", "job control"),
    ],
)
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_job_is_not_called_lost_while_a_stop_would_find_its_work(
    client, lab, worker, start, command
):
    """The deadline of 1.0.4, and what a command makes, are groups that no record
    names. Somebody who reads that nothing is left submits the job once more."""
    frame = client.session()
    command = 'here="$PWD"; ' + command.format(one=worker('"$here"/one'))
    spec = {} if start is _started else {"timeout_seconds": 600}
    job_id, processes = start(client, lab, frame, command, "one", **spec)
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
def test_a_process_that_hangs_is_not_asked_for_its_environment(client, lab, worker):
    """Who reads that waits as long as the process holds its memory, as `ps` does.
    The directory that it works in is told at once."""
    frame = client.session()
    job_id = _only_one_left(client, lab, frame, worker("one"))
    here = lab.job_dir(job_id)
    waits = f'case "$1" in */environ) touch {here}/waits; return 1 ;; esac'
    lab.changes.append(
        lambda script: f'cat() {{ {waits}; command cat "$@"; }}; {script}'
    )
    assert _says(client, frame, job_id) == (states.RUNNING, False)
    assert not (here / "waits").exists()


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_refresh_does_not_believe_one_list_that_shows_nothing(
    client, lab, hands_over
):
    frame = client.session()
    job_id = _only_one_left(client, lab, frame, f"{hands_over} goes_on")
    lab.changes.append(_hands_over(lab.job_dir(job_id), "refresh"))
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
    noted = client.store.get_compute_job(job_id)["reason"]
    assert "gave no usable answer" in noted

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
        (lab.own(job_id) / "pgid").write_text(f"{number} {number} {number}")

        status, body = _cancel(client, frame, job_id)

        assert status == 409, body
        assert body["task"]["status"] == states.FAILED
        assert body["task"]["termination_reason"] == "no_exit_code"
        assert _still_there({somebody.pid, child}) == {somebody.pid, child}
        assert not list(tmp_path.glob("*.asked"))
    finally:
        somebody.kill()
        somebody.wait(timeout=10)


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_of_a_program_that_shows_no_command(client, lab, worker, tmp_path):
    """Some blank it out. That must not make a program pass for the wrapper."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        _given_the_number(client, lab, job_id, number)
        lab.changes += [_in_a_hurry, _not_readable(number, files=("cmdline",))]
        assert _says(client, frame, job_id) == (states.RUNNING, True)
        assert _cancel(client, frame, job_id)[0] == 409
        assert _still_there(others) == others
        assert not list(tmp_path.glob("*.asked"))


@pytest.mark.parametrize("hidden", [_not_readable, _not_listed])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_that_another_account_has_now(client, lab, worker, tmp_path, hidden):
    """Its processes cannot be read either, or with hidepid are not in the list. But
    no signal would reach them, and all that led a group of the job was of this
    account."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        _given_the_number(client, lab, job_id, number)
        theirs = "|".join(f"{pid}|-{pid}" for pid in others)
        refused = "echo 'kill: Operation not permitted' >&2; return 1"
        no_signal = f'case "$2" in {theirs}) {refused} ;; esac'
        lab.changes += [
            _in_a_hurry,
            hidden(*others),
            lambda script: f'kill() {{ {no_signal}; command kill "$@"; }}; {script}',
        ]
        assert _says(client, frame, job_id) == (states.RUNNING, True)
        assert _cancel(client, frame, job_id)[0] == 409


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_who_has_the_number_answers_for_its_group(client, lab, worker, tmp_path):
    """Nobody gets a number as long as a group has it. So a process that has it now,
    and nothing to do with the job, is proof that the whole group is not the job's,
    a shell that `newgrp` has opened there included."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        _given_the_number(client, lab, job_id, number)
        lab.changes += [_in_a_hurry, _not_readable(*others - {number})]
        assert _says(client, frame, job_id) == (states.RUNNING, True)
        assert _cancel(client, frame, job_id)[0] == 409
        assert _still_there(others) == others


@pytest.mark.parametrize("exit_code", [None, 7])
@pytest.mark.parametrize("hidden", [_not_listed, _not_readable])
@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_that_a_hidden_group_has_now(
    client, lab, worker, tmp_path, hidden, exit_code
):
    """A shell that `newgrp` has opened. With hidepid it is not in the list, and
    without that nobody may read more of it. So whose it is cannot be told. It is
    left alone, and nobody says that the job is over before the shell has gone,
    unless the job has left an exit code."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        _given_the_number(client, lab, job_id, number)
        lab.changes += [_in_a_hurry, hidden(*others)]
        assert _says(client, frame, job_id) == (states.RUNNING, False)
        with pytest.raises(ComputeError, match=f"whose process group {number} is;"):
            _manager(client, frame).cancel({"job_id": job_id})
        assert _stop(client, frame, job_id) is False
        assert _still_there(others) == others
        assert not list(tmp_path.glob("*.asked"))
        if exit_code is None:
            for pid in others:
                os.kill(pid, signal.SIGKILL)
            os.waitpid(number, 0)
        else:
            _exit_code_arrives(lab, job_id, exit_code)

        status, body = _cancel(client, frame, job_id)

        assert status == 409, body
        assert body["task"]["status"] == states.FAILED
        assert body["task"].get("exit_code") == exit_code
        assert not list(tmp_path.glob("*.asked"))


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_hidden_group_that_ends_while_the_stop_waits(client, lab, worker, tmp_path):
    """Whoever it was, nothing is left of the job then."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    with _somebody_else(lab, worker, tmp_path, "the leader") as (number, others):
        _given_the_number(client, lab, job_id, number)
        ends = f"command kill -KILL {' '.join(map(str, others))} 2>/dev/null"
        lab.changes += [
            _not_readable(*others),
            lambda script: f"sleep() {{ {ends}; command sleep 0.05; }}; {script}",
        ]
        status, body = _cancel(client, frame, job_id)
        assert status == 409, body
        assert body["task"]["termination_reason"] == "no_exit_code"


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


#: The same without a terminal, as in `ssh lab 'nohup ... &'`: there the shell gives
#: no group of its own to what it starts.
LOGS_OUT_OF_SSH = LOGS_OUT.replace("    os.setpgid(0, 0)\n", "")


def _logged_out(lab, worker, folder, logs_out, *names) -> tuple[int, list[int]]:
    """The number of a login that has ended, and the programs that it has left."""
    programs = f"{' & '.join(map(worker, names))} & wait"
    login = [sys.executable, "-IS", "-c", logs_out, "/bin/sh", "-c", programs]
    said = subprocess.run(login, cwd=folder, stdout=subprocess.PIPE, text=True)
    session = int(said.stdout)
    files = [folder / f"{name}.pid" for name in names]
    _until(lambda: all(file.exists() for file in files), "the programs to start")
    left = [int(file.read_text()) for file in files]
    lab.seen.update(left)
    _until(lambda: not _still_there({session}), "the login shell to go")
    assert {os.getsid(pid) for pid in left} == {session}
    assert (os.getpgid(left[0]) == session) == (logs_out is LOGS_OUT_OF_SSH)
    return session, left


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
@pytest.mark.parametrize("logs_out", [LOGS_OUT, LOGS_OUT_OF_SSH], ids=["tty", "ssh"])
def test_a_number_that_somebody_has_left_who_logged_out(
    client, lab, worker, tmp_path, ask, logs_out
):
    """No process has it any more, and what was started there runs on."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    session, [train] = _logged_out(lab, worker, tmp_path, logs_out, "train")
    _given_the_number(client, lab, job_id, session)

    status, answer = ask(client, frame, job_id)

    assert _still_there({train}) == {train}
    assert not (tmp_path / "train.asked").exists()
    if ask is _refresh:
        assert (status, answer["status"]) == (200, states.RUNNING)
        assert "none of the processes" in answer["reason"]
    else:
        assert status == 409, answer
        assert answer["task"]["termination_reason"] == "no_exit_code"


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_of_several_processes_that_nobody_can_read(
    client, lab, worker, tmp_path
):
    """The one that led them has gone, so each is asked. The answer has it once."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    left = _logged_out(lab, worker, tmp_path, LOGS_OUT_OF_SSH, "train", "watch")
    session, programs = left
    _given_the_number(client, lab, job_id, session)
    lab.changes += [_in_a_hurry, _not_readable(*programs)]

    with pytest.raises(ComputeError, match=f"whose process group {session} is;"):
        _manager(client, frame).cancel({"job_id": job_id})

    assert _still_there(programs) == set(programs)
    assert not list(tmp_path.glob("*.asked"))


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
    numbers = [(lab.own(job) / "pgid").read_text().split() for job in (ours, other)]
    assert [len(three) for three in numbers] == [3, 3]
    (lab.own(ours) / "pgid").write_text(" ".join(numbers[0][:2] + numbers[1][2:]))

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


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_a_number_of_a_process_that_ends_during_the_look(client, lab, worker):
    """It was in the list, and has gone when it is asked where it works. That is not
    the same as one that does not say."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    wrapper = client.store.get_compute_job(job_id)["pid"]
    lab.changes.append(_listed_too(wrapper, "somebody", "S", 1, wrapper))
    assert _says(client, frame, job_id) == (states.RUNNING, True)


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
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    left = int((lab.job_dir(job_id) / "left.pid").read_text())
    lab.seen.add(left)
    assert _still_there({left})

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["status"] == states.SUCCEEDED
    assert body["task"]["exit_code"] == 0
    assert _still_there({left}) == set()
    _asked_once(lab, job_id, "left")


def test_what_a_stop_leaves_beside_the_files_of_a_job_is_not_collected(
    client, lab, worker
):
    """Its note, and the new one that it could not write. A full disk does not change
    what it answers either: bash 3.2 says later what it could not write."""
    frame = client.session()
    command = (
        f"echo 42 > answer.txt; {worker('left')} >/dev/null 2>&1 & "
        "while [ ! -f left.pid ]; do sleep 0.02; done"
    )
    job_id = _submit(client, frame, command)
    own = lab.own(job_id)
    _until((own / "rc").exists, "the job to end")
    lab.changes.append(_on_a_full_disk)

    assert _cancel(client, frame, job_id)[0] == 409

    assert (own / "cancel").exists() and (own / "cancel.tmp").exists()
    collected = _collected(client, frame, job_id)
    assert [name for name in collected if not name.startswith("left")] == [
        "answer.txt",
        "stderr.log",
        "stdout.log",
    ]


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
    job_dir, own = lab.job_dir(job_id), lab.own(job_id)
    _until((own / "rc").exists, "the job to end")

    for file in (own / "rc", job_dir / ".rc"):  # 1.0.4 looks for the second
        assert file.read_text() == str(exit_code)
    for file in (own / "timeout", job_dir / ".timeout"):
        assert file.exists() == (ended_as == states.TIMED_OUT)
    if ended_as == states.TIMED_OUT:
        one = int((job_dir / "one.pid").read_text())
        _until(lambda: not _still_there({one}), "the worker to go")

    status, body = _cancel(client, frame, job_id)
    assert status == 409, body
    assert body["task"]["status"] == ended_as
    assert body["task"]["exit_code"] == exit_code
    assert _refresh(client, frame, job_id)[1]["status"] == ended_as
