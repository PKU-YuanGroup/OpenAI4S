"""Cancelling a remote job that had already ended.

Nothing polls a remote job, so its record says "running" until somebody asks.
A job that finished an hour ago is therefore still on the page as running, and
a person who no longer needs it presses Cancel. The remote then has nothing to
stop, and "the process is not there" used to count as a successful cancel: the
record became `cancelled` with no exit code and no files, and the results stayed
in the job's own directory on the other machine, where nobody would look for
them.

A cancel now asks the remote what it found, and the record says what happened:

  * the job left an exit code: its real outcome, with its files;
  * the process is gone and left none: a failure whose outcome is not known, and
    neither a success nor something this cancel did;
  * the job was running: `cancelled`, as before.

The remote is played by a real shell with a home directory of its own, so the
scripts run, the processes are real and a signal really arrives. A canned reply
would only repeat what the test already believes about the scripts.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import signal
import subprocess
import tarfile
import threading
import time
import types
from pathlib import Path

import pytest

from openai4s.compute import registry, states
from openai4s.compute.manager import ComputeError, ComputeManager
from openai4s.config import Config
from openai4s.store import get_store
from openai4s.tools.registry import execute_tool_call, get_tool
from tests.test_compute_task_centre import _cancel, _Client, _restarted

# The lab's ssh and the sandbox provider are stand-ins, so what the routes answer
# here is not evidence for the captured response contract.
pytestmark = pytest.mark.stubbed_backend

ROOT = Path(__file__).resolve().parents[1]
STAGE_11 = "OPENAI4S_STAGE11_DURABLE_REMOTE_COMPUTE"
SHELLS = [shell for shell in ("sh", "bash", "dash") if shutil.which(shell)]
needs_timeout = pytest.mark.skipif(
    not (shutil.which("timeout") or shutil.which("gtimeout")),
    reason="the deadline is enforced by timeout(1), which this host lacks",
)


def _is_stop(script: str) -> bool:
    return "survived SIGKILL" in script


def _is_probe(script: str) -> bool:
    return "echo RUNNING" in script


def _is_staging(script: str) -> bool:
    return "openai4s: tar failed" in script


def _is_transfer(script: str) -> bool:
    return "cat -- " in script


def _in_tenths(script: str) -> str:
    """The same script, which looks every tenth of a second, for as long as before.

    A submit and a stop look, wait a second if it is too early, and look again, ten
    times at most. Here it is too early for some hundredths of a second, so the tests
    would spend most of their time on that wait. The limit stays: a slow machine needs it.
    """
    script = re.sub(
        r"for _ in ([0-9 ]+); do (.+?); sleep 1; done",
        lambda loop: f"for _ in {' '.join([loop[1]] * 10)}; do {loop[2]}; sleep 0.1; done",
        script,
    )
    return script.replace("-lt 10 ]; do sleep 1; ", "-lt 100 ]; do sleep 0.1; ")


class _Failed:
    """An ssh that ended without the remote's answer."""

    def __init__(self, returncode=1, stderr=b"connection reset"):
        self.returncode = returncode
        self.stdout = io.BytesIO(b"")
        self.stderr = io.BytesIO(stderr)
        self.stdin = io.BytesIO()

    def wait(self, timeout=None):
        return self.returncode

    def kill(self):
        self.returncode = -9


class _Lab:
    """The machine behind `ssh lab`.

    `answer(script, run)` may take over one script: to lose a reply, or to hold
    a transfer. It returns None to let the script run as usual. `login` is shell
    code that the account runs before every one of them, such as an `echo`.
    """

    def __init__(self, home: Path, shell: str = "sh"):
        self.home = home
        self.shell = shell
        self.login = ""
        self.scripts: list[str] = []
        self.answer = lambda script, run: None
        self._popen = subprocess.Popen

    def __call__(self, argv, **kw):
        if argv[0] != "ssh":
            return self._popen(argv, **kw)
        assert argv[1] == "lab"
        script = argv[2]
        self.scripts.append(script)

        def run():
            # sshd gives a remote command a session of its own. Without that the
            # job would share pytest's process group, and a stop would reach it.
            return self._popen(
                [self.shell, "-c", self.login + _in_tenths(script)],
                cwd=self.home,
                env={**os.environ, "HOME": str(self.home)},
                start_new_session=True,
                **kw,
            )

        taken = self.answer(script, run)
        return run() if taken is None else taken

    def count(self, kind) -> int:
        return sum(1 for script in self.scripts if kind(script))

    def job_dir(self, job_id: str) -> Path:
        return self.home / ".openai4s-jobs" / job_id

    def own(self, job_id: str) -> Path:
        """Where the host keeps what it has to know about a job."""
        return self.home / ".openai4s-jobs/.state" / job_id


def _until(condition, what: str, seconds: float = 20.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.02)
    pytest.fail(f"timed out waiting for {what}")


def _group_is_gone(pgid: str) -> bool:
    try:
        os.killpg(int(pgid), 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


@pytest.fixture
def lab(tmp_path_factory, monkeypatch):
    host = _Lab(tmp_path_factory.mktemp("lab-home"))
    monkeypatch.setattr("openai4s.compute.manager.subprocess.Popen", host)
    yield host
    # No test may leave a job behind on the machine that runs it.
    for marker in host.home.glob(".openai4s-jobs/.state/*/pgid"):
        for pgid in marker.read_text().split()[1:]:
            if int(pgid) > 1 and not _group_is_gone(pgid):
                os.killpg(int(pgid), signal.SIGKILL)


@pytest.fixture
def client(tmp_path):
    made = _Client(tmp_path)
    registry.add_host("lab", data_dir=made.cfg.data_dir)
    return made


def _submit(client, frame, command, **spec) -> str:
    manager = ComputeManager(
        client.cfg,
        store=client.store,
        workspace=client.runner.active_workspace_for(frame),
    )
    return manager.submit({"provider": "ssh:lab", "command": command, **spec})["job_id"]


def _ended(client, lab, frame, command, **spec) -> str:
    """A job that has ended on the remote while its record still says running."""
    job_id = _submit(client, frame, command, **spec)
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    row = client.store.get_compute_job(job_id)
    _until(lambda: _group_is_gone(row["pgid"]), "the job's processes to go")
    assert row["status"] == states.RUNNING
    return job_id


def _vanished(client, lab, frame, command="echo half > partial.txt; sleep 600") -> str:
    """A job somebody else killed: no process, and no exit code."""
    job_id = _submit(client, frame, command)
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    pgid = client.store.get_compute_job(job_id)["pgid"]
    assert int(pgid) not in (0, 1, os.getpgid(0))
    os.killpg(int(pgid), signal.SIGKILL)
    _until(lambda: _group_is_gone(pgid), "the job's processes to go")
    assert not (lab.own(job_id) / "rc").exists()
    return job_id


def _refresh(client, frame, job_id):
    return client.post(f"/frames/{frame}/compute/tasks/{job_id}/refresh")


def _ends_recorded(client, job_id) -> list[str]:
    """The end states written for this job, in order. There is only ever one."""
    return [
        event["kind"]
        for event in client.store.compute_job_events(job_id)
        if event["kind"] in states.TERMINAL_STATES or event["kind"] == "closed"
    ]


def _collected(client, frame, job_id) -> list[str]:
    root = Path(client.owner_key(frame)) / "hpc" / job_id
    return sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())


