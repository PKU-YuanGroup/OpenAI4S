"""What a remote host answers, and what a person is told when it does not.

Nothing polls a remote job, so its record is as old as the last question that the
host answered. Two kinds of host left the page saying "running", and no more:

  * one that prints something of its own when an account signs in, as an `echo`
    in `~/.bashrc` does. That text comes over the same stream as every answer. A
    poll compared the two together, so a job that had ended was never collected
    and no cancel of it was ever confirmed, and an archive behind such text was
    not a readable archive;
  * one that could not be asked, because the network was down, the sign-in was
    refused or the machine was off. Nothing told that apart from an answer that
    the job is still running.

And a stop counted as confirmed as soon as ssh ended well, which it also does
when the login script ends before the stop has run.

The remote is the one from `test_compute_cancel_ended_job`: a real shell with a
home directory of its own, here with a login script that prints. Both problems
are looked at with Stage 11 off and on.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import signal
import subprocess
import threading
from pathlib import Path

import pytest

from openai4s.compute import states
from openai4s.compute.manager import (
    ComputeError,
    ComputeManager,
    _AlreadyOver,
    _parse_ssh_cancel_ack,
)
from openai4s.server import compute_tasks
from tests import test_compute_cancel_ended_job as cancel_tests
from tests import test_compute_refresh_ended_job as refresh_tests
from tests.test_compute_cancel_ended_job import (
    _at_once,
    _collected,
    _ended,
    _ends_recorded,
    _Failed,
    _group_is_gone,
    _has_words,
    _is_probe,
    _is_staging,
    _is_stop,
    _is_transfer,
    _refresh,
    _stop_call,
    _submit,
    _until,
    _vanished,
    needs_timeout,
)
from tests.test_compute_refresh_ended_job import (
    THREE_FILES,
    _call_tool,
    _is_gone,
    _registered,
    _results_of,
    _says_that_nobody_knows,
)
from tests.test_compute_task_centre import _cancel, _restarted

# The lab's ssh is a stand-in, so what the routes answer here is not evidence
# for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

# The same machine, and the same client with Stage 11 off and on.
lab, client = cancel_tests.lab, refresh_tests.client
#: For what does not depend on how the collected files are registered.
STAGE_11_OFF = pytest.mark.parametrize("client", [None], ids=["default"], indirect=True)

#: Everything at once: the words of an answer, a line without an end, and more
#: when the shell is done.
TALKATIVE = (
    "trap 'echo Goodbye' EXIT; printf 'RC 3 -\\nNORC\\nRUNNING\\n0\\nWelcome to lab'; "
)
LOGIN_SCRIPTS = {
    "prints a line": "echo Welcome to lab; ",
    "prints no end of line": "printf 'Welcome to lab'; ",
    "talkative": TALKATIVE,
}


# --------------------------------------------------------------------------
# a host that prints something of its own
# --------------------------------------------------------------------------


@pytest.mark.parametrize("login", list(LOGIN_SCRIPTS.values()), ids=list(LOGIN_SCRIPTS))
@pytest.mark.parametrize(
    "ask, expected", [(_refresh, 200), (_cancel, 409)], ids=["refresh", "cancel"]
)
def test_a_job_that_ended_is_collected_whatever_the_host_prints(
    client, lab, login, ask, expected
):
    """The page said "running" for good, and no cancel was ever confirmed."""
    lab.login = login
    frame = client.session()
    # More than one read of the stream, and nothing that gzip could shorten.
    job_id = _ended(client, lab, frame, "head -c 600000 /dev/urandom > answer.bin")

    status, body = ask(client, frame, job_id)

    task = body.get("task", body)
    assert (status, task["status"]) == (expected, states.SUCCEEDED), body
    assert task["exit_code"] == 0
    assert "reason" not in task
    names = ["answer.bin", "stderr.log", "stdout.log"]
    assert _registered(client, frame) == _results_of(job_id, names)
    here = Path(client.owner_key(frame)) / "hpc" / job_id / "answer.bin"
    assert here.read_bytes() == (lab.job_dir(job_id) / "answer.bin").read_bytes()
    assert _ends_recorded(client, job_id) == [states.SUCCEEDED]


@STAGE_11_OFF
@pytest.mark.parametrize(
    "shell", [s for s in ("sh", "bash", "dash", "zsh", "ksh") if shutil.which(s)]
)
def test_every_login_shell_tells_the_states_apart(client, lab, shell):
    """The scripts run in the account's own shell, behind what that one prints."""
    lab.shell, lab.login = shell, TALKATIVE
    frame = client.session()

    running = _submit(client, frame, "echo half > partial.txt; sleep 600")
    status, task = _refresh(client, frame, running)
    assert (status, task["status"], task.get("reason")) == (200, "running", None)
    pgid = client.store.get_compute_job(running)["pgid"]
    status, body = _cancel(client, frame, running)
    assert (status, body["outcome"]) == (200, "cancel_confirmed")
    assert _group_is_gone(pgid)

    gone = _vanished(client, lab, frame)
    assert _says_that_nobody_knows(_refresh(client, frame, gone)[1])
    status, body = _cancel(client, frame, gone)
    assert (status, body["task"]["status"]) == (409, states.FAILED)
    assert body["task"]["termination_reason"] == states.REASON_NO_EXIT_CODE

    ended = _ended(client, lab, frame, "echo 42 > answer.txt; exit 5")
    task = _refresh(client, frame, ended)[1]
    assert (task["status"], task["exit_code"]) == (states.FAILED, 5)
    assert _collected(client, frame, ended) == THREE_FILES


