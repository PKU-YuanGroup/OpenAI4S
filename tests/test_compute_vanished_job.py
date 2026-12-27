"""A sandbox job that is not there any more must not stay on record as running.

A sandbox job is over when its wrapper has written the exit code. A poll waited for
that and for nothing else. But a wrapper can be killed, the directory of a job can be
deleted, a launch can fail, and the lifetime of a whole sandbox can run out. Then no
exit code ever comes. Each poll said `running`, and the job held its slot until a stop
destroyed the sandbox, with the jobs that were well.

Now the helper looks for what is left of the job, and only what is certain counts:

  * while its wrapper or its command is there, the job is running;
  * when neither is, nobody will learn how it went. The record says so and ends;
  * one that was never started is told apart, because it can simply be sent again;
  * a look that fails, or that cannot tell, changes nothing;
  * nor does a sandbox end a job that was only stopped, or that the provider does not
    know. The files may still be there, and the sandbox may bill. The record says so, and
    somebody decides: they can bring it back, or cancel the job once that is on record.

In the first part the manager, the helper and the wrapper are the shipped ones and the
commands really run. Only the sandboxes are not: they are folders.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import threading
import time
import types
from pathlib import Path
from typing import NamedTuple

import pytest

from openai4s.compute import states
from openai4s.compute.manager import ComputeError, ComputeManager
from openai4s.store import get_store
from openai4s_compute_provider import ByocError
from tests import test_compute_shared_sandbox as shared
from tests import test_compute_warm_sandbox as warm
from tests.test_compute_cancel_ended_job import _has_words, _until
from tests.test_compute_shared_sandbox import (
    _ask_helper,
    _by,
    _collected_for,
    _ends,
    _send,
    _work,
)
from tests.test_compute_warm_sandbox import _close, _page, _rent, _row, _rows

# The provider is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

folders, cloud, agent = shared.folders, shared.cloud, shared.agent
web = warm.web
ANYONE = shared.ANYONE

#: What can go wrong with the sandboxes of `folders`. A file beside them says what is
#: to happen to the next command that contains a text. As with Docker, a container that
#: it does not know has no owner, and one that has stopped still has one and runs nothing.
_FAULTS = """

from openai4s_compute_provider import ByocError


