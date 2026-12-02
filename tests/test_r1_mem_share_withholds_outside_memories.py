"""R1-MEM: a share does not carry the text of memories from outside its project.

A share carries one session; its ``memory.json`` is empty by design. But the
session's memory tool calls ride in the bundle's ``ledger.json``: traced on a
test daemon (scripted model, ``memory_search`` then ``memory_update`` and
``memory_forget`` on a global "about you" memory), the share bundle held the
global memory's full text in the search result and its new wording in the
update call's arguments, five times over (canonical and raw arguments, the
assistant's tool call, two provider wire states). The share page payload
(``view.json``) was already clean.

Now the share projection withholds the ``content`` of every record naming a
memory this session's project does not hold, wherever the ledger keeps it,
including inside JSON-encoded arguments and a tool observation. The record
keeps its keys -- the search still says how many it found, each row its id,
block and scope; the call keeps its name, id and reason -- and the project's
own memories are shown as before.
"""

from __future__ import annotations

import io
import json
import zipfile

from openai4s.agent.actions import route_action
from openai4s.agent.events import ActionRouted, OutcomeProduced, ReplyReceived
from openai4s.agent.ledger import RuntimeActionLedger
from openai4s.agent.models import ExecutionOutcome, ModelReply
from openai4s.config import Config
from openai4s.host_dispatch import build_dispatcher
from openai4s.server.session_domain import SessionDomainService
from openai4s.server.share_projection import ShareProjectionBuilder
from openai4s.store import get_store
from openai4s.tools import execute_tool_call

ABOUT_YOU = (
    "ABOUTYOU-7Q: Dr. Wen Okafor is red-green colour-blind and needs a "
    "colour-blind-safe palette."
)
ABOUT_YOU_NEW = "GLOBALNEW-3K: Dr. Okafor wants the Okabe-Ito palette in every figure."
PROJECT_OLD = "PROJECTOLD-5M: this project's heatmaps use the viridis palette."
PROJECT_NEW = "PROJECTNEW-8T: this project's heatmaps use the cividis palette."
OUTSIDE = ("ABOUTYOU-7Q", "Okafor", "GLOBALNEW-3K", "Okabe-Ito")


def _workspace_factory(tmp_path):
    def workspace(root_frame_id, branch_id):
        path = tmp_path / "workspaces" / root_frame_id / branch_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    return workspace


def _call(ledger, dispatcher, call_id, name, arguments, *, wire):
    raw = json.dumps(arguments)
    wire_state = {
        "openai_message": {
            "role": "assistant",
            "tool_calls": [
                {
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": raw},
                }
            ],
        }
    }
    if wire == "anthropic":
        wire_state = {
            "anthropic_content": [
                {"type": "tool_use", "id": call_id, "name": name, "input": arguments}
            ]
        }
    reply = ModelReply.from_mapping(
        {
            "content": "",
            "tool_calls": [
                {
                    "id": call_id,
                    "wire_id": call_id,
                    "ordinal": 0,
                    "name": name,
                    "arguments": arguments,
                    "raw_arguments": raw,
                }
            ],
            "wire_state": wire_state,
        }
    )
    ledger.emit(ReplyReceived(reply, 0))
    ledger.emit(ActionRouted(route_action(reply.content, reply.tool_calls), 0))
    text, ok = execute_tool_call(
        dispatcher, {"name": name, "arguments": arguments}, dispatcher.tool_catalog()
    )
    assert ok, text
    ledger.emit(
        OutcomeProduced(
            ExecutionOutcome(
                history_messages=(
                    {"role": "tool", "tool_call_id": call_id, "content": text},
                )
            ),
            0,
        )
    )
    return text


