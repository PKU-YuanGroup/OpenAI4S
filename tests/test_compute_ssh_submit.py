"""An ssh submit that breaks off on its way, and the job that it may leave behind.

Whether a job was started is known to its host. The connection to that can break at
any moment, and the record then said something that nobody knew:

  * a connection that broke after the job had started was recorded as "the host refused
    this job". Submitted again, as it was told to be, the work ran twice;
  * a submit that nobody answered, or whose daemon had ended before the answer came,
    left a row that no refresh and no cancel could ever settle. It held a slot;
  * what the host has to know about a job was in the directory that the command works
    in. So a job that had written a `.rc` of its own, or had brought the directory of
    the job that it goes on from, was stopped and recorded as `succeeded`. One that had
    emptied its directory was not found again once its submit had got no answer;
  * a host name can lead to several login nodes that share a home directory. A stop on
    another one than the job's found no process, and recorded that the job was gone;
  * a job whose files had not arrived could not be given up when its host was gone.

A submit now sends the job only after the host has said that it is ready. So whatever
goes wrong before that has started nothing. And what goes wrong later is looked up on
the host by the next refresh or stop.

The machines are those of `test_compute_stop_whole_job`: a real shell with a home
directory of its own, of either kind.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.compute import manager as compute_manager
from openai4s.compute import states
from openai4s.compute.manager import ComputeError, ComputeManager
from tests import test_compute_stop_whole_job as stop_tests
from tests.test_compute_cancel_ended_job import (
    SHELLS,
    _collected,
    _ended,
    _has_words,
    _refresh,
    _submit,
    _until,
    _vanished,
    needs_timeout,
)
from tests.test_compute_host_answers import (
    PRIVATE,
    SSH_SAYS,
    _files_waiting,
    _refused,
    _says,
    _something_else,
    _timed_out,
)
from tests.test_compute_refresh_ended_job import THREE_FILES, _says_that_nobody_knows
from tests.test_compute_stop_whole_job import (
    IN_A_SESSION,
    LOGS_OUT_OF_SSH,
    _given_the_number,
    _in_a_hurry,
    _killed_by_hand,
    _logged_out,
    _manager,
    _not_listed,
    _not_readable,
    _started,
    _started_as,
    _started_by_1_0_4,
    _still_there,
    _stop,
    _stuck,
)
from tests.test_compute_task_centre import _cancel

# The machines are stand-ins, so what the routes answer here is not evidence for the
# captured response contract.
pytestmark = pytest.mark.stubbed_backend

lab, client, worker = stop_tests.lab, stop_tests.client, stop_tests.worker

EITHER_STOP = pytest.mark.parametrize("how", ["cancel", "close"])
EVERY_SHELL = [*SHELLS, *(shell for shell in ("zsh", "ksh") if shutil.which(shell))]


# --------------------------------------------------------------------------
# a connection that can break
# --------------------------------------------------------------------------


class _Timer(threading.Timer):
    """The deadline of an ssh command, which can pass when a test says so."""

    started: list = []

    def start(self):
        self.started.append(self)
        super().start()

    def fire(self):
        self.cancel()
        self.function(*self.args, **self.kwargs)


@pytest.fixture(autouse=True)
def _timers(monkeypatch):
    monkeypatch.setattr(_Timer, "started", [])
    monkeypatch.setattr(compute_manager.threading, "Timer", _Timer)


class _Line:
    """An ssh to a host that goes on by itself when the connection is gone, and finds
    the end of its input, as it does behind sshd.

    No line that the host prints from `until` on arrives here. Then the connection
    breaks, or, if `silent`, nothing comes any more before the time is over.
    """

    def __init__(self, host, until=None, silent=False, returncode=255):
        self.host, self.returncode = host, None
        #: What has left this computer.
        self.sent = b""
        self.stdin, self.stderr = self, io.BytesIO(b"client_loop: Broken pipe\r\n")
        here, there = os.pipe()
        self.stdout = open(here, "rb")
        self._over = threading.Event()
        threads = len(_Timer.started)

        def carry():
            with open(there, "wb", buffering=0) as arrives:
                for line in host.stdout:
                    if until is not None and until in line:
                        break
                    arrives.write(line)
                if silent:
                    _until(lambda: len(_Timer.started) > threads, "the deadline")
                    _Timer.started[-1].fire()
                else:
                    self.returncode = returncode
            self.close()
            self._over.set()

        threading.Thread(target=carry, daemon=True).start()

    def write(self, text):
        self.sent += text
        self.host.stdin.write(text)

    def close(self):
        with contextlib.suppress(OSError):
            self.host.stdin.close()

    def kill(self):
        self.returncode = -9

    def wait(self, timeout=None):
        assert self._over.wait(30)
        return self.returncode


def _is_submit(script: str) -> bool:
    return "cat > run.sh" in script


class _DaemonEnds(BaseException):
    """What nothing in the daemon can handle any more."""


def _lost(client, lab, frame, command, how="hangs", **spec) -> str:
    """Submit a job whose acknowledgement does not arrive, although it was started."""

    def lose(script, run):
        assert _is_submit(script)
        if how == "the daemon ends":
            run().communicate(command.encode())
            raise _DaemonEnds
        ends = -signal.SIGTERM if how == "is killed" else 255
        return _Line(run(), b"OPENAI4S_JOB", how == "hangs", ends)

    lab.answer = lose
    manager = _manager(client, frame)
    known = {row["job_id"] for row in client.store.list_compute_jobs()}
    with pytest.raises((ComputeError, _DaemonEnds)) as error:
        manager.submit({"provider": "ssh:lab", "command": command, **spec})
    lab.answer = lambda script, run: None
    rows = {row["job_id"]: row for row in client.store.list_compute_jobs()}
    [job_id] = rows.keys() - known
    if how == "the daemon ends":
        assert rows[job_id]["status"] == states.STAGING
    else:
        assert error.value.error_kind == "unknown_state"
        assert error.value.indeterminate is True
        assert job_id in str(error.value) and "cat > run.sh" not in str(error.value)
        assert rows[job_id]["status"] == states.UNKNOWN
        assert _has_words(rows[job_id]["reason"])
    return job_id


@pytest.fixture
def later(monkeypatch):
    """A few minutes later: no submit of before is still under way."""
    now = compute_manager._now_ms
    monkeypatch.setattr(compute_manager, "_now_ms", lambda: now() + 180_000)


LOST = pytest.mark.parametrize(
    "lost", ["breaks", "hangs", "is killed", "the daemon ends"]
)


def test_a_poll_finds_a_job_whose_submit_got_no_answer(client, lab, later, worker):
    """Its numbers are on the host alone. Without them the agent hears that nothing is
    left of it."""
    frame = client.session()
    job_id = _lost(client, lab, frame, worker("one"), "breaks")
    pid = lab.job_dir(job_id) / "one.pid"
    _until(pid.exists, "the job to start")
    lab.seen.add(int(pid.read_text()))
    answer = _manager(client, frame).result({"job_id": job_id})
    assert (answer["status"], answer.get("reason")) == (states.RUNNING, None)
    assert _stop(client, frame, job_id) is True


@LOST
def test_a_job_whose_submit_got_no_answer_is_found_by_a_refresh(
    client, lab, later, lost
):
    """It was recorded as refused, or could be neither refreshed nor cancelled."""
    frame = client.session()
    command = "echo once >> log.txt; sleep 600"
    job_id = _lost(client, lab, frame, command, lost, idempotency_key="the one run")
    here = lab.job_dir(job_id)
    _until((here / "log.txt").exists, "the job to start")
    numbers = (lab.own(job_id) / "pgid").read_text().split()

    status, task = _refresh(client, frame, job_id)

    assert (status, task["status"], task["live"]) == (200, states.RUNNING, True)
    assert "reason" not in task
    row = client.store.get_compute_job(job_id)
    assert [row["pid"], row["pgid"]] == numbers[:2]
    assert (row["alias"], row["termination_reason"]) == ("lab", None)
    # Whoever tries again under the same key does not start it twice.
    with pytest.raises(ComputeError, match=job_id):
        _submit(client, frame, command, idempotency_key="the one run")

    assert _stop(client, frame, job_id) is True
    assert _still_there({int(row["pid"])}) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED
    assert (here / "log.txt").read_text() == "once\n"


@LOST
@EITHER_STOP
def test_a_job_whose_submit_got_no_answer_can_be_stopped(
    client, lab, worker, later, lost, how
):
    """Without a refresh before. The numbers of the job are on its host."""
    frame = client.session()
    job_id = _lost(client, lab, frame, worker("one"), lost)
    _until((lab.job_dir(job_id) / "one.pid").exists, "the job to start")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())

    assert _stop(client, frame, job_id, how) is True

    assert _still_there({one}) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED


def test_a_submit_that_was_confirmed_later_is_no_reason_any_more(client, lab, later):
    frame = client.session()
    job_id = _lost(client, lab, frame, "sleep 600", "breaks")
    assert _refresh(client, frame, job_id)[1]["status"] == states.RUNNING
    assert _stop(client, frame, job_id, "close") is True
    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["reason"]) == (states.CANCELLED, "")


@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
def test_a_job_whose_submit_got_no_answer_is_collected_when_it_has_ended(
    client, lab, later, ask
):
    frame = client.session()
    job_id = _lost(client, lab, frame, "echo 42 > answer.txt; exit 3")
    _until((lab.own(job_id) / "rc").exists, "the job to end")

    status, body = ask(client, frame, job_id)

    task = body.get("task", body)
    assert status == (200 if ask is _refresh else 409), body
    assert (task["status"], task["exit_code"]) == (states.FAILED, 3)
    assert "reason" not in task
    assert _collected(client, frame, job_id) == THREE_FILES


@LOST
def test_a_job_whose_submit_got_no_answer_is_lost_like_any_other(
    client, lab, later, lost
):
    """Somebody had killed it. The record went on with what it said about its submit."""
    frame = client.session()
    command = "echo half > partial.txt; sleep 600"
    job_id = _lost(client, lab, frame, command, lost)
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    wrapper, group = map(int, (lab.own(job_id) / "pgid").read_text().split()[:2])
    os.killpg(group, signal.SIGKILL)
    _until(lambda: not _still_there({wrapper}), "the job's processes to go")
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (409, states.FAILED)
    assert body["task"]["termination_reason"] == states.REASON_NO_EXIT_CODE


@pytest.mark.parametrize("release", ["this one", "1.0.4"])
def test_a_stop_finds_out_that_an_unconfirmed_job_had_been_killed(
    client, lab, later, release
):
    """With no refresh before it, it has to look for the numbers of the job itself.
    Without any it would say that it had kept the job from starting."""
    frame = client.session()
    command = "echo half > partial.txt; sleep 600"
    if release == "1.0.4":
        job_id, _processes = _started_by_1_0_4(client, lab, frame, command)
        numbers = lab.job_dir(job_id) / ".pgid"
        client.store.update_compute_job(
            job_id,
            pid=None,
            pgid=None,
            status=states.UNKNOWN,
            termination_reason=states.REASON_SUBMIT_INDETERMINATE,
        )
    else:
        job_id = _lost(client, lab, frame, command, "breaks")
        numbers = lab.own(job_id) / "pgid"
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    wrapper, group = map(int, numbers.read_text().split()[:2])
    os.killpg(group, signal.SIGKILL)
    _until(lambda: not _still_there({wrapper}), "the job's processes to go")

    status, body = _cancel(client, frame, job_id)

    assert (status, body["task"]["status"]) == (409, states.FAILED), body
    assert body["task"]["termination_reason"] == states.REASON_NO_EXIT_CODE


def test_a_job_whose_numbers_cannot_be_written_does_not_start(client, lab):
    """Nobody could stop it. (The disk is full once the host has its script.) The submit
    said that it runs, and the next refresh that nobody knew how it had ended."""
    first = "_o4s_ss=; "
    full = f"trap '' XFSZ; ulimit -f 0; {first}"
    lab.changes.append(lambda script: script.replace(first, full))
    frame = client.session()

    with pytest.raises(ComputeError, match="its disk may be full") as refused:
        _submit(client, frame, "touch started; sleep 600")

    assert refused.value.indeterminate is False
    [row] = client.store.list_compute_jobs()
    assert (row["status"], row["termination_reason"]) == (
        states.FAILED,
        states.REASON_SUBMIT_REJECTED,
    )
    assert _has_words(row["reason"])
    assert not (lab.job_dir(row["job_id"]) / "started").exists()


LATE = "sh -c '\"$@\" &' _ sh -c 'sleep 1.5; exec \"$@\"' _ bash -c "


@pytest.mark.parametrize(
    "wrapper, instead",
    [
        ("$_o4s_ss bash -c ", "no-bash-here -c "),
        ('mv -f "$_o4s_own/pgid.tmp"', 'rm -f "$_o4s_own/pgid.tmp"; false'),
        ("$_o4s_ss bash -c ", LATE),
    ],
    ids=["no bash", "no new file", "late"],
)
def test_a_job_whose_numbers_never_come_does_not_start(client, lab, wrapper, instead):
    """The submit said that it runs, on a host without bash for instance, or with no room
    for one more file. A wrapper that is only late, and whose number says that it has
    ended, must not start the job after the submit was refused."""

    def change(script):
        assert wrapper in script
        script = script.replace(wrapper, instead)
        if "false" in instead:  # nor for a note of the submit's own
            script = script.replace("touch ", "false ")
        return script.replace("sleep 1; _o4s_n=", "sleep 0.05; _o4s_n=")

    lab.changes.append(change)
    lab.login = "set -e; "
    frame = client.session()

    with pytest.raises(ComputeError, match="or it has no bash") as refused:
        _submit(client, frame, "touch started; sleep 600")

    assert refused.value.indeterminate is False
    [row] = client.store.list_compute_jobs()
    assert (row["status"], row["termination_reason"]) == (
        states.FAILED,
        states.REASON_SUBMIT_REJECTED,
    )
    if instead is LATE:
        stopped = lab.own(row["job_id"]) / "stopped"
        _until(lambda: stopped.read_text() == "not started\n", "the wrapper to come")
    assert not (lab.job_dir(row["job_id"]) / "started").exists()


def test_a_job_that_deletes_everything_at_once_has_been_started(client, lab):
    """To clean up on the host, for instance. Its numbers go with the rest, so the submit
    never sees them, and it said that the job had not started."""
    lab.changes.append(
        lambda script: script.replace("sleep 1; _o4s_n=", "sleep 0.2; _o4s_n=")
    )
    frame = client.session()
    command = "echo once >> ../../log.txt; rm -rf ../../.openai4s-jobs"
    job_id = _submit(client, frame, command)
    assert (lab.home / "log.txt").read_text() == "once\n"
    assert not lab.job_dir(job_id).exists()
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (409, states.FAILED)
    assert body["task"]["termination_reason"] == states.REASON_NO_EXIT_CODE


def test_a_job_that_deletes_every_file_at_once_has_been_started_too(client, lab):
    """The directories stay, and the exit code that comes into one of them says that the
    command has run."""
    lab.changes.append(
        lambda script: script.replace("sleep 1; _o4s_n=", "sleep 0.2; _o4s_n=")
    )
    frame = client.session()
    command = "echo once >> ../../log.txt; find ../../.openai4s-jobs -type f -delete"
    job_id = _submit(client, frame, command)
    assert (lab.home / "log.txt").read_text() == "once\n"
    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"], task["exit_code"]) == (200, states.SUCCEEDED, 0)


def _hangs(script, run):
    return _Line(run(), until=b"OPENAI4S_READY", silent=True)


def _breaks(script, run):
    return _Line(run(), until=b"OPENAI4S_READY")


def _no_shell(script, run):
    return _says(b"This account is currently not available.\n", 1, SSH_SAYS)


def _forced(script, run):
    """A command of the server's own, which logs what it was asked to run."""
    return _says(f"not allowed: {script}\n".encode())