@needs_timeout
@STAGE_11_OFF
def test_a_deadline_is_still_told_from_an_exit_code(client, lab):
    lab.login = TALKATIVE
    frame = client.session()
    job_id = _ended(client, lab, frame, "sleep 30", timeout_seconds=1)
    task = _refresh(client, frame, job_id)[1]
    assert (task["status"], task["exit_code"]) == (states.TIMED_OUT, 124)


def test_the_agents_own_poll_and_stop_work_there_too(client, lab):
    """Its tools ask the same questions as the page's buttons. And it is told
    which files stayed on the host: what that one prints is not one of them."""
    lab.login = TALKATIVE
    frame = client.session()
    state = client.runner._state(frame, "default")
    client.runner._ensure_runtime(state)
    polled, stopped, plain = (
        _ended(client, lab, frame, "echo 42 > answer.txt") for _ in range(3)
    )
    arguments = {"provider": "ssh:lab", "job_id": polled}
    poll = {"id": "call-1", "name": "compute_result", "arguments": arguments}
    for job_id, call in (
        (polled, poll),
        (stopped, _stop_call("compute_close", stopped)),
    ):
        observation, ok = _call_tool(client, state, call)
        assert ok is True, observation
        assert client.store.get_compute_job(job_id)["status"] == states.SUCCEEDED
        assert _results_of(job_id).items() <= _registered(client, frame).items()

    outcome = _manager(client, frame).result({"job_id": plain})
    assert outcome["status"] == states.SUCCEEDED
    assert "left_on_remote_files" not in outcome


def _says(text: bytes, returncode: int = 0, stderr: bytes = b"") -> _Failed:
    """An ssh that prints this and ends."""
    reply = _Failed(returncode, stderr)
    reply.stdout = io.BytesIO(text)
    return reply


@pytest.mark.parametrize("part", ["none of it", "most of it"])
@pytest.mark.parametrize("step", [_is_staging, _is_transfer], ids=["answer", "archive"])
def test_what_did_not_arrive_whole_is_asked_for_again(client, lab, step, part):
    """ssh can end well all the same. What is missing says nothing about the job,
    whose files are still there, so its record must not become `failed`."""
    lab.login = LOGIN_SCRIPTS["prints a line"]
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")

    def cut_short(script, run):
        if not step(script):
            return None
        proc = run()
        sent = proc.stdout.read()
        proc.communicate()
        own = b"Welcome to lab\n"
        assert sent.startswith(own) and len(sent) > len(own) + 20
        # The answer breaks off in the word that says whether there is an archive.
        most = sent.index(b"ive") if step is _is_staging else -20
        return _says(own if part == "none of it" else sent[:most])

    lab.answer = cut_short
    status, task = _refresh(client, frame, job_id)
    assert (status, task["status"], task["live"]) == (200, states.RUNNING, True)
    assert task["reason"].startswith("harvest pending: ")
    assert _ends_recorded(client, job_id) == []
    assert _registered(client, frame) == {}

    lab.answer = _answers
    task = _refresh(client, frame, job_id)[1]
    assert (task["status"], task.get("reason")) == (states.SUCCEEDED, None)
    assert _registered(client, frame) == _results_of(job_id)


# --------------------------------------------------------------------------
# a host that could not be asked
# --------------------------------------------------------------------------

#: What ssh says about whom it could not reach. Whoever polled can use it. It does
#: not belong into a record that is kept and shown on a page.
SSH_SAYS = (
    b"someone@10.20.30.40: Permission denied (publickey).\r\n"
    b"no such identity: /Users/someone/.ssh/id_ed25519"
)
PRIVATE = ("someone", "10.20.30.40", "Permission denied", "/Users/", "id_ed25519")