def _has_words(reason: str) -> bool:
    """Whether the page says this note in the reader's language.

    It looks the note up by its text: whole, or by the beginning when an
    error or a second note follows. A note reworded here alone would reach a
    Chinese page in English.
    """
    copy = ROOT / "frontend/src/features/timeline/copy.ts"
    table = copy.read_text(encoding="utf-8").split("const SERVICE_REASONS")[1]
    notes = re.findall(r'"([^"]+)"', table.split("export function")[0])
    return any(
        reason == note or (note.endswith((": ", "; ")) and reason.startswith(note))
        for note in notes
    )


def _shown_beside_a_stop(reason: str) -> bool:
    """Whether the page shows this note on a job that a stop ended with its sandbox.

    It leaves out what the record of such a job says from before, so it has to know what
    the stop itself wrote there.
    """
    page = (ROOT / "frontend/src/features/timeline/sanitize.ts").read_text("utf-8")
    known = page.split("const BY_THE_STOP = [")[1].split("]")[0]
    return reason.startswith(tuple(re.findall(r'"([^"]+)"', known)))


def _versions(client, frame, filename) -> int:
    artifact = client.store.artifact_by_filename(filename, frame, strict=True)
    return len(client.store.list_versions(artifact["artifact_id"])) if artifact else 0


# --------------------------------------------------------------------------
# the record says how the job ended
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "command, spec, ended_as, exit_code",
    [
        ("echo 42 > answer.txt", {}, states.SUCCEEDED, 0),
        ("echo 42 > answer.txt; exit 3", {}, states.FAILED, 3),
        pytest.param(
            "echo 42 > answer.txt; sleep 30",
            {"timeout_seconds": 1},
            states.TIMED_OUT,
            124,
            marks=needs_timeout,
        ),
    ],
    ids=["exit 0", "exit 3", "deadline"],
)
def test_cancel_of_a_job_that_had_ended_records_how_it_ended(
    client, lab, command, spec, ended_as, exit_code
):
    """The defect, as a person meets it: the page says running, they cancel."""
    frame = client.session()
    job_id = _ended(client, lab, frame, command, outputs=["answer.txt"], **spec)

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["outcome"] == body["code"] == "already_terminal"
    assert body["task"]["status"] == ended_as
    assert body["task"]["exit_code"] == exit_code
    assert body["task"]["live"] is False
    assert body["task"]["outputs"]["file_count"] == 3
    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["exit_code"]) == (ended_as, exit_code)
    assert row["termination_reason"] is None
    assert not row["reason"]
    assert sorted(item["path"] for item in row["artifact_manifest"]) == [
        "answer.txt",
        "stderr.log",
        "stdout.log",
    ]
    assert _collected(client, frame, job_id) == [
        "answer.txt",
        "stderr.log",
        "stdout.log",
    ]
    assert _ends_recorded(client, job_id) == [ended_as]
    # A copy came back; the original is the remote's own.
    assert (lab.job_dir(job_id) / "answer.txt").read_text() == "42\n"

    # A second confirmation is answered from the record and asks nobody.
    asked = len(lab.scripts)
    status, again = _cancel(client, frame, job_id)
    assert status == 409
    assert again["task"] == body["task"]
    assert len(lab.scripts) == asked
    assert _ends_recorded(client, job_id) == [ended_as]


def test_cancel_and_refresh_then_cancel_agree(client, lab):
    """The order in which a person asks must not decide what is on record."""
    frame = client.session()
    records = []
    for refresh_first in (False, True):
        job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
        if refresh_first:
            assert _refresh(client, frame, job_id)[0] == 200
        status, body = _cancel(client, frame, job_id)
        assert status == 409, body
        row = client.store.get_compute_job(job_id)
        records.append(
            (
                body["task"]["status"],
                row["exit_code"],
                row["integrity_sha256"],
                row["termination_reason"],
                _versions(client, frame, f"hpc/{job_id}/answer.txt"),
            )
        )
    assert records[0] == records[1]


def test_cancel_after_a_restart_still_finds_how_the_job_ended(client, lab, tmp_path):
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    revived = _restarted(client, tmp_path)
    status, body = _cancel(revived, frame, job_id)
    assert status == 409, body
    assert body["task"]["status"] == states.SUCCEEDED
    assert "answer.txt" in _collected(revived, frame, job_id)


@pytest.mark.parametrize("polls", [0, 2])
def test_a_job_that_vanished_is_neither_finished_nor_stopped_by_the_cancel(
    client, lab, polls
):
    """A reboot, the OOM killer or an administrator: there is no exit code.

    `succeeded` would invent an outcome and `cancelled` would credit this cancel
    with an end it did not cause. `failed`, without an exit code and with the
    reason, is what is known. Polling never settles such a job: its record stays
    open and holds a slot until somebody stops it.
    """
    frame = client.session()
    job_id = _vanished(client, lab, frame)
    for _ in range(polls):
        status, task = _refresh(client, frame, job_id)
        assert (status, task["live"]) == (200, True)

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["outcome"] == "already_terminal"
    assert body["task"]["status"] == states.FAILED
    assert "exit_code" not in body["task"]
    assert body["task"]["termination_reason"] == "no_exit_code"
    assert "no exit code" in body["task"]["reason"]
    assert "outcome is not known" in body["task"]["reason"]
    assert _has_words(body["task"]["reason"])
    row = client.store.get_compute_job(job_id)
    assert row["exit_code"] is None
    assert _ends_recorded(client, job_id) == [states.FAILED]
    # Half-written files are not brought back as results; they stay where the
    # reason says they are.
    assert _collected(client, frame, job_id) == []
    assert (lab.job_dir(job_id) / "partial.txt").exists()

    status, again = _cancel(client, frame, job_id)
    assert status == 409
    assert again["task"] == body["task"]
    assert _ends_recorded(client, job_id) == [states.FAILED]