def _no_ssh(script, run):
    raise FileNotFoundError(2, "No such file or directory", "/Users/someone/bin/ssh")


@pytest.mark.parametrize(
    "answer",
    [_hangs, _breaks, _refused, _something_else, _no_shell, _forced, _no_ssh],
    ids=lambda answer: answer.__name__.strip("_"),
)
def test_a_host_that_never_said_that_it_is_ready_has_started_nothing(
    client, lab, answer
):
    """A host that hangs may still go on. It has not been sent the job then."""
    frame = client.session()
    lines = []

    def submit(script, run):
        lines.append(answer(script, run))
        return lines[-1]

    lab.answer = submit
    with pytest.raises(ComputeError) as error:
        _submit(client, frame, "echo once >> log.txt")

    assert (error.value.error_kind, error.value.indeterminate) == ("transient", False)
    assert "cat > run.sh" not in str(error.value)
    [row] = client.store.list_compute_jobs()
    assert row["status"] == states.FAILED
    assert row["termination_reason"] == states.REASON_SUBMIT_REJECTED
    assert _has_words(row["reason"])
    if answer in (_something_else, _no_shell, _forced):
        # `ssh lab echo ok` may well print ok there.
        assert "its host answered but could not run the submit" in row["reason"]
        assert row["reason"] in str(error.value)
    else:
        assert row["reason"].endswith(": ssh lab echo ok")
        assert "lab did not get the job, so nothing was started" in str(error.value)
    assert not any(word in row["reason"] for word in PRIVATE)
    for line in lines:
        if isinstance(line, _Line):
            assert line.sent == b""
            line.host.wait(timeout=20)
    assert not (lab.own(row["job_id"]) / "pgid").exists()
    assert not (lab.job_dir(row["job_id"]) / "log.txt").exists()
    assert _manager(client, frame).status({})["live"] == 0