def _refused(script, run):
    return _says(b"", 255, SSH_SAYS)


def _timed_out(script, run):
    raise subprocess.TimeoutExpired(["ssh", "someone@10.20.30.40", script], 30)


def _no_ssh(script, run):
    raise FileNotFoundError(2, "No such file or directory", "/Users/someone/bin/ssh")


def _no_shell(script, run):
    return _says(b"This account is currently not available.\n", 1, SSH_SAYS)


def _something_else(script, run):
    return _says(b"Welcome to lab, someone@10.20.30.40\nRUNNING\n")


def _nothing_at_all(script, run):
    return _says(b"")


def _cut_off(script, run):
    """The end of the line is missing, so this may have been any code."""
    return _says(b"OPENAI4S_PROBE RC 1")


NO_ANSWER = (
    _refused,
    _timed_out,
    _no_ssh,
    _no_shell,
    _something_else,
    _nothing_at_all,
    _cut_off,
)


def _answers(script, run):
    return None


def _says_that_nobody_was_asked(task) -> bool:
    """The note a person needs: that this is an older state, and what to do."""
    note = task.get("reason", "")
    return (
        "gave no usable answer when this job was last polled" in note
        and "its state here is an older one" in note
        and "poll the job again" in note
        and note.endswith(": ssh lab echo ok")
        and _has_words(note)
        and len(note) <= compute_tasks.MAX_TEXT_CHARS
    )


def _manager(client, frame) -> ComputeManager:
    """A manager of its own, such as the one that the agent's kernel uses."""
    return ComputeManager(
        client.cfg,
        store=client.store,
        workspace=client.runner.active_workspace_for(frame),
    )