def _shared_session(tmp_path):
    cfg = Config(data_dir=tmp_path)
    store = get_store(cfg.db_path)
    store.create_project(name="Heart study", project_id="heart")
    about = store.add_memory(content=ABOUT_YOU, block="user", project_id="global")
    own = store.add_memory(content=PROJECT_OLD, block="project", project_id="heart")
    root = store.new_frame(project_id="heart", kind="turn", status="ready")
    dispatcher = build_dispatcher(cfg, frame_id=root, workspace=tmp_path / "ws")
    ledger = RuntimeActionLedger(store, root, "turn-1", provider="ark", model="m")
    ledger.append_user({"role": "user", "content": "Use a palette I can read."})
    found = _call(
        ledger,
        dispatcher,
        "call_s",
        "memory_search",
        {"query": "palette"},
        wire="openai",
    )
    # The session really read the global memory's text.
    assert ABOUT_YOU in found and PROJECT_OLD in found
    _call(
        ledger,
        dispatcher,
        "call_g",
        "memory_update",
        {
            "memory_id": about["memory_id"],
            "content": ABOUT_YOU_NEW,
            "reason": "the user named the palette",
        },
        wire="anthropic",
    )
    _call(
        ledger,
        dispatcher,
        "call_p",
        "memory_update",
        {"memory_id": own["memory_id"], "content": PROJECT_NEW, "reason": "clearer"},
        wire="openai",
    )
    workspace = _workspace_factory(tmp_path)
    domain = SessionDomainService(store, data_dir=tmp_path, workspace=workspace)
    builder = ShareProjectionBuilder(
        store, data_dir=tmp_path, workspace=workspace, cas=domain.cas
    )
    projection = builder.build(root, store.active_session_branch(root))
    bundle = builder.serialize_package(projection)
    view = builder.serialize_view(projection, bundle={"sha256": bundle["sha256"]})
    with zipfile.ZipFile(io.BytesIO(bundle["data"])) as archive:
        files = {name: archive.read(name) for name in archive.namelist()}
    return store, domain, about, own, bundle, view, files


def _tool_result(ledger, call_id):
    for group in ledger["groups"]:
        for event in group["events"]:
            if event["type"] == "result" and event["tool_call_id"] == call_id:
                return event["result"]["content"]
    raise AssertionError(call_id)


def test_the_share_bundle_and_page_carry_no_text_of_a_global_memory(tmp_path):
    store, _domain, _about, _own, _bundle, view, files = _shared_session(tmp_path)

    for name, data in {"view.json": view, **files}.items():
        text = data.decode("utf-8", "replace")
        assert not [n for n in OUTSIDE if n in text], name
    store.close()


def test_the_memory_steps_keep_their_kind_count_and_ids(tmp_path):
    store, _domain, about, own, _bundle, _view, files = _shared_session(tmp_path)
    ledger = json.loads(files["ledger.json"])

    header, body = _tool_result(ledger, "call_s").split("\n", 1)
    assert header == "[Tool: memory_search]"
    found = json.loads(body)
    assert found["count"] == 2
    rows = {row["memory_id"]: row for row in found["memories"]}
    assert set(rows) == {about["memory_id"], own["memory_id"]}
    assert rows[about["memory_id"]]["scope"] == "global"
    assert rows[about["memory_id"]]["block"] == "user"
    assert "withheld" in rows[about["memory_id"]]["content"]
    # The session's own project is shown as it was.
    assert rows[own["memory_id"]]["content"] == PROJECT_OLD

    calls = {
        call["id"]: call
        for group in ledger["groups"]
        for call in (group.get("assistant_message") or {}).get("tool_calls") or []
    }
    outside = calls["call_g"]
    assert outside["name"] == "memory_update"
    assert outside["arguments"]["memory_id"] == about["memory_id"]
    assert outside["arguments"]["reason"] == "the user named the palette"
    assert "withheld" in outside["arguments"]["content"]
    assert calls["call_p"]["arguments"]["content"] == PROJECT_NEW
    assert PROJECT_NEW in files["ledger.json"].decode()
    store.close()


def test_the_withheld_bundle_still_imports(tmp_path):
    store, domain, _about, _own, bundle, _view, _files = _shared_session(tmp_path)
    imported = domain.session_import(bundle["data"])
    assert imported["view_only"] is True
    groups = store.list_action_groups(imported["root_frame_id"])
    assert [g["kind"] for g in groups].count("native_tools") == 3
    store.close()
