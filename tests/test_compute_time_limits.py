"""A sandbox job that ran out of time, and a sandbox that has little of it left.

Two clocks can stop a job in a `byoc:*` sandbox. One is its own
`timeout_seconds`. The other is the lifetime of the sandbox, which it shares with
the jobs before it. The wrapper that runs in the sandbox leaves a marker for each,
because an exit code proves nothing: a command may exit with 124 or 143 by itself.

The helper read those markers for a stop alone, which looks before it destroys a
sandbox, and the manager then dropped them. A poll never asked. So a job that had
reached its own limit was `failed` with exit code 124, where the documentation
promises `timed_out`, and one that the sandbox had no time for was `failed` with
exit code 143 and not a word about why.

In the first part the manager, the helper and the wrapper are the shipped ones and
the commands really run. Only the sandboxes are not: they are folders.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

import openai4s_compute_provider
from openai4s.compute import manager as manager_module
from openai4s.compute import states
from openai4s.compute.manager import ComputeError, ComputeManager
from openai4s.config import Config
from openai4s_compute_provider import STAGE_PREFIX, ByocError, ByocResident
from tests import test_compute_warm_sandbox
from tests.test_compute_cancel_ended_job import (
    _has_words,
    _rent,
    _row,
    _shown_beside_a_stop,
    _until,
)
from tests.test_compute_warm_sandbox import _close, _page, _rows, _submit

# The provider is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

#: One agent session, and the stand-in for the provider's helper that it talks to.
agent, cloud = test_compute_warm_sandbox.agent, test_compute_warm_sandbox.cloud

#: Rents out folders of this machine. What the helper runs in one really runs.
#: (On macOS, tar(1) would pack a second file with the attributes of each.)
_FOLDERS = """\
import os, re, shutil, subprocess, types, uuid
from pathlib import Path

ROOT = Path(__file__).with_name("sandboxes")


class PROVIDER:
    secret_env_prefixes = ()
    token_scrub_regex = re.compile("(?!)")

    def __init__(self, *, repl=False):
        pass

    def apply_auth(self, creds):
        pass

    def import_and_patch(self):
        pass

    def create_sandbox(self, spec, install_id, tags=None):
        name = "sbx-" + uuid.uuid4().hex[:8]
        (ROOT / name).mkdir(parents=True)
        (ROOT / name / "owner").write_text(install_id)
        return name

    def read_owner(self, sandbox_id):
        return (ROOT / sandbox_id / "owner").read_text()

    def terminate(self, sandbox_id):
        shutil.rmtree(ROOT / sandbox_id)

    def exec(self, sandbox_id, argv, stdin=()):
        work = str(ROOT / sandbox_id / "work")
        process = subprocess.Popen(
            [arg.replace("/work", work) for arg in argv],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env={**os.environ, "COPYFILE_DISABLE": "1"},
        )
        for chunk in stdin:
            process.stdin.write(chunk)
        process.stdin.close()
        output = iter(lambda: process.stdout.read(65536), b"")
        return types.SimpleNamespace(stdout=output, wait=process.wait)
"""

#: For a machine without setsid(1), which macOS is.
_SETSID = """\
#!{python} -SE
import os, sys