class PROVIDER(PROVIDER):
    def sandbox_state(self, sandbox_id):
        if ROOT.with_name("silent").exists():
            raise OSError("no answer")
        if self.read_owner(sandbox_id) is None:
            raise ByocError("not_found", "no such sandbox")
        state = ROOT / sandbox_id / "state"
        return state.read_text() if state.exists() else "running"

    def read_owner(self, sandbox_id):
        owner = ROOT / sandbox_id / "owner"
        here = owner.exists() and not ROOT.with_name("elsewhere").exists()
        return owner.read_text() if here else None

    def exec(self, sandbox_id, argv, stdin=()):
        if (ROOT / sandbox_id / "state").exists():
            return types.SimpleNamespace(stdout=[], wait=lambda: 1)
        proc = ROOT.with_name("proc")
        if proc.exists():
            argv = [arg.replace("/proc", str(proc)) for arg in argv]
        argv = [arg.replace("sleep 2", "sleep 0.1") for arg in argv]
        fault, how, text = ROOT.with_name("fault"), "", ""
        if fault.exists():
            how, text = fault.read_text().split("|")
        if not how or text not in argv[-1]:
            return super().exec(sandbox_id, argv, stdin)
        fault.unlink()
        if how == "breaks":
            raise ByocError("transient", "the stream broke")
        if how == "is refused":
            work = str(ROOT / sandbox_id / "work")
            ROOT.with_name("refused").write_text(argv[-1].replace("/work", work))
            return types.SimpleNamespace(stdout=[], wait=lambda: 126)
        ran = super().exec(sandbox_id, argv, stdin)
        output, _ = b"".join(ran.stdout), ran.wait()
        output = b"" if how == "is not answered" else output[: len(output) // 2]
        # If only its stream was closed, `docker exec` ends as if all were well.
        code = 0 if how == "is closed" else 255
        return types.SimpleNamespace(stdout=iter([output]), wait=lambda: code)
"""

_LAUNCH, _UPLOAD, _FILES = "_openai4s_wrapper.sh <", "tar -xzf", "/out.tar.gz"


class _Job(NamedTuple):
    id: str
    directory: Path
    #: The wrapper, and the leader of the processes that the command consists of.
    wrapper: int
    leader: int


def _parent(pid: int) -> int:
    asked = ["ps", "-o", "ppid=", "-p", str(pid)]
    return int(subprocess.check_output(asked, text=True))


def _at_work(pid: int) -> bool:
    asked = ["ps", "-o", "stat=", "-p", str(pid)]
    state = subprocess.run(asked, capture_output=True, text=True).stdout.strip()
    return state[:1] not in ("", "Z")


@pytest.fixture
def lab(folders):
    """`folders`, whose sandboxes can fail, and whose jobs are gone after the test."""
    provider = folders.sandboxes.with_name("provider.py")
    provider.write_text(provider.read_text() + _FAULTS)
    folders.jobs = []

    def fault(how: str, text: str) -> None:
        folders.sandboxes.with_name("fault").write_text(f"{how}|{text}")

    folders.fault = fault
    yield folders
    # A test that has failed did not let its job go on. That would wait for hours.
    for directory in folders.sandboxes.glob("*/work/*/"):
        (directory / "go").touch()
    for job in folders.jobs:
        for stop, pid in ((os.kill, job.wrapper), (os.killpg, job.leader)):
            try:
                stop(pid, signal.SIGKILL)
            except OSError:
                pass


def _start(lab, session, command: str = "exec sleep 60") -> _Job:
    """Send a job, and wait until its command runs."""
    job_id = _send(session, f"echo $$ > started; echo 1 > out/half.txt; {command}")
    directory = _work(lab, session, job_id) / job_id
    _until((directory / "out" / "half.txt").exists, f"the command of {job_id}")
    leader = _parent(int((directory / "started").read_text()))
    lab.jobs.append(_Job(job_id, directory, _parent(leader), leader))
    return lab.jobs[-1]


def _kill(*pids: int) -> None:
    for pid in pids:
        os.kill(pid, signal.SIGKILL)
    _until(lambda: not any(map(_at_work, pids)), "the end of what was killed")


def _over_without_a_code(session, job_id, because: str = "") -> bool:
    row = _row(session, job_id)
    assert (row["status"], row["exit_code"]) == (states.FAILED, None)
    assert row["termination_reason"] == states.REASON_NO_EXIT_CODE
    assert because in row["reason"] and _has_words(row["reason"]), row["reason"]
    return True


# --------------------------------------------------------------------------
# a job that was killed, or whose files were deleted
# --------------------------------------------------------------------------


@ANYONE
def test_a_job_that_was_killed_is_over(lab, who):
    """So the next one gets its slot, and the job beside it goes on."""
    session = lab("ws")
    killed, beside = _start(lab, session), _start(lab, session)
    assert session.result({"job_id": killed.id})["status"] == states.RUNNING
    _kill(killed.wrapper, killed.leader)

    reply = _by(session, who).result({"job_id": killed.id})

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, None)
    assert _over_without_a_code(session, killed.id, "killed")
    assert f"/work/{killed.id}" in _row(session, killed.id)["reason"]
    assert f"/work/{killed.id}" in reply["hint"]
    assert _page(session).status({})["live"] == 1
    assert session.result({"job_id": beside.id})["status"] == states.RUNNING
    # What it had done by then is there for the next one.
    after = _send(session, f"cp ../{killed.id}/out/half.txt out/")
    _until((killed.directory.parent / after / ".phase").exists, "the job to end")
    assert session.result({"job_id": after})["status"] == states.SUCCEEDED
    assert _collected_for(session, after)["half.txt"] == "1\n"


def test_a_job_runs_as_long_as_its_command_does(lab):
    """Without its wrapper nobody will collect it. But it is at work, and it uses what
    the next job would need."""
    session = lab("ws")
    job = _start(lab, session)
    _kill(job.wrapper)

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING

    _kill(job.leader)
    assert session.result({"job_id": job.id})["status"] == states.FAILED
    assert _over_without_a_code(session, job.id, "killed")


def test_a_full_disk_leaves_an_exit_code_that_nobody_can_read(lab):
    session = lab("ws")
    job_id = _send(session, "echo 42 > out/answer.txt")
    phase = _work(lab, session, job_id) / job_id / ".phase"
    _until(lambda: phase.exists() and phase.read_text(), "the job to end")
    phase.write_text("")

    assert session.result({"job_id": job_id})["status"] == states.FAILED
    assert _over_without_a_code(session, job_id, "exit code")


def test_what_a_command_writes_there_itself_does_not_end_it(lab):
    session = lab("ws")
    job = _start(
        lab, session, "echo mine > .phase; until [ -e go ]; do sleep 0.1; done"
    )
    _until((job.directory / ".phase").exists, "the command to write that")

    assert session.result({"job_id": job.id})["status"] == states.RUNNING

    (job.directory / "go").touch()
    phase = job.directory / ".phase"
    _until(lambda: phase.read_text().startswith("done"), "the job to end")
    assert session.result({"job_id": job.id})["status"] == states.SUCCEEDED


# --------------------------------------------------------------------------
# whose process it is
# --------------------------------------------------------------------------


@pytest.fixture
def proc(lab) -> Path:
    """What Linux tells of processes. Here a test makes it up, on any system."""
    made = lab.sandboxes.with_name("proc")
    (made / "self" / "ns").mkdir(parents=True)
    (made / "self" / "cwd").symlink_to(lab.sandboxes.parent)
    (made / "self" / "ns" / "pid").symlink_to("pid:[4026531836]")
    (made / "sys" / "kernel" / "random").mkdir(parents=True)
    (made / "sys" / "kernel" / "random" / "boot_id").write_text("this boot\n")
    return made


def _tell(proc: Path, pid: int, state: str, directory: Path | str) -> None:
    (proc / str(pid)).mkdir()
    (proc / str(pid) / "stat").write_text(f"{pid} (a) name) {state} 1 {pid} {pid} 0\n")
    (proc / str(pid) / "cwd").symlink_to(directory)


@pytest.mark.parametrize(
    "state, whose, says",
    [
        ("S", "its own", states.RUNNING),
        # Nobody asks how it ended where the first process is only `sleep`.
        ("Z", "its own", states.FAILED),
        # The sandbox was started again, and the number was given to another one.
        ("S", "another's", states.FAILED),
    ],
    ids=["it runs", "a zombie", "another process"],
)
def test_a_process_with_the_number_of_a_job_may_not_be_the_job(
    lab, proc, state, whose, says
):
    session = lab("ws")
    job = _start(lab, session)
    for pid in (job.wrapper, job.leader):
        _tell(proc, pid, state, job.directory if whose == "its own" else lab.sandboxes)

    assert session.result({"job_id": job.id})["status"] == says
    assert _row(session, job.id)["status"] == says


def test_a_job_whose_directory_was_deleted_is_over(lab, proc):
    session = lab("ws")
    job_id = _send(session, "true")
    directory = _work(lab, session, job_id) / job_id
    _until((directory / ".phase").exists, "the job to end")
    shutil.rmtree(directory)

    reply = session.result({"job_id": job_id})

    assert reply["status"] == states.FAILED
    assert reply["hint"] == "submit it again if its results are still wanted"
    assert "hint" not in session.result({"job_id": job_id}), "nothing is left to fetch"
    assert _over_without_a_code(session, job_id, "its directory")
    assert session.status({})["live"] == 0


def test_a_job_can_be_at_work_in_a_directory_that_was_deleted(lab, proc):
    """By a command of another job, say. To the processes in it, it is still there, and
    what they do may cost money or write somewhere else."""
    session = lab("ws")
    job, beside = _start(lab, session), _start(lab, session)
    shutil.rmtree(job.directory)
    _tell(proc, job.wrapper, "S", f"{job.directory} (deleted)")
    _tell(proc, beside.wrapper, "S", beside.directory)

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING

    shutil.rmtree(proc / str(job.wrapper))
    _tell(proc, beside.leader, "S", f"{beside.directory}/old (deleted)")
    assert session.result({"job_id": job.id})["status"] == states.FAILED
    assert _over_without_a_code(session, job.id, "its directory")


def test_that_its_directory_was_deleted_is_not_enough(lab):
    """Whether somebody works in it is known only where there is a `/proc`."""
    session = lab("ws")
    job = _start(lab, session)
    shutil.rmtree(job.directory)

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING


def test_a_job_is_not_over_while_its_wrapper_is_at_work(lab, proc):
    """The command has ended. Its files are being packed, and the exit code comes last."""
    session = lab("ws")
    job = _start(lab, session)
    os.kill(job.wrapper, signal.SIGSTOP)
    _kill(job.leader)
    _tell(proc, job.wrapper, "T", job.directory)
    _tell(proc, job.leader, "Z", job.directory)

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING

    os.kill(job.wrapper, signal.SIGCONT)
    _until((job.directory / ".phase").exists, "the wrapper to go on")
    end = session.result({"job_id": job.id})
    assert end["status"] == states.FAILED and end["exit_code"], "it has one after all"


def _read_once(path: Path, then) -> threading.Thread:
    """Calls ``then`` when somebody reads this file, before they get what it returns."""
    path.unlink()
    os.mkfifo(path)

    def write():
        with path.open("w") as reader:
            reader.write(then())

    waiting = threading.Thread(target=write, daemon=True)
    waiting.start()
    return waiting


def test_a_job_that_ends_during_the_look_has_its_exit_code(lab):
    """There was none when the look began, and none of its processes when it went on."""
    session = lab("ws")
    job = _start(lab, session)
    _kill(job.wrapper, job.leader)

    def end():
        (job.directory / ".phase").write_text(f"done:0:1:{job.id}")
        return str(job.leader)

    _read_once(job.directory / ".launched" / f"command.{job.id}", end)

    assert session.result({"job_id": job.id})["exit_code"] == 0


def test_a_poll_waits_a_moment_for_a_job_to_end(lab):
    session = lab("ws")
    job = _start(lab, session)
    phase = job.directory / ".phase"
    phase.touch()

    def end():
        phase.unlink()
        phase.write_text(f"done:0:1:{job.id}")
        return ""

    _read_once(phase, end)

    assert session.result({"job_id": job.id})["exit_code"] == 0


def test_a_directory_that_cannot_be_entered_is_there(lab, proc):
    """Something is in its place, say. Only "no such file" says that it is gone."""
    session = lab("ws")
    job = _start(lab, session)
    job.directory.rename(job.directory.with_name("kept"))
    job.directory.write_text("")

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING


@pytest.mark.parametrize("other", ["processes", "machine"])
def test_a_number_from_elsewhere_proves_nothing(lab, proc, other):
    """A provider may run each command where the others cannot be seen."""
    session = lab("ws")
    job = _start(lab, session)
    _kill(job.wrapper, job.leader)
    if other == "processes":
        (proc / "self" / "ns" / "pid").unlink()
        (proc / "self" / "ns" / "pid").symlink_to("pid:[4026532999]")
    else:
        (proc / "sys" / "kernel" / "random" / "boot_id").write_text("another\n")

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING


def _lost(session, command: str = "echo 42 > out/answer.txt", **spec) -> dict:
    """The record of a job whose submit is refused, or gets no answer."""
    with pytest.raises(ComputeError):
        _send(session, command, **spec)
    return _rows(session)[-1]


# --------------------------------------------------------------------------
# a job that brings the directory of an earlier one
# --------------------------------------------------------------------------


def _with_all_that_it_left(lab, session, end: str) -> str:
    """A job that is over, and whose directory stays for the next one."""
    if end == "it was killed":
        job = _start(lab, session)
        _kill(job.wrapper, job.leader)
        job_id = job.id
    elif end == "it was never started":
        lab.fault("is refused", _LAUNCH)
        job_id = _lost(session)["job_id"]
    else:
        limit = {"timeout_seconds": 1} if end == "its time ran out" else {}
        then = "exec sleep 60" if limit else "exit 0"
        job_id = _send(session, f"echo 1 > out/earlier.txt; {then}", **limit)
        directory = _work(lab, session, job_id) / job_id
        _until((directory / ".phase").exists, "the earlier job to end")
    if end != "nobody has asked about it":
        assert session.result({"job_id": job_id})["status"] != states.RUNNING
    return job_id


#: On several lines. They come from memory by then, and not from the file that is new.
_GOES_ON = """\
{copy}
touch copied
until [ -e go ]; do sleep 0.1; done
echo 42 > out/answer.txt
"""


def _mark_of(directory: Path) -> str:
    phase = directory / ".phase"
    return phase.read_text().strip() if phase.exists() else ""


@pytest.mark.parametrize("copy", ["cp -a", "cp -rL"])
@pytest.mark.parametrize(
    "earlier",
    [
        "its time ran out",
        "it was killed",
        "it was never started",
        "nobody has asked about it",
    ],
)
def test_a_job_may_bring_all_that_an_earlier_one_left(lab, earlier, copy):
    """To go on from there. It gets the marks of that one too, its archive and its
    scripts. By them it was over while it was at work: on record it had the end and the
    files of the other one, and the next submit or stop took its directory away."""
    session = lab("ws")
    before = _with_all_that_it_left(lab, session, earlier)
    job_id = _send(session, _GOES_ON.format(copy=f"{copy} ../{before}/. ."))
    directory = _work(lab, session, job_id) / job_id
    _until((directory / "copied").exists, "the copy")

    for who in ("the agent", "the page"):
        reply = _by(session, who).result({"job_id": job_id})
        assert reply["status"] == states.RUNNING, reply
        assert _row(session, job_id)["status"] == states.RUNNING

    (directory / "go").touch()
    _until(lambda: _mark_of(directory).endswith(job_id), "the job to end")
    reply = session.result({"job_id": job_id})
    assert (reply["status"], reply["exit_code"]) == (states.SUCCEEDED, 0)
    assert _collected_for(session, job_id)["answer.txt"] == "42\n"


@pytest.mark.parametrize("earlier", ["its time ran out", "it was killed"])
def test_such_a_job_can_be_killed_as_well(lab, earlier):
    """Neither the mark nor the numbers of the other one say what became of it."""
    session = lab("ws")
    before = _with_all_that_it_left(lab, session, earlier)
    job_id = _send(session, _GOES_ON.format(copy=f"cp -a ../{before}/. ."))
    directory = _work(lab, session, job_id) / job_id
    _until((directory / "copied").exists, "the copy")
    marks = directory / ".launched"
    wrapper = int((marks / f"pid.{job_id}").read_text().split()[0])
    leader = int((marks / f"command.{job_id}").read_text())
    lab.jobs.append(_Job(job_id, directory, wrapper, leader))

    _kill(wrapper)
    assert session.result({"job_id": job_id})["status"] == states.RUNNING
    _kill(leader)
    assert session.result({"job_id": job_id})["status"] == states.FAILED

    assert _over_without_a_code(session, job_id, "killed")


def test_the_archive_of_an_earlier_job_is_not_taken_for_its_own(lab):
    """It has deleted `out/`, so there is none. The other one's was in its place."""
    session = lab("ws")
    before = _with_all_that_it_left(lab, session, "nobody has asked about it")
    job_id = _send(session, f"cp -a ../{before}/. .\nrm -r out")
    directory = _work(lab, session, job_id) / job_id
    _until(lambda: _mark_of(directory).endswith(job_id), "the job to end")

    reply = session.result({"job_id": job_id})

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, 0)
    assert "earlier.txt" not in _collected_for(session, job_id)
    assert session.result({"job_id": before})["status"] == states.SUCCEEDED
    assert _collected_for(session, before)["earlier.txt"] == "1\n"


# --------------------------------------------------------------------------
# a submit that went wrong
# --------------------------------------------------------------------------


@ANYONE
def test_a_job_that_was_never_started_is_over_once_that_is_certain(lab, who):
    """And it stays so, although the launch may only have been held up."""
    session = lab("ws")
    beside = _start(lab, session)
    lab.fault("is refused", _LAUNCH)
    lost = _lost(session, "touch ../it-ran")
    assert lost["status"] == states.UNKNOWN and "126" in lost["reason"]

    reply = _by(session, who).result({"job_id": lost["job_id"]})

    row = _row(session, lost["job_id"])
    assert reply["status"] == row["status"] == states.FAILED
    assert row["termination_reason"] == states.REASON_SUBMIT_REJECTED
    assert row["reason"] == lost["reason"], "what went wrong is still said"
    assert _page(session).status({})["live"] == 1
    launch = lab.sandboxes.with_name("refused").read_text()
    assert subprocess.run(["bash", "-c", launch]).returncode != 0
    assert session.result({"job_id": beside.id})["status"] == states.RUNNING
    assert not (beside.directory.parent / "it-ran").exists()

    # Its inputs are still there. They are of no use, and may be large.
    sent = beside.directory.with_name(lost["job_id"])
    assert (sent / "_openai4s_wrapper.sh").exists()
    _send(session, "true")
    assert not sent.exists()