@pytest.mark.parametrize("left", ["", "garbage", "-1x"])
def test_an_exit_code_that_cannot_be_read_is_not_an_exit_code(client, lab, left):
    """A full disk can leave `.rc` empty. That proves an end and no outcome."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    (lab.own(job_id) / "rc").write_text(left)
    status, body = _cancel(client, frame, job_id)
    assert status == 409, body
    assert body["task"]["status"] == states.FAILED
    assert body["task"]["termination_reason"] == "no_exit_code"


# --------------------------------------------------------------------------
# a job that was running is still cancelled
# --------------------------------------------------------------------------


def test_a_running_job_is_stopped_and_recorded_as_cancelled(client, lab, monkeypatch):
    frame = client.session()
    job_id = _submit(client, frame, "echo half > partial.txt; sleep 600")
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    pgid = client.store.get_compute_job(job_id)["pgid"]
    captured = []
    monkeypatch.setattr(
        "openai4s.server.artifacts.ArtifactManager.capture",
        lambda *a, **k: captured.append(a),
    )

    status, body = _cancel(client, frame, job_id)

    assert status == 200, body
    assert body["outcome"] == "cancel_confirmed"
    assert body["task"]["status"] == states.CANCELLED
    assert body["task"]["termination_reason"] == states.REASON_USER_CANCELLED
    assert _group_is_gone(pgid)
    assert _ends_recorded(client, job_id) == [states.CANCELLED]
    # What a stopped job had written so far is not a result, and a stop that
    # collected nothing does not claim what a Cell is writing meanwhile.
    assert lab.count(_is_staging) == 0
    assert _collected(client, frame, job_id) == []
    assert captured == []


def test_a_job_that_ends_while_it_is_being_stopped_keeps_its_own_outcome(client, lab):
    """The look and the signal are two moments, and a job can end between them.

    The leader is over and has written its exit code; a child it left behind
    keeps the group alive. The child is stopped, as before, and the job is still
    the one that succeeded.
    """
    frame = client.session()
    job_id = _submit(client, frame, "echo 42 > answer.txt; sleep 600 >/dev/null 2>&1 &")
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    pgid = client.store.get_compute_job(job_id)["pgid"]
    assert not _group_is_gone(pgid), "the child should still hold the group"

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["status"] == states.SUCCEEDED
    assert _group_is_gone(pgid)
    assert "answer.txt" in _collected(client, frame, job_id)


def test_a_stop_whose_answer_was_lost_is_still_a_cancel(client, lab):
    """The first cancel killed the job and its confirmation never arrived.

    The second finds no process and no exit code, exactly as if somebody else
    had killed the job. It was this person's cancel, and the record says so.
    """
    frame = client.session()
    job_id = _submit(client, frame, "echo half > partial.txt; sleep 600")
    _until((lab.job_dir(job_id) / "partial.txt").exists, "the job to start")
    pgid = client.store.get_compute_job(job_id)["pgid"]

    def lose_the_answer(script, run):
        if not _is_stop(script):
            return None
        run().communicate(timeout=30)
        raise subprocess.TimeoutExpired(cmd="ssh", timeout=45)

    lab.answer = lose_the_answer
    status, body = _cancel(client, frame, job_id)
    assert status == 202, body
    assert body["reason"] == "remote_unreachable"
    assert body["task"]["live"] is True
    assert _group_is_gone(pgid)

    lab.answer = lambda script, run: None
    status, body = _cancel(client, frame, job_id)
    assert status == 200, body
    assert body["outcome"] == "cancel_confirmed"
    assert body["task"]["status"] == states.CANCELLED
    assert _ends_recorded(client, job_id) == [states.CANCELLED]


@pytest.mark.parametrize("shell", SHELLS)
@pytest.mark.parametrize(
    "make, expected",
    [
        (_ended, (states.SUCCEEDED, 0)),
        (_vanished, (states.FAILED, None)),
        (_submit, (states.CANCELLED, None)),
    ],
    ids=["ended", "vanished", "running"],
)
def test_every_login_shell_tells_the_three_apart(client, lab, shell, make, expected):
    """dash and bash disagree about `kill`, `echo` and job control."""
    lab.shell = shell
    frame = client.session()
    if make is _submit:
        job_id = _submit(client, frame, "sleep 600")
    elif make is _vanished:
        job_id = _vanished(client, lab, frame)
    else:
        job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    _cancel(client, frame, job_id)
    row = client.store.get_compute_job(job_id)
    assert (row["status"], row["exit_code"]) == expected


def test_the_note_a_stop_leaves_on_the_remote_is_not_a_result(client, lab):
    """Whatever the stop writes beside the job is protocol, like `.rc`."""
    frame = client.session()
    job_id = _submit(client, frame, "echo 42 > answer.txt; sleep 600 >/dev/null 2>&1 &")
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    before = {p.name for p in lab.job_dir(job_id).iterdir()}
    assert _cancel(client, frame, job_id)[0] == 409
    left = {p.name for p in lab.job_dir(job_id).iterdir()} - before
    assert not left.intersection(_collected(client, frame, job_id))
    assert _collected(client, frame, job_id) == [
        "answer.txt",
        "stderr.log",
        "stdout.log",
    ]


# --------------------------------------------------------------------------
# at the same time
# --------------------------------------------------------------------------


def _at_once(*calls):
    """Run the calls in threads and return their answers in the given order."""
    answers: list = [None] * len(calls)

    def run(at, call):
        try:
            answers[at] = call()
        except BaseException as error:  # noqa: BLE001 - reported by the test
            answers[at] = error

    threads = [
        threading.Thread(target=run, args=(at, call), daemon=True)
        for at, call in enumerate(calls)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
        assert not thread.is_alive(), "a request never came back"
    return answers


@pytest.mark.parametrize("ended", [True, False], ids=["ended", "running"])
def test_two_cancels_at_once_record_one_end(client, lab, ended):
    frame = client.session()
    if ended:
        job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    else:
        job_id = _submit(client, frame, "sleep 600")
    together = threading.Barrier(2, timeout=30)

    def meet(script, run):
        if _is_stop(script):
            together.wait()
        return None

    lab.answer = meet
    answers = _at_once(
        lambda: _cancel(client, frame, job_id), lambda: _cancel(client, frame, job_id)
    )

    end = states.SUCCEEDED if ended else states.CANCELLED
    assert [body["task"]["status"] for _status, body in answers] == [end, end]
    assert sorted(status for status, _body in answers) == (
        [409, 409] if ended else [200, 409]
    )
    assert _ends_recorded(client, job_id) == [end]
    if ended:
        assert _versions(client, frame, f"hpc/{job_id}/answer.txt") == 1


def test_a_cancel_and_a_refresh_at_once_record_one_end(client, lab):
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    together = threading.Barrier(2, timeout=30)
    met = threading.local()

    def meet(script, run):
        # Each request's first question, so that both start from "running".
        if not getattr(met, "once", False) and (_is_stop(script) or _is_probe(script)):
            met.once = True
            together.wait()
        return None

    lab.answer = meet
    cancelled, refreshed = _at_once(
        lambda: _cancel(client, frame, job_id), lambda: _refresh(client, frame, job_id)
    )

    assert cancelled[0] == 409, cancelled
    assert cancelled[1]["task"]["status"] == states.SUCCEEDED
    assert refreshed[0] == 200, refreshed
    assert refreshed[1]["status"] == states.SUCCEEDED
    assert _ends_recorded(client, job_id) == [states.SUCCEEDED]
    assert _collected(client, frame, job_id) == [
        "answer.txt",
        "stderr.log",
        "stdout.log",
    ]
    assert _versions(client, frame, f"hpc/{job_id}/answer.txt") == 1


def test_a_cancel_does_not_disturb_files_that_are_being_collected(client, lab):
    """A large result takes minutes to come back, and the page says running
    all that time. Collecting is one archive in the job's own directory: a
    second collection would rebuild and delete the one that is being read, and
    a finished job would be recorded as failed."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    copying, finish = threading.Event(), threading.Event()

    def hold(script, run):
        if _is_transfer(script) and not copying.is_set():
            copying.set()
            assert finish.wait(timeout=30)
        return None

    lab.answer = hold
    answers: dict = {}
    refresh = threading.Thread(
        target=lambda: answers.update(refresh=_refresh(client, frame, job_id)),
        daemon=True,
    )
    cancel = threading.Thread(
        target=lambda: answers.update(cancel=_cancel(client, frame, job_id)),
        daemon=True,
    )
    refresh.start()
    assert copying.wait(timeout=30)
    cancel.start()
    _until(lambda: lab.count(_is_stop) == 1, "the cancel to ask the remote")
    time.sleep(0.5)
    staged_meanwhile = lab.count(_is_staging)
    finish.set()
    refresh.join(timeout=60)
    cancel.join(timeout=60)

    assert staged_meanwhile == 1, "the archive being read was built a second time"
    assert answers["refresh"][0] == 200, answers
    assert answers["refresh"][1]["status"] == states.SUCCEEDED
    assert answers["cancel"][0] == 409, answers
    assert answers["cancel"][1]["task"]["status"] == states.SUCCEEDED
    assert _ends_recorded(client, job_id) == [states.SUCCEEDED]