@pytest.fixture
def _as_from_sshd():
    """Whatever a script starts with `&` ignores SIGINT, and passes that on. A tcsh that
    does so waits for good once it has found an error in its command."""
    former = signal.signal(signal.SIGINT, signal.default_int_handler)
    yield
    signal.signal(signal.SIGINT, former)


@pytest.mark.usefixtures("_as_from_sshd")
@pytest.mark.skipif(not shutil.which("tcsh"), reason="needs tcsh")
def test_a_login_shell_that_cannot_run_the_submit_is_named(client, lab):
    """The record said that the host was not reached, and asked for a check that is fine."""
    lab.shell = "tcsh"
    with pytest.raises(ComputeError, match="so this job was not started"):
        _submit(client, client.session(), "echo once >> log.txt")
    [row] = client.store.list_compute_jobs()
    assert "has to be sh, bash, dash, ksh or zsh" in row["reason"]


def test_a_refusal_of_the_host_is_still_called_one(client, lab):
    """It has the job then, and says why it does not start it."""
    frame = client.session()
    lab.answer = lambda script, run: _says(
        b"\nOPENAI4S_READY\n", 1, b"mkdir: Read-only file system"
    )
    with pytest.raises(ComputeError, match="^mkdir: Read-only file system$") as error:
        _submit(client, frame, "echo once >> log.txt")
    assert (error.value.error_kind, error.value.indeterminate) == ("transient", False)
    [row] = client.store.list_compute_jobs()
    assert (row["status"], row["reason"]) == (states.FAILED, "ssh submit rejected")