def test_a_refresh_that_asked_nobody_says_so_and_takes_it_back(client, lab):
    """...and leaves the state alone: that nobody can ask is not a fact about the
    job, which may be running, or may have ended an hour ago."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    before = client.store.get_compute_job(job_id)

    for no_answer in NO_ANSWER:
        lab.answer = no_answer
        for _attempt in range(2):
            status, task = _refresh(client, frame, job_id)
            assert status == 200, (no_answer, task)
            assert _says_that_nobody_was_asked(task), (no_answer, task)
            assert task["polled"] is False
            assert (task["status"], task["live"]) == (states.RUNNING, True)
            assert not {"exit_code", "termination_reason", "terminal_at"} & set(task)
        # The list says it to whoever opens the page later.
        [listed] = client.get(f"/frames/{frame}/compute/tasks")[1]["tasks"]
        assert listed["reason"] == task["reason"]
        row = client.store.get_compute_job(job_id)
        kept = {k: v for k, v in row.items() if k not in ("reason", "updated_at")}
        assert kept == {k: before[k] for k in kept}
        for shown in (task, listed, row, client.store.compute_job_events(job_id)):
            text = json.dumps(shown, default=str)
            assert not [word for word in PRIVATE if word in text], no_answer

        lab.answer = _answers
        status, task = _refresh(client, frame, job_id)
        assert (status, task["status"], task["polled"]) == (200, states.RUNNING, True)
        assert "reason" not in task


@pytest.mark.parametrize("then", ["ended", "vanished", "unreadable", "in part"])
def test_the_note_makes_way_for_what_the_host_answers(client, lab, then):
    frame = client.session()
    if then == "in part":
        # Only the wrapper is gone, so the host cannot say `RUNNING`.
        job_id = _submit(client, frame, "echo half > partial.txt; sleep 600")
        _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
        pid = client.store.get_compute_job(job_id)["pid"]
        os.kill(int(pid), signal.SIGKILL)
        _until(lambda: _is_gone(pid), "the wrapper to go")
    elif then == "vanished":
        job_id = _vanished(client, lab, frame)
    else:
        job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    if then == "unreadable":
        (lab.job_dir(job_id) / ".rc").write_text("")
    lab.answer = _refused
    assert _says_that_nobody_was_asked(_refresh(client, frame, job_id)[1])
    meanwhile = []

    def look(script, run):
        # Collecting takes minutes for a large result, and the host has answered.
        if _is_staging(script) or _is_transfer(script):
            meanwhile.append(client.store.get_compute_job(job_id)["reason"] or "")

    lab.answer = look
    status, task = _refresh(client, frame, job_id)

    assert (status, task["polled"]) == (200, True)
    if then in ("vanished", "unreadable"):
        assert _says_that_nobody_knows(task), task
    else:
        assert "reason" not in task
        ended = then == "ended"
        assert task["status"] == (states.SUCCEEDED if ended else states.RUNNING)
        assert meanwhile == (["", ""] if ended else [])


# --------------------------------------------------------------------------
# which note stays
# --------------------------------------------------------------------------


def _files_waiting(client, lab, frame) -> str:
    """The job is over, and its files did not come back."""
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    lab.answer = lambda script, run: _Failed() if _is_transfer(script) else None
    _refresh(client, frame, job_id)
    return job_id


def _process_missing(client, lab, frame) -> str:
    job_id = _vanished(client, lab, frame)
    _refresh(client, frame, job_id)
    return job_id


def _cancel_unconfirmed(client, lab, frame) -> str:
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _refused
    assert _cancel(client, frame, job_id)[0] == 202
    return job_id


def _close_unconfirmed(client, lab, frame) -> str:
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _refused
    kept = _manager(client, frame).close({"provider": "ssh:lab", "job_ids": [job_id]})
    assert [job["job_id"] for job in kept["unreleased"]] == [job_id]
    return job_id


@STAGE_11_OFF
@pytest.mark.parametrize(
    "make, note",
    [
        (_files_waiting, "harvest pending: "),
        (_process_missing, "was found on the host, and no exit code"),
        (_cancel_unconfirmed, "cancel could not be confirmed"),
        (_close_unconfirmed, "close could not confirm: "),
    ],
)
def test_every_other_note_tells_more_and_stays(client, lab, make, note):
    """Each says something about the job or about a stop that a person asked for,
    and stays true while nobody can ask. The answer still says that nobody could,
    or the refresh would seem to have found all as it was."""
    frame = client.session()
    job_id = make(client, lab, frame)
    said = client.store.get_compute_job(job_id)["reason"]
    assert note in said

    lab.answer = _refused
    status, task = _refresh(client, frame, job_id)

    assert (status, task["polled"], task["live"]) == (200, False, True)
    assert client.store.get_compute_job(job_id)["reason"] == said


@STAGE_11_OFF
def test_a_submit_that_nobody_confirmed_keeps_its_own_reason(client, lab):
    """Nobody knows whether that job ever started, which matters more."""
    frame = client.session()
    manager = _manager(client, frame)
    lab.answer = lambda script, run: _says(b"\nOPENAI4S_READY\n")
    with pytest.raises(ComputeError, match="without acknowledging a job"):
        manager.submit({"provider": "ssh:lab", "command": "sleep 600"})
    [job] = client.store.compute_jobs_for_owner(client.owner_key(frame))
    assert (job["status"], bool(job["reason"])) == (states.UNKNOWN, True)

    lab.answer = _refused
    assert manager.result({"job_id": job["job_id"]})["host_answered"] is False
    assert client.store.get_compute_job(job["job_id"])["reason"] == job["reason"]


@STAGE_11_OFF
@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_that_nobody_confirmed_takes_the_place_of_the_note(client, lab, stop):
    """It matters more that the job was to be stopped and may still be running."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _refused
    assert _says_that_nobody_was_asked(_refresh(client, frame, job_id)[1])
    if stop == "cancel":
        assert _cancel(client, frame, job_id)[0] == 202
    else:
        _manager(client, frame).close({"provider": "ssh:lab", "job_ids": [job_id]})
    unconfirmed = client.store.get_compute_job(job_id)["reason"]
    assert unconfirmed.startswith(f"{stop} could not ")

    # And once a stop is confirmed, nothing is left to say.
    lab.answer = _answers
    status, body = _cancel(client, frame, job_id)
    assert (status, body["task"]["status"]) == (200, states.CANCELLED)
    assert "reason" not in body["task"]


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_that_something_else_answered_is_not_confirmed(client, lab, stop):
    """What a forced command prints, or a login script that exits, says nothing
    about the job, although ssh ends well. The job was taken for stopped then, and
    ran on with nobody to look at it any more."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    pgid = client.store.get_compute_job(job_id)["pgid"]

    def cut_off(script, run):
        return _says(b"OPENAI4S_CANCEL stopp")

    for no_answer, login in (
        (_answers, "echo The cluster is closed for maintenance; exit 0; "),
        (_something_else, ""),
        (_nothing_at_all, ""),
        (cut_off, ""),
    ):
        lab.answer, lab.login = no_answer, login
        if stop == "cancel":
            status, body = _cancel(client, frame, job_id)
            assert (status, body["outcome"]) == (202, "cancel_indeterminate"), no_answer
        else:
            named = {"provider": "ssh:lab", "job_ids": [job_id]}
            closed = _manager(client, frame).close(named)
            assert closed["released"] == [], no_answer
            assert [job["job_id"] for job in closed["unreleased"]] == [job_id]
        row = client.store.get_compute_job(job_id)
        assert row["status"] == states.RUNNING
        assert row["reason"].startswith(f"{stop} could not ")
        assert not _group_is_gone(pgid)

    lab.answer, lab.login = _answers, ""
    assert _cancel(client, frame, job_id)[0] == 200
    assert _group_is_gone(pgid)


def test_only_a_whole_answer_of_the_stop_script_counts():
    """`ended 13` can be what is left of `ended 137`."""
    tag = "OPENAI4S_CANCEL"
    for said, found in (
        (f"{tag} stopped\n", None),
        (f"Welcome to lab{tag} vanished\nGoodbye", _AlreadyOver(None)),
        (f"{tag} ended 137\r\n", _AlreadyOver(137)),
    ):
        assert _parse_ssh_cancel_ack(said) == found
    for said in ("", "stopped\n", f"{tag} ended 13", f"{tag} ended\n", f"{tag} st\n"):
        with pytest.raises(ValueError):
            _parse_ssh_cancel_ack(said)


@STAGE_11_OFF
@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_stop_that_is_confirmed_takes_the_note_away(client, lab, stop):
    """The host has answered, and nobody has to poll a job that was stopped."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _refused
    assert _says_that_nobody_was_asked(_refresh(client, frame, job_id)[1])

    lab.answer = _answers
    if stop == "cancel":
        assert _cancel(client, frame, job_id)[0] == 200
    else:
        named = {"provider": "ssh:lab", "job_ids": [job_id]}
        assert _manager(client, frame).close(named)["released"] == [job_id]
    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["reason"] or "") == (states.CANCELLED, "")


