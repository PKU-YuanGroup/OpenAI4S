"""A sandbox that is gone must not keep the next job out.

The jobs of one provider share a sandbox: the first submit creates it, later
ones reuse it, and cancelling a job destroys it, because that is the only way to
stop what runs inside. The manager went on submitting to the destroyed one. Each
attempt was refused and left a record that said `unknown` and held a slot, and
only a `close()` ended it. With the shipped nvidia provider even that failed.

Who destroyed it makes no difference to the next job:

  * the agent, through the manager that remembers the sandbox;
  * a person on the page, through a manager of their own;
  * the provider, when its lifetime ran out. That shows only when the next job
    is refused, and the job may go elsewhere only if it has certainly not run.

The other half is what else was in the sandbox: a second job on record there ends
with it, and one that had finished is collected first. Its files are registered
before the sandbox is destroyed, which can take the provider minutes. An agent that
closes its handle leaves alone what others have rented that are still at work.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from pathlib import Path

import pytest

import openai4s_compute_provider
from openai4s.agent import loop as agent_loop
from openai4s.agent.delegation import DelegationRunner
from openai4s.compute import states
from openai4s.compute.manager import (
    ComputeError,
    ComputeManager,
    _stage_write,
    hold_collected_jobs,
)
from openai4s.config import Config
from openai4s.kernel.background import BackgroundExecutor
from openai4s.rl import ResourceAdmission, ResourceCapacity
from openai4s.store import get_store
from openai4s_compute_provider import STAGE_PREFIX, ByocError, ByocResident
from tests.test_compute_cancel_ended_job import (
    STAGE_11,
    _Cloud,
    _has_words,
    _refresh,
    _rent,
    _row,
    _stop_call,
    _until,
)
from tests.test_compute_refresh_ended_job import (
    _call_tool,
    _end_cell,
    _history,
    _nothing,
    _registered,
)
from tests.test_compute_task_centre import _cancel, _Client

# The provider is a stand-in, so what the routes answer here is not evidence for
# the captured response contract.
pytestmark = pytest.mark.stubbed_backend

_HELPER_MAIN = Path(openai4s_compute_provider.__file__).with_name("__main__.py")


class _Provider(_Cloud):
    """The helper of `_Cloud`, which refuses every operation on a sandbox that
    is not there, plus what these tests need to say about it."""

    def __init__(self):
        super().__init__()
        #: The kind of that refusal. The helper has another one for a sandbox that
        #: belongs to another installation. It is no use to a job either.
        self.gone = "not_found"
        #: Operations the provider turns down, by the kind it gives.
        self.refuse: dict[str, str] = {}
        #: What a create that was turned down leaves in its stage directory: the
        #: id of a sandbox that may be there all the same.
        self.left_behind = ""
        #: Operations whose helper dies before it can answer.
        self.silent: set[str] = set()
        #: Called once around an operation: what another request does meanwhile.
        self.before: dict[str, object] = {}
        self.after: dict[str, object] = {}
        self.requests: list[tuple[str, dict]] = []

    def _run(self, op, stage):
        self.before.pop(op, lambda: None)()
        self.requests.append((op, json.loads((stage / "req.json").read_text())))
        if op in self.refuse:
            self.ops.append(op)
            if self.left_behind:
                (stage / "sandbox_id").write_text(self.left_behind)
            return {"ok": False, "kind": self.refuse[op], "msg": "turned down"}
        if op in self.silent:
            self.ops.append(op)
            return None
        reply = super()._run(op, stage)
        if reply.get("kind") == "not_found":
            reply["kind"] = self.gone
        elif op == "submit" and reply["ok"]:
            (stage / "in.tar.gz").unlink()  # it is uploaded
        self.after.pop(op, lambda: None)()
        return reply

    def expire(self) -> None:
        """Every sandbox reached the end of its lifetime."""
        self.sandboxes = dict.fromkeys(self.sandboxes)

    @property
    def running(self) -> list[str]:
        return [name for name, there in self.sandboxes.items() if there is not None]


@pytest.fixture
def cloud(monkeypatch):
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    made = _Provider()
    monkeypatch.setattr("openai4s.compute.manager.subprocess.Popen", made)
    return made


@pytest.fixture
def agent(tmp_path, cloud):
    """The manager that one agent session keeps from its first job to its last."""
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


class _Web:
    """One session of the web application: what the agent and the page do in it."""

    def __init__(self, tmp_path):
        self.client = _Client(tmp_path)
        self.frame = self.client.session()
        self.state = self.client.runner._state(self.frame, "default")
        self.dispatcher = self.client.runner._ensure_runtime(self.state)

    def submit(self) -> dict:
        return self.dispatcher._m_compute_submit(
            {"provider": "byoc:nvidia", "command": "train.py", "intent": "train"}
        )

    def close(self) -> dict:
        return self.dispatcher._m_compute_close({"provider": "byoc:nvidia"})

    def press_cancel(self, job_id):
        return _cancel(self.client, self.frame, job_id)

    def listed(self) -> dict:
        return self.client.get(f"/frames/{self.frame}/compute/tasks")[1]


@pytest.fixture
def web(tmp_path, cloud):
    return _Web(tmp_path)


@pytest.fixture(params=[None, STAGE_11], ids=["default", "stage 11"])
def either_web(request, tmp_path, cloud, monkeypatch):
    """With Stage 11 off and on, which register collected files differently."""
    if request.param:
        monkeypatch.setenv(request.param, "1")
    return _Web(tmp_path)


def _page(agent) -> ComputeManager:
    """The manager that one request of the page builds for itself."""
    return ComputeManager(agent.cfg, workspace=agent._workspace)


def _submit(agent, **spec) -> dict:
    return agent.submit({"provider": "byoc:fake", "command": "train.py", **spec})


def _close(agent, *job_ids) -> dict:
    return agent.close({"provider": "byoc:fake", "job_ids": list(job_ids)})


def _rows(agent) -> list[dict]:
    """This session's records, oldest first."""
    store = get_store(agent.cfg.db_path)
    return store.compute_jobs_for_owner(agent._owner_key)[::-1]


def _events(agent, job_id) -> list[str]:
    store = get_store(agent.cfg.db_path)
    return [event["kind"] for event in store.compute_job_events(job_id)]


# --------------------------------------------------------------------------
# after a cancel
# --------------------------------------------------------------------------


def test_every_job_after_a_cancel_gets_a_sandbox_of_its_own(agent, cloud):
    """Cancel and submit again, as often as the agent likes."""
    for turn in range(1, 4):
        cloud.ops.clear()
        reply = _submit(agent)
        job_id = reply["job_id"]
        assert cloud.ops == ["create", "submit"], "tried in the destroyed one first"
        assert _row(agent, job_id)["sandbox_id"] == f"sbx-{turn}"
        assert "system_note" not in reply, "it destroyed the old one itself"
        assert agent.cancel({"job_id": job_id}) == {"status": "cancelled"}
        assert cloud.running == []
    assert [row["status"] for row in _rows(agent)] == [states.CANCELLED] * 3
    assert agent.status({})["live"] == 0


def test_a_cancel_from_the_page_does_not_keep_the_agent_out(agent, cloud):
    """The page has a manager of its own, so nothing it forgets helps the agent."""
    cancelled = _rent(agent)
    assert _page(agent).cancel({"job_id": cancelled}) == {"status": "cancelled"}
    cloud.ops.clear()

    reply = _submit(agent)

    assert cloud.ops == ["create", "submit"], "tried in the destroyed one first"
    assert reply["status"] == states.RUNNING
    assert reply["concurrency"]["live"] == 1
    # The agent did not do this, so it is told why nothing it installed is there.
    assert "runs in a new one" in reply["system_note"]
    assert [(row["status"], row["sandbox_id"]) for row in _rows(agent)] == [
        (states.CANCELLED, "sbx-1"),
        (states.RUNNING, "sbx-2"),
    ]
    # And the job after that reuses the new sandbox, as ever.
    cloud.ops.clear()
    assert "system_note" not in _submit(agent)
    assert cloud.ops == ["submit"]


def test_the_agent_goes_on_after_a_person_pressed_cancel(web):
    """The same through the route the page calls and the agent's own dispatcher."""
    first = web.submit()["job_id"]

    status, body = web.press_cancel(first)
    assert (status, body["outcome"]) == (200, "cancel_confirmed")

    second = web.submit()
    assert second.get("status") == states.RUNNING, second
    listed = web.listed()
    assert {task["job_id"]: task["status"] for task in listed["tasks"]} == {
        first: states.CANCELLED,
        second["job_id"]: states.RUNNING,
    }
    assert listed["total_live_count"] == 1


@pytest.mark.parametrize("who", ["the agent", "the page"])
def test_a_sandbox_that_may_still_be_there_is_kept(agent, cloud, who):
    """An unconfirmed cancel destroyed nothing that anybody can vouch for. To
    forget that sandbox would pay for a second one beside it."""
    job_id = _rent(agent)
    cloud.fail["terminate"] = "the provider did not answer"
    with pytest.raises(ComputeError) as refused:
        (agent if who == "the agent" else _page(agent)).cancel({"job_id": job_id})
    assert refused.value.indeterminate is True
    cloud.fail.clear()
    cloud.ops.clear()

    assert _row(agent, _rent(agent))["sandbox_id"] == "sbx-1"
    assert cloud.ops == ["submit"]


@pytest.mark.parametrize("who", ["the agent", "the page"])
def test_only_the_sandbox_that_was_destroyed_is_forgotten(agent, cloud, who):
    """The agent had moved on when a job in the old one was cancelled."""
    old = _rent(agent)
    cloud.expire()
    assert _row(agent, _rent(agent))["sandbox_id"] == "sbx-2"
    # A provider that is asked to stop what has already ended may well agree.
    cloud.sandboxes["sbx-1"] = {}
    manager = agent if who == "the agent" else _page(agent)
    assert manager.cancel({"job_id": old}) == {"status": "cancelled"}
    assert cloud.running == ["sbx-2"]
    cloud.ops.clear()

    assert _row(agent, _rent(agent))["sandbox_id"] == "sbx-2"
    assert cloud.ops == ["submit"]


def test_a_sandbox_is_known_by_its_provider_too(agent, cloud):
    """Providers name their sandboxes as they like, so two may use one name."""
    other = agent.cfg.skills_dir / "remote-compute-other"
    other.mkdir()
    (other / "provider.json").write_text('{"id": "other"}')
    (other / "provider.py").write_text("PROVIDER = object()\n")
    agent = ComputeManager(agent.cfg, workspace=agent._workspace)
    there = {"provider": "byoc:other"}
    here = _rent(agent)
    cloud.sandboxes.clear()  # the next one gets the same name
    elsewhere = _submit(agent, **there)["job_id"]
    assert _row(agent, elsewhere)["sandbox_id"] == "sbx-1"
    meanwhile = []
    cloud.before["terminate"] = lambda: meanwhile.append(_submit(agent, **there))

    assert agent.cancel({"job_id": here}) == {"status": "cancelled"}

    assert meanwhile[0]["status"] == states.RUNNING, "it has nothing to wait for"
    assert _row(agent, elsewhere)["status"] == states.RUNNING
    cloud.sandboxes["sbx-1"] = {}  # only the one here was destroyed
    cloud.ops.clear()
    assert _submit(agent, **there)["status"] == states.RUNNING
    assert cloud.ops == ["submit"]


def test_a_provider_may_use_a_name_again(agent, cloud):
    """A machine that is started once more, say, under the name it always had."""
    agent.cancel({"job_id": _rent(agent)})
    cloud.sandboxes.clear()
    cloud.ops.clear()

    replies = [_submit(agent), _submit(agent)]

    assert [reply["status"] for reply in replies] == [states.RUNNING] * 2
    assert cloud.ops == ["create", "submit", "submit"]
    assert _rows(agent)[-1]["sandbox_id"] == "sbx-1"


def test_a_name_used_again_is_no_claim_on_the_new_files(agent, cloud):
    """The sandbox of a job ended by itself, and after a restart the next one got its
    name. A cancel of the old job, while the new one goes in, must not collect what
    that has done."""
    older = _rent(agent)
    cloud.sandboxes.clear()
    restarted, page = _page(agent), _page(agent)

    def meanwhile():
        cloud.finish(0, answer_txt="42\n")
        page.cancel({"job_id": older})

    cloud.after["submit"] = meanwhile
    _submit(restarted)

    assert _row(agent, older)["status"] == states.CANCELLED
    assert not (agent._hpc_root / older).exists()


