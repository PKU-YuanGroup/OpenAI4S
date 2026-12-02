"""R1-RUN-8: a turn the daemon died under is settled at the next start.

Reproduced on the scripted daemon: a turn running a 120 s Cell, ``kill -9``
of the daemon, a start on the same data dir. The kernel side was already
settled (the generation ``abandoned``, the Cell's attempt ``abandoned`` with
"execution interrupted by daemon restart"), but the session stayed
``processing`` -- no "Failed" badge, no attention item, nothing saying the
turn had ended -- until another message happened to be sent, and a step
that was running stayed a spinner.

Start-up (``SessionRecoveryService.reconcile_startup``, where R1-REV-6
settles review and question cards) now ends such a session ``failed`` --
never ``done`` -- with a closing line saying the app restarted, closes each
running step with that reason, and stops its sub-agents' frames. What can
still resume keeps doing so: a paused plan, an approval a person can still
decide, and the kernel's recovery card.
"""

from __future__ import annotations

from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store
from tests.test_review import _cfg, _Hub


def _turn_left_running(store, text="Fit the IC50 curve"):
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.add_message(root_frame_id=fid, role="user", content=text)
    store.update_frame(fid, status="processing")
    # The turn's Action Ledger, as the killed daemon left it: begun, no end.
    store.append_action_group(root_frame_id=fid, turn_id="turn-dead", kind="user")
    store.append_action_group(root_frame_id=fid, turn_id="turn-dead", kind="code")
    store.add_step(
        step_id=f"fetch-{fid}",
        frame_id=fid,
        kind="fetch",
        title="Reading example.org",
        input={"url": "https://example.org"},
        status="running",
    )
    return fid


def _restart(tmp_path):
    return gateway_mod.SessionRunner(_cfg(tmp_path), _Hub())


def test_the_session_ends_failed_and_says_the_app_restarted(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    _restart(tmp_path)

    assert store.get_frame(fid)["status"] == "failed"
    last = store.list_messages(fid, limit=1, newest_first=True)[0]
    assert last["role"] == "assistant"
    assert last["content"] == (
        "The app restarted while this turn was running, so it did not finish."
    )
    [step] = store.list_steps(fid)
    assert step["status"] == "cancelled"
    assert step["output"]["reason"] == "daemon_restart"
    assert "restarted while this was running" in step["output"]["error"]
    assert step["summary"] == "Not finished: the app restarted"


def test_the_session_speaks_its_language(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store, "拟合 IC50 曲线")
    _restart(tmp_path)

    last = store.list_messages(fid, limit=1, newest_first=True)[0]
    assert last["content"] == "本轮运行期间应用重启了，所以本轮没有完成。"
    [step] = store.list_steps(fid)
    assert step["summary"] == "未完成：应用已重启"


def test_its_sub_agents_frames_are_stopped(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    child = store.new_frame(parent_id=fid, kind="delegate", status="processing")
    store.add_step(
        step_id="child-cell",
        frame_id=child,
        kind="cell",
        title="Running a cell",
        input={},
        status="running",
    )
    _restart(tmp_path)

    assert store.get_frame(child)["status"] == "stopped"
    [step] = store.list_steps(child)
    assert (step["status"], step["output"]["reason"]) == ("cancelled", "daemon_restart")


def test_what_can_resume_still_can(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    plan = store.create_plan(
        frame_id=fid,
        title="Fit",
        rationale=None,
        confidence=None,
        steps=[{"title": "Fit the curve"}],
        status="executing",
    )
    store.create_permission_request(
        decision_id=f"perm-{fid}",
        root_frame_id=fid,
        frame_id=fid,
        project_id="default",
        tool="web_download",
        target="https://example.org/data.csv",
        payload={"decision_id": f"perm-{fid}"},
    )
    runner = _restart(tmp_path)

    assert store.get_frame(fid)["status"] == "failed"
    assert store.get_permission_request(f"perm-{fid}")["state"] == "pending"
    assert store.get_plan(plan["plan_id"])["status"] == "paused"
    assert runner.claim_plan_resume(fid)["ok"] is True


def test_a_session_with_no_turn_left_open_is_left_alone(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    # `new_frame` defaults to `processing`; messages alone are no turn.
    bare = store.new_frame(kind="turn", project_id="default")
    store.add_message(root_frame_id=bare, role="user", content="hello")
    # A turn whose ledger reached its end, on a frame whose status write was lost.
    ended = _turn_left_running(store)
    store.append_action_group(root_frame_id=ended, turn_id="turn-dead", kind="terminal")
    _restart(tmp_path)

    for fid in (bare, ended):
        assert store.get_frame(fid)["status"] == "processing"
        assert [m["role"] for m in store.list_messages(fid)] == ["user"]


def test_a_finished_turn_is_left_alone(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid = _turn_left_running(store)
    store.update_step(f"fetch-{fid}", status="done", output={"ok": True})
    store.update_frame(fid, status="done")
    _restart(tmp_path)

    assert store.get_frame(fid)["status"] == "done"
    assert [m["role"] for m in store.list_messages(fid)] == ["user"]
    assert store.list_steps(fid)[0]["status"] == "done"