def test_a_job_that_was_not_started_says_how_to_submit_it_again(client, lab):
    """Its record asks for that. Under its own key there was nothing to do but to
    reconcile a job that never was."""
    frame = client.session()
    lab.answer = _refused
    with pytest.raises(ComputeError, match="so nothing was started"):
        _submit(client, frame, "echo once >> log.txt", idempotency_key="fold")

    lab.answer = lambda script, run: None
    with pytest.raises(ComputeError, match="never started.* another key$") as twice:
        _submit(client, frame, "echo once >> log.txt", idempotency_key="fold")
    assert twice.value.error_kind == "duplicate_request"

    job_id = _ended(
        client, lab, frame, "echo once >> log.txt", idempotency_key="fold-2"
    )
    assert _refresh(client, frame, job_id)[1]["status"] == states.SUCCEEDED
    with pytest.raises(ComputeError, match=f"{job_id}.*; reconcile it instead of"):
        _submit(client, frame, "echo once >> log.txt", idempotency_key="fold-2")


def test_a_job_that_was_cancelled_says_how_to_submit_it_again(client, lab, later):
    """The note on one that was never seen asks to cancel it and to submit it again."""
    frame = client.session()
    lab.answer = _timed_out
    with pytest.raises(ComputeError):
        _submit(client, frame, "echo once >> log.txt", idempotency_key="fold")
    lab.answer = lambda script, run: None
    [row] = client.store.list_compute_jobs()
    assert _stop(client, frame, row["job_id"]) is True
    with pytest.raises(ComputeError, match="was cancelled.* another key$"):
        _submit(client, frame, "echo once >> log.txt", idempotency_key="fold")


@pytest.mark.parametrize("silent", [False, True], ids=["breaks", "hangs"])
def test_an_acknowledgement_counts_however_the_connection_ends(client, lab, silent):
    frame = client.session()
    lab.answer = lambda script, run: _Line(run(), silent=silent)
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = lambda script, run: None
    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["reason"]) == (states.RUNNING, None)
    assert _stop(client, frame, job_id) is True


@pytest.mark.parametrize("text", [b"OPENAI4S_JOB 12", b"OPENAI4S_JOB 1234 123"])
def test_a_number_that_did_not_arrive_whole_is_nobodys(client, lab, text):
    """It may be the beginning of another one."""
    frame = client.session()
    lab.answer = lambda script, run: _says(b"\nOPENAI4S_READY\n\n" + text, 255)
    with pytest.raises(ComputeError) as error:
        _submit(client, frame, "sleep 600")
    assert error.value.indeterminate is True
    [row] = client.store.list_compute_jobs()
    assert (row["status"], row["pid"]) == (states.UNKNOWN, None)


def test_half_a_job_is_not_run(client, lab):
    """The host finds the end of its input also where the connection broke."""
    frame = client.session()
    command = "echo once >> log.txt\nrm -rf results/old\n"

    class _Breaks(_Line):
        def write(self, text):
            super().write(text[: text.index(b"/old")])
            self.close()

    lines = []
    lab.answer = lambda script, run: lines.append(_Breaks(run())) or lines[-1]
    with pytest.raises(ComputeError):
        _submit(client, frame, command)
    lines[0].host.wait(timeout=20)
    [row] = client.store.list_compute_jobs()
    here = lab.job_dir(row["job_id"])
    assert (here / "run.sh").read_text() == "echo once >> log.txt\nrm -rf results"
    assert not (lab.own(row["job_id"]) / "pgid").exists()
    assert not (here / "log.txt").exists()


# --------------------------------------------------------------------------
# a submit that comes after the stop of what it comes from
# --------------------------------------------------------------------------


@pytest.mark.parametrize("when", ["before it", "while it is put on record"])
def test_a_job_that_comes_after_the_stop_is_not_sent(client, lab, monkeypatch, when):
    """A Cell that catches the interrupt goes on. So does the one of a sub-agent, and
    the deletion of a session does not wait for that. The job then ran for a session
    that was gone. A deletion stops them all and only then reads the record of jobs, so
    a submit asks for the stop when its job is on record: one of the two sees the other.
    """
    frame, stopped = client.session(), threading.Event()
    agent = ComputeManager(
        client.cfg,
        store=client.store,
        workspace=client.runner.active_workspace_for(frame),
        turn_stopped=stopped.is_set,
    )
    job = {"provider": "ssh:lab", "command": "echo 1", "idempotency_key": "the run"}
    record = client.store.create_compute_job

    def and_somebody_stops_it(**row):
        record(**row)
        stopped.set()

    with monkeypatch.context() as patch:
        if when == "before it":
            stopped.set()
        else:
            patch.setattr(client.store, "create_compute_job", and_somebody_stops_it)
        with pytest.raises(ComputeError, match="nothing was submitted") as refused:
            agent.submit(job)

    assert refused.value.indeterminate is False
    assert (lab.scripts, client.store.list_compute_jobs()) == ([], [])
    # Its key was not used up.
    stopped.clear()
    assert agent.submit(job)["status"] == states.RUNNING


# --------------------------------------------------------------------------
# a submit that may still be on its way
# --------------------------------------------------------------------------