def test_a_launch_whose_answer_was_lost_goes_on(lab):
    """What was meant to clear up after it took its script away. A job that had begun
    then ended with exit code 127."""
    session = lab("ws")
    lab.fault("is not answered", _LAUNCH)
    lost = _lost(
        session, "until [ -e go ]; do sleep 0.1; done; echo 42 > out/answer.txt"
    )
    assert lost["status"] == states.UNKNOWN

    assert session.result({"job_id": lost["job_id"]})["status"] == states.RUNNING
    directory = _work(lab, session, lost["job_id"]) / lost["job_id"]
    (directory / "go").touch()
    _until((directory / ".phase").exists, "the job to end")

    assert session.result({"job_id": lost["job_id"]})["status"] == states.SUCCEEDED
    assert _collected_for(session, lost["job_id"])["answer.txt"] == "42\n"


@pytest.mark.parametrize(
    "deletes",
    [".launched", ".launched std*.log *.sh"],
    ids=["the mark", "the logs and the scripts too"],
)
def test_a_job_that_deleted_what_shows_that_it_started_did_start(lab, deletes):
    """And nobody knows that it was started, because the submit had no answer."""
    session = lab("ws")
    lab.fault("is not answered", _LAUNCH)
    lost = _lost(session, f"rm -rf {deletes}; touch there; until [ -e go ]; do :; done")
    directory = _work(lab, session, lost["job_id"]) / lost["job_id"]
    _until((directory / "there").exists, "the command to have deleted them")

    assert session.result({"job_id": lost["job_id"]})["status"] == states.RUNNING

    assert _rows(session)[-1]["status"] == states.UNKNOWN, "that is still open"
    (directory / "go").touch()
    _until((directory / ".phase").exists, "the job to end")


def _spoil(stage, *_args, **_fields):
    (stage / "in.tar.gz").write_bytes(b"not an archive")


@ANYONE
@pytest.mark.parametrize(
    "fails", ["the archive", "the upload", "the end of the upload", "the launch"]
)
def test_a_record_that_leads_to_a_sandbox_stays_until_another_one_does(
    lab, proc, monkeypatch, who, fails
):
    """The sandbox was made for this job and bills. A stop of the job releases it, and
    nothing else on the page does. But nothing of the job runs, so it must not say so.
    """
    session = lab("ws")
    with monkeypatch.context() as patched:
        if fails == "the archive":
            patched.setattr(session, "_stage_inputs", _spoil)
        elif fails == "the upload":
            lab.fault("breaks", _UPLOAD)
        elif fails == "the end of the upload":
            # And with it perhaps some of the files. The job was started without them.
            lab.fault("is closed", _UPLOAD)
        else:
            lab.fault("is refused", _LAUNCH)
        lost = _lost(session)

    for _ in range(2):
        reply = _by(session, who).result({"job_id": lost["job_id"]})
        assert (reply["status"], reply["exit_code"]) == (states.UNKNOWN, None)
        assert reply["reason"] == lost["reason"]
        assert "cancel" in reply["hint"]
        assert _row(session, lost["job_id"])["status"] == states.UNKNOWN

    beside = _start(lab, session)
    assert _row(session, beside.id)["sandbox_id"] == lost["sandbox_id"]
    reply = _by(session, who).result({"job_id": lost["job_id"]})

    row = _row(session, lost["job_id"])
    assert reply["status"] == row["status"] == states.FAILED
    assert row["reason"] == lost["reason"]
    # A directory that is not there does not say whether the job was ever in it.
    never = states.REASON_SUBMIT_REJECTED
    cause = never if fails == "the launch" else states.REASON_NO_EXIT_CODE
    assert row["termination_reason"] == cause
    assert _page(session).status({})["live"] == 1


def test_a_stop_of_a_job_that_was_never_started_cancels_it(lab):
    session = lab("ws")
    lab.fault("is refused", _LAUNCH)
    lost = _lost(session)

    assert session.cancel({"job_id": lost["job_id"]}) == {"status": "cancelled"}

    assert _row(session, lost["job_id"])["status"] == states.CANCELLED
    assert not (lab.sandboxes / lost["sandbox_id"]).exists()


# --------------------------------------------------------------------------
# a sandbox that is over
# --------------------------------------------------------------------------


def _ended_and_running(lab, session) -> tuple[Path, str, _Job]:
    """A sandbox with two jobs. One of them has ended, and nobody has asked about it."""
    ended = _send(session, "echo 42 > out/answer.txt")
    sandbox = _work(lab, session, ended).parent
    _until((sandbox / "work" / ended / ".phase").exists, "the job to end")
    return sandbox, ended, _start(lab, session)


def _stop(session, how: str, job_id: str) -> dict:
    if how == "cancel":
        return session.cancel({"job_id": job_id})
    return session.close({"provider": "byoc:folders", "job_ids": [job_id]})


@pytest.mark.parametrize("asks", ["a poll", "cancel", "close"])
def test_a_sandbox_that_ended_by_itself_holds_no_job(lab, asks):
    """Its lifetime ran out, and nothing in it comes back. Every record kept its slot."""
    session = lab("ws")
    sandbox, ended, running = _ended_and_running(lab, session)
    (sandbox / "state").write_text("ended")

    if asks == "a poll":
        for job_id in (ended, running.id):
            assert session.result({"job_id": job_id})["status"] == states.FAILED
            assert _over_without_a_code(session, job_id, "its sandbox ended")
    elif asks == "cancel":
        assert _stop(session, asks, ended)["status"] == states.FAILED
    else:
        assert _stop(session, asks, ended)["sandbox_released"] is True

    assert _over_without_a_code(session, ended)
    assert _over_without_a_code(session, running.id)
    assert session.status({})["live"] == 0
    after = _send(session, "true")
    assert _work(lab, session, after).parent != sandbox


@pytest.mark.parametrize("answer", ["no such container", "it has ended"])
@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_two_stops_at_once_do_not_take_a_job_for_lost(lab, monkeypatch, stop, answer):
    """Two jobs are cancelled on the page, one right after the other. The second request
    finds no sandbox, or one that has ended, which is what Modal says. The first has just
    destroyed it, and has not said so yet."""
    session = lab("ws")
    one, other = _start(lab, session), _start(lab, session)
    sandbox = one.directory.parents[1]
    owner = (sandbox / "owner").read_text()
    page, looked, replies = _page(session), threading.Event(), []
    destroy, look = session._run_helper, page._run_helper
    second = threading.Thread(
        target=lambda: replies.append(_stop(page, stop, other.id)), daemon=True
    )

    def destroy_and_wait(provider, op, *args, **kwargs):
        reply = destroy(provider, op, *args, **kwargs)
        if op == "terminate":
            if answer == "it has ended":
                sandbox.mkdir()
                (sandbox / "owner").write_text(owner)
                (sandbox / "state").write_text("ended")
            second.start()
            assert looked.wait(30)
        return reply

    def look_and_tell(*args, **kwargs):
        try:
            return look(*args, **kwargs)
        finally:
            looked.set()

    monkeypatch.setattr(session, "_run_helper", destroy_and_wait)
    monkeypatch.setattr(page, "_run_helper", look_and_tell)

    assert session.cancel({"job_id": one.id})["status"] == states.CANCELLED

    second.join(30)
    assert _ends(session, one.id, other.id) == [(states.CANCELLED, None)] * 2
    [reply] = replies
    assert reply.get("sandbox_released", True) is True


# --------------------------------------------------------------------------
# a sandbox that nobody can ask about, and that may still be there
# --------------------------------------------------------------------------


def _is_out_of_reach(session, job_id, why: str) -> bool:
    row = _row(session, job_id)
    assert states.is_live(row["status"])
    assert why in row["reason"] and _has_words(row["reason"]), row["reason"]
    return True


@ANYONE
def test_what_was_in_a_stopped_sandbox_is_there_when_it_runs_again(lab, proc, who):
    """Docker stops its containers when it is restarted, and keeps their files. All of
    it went on record as lost, and `docker start` did not bring it back."""
    session = lab("ws")
    sandbox, ended, running = _ended_and_running(lab, session)
    _kill(running.wrapper, running.leader)
    (sandbox / "state").write_text("stopped")

    told = _by(session, who).result({"job_id": ended})

    assert (told["status"], told["exit_code"]) == (states.UNKNOWN, None)
    assert "docker start" in told["reason"]
    assert "start its sandbox again" in told["hint"]
    # Nobody has asked about the other one. Its record says so too.
    for job_id in (ended, running.id):
        assert _is_out_of_reach(session, job_id, "was stopped")

    (sandbox / "state").unlink()
    (proc / "self" / "ns" / "pid").unlink()
    (proc / "self" / "ns" / "pid").symlink_to("pid:[4026532999]")

    end = _by(session, who).result({"job_id": ended})
    assert (end["status"], end["exit_code"]) == (states.SUCCEEDED, 0)
    assert _collected_for(session, ended)["answer.txt"] == "42\n"
    # It was at work then, so it is over. In the sandbox nothing shows that now.
    end = _by(session, who).result({"job_id": running.id})
    assert end["status"] == states.FAILED
    assert _over_without_a_code(session, running.id, "none of its processes")
    assert _page(session).status({})["live"] == 0


@ANYONE
def test_a_sandbox_that_the_provider_does_not_know_may_still_run(lab, who):
    """The provider asks another Docker now, or with another token. The job went on
    record as lost, and so it stayed when the provider was set back. All the while its
    container ran, and nothing said that it might."""
    session = lab("ws")
    job = _start(lab, session, "until [ -e go ]; do sleep 0.1; done; echo 42 > out/a")
    elsewhere = lab.sandboxes.with_name("elsewhere")
    elsewhere.touch()

    told = _by(session, who).result({"job_id": job.id})

    assert (told["status"], told["exit_code"]) == (states.UNKNOWN, None)
    assert "may still be running and billing" in told["reason"]
    assert _is_out_of_reach(session, job.id, "does not know the sandbox")

    elsewhere.unlink()
    assert _by(session, who).result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["reason"] == "", "that is not true any more"
    (job.directory / "go").touch()
    _until((job.directory / ".phase").exists, "the job to end")
    assert _by(session, who).result({"job_id": job.id})["status"] == states.SUCCEEDED
    assert _collected_for(session, job.id)["a"] == "42\n"