os.setsid()
os.execvp(sys.argv[1], sys.argv[1:])
"""


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """Builds the manager of one more agent session, with sandboxes of its own."""
    if not shutil.which("timeout"):
        pytest.skip("the wrapper enforces a job's own limit with timeout(1)")
    provider = tmp_path / "skills" / "remote-compute-folders"
    provider.mkdir(parents=True)
    (provider / "provider.json").write_text('{"id": "folders"}')
    (provider / "provider.py").write_text(_FOLDERS)
    if not shutil.which("setsid"):
        setsid = tmp_path / "bin" / "setsid"
        setsid.parent.mkdir()
        setsid.write_text(_SETSID.format(python=sys.executable))
        setsid.chmod(0o755)
        monkeypatch.setenv("PATH", f"{setsid.parent}{os.pathsep}{os.environ['PATH']}")
    main = Path(openai4s_compute_provider.__file__).with_name("__main__.py")
    helper = tmp_path / "helper.py"
    helper.write_text(
        "import runpy, sys\n"
        "sys.dont_write_bytecode = True\n"
        f"runpy.run_path({str(main)!r}, run_name='__main__')\n"
    )
    monkeypatch.setattr(manager_module, "_HELPER_MAIN", str(helper))
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    # Ten minutes, one, and one more.
    monkeypatch.setattr(manager_module, "HARVEST_MARGIN_S", 2)
    monkeypatch.setattr(manager_module, "TERM_GRACE_S", 1)
    monkeypatch.setattr(manager_module, "MIN_RUN_S", 1)
    cfg = types.SimpleNamespace(
        data_dir=tmp_path,
        skills_dir=tmp_path / "skills",
        db_path=Config(data_dir=tmp_path).db_path,
    )

    def session(name) -> ComputeManager:
        return ComputeManager(cfg, workspace=tmp_path / name)

    session.sandboxes = provider / "sandboxes"
    return session


_SAVED = "echo 42 > out/answer.txt; "


@pytest.mark.parametrize(
    "command, limits, ended_as, exit_codes, because",
    [
        ("exec sleep 60", {"own": 2}, states.TIMED_OUT, {124}, None),
        # Stopped from outside, GNU's timeout(1) passes on the 143 of its command.
        # That of uutils, which Ubuntu 26.04 comes with, says 124.
        (
            "exec sleep 60",
            {"sandbox": 8},
            states.TIMED_OUT,
            {124, 143},
            "sandbox_deadline",
        ),
        ("exit 124", {"own": 60, "sandbox": 600}, states.FAILED, {124}, None),
        ("exit 143", {"own": 60, "sandbox": 600}, states.FAILED, {143}, None),
    ],
    ids=["its own limit", "the sandbox's", "exits with 124", "exits with 143"],
)
def test_how_a_job_ran_out_of_time_is_on_record_whoever_asks(
    folders, command, limits, ended_as, exit_codes, because
):
    """A poll, a cancel and a `close` each find a job over that nobody had asked
    about. The marker decides, never the exit code, and its files come back."""
    spec = {"timeout_seconds": limits.get("own", 60)}
    if "sandbox" in limits:
        spec["provider_params"] = {"folders": {"timeout": limits["sandbox"]}}
    asked = {}
    for who in ("poll", "cancel", "close"):
        session = folders(who)
        reply = session.submit(
            {"provider": "byoc:folders", "command": _SAVED + command, **spec}
        )
        asked[who] = session, reply["job_id"]
    records = {}
    for who, (session, job_id) in asked.items():
        sandbox = folders.sandboxes / _row(session, job_id)["sandbox_id"]
        _until((sandbox / "work" / job_id / ".phase").exists, "the job to end")
        if who == "close":
            reply = session.close({"provider": "byoc:folders", "job_ids": [job_id]})
            assert [job["status"] for job in reply["already_terminal"]] == [ended_as]
        else:
            ask = session.result if who == "poll" else session.cancel
            assert ask({"job_id": job_id})["status"] == ended_as
        row = _row(session, job_id)
        records[who] = (row["status"], row["exit_code"], row["termination_reason"])
        assert sorted(item["path"] for item in row["artifact_manifest"]) == [
            "out/answer.txt",
            "stderr.log",
            "stdout.log",
        ]
        assert bool(row["reason"]) == bool(because)
        if because:
            assert "did not fail" in row["reason"] and _has_words(row["reason"])
        session.close({"provider": "byoc:folders", "job_ids": []})
    told = set(records.values())
    assert len(told) == 1, records
    status, exit_code, reason = told.pop()
    assert (status, reason) == (ended_as, because)
    assert exit_code in exit_codes


# --------------------------------------------------------------------------
# what the helper tells, and what the manager makes of it
# --------------------------------------------------------------------------


class _Asked:
    """The sandbox of a job that is over, and its answers about the markers."""

    token_scrub_regex = re.compile("(?!)")

    def __init__(self, *answers):
        self.answers = list(answers)

    def read_owner(self, sandbox_id):
        return "this install"

    def exec(self, sandbox_id, argv, stdin=()):
        output, exit_code = b"", 0
        if ".job_timeout_fired" in argv[-1]:
            output, exit_code = self.answers.pop(0)
        elif argv == ["cat", "/work/.phase"]:
            output = b"done:143:7"
        elif "wc -c" in argv[-1]:
            output = b"0\n"
        if isinstance(output, Exception):
            raise output
        return types.SimpleNamespace(stdout=iter([output]), wait=lambda: exit_code)


_LOST = ByocError("transient", "no answer"), 0


@pytest.mark.parametrize("look", [True, False], ids=["a stop looks", "it is collected"])
@pytest.mark.parametrize(
    "answers, says",
    [
        ([(b"J.", 0)], {"job_timeout_fired": True, "deadline_fired": False}),
        ([(b"D.", 0)], {"job_timeout_fired": False, "deadline_fired": True}),
        ([(b".", 0)], {"job_timeout_fired": False, "deadline_fired": False}),
        ([_LOST, (b"D.", 0)], {"job_timeout_fired": False, "deadline_fired": True}),
        ([_LOST, _LOST], {"ok": False, "kind": "transient"}),
        # A `docker exec` that lost its daemon prints nothing and exits 255. If only
        # its stream was closed, it exits with 0.
        ([(b"", 255), (b"", 255)], {"ok": False, "kind": "transient"}),
        ([(b"", 0), (b"D", 0)], {"ok": False, "kind": "transient"}),
        ([(b"", 0), (b"D.", 0)], {"job_timeout_fired": False, "deadline_fired": True}),
    ],
    ids=[
        "its own",
        "the sandbox's",
        "neither",
        "lost once",
        "lost",
        "exit 255",
        "cut off",
        "cut off once",
    ],
)
def test_the_helper_tells_which_limit_was_reached_or_that_it_cannot(
    look, answers, says
):
    """Taken for "no limit was reached", an answer that was lost would call the
    command a failure for good. The job stays open instead, and is asked again."""
    helper = ByocResident(_Asked(*answers))
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        helper._started_on = stage
        request = {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        reply = helper._op_wait({**request, "probe_only": look})
    assert says.items() <= reply.items()


@pytest.mark.parametrize("look", [True, False], ids=["a stop looks", "it is collected"])
@pytest.mark.parametrize("lost", [1, 2], ids=["once", "twice"])
def test_an_exit_code_that_was_not_read_is_not_made_up(look, lost):
    """`docker exec` prints nothing and exits 255 when it loses its daemon. Taken for
    the file, that made a job a failure for good whose exit code was 0."""

    class Loses(_Asked):
        def exec(self, sandbox_id, argv, stdin=()):
            nonlocal lost
            if argv == ["cat", "/work/.phase"] and lost:
                lost -= 1
                return types.SimpleNamespace(stdout=iter([b""]), wait=lambda: 255)
            return super().exec(sandbox_id, argv, stdin)

    twice = lost == 2
    helper = ByocResident(Loses((b".", 0)))
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        helper._started_on = stage
        request = {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        reply = helper._op_wait({**request, "probe_only": look})
    if twice:
        assert (reply["ok"], reply["kind"]) == (False, "transient"), "it asks again"
    else:
        assert reply["job_exit_code"] == 143
        assert "phase_read_error" not in reply


_BOTH = {"job_timeout_fired": True, "deadline_fired": True}


@pytest.mark.parametrize(
    "markers, because, outputs, note",
    [
        ({"job_timeout_fired": True}, None, [], ""),
        ({"job_timeout_fired": True}, "outputs_unverified", ["model.pt"], "model.pt"),
        ({"deadline_fired": True}, "sandbox_deadline", [], "did not fail"),
        ({"deadline_fired": True}, "sandbox_deadline", ["model.pt"], "did not fail"),
        # Then it had all the time that was asked for.
        (_BOTH, None, [], ""),
    ],
    ids=["own", "own, no file", "sandbox's", "sandbox's, no file", "both"],
)
@pytest.mark.parametrize("exit_code", [0, 124, 137, 143])
def test_every_answer_about_the_job_says_why_it_stopped(
    agent, cloud, markers, because, outputs, note, exit_code
):
    """Not only the poll that recorded it. The exit code makes no difference: a
    command that saves its work when it is told to stop may exit with 0."""
    job_id = _submit(agent, outputs=outputs)["job_id"]
    cloud.finish(exit_code, checkpoint_pt="half")
    cloud.markers = markers

    first = agent.result({"job_id": job_id})
    later = agent.result({"job_id": job_id})

    assert (first["status"], first["exit_code"]) == (states.TIMED_OUT, exit_code)
    assert first.get("termination_reason") == because
    assert note in first.get("reason", "")
    assert ("model.pt" in first.get("reason", "")) == bool(outputs)
    if because == "sandbox_deadline":
        assert _has_words(first["reason"])
    assert later["cached"] is True
    told = "status", "exit_code", "reason", "termination_reason", "output_files"
    assert [first.get(key) for key in told] == [later.get(key) for key in told]


@pytest.mark.parametrize("stop", ["cancel", "close"])
@pytest.mark.parametrize("answers", [True, False], ids=["looks again", "cannot look"])
@pytest.mark.parametrize(
    "marker, exit_code, because",
    [
        ("job_timeout_fired", 124, "outputs_unverified"),
        ("deadline_fired", 143, "sandbox_deadline"),
        (None, 124, "outputs_unverified"),
    ],
    ids=["its own limit", "the sandbox's", "none"],
)
def test_files_that_never_came_back_do_not_hide_a_time_limit(
    agent, cloud, stop, answers, marker, exit_code, because
):
    """One stop keeps the sandbox for the files and the next gives them up. The
    sandbox may answer no question by then. What the first stop saw still holds."""
    job_id = _rent(agent)
    cloud.finish(exit_code)
    cloud.markers = {marker: True} if marker else {}
    cloud.fail["wait"] = "stream reset"
    with pytest.raises(ComputeError, match="had already ended"):
        agent.cancel({"job_id": job_id})
    if not answers:
        cloud.fail["wait:look"] = "no answer"

    if stop == "cancel":
        _page(agent).cancel({"job_id": job_id})
    else:
        _close(agent, job_id)

    ended_as = states.TIMED_OUT if marker else states.FAILED
    row = _row(agent, job_id)
    assert (row["status"], row["exit_code"]) == (ended_as, exit_code)
    assert row["termination_reason"] == because
    assert ("did not fail" in row["reason"]) == (because == "sandbox_deadline")
    assert "they go with its sandbox: stream reset" in row["reason"]
    assert _has_words(row["reason"])


# --------------------------------------------------------------------------
# a job is not sent in to be stopped at once
# --------------------------------------------------------------------------


class _Uploads:
    """A sandbox that takes the inputs, and what is then done in it."""

    def __init__(self):
        self.done = []

    def read_owner(self, sandbox_id):
        return "this install"

    def exec(self, sandbox_id, argv, stdin=()):
        self.done.append(argv[-1])
        says = [b"openai4s-unpacked"] if "tar -x" in argv[-1] else []
        return types.SimpleNamespace(stdout=says, wait=lambda: 0)


@pytest.mark.parametrize(
    "left, least, starts",
    [(40, 30, True), (20, 30, False), (-5, 30, False), (-5, 0, True), (None, 30, True)],
    ids=["enough", "too little", "none", "an older host", "no deadline"],
)
def test_a_job_that_the_sandbox_has_no_time_for_is_not_launched(left, least, starts):
    """The host has looked before, but to upload the inputs can take minutes. This
    is the last moment at which it is certain that nothing of the job has run."""
    sandbox = _Uploads()
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        (Path(stage) / "in.tar.gz").write_bytes(b"")
        request = {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        request |= {"harvest_margin_s": 600, "min_run_s": least}
        if left is not None:
            request["sandbox_deadline_epoch"] = int(time.time()) + 600 + left
        helper = ByocResident(sandbox)
        helper._started_on = stage
        if starts:
            assert helper._op_submit(request)["ok"] is True
        else:
            with pytest.raises(ByocError, match="so the job was not started"):
                helper._op_submit(request)
            # A `run.sh` without its end would keep an idle sandbox from ending.
            assert sandbox.done[-1] == "rm -f /work/run.sh"
    assert any("_openai4s_wrapper" in what for what in sandbox.done) is starts
    assert helper._starting is starts, "the host takes the refusal for a definite one"


@pytest.mark.parametrize("left", [3000, 610])
def test_the_sandbox_is_told_how_long_and_not_until_when(left):
    """Its clock is not the host's. The wrapper takes the earlier end of the two, so
    one that is two minutes ahead stopped the job two minutes early, or at once."""
    sandbox = _Uploads()
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        (Path(stage) / "in.tar.gz").write_bytes(b"")
        helper = ByocResident(sandbox)
        helper._started_on = stage
        helper._op_submit(
            {
                "sandbox_id": "s",
                "install_id": "this install",
                "stage": stage,
                "harvest_margin_s": 600,
                "sandbox_deadline_epoch": int(time.time()) + left,
            }
        )
    launch = next(what for what in sandbox.done if "_openai4s_wrapper" in what)
    told = re.search(r"OPENAI4S_SANDBOX_REMAINING_S=(\d+)", launch)
    assert told and left - 5 <= int(told[1]) <= left
    assert "DEADLINE_EPOCH" not in launch


@pytest.mark.parametrize(
    "lifetime, own, fits",
    [
        (600, {}, False),
        (659, {}, False),
        (660, {}, True),
        (609, {"timeout_seconds": 10}, False),
        (610, {"timeout_seconds": 10}, True),
        (0, {}, True),
    ],
)
def test_a_lifetime_that_no_job_fits_into_is_refused(agent, cloud, lifetime, own, fits):
    """The last ten minutes are kept for collecting the files, so in a sandbox with
    a lifetime of ten every job would be stopped at once, the first one too."""
    params = {"provider_params": {"fake": {"timeout": lifetime}}}
    if fits:
        assert _submit(agent, **params, **own)["status"] == states.RUNNING
        # Half of what it takes here: the upload may use up some of it.
        assert cloud.requests[-1][1]["min_run_s"] == (5 if own else 30)
        return
    with pytest.raises(ComputeError, match=str(600 + own.get("timeout_seconds", 60))):
        _submit(agent, idempotency_key="k", **params, **own)
    assert (cloud.ops, _rows(agent)) == ([], [])
    assert _submit(agent, idempotency_key="k")["status"] == states.RUNNING


# --------------------------------------------------------------------------
# a warm sandbox with too little time left for the next job
# --------------------------------------------------------------------------


def _ran(agent, cloud, left: float) -> str:
    """One job has been collected from a sandbox with this many seconds left for the
    next one, the ten minutes for collecting files not counted."""
    job_id = _submit(agent)["job_id"]
    cloud.finish(0)
    assert agent.result({"job_id": job_id})["status"] == states.SUCCEEDED
    _near_its_end(agent, left)
    cloud.ops.clear()
    return job_id


def _near_its_end(agent, left: float) -> None:
    agent._sandbox_deadlines["fake"] = time.time() + 600 + left


@pytest.mark.parametrize(
    "left, own, reused",
    [
        (90, {}, True),
        (50, {}, False),
        (-500, {}, False),
        (50, {"timeout_seconds": 40}, True),
        (30, {"timeout_seconds": 40}, False),
        (None, {}, True),
    ],
    ids=["enough", "too little", "none", "a short job", "not even that", "no lifetime"],
)
def test_a_job_does_not_go_to_a_sandbox_without_time_for_it(
    agent, cloud, left, own, reused
):
    """The old sandbox is destroyed before the new one is created: two would be paid
    for. The agent is told, because what it had installed is not in the new one."""
    _ran(agent, cloud, left or 0)
    if left is None:
        del agent._sandbox_deadlines["fake"]

    reply = _submit(agent, provider_params={"fake": {"timeout": 3600}}, **own)

    assert reply["status"] == states.RUNNING
    assert cloud.ops == (["submit"] if reused else ["terminate", "create", "submit"])
    assert cloud.running == ["sbx-1" if reused else "sbx-2"]
    assert _rows(agent)[-1]["sandbox_id"] == cloud.running[0]
    assert ("has been destroyed" in reply.get("system_note", "")) is not reused
    if not reused:
        assert 3500 < agent._sandbox_deadlines["fake"] - time.time() <= 3600
        cloud.ops.clear()
        assert "system_note" not in _submit(agent, **own), "it was said once"
        assert cloud.ops == ["submit"]


@pytest.mark.parametrize("ended", [True, False], ids=["it ended", "it still runs"])
def test_what_nobody_has_collected_is_not_destroyed_for_another_job(
    agent, cloud, ended
):
    """The refusal names the job that is in the way, and leaves nothing to clean up."""
    first = _submit(agent)["job_id"]
    if ended:
        cloud.finish(0, answer_txt="42\n")
    _near_its_end(agent, 10)
    cloud.ops.clear()

    with pytest.raises(ComputeError, match=first) as refused:
        _submit(agent, idempotency_key="k")

    assert refused.value.error_kind == "reuse_window_exhausted"
    assert refused.value.indeterminate is False
    # It was asked whether it is still there, and that is all.
    assert cloud.ops == ["reconcile"]
    assert (cloud.running, len(_rows(agent))) == (["sbx-1"], 1)
    if ended:
        assert agent.result({"job_id": first})["status"] == states.SUCCEEDED
        assert (agent._hpc_root / first / "answer.txt").read_text() == "42\n"
    else:
        assert agent.cancel({"job_id": first}) == {"status": "cancelled"}
    cloud.ops.clear()
    assert _submit(agent, idempotency_key="k")["status"] == states.RUNNING
    assert cloud.ops == ["terminate"] * ended + ["create", "submit"]


@pytest.mark.parametrize("last", [0, 1, 2], ids=["the oldest", "between", "the newest"])
def test_one_job_that_nobody_has_collected_is_enough_to_keep_a_sandbox(
    agent, cloud, last
):
    """Several jobs can be in there, each in a directory of its own. The refusal names
    all that are in the way, and it is over when the last of them was collected."""
    jobs = [_submit(agent)["job_id"] for _ in range(3)]
    for job_id in jobs:
        cloud.finish(0, job_id, answer_txt=f"from {job_id}")
    _near_its_end(agent, 10)

    def in_the_way() -> list[str]:
        with pytest.raises(ComputeError) as refused:
            _submit(agent)
        assert refused.value.error_kind == "reuse_window_exhausted"
        assert cloud.running == ["sbx-1"]
        return [job_id for job_id in jobs if job_id in str(refused.value)]

    def collect(job_id) -> None:
        assert agent.result({"job_id": job_id})["status"] == states.SUCCEEDED
        answer = agent._hpc_root / job_id / "answer.txt"
        assert answer.read_text() == f"from {job_id}"

    assert in_the_way() == jobs
    for job_id in jobs:
        if job_id != jobs[last]:
            collect(job_id)
    assert in_the_way() == [jobs[last]]
    collect(jobs[last])
    assert _submit(agent)["status"] == states.RUNNING
    assert cloud.running == ["sbx-2"]


def test_a_job_that_nobody_collected_in_time_is_in_nobodys_way(agent, cloud):
    """The agent comes back when the lifetime is over. What that job left went with
    its sandbox, so the refusal above would protect nothing. To follow its advice did
    not help either: a poll of the job fails, because there is nothing to ask."""
    lost = _submit(agent)["job_id"]
    _near_its_end(agent, -7200)
    cloud.expire()
    cloud.ops.clear()

    reply = _submit(agent, idempotency_key="k")

    assert reply["status"] == states.RUNNING
    assert "has ended, or is not known to the provider" in reply["system_note"]
    assert cloud.ops == ["reconcile", "create", "submit"]
    assert cloud.running == ["sbx-2"]
    assert _row(agent, reply["job_id"])["sandbox_id"] == "sbx-2"
    assert _row(agent, lost)["sandbox_id"] == "sbx-1", "it is not where the new one is"
    cloud.ops.clear()
    assert "system_note" not in _submit(agent), "it was said once"
    assert cloud.ops == ["submit"]


@pytest.mark.parametrize("answer", ["no answer", "", "another list"])
def test_only_the_word_of_the_provider_gives_a_sandbox_up(agent, cloud, answer):
    """Without it, the sandbox may be there and at work: a second one would be paid
    for as well, and nobody would know of the first any more."""
    first = _submit(agent)["job_id"]
    _near_its_end(agent, 10)
    if answer == "no answer":
        cloud.fail["reconcile"] = answer
    elif answer:
        run = cloud._run
        cloud._run = lambda op, stage: (
            {"ok": True} if op == "reconcile" else run(op, stage)
        )
    else:
        cloud.silent.add("reconcile")

    with pytest.raises(ComputeError, match=first) as refused:
        _submit(agent)

    assert refused.value.error_kind == "reuse_window_exhausted"
    assert (cloud.running, len(_rows(agent))) == (["sbx-1"], 1)
    assert agent._sandboxes == {"fake": "sbx-1"}


def test_no_second_sandbox_while_the_first_may_still_be_there(agent, cloud):
    """The provider did not confirm, so the old one may go on billing. A job that is
    short enough can still go there, and is not told that it has a new one."""
    _ran(agent, cloud, 40)
    cloud.fail["terminate"] = "no answer"

    with pytest.raises(ComputeError, match="did not confirm") as refused:
        _submit(agent, idempotency_key="k")

    assert refused.value.error_kind == "reuse_window_exhausted"
    assert refused.value.indeterminate is False
    assert (cloud.ops, cloud.running, len(_rows(agent))) == (
        ["terminate"],
        ["sbx-1"],
        1,
    )
    short = _submit(agent, timeout_seconds=10)
    assert "system_note" not in short
    assert cloud.ops == ["terminate", "submit"]
    cloud.finish(0)
    assert agent.result({"job_id": short["job_id"]})["status"] == states.SUCCEEDED
    cloud.fail.clear()
    cloud.ops.clear()
    assert "has been destroyed" in _submit(agent, idempotency_key="k")["system_note"]
    assert cloud.ops == ["terminate", "create", "submit"]


@pytest.mark.parametrize("gone", ["not_found", "ownership_mismatch"])
def test_a_sandbox_that_had_ended_already_is_replaced_too(agent, cloud, gone):
    _ran(agent, cloud, -1000)
    cloud.gone = gone
    cloud.expire()

    note = _submit(agent)["system_note"]

    # It was not destroyed here, and that the provider does not know it proves little.
    assert "runs in a new one" in note and "may still be running and billing" in note

    assert cloud.ops == ["terminate", "create", "submit"]
    assert cloud.running == ["sbx-2"]


@pytest.mark.parametrize(
    "collected, during",
    [
        (True, "terminate"),
        (True, "create"),
        (True, "submit"),
        (False, "reconcile"),
        (False, "create"),
        (False, "submit"),
    ],
)
def test_another_job_waits_for_the_new_sandbox(agent, cloud, collected, during):
    """It comes while the old one is being replaced. It must not get into the old one
    any more, and one of its own would be a second one that is paid for."""
    if collected:
        _ran(agent, cloud, 10)
    else:
        _submit(agent)
        _near_its_end(agent, -10)
        cloud.expire()
        cloud.ops.clear()
    replies = []
    other = threading.Thread(target=lambda: replies.append(_submit(agent)))

    def meanwhile():
        other.start()
        other.join(0.5)
        assert other.is_alive(), "it did not wait"

    cloud.before[during] = meanwhile
    replies.append(_submit(agent))
    other.join(10)

    assert [reply["status"] for reply in replies] == [states.RUNNING] * 2
    assert cloud.ops.count("create") == 1
    assert cloud.running == ["sbx-2"]
    assert {row["sandbox_id"] for row in _rows(agent)[1:]} == {"sbx-2"}


@pytest.mark.parametrize("gets_in", [True, False], ids=["it gets in", "it is refused"])
def test_a_job_on_its_way_in_decides_first(agent, cloud, gets_in):
    """The time runs out while a job is being sent in, and the next one comes. That one
    has to wait: only the end of the submit says whether something is in its way."""
    _ran(agent, cloud, 90)
    said = []

    def next_job():
        try:
            said.append(_submit(agent)["status"])
        except ComputeError as refused:
            said.append(refused.error_kind)

    other = threading.Thread(target=next_job)

    def meanwhile():
        _near_its_end(agent, 10)
        other.start()
        other.join(0.5)
        assert other.is_alive(), "it did not wait"
        if not gets_in:
            cloud.refuse["submit"] = "invalid_request"
            cloud.before["terminate"] = cloud.refuse.clear

    cloud.before["submit"] = meanwhile
    if gets_in:
        _submit(agent)
    else:
        with pytest.raises(ComputeError, match="turned down"):
            _submit(agent)
    other.join(10)

    assert said == ["reuse_window_exhausted" if gets_in else states.RUNNING]
    assert cloud.running == ["sbx-1" if gets_in else "sbx-2"]


def test_a_stop_of_the_turn_is_heard_after_the_old_sandbox_is_gone(agent, cloud):
    _ran(agent, cloud, 10)
    stopped = []
    agent._turn_stopped = lambda: bool(stopped)
    cloud.after["terminate"] = lambda: stopped.append(True)

    with pytest.raises(ComputeError, match="nothing was submitted"):
        _submit(agent)

    assert (cloud.ops, cloud.running, len(_rows(agent))) == (["terminate"], [], 1)
    stopped.clear()
    assert "has been destroyed" in _submit(agent)["system_note"]


def _upload_takes(agent, cloud, seconds: float) -> None:
    """So long that the helper refuses the launch, as it words that."""
    answer = cloud._run

    def run(op, stage):
        if op != "submit":
            return answer(op, stage)
        cloud.ops.append(op)
        agent._sandbox_deadlines["fake"] -= seconds
        return {
            "ok": False,
            "kind": "transient",
            "msg": "there was no time left, so the job was not started",
            "indeterminate": False,
        }

    cloud._run = run


def test_a_new_sandbox_that_the_upload_wore_out_is_not_kept(agent, cloud):
    """No job has time to run in it, this one never did, and it was paid for. On record
    as `unknown`, the job held a slot and kept every later one out."""
    _upload_takes(agent, cloud, 3000)
    params = {"provider_params": {"fake": {"timeout": 3600}}}

    with pytest.raises(ComputeError, match="has been destroyed") as refused:
        _submit(agent, **params)

    assert (refused.value.error_kind, refused.value.indeterminate) == (
        "invalid_request",
        False,
    )
    assert "with a longer lifetime" in str(refused.value), "or it ends the same way"
    assert _has_words(str(refused.value))
    assert (cloud.ops, cloud.running) == (["create", "submit", "terminate"], [])
    (row,) = _rows(agent)
    assert (row["status"], row["termination_reason"]) == (
        states.FAILED,
        states.REASON_SUBMIT_REJECTED,
    )
    assert (row["sandbox_id"], row["reason"]) == (None, str(refused.value))
    assert agent.status({})["live"] == 0
    del cloud._run
    cloud.ops.clear()
    assert "system_note" not in _submit(agent), "nothing was in the old one"
    assert cloud.ops == ["create", "submit"]


@pytest.mark.parametrize("stop", ["cancel", "close"])
def test_it_stays_on_record_until_the_provider_confirms(agent, cloud, stop):
    """Without that, it may go on billing, and only this job names it. A stop tries
    again, and then the way is free."""
    _upload_takes(agent, cloud, 3000)
    params = {"provider_params": {"fake": {"timeout": 3600}}}
    cloud.fail["terminate"] = "no answer"

    with pytest.raises(ComputeError, match="did not confirm") as refused:
        _submit(agent, **params)

    assert refused.value.indeterminate is True
    (row,) = _rows(agent)
    assert (row["status"], row["sandbox_id"]) == (states.UNKNOWN, "sbx-1")
    assert "no answer" in row["reason"] and _has_words(row["reason"])
    assert agent.status({})["live"] == 1
    cloud.fail.clear()
    del cloud._run
    if stop == "cancel":
        assert agent.cancel({"job_id": row["job_id"]}) == {"status": "cancelled"}
    else:
        assert agent.close({"provider": "byoc:fake"})["sandbox_released"] is True
        why = _row(agent, row["job_id"])["reason"]
        assert "sandbox has been destroyed" in why and "did not confirm" not in why
        assert _has_words(why) and _shown_beside_a_stop(why)
    assert cloud.running == []
    assert _submit(agent, **params)["status"] == states.RUNNING


def test_a_warm_sandbox_that_the_upload_wore_out_is_replaced_by_the_next_job(
    agent, cloud
):
    """Other jobs have been in there, so what is in it is not for this one to end."""
    _ran(agent, cloud, 90)
    _upload_takes(agent, cloud, 80)

    with pytest.raises(ComputeError, match="submit it again, and it gets") as refused:
        _submit(agent)

    assert refused.value.indeterminate is False
    assert _has_words(str(refused.value))
    assert (cloud.ops, cloud.running) == (["submit"], ["sbx-1"])
    assert _rows(agent)[-1]["status"] == states.FAILED
    assert _rows(agent)[-1]["sandbox_id"] is None
    del cloud._run
    cloud.ops.clear()
    assert "has been destroyed" in _submit(agent)["system_note"]
    assert cloud.ops == ["terminate", "create", "submit"]


@pytest.mark.parametrize("said", [None, True], ids=["it did not say", "it may run"])
def test_a_job_that_may_have_started_is_left_where_it_is(agent, cloud, said):
    """The launch was not confirmed, and there is little time left. The job may be at
    work, so its sandbox is not for the submit to destroy."""
    _upload_takes(agent, cloud, 3000)
    refuses = cloud._run

    def run(op, stage):
        reply = refuses(op, stage)
        if op == "submit":
            del reply["indeterminate"]
            if said is not None:
                reply["indeterminate"] = said
        return reply

    cloud._run = run
    with pytest.raises(ComputeError) as unclear:
        _submit(agent, provider_params={"fake": {"timeout": 3600}})

    assert unclear.value.indeterminate is True
    assert (cloud.ops, cloud.running) == (["create", "submit"], ["sbx-1"])
    assert _rows(agent)[0]["status"] == states.UNKNOWN


def test_a_job_without_a_slot_costs_no_sandbox(agent, cloud):
    """Another job takes the last slot while the inputs of this one are packed."""
    _ran(agent, cloud, 10)

    def taken():
        agent._limit = 0
        return False

    agent._turn_stopped = taken
    with pytest.raises(ComputeError) as refused:
        _submit(agent)

    assert refused.value.error_kind == "session_concurrency_full"
    assert (cloud.ops, cloud.running) == ([], ["sbx-1"])


def test_the_next_job_runs_to_its_end_in_a_new_sandbox(folders):
    """With the shipped helper and wrapper. In the old one it was stopped at once."""
    session = folders("s")
    old = session.submit({"provider": "byoc:folders", "command": _SAVED})["job_id"]
    _until(lambda: session.result({"job_id": old})["status"] == "succeeded", "the job")
    session._sandbox_deadlines["folders"] = time.time() + 2.5

    reply = session.submit({"provider": "byoc:folders", "command": _SAVED + "sleep 1"})

    _until(
        lambda: session.result({"job_id": reply["job_id"]})["status"] != "running",
        "the next job",
    )
    assert _row(session, reply["job_id"])["status"] == states.SUCCEEDED
    left = [path.name for path in folders.sandboxes.iterdir()]
    assert left == [_row(session, reply["job_id"])["sandbox_id"]]
    session.close({"provider": "byoc:folders", "job_ids": [reply["job_id"]]})