def test_a_job_cancelled_on_the_page_gives_its_slot_back(agent, cloud):
    """Under a limit the agent was refused for a job that was over, and the SDK
    waits for a slot without end."""
    agent.set_concurrency({"max_concurrent": 1})
    job_id = _rent(agent)
    with pytest.raises(ComputeError) as full:
        _submit(agent)
    assert full.value.error_kind == "session_concurrency_full"

    _page(agent).cancel({"job_id": job_id})

    assert agent.status({})["live"] == 0
    assert _submit(agent)["status"] == states.RUNNING


def test_a_job_cancelled_on_the_page_gives_its_reservation_back(agent, cloud):
    """Without a limit nobody counts the jobs, so nobody noticed."""
    ours = ResourceAdmission(ResourceCapacity(1, 0, 0), clock_ms=lambda: 100)
    agent = ComputeManager(
        agent.cfg, workspace=agent._workspace, resource_admission=ours
    )
    whole = {"resource_request": {"cpu_cores": 1}}
    first = _submit(agent, **whole)["job_id"]

    _page(agent).cancel({"job_id": first})

    assert _submit(agent, **whole)["status"] == states.RUNNING
    assert ours.get(first).state == "completed"


def test_the_agent_stops_a_job_that_the_page_had_cancelled(agent, cloud):
    """It is over, and on record as over. There is nothing left to ask for."""
    first = _rent(agent)
    _page(agent).cancel({"job_id": first})
    cloud.ops.clear()

    reply = agent.cancel({"job_id": first})

    assert reply["status"] == states.CANCELLED
    assert reply["conflict"]["actual"] == states.CANCELLED
    assert cloud.ops == []
    assert _events(agent, first).count("cancelled") == 1


@pytest.mark.parametrize("then", ["nothing", "another job"])
def test_a_cancel_of_a_collected_job_spares_the_sandbox(agent, cloud, then):
    """The page's refresh had put the job to rest, and the agent did not know.
    What its cancel destroys has all it installed, and maybe a job that runs."""
    first = _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    assert _page(agent).result({"job_id": first})["status"] == states.SUCCEEDED
    second = _rent(agent) if then == "another job" else None
    cloud.ops.clear()

    reply = agent.cancel({"job_id": first})

    assert reply["conflict"]["actual"] == states.SUCCEEDED
    assert cloud.ops == []
    if second:
        assert _row(agent, second)["status"] == states.RUNNING


def test_a_lifetime_without_end_is_no_deadline(agent, cloud):
    """`json` reads `Infinity`, and no integer is that long."""
    forever = {"provider_params": {"fake": {"timeout": float("inf")}}}
    assert _submit(agent, **forever)["status"] == states.RUNNING
    assert "sandbox_deadline_epoch" not in cloud.requests[-1][1]


def test_a_new_sandbox_has_a_lifetime_of_its_own(agent, cloud):
    """What the old one had left would stop the next job early, or at once."""
    hour = {"provider_params": {"fake": {"timeout": 3600}}}

    def deadline():
        return cloud.requests[-1][1].get("sandbox_deadline_epoch")

    job_id = _submit(agent, **hour)["job_id"]
    agent._sandbox_deadlines["fake"] -= 3000
    agent.cancel({"job_id": job_id})
    job_id = _submit(agent, **hour)["job_id"]
    assert deadline() > time.time() + 3500

    agent._sandbox_deadlines["fake"] -= 3000
    _page(agent).cancel({"job_id": job_id})
    _submit(agent, **hour)
    assert deadline() > time.time() + 3500

    cloud.expire()
    _submit(agent)
    assert deadline() is None, "nothing was declared for this one"

    # Nor what another one has that was created at the same time.
    cloud.sandboxes.clear()
    cloud.before["create"] = lambda: _submit(agent, **hour)
    _submit(agent)
    assert deadline() is None


# --------------------------------------------------------------------------
# a sandbox that ended by itself
# --------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["not_found", "ownership_mismatch"])
def test_a_job_whose_sandbox_had_expired_runs_in_a_new_one(agent, cloud, answer):
    """Both answers come before anything of the job has run, so it is not run
    twice: one record, one successful submit, under the caller's one key."""
    cloud.gone = answer
    first = _rent(agent)
    cloud.finish(0)
    assert agent.result({"job_id": first})["status"] == states.SUCCEEDED
    cloud.expire()
    cloud.ops.clear()

    reply = _submit(agent, idempotency_key="the one run")

    assert reply["status"] == states.RUNNING
    assert "runs in a new one" in reply["system_note"]
    assert cloud.ops == ["submit", "create", "submit"]
    assert [(row["status"], row["sandbox_id"]) for row in _rows(agent)] == [
        (states.SUCCEEDED, "sbx-1"),
        (states.RUNNING, "sbx-2"),
    ]
    history = _events(agent, reply["job_id"])
    assert history.count("sandbox_replaced") == history.count("submitted") == 1
    assert agent.status({})["live"] == 1
    with pytest.raises(ComputeError) as twice:
        _submit(agent, idempotency_key="the one run")
    assert twice.value.error_kind == "duplicate_request"


@pytest.mark.parametrize("how", ["cancelled on the page", "expired"])
@pytest.mark.parametrize("step", ["create", "submit"])
def test_the_agent_hears_of_the_new_sandbox_when_it_gets_one(agent, cloud, how, step):
    """The attempt before that failed, and spoke of something else. It may have
    made the sandbox, so the note does not say whose parameters it has."""
    first = _rent(agent)
    if how == "expired":
        cloud.expire()
    else:
        _page(agent).cancel({"job_id": first})
    if step == "create":
        cloud.refuse["create"] = "quota_exhausted"
    else:
        # In the new sandbox. The old one still refuses first, if it is asked.
        cloud.after["create"] = lambda: cloud.refuse.update(submit="transient")
    with pytest.raises(ComputeError):
        _submit(agent)
    cloud.refuse.clear()

    note = _submit(agent)["system_note"]
    assert "runs in a new one" in note
    assert "provider_params" not in note
    assert "system_note" not in _submit(agent), "it has been told"


@pytest.mark.parametrize("answer", ["none", "one that is not certain"])
def test_a_submit_that_may_have_landed_is_not_sent_again(agent, cloud, answer):
    """No answer is not a refusal: the job may be running in that sandbox. Nor
    are the right words, if the helper has left the id of a sandbox behind."""
    _rent(agent)
    if answer == "none":
        cloud.fail["submit"] = "the provider did not answer"
    else:
        cloud.refuse["submit"] = "not_found"
        cloud.left_behind = "sbx-1"
    cloud.ops.clear()

    with pytest.raises(ComputeError) as lost:
        _submit(agent)

    assert lost.value.indeterminate is True
    assert cloud.ops == ["submit"]
    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.UNKNOWN, "sbx-1")


@pytest.mark.parametrize("kind", ["invalid_request", "unauthorized"])
def test_a_job_refused_for_another_reason_stays_with_its_sandbox(agent, cloud, kind):
    """An upload that failed, say, in a sandbox that is still running. The job
    did not start, and the sandbox was there before it: nothing of it is left."""
    _rent(agent)
    cloud.refuse["submit"] = kind
    cloud.ops.clear()

    with pytest.raises(ComputeError) as refused:
        _submit(agent)

    assert refused.value.error_kind == kind
    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.FAILED, None)
    assert row["termination_reason"] == states.REASON_SUBMIT_REJECTED
    assert agent.status({})["live"] == 1
    cloud.refuse.clear()
    assert _submit(agent)["status"] == states.RUNNING
    assert cloud.ops == ["submit", "submit"]


def test_a_refused_job_leaves_the_files_of_the_one_before_it(agent, cloud):
    """It was never launched, so what lies in the sandbox is still the first
    job's, and a cancel has to ask for it."""
    first = _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    cloud.refuse["submit"] = "unauthorized"
    with pytest.raises(ComputeError):
        _submit(agent)

    assert agent.cancel({"job_id": first})["status"] == states.SUCCEEDED
    assert (agent._hpc_root / first / "answer.txt").read_text() == "42\n"


def test_a_new_sandbox_that_no_job_got_into_stays_on_record(agent, cloud):
    """It was made for this job and it bills. After a restart, no other record
    would lead to it."""
    cloud.refuse["submit"] = "invalid_request"
    with pytest.raises(ComputeError):
        _submit(agent)
    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.UNKNOWN, "sbx-1")

    assert _close(_page(agent))["sandbox_released"] is True
    assert cloud.running == []


@pytest.mark.parametrize("sandbox", ["to be made", "running"])
@pytest.mark.parametrize("wrong", ["no such file", "no room to pack it"])
def test_a_job_whose_inputs_cannot_be_packed_costs_nothing(
    agent, cloud, monkeypatch, sandbox, wrong
):
    """A typo rented a sandbox, or took the place of the job before it: a cancel
    of either then destroyed what that one had finished, without a look. Now it
    is found before the job is on record, so it can be sent again under its key."""
    first = _rent(agent) if sandbox == "running" else None
    cloud.finish(0, answer_txt="42\n")
    cloud.ops.clear()
    (agent._workspace / "data.csv").write_text("1\n")

    def full_disk(*_paths):
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        if wrong == "no room to pack it":
            patched.setattr("openai4s.compute.manager.shutil.copy2", full_disk)
        with pytest.raises((ComputeError, OSError)):
            _submit(
                agent,
                inputs=[{"src": "typo.csv" if "file" in wrong else "data.csv"}],
                idempotency_key="the one run",
            )

    assert cloud.ops == []
    assert [row["job_id"] for row in _rows(agent)] == ([first] if first else [])
    if first:
        assert agent.cancel({"job_id": first})["status"] == states.SUCCEEDED
    again = _submit(agent, inputs=[{"src": "data.csv"}], idempotency_key="the one run")
    assert again["status"] == states.RUNNING


def test_parameters_that_are_no_object_cost_nothing(agent, cloud):
    """The provider would break on them after the job was put on record, and it
    would not be known what had become of it."""
    with pytest.raises(ComputeError, match="must be an object") as refused:
        _submit(agent, provider_params={"fake": "a100"})
    assert refused.value.error_kind == "invalid_request"
    assert (cloud.ops, _rows(agent)) == ([], [])

    _submit(agent, provider_params={"fake": None})
    assert cloud.requests[0][1]["spec"] == {}


def test_a_job_that_goes_elsewhere_takes_its_inputs_along(agent, cloud):
    """They were there when it was submitted, and need not be there any more when
    the old sandbox has turned out to be gone."""
    _rent(agent)
    data = agent._workspace / "data.csv"
    data.write_text("1\n")
    cloud.expire()
    cloud.before["submit"] = data.unlink

    assert _submit(agent, inputs=[{"src": "data.csv"}])["status"] == states.RUNNING
    assert cloud.ops[-3:] == ["submit", "create", "submit"]


@pytest.mark.parametrize("sandbox", ["to be made", "running", "expired"])
@pytest.mark.parametrize("more", ["processes", "disk space"])
def test_a_job_that_was_never_sent_costs_nothing(
    agent, cloud, monkeypatch, sandbox, more
):
    """The machine had no more of what it takes to ask the provider for this job.
    Without a sandbox to name, no cancel or close could end its record."""
    if sandbox != "to be made":
        _rent(agent)
    before = agent.status({})["live"]
    write = _stage_write

    def short_of_it(*_args, **_kw):
        raise OSError(35, "Resource temporarily unavailable")

    def run_out():
        if more == "processes":
            monkeypatch.setattr(
                "openai4s.compute.manager.subprocess.Popen", short_of_it
            )
        else:
            monkeypatch.setattr(
                "openai4s.compute.manager._stage_write",
                lambda stage, name, data: (
                    short_of_it if name == "req.json" else write
                )(stage, name, data),
            )

    if sandbox == "expired":
        # It was sent once, to be told that the sandbox is gone.
        cloud.expire()
        cloud.before["submit"] = run_out
    else:
        run_out()
    with pytest.raises(ComputeError, match="temporarily unavailable"):
        _submit(agent)

    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.FAILED, None)
    assert row["termination_reason"] == states.REASON_SUBMIT_REJECTED
    assert agent.status({})["live"] == before


def test_the_limit_counts_a_job_that_overtook_this_one(agent, cloud, monkeypatch):
    """Another kernel of the session got through while this job was packed."""
    agent.set_concurrency({"max_concurrent": 1})
    pack = agent._stage_inputs

    def and_meanwhile(*args, **kw):
        monkeypatch.setattr(agent, "_stage_inputs", pack)
        pack(*args, **kw)
        _rent(agent)

    monkeypatch.setattr(agent, "_stage_inputs", and_meanwhile)
    with pytest.raises(ComputeError) as full:
        _submit(agent)

    assert full.value.error_kind == "session_concurrency_full"
    assert full.value.concurrency == {"live": 1, "limit": 1}
    assert len(_rows(agent)) == 1


