"""A sandbox job that is not there any more must not stay on record as running.

A sandbox job is over when its wrapper has written the exit code. A poll waited for
that and for nothing else. But a wrapper can be killed, the directory of a job can be
deleted, a launch can fail, and a whole sandbox can end: its lifetime runs out, or
somebody removes it. Then no exit code ever comes. Each poll said `running`, and the
job held its slot until a stop destroyed the sandbox, with the jobs that were well.

Now the helper looks for what is left of the job, and only what is certain counts:

  * while its wrapper or its command is there, the job is running;
  * when neither is, nobody will learn how it went. The record says so and ends;
  * one that was never started is told apart, because it can simply be sent again;
  * a look that fails, or that cannot tell, changes nothing.

In the first part the manager, the helper and the wrapper are the shipped ones and the
commands really run. Only the sandboxes are not: they are folders.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import NamedTuple

import pytest

from openai4s.compute import states
from openai4s.compute.manager import ComputeError
from tests import test_compute_shared_sandbox as shared
from tests.test_compute_cancel_ended_job import _has_words, _until
from tests.test_compute_shared_sandbox import _by, _collected_for, _ends, _send, _work
from tests.test_compute_warm_sandbox import _close, _page, _rent, _row, _rows

# The provider is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

folders, cloud, agent = shared.folders, shared.cloud, shared.agent
ANYONE = shared.ANYONE

#: What can go wrong with the sandboxes of `folders`. A file beside them says what is
#: to happen to the next command that contains a text. Docker words it like this: a
#: container that is not there has no owner, and one that has stopped runs nothing.
_FAULTS = """

from openai4s_compute_provider import ByocError