WHY = pytest.mark.parametrize("why", ["it was stopped", "it is elsewhere"])


def _put_out_of_reach(lab, sandbox: Path, running: _Job, why: str) -> str:
    """Returns what the record of each job in there says from then on."""
    if why == "it was stopped":
        _kill(running.wrapper, running.leader)
        (sandbox / "state").write_text("stopped")
        return "was stopped"
    lab.sandboxes.with_name("elsewhere").touch()
    return "does not know the sandbox"


@WHY
@pytest.mark.parametrize("first", ["cancel", "close", "a poll"])
def test_a_cancel_gives_up_what_may_still_be_there_once_that_is_on_record(
    lab, why, first
):
    """Before that, it may be the first that anybody hears of it. After that it must not
    be refused again and again: the jobs would hold their slots for good."""
    session = lab("ws")
    sandbox, ended, running = _ended_and_running(lab, session)
    note = _put_out_of_reach(lab, sandbox, running, why)

    if first == "cancel":
        with pytest.raises(ComputeError) as refused:
            _stop(session, first, running.id)
        assert refused.value.indeterminate is True
        assert "Nothing was cancelled" in str(refused.value)
        assert "a cancel that comes now gives up" in str(refused.value).lower()
    elif first == "close":
        _stop(session, first, running.id)
    else:
        session.result({"job_id": ended})
    for job_id in (ended, running.id):
        assert _is_out_of_reach(session, job_id, note)
    assert sandbox.exists()

    reply = session.cancel({"job_id": running.id})

    assert session.status({})["live"] == 0
    assert reply["status"] == states.FAILED
    [beside] = reply["already_terminal"]
    assert beside["job_id"] == ended and "given up by this cancel" in beside["note"]
    if why == "it was stopped":
        for job_id in (ended, running.id):
            assert _over_without_a_code(session, job_id, "a cancel destroyed it")
        assert not sandbox.exists(), "nobody else would remove it"
        assert "this cancel has destroyed it" in reply["hint"]
        return
    for job_id in (ended, running.id):
        assert _over_without_a_code(session, job_id, "may still be running")
    assert "over on record only" in reply["hint"]
    # It is still named, and goes once the provider knows it again.
    lab.sandboxes.with_name("elsewhere").unlink()
    assert session.close({"provider": "byoc:folders"})["sandbox_released"] is True
    assert not sandbox.exists()


@WHY
def test_a_close_never_gives_up_what_may_still_be_there(lab, why):
    """Every script ends with one, whatever it was told of its jobs. It destroyed the
    results of a job that had finished, because a poll had just found its sandbox
    stopped, and said that all was released."""
    session = lab("ws")
    sandbox, ended, running = _ended_and_running(lab, session)
    note = _put_out_of_reach(lab, sandbox, running, why)
    assert session.result({"job_id": ended})["status"] == states.UNKNOWN

    for _ in range(3):
        reply = _stop(session, "close", running.id)
        assert (reply["released"], reply["sandbox_released"]) == ([], False)
        assert [job["job_id"] for job in reply["unreleased"]] == [running.id]
        assert "already_terminal" not in reply
        # Not that they may still be running: in a stopped sandbox nothing does.
        assert note in reply["hint"] and "a close never does" in reply["hint"]
        for job_id in (ended, running.id):
            assert _is_out_of_reach(session, job_id, note)
        assert sandbox.exists()

    (sandbox / "state").unlink(missing_ok=True)
    lab.sandboxes.with_name("elsewhere").unlink(missing_ok=True)
    assert session.result({"job_id": ended})["status"] == states.SUCCEEDED
    assert _collected_for(session, ended)["answer.txt"] == "42\n"