def test_a_second_job_under_one_key_is_refused_at_once(agent, cloud, monkeypatch):
    """Before its inputs are packed, which can take minutes."""
    first = _submit(agent, idempotency_key="the one run")["job_id"]
    monkeypatch.setattr(agent, "_stage_inputs", lambda *_, **__: pytest.fail("packed"))

    with pytest.raises(ComputeError, match=first) as refused:
        _submit(agent, idempotency_key="the one run")

    assert refused.value.error_kind == "duplicate_request"


def test_files_left_on_this_machine_change_no_answer(
    agent, cloud, monkeypatch, tmp_path
):
    """The temporary directory of an operation cannot always be removed: a helper
    that was killed may still have written there. That says nothing about the job, or
    about the sandbox that a cancel destroyed."""
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    remove = os.rmdir

    def in_use(path, **kw):
        if STAGE_PREFIX in os.fspath(path):
            raise OSError(66, "Directory not empty")
        remove(path, **kw)

    monkeypatch.setattr(os, "rmdir", in_use)
    first = _submit(agent)
    assert first["status"] == states.RUNNING
    cloud.refuse["submit"] = "invalid_request"
    with pytest.raises(ComputeError, match="turned down"):
        _submit(agent)
    assert len(list(tmp_path.glob(f"{STAGE_PREFIX}*"))) == 2
    assert agent.cancel({"job_id": first["job_id"]}) == {"status": "cancelled"}


@pytest.mark.parametrize("sandbox", ["new", "running"])
def test_a_helper_that_died_does_not_answer_with_the_one_before(agent, cloud, sandbox):
    """Out of memory while it uploads, say. The create had left its own answer in
    the same directory, and the job was reported as running on the strength of it."""
    if sandbox == "running":
        _rent(agent)
    cloud.silent = {"submit"}

    with pytest.raises(ComputeError) as lost:
        _submit(agent)

    assert lost.value.indeterminate is True
    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.UNKNOWN, "sbx-1")


def test_a_job_left_in_a_sandbox_that_vanished_stays_open(agent, cloud):
    """The next job's refusal does not prove that this one is over. Another
    account or Docker context answers in the same words about a sandbox that
    goes on running, and billing, where the job was started."""
    old = _rent(agent)
    cloud.expire()
    _submit(agent)
    assert _row(agent, old)["status"] == states.RUNNING
    assert agent.status({})["live"] == 2


@pytest.mark.parametrize("how", ["cancelled", "expired"])
def test_a_job_that_certainly_did_not_start_holds_no_slot(agent, cloud, how):
    """There is no sandbox behind it, so nothing can be running or billing. The
    id the SDK sends to name the previous job is not a sandbox either."""
    first = _rent(agent)
    if how == "cancelled":
        agent.cancel({"job_id": first})
    else:
        cloud.finish(0)
        agent.result({"job_id": first})
        cloud.expire()
    cloud.refuse["create"] = "quota_exhausted"

    with pytest.raises(ComputeError) as refused:
        _submit(agent, reuse_job_id=first)

    assert refused.value.error_kind == "quota_exhausted"
    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.FAILED, None)
    assert row["termination_reason"] == states.REASON_SUBMIT_REJECTED
    assert agent.status({})["live"] == 0
    cloud.refuse.clear()
    assert _submit(agent)["status"] == states.RUNNING


def test_a_new_sandbox_that_ends_at_once_is_not_replaced_too(agent, cloud):
    """A container whose server exits as it starts. The next one would do the
    same, so the agent is told. The job did not start and holds no slot."""
    _rent(agent)
    cloud.expire()
    cloud.after["create"] = cloud.expire
    cloud.ops.clear()

    with pytest.raises(ComputeError) as refused:
        _submit(agent)

    assert refused.value.error_kind == "not_found"
    assert cloud.ops == ["submit", "create", "submit"]
    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.FAILED, "sbx-2")
    assert row["termination_reason"] == states.REASON_SUBMIT_REJECTED
    assert agent.status({})["live"] == 1, "the first job's record is as it was"
    cloud.ops.clear()
    assert "runs in a new one" in _submit(agent)["system_note"]
    assert cloud.ops == ["create", "submit"]


def test_a_sandbox_that_no_job_ran_in_is_not_missed(agent, cloud):
    cloud.after["create"] = cloud.expire
    with pytest.raises(ComputeError):
        _submit(agent)
    cloud.ops.clear()

    assert "system_note" not in _submit(agent)
    assert cloud.ops == ["create", "submit"]


def test_a_sandbox_that_a_failed_create_may_have_left_stays_on_record(agent, cloud):
    """The same words from a create mean something else: the new sandbox could
    not be shown to be ours, and may be there and billing."""
    _rent(agent)
    cloud.expire()
    cloud.refuse["create"] = "ownership_mismatch"
    cloud.left_behind = "sbx-stray"

    with pytest.raises(ComputeError):
        _submit(agent)

    row = _rows(agent)[-1]
    assert (row["status"], row["sandbox_id"]) == (states.UNKNOWN, "sbx-stray")


class _Failing:
    """A provider whose sandbox fails at one step of a submit."""

    def __init__(self, step, failure, *state):
        self.step, self.failure, self.asked = step, failure, 0
        if state:  # the hook is optional
            self.sandbox_state = lambda sandbox_id: self._state(*state)

    def _state(self, answer):
        self.asked += 1
        if isinstance(answer, Exception):
            raise answer
        return answer

    def read_owner(self, sandbox_id):
        return "this install"

    def exec(self, sandbox_id, argv, stdin=()):
        step = {"tar -x": "upload", "_openai4s_wrapper": "launch"}
        at = next((step[mark] for mark in step if mark in argv[-1]), "")
        if at == self.step and isinstance(self.failure, Exception):
            raise self.failure
        rc = self.failure if at == self.step else 0
        says = [b"openai4s-unpacked"] if at == "upload" and rc == 0 else []
        return types.SimpleNamespace(stdout=says, wait=lambda: rc)


def _submit_op(provider) -> ByocError:
    """The helper's refusal, from its own code."""
    helper = ByocResident(provider)
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        (Path(stage) / "in.tar.gz").write_bytes(b"")
        helper._started_on = stage
        request = {"sandbox_id": "s", "install_id": "this install", "stage": stage}
        with pytest.raises(ByocError) as refused:
            helper._op_submit(request)
    return refused.value


#: What the provider answers, if anything, when it is asked about a sandbox that
#: has not ended, as far as anybody knows.
NOT_ENDED = pytest.mark.parametrize(
    "answer",
    [["running"], [ByocError("transient", "no answer")], []],
    ids=["running", "cannot tell", "no such hook"],
)
GONE = ["not_found", "ownership_mismatch"]


@pytest.mark.parametrize("gone", GONE)
@NOT_ENDED
def test_an_upload_that_finds_nothing_does_not_say_that_the_sandbox_is_gone(
    gone, answer
):
    """Its owner was read a moment before, so the words are about something else:
    a program that is not installed, or a connection that was refused."""
    refusal = _submit_op(_Failing("upload", ByocError(gone, "no such task"), *answer))
    assert refusal.kind == "transient"
    assert f"{gone}: no such task" in refusal.msg


@pytest.mark.parametrize("failure", [1, ByocError("invalid_request", "conflict")])
@NOT_ENDED
def test_a_failed_upload_does_not_say_that_the_sandbox_has_ended(failure, answer):
    """Taken for ended while it runs, it would be paid for beside a new one."""
    assert _submit_op(_Failing("upload", failure, *answer)).kind == "invalid_request"


@pytest.mark.parametrize("failure", [1, 2])
def test_a_failed_upload_says_what_to_do_about_a_full_disk(failure):
    """What a job left stays in the sandbox until somebody has it. If that fills the disk,
    every later upload fails, and all that this said was what else could be wrong. To
    close the handle ends the jobs beside it too, so that is for what is left then."""
    said = _submit_op(_Failing("upload", failure)).msg
    assert 0 < said.find("no room") < said.find(".result()") < said.find("c.close()")


@pytest.mark.parametrize("failure", [1, "invalid_request", *GONE])
@pytest.mark.parametrize(
    "state",
    ["ended", "stopped", ByocError("not_found", "no such sandbox")],
    ids=["ended", "stopped", "not known"],
)
def test_a_failed_upload_says_when_the_sandbox_had_ended(failure, state):
    """Or was stopped, or is not known to the provider. It is no use to this job."""
    if failure != 1:
        failure = ByocError(failure, "no such task")
    assert _submit_op(_Failing("upload", failure, state)).kind == "not_found"


@pytest.mark.parametrize(
    "failure, words",
    [
        (ByocError("not_found", "it was terminated"), "not_found: it was terminated"),
        (ByocError("unauthorized", "token expired"), "unauthorized: token expired"),
        (1, "exit code 1"),
        (255, "exit code 255"),
    ],
)
def test_a_failed_launch_never_says_that_nothing_started(failure, words):
    """Once it was sent, the job may be running, or have run until the sandbox
    ended. The manager takes any definite kind for a job that did not start, and
    on `not_found` it would send it once more. An exit code proves no more: a
    `docker exec` that lost its daemon exits 255, and the job goes on."""
    provider = _Failing("launch", failure, "ended")
    refusal = _submit_op(provider)
    assert refusal.kind == "transient"
    assert words in refusal.msg
    assert provider.asked == 0


#: A provider that cannot be reached at some steps. Their names are put in for `AT`.
_OUT_OF_REACH = """\
import re, types
from openai4s_compute_provider import ByocError


class PROVIDER:
    secret_env_prefixes = ()
    token_scrub_regex = re.compile("(?!)")

    def __init__(self, *, repl=False):
        pass

    def _reach(self, step, may_have_started=True):
        if step in "AT".split():
            error = ByocError("transient", "no answer")
            error.may_have_started = may_have_started
            raise error

    def apply_auth(self, creds):
        pass

    def import_and_patch(self):
        self._reach("connect")

    def create_sandbox(self, spec, install_id, tags=None):
        self._reach("lookup", may_have_started=False)
        self._reach("create")
        if "AT" == "bug":
            raise KeyError("id")  # of the sandbox that it has just created
        return "sbx"

    def terminate(self, sandbox_id):
        self._reach("terminate")

    def read_owner(self, sandbox_id):
        self._reach("owner")
        return "this install"

    def exec(self, sandbox_id, argv, stdin=()):
        self._reach("launch" if "_openai4s_wrapper" in argv[-1] else "upload")
        return types.SimpleNamespace(stdout=[b"openai4s-unpacked"], wait=lambda: 0)
"""


@pytest.mark.parametrize(
    "op, step, says",
    [
        ("create", "connect", {"indeterminate": False}),
        ("create", "lookup", {"indeterminate": False}),
        ("create", "create", {}),
        ("create", "bug", {}),
        ("create", "owner", {"indeterminate": False}),
        ("create", "owner terminate", {}),
        ("submit", "connect", {"indeterminate": False}),
        ("submit", "owner", {"indeterminate": False}),
        ("submit", "upload", {"indeterminate": False}),
        ("submit", "launch", {}),
        ("wait", "connect", {}),
    ],
)
def test_the_helper_says_when_it_had_started_nothing(tmp_path, op, step, says):
    """`transient` alone may be a sandbox or a job that is there all the same. A
    provider can know better, and so does the helper once it has destroyed a new
    sandbox whose owner it could not read. Of the other operations nobody asks."""
    provider = tmp_path / "provider.py"
    provider.write_text(_OUT_OF_REACH.replace("AT", step))
    with tempfile.TemporaryDirectory(prefix=STAGE_PREFIX) as stage:
        (Path(stage) / "in.tar.gz").write_bytes(b"")
        request = {"stage": stage, "install_id": "this install", "sandbox_id": "sbx"}
        (Path(stage) / "req.json").write_text(json.dumps({**request, "spec": {}}))
        subprocess.run(
            [sys.executable, "-IB", _HELPER_MAIN, "oneshot", provider, op, stage, "0"],
            input=b'{"op": "auth"}\n',
            capture_output=True,
            timeout=60,
            check=True,
        )
        reply = json.loads((Path(stage) / "reply.json").read_text())
    kind = {"ok": False, "kind": "transient"}
    assert {k: v for k, v in reply.items() if k != "msg"} == {**kind, **says}