@pytest.mark.parametrize("how", [None, "cancel", "close"])
def test_a_stop_keeps_a_late_submit_from_starting_the_job(client, lab, how):
    """A host that hangs may go on with it when nobody expects the job any more."""
    frame = client.session()
    command, held = "echo once >> log.txt", []

    def hold(script, run):
        held.append(script)
        raise subprocess.TimeoutExpired("ssh", 60)

    lab.answer = hold
    with pytest.raises(ComputeError):
        _submit(client, frame, command)
    lab.answer = lambda script, run: None
    [row] = client.store.list_compute_jobs()
    job_id = row["job_id"]
    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"], task["live"]) == (200, states.UNKNOWN, True)
    assert _has_words(task["reason"])
    assert "its submit may still arrive there; cancel it" in task["reason"]
    if how is not None:
        assert _stop(client, frame, job_id, how) is True
        row = client.store.get_compute_job(job_id)
        assert row["status"] == states.CANCELLED
        # Why it has no results. A cancel gives a reason of its own for that.
        lost = "the submit got no answer within 60 seconds"
        assert row["reason"] == (lost if how == "close" else "")
        assert how == "cancel" or _has_words(row["reason"])

    ssh = ["ssh", "lab", held[0]]
    late = lab(ssh, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    said = late.communicate(command.encode(), timeout=30)[0].split()
    wrapper = int(said[said.index(b"OPENAI4S_JOB") + 1])
    _until(lambda: not _still_there({wrapper}), "the wrapper to go")

    here = lab.job_dir(job_id)
    assert (here / "log.txt").exists() is (here / ".rc").exists() is (how is None)


@EITHER_STOP
@pytest.mark.parametrize("refreshed", [False, True], ids=["", "refreshed"])
def test_a_job_that_a_stop_kept_from_starting_never_ran(client, lab, how, refreshed):
    """The first stop worked, but its answer was lost. The second one found the numbers
    that the late submit had left, and said that somebody had killed the job."""
    frame = client.session()
    command, held = "echo once >> log.txt", []

    def hold(script, run):
        held.append(script)
        raise subprocess.TimeoutExpired("ssh", 60)

    def answer_is_lost(script, run):
        run().communicate(timeout=30)
        return _says(b"", 255)

    lab.answer = hold
    with pytest.raises(ComputeError):
        _submit(client, frame, command)
    [row] = client.store.list_compute_jobs()
    job_id = row["job_id"]
    lab.answer = answer_is_lost
    assert _stop(client, frame, job_id, how) is False
    lab.answer = lambda script, run: None
    late = lab(["ssh", "lab", held[0]], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    said = late.communicate(command.encode(), timeout=30)[0].split()
    wrapper = int(said[said.index(b"OPENAI4S_JOB") + 1])
    _until(lambda: not _still_there({wrapper}), "the wrapper to go")
    if refreshed:
        assert _refresh(client, frame, job_id)[1]["status"] == states.UNKNOWN
        reason = _manager(client, frame).result({"job_id": job_id})["reason"]
        assert "nothing on the host shows that this job was ever started" in reason

    assert _stop(client, frame, job_id, how) is True
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED
    assert not (lab.job_dir(job_id) / "log.txt").exists()


@EITHER_STOP
def test_a_stop_that_can_write_nothing_there_confirms_nothing(client, lab, later, how):
    """A submit that arrives late would find nothing in its way."""
    frame = client.session()
    lab.answer = lambda script, run: _says(b"\nOPENAI4S_READY\n", 255)
    with pytest.raises(ComputeError):
        _submit(client, frame, "echo once >> log.txt")
    lab.answer = lambda script, run: None
    [row] = client.store.list_compute_jobs()
    lab.changes.append(lambda script: f"touch() {{ return 1; }}; {script}")
    assert _stop(client, frame, row["job_id"], how) is False
    said = client.store.get_compute_job(row["job_id"])["reason"]
    assert said.startswith(f"{how} could not")
    # That it may never have started says less than that a stop is not confirmed.
    assert _refresh(client, frame, row["job_id"])[1]["reason"] == said
    lab.changes.pop()
    assert _stop(client, frame, row["job_id"], how) is True


@EITHER_STOP
def test_a_job_that_is_being_submitted_is_not_stopped_yet(client, lab, how):
    """Whoever sends it is still there, and would record it as running afterwards."""
    frame = client.session()
    on_its_way, go, answers = threading.Event(), threading.Event(), []

    def slowly(script, run):
        if _is_submit(script):
            on_its_way.set()
            assert go.wait(30)

    lab.answer = slowly
    submit = threading.Thread(
        target=lambda: answers.append(_submit(client, frame, "sleep 600"))
    )
    submit.start()
    assert on_its_way.wait(30)
    [row] = client.store.list_compute_jobs()
    job_id = row["job_id"]
    try:
        assert _refresh(client, frame, job_id)[1]["status"] == states.STAGING
        assert not client.store.get_compute_job(job_id)["reason"]
        assert _stop(client, frame, job_id, how) is False
        assert _has_words(client.store.get_compute_job(job_id)["reason"])
    finally:
        go.set()
        submit.join(30)
    assert answers == [job_id]
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING
    assert _stop(client, frame, job_id, how) is True


# --------------------------------------------------------------------------
# what a job may do in its own directory
# --------------------------------------------------------------------------

#: A job may go on from an earlier one, and begin with that one's whole directory.
BRINGS = pytest.mark.parametrize(
    "brings",
    [
        "echo 0 > .rc",
        "cp -a ../{earlier}/. .",
        "rm -rf -- ./* .[!.]*",
        pytest.param(
            "rsync -a --delete ../{earlier}/ .",
            marks=pytest.mark.skipif(not shutil.which("rsync"), reason="needs rsync"),
        ),
    ],
    ids=["an exit code", "cp", "nothing", "rsync"],
)


def _earlier(client, lab, frame) -> str:
    """A job that its deadline has ended, with every file that 1.0.4 leaves there."""
    job_id = _ended(
        client, lab, frame, "echo 1 > epoch.txt; sleep 30", timeout_seconds=1
    )
    assert _refresh(client, frame, job_id)[1]["status"] == states.TIMED_OUT
    here = lab.job_dir(job_id)
    shutil.copy(lab.own(job_id) / "pgid", here / ".pgid")
    assert {".pgid", ".rc", ".timeout"} <= {path.name for path in here.iterdir()}
    return job_id


@needs_timeout
@BRINGS
@EITHER_STOP
@pytest.mark.parametrize("spec", [{}, {"timeout_seconds": 600}], ids=["", "deadline"])
def test_a_job_is_stopped_whatever_it_has_put_into_its_directory(
    client, lab, worker, brings, how, spec
):
    """It was called `succeeded` with the exit code that was there, half done."""
    frame = client.session()
    brings = brings.format(earlier=_earlier(client, lab, frame))
    command = f"{brings}; {worker('one')}"
    job_id, processes = _started(client, lab, frame, command, "one", **spec)
    assert int(client.store.get_compute_job(job_id)["pid"]) in _still_there(processes)
    status, task = _refresh(client, frame, job_id)
    assert (task["status"], task.get("reason")) == (states.RUNNING, None)

    assert _stop(client, frame, job_id, how) is True

    assert _still_there(processes) == set()
    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["exit_code"]) == (states.CANCELLED, None)


@needs_timeout
@BRINGS
def test_a_job_is_judged_by_its_own_end(client, lab, brings):
    """Not by the exit code, or by the deadline, of the one that it goes on from. Nor does
    it go on with the rest of that one's script, which has replaced its own by then."""
    frame = client.session()
    brings = brings.format(earlier=_earlier(client, lab, frame))
    job_id = _ended(client, lab, frame, f"{brings}\necho 42 > answer.txt\nexit 3\n")
    task = _refresh(client, frame, job_id)[1]
    assert (task["status"], task["exit_code"]) == (states.FAILED, 3)
    assert "answer.txt" in _collected(client, frame, job_id)


@needs_timeout
def test_a_deadline_is_told_whatever_is_in_the_directory(client, lab):
    """The `.timeout` there is for an earlier release alone, and anybody can delete it."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 30", timeout_seconds=1)
    _until((lab.own(job_id) / "rc").exists, "the deadline")
    (lab.job_dir(job_id) / ".timeout").unlink()
    assert _refresh(client, frame, job_id)[1]["status"] == states.TIMED_OUT


@needs_timeout
@BRINGS
@EITHER_STOP
def test_a_job_that_nobody_confirmed_is_found_whatever_is_in_its_directory(
    client, lab, worker, later, brings, how
):
    """All that led to it then was there: it was called over while it ran."""
    frame = client.session()
    brings = brings.format(earlier=_earlier(client, lab, frame))
    job_id = _lost(client, lab, frame, f"{brings}; {worker('one')}")
    _until((lab.job_dir(job_id) / "one.pid").exists, "the job to start")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    task = _refresh(client, frame, job_id)[1]
    assert (task["status"], task.get("reason")) == (states.RUNNING, None)
    assert _stop(client, frame, job_id, how) is True
    assert _still_there({one}) == set()
    assert client.store.get_compute_job(job_id)["status"] == states.CANCELLED


@EITHER_STOP
@pytest.mark.parametrize("answered", [True, False], ids=["", "no answer"])
def test_a_stop_leaves_the_job_alone_whose_directory_was_brought(
    client, lab, worker, later, how, answered
):
    """That one still runs, and the numbers of its processes came with the rest."""
    frame = client.session()
    other, others = _started(client, lab, frame, worker("two"), "two")
    shutil.copy(lab.own(other) / "pgid", lab.job_dir(other) / ".pgid")  # as of 1.0.4
    command = f"cp -a ../{other}/. .; rm two.*; {worker('one')}"
    submit = _submit if answered else (lambda *what: _lost(client, lab, *what[1:]))
    job_id = submit(client, frame, command)
    _until((lab.job_dir(job_id) / "one.pid").exists, "the job to start")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    assert _refresh(client, frame, job_id)[1]["status"] == states.RUNNING
    assert _stop(client, frame, job_id, how) is True
    assert _still_there({one}) == set()
    assert _still_there(others) == others
    assert not (lab.job_dir(other) / "two.asked").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write everywhere")
def test_a_job_that_closes_its_directory_has_files_there(client, lab):
    """No list of them could be made, which read as if it had left none: `succeeded`."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt; chmod 500 .")
    try:
        task = _refresh(client, frame, job_id)[1]
        assert (task["status"], task["exit_code"]) == (states.FAILED, 0)
        assert "list of its files could not be written" in task["reason"]
        assert _has_words(task["reason"])
    finally:
        lab.job_dir(job_id).chmod(0o700)


