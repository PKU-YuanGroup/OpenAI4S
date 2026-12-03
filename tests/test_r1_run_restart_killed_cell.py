"""R1-RUN-18: a Cell the restart killed mid-run is in the execution log after.

Reproduced on the scripted daemon, twice: a turn running ``time.sleep(120)``,
and a turn whose Cell was blocked on a network approval card, each followed by
``kill -9`` of the daemon and a start on the same data dir. R1-RUN-8 then
ended the turn ``failed`` with its closing line, and the attempt was
``abandoned`` with "execution interrupted by daemon restart" -- but a Cell is
logged only when its kernel returns, so ``GET /frames/{id}/execution-log`` had
no entry for it. The reopened conversation, the Notebook and the execution log
all draw Cells from that log, so none of them showed the Cell or its code; only
the Action Ledger kept it.

Start-up now logs each such Cell ``interrupted`` at the revision it reserved,
with its code from the ledger and R1-RUN-8's words in the session's language.
"""

from __future__ import annotations

from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store
from tests.test_review import _cfg, _Hub

CODE = "import time\nprint('long cell started', flush=True)\ntime.sleep(120)\n"


def _cell_left_running(store, text="Fit the IC50 curve", *, owner="old-daemon"):
    """The rows a killed daemon leaves for a turn whose Cell never returned."""

    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    store.add_message(root_frame_id=fid, role="user", content=text)
    store.update_frame(fid, status="processing")
    store.append_action_group(root_frame_id=fid, turn_id="turn-dead", kind="user")
    group = store.append_action_group(
        root_frame_id=fid, turn_id="turn-dead", kind="code"
    )
    store.append_action_event(
        group_id=group["group_id"],
        type="proposed",
        action_id=f"{group['group_id']}:action",
        canonical_arguments={"code": CODE, "language": "python"},
        resource_keys=["kernel:python"],
    )
    cell_id = f"c-{fid[-8:]}"
    attempt = store.allocate_execution_attempt(
        group_id=group["group_id"],
        producing_cell_id=cell_id,
        state_revision=1,
        owner_instance_id=owner,
    )
    store.mark_execution_attempt_started(attempt["attempt_id"])
    return fid, cell_id


def _restart(tmp_path):
    cfg = _cfg(tmp_path)
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub, start_idle_sweeper=False)
    handler = object.__new__(gateway_mod.make_handler(cfg, hub, runner))
    return runner, handler


def _execution_log(handler, fid):
    replies = []
    handler._query = lambda: {}
    handler._body = lambda: {}
    handler._json = lambda value, code=200: replies.append((code, value))
    handler._api("GET", f"/frames/{fid}/execution-log")
    code, body = replies[-1]
    assert code == 200
    return body["entries"]


def test_a_cell_running_at_the_kill_is_in_the_execution_log(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid, cell_id = _cell_left_running(store)
    runner, handler = _restart(tmp_path)
    try:
        [entry] = _execution_log(handler, fid)
        assert entry["producing_cell_id"] == cell_id
        assert entry["source"] == CODE
        assert entry["status"] == "interrupted"
        assert entry["error"] == (
            "The app restarted while this was running; it did not finish."
        )
        assert (entry["cell_index"], entry["origin"]) == (1, "agent")
        # The conversation's closing line (R1-RUN-8) is unchanged beside it.
        assert store.get_frame(fid)["status"] == "failed"
    finally:
        runner.close()


def test_a_cell_blocked_on_an_approval_is_logged_and_its_card_stays(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid, cell_id = _cell_left_running(store, "下载 IANA 的示例页面")
    store.create_permission_request(
        decision_id=f"perm-{fid}",
        root_frame_id=fid,
        frame_id=fid,
        project_id="default",
        tool="request_network_access",
        target="www.iana.org",
        payload={"decision_id": f"perm-{fid}"},
    )
    runner, handler = _restart(tmp_path)
    try:
        [entry] = _execution_log(handler, fid)
        assert (entry["producing_cell_id"], entry["source"]) == (cell_id, CODE)
        assert entry["status"] == "interrupted"
        assert entry["error"] == "运行期间应用重启了；这一步没有完成。"
        assert store.get_permission_request(f"perm-{fid}")["state"] == "pending"
    finally:
        runner.close()


def test_a_second_restart_logs_it_once(tmp_path):
    store = get_store(_cfg(tmp_path).db_path)
    fid, _cell_id = _cell_left_running(store)
    runner, _handler = _restart(tmp_path)
    runner.close()
    runner, handler = _restart(tmp_path)
    try:
        assert len(_execution_log(handler, fid)) == 1
        assert runner.recovery.restart_logged_cells == []
    finally:
        runner.close()


def test_a_cli_runs_cell_is_left_to_the_cli(tmp_path):
    # A CLI run's attempts carry no daemon owner; one may still be running.
    store = get_store(_cfg(tmp_path).db_path)
    fid, _cell_id = _cell_left_running(store, owner=None)
    runner, handler = _restart(tmp_path)
    try:
        assert _execution_log(handler, fid) == []
    finally:
        runner.close()
