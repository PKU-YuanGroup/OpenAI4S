"""H-45: the agent can correct and forget a saved memory, audited and undoable.

The agent had only the read-only ``memory_search`` (which returned no ids)
and the add-only ``host.remember`` (which saved duplicates). A memory a
reviewer showed to be wrong stayed until the user deleted it in Settings.
Now ``memory_update`` and ``memory_forget`` are native tools; each change is
written to the host-call audit log and put in the conversation as a
``memory`` step carrying what changed and the request that undoes it.
"""

from __future__ import annotations

import json

from openai4s.config import Config
from openai4s.host import memory as memory_service
from openai4s.host_dispatch import build_dispatcher
from openai4s.store import get_store
from openai4s.tools import execute_tool_call
from openai4s.tools.registry import TOOL_TYPES


def _session(tmp_path, *, team_mode=False):
    cfg = Config(data_dir=tmp_path)
    if team_mode:
        cfg.team_mode = True
    store = get_store(cfg.db_path)
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    steps: list[dict] = []
    dispatcher = build_dispatcher(cfg, frame_id=frame, workspace=tmp_path / "ws")
    dispatcher.on_step = steps.append
    return store, alpha, frame, dispatcher, steps


def _call(dispatcher, name, arguments):
    """The model's call (schema-checked, audited), then the result it got."""
    text, ok = execute_tool_call(
        dispatcher, {"name": name, "arguments": arguments}, dispatcher.tool_catalog()
    )
    if ok and name == "memory_search":
        return json.loads(text.split("\n", 1)[1]), ok
    return text, ok


def _changes(steps):
    return [s["output"]["memory"] for s in steps if s.get("phase") == "end"]


def test_the_tools_are_native_mutating_and_need_no_approval():
    tools = {cls.name: cls() for cls in TOOL_TYPES}
    for name in ("memory_update", "memory_forget"):
        tool = tools[name]
        assert tool.host_method == name
        assert tool.read_only is False and tool.requires_approval is False
        assert tool.parameters["required"] == ["memory_id"]


def test_search_returns_the_id_update_corrects_and_its_undo_restores(tmp_path):
    store, alpha, frame, dispatcher, steps = _session(tmp_path)
    store.add_memory(content="Reference gene is ACTB", block="fact", project_id=alpha)
    found, ok = _call(dispatcher, "memory_search", {"query": "reference gene"})
    assert ok is True
    memory_id = found["memories"][0]["memory_id"]

    result, ok = _call(
        dispatcher,
        "memory_update",
        {
            "memory_id": memory_id,
            "content": "Reference gene is GAPDH",
            "reason": "the reviewer showed ACTB varies here",
        },
    )
    assert ok is True and "ok=True" in result
    assert [m["content"] for m in store.list_memories(alpha)] == [
        "Reference gene is GAPDH"
    ]
    (change,) = _changes(steps)
    assert change["action"] == "update" and change["memory_id"] == memory_id
    assert change["before"] == {"content": "Reference gene is ACTB", "block": "fact"}
    assert change["after"] == {"content": "Reference gene is GAPDH", "block": "fact"}
    assert change["reason"] == "the reviewer showed ACTB varies here"
    assert change["undo"]["method"] == "PATCH"
    assert change["undo"]["path"] == f"/memory/{memory_id}?project_id={alpha}"
    # The undo is the Settings edit route's own call.
    store.update_memory(memory_id, project_id=alpha, **change["undo"]["body"])
    assert store.list_memories(alpha)[0]["content"] == "Reference gene is ACTB"
    # Audited like every host call.
    audited = store._conn.execute(
        "SELECT COUNT(*) FROM host_call_log WHERE method='memory_update'"
    ).fetchone()[0]
    assert audited >= 1


def test_forget_takes_it_out_of_effect_and_restore_brings_it_back(tmp_path):
    store, alpha, frame, dispatcher, steps = _session(tmp_path)
    row = store.add_memory(content="Uses R 4.1 for stats", project_id=alpha)
    result, ok = _call(dispatcher, "memory_forget", {"memory_id": row["memory_id"]})
    assert ok is True and "ok=True" in result
    assert store.list_memories(alpha) == []
    assert memory_service.search(store, frame, "stats")["memories"] == []
    (change,) = _changes(steps)
    assert change["action"] == "forget" and change["after"] is None
    assert change["undo"] == {
        "method": "POST",
        "path": f"/memory/{row['memory_id']}/restore?project_id={alpha}",
        "body": None,
    }
    # The capture is not to propose it again: it is kept, dismissed.
    statuses = {r["memory_id"]: r["status"] for r in store.memories.candidates([alpha])}
    assert statuses[row["memory_id"]] == "dismissed"
    restored = store.memories.restore(row["memory_id"], alpha)
    assert restored["status"] == "confirmed"
    assert [m["content"] for m in store.list_memories(alpha)] == [
        "Uses R 4.1 for stats"
    ]