def test_a_cancel_does_not_wait_for_ever_for_files_being_collected(
    client, lab, monkeypatch
):
    """...and it does not give up on them either: the other request has them."""
    monkeypatch.setattr(ComputeManager, "_CANCEL_TIMEOUT_S", 0.5)
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    copying, finish = threading.Event(), threading.Event()
    monkeypatch.setattr(
        "openai4s.compute.manager._run_capped",
        _patient(seconds=30),
    )

    def hold(script, run):
        if _is_transfer(script) and not copying.is_set():
            copying.set()
            assert finish.wait(timeout=30)
        return None

    lab.answer = hold
    answers: dict = {}
    refresh = threading.Thread(
        target=lambda: answers.update(refresh=_refresh(client, frame, job_id)),
        daemon=True,
    )
    refresh.start()
    try:
        assert copying.wait(timeout=30)
        for _attempt in range(2):
            status, body = _cancel(client, frame, job_id)
            assert status == 202, body
            assert body["outcome"] == "cancel_indeterminate"
            assert body["task"]["live"] is True
    finally:
        finish.set()
        refresh.join(timeout=60)
    assert answers["refresh"][1]["status"] == states.SUCCEEDED
    row = client.store.get_compute_job(job_id)
    assert row["status"] == states.SUCCEEDED
    assert not row["reason"]


def _patient(*, seconds):
    """The real capped runner with one deadline, so a test may shorten the
    manager's own waits without racing the shell that plays the remote."""
    from openai4s.compute import manager as manager_mod

    real = manager_mod._run_capped

    def run(argv, *, timeout, **kw):
        return real(argv, timeout=seconds, **kw)

    return run


# --------------------------------------------------------------------------
# the job ended and its files cannot be fetched
# --------------------------------------------------------------------------


def _broken_transfer(script, run):
    return _Failed() if _is_transfer(script) else None