# --------------------------------------------------------------------------
# a cancel and a submit at the same time
# --------------------------------------------------------------------------


def test_a_sandbox_destroyed_before_the_new_job_got_in(agent, cloud):
    first = _rent(agent)
    page = _page(agent)
    cloud.before["submit"] = lambda: page.cancel({"job_id": first})

    reply = _submit(agent)

    assert reply["status"] == states.RUNNING
    assert _row(agent, reply["job_id"])["sandbox_id"] == "sbx-2"
    assert agent.status({})["live"] == 1


def test_a_sandbox_destroyed_right_after_the_new_job_got_in(agent, cloud):
    """The cancel ends the jobs it finds on record, and this one was not there
    yet: its sandbox is recorded only when the submit returns. It is over, and
    must not be sent again, because it did run."""
    first = _rent(agent)
    page = _page(agent)
    cloud.after["submit"] = lambda: page.cancel({"job_id": first})

    reply = _submit(agent)

    assert reply["status"] == states.CANCELLED
    assert cloud.ops.count("create") == 1
    row = _row(agent, reply["job_id"])
    assert row["status"] == states.CANCELLED
    assert row["termination_reason"] == states.REASON_SANDBOX_DESTROYED
    assert agent.status({})["live"] == 0
    assert _submit(agent)["status"] == states.RUNNING


class _Meanwhile(threading.Thread):
    """Another request. As a daemon, one that is never let on fails its test and
    does not hang it."""

    def __init__(self, request):
        super().__init__(daemon=True)
        self._request = request
        self._answer = self._error = None
        self.start()

    def run(self):
        try:
            self._answer = self._request()
        except BaseException as error:  # noqa: BLE001 - `answer` raises it
            self._error = error

    def answer(self):
        self.join(20)
        assert not self.is_alive(), "it never got through"
        if self._error is not None:
            raise self._error
        return self._answer


@pytest.fixture
def late(agent, monkeypatch):
    """A submit on another thread. `late()` starts it and says whether it got
    through; if not, it has begun to wait. `late.reply()` is its answer, and
    whoever sets `late.stopped` stops the turn."""
    waits, stopped, looked = threading.Event(), threading.Event(), []

    def turn_stopped():
        """Asked before each look at the sandbox: twice by a job that waits."""
        here = threading.current_thread()
        if here in looked:
            waits.set()
        elif isinstance(here, _Meanwhile):
            looked.append(here)
        return stopped.is_set()

    monkeypatch.setattr(agent, "_turn_stopped", turn_stopped)

    def submit():
        submit.reply = (sent := _Meanwhile(lambda: _submit(agent))).answer
        _until(lambda: waits.is_set() or not sent.is_alive(), "the late job")
        return not sent.is_alive()

    submit.waits, submit.stopped = waits, stopped
    return submit


@pytest.mark.parametrize("stop", ["cancel", "close"])
@pytest.mark.parametrize("comes", ["after the look", "after the files"])
def test_a_job_waits_for_a_stop_of_its_sandbox(agent, cloud, late, stop, comes):
    """A short one was over before the stop went on to collect the first job, and
    what it then collected under the first job's name was the second one's. Nor
    would it have lived for long there."""
    first = _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    page = _page(agent)

    def comes_in():
        if late():
            cloud.finish(0, answer_txt="the second job's\n")

    if comes == "after the look":
        cloud.after["wait"] = comes_in
    else:
        cloud.before["terminate"] = comes_in
    if stop == "cancel":
        page.cancel({"job_id": first})
    else:
        _close(page, first)

    assert (agent._hpc_root / first / "answer.txt").read_text() == "42\n"
    reply = late.reply()
    assert reply["status"] == states.RUNNING
    assert "runs in a new one" in reply["system_note"]
    assert _row(agent, reply["job_id"])["sandbox_id"] == "sbx-2"
    assert cloud.ops.count("submit") == 2, "tried in the old one first"
    assert cloud.running == ["sbx-2"]


def test_a_job_waits_for_a_stop_that_began_while_it_was_packed(
    agent, cloud, late, monkeypatch
):
    """Inputs can take minutes to pack. What the job found before does not count."""
    first = _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    page = _page(agent)
    looked = threading.Event()
    pack = agent._stage_inputs

    def and_meanwhile(*args, **kw):
        pack(*args, **kw)
        assert looked.wait(20)

    def let_it_in():
        looked.set()
        _until(
            lambda: late.waits.is_set() or cloud.ops[-1] == "submit", "the second job"
        )
        if cloud.ops[-1] == "submit":
            cloud.finish(0, answer_txt="the second job's\n")

    monkeypatch.setattr(agent, "_stage_inputs", and_meanwhile)
    cloud.after["wait"] = let_it_in
    sent = _Meanwhile(lambda: _submit(agent))
    page.cancel({"job_id": first})
    second = sent.answer()["job_id"]

    assert _row(agent, first)["status"] == states.SUCCEEDED
    assert (agent._hpc_root / first / "answer.txt").read_text() == "42\n"
    assert _row(agent, second)["sandbox_id"] == "sbx-2"


def test_a_job_that_waited_for_a_stop_in_vain_takes_the_old_sandbox(agent, cloud, late):
    """It may still be there, and a second one beside it would be paid for too."""
    first = _rent(agent)
    cloud.before["terminate"] = late
    cloud.fail["terminate"] = "the provider did not answer"
    with pytest.raises(ComputeError):
        _page(agent).cancel({"job_id": first})

    reply = late.reply()

    assert "system_note" not in reply
    assert _row(agent, reply["job_id"])["sandbox_id"] == "sbx-1"
    assert cloud.ops.count("create") == 1
    assert cloud.running == ["sbx-1"]


def test_a_job_waits_for_each_stop_of_its_sandbox(agent, cloud, late):
    """Somebody pressed Cancel twice. The second attempt got no answer and is over;
    the first is still at it."""
    first = _rent(agent)

    def second_attempt():
        cloud.fail["terminate"] = "the provider did not answer"
        with pytest.raises(ComputeError):
            _page(agent).cancel({"job_id": first})
        cloud.fail.clear()
        assert late() is False

    cloud.before["terminate"] = second_attempt
    _page(agent).cancel({"job_id": first})

    assert _row(agent, late.reply()["job_id"])["sandbox_id"] == "sbx-2"
    assert cloud.ops.count("submit") == 2, "tried in the old one first"


def test_a_job_that_waited_for_the_agents_own_cancel_is_told_nothing(
    agent, cloud, late
):
    """One Cell cancels and another one submits. The agent knows what it did."""
    first = _rent(agent)
    cloud.before["terminate"] = late

    agent.cancel({"job_id": first})

    reply = late.reply()
    assert _row(agent, reply["job_id"])["sandbox_id"] == "sbx-2"
    assert "system_note" not in reply


@pytest.mark.parametrize("why", ["it takes too long", "Ctrl-C"])
def test_a_job_that_waits_no_longer_was_never_there(agent, cloud, monkeypatch, why):
    """It had been put on record first. A refusal used up its key, and Ctrl-C left
    a record that nothing could end."""
    first = _rent(agent)
    looks = []

    def interrupted():
        looks.append("one more")
        if why == "Ctrl-C" and len(looks) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(agent, "_turn_stopped", interrupted)
    if why == "it takes too long":
        monkeypatch.setattr(agent, "_CANCEL_TIMEOUT_S", 0.05)

    def comes_in():
        late = _Meanwhile(lambda: _submit(agent, idempotency_key="the one run"))
        if why == "Ctrl-C":
            with pytest.raises(KeyboardInterrupt):
                late.answer()
        else:
            with pytest.raises(ComputeError, match="nothing was submitted") as refused:
                late.answer()
            assert refused.value.indeterminate is False

    cloud.before["terminate"] = comes_in
    _page(agent).cancel({"job_id": first})

    assert [row["job_id"] for row in _rows(agent)] == [first]
    assert cloud.running == []
    assert agent.status({})["live"] == 0
    again = _submit(agent, idempotency_key="the one run")
    assert again["status"] == states.RUNNING


@pytest.mark.parametrize("when", ["while it is packed", "while it waits"])
def test_a_stop_counts_until_the_job_is_sent(agent, cloud, late, monkeypatch, when):
    """Only a job that had looked in vain asked about it. Its inputs can take
    minutes to pack, and a Stop then, or just before the wait was over, let it go
    on to rent a sandbox."""
    first = _rent(agent)
    if when == "while it is packed":
        pack = agent._stage_inputs

        def and_somebody_stops_it(*args, **kw):
            pack(*args, **kw)
            late.stopped.set()

        monkeypatch.setattr(agent, "_stage_inputs", and_somebody_stops_it)
        late()
    else:
        cloud.before["terminate"] = lambda: (late(), late.stopped.set())
        _page(agent).cancel({"job_id": first})

    with pytest.raises(ComputeError, match="nothing was submitted") as refused:
        late.reply()

    assert refused.value.indeterminate is False
    assert cloud.ops.count("create") == cloud.ops.count("submit") == 1
    assert [row["job_id"] for row in _rows(agent)] == [first]


class _OneCall:
    """The worker of a background Cell whose code is a single Host call."""

    def __init__(self, call):
        self._call, self.answer = call, None

    def execute(self, code, origin="agent", on_chunk=None):
        self.answer = self._call()
        return {"stdout": "", "error": None}

    def interrupt(self):
        """The Host is busy with the call, so nothing hears this."""

    kill_worker = shutdown = interrupt


def test_a_person_who_stops_the_turn_stops_a_job_that_waits(web, cloud):
    """The same through the route the page calls and the agent's own dispatcher. A
    message that waits for the turn to end is no reason to give up, and a Cell in
    the background that nobody stopped is none to go on."""
    first = web.submit()["job_id"]
    dispatcher, told = web.dispatcher, []
    wired = dispatcher.background_wait_interrupt
    dispatcher._bg_executor = BackgroundExecutor(lambda: _OneCall(dict), dispatcher)
    dispatcher._bg_executor.launch("pass")

    def comes_in():
        dispatcher.background_wait_interrupt = lambda: "user_message"
        late = _Meanwhile(web.submit)
        late.join(0.5)
        assert late.is_alive(), "it did not wait"
        dispatcher.background_wait_interrupt = wired
        web.state.cancel.set()  # what Stop does
        told.append(late.answer())

    cloud.before["terminate"] = comes_in
    assert web.press_cancel(first)[1]["outcome"] == "cancel_confirmed"

    assert "nothing was submitted" in told[0]["error"]
    assert told[0]["indeterminate"] is False
    assert cloud.running == []
    assert [task["job_id"] for task in web.listed()["tasks"]] == [first]


@pytest.mark.parametrize("stopped", ["another turn", "the Cell", "the session"])
def test_a_job_of_a_background_cell_heeds_the_stop_of_that_cell(web, cloud, stopped):
    """Such a Cell outlives its turn. The Stop of a turn stays set until the next
    one begins, and a job that had to wait was turned away for it. The Cell's own
    Stop was not heard, and the job was sent once the wait was over."""
    first = web.submit()["job_id"]
    worker, launched = _OneCall(web.submit), []
    cells = BackgroundExecutor(lambda: worker, web.dispatcher)
    web.dispatcher._bg_executor = cells

    def comes_in():
        if stopped == "another turn":
            web.state.cancel.set()
        launched.append(cells.launch("submit a job")["exec_id"])
        assert cells.wait(*launched, 0.5)["status"] == "running", "it did not wait"
        if stopped == "the Cell":
            cells.stop(*launched)
        elif stopped == "the session":
            cells.shutdown()

    cloud.before["terminate"] = comes_in
    assert web.press_cancel(first)[1]["outcome"] == "cancel_confirmed"
    assert cells.wait(*launched, 20)["done"] is True

    sent = stopped == "another turn"
    assert ("nothing was submitted" in worker.answer.get("error", "")) is not sent
    assert cloud.running == (["sbx-2"] if sent else [])
    assert len(web.listed()["tasks"]) == (2 if sent else 1)


@pytest.mark.parametrize("sandbox", ["running", "new"])
def test_two_jobs_at_once_go_in_one_after_the_other(agent, cloud, late, sandbox):
    """Two kernels of a session submit. If both came to find that the sandbox is
    gone, each would rent another one."""
    if sandbox == "running":
        _rent(agent)
    got_through = []
    cloud.before["submit"] = lambda: got_through.append(late())

    first = _submit(agent)["job_id"]
    second = late.reply()["job_id"]

    assert got_through == [False]
    assert cloud.running == ["sbx-1"]
    cloud.finish(3, answer_txt="the second job's\n")
    _page(agent).cancel({"job_id": first})
    ends = {job_id: _row(agent, job_id)["exit_code"] for job_id in (first, second)}
    assert ends == {first: None, second: 3}
    assert not (agent._hpc_root / first).exists()