@STAGE_11_OFF
@pytest.mark.parametrize("comes_back", [True, False])
def test_a_host_that_is_gone_after_the_stop_has_said_that_the_job_is_over(
    client, lab, comes_back
):
    """Only the files are missing then. The record says so, without what ssh printed."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    lab.answer = lambda script, run: None if _is_stop(script) else _refused(script, run)

    status, body = _cancel(client, frame, job_id)

    assert (status, body["outcome"]) == (202, "cancel_indeterminate")
    waiting = body["task"]["reason"]
    assert waiting.startswith("harvest pending: ") and _has_words(waiting)

    if comes_back:
        lab.answer = _answers
    status, body = _cancel(client, frame, job_id)
    ended = states.SUCCEEDED if comes_back else states.FAILED
    assert (status, body["task"]["status"]) == (409, ended)
    assert body["task"]["exit_code"] == 0
    given_up = body["task"].get("reason", "")
    assert _registered(client, frame) == (_results_of(job_id) if comes_back else {})
    if not comes_back:
        assert given_up.endswith(": ssh lab echo ok") and _has_words(given_up)
    assert not [word for word in PRIVATE if word in waiting + given_up]


# --------------------------------------------------------------------------
# whoever asked
# --------------------------------------------------------------------------


@STAGE_11_OFF
def test_whoever_polled_is_told_why_and_the_record_only_that(client, lab, tmp_path):
    """ssh's own words help whoever has to deal with them. The agent can run ssh
    as well, so it still gets them. A daemon that starts later finds the note."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    lab.answer = _refused

    outcome = _manager(client, frame).result({"job_id": job_id})

    assert (outcome["status"], outcome["exit_code"]) == (states.UNKNOWN, None)
    assert outcome["error_kind"] == "unknown_state"
    assert outcome["host_answered"] is False
    assert "Permission denied" in outcome["reason"]

    revived = _restarted(client, tmp_path)
    [listed] = revived.get(f"/frames/{frame}/compute/tasks")[1]["tasks"]
    assert listed["status"] == states.RUNNING
    assert _says_that_nobody_was_asked(listed)
    lab.answer = _answers
    assert "reason" not in _refresh(revived, frame, job_id)[1]


@STAGE_11_OFF
def test_two_refreshes_at_once_agree_with_the_last_answer(client, lab):
    """One request at a time asks about a job, so the note of the first is there
    when the second one gets its answer."""
    frame = client.session()
    job_id = _submit(client, frame, "sleep 600")
    first = threading.Lock()

    def once(script, run):
        if _is_probe(script) and first.acquire(blocking=False):
            return _refused(script, run)
        return None

    lab.answer = once
    answers = _at_once(*[lambda: _refresh(client, frame, job_id)] * 2)
    assert sorted(task["polled"] for _status, task in answers) == [False, True]
    assert not client.store.get_compute_job(job_id)["reason"]
