"""What a remote host answers, and what it prints of its own.

Some hosts print a text when an account signs in, as an `echo` in `~/.bashrc`
does. That text comes over the same stream as every answer. A poll compared the
two together, so a job that had ended was never collected and no cancel of it was
ever confirmed, and an archive behind such text was not a readable archive.

The remote is the one from `test_compute_cancel_ended_job`: a real shell with a
home directory of its own, here with a login script that prints. Stage 11 is off
and on.
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest

from openai4s.compute import states
from openai4s.compute.manager import ComputeManager
from tests import test_compute_cancel_ended_job as cancel_tests
from tests import test_compute_refresh_ended_job as refresh_tests
from tests.test_compute_cancel_ended_job import (
    _collected,
    _ended,
    _ends_recorded,
    _Failed,
    _group_is_gone,
    _is_transfer,
    _refresh,
    _stop_call,
    _submit,
    _vanished,
    needs_timeout,
)
from tests.test_compute_refresh_ended_job import (
    THREE_FILES,
    _call_tool,
    _registered,
    _results_of,
    _says_that_nobody_knows,
)
from tests.test_compute_task_centre import _cancel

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


def _answers(script, run):
    return None


def _manager(client, frame) -> ComputeManager:
    """A manager of its own, such as the one that the agent's kernel uses."""
    return ComputeManager(
        client.cfg,
        store=client.store,
        workspace=client.runner.active_workspace_for(frame),
    )


def _says(text: bytes, returncode: int = 0, stderr: bytes = b"") -> _Failed:
    """An ssh that prints this and ends."""
    reply = _Failed(returncode, stderr)
    reply.stdout = io.BytesIO(text)
    return reply


@pytest.mark.parametrize("part", ["none of it", "most of it"])
def test_an_archive_that_did_not_arrive_whole_is_asked_for_again(client, lab, part):
    """ssh can end well all the same. What is missing says nothing about the job,
    whose files are still there, so its record must not become `failed`."""
    lab.login = LOGIN_SCRIPTS["prints a line"]
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")

    def cut_short(script, run):
        if not _is_transfer(script):
            return None
        proc = run()
        sent = proc.stdout.read()
        proc.communicate()
        gzip = sent.index(b"\x1f\x8b")
        assert gzip < len(sent) - 20
        return _says(b"Welcome to lab\n" if part == "none of it" else sent[:-20])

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