def test_only_a_memory_this_session_may_change(tmp_path):
    store, alpha, frame, dispatcher, steps = _session(tmp_path)
    other = store.add_memory(content="Beta's convention", project_id="proj_beta")
    pending = store.add_memory(
        content="Maybe prefers violin plots",
        project_id=alpha,
        source="auto",
        status="pending",
    )
    for row in (other, pending):
        result, ok = _call(dispatcher, "memory_forget", {"memory_id": row["memory_id"]})
        assert ok is False and "no memory" in result
    assert store.memories.candidates(["proj_beta"])[0]["status"] == "confirmed"
    assert steps == []


def test_team_mode_keeps_the_agent_out_of_the_global_tier(tmp_path):
    store, alpha, frame, dispatcher, _steps = _session(tmp_path, team_mode=True)
    shared = store.add_memory(content="Everyone uses ggplot2", project_id="global")
    result, ok = _call(dispatcher, "memory_forget", {"memory_id": shared["memory_id"]})
    assert ok is False
    assert store.list_memories("global")[0]["content"] == "Everyone uses ggplot2"


def test_remember_is_recorded_and_not_saved_twice(tmp_path):
    store, alpha, frame, dispatcher, steps = _session(tmp_path)
    first = dispatcher("remember", [{"content": "Counts are in data/counts.tsv"}])
    again = dispatcher("remember", [{"content": "Counts are in data/counts.tsv."}])
    assert first["ok"] is True and again == {
        "ok": True,
        "memory_id": first["memory_id"],
        "duplicate": True,
    }
    (row,) = store.list_memories(alpha)
    assert row["status"] == "confirmed" and row["source"] == "agent"
    (change,) = _changes(steps)
    assert change["action"] == "remember" and change["before"] is None
    assert change["undo"]["method"] == "DELETE"


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _api(tmp_path):
    import io

    from openai4s.config import LLMConfig
    from openai4s.server import gateway as gateway_mod
    from openai4s.server import local_auth

    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body).encode("utf-8") if body is not None else b""
        handler.headers = {
            "Content-Length": str(len(raw)),
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw)
        handler._route(method)
        return sent

    return runner, call


def test_each_change_record_undo_is_a_working_request(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    steps: list[dict] = []

    def undo(change):
        request = change["undo"]
        return call(request["method"], request["path"], request["body"])

    kept = store.add_memory(content="Reference gene is ACTB", project_id=alpha)
    updated = memory_service.update(
        store,
        frame,
        {"memory_id": kept["memory_id"], "content": "Reference gene is GAPDH"},
        on_step=steps.append,
    )
    assert undo(updated["change"])["code"] == 200
    assert store.list_memories(alpha)[0]["content"] == "Reference gene is ACTB"

    forgotten = memory_service.forget(
        store, frame, {"memory_id": kept["memory_id"]}, on_step=steps.append
    )
    assert store.list_memories(alpha) == []
    restored = undo(forgotten["change"])
    assert restored["code"] == 200 and restored["body"]["status"] == "confirmed"
    assert store.list_memories(alpha)[0]["content"] == "Reference gene is ACTB"
    # Restoring twice, or a row that was never forgotten, is refused.
    assert undo(forgotten["change"])["code"] == 409
    missing = call("POST", f"/memory/mem_g_000000000000/restore?project_id={alpha}")
    assert missing["code"] == 404

    remembered = memory_service.remember(
        store, frame, "Plates are 384-well", on_step=steps.append
    )
    assert set(remembered) == {"ok", "memory_id"}  # host.remember's shape
    assert undo(_changes(steps)[-1])["code"] == 200
    assert [m["content"] for m in store.list_memories(alpha)] == [
        "Reference gene is ACTB"
    ]
    assert [s["kind"] for s in steps if s["phase"] == "begin"] == ["memory"] * 3