def test_a_submit_ends_only_its_own_job(agent, cloud):
    """The page has destroyed the sandbox and is about to say so of the job that
    was cancelled. Said here, the page would report that somebody else did it."""
    first = _rent(agent)
    page = _page(agent)
    cloud.after["submit"] = lambda: page._terminate_sandbox("fake", "sbx-1")

    second = _submit(agent)["job_id"]
    reply = page.cancel({"job_id": first})

    assert reply["status"] == states.CANCELLED
    assert "conflict" not in reply
    ends = {row["job_id"]: row["termination_reason"] for row in _rows(agent)}
    assert ends == {
        first: states.REASON_USER_CANCELLED,
        second: states.REASON_SANDBOX_DESTROYED,
    }


def test_a_submit_nobody_answered_ends_with_its_sandbox(agent, cloud):
    """It may have landed, but in a sandbox that is confirmed gone by now."""
    first = _rent(agent)
    page = _page(agent)
    cloud.before["submit"] = lambda: page.cancel({"job_id": first})
    cloud.refuse["submit"] = "transient"

    with pytest.raises(ComputeError) as lost:
        _submit(agent)

    assert lost.value.indeterminate is True
    row = _rows(agent)[-1]
    assert row["status"] == states.CANCELLED
    assert row["termination_reason"] == states.REASON_SANDBOX_DESTROYED
    assert agent.status({})["live"] == 0


@pytest.mark.parametrize("step", ["_persist_receipt", "_bind_and_start_resource"])
def test_a_job_that_could_not_be_recorded_ends_with_its_sandbox(
    agent, cloud, monkeypatch, step
):
    """It is running, as far as anybody knows, so it is kept as `unknown`. But
    by then its sandbox had been destroyed, and it held a slot for nothing."""
    first = _rent(agent)
    page = _page(agent)
    cloud.after["submit"] = lambda: page.cancel({"job_id": first})
    monkeypatch.setattr(agent, "_resource_enabled", lambda _request: True)
    monkeypatch.setattr(agent, "_admit_resource", lambda _job_id, _request: None)
    monkeypatch.setattr(agent, step, lambda *_args, **_fields: False)

    reply = _submit(agent)

    assert reply["status"] == states.CANCELLED
    assert reply["concurrency"]["live"] == 0
    assert "destroyed at the same time" in reply["system_note"]
    row = _row(agent, reply["job_id"])
    assert row["status"] == states.CANCELLED
    assert row["termination_reason"] == states.REASON_SANDBOX_DESTROYED
    assert row["reason"].startswith("submit succeeded but")


def test_a_job_on_its_way_in_does_not_lend_its_files_to_the_last_one(agent, cloud):
    """Its record does not say yet where it runs. What it leaves in there must not
    be taken for the first job's."""
    first = _rent(agent)
    page = _page(agent)

    def finish_then_stop():
        cloud.finish(0, answer_txt="the second job's\n")
        page.cancel({"job_id": first})

    cloud.after["submit"] = finish_then_stop
    _submit(agent)

    row = _row(agent, first)
    assert (row["status"], row["exit_code"]) == (states.CANCELLED, None)
    assert not (agent._hpc_root / first).exists()


# --------------------------------------------------------------------------
# what else was in the sandbox
# --------------------------------------------------------------------------


@pytest.mark.parametrize("who", ["the agent", "the page"])
@pytest.mark.parametrize("named", ["older", "newer"])
def test_a_cancel_ends_every_job_in_its_sandbox(agent, cloud, who, named):
    """The other one said running for good, over a sandbox that was not there."""
    jobs = {"older": _rent(agent), "newer": _rent(agent)}
    cancelled = jobs.pop(named)
    [other] = jobs.values()

    reply = (agent if who == "the agent" else _page(agent)).cancel(
        {"job_id": cancelled}
    )

    assert reply == {"status": "cancelled", "released": [other]}
    assert _row(agent, cancelled)["termination_reason"] == states.REASON_USER_CANCELLED
    row = _row(agent, other)
    assert row["status"] == states.CANCELLED
    # Nobody cancelled this one, and nobody closed the handle.
    assert row["termination_reason"] == states.REASON_SANDBOX_DESTROYED
    assert _has_words(row["termination_reason"])
    assert row["terminal_at"]
    assert not row["reason"]
    assert _events(agent, other)[-1] == "cancelled"
    assert agent.status({})["live"] == 0


def test_a_cancel_ends_a_job_that_came_after_its_manager(agent, cloud):
    """The page reads the record when it is asked, and the agent goes on."""
    first = _rent(agent)
    page = _page(agent)
    second = _rent(agent)

    assert page.cancel({"job_id": first})["released"] == [second]
    assert _row(agent, second)["status"] == states.CANCELLED


def test_a_cancel_ends_a_job_that_its_manager_saw_being_submitted(agent, cloud):
    """Its record named no sandbox yet when the page's manager was built."""
    first = _rent(agent)
    pages = []
    cloud.before["submit"] = lambda: pages.append(_page(agent))
    second = _rent(agent)
    assert pages[0]._jobs[second]["status"] == states.STAGING

    pages[0].cancel({"job_id": first})

    assert _row(agent, second)["termination_reason"] == states.REASON_SANDBOX_DESTROYED


def test_a_finished_job_is_collected_before_the_cancel_of_another(agent, cloud):
    older, newer = _rent(agent), _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    cloud.ops.clear()

    reply = agent.cancel({"job_id": older})

    assert reply["status"] == states.CANCELLED
    assert [(job["job_id"], job["status"]) for job in reply["already_terminal"]] == [
        (newer, states.SUCCEEDED)
    ]
    # The older one is asked about again: the files of the newer one took their time.
    looks = ["wait:look", "wait:look", "wait", "wait:look"]
    assert cloud.ops == [*looks, "terminate"]
    row = _row(agent, newer)
    assert (row["status"], row["exit_code"]) == (states.SUCCEEDED, 0)
    assert (agent._hpc_root / newer / "answer.txt").read_text() == "42\n"
    # What was collected is the newer job's, and nobody else's.
    assert _row(agent, older)["exit_code"] is None
    assert not (agent._hpc_root / older).exists()


@pytest.mark.parametrize("elsewhere", ["under way", "without an answer"])
def test_a_submit_elsewhere_does_not_hide_what_had_finished(agent, cloud, elsewhere):
    """A sub-agent has a manager of its own, and so a sandbox of its own. Its job
    names none until it is in there, and never does if the create failed."""
    older, newer = _rent(agent), _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    sub_agent = _page(agent)
    if elsewhere == "under way":
        cloud.before["create"] = lambda: agent.cancel({"job_id": older})
        _rent(sub_agent)
    else:
        cloud.fail["create"] = "timed out"
        with pytest.raises(ComputeError):
            _rent(sub_agent)
        agent.cancel({"job_id": older})

    assert _row(agent, older)["status"] == states.CANCELLED
    row = _row(agent, newer)
    assert (row["status"], row["exit_code"]) == (states.SUCCEEDED, 0)
    assert (agent._hpc_root / newer / "answer.txt").read_text() == "42\n"


@pytest.mark.parametrize("stop", ["cancel", "close"])
@pytest.mark.parametrize("named", ["it", "the other"])
def test_a_job_that_was_seen_over_is_never_called_cancelled(agent, cloud, stop, named):
    """The first stop saw that it had finished and could not get its files. The
    second gets no answer, and then destroys the sandbox with the files in it."""
    other, over = _rent(agent), _rent(agent)
    job_id = over if named == "it" else other

    def stop_it():
        page = _page(agent)
        if stop == "cancel":
            return page.cancel({"job_id": job_id})
        return _close(page, job_id)

    cloud.finish(0, answer_txt="42\n")
    cloud.fail["wait"] = "stream reset"
    if stop == "cancel":
        with pytest.raises(ComputeError):
            stop_it()
    else:
        assert stop_it()["sandbox_released"] is False
    assert _row(agent, over)["status"] == states.RUNNING

    cloud.fail = {"wait:look": "the provider did not answer"}
    reply = stop_it()

    assert cloud.running == []
    assert _row(agent, other)["status"] == states.CANCELLED
    row = _row(agent, over)
    assert row["status"] == states.FAILED
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert "stream reset" in row["reason"]
    assert _has_words(row["reason"])
    if (stop, named) == ("cancel", "it"):
        assert reply["conflict"]["actual"] == states.FAILED
    else:
        [told] = reply["already_terminal"]
        assert (told["job_id"], told["status"]) == (over, states.FAILED)
    assert over not in reply.get("released", [])


@pytest.mark.parametrize("stop", ["cancel", "close", "close by name"])
@pytest.mark.parametrize("noted", ["by a cancel", "by a close", "by a poll"])
def test_only_what_is_still_so_stays_on_the_record(agent, cloud, stop, noted):
    """Why nobody knew what had become of a submit is worth keeping. Whatever
    else was noted on a job explains why it still counts as running, and it does
    not any more: its sandbox is gone."""
    first, second = _rent(agent), _rent(agent)
    cloud.fail["submit"] = "the stream broke"
    with pytest.raises(ComputeError):
        _submit(agent)
    lost = _rows(agent)[-1]["job_id"]
    cloud.fail = {"terminate": "the provider did not answer"}
    if noted == "by a cancel":
        with pytest.raises(ComputeError):
            agent.cancel({"job_id": second})
    elif noted == "by a close":
        assert _close(agent, second)["sandbox_released"] is False
    else:
        get_store(agent.cfg.db_path).update_compute_job(
            second, status=states.RUNNING, reason="it says running until then"
        )
    assert _row(agent, second)["reason"]
    cloud.fail.clear()

    if stop == "cancel":
        agent.cancel({"job_id": first})
    else:
        _close(agent, *([second, lost] if stop == "close by name" else []))

    assert {row["status"] for row in _rows(agent)} == {states.CANCELLED}
    assert _row(agent, lost)["reason"] == "the stream broke"
    assert not _row(agent, second)["reason"]


@pytest.mark.parametrize("stop", ["cancel", "close"])
@pytest.mark.parametrize("noted", ["by a cancel", "by a poll"])
def test_a_later_note_gives_way_to_why_the_submit_was_lost(agent, cloud, stop, noted):
    """The note had taken its place on the record. It said why the job still counted
    as running, and that is over."""
    first = _rent(agent)
    cloud.fail["submit"] = "the stream broke"
    with pytest.raises(ComputeError):
        _submit(agent)
    lost = _rows(agent)[-1]["job_id"]
    if noted == "by a cancel":
        cloud.fail = {"terminate": "the provider did not answer"}
        with pytest.raises(ComputeError):
            agent.cancel({"job_id": lost})
        assert "may still be running" in _row(agent, lost)["reason"]
    else:
        get_store(agent.cfg.db_path).update_compute_job(
            lost, status=states.UNKNOWN, reason="it says running until then"
        )
    cloud.fail.clear()

    agent.cancel({"job_id": first}) if stop == "cancel" else _close(agent, lost)

    row = _row(agent, lost)
    assert (row["status"], row["reason"]) == (states.CANCELLED, "the stream broke")


def test_the_agent_hears_why_its_jobs_were_cancelled(agent, cloud):
    """Nobody asked for the second one to stop, and it can simply run again."""
    older, newer = _rent(agent), _rent(agent)
    _page(agent).cancel({"job_id": older})

    for job_id, why in (
        (older, states.REASON_USER_CANCELLED),
        (newer, states.REASON_SANDBOX_DESTROYED),
    ):
        told = agent.result({"job_id": job_id})
        assert (told["status"], told["termination_reason"]) == (states.CANCELLED, why)


def test_the_files_of_another_job_keep_the_sandbox_once(agent, cloud):
    """The same rule as for the job itself: one lost connection must not cost
    them, and a second request gives them up."""
    older, newer = _rent(agent), _rent(agent)
    cloud.finish(0, answer_txt="42\n")
    cloud.fail["wait"] = "stream reset"

    with pytest.raises(ComputeError) as refused:
        agent.cancel({"job_id": older})
    assert refused.value.indeterminate is True
    assert newer in str(refused.value)
    assert cloud.running == ["sbx-1"]
    assert [row["status"] for row in _rows(agent)] == [states.RUNNING] * 2

    assert agent.cancel({"job_id": older})["status"] == states.CANCELLED
    row = _row(agent, newer)
    assert row["status"] == states.FAILED
    assert row["termination_reason"] == states.REASON_OUTPUTS_UNVERIFIED
    assert cloud.running == []