@needs_timeout
@BRINGS
def test_a_killed_job_leaves_no_exit_code_whatever_is_there(
    client, lab, worker, brings
):
    frame = client.session()
    brings = brings.format(earlier=_earlier(client, lab, frame))
    command = f"{brings}; {worker('one')}"
    job_id, processes = _started(client, lab, frame, command, "one")
    _killed_by_hand(client, lab, job_id, processes)

    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (409, states.FAILED)
    assert body["task"]["termination_reason"] == states.REASON_NO_EXIT_CODE


# --------------------------------------------------------------------------
# a name that leads to several machines
# --------------------------------------------------------------------------


@pytest.fixture
def leads_to(lab, tmp_path):
    """Which machine is behind the ssh name from now on: its name, and its last start."""
    name, start = tmp_path / "name", tmp_path / "start"
    lab.install("uname", f"print(open({str(name)!r}).read())\n")
    lab.changes.append(_started_as(start))

    def lead(node, started):
        name.write_text(node)
        start.write_text(started)

    lead("login1", "1a2b-01")
    return lead


def _on_another_machine(*pids):
    """None of these processes runs there, and no signal reaches one."""
    nobody = "kill() { echo 'kill: No such process' >&2; return 1; }; "
    hidden = _not_listed(*pids)
    return lambda script: nobody + hidden(script)


@EITHER_STOP
def test_a_job_is_not_called_ended_by_another_login_node(
    client, lab, worker, leads_to, how
):
    """The nodes of a cluster share the home directory, and not the processes."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    leads_to("login2", "3c4d-01")
    lab.changes.append(_on_another_machine(*processes))

    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"], task["live"]) == (200, states.RUNNING, True)
    file = f"~/.openai4s-jobs/.state/{job_id}/machine (login1)"
    assert task["reason"].endswith(f": {file}") and _has_words(task["reason"])
    assert "led to another machine" in task["reason"]
    answer = _manager(client, frame).result({"job_id": job_id})
    assert (answer["status"], answer["reason"]) == (states.UNKNOWN, task["reason"])

    assert _stop(client, frame, job_id, how) is False
    row = client.store.get_compute_job(job_id)
    assert row["status"] == states.RUNNING
    assert row["reason"].endswith(f": {file}") and _has_words(row["reason"])
    assert _still_there(processes) == processes
    assert not (lab.own(job_id) / "cancel").exists()

    # As soon as the name leads to the job again, it is as before.
    leads_to("login1", "1a2b-01")
    lab.changes.pop()
    assert _refresh(client, frame, job_id)[1]["status"] == states.RUNNING
    assert _stop(client, frame, job_id, how) is True
    assert _still_there(processes) == set()


@EITHER_STOP
def test_a_note_about_another_machine_goes_when_the_job_is_seen(
    client, lab, worker, leads_to, how
):
    """A close left one of its own, which no later look took away."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    leads_to("login2", "3c4d-01")
    lab.changes.append(_on_another_machine(*processes))
    assert _stop(client, frame, job_id, how) is False
    leads_to("login1", "1a2b-01")
    lab.changes.pop()
    task = _refresh(client, frame, job_id)[1]
    assert (task["status"], task.get("reason")) == (states.RUNNING, None)