def test_files_that_cannot_be_fetched_leave_the_job_open_the_first_time(client, lab):
    """A connection that drops says nothing about the job. Recording an end now
    would leave its results on the remote for good, so nothing is recorded."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")

    lab.answer = _broken_transfer
    status, body = _cancel(client, frame, job_id)
    assert status == 202, body
    assert body["outcome"] == "cancel_indeterminate"
    assert body["reason"] == "remote_unreachable"
    assert body["task"]["live"] is True
    # The row keeps the more exact note: the job is over, its files are not here.
    assert body["task"]["reason"].startswith("harvest pending: ")
    assert "connection reset" in body["task"]["reason"]
    assert _has_words(body["task"]["reason"])
    assert body["hint"] == body["task"]["reason"], "and nothing of a sandbox"
    assert _ends_recorded(client, job_id) == []

    lab.answer = lambda script, run: None
    status, task = _refresh(client, frame, job_id)
    assert status == 200
    assert task["status"] == states.SUCCEEDED
    assert "reason" not in task
    assert "answer.txt" in _collected(client, frame, job_id)


@pytest.mark.parametrize("first", ["cancel", "refresh"])
def test_a_second_failure_records_the_outcome_without_the_files(client, lab, first):
    """Cancel is also the way to be rid of a job. One whose files never come
    back must not hold its slot for good, and a cancel is told how it ended."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt; exit 5")
    lab.answer = _broken_transfer
    if first == "cancel":
        assert _cancel(client, frame, job_id)[0] == 202
    else:
        assert _refresh(client, frame, job_id)[0] == 200
    assert client.store.get_compute_job(job_id)["status"] == states.RUNNING

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["status"] == states.FAILED
    assert body["task"]["exit_code"] == 5
    assert body["task"]["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert "connection reset" in body["task"]["reason"]
    assert _has_words(body["task"]["reason"])
    assert _ends_recorded(client, job_id) == [states.FAILED]


@pytest.mark.parametrize("other", ["cannot fetch them", "gets no answer"])
def test_two_cancels_at_once_do_not_give_the_files_up(client, lab, other):
    """Two clicks, and the connection had just dropped. The second request took what the
    first had put on record a moment before for a failure that the person knew of."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt; exit 5")
    together = threading.Barrier(2, timeout=30)

    def waits():
        reason = client.store.get_compute_job(job_id)["reason"]
        return (reason or "").startswith("harvest pending: ")

    def meet(script, run):
        if _is_stop(script) and together.wait() and other == "gets no answer":
            _until(waits, "the first of the two to fail")
            return _Failed(255)
        return _broken_transfer(script, run)

    lab.answer = meet
    answers = _at_once(
        lambda: _cancel(client, frame, job_id), lambda: _cancel(client, frame, job_id)
    )

    assert [status for status, _body in answers] == [202, 202], answers
    assert _ends_recorded(client, job_id) == []
    assert waits()

    lab.answer = _broken_transfer
    status, body = _cancel(client, frame, job_id)
    assert status == 409, body
    assert (body["task"]["status"], body["task"]["exit_code"]) == (states.FAILED, 5)


@pytest.mark.parametrize("first", ["cancel", "refresh"])
def test_an_exit_code_that_was_read_outlives_the_files(client, lab, first):
    """The files did not come, and the person copied them by hand and tidied up on the
    host. The record then said that the job had left no exit code, that how it ended was
    not known, and that its files were still there."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt; exit 5")
    lab.answer = _broken_transfer
    if first == "cancel":
        assert _cancel(client, frame, job_id)[0] == 202
    else:
        assert _refresh(client, frame, job_id)[0] == 200
    shutil.rmtree(lab.home / ".openai4s-jobs")
    lab.answer = lambda script, run: None

    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert (body["task"]["status"], body["task"]["exit_code"]) == (states.FAILED, 5)
    assert body["task"]["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    why = body["task"]["reason"]
    assert "not found any more" in why and "connection reset" in why
    assert _has_words(why)
    assert _ends_recorded(client, job_id) == [states.FAILED]


@pytest.mark.parametrize("then", ["the host is back", "its directory is gone", "again"])
def test_an_exit_code_that_a_stop_has_read_is_kept_if_the_host_falls_silent(
    client, lab, then
):
    """Right after that, before the files are asked for. The page said that the job may
    still be running, and with the directory gone, that it had left no exit code."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt; exit 5")
    lab.answer = lambda script, run: _Failed(255) if _is_probe(script) else None

    status, body = _cancel(client, frame, job_id)

    assert (status, body["reason"]) == (202, "remote_unreachable"), body
    assert body["task"]["live"] is True
    assert body["task"]["reason"].startswith("harvest pending: ")
    assert _has_words(body["task"]["reason"])

    if then != "again":
        lab.answer = lambda script, run: None
    if then == "its directory is gone":
        shutil.rmtree(lab.job_dir(job_id))
    status, body = _cancel(client, frame, job_id)
    assert status == 409, body
    assert (body["task"]["status"], body["task"]["exit_code"]) == (states.FAILED, 5)
    why = body["task"].get("reason", "")
    assert _has_words(why) if why else then == "the host is back"
    assert ("answer.txt" in _collected(client, frame, job_id)) is (not why)


def test_a_workspace_that_refuses_the_files_does_not_hold_the_job_open(client, lab):
    """The refusal is on this side, and it repeats. It must not turn into a job
    that can be neither read nor cancelled."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    root = Path(client.owner_key(frame))
    elsewhere = root / "elsewhere"
    elsewhere.mkdir()
    (root / "hpc").mkdir(exist_ok=True)
    (root / "hpc" / job_id).symlink_to(elsewhere)

    assert _cancel(client, frame, job_id)[0] == 202
    status, body = _cancel(client, frame, job_id)

    assert status == 409, body
    assert body["task"]["status"] == states.FAILED
    assert body["task"]["exit_code"] == 0
    assert body["task"]["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert list(elsewhere.iterdir()) == []


# --------------------------------------------------------------------------
# what was collected becomes the session's files
# --------------------------------------------------------------------------


def _source(client, frame, filename):
    artifact = client.store.artifact_by_filename(filename, frame, strict=True)
    source = client.store.version_meta(artifact["latest_version_id"])["source"]
    return json.loads(source) if isinstance(source, str) else source


def test_the_files_a_cancel_collected_are_registered(client, lab):
    """Bytes in `hpc/<job_id>/` with no Artifact are in no list a person sees,
    and no later poll registers them: the record already has its answer."""
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    root = Path(client.owner_key(frame))

    def write_meanwhile(script, run):
        # A Cell of the same session goes on working while the files come back.
        if _is_transfer(script):
            (root / "notes.txt").write_text("a Cell is still writing this")
        return None

    lab.answer = write_meanwhile
    assert _cancel(client, frame, job_id)[0] == 409

    for name in ("answer.txt", "stdout.log", "stderr.log"):
        assert _versions(client, frame, f"hpc/{job_id}/{name}") == 1, name
    assert _versions(client, frame, "notes.txt") == 0

    _cancel(client, frame, job_id)
    _refresh(client, frame, job_id)
    assert _versions(client, frame, f"hpc/{job_id}/answer.txt") == 1


def test_the_registered_files_name_the_remote_job_when_stage_11_is_on(
    tmp_path, lab, monkeypatch
):
    monkeypatch.setenv(STAGE_11, "1")
    client = _Client(tmp_path)
    registry.add_host("lab", data_dir=tmp_path)
    frame = client.session()
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    assert _cancel(client, frame, job_id)[0] == 409
    source = _source(client, frame, f"hpc/{job_id}/answer.txt")
    assert source["kind"] == "remote_compute"
    assert source["job_id"] == job_id
    assert source["provider"] == "ssh:lab"


def _stop_call(name: str, job_id: str, provider: str = "ssh:lab") -> dict:
    which = {"job_id": job_id} if name == "compute_cancel" else {"job_ids": [job_id]}
    return {
        "id": f"call-{job_id}",
        "name": name,
        "arguments": {"provider": provider, **which},
    }


@pytest.mark.parametrize("ended", [True, False], ids=["ended", "running"])
@pytest.mark.parametrize("name", ["compute_cancel", "compute_close"])
@pytest.mark.parametrize(
    "flag",
    [None, "OPENAI4S_STAGE1_TRUSTED_DELIVERY", STAGE_11],
    ids=["default", "stage 1", "stage 11"],
)
def test_the_agents_own_stop_while_a_cell_runs_in_the_background(
    tmp_path, lab, monkeypatch, flag, name, ended
):
    """What it stops may be billing, so nothing the Cell does gets it refused.
    And it registers what it collected, not what the Cell is writing."""
    if flag:
        monkeypatch.setenv(flag, "1")
    client = _Client(tmp_path)
    registry.add_host("lab", data_dir=tmp_path)
    frame = client.session()
    state = client.runner._state(frame, "default")
    dispatcher = client.runner._ensure_runtime(state)
    if ended:
        job_id = _ended(client, lab, frame, "echo 42 > answer.txt")
    else:
        job_id = _submit(client, frame, "sleep 600")
    notes = Path(client.owner_key(frame)) / "notes.txt"

    def write_meanwhile(script, run):
        notes.write_text(f"{len(lab.scripts)} lines so far")

    lab.answer = write_meanwhile
    call = _stop_call(name, job_id)

    with state.trusted_capture.background():
        observation, ok = client.runner._invoke_control_with_artifacts(
            state, call, lambda event: None, lambda: execute_tool_call(dispatcher, call)
        )

    assert ok is True, observation
    status = client.store.get_compute_job(job_id)["status"]
    assert status == (states.SUCCEEDED if ended else states.CANCELLED)
    assert notes.exists() and _versions(client, frame, "notes.txt") == 0
    assert _versions(client, frame, f"hpc/{job_id}/answer.txt") == int(ended)
    # The conversation shows them, as it shows what `compute_result` collected.
    saved = [s for s in client.store.list_steps(frame) if s["kind"] == "artifact"]
    assert len(saved) == int(ended)
    if ended and flag == STAGE_11:
        source = _source(client, frame, f"hpc/{job_id}/answer.txt")
        assert source["kind"] == "remote_compute"
        assert source["job_id"] == job_id


def test_the_agents_own_stop_registers_no_other_stops_files(client, lab):
    """A Cell uses the same manager, in the background or later in this thread,
    and its files are registered when it ends. Registered here as well, they would
    get a second version."""
    frame = client.session()
    state = client.runner._state(frame, "default")
    dispatcher = client.runner._ensure_runtime(state)
    of_the_cell, of_the_agent, of_a_later_cell = (
        _ended(client, lab, frame, "echo 42 > answer.txt") for _ in range(3)
    )
    [answer] = _at_once(
        lambda: execute_tool_call(dispatcher, _stop_call("compute_cancel", of_the_cell))
    )
    assert "succeeded" in answer[0]

    call = _stop_call("compute_cancel", of_the_agent)
    client.runner._invoke_control_with_artifacts(
        state, call, lambda event: None, lambda: execute_tool_call(dispatcher, call)
    )

    assert _versions(client, frame, f"hpc/{of_the_agent}/answer.txt") == 1
    assert _versions(client, frame, f"hpc/{of_the_cell}/answer.txt") == 0
    execute_tool_call(dispatcher, _stop_call("compute_cancel", of_a_later_cell))
    assert _versions(client, frame, f"hpc/{of_a_later_cell}/answer.txt") == 0


@pytest.mark.parametrize("stage11", [False, True], ids=["default", "stage 11"])
@pytest.mark.parametrize("name", ["compute_cancel", "compute_close"])
def test_a_cells_stop_tells_its_capture_where_the_files_came_from(
    tmp_path, lab, monkeypatch, name, stage11
):
    """A Cell, or a sub-agent's call, registers the files when it is over."""
    if stage11:
        monkeypatch.setenv(STAGE_11, "1")
    client = _Client(tmp_path)
    registry.add_host("lab", data_dir=tmp_path)
    frame = client.session()
    dispatcher = client.runner._ensure_runtime(client.runner._state(frame, "default"))
    job_id = _ended(client, lab, frame, "echo 42 > answer.txt")

    with dispatcher.bind_artifact_receipt_scope() as receipts:
        observation, ok = execute_tool_call(dispatcher, _stop_call(name, job_id))

    assert ok is True, observation
    assert "_openai4s" not in observation
    collected = [f"hpc/{job_id}/{file}" for file in _collected(client, frame, job_id)]
    assert len(collected) == 3
    assert sorted(receipt["filename"] for receipt in receipts) == (
        collected if stage11 else []
    )
    assert all(receipt["source"]["job_id"] == job_id for receipt in receipts)


@pytest.mark.parametrize("name", ["compute_cancel", "compute_close"])
def test_a_sub_agents_stop_declares_that_it_can_write_files(name):
    """Its hooks capture only for a tool that says so."""
    tool = get_tool(name)
    assert tool.writes_files is True
    assert tool.derived_write_path is True
    assert tool.secret_path_key is None


# --------------------------------------------------------------------------
# the manager on its own, as the agent's kernel uses it
# --------------------------------------------------------------------------


@pytest.fixture(params=["ledger", "memory"])
def manager(request, tmp_path, lab):
    """With a ledger, and without one: then memory is the only record."""
    (tmp_path / "skills").mkdir()
    registry.add_host("lab", data_dir=tmp_path)
    fields = {"data_dir": tmp_path, "skills_dir": tmp_path / "skills"}
    if request.param == "ledger":
        fields["db_path"] = Config(data_dir=tmp_path).db_path
    made = ComputeManager(types.SimpleNamespace(**fields), workspace=tmp_path / "ws")
    assert (made._store is None) == (request.param == "memory")
    return made


def test_the_reply_keeps_its_shape(manager, lab):
    """The agent reads `status`, `conflict` and `hint`; the files it reads from
    `result()`, which has always listed them."""
    job_id = manager.submit({"provider": "ssh:lab", "command": "echo 42 > a.txt"})[
        "job_id"
    ]
    _until((lab.own(job_id) / "rc").exists, "the job to end")

    for _attempt in range(2):
        reply = manager.cancel({"job_id": job_id})
        assert set(reply) == {"status", "conflict", "hint"}
        assert reply["status"] == states.SUCCEEDED
        assert reply["conflict"] == {
            "requested": states.CANCELLED,
            "actual": states.SUCCEEDED,
        }
    assert manager._jobs[job_id]["status"] == states.SUCCEEDED
    assert manager._live_count() == 0


def test_a_stop_goes_by_what_was_on_record_when_it_began(manager, lab):
    """Another one came in between and could not fetch the files either."""
    job_id = manager.submit({"provider": "ssh:lab", "command": "echo 42 > a.txt"})[
        "job_id"
    ]
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    met = []

    def another_comes_first(script, run):
        if _is_stop(script) and not met:
            met.append(job_id)
            with pytest.raises(ComputeError):
                manager.cancel({"job_id": job_id})
            assert manager._recorded(manager._jobs[job_id])["reason"]
        return _broken_transfer(script, run)

    lab.answer = another_comes_first
    with pytest.raises(ComputeError):
        manager.cancel({"job_id": job_id})

    assert met == [job_id]
    lab.answer = lambda script, run: None
    assert manager.result({"job_id": job_id})["status"] == states.SUCCEEDED


def test_close_records_the_end_it_finds_and_releases_the_rest(manager, lab):
    """`close` promises `already_terminal` for a job that ended by itself, and
    it uses the same stop. One finished, one vanished, one still running."""
    finished = manager.submit({"provider": "ssh:lab", "command": "echo 42 > a.txt"})
    vanished = manager.submit({"provider": "ssh:lab", "command": "sleep 600"})
    running = manager.submit({"provider": "ssh:lab", "command": "sleep 600"})
    ids = [item["job_id"] for item in (finished, vanished, running)]
    _until((lab.own(ids[0]) / "rc").exists, "the job to end")
    gone = manager._jobs[ids[1]]["pgid"]
    os.killpg(int(gone), signal.SIGKILL)
    _until(lambda: _group_is_gone(gone), "the killed job to go")

    reply = manager.close({"provider": "ssh:lab", "job_ids": ids})

    assert reply["released"] == [ids[2]]
    assert {item["job_id"]: item["status"] for item in reply["already_terminal"]} == {
        ids[0]: states.SUCCEEDED,
        ids[1]: states.FAILED,
    }
    assert "unreleased" not in reply
    assert (manager._hpc_root / ids[0] / "a.txt").read_text() == "42\n"
    assert manager._live_count() == 0


def test_close_leaves_a_job_whose_files_did_not_come_back(manager, lab):
    """Released would mean forgotten, with the results still on the remote."""
    job_id = manager.submit({"provider": "ssh:lab", "command": "echo 42 > a.txt"})[
        "job_id"
    ]
    _until((lab.own(job_id) / "rc").exists, "the job to end")
    lab.answer = _broken_transfer
    reply = manager.close({"provider": "ssh:lab", "job_ids": [job_id]})
    assert reply["released"] == []
    assert [item["job_id"] for item in reply["unreleased"]] == [job_id]
    assert "connection reset" in reply["unreleased"][0]["error"]

    lab.answer = lambda script, run: None
    assert manager.result({"job_id": job_id})["status"] == states.SUCCEEDED


# --------------------------------------------------------------------------
# a sandbox: stopping it destroys the only copy of the results
# --------------------------------------------------------------------------


class _Cloud:
    """The confined provider helper, one process per operation.

    It keeps what the real one keeps: a sandbox is reused, every job has a
    directory of its own in there, the phase is written last, and a destroyed
    sandbox is not found.
    """

    def __init__(self):
        #: For each sandbox, what its jobs left in their directories.
        self.sandboxes: dict[str, dict[str, dict] | None] = {}
        self.ops: list[str] = []
        #: Operations that fail, for every job or, with its id behind it, for one.
        self.fail: dict[str, str] = {}
        #: Those of a time limit, once `finish` was called, by the helper's names.
        self.markers: dict[str, bool] = {}

    def __call__(self, argv, **_kw):
        cloud = self
        at = argv.index("oneshot")
        op, stage = argv[at + 2], Path(argv[at + 3])

        class _Helper:
            stdin = types.SimpleNamespace(write=lambda _data: None, close=lambda: None)
            returncode = 0

            def wait(self, timeout=None):
                reply = cloud._run(op, stage)
                if reply is not None:
                    (stage / "reply.json").write_text(json.dumps(reply))
                return 0

            def kill(self):
                return None

        return _Helper()

    def finish(self, exit_code: int, job_id: str = "", /, **files: str) -> None:
        """This job ends, or else the last one that went into each sandbox."""
        for sandbox in filter(None, self.sandboxes.values()):
            for name in [*sandbox][-1:] if not job_id else [f"/work/{job_id}"]:
                if name in sandbox:
                    sandbox[name].update(phase=exit_code, files=files)

    def _run(self, op, stage):
        request = json.loads((stage / "req.json").read_text())
        named = f"{op}:look" if request.get("probe_only") else op
        self.ops.append(named)
        job_id = (request.get("workdir") or "").rpartition("/")[2]
        for failing in (named, f"{named} {job_id}"):
            if failing in self.fail:
                return {"ok": False, "kind": "transient", "msg": self.fail[failing]}
        if op == "create":
            sandbox_id = f"sbx-{len(self.sandboxes) + 1}"
            self.sandboxes[sandbox_id] = {}
            return {"ok": True, "sandbox_id": sandbox_id}
        if op == "reconcile":
            there = [name for name, one in self.sandboxes.items() if one is not None]
            return {"ok": True, "sandboxes": [{"sandbox_id": name} for name in there]}
        sandbox = self.sandboxes.get(request["sandbox_id"])
        if sandbox is None:
            return {"ok": False, "kind": "not_found", "msg": "no such sandbox"}
        if op == "terminate":
            self.sandboxes[request["sandbox_id"]] = None
            return {"ok": True}
        if op == "submit":
            for done in request["clear"]:
                sandbox.pop(done, None)
            assert request["workdir"] not in sandbox
            sandbox[request["workdir"]] = {}
            return {"ok": True}
        assert op == "wait", op
        # Without a name it is the one directory that all jobs shared once.
        work = sandbox.get(request["workdir"] or "/work", {})
        if "phase" not in work:
            return {"ok": True, "ready": False}
        reply = {
            "ok": True,
            "ready": True,
            "job_exit_code": work["phase"],
            "job_wall_s": 1,
            "deadline_fired": False,
            "job_timeout_fired": False,
            "stdout_tail": "",
            "stderr_tail": "",
            **self.markers,
        }
        if request.get("probe_only"):
            return reply
        with tarfile.open(stage / "out.tar.gz", "w:gz") as archive:
            for name, text in work["files"].items():
                info = tarfile.TarInfo(name.replace("_", "."))
                info.size = len(text)
                archive.addfile(info, io.BytesIO(text.encode()))
        return reply


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    made = _Cloud()
    monkeypatch.setattr("openai4s.compute.manager.subprocess.Popen", made)
    return made


@pytest.fixture
def rented(tmp_path, cloud):
    """A manager whose provider rents out sandboxes."""
    provider = tmp_path / "skills" / "remote-compute-fake"
    provider.mkdir(parents=True)
    (provider / "provider.json").write_text('{"id": "fake"}')
    (provider / "provider.py").write_text("PROVIDER = object()\n")
    (tmp_path / "ws").mkdir()
    cfg = types.SimpleNamespace(
        data_dir=tmp_path,
        skills_dir=tmp_path / "skills",
        db_path=Config(data_dir=tmp_path).db_path,
    )
    return ComputeManager(cfg, workspace=tmp_path / "ws")


def _rent(manager) -> str:
    return manager.submit({"provider": "byoc:fake", "command": "train.py"})["job_id"]


def _row(manager, job_id) -> dict:
    return get_store(manager.cfg.db_path).get_compute_job(job_id)


@pytest.mark.parametrize(
    "exit_code, ended_as", [(0, states.SUCCEEDED), (3, states.FAILED)]
)
def test_a_finished_sandbox_job_is_collected_before_its_sandbox_goes(
    rented, cloud, exit_code, ended_as
):
    job_id = _rent(rented)
    cloud.finish(exit_code, answer_txt="42\n")
    cloud.ops.clear()

    reply = rented.cancel({"job_id": job_id})

    assert reply["status"] == ended_as
    assert reply["conflict"]["actual"] == ended_as
    row = _row(rented, job_id)
    assert (row["status"], row["exit_code"]) == (ended_as, exit_code)
    assert [item["path"] for item in row["artifact_manifest"]] == ["answer.txt"]
    assert (rented._hpc_root / job_id / "answer.txt").read_text() == "42\n"
    # Collected first; and the sandbox is still released, or it goes on billing.
    assert cloud.ops == ["wait:look", "wait", "terminate"]
    assert list(cloud.sandboxes.values()) == [None]


def test_a_running_sandbox_job_is_stopped_and_cancelled(rented, cloud):
    job_id = _rent(rented)
    assert rented.cancel({"job_id": job_id}) == {"status": "cancelled"}
    assert _row(rented, job_id)["status"] == states.CANCELLED
    assert list(cloud.sandboxes.values()) == [None]


def test_a_sandbox_that_cannot_be_looked_at_is_still_stopped(rented, cloud):
    """The look is for the record. It must never keep a sandbox running."""
    job_id = _rent(rented)
    cloud.fail["wait:look"] = "the provider did not answer"
    assert rented.cancel({"job_id": job_id}) == {"status": "cancelled"}
    assert list(cloud.sandboxes.values()) == [None]


def test_a_reused_sandbox_does_not_lend_one_job_the_outcome_of_another(rented, cloud):
    """Read for the older job, what the newer one left would go on record with its
    exit code and its files under the wrong id."""
    older, newer = _rent(rented), _rent(rented)
    assert rented._jobs[older]["sandbox_id"] == rented._jobs[newer]["sandbox_id"]
    cloud.finish(0, answer_txt="the newer job's\n")
    cloud.ops.clear()
    assert rented.cancel({"job_id": older})["status"] == states.CANCELLED
    assert _row(rented, older)["exit_code"] is None
    assert not (rented._hpc_root / older).exists()
    assert _row(rented, newer)["exit_code"] == 0


def test_a_job_that_may_never_have_started_is_not_given_what_was_there(rented, cloud):
    """The submit was lost, and the job before it had ended in the same sandbox."""
    first = _rent(rented)
    cloud.finish(0, answer_txt="the first job's\n")
    assert rented.result({"job_id": first})["status"] == states.SUCCEEDED
    cloud.fail["submit"] = "timed out"
    with pytest.raises(ComputeError):
        _rent(rented)
    lost = next(job_id for job_id in rented._jobs if job_id != first)
    assert rented._jobs[lost]["status"] == states.UNKNOWN
    cloud.ops.clear()

    assert rented.cancel({"job_id": lost})["status"] == states.CANCELLED

    assert "wait" not in cloud.ops
    assert _row(rented, lost)["exit_code"] is None


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_a_sandbox_holding_uncollected_results_is_kept_once(rented, cloud, stop):
    """Destroying it cannot be undone, and one dropped connection is no reason.

    The answer says that it may still be billing, which is true, and the second
    request gives up on the files and releases it.
    """
    job_id = _rent(rented)
    cloud.finish(0, answer_txt="42\n")
    cloud.fail["wait"] = "stream reset"

    if stop == "cancel":
        with pytest.raises(ComputeError) as refused:
            rented.cancel({"job_id": job_id})
        assert refused.value.indeterminate is True
        assert refused.value.error_kind in states.CANCEL_INDETERMINATE_REASONS
    else:
        reply = rented.close({"provider": "byoc:fake", "job_ids": [job_id]})
        assert [item["job_id"] for item in reply["unreleased"]] == [job_id]
        assert reply["sandbox_released"] is False
    assert "terminate" not in cloud.ops
    row = _row(rented, job_id)
    assert row["status"] == states.RUNNING
    assert row["reason"].startswith("harvest pending: ")
    assert "stream reset" in row["reason"]

    if stop == "cancel":
        assert rented.cancel({"job_id": job_id})["status"] == states.FAILED
    else:
        reply = rented.close({"provider": "byoc:fake", "job_ids": [job_id]})
        assert [item["status"] for item in reply["already_terminal"]] == [states.FAILED]
        assert reply["sandbox_released"] is True
    row = _row(rented, job_id)
    assert (row["status"], row["exit_code"]) == (states.FAILED, 0)
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert "stream reset" in row["reason"]
    assert _has_words(row["reason"])
    assert list(cloud.sandboxes.values()) == [None]


def test_a_sandbox_job_without_a_readable_exit_code_is_not_called_cancelled(
    rented, cloud
):
    job_id = _rent(rented)
    cloud.finish(None)
    assert rented.cancel({"job_id": job_id})["status"] == states.FAILED
    row = _row(rented, job_id)
    assert row["exit_code"] is None
    assert row["termination_reason"] == "no_exit_code"
    assert _has_words(row["reason"])
    assert list(cloud.sandboxes.values()) == [None]


def test_an_outcome_on_record_survives_a_sandbox_that_would_not_stop(rented, cloud):
    job_id = _rent(rented)
    cloud.finish(0, answer_txt="42\n")
    cloud.fail["terminate"] = "the provider did not answer"
    with pytest.raises(ComputeError) as refused:
        rented.cancel({"job_id": job_id})
    assert refused.value.indeterminate is True
    row = _row(rented, job_id)
    assert row["status"] == states.SUCCEEDED
    assert not row["reason"]


def test_close_collects_a_finished_job_nobody_named(rented, cloud):
    """`close` destroys the sandbox under every job on it, listed or not."""
    job_id = _rent(rented)
    cloud.finish(0, answer_txt="42\n")
    reply = rented.close({"provider": "byoc:fake", "job_ids": []})
    assert reply["sandbox_released"] is True
    assert job_id not in reply["released"]
    assert _row(rented, job_id)["status"] == states.SUCCEEDED
    assert (rented._hpc_root / job_id / "answer.txt").read_text() == "42\n"


def test_the_reproduction_from_the_report(lab, tmp_path):
    """Submit, let it end, cancel: once directly and once after a refresh."""
    (tmp_path / "skills").mkdir()
    registry.add_host("lab", data_dir=tmp_path)
    cfg = types.SimpleNamespace(
        data_dir=tmp_path,
        skills_dir=tmp_path / "skills",
        db_path=Config(data_dir=tmp_path).db_path,
    )
    manager = ComputeManager(cfg, workspace=tmp_path / "ws")
    seen = []
    for refresh_first in (False, True):
        job_id = manager.submit(
            {
                "provider": "ssh:lab",
                "command": "echo 42 > answer.txt",
                "outputs": ["answer.txt"],
            }
        )["job_id"]
        _until((lab.own(job_id) / "rc").exists, "the job to end")
        if refresh_first:
            _until(
                lambda: manager.result({"job_id": job_id})["status"] != "running",
                "the refresh to see the end",
            )
        reply = manager.cancel({"job_id": job_id})
        row = _row(manager, job_id)
        seen.append(
            (
                reply["status"],
                row["status"],
                row["exit_code"],
                sorted(item["path"] for item in row["artifact_manifest"] or []),
            )
        )
    files = ["answer.txt", "stderr.log", "stdout.log"]
    assert seen == [(states.SUCCEEDED, states.SUCCEEDED, 0, files)] * 2