@pytest.mark.parametrize("confirmed", [True, False])
def test_the_page_lists_the_files_of_the_other_job(tmp_path, monkeypatch, confirmed):
    """They were collected on the way to a cancel of another job, whether that
    one was then confirmed or not."""
    client = _Client(tmp_path)
    cloud = _Provider()
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    monkeypatch.setattr("openai4s.compute.manager.subprocess.Popen", cloud)
    frame = client.session()
    owner = ComputeManager(
        client.cfg, store=client.store, workspace=Path(client.owner_key(frame))
    )
    older, newer = (
        owner.submit({"provider": "byoc:nvidia", "command": "train.py"})["job_id"]
        for _ in range(2)
    )
    cloud.finish(0, answer_txt="42\n")
    if not confirmed:
        cloud.fail["terminate"] = "the provider did not answer"

    status, body = _cancel(client, frame, older)

    assert (status, body["outcome"]) == (
        (200, "cancel_confirmed") if confirmed else (202, "cancel_indeterminate")
    )
    assert client.store.get_compute_job(newer)["status"] == states.SUCCEEDED
    saved = client.store.artifact_by_filename(
        f"hpc/{newer}/answer.txt", frame, strict=True
    )
    assert saved is not None
    assert len(client.store.list_versions(saved["artifact_id"])) == 1


@pytest.mark.parametrize("why", ["no answer", "the files of another job"])
def test_a_sandbox_that_may_still_bill_is_told_though_its_job_had_ended(
    web, cloud, why
):
    """The page said that the job "had already ended", and nothing else. Its row has no
    buttons any more, so nobody would have heard of the sandbox again."""
    job_id, other = web.submit()["job_id"], web.submit()["job_id"]
    cloud.finish(0, job_id, answer_txt="42\n")
    if why == "no answer":
        cloud.fail["terminate"] = "the provider did not answer"
    else:
        cloud.finish(0, other, answer_txt="43\n")
        cloud.fail[f"wait {other}"] = "stream reset"

    status, body = web.press_cancel(job_id)

    assert (status, body["outcome"]) == (202, "cancel_indeterminate")
    assert body["reason"] == states.REASON_SANDBOX_UNCONFIRMED
    assert "sandbox may still be billing" in body["hint"]
    assert body["task"]["status"] == states.SUCCEEDED
    assert cloud.running == ["sbx-1"]
    # The other job names the sandbox too, and a cancel of that one ends it.
    cloud.fail.clear()
    assert web.press_cancel(other)[1]["task"]["terminal"] is True
    assert cloud.running == []


@pytest.mark.parametrize("ended_as", [states.FAILED, states.SUCCEEDED])
def test_a_sandbox_that_the_provider_does_not_know_may_still_bill_too(
    web, cloud, ended_as
):
    """A second cancel ends the job on record only, unless it was over by itself. The
    page said that it "had already ended", and nothing of the sandbox."""
    job_id = web.submit()["job_id"]
    if ended_as == states.SUCCEEDED:
        cloud.finish(0, answer_txt="42\n")
        cloud.refuse["terminate"] = "not_found"
    else:
        cloud.refuse["wait"] = "not_found"
        first = web.press_cancel(job_id)[1]
        assert first["reason"] == states.REASON_CANCEL_UNCONFIRMED
        assert "does not know the sandbox" in first["task"]["reason"]
        assert first["hint"] == first["task"]["reason"], "and not that it runs"

    status, body = web.press_cancel(job_id)

    assert (status, body["outcome"]) == (202, "cancel_indeterminate")
    assert body["reason"] == states.REASON_SANDBOX_UNCONFIRMED
    assert "does not know the sandbox" in body["hint"]
    assert "may still be running and billing" in body["hint"]
    assert body["task"]["status"] == ended_as
    assert cloud.running == ["sbx-1"]


@pytest.mark.parametrize("op", ["create", "submit", "wait", "terminate"])
def test_half_a_reply_of_the_helper_is_none(agent, cloud, op):
    """The disk was full when it wrote that. So nobody knows what it had done, and a job
    that may run must not be on record as refused. A poll failed with an error of the
    JSON reader, and the page with a 500."""
    run = cloud._run
    job_id = _rent(agent) if op in ("wait", "terminate") else ""

    def breaks_off(asked, stage):
        reply = run(asked, stage)
        if asked != op:
            return reply
        (stage / "reply.json").write_text(json.dumps(reply)[:-3])
        return None

    cloud._run = breaks_off
    with pytest.raises(ComputeError) as unclear:
        if op == "wait":
            agent.result({"job_id": job_id})
        elif op == "terminate":
            agent.cancel({"job_id": job_id})
        else:
            _rent(agent)

    assert unclear.value.indeterminate is True
    [row] = _rows(agent)
    assert states.is_live(row["status"])


def test_a_sandbox_that_somebody_else_destroyed_is_no_loose_end(web, cloud):
    """The agent closes its handle while the page cancels the job. The page's request
    comes second, and the provider refuses it."""
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    close = {"provider": "byoc:nvidia", "job_ids": [job_id]}
    cloud.before["terminate"] = lambda: web.dispatcher._m_compute_close(close)

    status, body = web.press_cancel(job_id)

    assert cloud.running == []
    assert (status, body["code"]) == (409, "already_terminal")
    assert body["task"]["status"] == states.SUCCEEDED


def _in_the_background(web, before):
    web.client.runner.artifacts.capture_background(
        web.state, "exec-1", before, _nothing
    )


def _in_a_cell(web, before):
    _end_cell(web.client, web.state, before)


def _on_the_page(web, job_id):
    web.press_cancel(job_id)


def _with_the_tool(name):
    def stop(web, job_id):
        call = _stop_call(name, job_id, "byoc:nvidia")
        assert _call_tool(web.client, web.state, call)[1] is True

    return stop


#: Who stops, and which kind of run can be under way meanwhile. While the agent
#: calls a tool, none of its Cells runs but those in the background.
WHILE_IT_IS_DESTROYED = pytest.mark.parametrize(
    "stop, end_the_run",
    [
        (_on_the_page, _in_a_cell),
        (_on_the_page, _in_the_background),
        (_with_the_tool("compute_cancel"), _in_the_background),
        (_with_the_tool("compute_close"), _in_the_background),
    ],
    ids=["page, Cell", "page, background", "cancel, background", "close, background"],
)


@WHILE_IT_IS_DESTROYED
@pytest.mark.parametrize("named", ["itself", "another"])
def test_a_run_that_ends_while_the_sandbox_is_destroyed_leaves_the_files_alone(
    either_web, cloud, stop, end_the_run, named
):
    """The provider may need minutes for it. The files are in the workspace by
    then, and whatever run ended in that time took them for its own."""
    web = either_web
    older, finished = web.submit()["job_id"], web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    answer = f"hpc/{finished}/answer.txt"
    before = web.client.runner.artifacts.snapshot(web.state.workspace)
    seen = []

    def meanwhile():
        seen.append((web.state.workspace / answer).read_text())
        end_the_run(web, before)

    cloud.before["terminate"] = meanwhile
    stop(web, finished if named == "itself" else older)

    assert seen == ["42\n"], "the files were there before the sandbox went"
    assert web.client.store.get_compute_job(finished)["status"] == states.SUCCEEDED
    assert _registered(web.client, web.frame) == {answer: 1}
    assert _history(web.client, web.frame, answer)[0]["producing_cell_id"] is None


@WHILE_IT_IS_DESTROYED
def test_a_run_that_changes_a_file_meanwhile_gets_a_version_of_its_own(
    either_web, cloud, stop, end_the_run
):
    """Both were lost: what the job had written, and that the run wrote to it."""
    web = either_web
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    answer = f"hpc/{job_id}/answer.txt"
    before = web.client.runner.artifacts.snapshot(web.state.workspace)
    cloud.before["terminate"] = lambda: (web.state.workspace / answer).write_text(
        "normalised by the run\n"
    )

    stop(web, job_id)
    end_the_run(web, before)

    ours, the_jobs = _history(web.client, web.frame, answer)
    assert the_jobs["producing_cell_id"] is None
    assert the_jobs["checksum"] == hashlib.sha256(b"42\n").hexdigest()
    assert ours["producing_cell_id"] == (
        "cell-1" if end_the_run is _in_a_cell else "exec-1"
    )
    assert ours["checksum"] == hashlib.sha256(b"normalised by the run\n").hexdigest()


def test_a_tool_call_that_ends_meanwhile_leaves_the_files_alone(web, cloud):
    """The agent writes a file while a person cancels the job on the page."""
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    begun, go_on = threading.Event(), threading.Event()

    def write():
        begun.set()
        assert go_on.wait(60)
        (web.state.workspace / "notes.txt").write_text("the agent's own\n")

    call = {"id": "call-1", "name": "write_file", "arguments": {}}
    tool = threading.Thread(
        target=web.client.runner._invoke_control_with_artifacts,
        args=(web.state, call, _nothing, write),
        daemon=True,
    )
    tool.start()
    assert begun.wait(60)

    def meanwhile():
        go_on.set()
        tool.join(60)

    cloud.before["terminate"] = meanwhile
    web.press_cancel(job_id)

    assert not tool.is_alive()
    answer = f"hpc/{job_id}/answer.txt"
    assert _registered(web.client, web.frame) == {answer: 1, "notes.txt": 1}


@pytest.mark.parametrize("named", ["itself", "another"])
def test_a_job_on_record_is_not_waited_for_while_its_sandbox_goes(web, cloud, named):
    """A Cell that asked for it hung for as long as the provider took."""
    older, finished = web.submit()["job_id"], web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    said: list[dict] = []
    in_time = []

    def ask():
        said.append(web.dispatcher._m_compute_result({"job_id": finished}))

    def meanwhile():
        asking = threading.Thread(target=ask, daemon=True)
        asking.start()
        asking.join(10)
        in_time.append(not asking.is_alive())

    cloud.before["terminate"] = meanwhile
    web.press_cancel(finished if named == "itself" else older)

    assert in_time == [True]
    assert said[0]["status"] == states.SUCCEEDED


def test_an_end_on_record_is_told_though_the_job_is_still_locked(
    agent, cloud, monkeypatch
):
    """Whoever collected it registers its files next, and there may be many. Only
    a job that is not on record yet is one that nobody can say anything about."""
    monkeypatch.setattr(ComputeManager, "_HELPER_TIMEOUT_S", 0.2)
    job_id = _rent(agent)
    asked = []

    def ask():
        asked.append(agent.result({"job_id": job_id}))

    def from_elsewhere():
        asking = threading.Thread(target=ask, daemon=True)
        asking.start()
        asking.join(60)

    with hold_collected_jobs():
        assert agent.result({"job_id": job_id})["status"] == states.RUNNING
        from_elsewhere()
        cloud.finish(0, answer_txt="42\n")
        assert agent.result({"job_id": job_id})["status"] == states.SUCCEEDED
        from_elsewhere()

    assert [told["status"] for told in asked] == [states.UNKNOWN, states.SUCCEEDED]
    assert asked[0]["error_kind"] == "harvest_pending"
    assert asked[1]["left_on_remote"] is False
    assert asked[1]["job_id"] == job_id


@pytest.fixture
def arrival(monkeypatch):
    """What somebody does right before or after a job's files arrive in the workspace."""
    publish = ComputeManager._publish_harvest
    does: dict[str, object] = {}

    def arrive(self, staging, dest):
        does.pop("before", lambda: None)()
        publish(self, staging, dest)
        does.pop("after", lambda: None)()

    monkeypatch.setattr(ComputeManager, "_publish_harvest", arrive)
    return does


def _refresh_it(web, job_id):
    _refresh(web.client, web.frame, job_id)