class PROVIDER(PROVIDER):
    def _is_over(self, sandbox_id):
        there = ROOT / sandbox_id
        return not (there / "owner").exists() or (there / "stopped").exists()

    def has_ended(self, sandbox_id):
        if ROOT.with_name("silent").exists():
            raise OSError("no answer")
        return self._is_over(sandbox_id)

    def read_owner(self, sandbox_id):
        owner = ROOT / sandbox_id / "owner"
        return owner.read_text() if owner.exists() else None

    def exec(self, sandbox_id, argv, stdin=()):
        if self._is_over(sandbox_id):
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
        output = output[: len(output) // 2] if how == "is cut off" else b""
        return types.SimpleNamespace(stdout=iter([output]), wait=lambda: 255)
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


@pytest.mark.parametrize("ended", [True, False], ids=["it had ended", "it runs"])
def test_a_job_whose_directory_was_deleted_is_over(lab, ended):
    session = lab("ws")
    if ended:
        job_id = _send(session, "true")
        directory = _work(lab, session, job_id) / job_id
        _until((directory / ".phase").exists, "the job to end")
    else:
        job_id, directory, *_ = _start(lab, session)
    shutil.rmtree(directory)

    assert session.result({"job_id": job_id})["status"] == states.FAILED
    assert _over_without_a_code(session, job_id, "its directory")
    assert session.status({})["live"] == 0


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
    (made / "self" / "ns" / "pid").symlink_to("pid:[4026531836]")
    (made / "sys" / "kernel" / "random").mkdir(parents=True)
    (made / "sys" / "kernel" / "random" / "boot_id").write_text("this boot\n")
    return made


def _tell(proc: Path, pid: int, state: str, directory: Path) -> None:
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


# --------------------------------------------------------------------------
# a submit that went wrong
# --------------------------------------------------------------------------


def _lost(session, command: str = "echo 42 > out/answer.txt", **spec) -> dict:
    """The record of a job whose submit is refused, or gets no answer."""
    with pytest.raises(ComputeError):
        _send(session, command, **spec)
    return _rows(session)[-1]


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


def _spoil(stage, *_args, **_fields):
    (stage / "in.tar.gz").write_bytes(b"not an archive")


@ANYONE
@pytest.mark.parametrize("fails", ["the archive", "the upload", "the launch"])
def test_a_record_that_leads_to_a_sandbox_stays_until_another_one_does(
    lab, monkeypatch, who, fails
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


@pytest.mark.parametrize("end", ["it stopped", "it was removed"])
@pytest.mark.parametrize("asks", ["a poll", "cancel", "close"])
def test_a_sandbox_that_ended_by_itself_holds_no_job(lab, end, asks):
    """Every record there kept its slot, and with one that was removed not even a stop
    was confirmed."""
    session = lab("ws")
    ended = _send(session, "echo 42 > out/answer.txt")
    sandbox = _work(lab, session, ended).parent
    _until((sandbox / "work" / ended / ".phase").exists, "the job to end")
    running = _start(lab, session)
    if end == "it stopped":
        (sandbox / "stopped").touch()
    else:
        shutil.rmtree(sandbox)

    if asks == "a poll":
        for job_id in (ended, running.id):
            assert session.result({"job_id": job_id})["status"] == states.FAILED
            assert _over_without_a_code(session, job_id, "its sandbox ended")
    elif asks == "cancel":
        assert session.cancel({"job_id": ended})["status"] == states.FAILED
    else:
        reply = session.close({"provider": "byoc:folders", "job_ids": [ended]})
        assert reply["sandbox_released"] is True

    assert _over_without_a_code(session, ended)
    assert _over_without_a_code(session, running.id)
    assert session.status({})["live"] == 0
    after = _send(session, "true")
    assert _work(lab, session, after).parent != sandbox


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_two_stops_at_once_do_not_take_a_job_for_lost(lab, monkeypatch, stop):
    """Two jobs are cancelled on the page, one right after the other. The second request
    finds no sandbox: the first has just destroyed it, and has not said so yet."""
    session = lab("ws")
    one, other = _start(lab, session), _start(lab, session)
    ask = session._run_helper

    def ask_then_stop_again(provider, op, *args, **kwargs):
        reply = ask(provider, op, *args, **kwargs)
        if op == "terminate" and stop == "cancel":
            assert _page(session).cancel({"job_id": other.id})["status"] == "cancelled"
        elif op == "terminate":
            handle = {"provider": "byoc:folders", "job_ids": [other.id]}
            assert _page(session).close(handle)["sandbox_released"] is True
        return reply

    monkeypatch.setattr(session, "_run_helper", ask_then_stop_again)

    assert session.cancel({"job_id": one.id})["status"] == states.CANCELLED

    assert _ends(session, one.id, other.id) == [(states.CANCELLED, None)] * 2


def test_a_provider_that_cannot_be_asked_decides_nothing(lab):
    session = lab("ws")
    job = _start(lab, session)
    (job.directory.parents[1] / "stopped").touch()
    lab.sandboxes.with_name("silent").touch()

    assert session.result({"job_id": job.id})["status"] == states.RUNNING
    assert _row(session, job.id)["status"] == states.RUNNING

    (job.directory.parents[1] / "stopped").unlink()
    assert session.result({"job_id": job.id})["status"] == states.RUNNING


# --------------------------------------------------------------------------
# files that did not get here
# --------------------------------------------------------------------------


@pytest.mark.parametrize("asks", ["result", "cancel"])
def test_a_download_that_broke_off_is_tried_again(lab, asks):
    """What had arrived was taken for the archive, and could not be read. That went on
    record as the end of a job that had done all its work."""
    session = lab("ws")
    job_id = _send(session, "echo 42 > out/answer.txt")
    _until((_work(lab, session, job_id) / job_id / ".phase").exists, "the job to end")
    lab.fault("is cut off", _FILES)

    with pytest.raises(ComputeError, match="broke off"):
        getattr(session, asks)({"job_id": job_id})

    assert _row(session, job_id)["status"] == states.RUNNING
    assert session.result({"job_id": job_id})["status"] == states.SUCCEEDED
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


# --------------------------------------------------------------------------
# what the manager makes of it
# --------------------------------------------------------------------------


@pytest.fixture
def vanishes(cloud, monkeypatch):
    """Lets the helper miss something of a job, or of every job with "" for its id."""
    missing: dict[str, str] = {}
    run = cloud._run

    def answer(op, stage):
        reply = run(op, stage)
        job_id = cloud.requests[-1][1].get("workdir", "").rpartition("/")[2]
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
