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
from tests.test_compute_cancel_ended_job import _has_words, _rent, _row, _until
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
            stderr=subprocess.DEVNULL,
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
    monkeypatch.setattr(tempfile, "tempdir", os.path.dirname(STAGE_PREFIX))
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
    "command, limits, ended_as, exit_code, because",
    [
        ("exec sleep 60", {"own": 2}, states.TIMED_OUT, 124, None),
        ("exec sleep 60", {"sandbox": 8}, states.TIMED_OUT, 143, "sandbox_deadline"),
        ("exit 124", {"own": 60, "sandbox": 600}, states.FAILED, 124, None),
        ("exit 143", {"own": 60, "sandbox": 600}, states.FAILED, 143, None),
    ],
    ids=["its own limit", "the sandbox's", "exits with 124", "exits with 143"],
)
def test_how_a_job_ran_out_of_time_is_on_record_whoever_asks(
    folders, command, limits, ended_as, exit_code, because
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
        _until((sandbox / "work" / ".phase").exists, "the job to end")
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
    assert records == dict.fromkeys(records, (ended_as, exit_code, because))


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
        if isinstance(output, Exception):
            raise output
        return types.SimpleNamespace(stdout=iter([output]), wait=lambda: exit_code)


_LOST = ByocError("transient", "no answer"), 0


@pytest.mark.parametrize("look", [True, False], ids=["a stop looks", "it is collected"])
@pytest.mark.parametrize(
    "answers, says",
    [
        ([(b"J", 0)], {"job_timeout_fired": True, "deadline_fired": False}),
        ([(b"D", 0)], {"job_timeout_fired": False, "deadline_fired": True}),
        ([(b"", 0)], {"job_timeout_fired": False, "deadline_fired": False}),
        ([_LOST, (b"D", 0)], {"job_timeout_fired": False, "deadline_fired": True}),
        ([_LOST, _LOST], {"ok": False, "kind": "transient"}),
        # A `docker exec` that lost its daemon prints nothing and exits 255.
        ([(b"", 255), (b"", 255)], {"ok": False, "kind": "transient"}),
    ],
    ids=["its own", "the sandbox's", "neither", "lost once", "lost", "exit 255"],
)
def test_the_helper_tells_which_limit_was_reached_or_that_it_cannot(
    look, answers, says
):
    """Taken for "no limit was reached", an answer that was lost would call the
    command a failure for good. The job stays open instead, and is asked again."""
    where, prefix = os.path.split(STAGE_PREFIX)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=where) as stage:
        request = {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        reply = ByocResident(_Asked(*answers))._op_wait({**request, "probe_only": look})
    assert says.items() <= reply.items()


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
        return types.SimpleNamespace(stdout=[], wait=lambda: 0)


@pytest.mark.parametrize(
    "left, least, starts",
    [(40, 30, True), (20, 30, False), (-5, 30, False), (-5, 0, True), (None, 30, True)],
    ids=["enough", "too little", "none", "an older host", "no deadline"],
)
def test_a_job_that_the_sandbox_has_no_time_for_is_not_launched(left, least, starts):
    """The host has looked before, but to upload the inputs can take minutes. This
    is the last moment at which it is certain that nothing of the job has run."""
    sandbox, where, prefix = _Uploads(), *os.path.split(STAGE_PREFIX)
    with tempfile.TemporaryDirectory(prefix=prefix, dir=where) as stage:
        (Path(stage) / "in.tar.gz").write_bytes(b"")
        request = {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        request |= {"harvest_margin_s": 600, "min_run_s": least}
        if left is not None:
            request["sandbox_deadline_epoch"] = int(time.time()) + 600 + left
        helper = ByocResident(sandbox)
        if starts:
            assert helper._op_submit(request)["ok"] is True
        else:
            with pytest.raises(ByocError, match="not started"):
                helper._op_submit(request)
            # A `run.sh` without its end would keep an idle sandbox from ending.
            assert sandbox.done[-1] == "rm -f /work/run.sh"
    assert any("_openai4s_wrapper" in what for what in sandbox.done) is starts
    assert helper._starting is starts, "the host takes the refusal for a definite one"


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