@pytest.mark.parametrize(
    "ask, end_the_run",
    [
        *WHILE_IT_IS_DESTROYED.args[1],
        (_refresh_it, _in_a_cell),
        (_refresh_it, _in_the_background),
    ],
)
@pytest.mark.parametrize(
    "wrote", [False, True], ids=["it read them", "it wrote to one"]
)
def test_a_run_that_ends_as_the_files_arrive_leaves_them_alone(
    either_web, cloud, arrival, ask, end_the_run, wrote
):
    """They can only be registered once they are there. A run that ended just then listed
    all of them as its own, though it had written to none. With Stage 11 on, they are
    refused as soon as one was written to, and then nobody would list the others."""
    web = either_web
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n", log_txt="done\n")
    answer, log = (f"hpc/{job_id}/{name}" for name in ("answer.txt", "log.txt"))
    before = web.client.runner.artifacts.snapshot(web.state.workspace)

    def end():
        if wrote:
            (web.state.workspace / answer).write_text("normalised by the run\n")
        end_the_run(web, before)

    arrival["after"] = end
    ask(web, job_id)

    assert web.client.store.get_compute_job(job_id)["status"] == states.SUCCEEDED
    ran = "cell-1" if end_the_run is _in_a_cell else "exec-1"
    of = {
        name: [
            version["producing_cell_id"]
            for version in _history(web.client, web.frame, name)
        ]
        for name in (answer, log)
    }
    assert of[log] == [None]
    assert ran in of[answer] if wrote else of[answer] == [None]


EITHER_REQUEST = pytest.mark.parametrize(
    "ask", [_refresh, _cancel], ids=["refresh", "cancel"]
)


@EITHER_REQUEST
def test_files_that_arrive_after_a_change_of_the_branch_are_listed(
    either_web, cloud, arrival, ask
):
    """They are in the workspace of the branch that the person has left. A cancel looked
    for them in the other one, and nothing ever listed them."""
    web = either_web
    post, base = web.client.post, f"/frames/{web.frame}/branches"
    (web.state.workspace / "first.txt").write_text("1")
    checkpoint = post(f"{base}/checkpoints", {"reason": "before"})[1]["checkpoint_id"]
    fork = {"from_checkpoint_id": checkpoint, "name": "other"}
    other = post(f"{base}/fork", fork)[1]["branch_id"]
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    switched = []
    arrival["before"] = lambda: switched.append(post(f"{base}/{other}/activate")[0])

    ask(web.client, web.frame, job_id)

    assert switched == [200]
    assert _registered(web.client, web.frame) == {f"hpc/{job_id}/answer.txt": 1}


@EITHER_REQUEST
def test_files_that_arrive_for_a_deleted_session_are_deleted_too(
    web, cloud, arrival, ask
):
    """The page of its project showed them, with no session behind them, and they
    stayed on the disk for good."""
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    arrived = []
    cloud.after["wait"] = lambda: web.client._call(
        "DELETE", f"/frames/{web.frame}?leave_remote_jobs=1", None
    )
    arrival["after"] = lambda: arrived.extend(web.state.workspace.rglob("answer.txt"))

    ask(web.client, web.frame, job_id)

    assert web.client.store.get_frame(web.frame) is None
    assert len(arrived) == 1 and not web.state.workspace.exists()
    assert web.client.store.list_artifacts() == []
    assert web.frame not in web.client.runner._sessions


@EITHER_REQUEST
def test_files_that_are_listed_while_their_session_is_deleted_go_with_it(
    web, cloud, monkeypatch, ask
):
    """There was one look whether the session is still there, before the first of them.
    One that was listed after the deletion had taken the others off stayed on the list
    of the project, and to delete it was answered with "session not found"."""
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    store, artifacts = web.client.store, web.client.runner.artifacts
    take_off, put_on = store.delete_frame, artifacts.register_file
    taken_off, listed = threading.Event(), threading.Event()
    answers = []

    def delete():
        answers.append(web.client._call("DELETE", f"/frames/{web.frame}", None)[0])

    def then_wait(*args, **kwargs):
        rows = take_off(*args, **kwargs)
        taken_off.set()
        assert listed.wait(30)
        return rows

    def first_delete(*args, **kwargs):
        deletion.start()
        assert taken_off.wait(30)
        record = put_on(*args, **kwargs)
        assert [row["filename"] for row in store.list_artifacts()] == [
            f"hpc/{job_id}/answer.txt"
        ]
        listed.set()
        return record

    deletion = threading.Thread(target=delete)
    monkeypatch.setattr(store, "delete_frame", then_wait)
    monkeypatch.setattr(artifacts, "register_file", first_delete)

    ask(web.client, web.frame, job_id)
    deletion.join(30)

    assert answers == [200] and store.get_frame(web.frame) is None
    assert store.list_artifacts() == []
    assert [*artifacts.versions_dir().iterdir()] == []
    assert not web.state.workspace.exists()


@EITHER_REQUEST
def test_only_what_has_arrived_is_deleted_with_a_session(web, cloud, arrival, ask):
    """Whatever else is in its folder by then belongs to somebody."""
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n")
    home = web.state.workspace

    def also():
        (home / "hpc" / "mine").mkdir(parents=True)
        (home / "notes.txt").write_text("mine")

    cloud.after["wait"] = lambda: web.client._call(
        "DELETE", f"/frames/{web.frame}?leave_remote_jobs=1", None
    )
    arrival["after"] = also

    ask(web.client, web.frame, job_id)

    left = {path.relative_to(home).as_posix() for path in home.rglob("*")}
    assert left == {"hpc", "hpc/mine", "notes.txt"}


@EITHER_REQUEST
def test_more_files_than_their_origins_can_be_kept_of_are_listed_too(
    tmp_path, cloud, monkeypatch, ask
):
    """With Stage 11 on, up to 512 files get their origin on record. One more, and none
    of them was listed."""
    monkeypatch.setenv(STAGE_11, "1")
    monkeypatch.setattr("openai4s.server.artifacts._MAX_ARTIFACT_RECEIPTS", 1)
    web = _Web(tmp_path)
    job_id = web.submit()["job_id"]
    cloud.finish(0, answer_txt="42\n", log_txt="done\n")

    status, body = ask(web.client, web.frame, job_id)

    names = [f"hpc/{job_id}/{name}" for name in ("answer.txt", "log.txt")]
    assert _registered(web.client, web.frame) == dict.fromkeys(names, 1)
    # The refresh still says that it could not tell where they came from.
    without = (502, "harvest_provenance_invalid")
    assert (status, body["code"]) == (
        without if ask is _refresh else (409, "already_terminal")
    )


def test_a_refresh_that_brought_nothing_takes_nothing(either_web, cloud):
    """The provider cannot be reached, and meanwhile a Cell writes into the folder
    of the job. The file went to the job, and was missing from what the Cell did."""
    web = either_web
    job_id = web.submit()["job_id"]
    notes = f"hpc/{job_id}/notes.txt"
    before = web.client.runner.artifacts.snapshot(web.state.workspace)

    def write():
        (web.state.workspace / notes).parent.mkdir(parents=True)
        (web.state.workspace / notes).write_text("what the Cell knows about it")

    cloud.before["wait"] = write
    cloud.fail["wait"] = "the provider did not answer"

    status, body = _refresh(web.client, web.frame, job_id)

    assert (status, body["code"]) == (502, "refresh_failed")
    assert _registered(web.client, web.frame) == {}
    _end_cell(web.client, web.state, before)
    assert _registered(web.client, web.frame) == {notes: 1}
    assert _history(web.client, web.frame, notes)[0]["producing_cell_id"] == "cell-1"


# --------------------------------------------------------------------------
# close
# --------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["not_found", "ownership_mismatch"])
def test_close_asks_for_each_sandbox_only_once(agent, cloud, answer):
    """A finished job still names the sandbox it ran in. Asked to destroy that
    one again, a provider refuses, and the close after it was reported as not
    released, kept the dead sandbox and locked the agent out for good."""
    cloud.gone = answer
    for turn in range(1, 4):
        job_id = _rent(agent)
        cloud.finish(0, answer_txt="42\n")
        assert agent.result({"job_id": job_id})["status"] == states.SUCCEEDED
        assert _close(agent, job_id)["sandbox_released"] is True
        assert cloud.ops.count("terminate") == turn
        assert cloud.running == []


@pytest.mark.parametrize("who", ["the agent", "the page"])
def test_close_after_a_cancel_has_nothing_left_to_release(agent, cloud, who):
    job_id = _rent(agent)
    (agent if who == "the agent" else _page(agent)).cancel({"job_id": job_id})
    cloud.ops.clear()

    reply = _close(agent, job_id)

    assert reply["sandbox_released"] is True
    assert reply["released"] == []
    assert "unreleased" not in reply
    assert cloud.ops == []
    # The agent has not heard of the page's cancel until now.
    told = [job["status"] for job in reply.get("already_terminal", [])]
    assert told == ([] if who == "the agent" else [states.CANCELLED])


def test_close_ends_the_reservation_of_a_job_that_the_page_cancelled(agent, cloud):
    """The page's manager does not know what the agent had reserved."""
    reserved = ResourceAdmission(ResourceCapacity(1, 0, 0), clock_ms=lambda: 100)
    agent = ComputeManager(
        agent.cfg, workspace=agent._workspace, resource_admission=reserved
    )
    job_id = _submit(agent, resource_request={"cpu_cores": 1})["job_id"]
    _page(agent).cancel({"job_id": job_id})
    assert reserved.get(job_id).state == "running"

    _close(agent, job_id)

    assert reserved.get(job_id).state == "completed"


def test_a_close_that_failed_for_one_sandbox_still_forgets_the_other(agent, cloud):
    """The first expired and cannot be confirmed; the second was destroyed."""
    _rent(agent)
    cloud.expire()
    _rent(agent)

    assert _close(agent)["sandbox_released"] is False
    assert cloud.running == []
    cloud.ops.clear()

    assert _row(agent, _rent(agent))["sandbox_id"] == "sbx-3"
    assert cloud.ops == ["create", "submit"]


def _sub_agent(agent) -> ComputeManager:
    """The manager of a sub-agent. It works in the same workspace, so it finds
    the jobs of the others on record there."""
    return ComputeManager(agent.cfg, workspace=agent._workspace, delegated=lambda: True)


@pytest.mark.parametrize("of", ["the parent", "another sub-agent"])
@pytest.mark.parametrize("submits", [True, False])
def test_a_sub_agent_closes_only_what_it_rented(agent, cloud, of, submits):
    """Every handle is to be closed. That ended whatever the others had running."""
    other = agent if of == "the parent" else _sub_agent(agent)
    theirs = _rent(other)
    child = _sub_agent(agent)
    mine = [_rent(child)] if submits else []
    assert cloud.running == ["sbx-1", "sbx-2"][: 1 + submits]

    reply = _close(child, *mine)

    assert (reply["sandbox_released"], reply["released"]) == (True, mine)
    assert cloud.running == ["sbx-1"]
    assert _row(agent, theirs)["status"] == states.RUNNING
    assert other.result({"job_id": theirs})["status"] == states.RUNNING
    for job_id in mine:
        assert _row(agent, job_id)["termination_reason"] == states.REASON_HANDLE_CLOSED


def test_a_sub_agent_can_close_a_job_that_it_names(agent, cloud):
    """It attached to that one, so it means it."""
    theirs, others = _rent(agent), _rent(_sub_agent(agent))
    child = _sub_agent(agent)

    reply = _close(child, theirs)

    assert reply["released"] == [theirs]
    assert cloud.running == ["sbx-2"]
    assert _row(agent, others)["status"] == states.RUNNING


def test_whatever_is_in_the_sandbox_that_a_sub_agent_ends_is_over(agent, cloud):
    """Left live, the other job would keep its slot, and each poll of it would ask
    a sandbox that is not there."""
    child = _sub_agent(agent)
    unpolled, last = _rent(child), _rent(child)

    reply = _close(child, last)

    assert reply["released"] == [last, unpolled]
    assert cloud.running == []
    for job_id in (last, unpolled):
        assert _row(agent, job_id)["termination_reason"] == states.REASON_HANDLE_CLOSED


@pytest.mark.parametrize("names", ["the first", "the second"])
def test_a_sub_agent_does_not_end_a_job_together_with_another(agent, cloud, names):
    """To end one of two jobs in a sandbox is to end both, and it named only one."""
    jobs = [_rent(agent), _rent(agent)]
    named = jobs[names == "the second"]
    child = _sub_agent(agent)

    reply = _close(child, named)

    assert (reply["sandbox_released"], reply["released"]) == (False, [])
    assert [job["job_id"] for job in reply["unreleased"]] == [named]
    assert "another job" in reply["hint"]
    assert "another job" in reply["unreleased"][0]["error"]
    assert "error_kind" not in reply
    assert cloud.running == ["sbx-1"]
    for job_id in jobs:
        row = _row(agent, job_id)
        assert (row["status"], row["reason"] or "") == (states.RUNNING, "")

    # Its parent can, and so can the sub-agent if it names both.
    assert _close(child, *jobs)["released"] == jobs
    assert cloud.running == []