def test_another_machine_leaves_the_warning_about_a_stop(client, lab, worker, leads_to):
    """That a stop was not confirmed tells more, and holds as long as the job runs."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    lab.answer = _refused
    assert _stop(client, frame, job_id) is False
    lab.answer = lambda script, run: None
    said = client.store.get_compute_job(job_id)["reason"]
    assert said.startswith("cancel could not be confirmed")
    leads_to("login2", "3c4d-01")
    lab.changes.append(_on_another_machine(*processes))
    assert _refresh(client, frame, job_id)[1]["reason"] == said


@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
def test_every_login_node_can_collect_a_job_that_has_ended(client, lab, leads_to, ask):
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    leads_to("login2", "3c4d-01")
    status, body = ask(client, frame, job_id)
    task = body.get("task", body)
    assert (task["status"], task["exit_code"]) == (states.SUCCEEDED, 0), body
    assert _collected(client, frame, job_id) == THREE_FILES


@pytest.mark.parametrize(
    "node, started",
    [("login1", "1a2b-02"), ("renamed", "1a2b-01"), ("renamed", ""), ("login1", "")],
    ids=["restarted", "renamed", "renamed, start unknown", "start unknown"],
)
def test_a_machine_is_known_again_by_its_name_or_its_start(
    client, lab, leads_to, node, started
):
    """After a restart, or with a name that somebody has changed, it is the same one,
    and a job that is not there is gone."""
    frame = client.session()
    if not started:
        leads_to("login1", "")
    job_id = _vanished(client, lab, frame)
    leads_to(node, started)
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (409, states.FAILED)
    assert body["task"]["termination_reason"] == states.REASON_NO_EXIT_CODE


@pytest.mark.parametrize("readable", [True, False], ids=["", "not readable"])
@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
@pytest.mark.parametrize(
    "node, started",
    [("login1", "1a2b-02"), ("login2", "3c4d-01")],
    ids=["restarted", "another machine"],
)
def test_the_numbers_of_a_job_are_others_on_another_start_of_a_machine(
    client, lab, worker, leads_to, tmp_path, node, started, ask, readable
):
    """macOS does not tell whose a process is. There a cancel ended what somebody had
    left who logged out. Linux tells, except of one that this account cannot read, and
    then the job stayed open for as long as that one ran."""
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    _killed_by_hand(client, lab, job_id, processes)
    session, [train] = _logged_out(lab, worker, tmp_path, LOGS_OUT_OF_SSH, "train")
    _given_the_number(client, lab, job_id, session)
    lab.changes.append(_in_a_hurry)
    if not readable:
        lab.changes.append(_not_readable(train))
    leads_to(node, started)

    status, body = ask(client, frame, job_id)

    assert _still_there({train}) == {train}
    assert not (tmp_path / "train.asked").exists()
    task = body if ask is _refresh else body["task"]
    if node == "login2":
        assert (task["status"], "led to another machine" in task["reason"]) == (
            states.RUNNING,
            True,
        )
    elif ask is _refresh:
        assert _says_that_nobody_knows(task)
    else:
        assert (status, task["termination_reason"]) == (409, states.REASON_NO_EXIT_CODE)


def test_another_login_node_keeps_the_note_of_a_stop(client, lab, worker, leads_to):
    """The note has the numbers of what a stop could not end, for the next one."""
    frame = client.session()
    command = f"{IN_A_SESSION}{worker('one')}; true"
    job_id, processes = _started(client, lab, frame, command, "one")
    one = int((lab.job_dir(job_id) / "one.pid").read_text())
    lab.changes += [_in_a_hurry, _stuck(one)]
    assert _stop(client, frame, job_id) is False
    note = (lab.own(job_id) / "cancel").read_text()
    assert str(one) in note and _still_there(processes) == {one}

    leads_to("login2", "3c4d-01")
    lab.changes[-1] = _on_another_machine(*processes)
    assert _stop(client, frame, job_id) is False
    assert (lab.own(job_id) / "cancel").read_text() == note

    leads_to("login1", "1a2b-01")
    lab.changes.pop()
    if lab.kind == "mac":  # it cannot tell whether that process is still the same one
        os.kill(one, signal.SIGKILL)
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


def test_a_machine_that_is_gone_for_good_can_be_forgotten(client, lab, leads_to):
    """The note on the record names the file to delete for that. An exit code that the
    command has put into its directory did not count before, and does not then."""
    frame = client.session()
    command = "echo 0 > .rc; echo half > partial.txt; sleep 600"
    job_id = _submit(client, frame, command)
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    os.killpg(int(client.store.get_compute_job(job_id)["pgid"]), signal.SIGKILL)
    leads_to("login2", "3c4d-01")
    named = _refresh(client, frame, job_id)[1]["reason"].rpartition(": ")[2]
    file = lab.home / named.split()[0].removeprefix("~/")
    assert file == lab.own(job_id) / "machine"
    assert _stop(client, frame, job_id) is False
    file.unlink()
    assert _says_that_nobody_knows(_refresh(client, frame, job_id)[1])
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (409, states.FAILED)


@pytest.mark.parametrize("text", ["", "one", "1a2b-01 $(id) x", "9z <b>login1</b>"])
def test_only_what_can_be_a_name_is_repeated(client, lab, leads_to, text):
    """A job can write what it likes into that file, and the note is on a page."""
    frame = client.session()
    job_id = _vanished(client, lab, frame)
    (lab.own(job_id) / "machine").write_text(f"{text}\n")
    leads_to("login2", "3c4d-01")
    reason = _refresh(client, frame, job_id)[1]["reason"]
    assert _has_words(reason) and "login1" not in reason
    assert reason.endswith((job_id, f"{job_id}/machine"))


# --------------------------------------------------------------------------
# a host that has nothing left, or does not answer any more
# --------------------------------------------------------------------------


@pytest.mark.parametrize("ask", [_refresh, _cancel], ids=["refresh", "cancel"])
def test_a_job_whose_directory_was_deleted_keeps_its_exit_code(client, lab, ask):
    """That is not in there. The record promised files that were still on the host."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt; exit 3")
    shutil.rmtree(lab.job_dir(job_id))
    status, body = ask(client, frame, job_id)
    task = body.get("task", body)
    assert (task["status"], task["exit_code"]) == (states.FAILED, 3), body
    assert task["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert task["reason"].endswith(": its directory on the host was deleted")
    assert _has_words(task["reason"])


def test_a_job_of_which_everything_was_deleted_has_nothing_left_there(client, lab):
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    shutil.rmtree(lab.job_dir(job_id))
    shutil.rmtree(lab.own(job_id))
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (409, states.FAILED)
    reason = body["task"]["reason"]
    assert "neither a process nor the directory" in reason and _has_words(reason)


@EITHER_STOP
@pytest.mark.parametrize("answer", [_refused, _timed_out, _something_else])
def test_files_can_be_given_up_when_their_host_is_gone(client, lab, how, answer):
    """A stop never got an answer then, and the job held its slot for good."""
    frame = client.session()
    job_id = _files_waiting(client, lab, frame)
    lab.answer = answer

    if how == "cancel":
        status, body = _cancel(client, frame, job_id)
        assert (status, body["outcome"]) == (409, "already_terminal")
    else:
        reply = _manager(client, frame).close(
            {"provider": "ssh:lab", "job_ids": [job_id]}
        )
        assert "unreleased" not in reply

    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["exit_code"]) == (states.FAILED, 0)
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert "still in its directory on the host" in row["reason"]
    assert _has_words(row["reason"])