def test_a_stopped_sandbox_that_could_not_be_destroyed_is_still_there(lab, monkeypatch):
    """Docker did not answer when the cancel gave it up. The records must go on saying
    how to get at what is in there."""
    session = lab("ws")
    sandbox, ended, running = _ended_and_running(lab, session)
    _put_out_of_reach(lab, sandbox, running, "it was stopped")
    session.result({"job_id": ended})
    run = session._run_helper

    def refuses(provider, op, *args, **kwargs):
        if op == "terminate":
            raise ComputeError("no answer", indeterminate=True)
        return run(provider, op, *args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(session, "_run_helper", refuses)
        with pytest.raises(ComputeError):
            session.cancel({"job_id": running.id})

    for job_id in (ended, running.id):
        assert _is_out_of_reach(session, job_id, "was stopped")
    assert sandbox.exists()
    assert session.cancel({"job_id": running.id})["status"] == states.FAILED
    assert not sandbox.exists()


@pytest.mark.parametrize("held_by", ["the provider", "another request"])
def test_a_cancel_that_destroyed_nothing_does_not_say_to_cancel(
    web, cloud, vanishes, monkeypatch, held_by
):
    """The record goes on saying that the sandbox was stopped, and what to do: to cancel
    the job, for one. That was all that the answer said to the cancel that had failed.
    """
    job_id = web.submit()["job_id"]
    vanishes[""] = "stopped"
    status, body = web.press_cancel(job_id)
    assert status == 202 and "was stopped" in body["hint"]
    if held_by == "the provider":
        cloud.fail["terminate"] = "no answer"
    else:
        monkeypatch.setattr(ComputeManager, "_CANCEL_TIMEOUT_S", 0.3)
        monkeypatch.setattr(ComputeManager, "_stops_at", lambda *_at: 1)

    status, body = web.press_cancel(job_id)

    assert (status, body["outcome"]) == (202, "cancel_indeterminate")
    said = {
        "the provider": "the provider did not confirm that the sandbox of this job was",
        "another request": "another request is still at work",
    }[held_by]
    assert body["hint"].startswith(said) and _has_words(body["hint"])
    assert "no answer" not in json.dumps(body), "the provider's own words"
    assert "was stopped" in body["task"]["reason"]
    assert cloud.running == ["sbx-1"]
    cloud.fail.clear()
    monkeypatch.undo()


@pytest.mark.parametrize("answers", ["nobody", "for one job"])
def test_a_close_does_not_destroy_a_stopped_sandbox_that_gives_no_answer(
    agent, cloud, vanishes, answers
):
    """Docker was being restarted. The questions about the jobs got no answer, and that
    does not hold a stop up. It destroyed the files that only a cancel may give up."""
    ended, other = _rent(agent), _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": ended})
    vanishes.clear()
    cloud.finish(0, ended, answer_txt="42\n")
    silent = "wait:look" if answers == "nobody" else f"wait:look {other}"
    cloud.fail[silent] = "no answer"

    reply = _close(agent, ended, other)

    if answers == "for one job":
        # So it is not stopped any more, and it bills.
        assert reply["sandbox_released"] is True and cloud.running == []
        assert _ends(agent, ended, other) == [
            (states.SUCCEEDED, 0),
            (states.CANCELLED, None),
        ]
        return
    assert (reply["released"], reply["sandbox_released"]) == ([], False)
    assert "was stopped" in reply["hint"] and cloud.running == ["sbx-1"]
    for job_id in (ended, other):
        assert _is_out_of_reach(agent, job_id, "was stopped")
    cloud.fail.clear()
    assert agent.result({"job_id": ended})["status"] == states.SUCCEEDED


def test_a_cancel_destroys_a_stopped_sandbox_that_gives_no_answer(
    agent, cloud, vanishes
):
    """Somebody has been told that it was stopped. Without an answer the job would hold
    its slot for good."""
    job_id = _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": job_id})
    vanishes.clear()
    cloud.fail["wait:look"] = "no answer"

    agent.cancel({"job_id": job_id})

    assert cloud.running == [] and _ends(agent, job_id) == [(states.CANCELLED, None)]


def test_a_close_says_whose_sandbox_was_stopped(agent, cloud, vanishes):
    """It is that of an earlier job. The answer spoke of "this job" to an agent that had
    closed another one."""
    earlier = _rent(agent)
    vanishes[earlier] = "stopped"
    agent.result({"job_id": earlier})
    kept = cloud.sandboxes["sbx-1"]
    cloud.sandboxes["sbx-1"] = None
    later = _rent(agent)
    cloud.sandboxes["sbx-1"] = kept
    assert _row(agent, later)["sandbox_id"] == "sbx-2"

    reply = _close(agent, later)

    assert reply["released"] == [later]
    assert reply["hint"].startswith(f"{earlier}: the sandbox of this job was stopped")


def test_a_cancel_ends_when_there_is_no_stopped_sandbox_to_destroy(
    agent, cloud, vanishes
):
    """Somebody has removed it since the question about its jobs. Or the provider answers
    each question that it is stopped, and each order to destroy it that there is none:
    the cancel went on with that and never came back."""
    job_id = _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": job_id})
    cloud.refuse["terminate"] = "not_found"
    before = len(cloud.ops)

    def again():
        assert len(cloud.ops) < before + 9, "it goes on"
        cloud.before["terminate"] = again

    cloud.before["terminate"] = again

    reply = agent.cancel({"job_id": job_id})

    assert reply["status"] == states.FAILED
    assert reply["sandbox_unconfirmed"] == "sbx-1"
    assert "does not know sandbox" in reply["hint"]
    assert _over_without_a_code(agent, job_id, "does not know the sandbox")


def test_a_second_stop_leaves_it_to_the_first_to_say_what_was_lost(
    agent, cloud, vanishes, monkeypatch
):
    """Two people cancelled the jobs of a stopped sandbox. The first had destroyed it and
    had not yet written down that their files went with it. The second one called its job
    cancelled, as if that had been at work until then."""
    first, second = _rent(agent), _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": first})
    page, end = _page(agent), agent._end_out_of_reach
    waits, look = threading.Event(), page._stops_at
    other = threading.Thread(target=lambda: page.cancel({"job_id": second}))

    def seen(*at):
        waits.set()
        return look(*at)

    def while_the_other_one_is_there(*what):
        other.start()
        _until(lambda: waits.is_set() or not other.is_alive(), "the second cancel")
        return end(*what)

    monkeypatch.setattr(page, "_stops_at", seen)
    monkeypatch.setattr(agent, "_end_out_of_reach", while_the_other_one_is_there)

    assert agent.cancel({"job_id": first})["status"] == states.FAILED
    other.join(30)

    assert not other.is_alive() and cloud.running == []
    for job_id in (first, second):
        assert _over_without_a_code(agent, job_id, "a cancel destroyed it")


def test_a_stop_that_has_destroyed_it_does_not_wait_for_another(
    agent, cloud, monkeypatch
):
    """The other one is still asking a provider that hangs. Nobody can tell, the first
    would say in the end, although the provider had confirmed it."""
    job_id = _rent(agent)
    monkeypatch.setattr(agent, "_CANCEL_TIMEOUT_S", 0.3)

    with _page(agent)._at_work_on("fake", "sbx-1"):
        assert agent.cancel({"job_id": job_id})["status"] == states.CANCELLED

    assert cloud.running == []


@pytest.mark.parametrize("answers", [True, False], ids=["it answers", "no answer"])
def test_only_a_sandbox_that_was_stopped_is_said_to_have_been(agent, cloud, answers):
    """The provider had not known it for a while. The files went with it when it was
    destroyed, and the record said that somebody had stopped it."""
    waits = _collecting_failed(agent, cloud, 3)
    cloud.refuse["wait"] = "not_found"
    agent.result({"job_id": waits})
    assert _is_out_of_reach(agent, waits, "does not know the sandbox")
    cloud.refuse.clear()
    cloud.fail["wait" if answers else "wait:look"] = "stream reset"

    agent.cancel({"job_id": waits})

    assert cloud.running == [] and _ends(agent, waits) == [(states.FAILED, 3)]
    reason = _row(agent, waits)["reason"]
    because = "stream reset" if answers else "its sandbox could not be asked for them"
    assert because in reason and _has_words(reason), reason
    assert "stopped" not in reason


def test_a_provider_that_cannot_be_asked_decides_nothing(lab):
    session = lab("ws")
    job = _start(lab, session)
    state = job.directory.parents[1] / "state"
    state.write_text("stopped")
    lab.sandboxes.with_name("silent").touch()

    with pytest.raises(ComputeError, match="did not get through") as unanswered:
        session.result({"job_id": job.id})

    assert unanswered.value.error_kind == "transient"
    row = _row(session, job.id)
    assert row["status"] == states.RUNNING and not row["reason"]
    state.unlink()
    assert session.result({"job_id": job.id})["status"] == states.RUNNING


@pytest.mark.parametrize("asks", ["result", "cancel"])
def test_a_look_that_never_ran_is_not_taken_for_an_answer(lab, asks):
    """`docker exec` exits with 1 when Docker does not answer. That passed for a job that
    runs, so a cancel gave up all that a finished one had done."""
    session = lab("ws")
    job_id = _send(session, "echo 42 > out/answer.txt")
    _until((_work(lab, session, job_id) / job_id / ".phase").exists, "the job to end")
    lab.fault("is refused", "left=")  # once

    if asks == "result":
        with pytest.raises(ComputeError, match="did not get through"):
            session.result({"job_id": job_id})
        assert not _row(session, job_id)["reason"]

    assert getattr(session, asks)({"job_id": job_id})["status"] == states.SUCCEEDED
    assert _collected_for(session, job_id)["answer.txt"] == "42\n"


# --------------------------------------------------------------------------
# what the helper says when it cannot look
# --------------------------------------------------------------------------


class _Refuses:
    """A sandbox in which nothing can be run, and what the provider says about it."""

    token_scrub_regex = re.compile("(?!)")

    def __init__(self, failure, state, owner="this install"):
        self.failure, self.state, self.owner = failure, state, owner

    def read_owner(self, sandbox_id):
        return self.owner

    def exec(self, sandbox_id, argv, stdin=()):
        if isinstance(self.failure, Exception):
            raise self.failure
        return types.SimpleNamespace(stdout=[], wait=lambda: self.failure)

    def sandbox_state(self, sandbox_id):
        if isinstance(self.state, Exception):
            raise self.state
        return self.state


#: A job has a directory of its own, or is from before that. An older host does not say.
WHERE = pytest.mark.parametrize(
    "where",
    [{"workdir": "/work/job-1"}, {"workdir": None}, {}],
    ids=["its own directory", "the common one", "an older host"],
)


@WHERE
@pytest.mark.parametrize("state, gone", [("stopped", "stopped"), ("ended", "sandbox")])
@pytest.mark.parametrize(
    "failure", [1, ByocError("invalid_request", "it is over")], ids=["exit 1", "error"]
)
def test_the_helper_says_what_has_become_of_the_sandbox(where, state, gone, failure):
    """Not to a host that was upgraded in place and is still in memory: it would take
    any answer but an error for a job that runs."""
    sandbox = _Refuses(failure, state)
    if where:
        assert _ask_helper(sandbox, "wait", **where) == {
            "ok": True,
            "ready": False,
            "gone": gone,
        }
    else:
        with pytest.raises(ByocError) as refused:
            _ask_helper(sandbox, "wait")
        assert refused.value.kind == (
            "transient" if failure == 1 else "invalid_request"
        )


@WHERE
@pytest.mark.parametrize(
    "failure, kind, words",
    [
        (1, "transient", "exit 1"),
        # Its owner was read a moment before, so this is about something else.
        (ByocError("not_found", "no such task"), "transient", "no such task"),
        (ByocError("unauthorized", "token expired"), "unauthorized", "token expired"),
    ],
    ids=["exit 1", "not found", "another error"],
)
@pytest.mark.parametrize("state", ["running", OSError("no answer")], ids=str)
def test_a_look_that_failed_says_nothing_about_the_job(
    where, failure, kind, words, state
):
    with pytest.raises(ByocError) as refused:
        _ask_helper(_Refuses(failure, state), "wait", **where)
    assert refused.value.kind == kind and words in refused.value.msg


@pytest.mark.parametrize("op", ["submit", "wait", "tail", "terminate"])
@pytest.mark.parametrize(
    "owner, kind", [(None, "not_found"), ("another install", "ownership_mismatch")]
)
def test_a_sandbox_that_is_not_known_is_not_called_somebody_elses(op, owner, kind):
    sandbox = _Refuses(1, "running", owner)
    with pytest.raises(ByocError) as refused:
        _ask_helper(sandbox, op, workdir="/work/job-1")
    assert refused.value.kind == kind


def test_a_sandbox_that_goes_while_it_is_asked_is_not_known_either():
    sandbox = _Refuses(1, ByocError("not_found", "no such sandbox"))
    with pytest.raises(ByocError) as refused:
        _ask_helper(sandbox, "wait", workdir="/work/job-1")
    assert refused.value.kind == "not_found"


def test_a_job_from_before_is_over_too_once_its_sandbox_was_stopped(tmp_path):
    """Its launch left no word of its processes, so nothing in there tells."""

    class Runs(_Refuses):
        def exec(self, sandbox_id, argv, stdin=()):
            here = [arg.replace("/work", str(tmp_path)) for arg in argv]
            here = [arg.replace("sleep 2", "sleep 0.1") for arg in here]
            ran = subprocess.run(here, capture_output=True)
            return types.SimpleNamespace(
                stdout=iter([ran.stdout]), wait=lambda: ran.returncode
            )

    def look(**request):
        return _ask_helper(Runs(0, "running"), "wait", workdir=None, **request)

    assert look() == {"ok": True, "ready": False}
    assert look(was_stopped=True)["gone"] == "processes"
    (tmp_path / ".phase").write_text("done:0:1")
    assert look(was_stopped=True, probe_only=True)["ready"] is True


# --------------------------------------------------------------------------
# files that did not get here
# --------------------------------------------------------------------------


@pytest.mark.parametrize("asks", ["result", "cancel"])
@pytest.mark.parametrize("how", ["is cut off", "is closed"])
def test_a_download_that_broke_off_is_tried_again(lab, asks, how):
    """What had arrived was taken for the archive, and could not be read. That went on
    record as the end of a job that had done all its work."""
    session = lab("ws")
    job_id = _send(session, "echo 42 > out/answer.txt")
    _until((_work(lab, session, job_id) / job_id / ".phase").exists, "the job to end")
    lab.fault(how, _FILES)

    with pytest.raises(ComputeError, match="broke off"):
        getattr(session, asks)({"job_id": job_id})

    assert _row(session, job_id)["status"] == states.RUNNING
    assert session.result({"job_id": job_id})["status"] == states.SUCCEEDED
    assert _collected_for(session, job_id)["answer.txt"] == "42\n"


@pytest.mark.parametrize("what", ["/.phase", "_fired"], ids=["the mark", "the limits"])
def test_half_an_answer_is_not_the_end_of_a_job(lab, what):
    """`docker exec` ends with 0 if only its stream was closed. Half of 143 is 1, and
    without a word on its time limits the job had failed by itself. That is final."""
    session = lab("ws")
    job_id = _send(session, "echo 42 > out/answer.txt; sleep 60", timeout_seconds=1)
    _until((_work(lab, session, job_id) / job_id / ".phase").exists, "the job to end")
    lab.fault("is closed", what)

    reply = session.result({"job_id": job_id})

    assert not lab.sandboxes.with_name("fault").exists(), "it did not come to that"
    assert (reply["status"], reply["exit_code"]) == (states.TIMED_OUT, 124)
    assert _collected_for(session, job_id)["answer.txt"] == "42\n"


def test_an_archive_that_is_not_there_is_not_waited_for(lab):
    session = lab("ws")
    job_id = _send(session, "echo 42 > out/answer.txt")
    directory = _work(lab, session, job_id) / job_id
    _until((directory / ".phase").exists, "the job to end")
    (directory / "out.tar.gz").unlink()

    reply = session.result({"job_id": job_id})

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, 0)
    assert (
        _row(session, job_id)["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    )


class _Sends(_Refuses):
    """A sandbox whose job has ended. It sends this archive, and says this of its size."""

    def __init__(self, archive, size):
        super().__init__(0, "running")
        self.archive, self.size = archive, size

    def exec(self, sandbox_id, argv, stdin=()):
        output, code = b"", 0
        if argv == ["cat", "/work/job-1/out.tar.gz"]:
            output, code = self.archive
        elif argv == ["cat", "/work/job-1/.phase"]:
            output = b"done:0:7:job-1\n"
        elif "_fired" in argv[-1]:
            output = b"."
        elif "/out.tar.gz" in argv[-1]:
            if isinstance(self.size, Exception):
                raise self.size
            output, code = self.size
        return types.SimpleNamespace(stdout=iter([output]), wait=lambda: code)


@pytest.mark.parametrize(
    "size, is_there",
    [
        ((b"", 3), False),
        ((b"7\n", 0), True),
        ((b"", 0), True),
        ((b"", 255), True),
        (OSError("no answer"), True),
        ((b"", 127), True),
    ],
    ids=[
        "it is not",
        "it is",
        "an answer that was cut off",
        "exit 255",
        "no answer",
        "no `wc` there",
    ],
)
def test_only_the_sandbox_says_that_there_is_no_archive(size, is_there):
    """Then the job has none for good. After any other answer it is asked for again."""
    reply = _ask_helper(_Sends((b"", 1), size), "wait", workdir="/work/job-1")

    if is_there:
        assert (reply["ok"], reply["kind"]) == (False, "transient")
    else:
        assert (reply["ok"], reply["job_exit_code"]) == (True, 0)


@pytest.mark.parametrize(
    "size, whole",
    [
        ((b"8\n", 0), False),
        ((b"4\n", 0), True),
        ((b"", 127), True),
        ((b"", 255), False),
        ((b"", 0), False),
    ],
    ids=["there is more", "that is all", "no `wc` there", "exit 255", "cut off too"],
)
def test_an_archive_is_whole_if_as_much_has_arrived_as_there_is(size, whole):
    """An exit code of 0 does not prove it: `docker exec` ends with that as well if its
    stream was closed half way."""
    reply = _ask_helper(_Sends((b"half", 0), size), "wait", workdir="/work/job-1")

    if whole:
        assert (reply["ok"], reply["bytes_written"]) == (True, 4)
    else:
        assert (reply["ok"], reply["kind"]) == (False, "transient")
        assert "broke off" in reply["msg"] or "size" in reply["msg"], reply


# --------------------------------------------------------------------------
# what the manager makes of it
# --------------------------------------------------------------------------


@pytest.fixture
def vanishes(cloud, monkeypatch):
    """Lets the helper miss something of a job, or of every job with "" for its id."""
    missing: dict[str, str] = {}
    run = cloud._run

    def answer(op, stage):
        request = json.loads((stage / "req.json").read_text())
        reply = run(op, stage)
        job_id = (request.get("workdir") or "").rpartition("/")[2]
        what = missing.get(job_id, missing.get(""))
        if op == "wait" and what and not reply.get("ready"):
            return {"ok": True, "ready": False, "gone": what}
        return reply

    monkeypatch.setattr(cloud, "_run", answer)
    return missing


@ANYONE
@pytest.mark.parametrize("asked", ["the one that is cancelled", "another one"])
def test_a_poll_leaves_a_sandbox_that_is_being_destroyed_to_the_stop(
    agent, cloud, vanishes, who, asked
):
    """It is gone because of the stop, and nobody else knows that. The job would be on
    record as one that had failed before anybody cancelled it."""
    cancelled, beside = _rent(agent), _rent(agent)
    job_id = cancelled if asked == "the one that is cancelled" else beside
    seen = []

    def poll():
        vanishes[""] = "sandbox"
        seen.append(_by(agent, who).result({"job_id": job_id})["status"])

    for at in (cloud.before, cloud.after):
        at["terminate"] = poll

    assert agent.cancel({"job_id": cancelled})["status"] == states.CANCELLED

    assert seen == [states.RUNNING] * 2
    assert _ends(agent, cancelled, beside) == [(states.CANCELLED, None)] * 2
    reasons = [_row(agent, job)["termination_reason"] for job in (cancelled, beside)]
    assert reasons == [states.REASON_USER_CANCELLED, states.REASON_SANDBOX_DESTROYED]


def test_so_does_a_poll_before_the_stop_has_written_down_what_it_ended(
    agent, cloud, monkeypatch
):
    """The sandbox is gone by then, and the provider does not know it any more."""
    cancelled, beside = _rent(agent), _rent(agent)
    commit, seen = agent._commit_terminal, []

    def poll_first(*args, **fields):
        for row in _rows(agent):
            if states.is_live(row["status"]):
                seen.append(_page(agent).result({"job_id": row["job_id"]})["status"])
        return commit(*args, **fields)

    monkeypatch.setattr(agent, "_commit_terminal", poll_first)

    assert agent.cancel({"job_id": cancelled})["status"] == states.CANCELLED

    assert seen == [states.UNKNOWN] * 3, "both of them, and the second one again"
    assert _ends(agent, cancelled, beside) == [(states.CANCELLED, None)] * 2
    assert not any(_row(agent, job_id)["reason"] for job_id in (cancelled, beside))


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_that_could_not_be_written_down_leaves_no_job_running(
    agent, cloud, monkeypatch, stop
):
    """The disk was full when it came to that. The sandbox was gone, and every poll said
    that the job was running, for as long as this service lived."""
    job_id = _rent(agent)

    def full_disk(*_args, **_fields):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patched:
        patched.setattr(agent, "_commit_terminal", full_disk)
        with pytest.raises(sqlite3.OperationalError):
            if stop == "cancel":
                agent.cancel({"job_id": job_id})
            else:
                _close(agent, job_id)
    assert cloud.running == []

    for who in (agent, _page(agent)):
        told = who.result({"job_id": job_id})
        assert told["status"] == states.UNKNOWN
        assert "cancel the job once more" in told["hint"]
    row = _row(agent, job_id)
    assert row["status"] == states.RUNNING and _has_words(row["reason"])
    assert agent.cancel({"job_id": job_id}) == {"status": "cancelled"}
    row = _row(agent, job_id)
    assert (row["status"], row["reason"]) == (states.CANCELLED, "")


@pytest.mark.parametrize("asks", ["result", "cancel"])
def test_a_submit_at_the_same_time_has_not_ended_a_job(agent, cloud, vanishes, asks):
    """So it is no reason to wait, or to say that the job was cancelled."""
    gone = _rent(agent)
    vanishes[gone] = "processes"
    seen = []
    cloud.before["submit"] = lambda: seen.append(
        getattr(_page(agent), asks)({"job_id": gone})["status"]
    )

    beside = _rent(agent)

    assert seen == [states.FAILED]
    assert _over_without_a_code(agent, gone)
    assert _row(agent, beside)["status"] == states.RUNNING


def _collecting_failed(agent, cloud, exit_code, **limit) -> str:
    """A job that is over, whose files a cancel could not bring back."""
    job_id = _rent(agent)
    cloud.finish(exit_code, job_id, answer_txt="42\n")
    cloud.markers.update(limit)
    cloud.fail["wait"] = "stream reset"
    with pytest.raises(ComputeError):
        agent.cancel({"job_id": job_id})
    cloud.fail.clear()
    return job_id


@ANYONE
@pytest.mark.parametrize("what", ["processes", "directory", "sandbox"])
@pytest.mark.parametrize(
    "exit_code, limit, ended_as",
    [
        (0, {}, states.FAILED),
        (3, {}, states.FAILED),
        (124, {"job_timeout_fired": True}, states.TIMED_OUT),
    ],
)
def test_an_exit_code_that_was_read_outlives_the_files(
    agent, cloud, vanishes, who, what, exit_code, limit, ended_as
):
    """The next look found nothing any more, and the job went on record as one that had
    left no exit code and of which nobody knows how it ended."""
    job_id = _collecting_failed(agent, cloud, exit_code, **limit)
    cloud.sandboxes["sbx-1"][f"/work/{job_id}"].clear()
    vanishes[job_id] = what

    reply = _by(agent, who).result({"job_id": job_id})

    row = _row(agent, job_id)
    for told in (reply, row):
        assert (told["status"], told["exit_code"]) == (ended_as, exit_code)
        assert "not found any more: stream reset" in told["reason"]
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert _has_words(row["reason"])
    again = agent.result({"job_id": job_id})
    assert again["reason"] == row["reason"]
    assert "hint" not in again, "its files are not in the sandbox any more"


@pytest.mark.parametrize(
    "who, left, usable",
    [("the agent", 3000, True), ("the agent", 0, False), ("the page", 3000, False)],
    ids=["it has time", "it has none", "nobody knows of it"],
)
def test_its_sandbox_is_offered_only_to_a_job_that_would_get_it(
    agent, cloud, vanishes, who, left, usable
):
    """The launch never happened, and the sandbox that was made for it bills. Another
    submit goes there only if this manager keeps it for the next job, and it has time
    for one. After a restart, or at the end of its lifetime, only a cancel helps."""
    cloud.fail["submit"] = "the connection was cut"
    with pytest.raises(ComputeError):
        _rent(agent)
    cloud.fail.clear()
    agent._sandbox_deadlines["fake"] = time.time() + left
    [row] = _rows(agent)
    vanishes[""] = "launch"

    told = (agent if who == "the agent" else _page(agent)).result(
        {"job_id": row["job_id"]}
    )

    assert (told["status"], told["error_kind"]) == (states.UNKNOWN, "unknown_state")
    assert "a cancel destroys that" in told["hint"]
    assert ("or submit the job again" in told["hint"]) is usable


@pytest.mark.parametrize("lost", ["the job", "the answer to its submit"])
def test_a_job_that_is_to_be_submitted_again_needs_another_key(
    agent, cloud, vanishes, lost
):
    """`.result()` said to submit it again. With its idempotency key that was refused, and
    the refusal said to "reconcile it instead of submitting again"."""
    spec = {"provider": "byoc:fake", "command": "train.py", "idempotency_key": "run 1"}
    if lost == "the job":
        agent.submit(spec)
        vanishes[""] = "directory"
    else:
        cloud.fail["submit"] = "the connection was cut"
        with pytest.raises(ComputeError):
            agent.submit(spec)
        cloud.fail.clear()
        vanishes[""] = "launch"
    [first] = _rows(agent)
    assert "submit" in agent.result({"job_id": first["job_id"]})["hint"]

    with pytest.raises(ComputeError, match="submit this one under another key$") as no:
        agent.submit(spec)

    assert no.value.error_kind == "duplicate_request"
    assert first["job_id"] in str(no.value) and "reconcile" not in str(no.value)
    assert agent.submit(spec | {"idempotency_key": "run 2"})["status"] == states.RUNNING


def test_a_job_that_was_started_does_not_end_for_want_of_a_trace(
    agent, cloud, vanishes
):
    """Its submit was answered. It has deleted them itself, then, and may be at work."""
    job_id = _rent(agent)
    vanishes[job_id] = "launch"

    assert agent.result({"job_id": job_id})["status"] == states.RUNNING
    assert _row(agent, job_id)["status"] == states.RUNNING

    assert agent.cancel({"job_id": job_id}) == {"status": "cancelled"}


@pytest.mark.parametrize("missing", ["launch", "directory"])
def test_a_stop_cancels_a_job_of_which_nobody_knows_that_it_started(
    agent, cloud, vanishes, missing
):
    """That is what the person asked for. "Failed" would say that it had run."""
    cloud.fail["submit"] = "the connection was cut"
    with pytest.raises(ComputeError):
        _rent(agent)
    cloud.fail.clear()
    [lost] = _rows(agent)
    vanishes[""] = missing

    assert agent.cancel({"job_id": lost["job_id"]}) == {"status": "cancelled"}

    row = _row(agent, lost["job_id"])
    assert row["termination_reason"] == states.REASON_USER_CANCELLED


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_records_a_job_that_was_gone_before_it(agent, cloud, vanishes, stop):
    gone, target = _rent(agent), _rent(agent)
    vanishes[gone] = "processes"

    if stop == "cancel":
        reply = agent.cancel({"job_id": target})
    else:
        reply = _close(agent, target)

    assert [job["job_id"] for job in reply["already_terminal"]] == [gone]
    assert _over_without_a_code(agent, gone, "go with its sandbox")
    assert _row(agent, target)["status"] == states.CANCELLED
    assert cloud.running == []


def test_a_stop_ends_nothing_while_that_is_news_for_one_job(agent, cloud, vanishes):
    """One of them had it on record, from before the sandbox was started again and got
    the other. A stop destroys the sandbox for both, so it has to be told of both."""
    told = _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": told})
    vanishes.clear()
    untold = _rent(agent)
    vanishes[""] = "stopped"

    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        agent.cancel({"job_id": told})

    assert cloud.running == ["sbx-1"]
    for job_id in (told, untold):
        assert _is_out_of_reach(agent, job_id, "was stopped")
    assert agent.cancel({"job_id": told})["status"] == states.FAILED
    assert _ends(agent, told, untold) == [(states.FAILED, None)] * 2
    assert cloud.running == []


def test_a_sandbox_that_turns_up_stopped_is_news(agent, cloud, vanishes):
    """That the provider did not know it was all that had been said. Now it can be started
    again, and what is in there collected."""
    job_id = _rent(agent)
    cloud.refuse["wait"] = "not_found"
    agent.result({"job_id": job_id})
    assert _is_out_of_reach(agent, job_id, "does not know the sandbox")
    cloud.refuse.clear()
    vanishes[""] = "stopped"

    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        agent.cancel({"job_id": job_id})

    assert _is_out_of_reach(agent, job_id, "was stopped")
    assert cloud.running == ["sbx-1"]


def test_another_note_does_not_hide_that_a_sandbox_was_stopped(agent, cloud, vanishes):
    """Then docker did not know it for a while. Once it runs again, nothing in there shows
    that the job cannot be at work any more, and it was said to be running for good."""
    job_id = _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": job_id})
    vanishes.clear()
    cloud.refuse["wait"] = "not_found"
    agent.result({"job_id": job_id})
    assert _is_out_of_reach(agent, job_id, "does not know the sandbox")
    cloud.refuse.clear()

    _page(agent).result({"job_id": job_id})

    assert cloud.requests[-1][1]["was_stopped"] is True


def test_a_job_that_is_over_answers_for_the_others_too(agent, cloud):
    """Its files arrive. If the record of the other one went on saying that nobody can
    reach their sandbox, the first cancel of the next outage would give that one up."""
    ended, other = _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="42\n")
    cloud.refuse["wait"] = "not_found"
    agent.result({"job_id": ended})
    assert _is_out_of_reach(agent, other, "does not know the sandbox")
    cloud.refuse.clear()

    assert agent.result({"job_id": ended})["status"] == states.SUCCEEDED

    assert not _row(agent, other)["reason"]
    cloud.refuse["wait"] = "not_found"
    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        agent.cancel({"job_id": other})
    assert _is_out_of_reach(agent, other, "does not know the sandbox")


@pytest.mark.parametrize("why", ["stopped", "unknown"])
def test_an_answer_of_a_sandbox_is_good_for_all_jobs_in_there(
    agent, cloud, vanishes, why
):
    """It came back, and one job was asked about. The page went on to say of the other
    one that nobody could reach it, and what to do. The next time that was true, the
    first cancel gave up both."""
    asked, other = _rent(agent), _rent(agent)

    def outage():
        if why == "stopped":
            vanishes[""] = why
        else:
            cloud.refuse["wait"] = "not_found"

    outage()
    agent.result({"job_id": asked})
    assert agent._out_of_reach(_row(agent, other))
    cloud.refuse.clear()
    if why == "stopped":
        vanishes[""] = "processes"  # what was at work there is not any more

    agent.result({"job_id": asked})

    assert _ends(agent, other) == [(states.RUNNING, None)]
    assert not _row(agent, other)["reason"]
    outage()
    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        agent.cancel({"job_id": other})
    assert cloud.running == ["sbx-1"]


def test_an_answer_from_before_an_outage_takes_nothing_back(
    agent, cloud, vanishes, monkeypatch
):
    """The sandbox was stopped while that was on its way, and another poll found it out."""
    asked, other = _rent(agent), _rent(agent)
    heard = agent._heard_from

    def late(rows):
        vanishes[""] = "stopped"
        _page(agent).result({"job_id": other})
        return heard(rows)

    monkeypatch.setattr(agent, "_heard_from", late)

    assert agent.result({"job_id": asked})["status"] == states.RUNNING

    for job_id in (asked, other):
        assert _is_out_of_reach(agent, job_id, "was stopped")


def test_an_answer_takes_back_only_what_was_noted_before_it(
    agent, cloud, vanishes, monkeypatch
):
    """The provider had not known the sandbox for a while. While the answer that it is
    back was on its way, the sandbox was stopped, and another poll found that out."""
    asked, other = _rent(agent), _rent(agent)
    cloud.refuse["wait"] = "not_found"
    agent.result({"job_id": asked})
    assert _is_out_of_reach(agent, other, "does not know the sandbox")
    cloud.refuse.clear()
    heard = agent._heard_from

    def late(rows):
        vanishes[""] = "stopped"
        _page(agent).result({"job_id": other})
        return heard(rows)

    monkeypatch.setattr(agent, "_heard_from", late)

    assert agent.result({"job_id": asked})["status"] == states.RUNNING

    for job_id in (asked, other):
        assert _is_out_of_reach(agent, job_id, "was stopped")


def test_a_job_that_was_never_started_says_so_again(agent, cloud, vanishes):
    """Its record went on saying that its sandbox was stopped, and to start that again,
    long after somebody had."""
    cloud.fail["submit"] = "the connection was cut"
    with pytest.raises(ComputeError):
        _rent(agent)
    cloud.fail.clear()
    [lost] = _rows(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": lost["job_id"]})
    assert _is_out_of_reach(agent, lost["job_id"], "was stopped")
    vanishes[""] = "launch"

    told = agent.result({"job_id": lost["job_id"]})

    assert "the connection was cut" in told["reason"]
    assert _row(agent, lost["job_id"])["reason"] == lost["reason"]


def test_a_cancel_does_not_act_on_what_another_one_writes_meanwhile(
    agent, cloud, vanishes, monkeypatch
):
    """Two people press it, or a page twice. The second one had begun before anybody was
    told that the results are still there, and it destroyed them."""
    ended, target = _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="42\n")
    phase = cloud.sandboxes["sbx-1"][f"/work/{ended}"].pop("phase")
    vanishes[""] = "stopped"
    page, look, first = _page(agent), ComputeManager._is_destroyed, []

    def after_the_other_one(self, *at):
        if self is page and not first:
            first.append(True)
            with pytest.raises(ComputeError, match="Nothing was cancelled"):
                agent.cancel({"job_id": target})
        return look(self, *at)

    monkeypatch.setattr(ComputeManager, "_is_destroyed", after_the_other_one)
    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        page.cancel({"job_id": target})

    assert first and cloud.running == ["sbx-1"]
    vanishes.clear()
    cloud.sandboxes["sbx-1"][f"/work/{ended}"]["phase"] = phase
    assert agent.result({"job_id": ended})["status"] == states.SUCCEEDED


@pytest.mark.parametrize("asks", ["result", "cancel"])
def test_a_job_that_comes_after_the_answer_is_not_meant(
    agent, cloud, vanishes, monkeypatch, asks
):
    """Somebody has started the sandbox again by then, and the job runs. With the note
    on it, the next poll would take it for one that had been stopped."""
    first, later = _rent(agent), []
    vanishes[first] = "stopped"
    if asks == "result":
        cloud.after["wait"] = lambda: later.append(_rent(agent))
        agent.result({"job_id": first})
    else:
        leave = agent._another_stop_destroys

        def leave_and_let_in(*at):
            later.append(_rent(agent))
            return leave(*at)

        monkeypatch.setattr(agent, "_another_stop_destroys", leave_and_let_in)
        with pytest.raises(ComputeError):
            agent.cancel({"job_id": first})

    assert _is_out_of_reach(agent, first, "was stopped")
    assert _row(agent, later[0])["sandbox_id"] == "sbx-1"
    assert not _row(agent, later[0])["reason"]
    assert agent.result({"job_id": later[0]})["status"] == states.RUNNING


def test_a_cancel_does_not_give_up_a_job_that_comes_after_the_answer(
    agent, cloud, monkeypatch
):
    """The provider has taken it in, so it does know the sandbox by then. Nobody has
    destroyed that, and the job runs in it."""
    first, later = _rent(agent), []
    cloud.refuse["wait"] = "not_found"
    with pytest.raises(ComputeError, match="Nothing was cancelled"):
        agent.cancel({"job_id": first})
    leave = agent._another_stop_destroys

    def leave_and_let_in(*at):
        later.append(_rent(agent))
        return leave(*at)

    monkeypatch.setattr(agent, "_another_stop_destroys", leave_and_let_in)

    reply = agent.cancel({"job_id": first})

    cloud.refuse.clear()
    assert _ends(agent, first, *later) == [(states.FAILED, None), ("running", None)]
    assert not reply.get("released") and cloud.running == ["sbx-1"]


def test_nor_is_a_job_that_is_still_on_its_way(agent, cloud):
    """Its record names no sandbox yet, and that one will not take it any more."""
    first = _rent(agent)

    def poll():
        cloud.expire()
        assert agent.result({"job_id": first})["status"] == states.UNKNOWN

    cloud.before["submit"] = poll
    later = _rent(agent)

    assert _is_out_of_reach(agent, first, "does not know")
    assert _row(agent, later)["sandbox_id"] == "sbx-2"
    assert not _row(agent, later)["reason"]


def test_a_provider_that_was_uninstalled_ends_no_job(agent, cloud):
    """That it is not there says nothing about its sandboxes."""
    job_id = _rent(agent)
    provider = agent._providers.pop("fake")

    for _ in range(3):
        with pytest.raises(ComputeError, match="not configured"):
            agent.cancel({"job_id": job_id})
        assert _row(agent, job_id)["status"] == states.RUNNING

    agent._providers["fake"] = provider
    assert agent.cancel({"job_id": job_id}) == {"status": "cancelled"}


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_waits_for_another_one_but_not_without_an_end(
    agent, cloud, monkeypatch, stop
):
    """The other one may be collecting files for minutes, or hang itself. That the
    sandbox is not to be found is its doing, then, and no reason to call it lost."""
    job_id = _rent(agent)
    cloud.expire()
    others = iter([1] * 20)
    monkeypatch.setattr(agent, "_CANCEL_TIMEOUT_S", 0.5)
    monkeypatch.setattr(agent, "_stops_at", lambda *_at: next(others, 0))

    if stop == "cancel":
        with pytest.raises(ComputeError, match="another request") as refused:
            agent.cancel({"job_id": job_id})
        assert refused.value.indeterminate is True and _has_words(str(refused.value))
    else:
        assert _close(agent, job_id)["sandbox_released"] is False

    assert next(others, 0), "it waited until the other one had left"
    row = _row(agent, job_id)
    assert row["status"] == states.RUNNING
    assert row["reason"].startswith("another request") and _has_words(row["reason"])


def test_files_that_stay_away_are_not_given_up_for_the_next_job(agent, cloud, vanishes):
    """The sandbox stopped between the two questions. It is the files of the first job
    that the caller has to hear about: the next stop gives those up."""
    ended, target = _rent(agent), _rent(agent)
    cloud.finish(0, ended, answer_txt="42\n")
    cloud.fail["wait"] = "stream reset"
    vanishes[target] = "stopped"

    with pytest.raises(ComputeError, match="stream reset"):
        agent.cancel({"job_id": target})

    assert _row(agent, ended)["reason"].startswith("harvest pending")
    assert cloud.running == ["sbx-1"]


@pytest.mark.parametrize("where", ["alone", "beside another job"])
@pytest.mark.parametrize("asks", ["result", "cancel"])
@pytest.mark.parametrize(
    "why, note, whereabouts",
    [
        ("stopped", "was stopped", "it had been stopped, and has been destroyed since"),
        ("unknown", "does not know the sandbox", "may still be running and billing"),
    ],
    ids=["stopped", "unknown"],
)
def test_files_that_a_stop_has_waited_for_are_given_up_once_that_is_on_record(
    agent, cloud, vanishes, asks, why, note, whereabouts, where
):
    """Meanwhile the sandbox went out of reach. The record of this job said only that it
    waits for its files, so nobody learned that a container has to be started again, and
    the next cancel destroyed it."""
    waits = _collecting_failed(agent, cloud, 3)
    cloud.sandboxes["sbx-1"][f"/work/{waits}"].clear()
    others = [] if where == "alone" else [_rent(agent)]
    if why == "stopped":
        vanishes[""] = why
    else:
        cloud.refuse["wait"] = "not_found"

    if asks == "result":
        assert agent.result({"job_id": waits})["status"] == states.UNKNOWN
    else:
        with pytest.raises(ComputeError, match="Nothing was cancelled"):
            agent.cancel({"job_id": waits})
    for job_id in (waits, *others):
        assert _is_out_of_reach(agent, job_id, note)
    assert _row(agent, waits)["reason"].startswith("harvest pending: ")
    assert cloud.running == ["sbx-1"]

    assert agent.cancel({"job_id": waits})["status"] == states.FAILED

    assert _ends(agent, waits, *others) == [(states.FAILED, 3)] + [
        (states.FAILED, None) for _ in others
    ]
    row = _row(agent, waits)
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert whereabouts in row["reason"] and _has_words(row["reason"]), row["reason"]
    # `docker start` would find nothing any more, or is not what helps.
    assert "docker start" not in row["reason"]


@pytest.mark.parametrize("stop", ["cancel", "close"])
@pytest.mark.parametrize("kept_by", ["the provider", "the files of another job"])
def test_files_are_given_up_with_their_sandbox_and_not_before(
    agent, cloud, stop, kept_by
):
    """The second stop gave them up on record and only then asked to destroy the sandbox.
    When that failed, the files were still there, and no poll would fetch them."""
    waits = _collecting_failed(agent, cloud, 0)
    cloud.fail["wait"] = "stream reset"
    if kept_by == "the provider":
        cloud.fail["terminate"] = "no answer"
        others = []
    else:
        others = [_rent(agent)]
        cloud.finish(0, others[0], answer_txt="43\n")

    if stop == "cancel":
        with pytest.raises(ComputeError):
            agent.cancel({"job_id": waits})
    else:
        assert _close(agent, waits)["sandbox_released"] is False

    for job_id in (waits, *others):
        row = _row(agent, job_id)
        assert (row["status"], row["reason"]) == (
            states.RUNNING,
            "harvest pending: stream reset",
        )
    assert cloud.running == ["sbx-1"]
    cloud.fail.clear()
    assert agent.result({"job_id": waits})["status"] == states.SUCCEEDED
    assert _collected_for(agent, waits) == {"answer.txt": "42\n"}


@pytest.mark.parametrize("asks", ["result", "cancel", "close"])
@pytest.mark.parametrize("why", ["stopped", "unknown"])
def test_an_answer_is_good_for_a_job_that_waits_for_its_files_too(
    agent, cloud, vanishes, why, asks
):
    """Its record went on saying that nobody could reach the sandbox. The page asked
    whether to end it on record only, and the cancel destroyed a sandbox that ran."""
    waits, other = _collecting_failed(agent, cloud, 3), _rent(agent)
    if why == "stopped":
        vanishes[other] = why
    else:
        cloud.refuse["wait"] = "not_found"
    agent.result({"job_id": other})
    for job_id in (waits, other):
        assert agent._out_of_reach(_row(agent, job_id))
    cloud.refuse.clear()
    vanishes.clear()
    # What had come to a stop with the sandbox is not at work any more.
    vanishes[other] = "processes" if why == "stopped" and asks == "result" else ""
    cloud.fail[f"wait {waits}"] = "stream reset"
    cloud.fail["terminate"] = "no answer"

    if asks == "result":
        agent.result({"job_id": other})
    elif asks == "cancel":
        with pytest.raises(ComputeError):
            agent.cancel({"job_id": other})
    else:
        assert _close(agent, other)["sandbox_released"] is False

    assert _row(agent, waits)["reason"] == "harvest pending: stream reset"
    assert not agent._out_of_reach(_row(agent, other))


def test_a_job_that_waited_for_its_files_gets_them_from_a_sandbox_that_runs_again(
    agent, cloud, vanishes
):
    waits = _collecting_failed(agent, cloud, 3)
    vanishes[""] = "stopped"
    files = dict(cloud.sandboxes["sbx-1"][f"/work/{waits}"])
    cloud.sandboxes["sbx-1"][f"/work/{waits}"].clear()
    agent.result({"job_id": waits})
    vanishes.clear()
    cloud.sandboxes["sbx-1"][f"/work/{waits}"].update(files)

    reply = agent.result({"job_id": waits})

    assert (reply["status"], reply["exit_code"]) == (states.FAILED, 3)
    assert _collected_for(agent, waits) == {"answer.txt": "42\n"}
    assert _row(agent, waits)["reason"] == ""


def test_a_sandbox_without_a_job_is_not_forgotten_either(agent, cloud):
    """All its jobs had been collected. The provider does not know it any more, and
    whoever closes the session is told that it may go on billing."""
    job_id = _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    agent.result({"job_id": job_id})
    cloud.expire()

    reply = _close(agent, job_id)

    assert reply["sandbox_released"] is False
    assert "may still be running and billing" in reply["hint"]
    assert "on record only" not in reply["hint"], "none was live"
    assert _ends(agent, job_id) == [(states.SUCCEEDED, 0)]


def test_a_job_from_before_ends_when_its_sandbox_was_stopped(agent, cloud, vanishes):
    """Once somebody has started that again, the record alone shows it."""
    old = _rent(agent)
    get_store(agent.cfg.db_path).update_compute_job(old, workdir=None)
    page = _page(agent)
    vanishes[""] = "stopped"
    assert page.result({"job_id": old})["status"] == states.UNKNOWN
    assert cloud.requests[-1][1]["was_stopped"] is False
    vanishes[""] = "processes"

    assert page.result({"job_id": old})["status"] == states.FAILED

    assert cloud.requests[-1][1]["was_stopped"] is True
    assert _over_without_a_code(agent, old, "none of its processes")
    assert _row(agent, old)["reason"].endswith(" in: /work")


def test_a_helper_that_cannot_tell_does_not_call_a_stopped_job_running(
    agent, cloud, vanishes
):
    """It is a release behind, say, and knows nothing of a sandbox that was stopped."""
    job_id = _rent(agent)
    vanishes[""] = "stopped"
    agent.result({"job_id": job_id})
    vanishes.clear()

    assert agent.result({"job_id": job_id})["status"] == states.UNKNOWN

    assert _is_out_of_reach(agent, job_id, "was stopped")