def test_a_sub_agent_asks_who_is_in_a_sandbox_right_before_it_ends_it(agent, cloud):
    """It releases the one that it rented first, and a provider can take minutes for
    that. Its parent has sent the next job to the other one by then."""
    first = _rent(agent)
    child = _sub_agent(agent)
    cloud.finish(0)
    assert child.result({"job_id": first})["status"] == states.SUCCEEDED
    mine = _rent(child)
    cloud.finish(0)
    assert child.result({"job_id": mine})["status"] == states.SUCCEEDED
    assert cloud.running == ["sbx-1", "sbx-2"]
    sent = []
    cloud.before["terminate"] = lambda: sent or sent.append(_rent(agent))

    reply = _close(child, first, mine)

    assert (reply["sandbox_released"], reply["released"]) == (False, [])
    assert cloud.running == ["sbx-1"]
    [second] = sent
    row = _row(agent, second)
    assert (row["status"], row["sandbox_id"]) == (states.RUNNING, "sbx-1")


def test_no_job_gets_in_once_a_sub_agent_has_asked_who_is_there(
    agent, cloud, late, monkeypatch
):
    """The answer was that nobody is, and so the sandbox is destroyed. The next job
    of its parent waits for that and gets a new one."""
    first = _rent(agent)
    child = _sub_agent(agent)
    cloud.finish(0)
    assert child.result({"job_id": first})["status"] == states.SUCCEEDED
    ask, got_in = child._another_job_in, []

    def ask_and_wait(*args):
        answer = ask(*args)
        got_in.append(late())
        return answer

    monkeypatch.setattr(child, "_another_job_in", ask_and_wait)

    assert _close(child, first)["sandbox_released"] is True

    row = _row(agent, late.reply()["job_id"])
    assert got_in == [False]
    assert (row["status"], row["sandbox_id"]) == (states.RUNNING, "sbx-2")
    assert cloud.running == ["sbx-2"]


def test_a_sub_agent_keeps_a_sandbox_that_a_lost_submit_may_have_reached(agent, cloud):
    """The daemon ended while a job was on its way. The record does not say where it
    was going, and nobody who knew is there any more."""
    first = _rent(agent)
    child = _sub_agent(agent)
    cloud.finish(0)
    assert child.result({"job_id": first})["status"] == states.SUCCEEDED
    get_store(agent.cfg.db_path).create_compute_job(
        job_id="job-zzz",
        provider="byoc:fake",
        status=states.STAGING,
        owner_key=agent._owner_key,
    )

    reply = _close(child, first)

    assert (reply["sandbox_released"], reply["released"]) == (False, [])
    assert cloud.running == ["sbx-1"]


POLLED_BY = pytest.mark.parametrize("polled_by", ["itself", "the page"])


@POLLED_BY
def test_a_sub_agent_releases_the_sandbox_of_a_job_that_it_waited_for(
    agent, cloud, polled_by
):
    """An agent closes its handle once the job has ended, so most closes are like
    this one. Who rented the sandbox may be gone, and nobody else releases it."""
    theirs = _rent(_sub_agent(agent))
    child = _sub_agent(agent)
    cloud.finish(0)
    who = child if polled_by == "itself" else _page(agent)
    assert who.result({"job_id": theirs})["status"] == states.SUCCEEDED

    reply = _close(child, theirs)

    assert (reply["sandbox_released"], reply["released"]) == (True, [])
    assert cloud.running == []


def test_a_sub_agent_can_release_the_sandbox_of_a_collected_job_later(agent, cloud):
    """The first close brought the files back, but the provider did not answer."""
    theirs = _rent(agent)
    child = _sub_agent(agent)
    cloud.finish(0)
    cloud.refuse["terminate"] = "transient"

    assert _close(child, theirs)["sandbox_released"] is False
    assert _row(agent, theirs)["status"] == states.SUCCEEDED

    cloud.refuse.clear()
    assert _close(child, theirs)["sandbox_released"] is True
    assert cloud.running == []


@POLLED_BY
@pytest.mark.parametrize("next_one", ["is at work", "is on its way"])
def test_a_sub_agent_keeps_the_sandbox_that_the_next_job_is_in(
    agent, cloud, polled_by, next_one
):
    """Its parent sent that one once the first was over."""
    first = _rent(agent)
    child = _sub_agent(agent)
    cloud.finish(0)
    who = child if polled_by == "itself" else _page(agent)
    assert who.result({"job_id": first})["status"] == states.SUCCEEDED
    replies = []
    if next_one == "is on its way":
        cloud.before["submit"] = lambda: replies.append(_close(child, first))
    second = _rent(agent)
    if next_one == "is at work":
        replies.append(_close(child, first))

    [reply] = replies
    assert (reply["sandbox_released"], reply["released"]) == (False, [])
    assert "another job" in reply["hint"]
    assert cloud.running == ["sbx-1"]
    row = _row(agent, second)
    assert (row["status"], row["sandbox_id"]) == (states.RUNNING, "sbx-1")


def test_the_sessions_own_agent_still_closes_what_was_there_before(agent, cloud):
    """After a restart the record is all that names a sandbox."""
    _rent(agent)
    agent = ComputeManager(agent.cfg, workspace=agent._workspace)

    reply = _close(agent)

    assert reply["sandbox_released"] is True
    assert cloud.running == []


def _first_use(agent) -> ComputeManager:
    """The manager of the session's own agent. It is built when that one first uses
    remote compute, and then finds on record what its sub-agents have sent."""
    return ComputeManager(agent.cfg, workspace=agent._workspace)


@pytest.mark.parametrize("submits", [True, False])
def test_the_sessions_own_agent_leaves_a_sub_agent_at_work_alone(agent, cloud, submits):
    """To close its own handle ended whatever its sub-agents had running."""
    child = _sub_agent(agent)
    theirs = _rent(child)
    agent = _first_use(agent)
    mine = [_rent(agent)] if submits else []

    reply = _close(agent, *mine)

    assert (reply["sandbox_released"], reply["released"]) == (True, mine)
    assert cloud.running == ["sbx-1"]
    assert _row(agent, theirs)["status"] == states.RUNNING
    assert child.result({"job_id": theirs})["status"] == states.RUNNING

    # Once that one has ended, what it has left there is over.
    child.retire()
    assert _close(agent)["released"] == [theirs]
    assert cloud.running == []


def test_a_sub_agent_keeps_its_sandbox_between_two_jobs(agent, cloud):
    child = _sub_agent(agent)
    first = _rent(child)
    agent = _first_use(agent)
    cloud.finish(0)
    assert child.result({"job_id": first})["status"] == states.SUCCEEDED

    _close(agent)

    assert _row(agent, _rent(child))["sandbox_id"] == "sbx-1"
    assert cloud.ops.count("create") == 1


def test_a_sandbox_that_a_sub_agent_has_lost_is_left_to_it_as_well(agent, cloud):
    """The provider has nothing to destroy there, and the answer to that would say
    that the session's own agent had not released everything."""
    child = _sub_agent(agent)
    _rent(child)
    cloud.expire()
    _rent(child)
    cloud.ops.clear()

    assert _close(_first_use(agent))["sandbox_released"] is True

    assert (cloud.ops, cloud.running) == ([], ["sbx-2"])


@pytest.mark.parametrize("names", ["the only one", "one of two"])
def test_the_sessions_own_agent_can_close_the_job_of_a_sub_agent(agent, cloud, names):
    """By the rule for a sub-agent that names the job of another."""
    child = _sub_agent(agent)
    jobs = [_rent(child) for _ in range(1 + (names == "one of two"))]
    agent = _first_use(agent)

    reply = _close(agent, jobs[0])

    if names == "the only one":
        assert (reply["sandbox_released"], reply["released"]) == (True, jobs)
        assert cloud.running == []
    else:
        assert (reply["sandbox_released"], reply["released"]) == (False, [])
        assert "another job" in reply["hint"]
        assert cloud.running == ["sbx-1"]


def test_a_sub_agent_of_another_session_is_none_of_its_business(agent, cloud, tmp_path):
    """Its sandbox had the same name, and it has not been told that it is gone."""
    others = ComputeManager(agent.cfg, workspace=tmp_path, delegated=lambda: True)
    _rent(others)
    cloud.sandboxes.clear()
    _rent(agent)
    assert cloud.running == ["sbx-1"]

    assert _close(_first_use(agent))["sandbox_released"] is True

    assert cloud.running == []


@pytest.fixture
def session(tmp_path, monkeypatch):
    """A session whose sub-agents run for real, each with a kernel of its own. The
    model and the provider are stand-ins."""
    monkeypatch.setenv("OPENAI4S_COMPUTE_CONFINEMENT", "off")
    cloud = _Provider()

    managers = []

    def helper(self, argv, *_args):
        managers.append(self)  # so none is gone before this session is
        cloud(argv).wait()
        return types.SimpleNamespace(returncode=0)

    # Not `Popen` itself, which starts the kernel as well.
    monkeypatch.setattr(ComputeManager, "_spawn_helper", helper)
    web = _Web(tmp_path)
    web.cloud = cloud
    web.managers = managers
    # What a person says who presses "always allow" when the first job is sent.
    web.client.store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="compute_submit",
        pattern="*",
        decision="allow",
    )

    def sub_agent(work: str) -> None:
        turns = iter([work, "host.submit_output({'ok': 1}, ['Looked at the queue'])"])

        def reply(_messages, _cfg, **_kw):
            text = f"```python\n{next(turns)}\n```"
            return {
                "content": text,
                "reasoning": None,
                "usage": {},
                "finish_reason": "stop",
                "raw": {},
            }

        monkeypatch.setattr(agent_loop, "chat", reply)
        delegate = DelegationRunner(
            web.client.cfg,
            parent_frame_id=web.frame,
            store=web.client.store,
            workspace=web.state.workspace,
        )
        try:
            ended = delegate({"request": "fold one sequence"})
        finally:
            delegate.close()
        [cell, *_] = web.client.store.list_cells(ended["frame_id"])
        assert not cell["error"], cell["error"]

    web.sub_agent = sub_agent
    return web


@pytest.mark.parametrize(
    "work",
    [
        """\
c = host.compute.create("byoc:nvidia")
print(c.submit_job(command="fold.py", intent="fold one sequence").status)
print(c.close())""",
        """\
with host.compute.create("byoc:nvidia"):
    print(host.compute.status()["live"])""",
    ],
    ids=["submits a job", "only looks"],
)
def test_a_real_sub_agent_leaves_the_job_of_its_parent_alone(session, work):
    parents = session.submit()["job_id"]

    session.sub_agent(work)

    submitted = int("submit_job" in work)
    assert session.cloud.ops.count("submit") == 1 + submitted
    assert session.cloud.ops.count("terminate") == submitted
    assert session.cloud.running == ["sbx-1"]
    row = session.client.store.get_compute_job(parents)
    assert row["status"] == states.RUNNING


def test_a_real_sub_agent_keeps_its_job_while_the_session_closes_a_handle(session):
    """The session's own agent uses remote compute for the first time then."""
    seen = []
    session.cloud.before["wait"] = lambda: seen.append(
        (session.close()["released"], session.cloud.running)
    )

    session.sub_agent(
        'with host.compute.create("byoc:nvidia") as c:\n'
        '    job = c.submit_job(command="fold.py", intent="fold one sequence")\n'
        "    print(job.result())"
    )

    assert seen == [([], ["sbx-1"])]
    assert session.cloud.running == [], "it has closed that one itself"


def test_the_session_closes_what_a_real_sub_agent_has_left(session):
    """It ended and did not close its handle. The sandbox bills until somebody does."""
    session.sub_agent(
        'c = host.compute.create("byoc:nvidia")\n'
        'print(c.submit_job(command="fold.py", intent="fold one sequence").status)'
    )
    assert session.cloud.running == ["sbx-1"]

    assert session.close()["sandbox_released"] is True

    assert session.cloud.running == []


def test_a_real_sub_agent_releases_the_sandbox_of_a_job_that_it_waited_for(session):
    """As the SDK says it: poll the job to its end, then close the handle."""
    parents = session.submit()["job_id"]
    session.cloud.finish(0)

    session.sub_agent(
        'with host.compute.create("byoc:nvidia") as c:\n'
        f"    print(c.attach_job({parents!r}).result())"
    )

    row = session.client.store.get_compute_job(parents)
    assert row["status"] == states.SUCCEEDED
    assert session.cloud.ops == ["create", "submit", "wait", "terminate"]
    assert session.cloud.running == []