@EITHER_STOP
def test_files_are_not_given_up_while_their_host_still_answers(client, lab, how):
    """Something of the job is left there, so it is not even over."""
    frame = client.session()
    job_id = _files_waiting(client, lab, frame)
    lab.answer = lambda script, run: _says(b"", 1, b"process group survived SIGKILL: 5")
    assert _stop(client, frame, job_id, how) is False
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING
    lab.answer = lambda script, run: None
    assert _refresh(client, frame, job_id)[1]["status"] == states.SUCCEEDED


def test_nobody_is_shown_the_script_that_got_no_answer(client, lab):
    """The error of Python repeats the command, which is a page long."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _timed_out
    manager = _manager(client, frame)
    said = [manager.result({"job_id": job_id})["reason"]]
    with pytest.raises(ComputeError) as error:
        manager.cancel({"job_id": job_id})
    said.append(str(error.value))
    reply = manager.close({"provider": "ssh:lab", "job_ids": [job_id]})
    said.append(reply["unreleased"][0]["error"])
    said.append(client.store.get_compute_job(job_id)["reason"])
    for text in said:
        assert "no answer within 30 seconds" in text
        assert "openai4s-jobs" not in text and "10.20.30.40" not in text
    lab.answer = lambda script, run: None
    assert _stop(client, frame, job_id) is True


# --------------------------------------------------------------------------
# what the account's start files have set
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "shell, option",
    [
        *(
            (shell, option)
            for shell in EVERY_SHELL
            for option in ("set -e", "set -u", "set -f", "set -C", "IFS=:")
        ),
        *(("zsh", "setopt err_return") for shell in EVERY_SHELL if shell == "zsh"),
    ],
)
def test_the_options_of_a_login_shell_change_no_answer(client, lab, shell, option):
    """With `set -e` the script ended at the first file that was not there. With an `IFS`
    of the account's own, no list of processes could be read, and no stop was confirmed.
    """
    lab.shell, lab.login = shell, f"{option}; "
    frame = client.session()

    running = _submit(client, frame, "echo half > partial.txt; sleep 600")
    assert _refresh(client, frame, running)[1]["status"] == states.RUNNING
    pid = int(client.store.get_compute_job(running)["pid"])
    assert _stop(client, frame, running) is True
    assert _still_there({pid}) == set()

    gone = _vanished(client, lab, frame)
    assert _says_that_nobody_knows(_refresh(client, frame, gone)[1])
    assert _cancel(client, frame, gone)[1]["task"]["status"] == states.FAILED

    ended = _ended(client, lab, frame, "echo 42 > answer.txt; exit 5")
    task = _refresh(client, frame, ended)[1]
    assert (task["status"], task["exit_code"]) == (states.FAILED, 5)
    assert _collected(client, frame, ended) == THREE_FILES


#: GNU grep up to 3.5, which takes options from the environment.
OLD_GREP = """
import os, re, subprocess, sys
found = subprocess.run([GREP, *sys.argv[1:]], stdout=subprocess.PIPE)
text = found.stdout
if "--color=always" in os.environ.get("GREP_OPTIONS", ""):
    text = re.sub(rb"(?m)^(/[^:]*):", rb"\x1b[35m\1\x1b[m\x1b[36m:\x1b[m", text)
sys.stdout.buffer.write(text)
sys.exit(found.returncode)
"""


@pytest.mark.parametrize("lab", ["linux"], indirect=True)
def test_what_a_start_file_tells_grep_hides_no_process(client, lab, worker):
    """In colours, `awk` did not know the names of the files, and no stop was confirmed."""
    grep = Path(shutil.which("grep"))
    if grep.parent == lab.bin:  # the stand-in, which goes by its name
        (lab.bin / "own").mkdir()
        grep = grep.rename(lab.bin / "own/grep")
    lab.install("grep", f"GREP = {str(grep)!r}\n{OLD_GREP}")
    lab.login = "export GREP_OPTIONS=--color=always; "
    frame = client.session()
    job_id, processes = _started(client, lab, frame, worker("one"), "one")
    assert _stop(client, frame, job_id) is True
    assert _still_there(processes) == set()


# --------------------------------------------------------------------------
# input that waits for a word of the command
# --------------------------------------------------------------------------


def _run(script, **how) -> SimpleNamespace:
    how = {"timeout": 30, "input": b"the job", "input_after": b"\nready\n", **how}
    return compute_manager._run_capped(["/bin/sh", "-c", script], **how)


def test_input_is_sent_after_the_command_has_asked_for_it():
    asks = "echo; printf rea; sleep 0.2; echo dy; cat"
    done = _run(asks, input=b"x" * 300_000)
    assert (done.returncode, done.input_sent) == (0, True)
    assert done.stdout == b"\nready\n" + b"x" * 300_000


@pytest.mark.parametrize("says", ["", "echo not ready;", "printf 'ready\\n';"])
def test_input_that_nobody_asked_for_is_not_sent(says):
    """The command finds the end of its input when it has closed its output."""
    done = _run(f"{says} exec >&2; cat >&2; exit 3")
    assert (done.returncode, done.input_sent, done.stderr) == (3, False, b"")


def test_a_command_that_never_asks_is_not_waited_for_any_longer():
    with pytest.raises(subprocess.TimeoutExpired) as late:
        _run("exec sleep 30", timeout=0.5)
    assert late.value.input_sent is False
    with pytest.raises(subprocess.TimeoutExpired) as late:
        _run("echo; echo ready; exec sleep 30", timeout=2)
    assert late.value.input_sent is True


def test_the_other_commands_get_their_input_at_once():
    done = _run("cat", input_after=None)
    assert (done.stdout, done.input_sent) == (b"the job", True)
