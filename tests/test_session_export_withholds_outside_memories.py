"""Item 2: a session package leaves out the text of memories from other projects.

R1-MEM-14 took that text out of a share; the session package export
(`GET /frames/{fid}/session/export`) still carried it. Traced on a session
that read a global "about you" memory and corrected it: the package held the
memory's old and new text in `ledger.json` (the search result, the update
call), in `runtime/activity.json` (the memory step's before, after, undo and
summary), in `runtime/host_calls.json` (the update's arguments preview) and in
`session.json` (the user message's applied-memory preview).

By default the export now leaves that text out as the share does: each record
keeps its keys and its memory id, and says the text was withheld. The
project's own memories are kept as they were. `?memories=all` (the workbench's
"with all memories" item) keeps every memory's text, as the package did
before, and a default package still imports.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile

from openai4s.agent.ledger import RuntimeActionLedger
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import build_dispatcher
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.session_domain import SessionDomainService
from openai4s.server.share_projection import (
    WITHHELD_MEMORY,
    withhold_outside_memories,
)
from openai4s.store import get_store
from tests.test_r1_mem_share_withholds_outside_memories import (
    ABOUT_YOU,
    ABOUT_YOU_NEW,
    PROJECT_NEW,
    PROJECT_OLD,
    _call,
    _tool_result,
    _workspace_factory,
)

OTHER_PROJECT = "OTHERPROJ-9Z: the other study's cohort is 41 patients."
#: Words only the memories from outside the session's project hold.
OUTSIDE = ("ABOUTYOU-7Q", "Okafor", "GLOBALNEW-3K", "Okabe-Ito", "OTHERPROJ-9Z")


def _step_sink(store, frame_id):
    """What the gateway's step sink stores, so the memory steps are recorded."""

    def sink(event):
        if event.get("phase") == "begin":
            store.add_step(
                step_id=event["step_id"],
                frame_id=frame_id,
                kind=event.get("kind"),
                title=event.get("title"),
                input=event.get("input"),
            )
        else:
            store.update_step(
                event["step_id"],
                status=event.get("status"),
                output=event.get("output"),
                summary=event.get("summary"),
            )

    return sink


def _session(store, tmp_path):
    store.create_project(name="Heart study", project_id="heart")
    store.create_project(name="Other study", project_id="other")
    about = store.add_memory(content=ABOUT_YOU, block="user", project_id="global")
    own = store.add_memory(content=PROJECT_OLD, block="project", project_id="heart")
    other = store.add_memory(content=OTHER_PROJECT, block="fact", project_id="other")
    root = store.new_frame(project_id="heart", kind="turn", status="ready")
    cfg = Config(data_dir=tmp_path)
    dispatcher = build_dispatcher(cfg, frame_id=root, workspace=tmp_path / "ws")
    dispatcher.on_step = _step_sink(store, root)
    ledger = RuntimeActionLedger(store, root, "turn-1", provider="ark", model="m")
    ledger.append_user({"role": "user", "content": "Use a palette I can read."})
    # What a turn records on the user message: the memories its prompt applied.
    store.add_message(
        root_frame_id=root,
        role="user",
        content="Use a palette I can read.",
        metadata={
            "memories": [
                {
                    "memory_id": about["memory_id"],
                    "block": "user",
                    "preview": ABOUT_YOU,
                },
                {
                    "memory_id": own["memory_id"],
                    "block": "project",
                    "preview": PROJECT_OLD,
                },
                {
                    "memory_id": other["memory_id"],
                    "block": "fact",
                    "preview": OTHER_PROJECT,
                },
            ]
        },
    )
    found = _call(
        ledger,
        dispatcher,
        "call_s",
        "memory_search",
        {"query": "palette"},
        wire="openai",
    )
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
    # A sub-agent of the session searched too; its ledger rides in
    # `runtime/frames.json`.
    child = store.new_frame(
        parent_id=root, project_id="heart", kind="delegate", depth=1, status="done"
    )
    helper = build_dispatcher(cfg, frame_id=child, workspace=tmp_path / "ws-child")
    child_ledger = RuntimeActionLedger(
        store, child, "turn-c", provider="ark", model="m"
    )
    child_ledger.append_user({"role": "user", "content": "Find the palette rules."})
    found = _call(
        child_ledger,
        helper,
        "call_c",
        "memory_search",
        {"query": "palette"},
        wire="openai",
    )
    assert ABOUT_YOU_NEW in found and PROJECT_NEW in found
    return root, about, own, other


def _files(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _exported(tmp_path, **options):
    store = get_store(Config(data_dir=tmp_path).db_path)
    root, about, own, other = _session(store, tmp_path)
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=_workspace_factory(tmp_path)
    )
    package = domain.session_export(root, **options)
    return store, domain, package, _files(package["data"]), about, own


def _found(files: dict[str, bytes], words) -> dict[str, list[str]]:
    hits = {}
    for name, data in files.items():
        text = data.decode("utf-8", "replace")
        named = [word for word in words if word in text]
        if named:
            hits[name] = named
    return hits


def test_a_default_package_carries_no_text_of_a_memory_outside_the_project(tmp_path):
    store, _domain, _package, files, _about, _own = _exported(tmp_path)

    assert _found(files, OUTSIDE) == {}
    # The project's own memory is shown as it was, wherever it was.
    own_text = _found(files, ("PROJECTOLD-5M", "PROJECTNEW-8T"))
    for name in (
        "ledger.json",
        "session.json",
        "runtime/activity.json",
        "runtime/host_calls.json",
        "runtime/frames.json",
    ):
        assert name in own_text, name
    store.close()


def test_each_record_keeps_its_memory_id_and_says_the_text_was_withheld(tmp_path):
    store, _domain, _package, files, about, own = _exported(tmp_path)

    session = json.loads(files["session.json"])
    applied = {
        item["memory_id"]: item
        for message in session["messages"]
        for item in (message.get("metadata") or {}).get("memories") or []
    }
    assert applied[about["memory_id"]] == {
        "memory_id": about["memory_id"],
        "block": "user",
        "preview": WITHHELD_MEMORY,
    }
    assert applied[own["memory_id"]]["preview"] == PROJECT_OLD

    steps = {
        step["input"]["memory_id"]: step
        for frame in json.loads(files["runtime/activity.json"])["frames"]
        for step in frame["steps"]
        if step["kind"] == "memory"
    }
    outside = steps[about["memory_id"]]
    change = outside["output"]["memory"]
    assert outside["summary"] == WITHHELD_MEMORY
    assert change["before"] == {"block": "user", "content": WITHHELD_MEMORY}
    assert change["after"] == {"block": "user", "content": WITHHELD_MEMORY}
    # No undo: it put the withheld line back as the memory's words.
    assert change["undo"] is None
    assert change["reason"] == "the user named the palette"
    assert steps[own["memory_id"]]["summary"] == PROJECT_NEW
    own_change = steps[own["memory_id"]]["output"]["memory"]
    assert own_change["before"]["content"] == PROJECT_OLD
    assert own_change["undo"]["method"] == "PATCH"
    assert own_change["undo"]["body"] == {"content": PROJECT_OLD, "block": "project"}

    calls = json.loads(files["runtime/host_calls.json"])["calls"]
    updates = {
        json.loads(call["args_preview"])[0]["memory_id"]: json.loads(
            call["args_preview"]
        )[0]
        for call in calls
        if call["method"] == "memory_update"
    }
    assert updates[about["memory_id"]]["content"] == WITHHELD_MEMORY
    assert updates[about["memory_id"]]["reason"] == "the user named the palette"
    assert updates[own["memory_id"]]["content"] == PROJECT_NEW
    store.close()


def test_all_memories_keeps_the_text_as_the_package_did_before(tmp_path):
    store, _domain, _package, files, _about, _own = _exported(
        tmp_path, include_all_memories=True
    )

    hits = _found(files, OUTSIDE)
    for name in (
        "ledger.json",
        "session.json",
        "runtime/activity.json",
        "runtime/host_calls.json",
        "runtime/frames.json",
    ):
        assert name in hits, name
    assert "OTHERPROJ-9Z" in hits["session.json"]
    assert WITHHELD_MEMORY not in b"".join(files.values()).decode("utf-8", "replace")
    # memory.json is the project's own memories either way.
    memories = json.loads(files["memory.json"])["memories"]
    assert {item["project_id"] for item in memories} == {"heart"}
    store.close()


def test_a_default_package_still_imports(tmp_path):
    store, domain, package, _files_, _about, _own = _exported(tmp_path)

    imported = domain.session_import(package["data"])

    assert imported["view_only"] is True
    new_root = imported["root_frame_id"]
    groups = store.list_action_groups(new_root)
    assert [g["kind"] for g in groups].count("native_tools") == 3
    texts = json.dumps(
        [store.list_messages(new_root), groups], ensure_ascii=False, default=str
    )
    assert WITHHELD_MEMORY in texts and "PROJECTNEW-8T" in texts
    assert not [word for word in OUTSIDE if word in texts]
    store.close()


def test_an_imported_memory_step_offers_no_undo(tmp_path):
    """The memory ids an imported memory step names are the exporting
    installation's: imported back into it, the step's Undo changed that
    memory from the view-only copy. The import keeps what changed and drops
    the undo, from a package that kept every memory's text as well."""

    store, domain, package, files, about, own = _exported(
        tmp_path, include_all_memories=True
    )
    exported = {
        step["input"]["memory_id"]: step["output"]["memory"]
        for frame in json.loads(files["runtime/activity.json"])["frames"]
        for step in frame["steps"]
        if step["kind"] == "memory"
    }
    assert exported[about["memory_id"]]["undo"]["body"]["content"] == ABOUT_YOU

    imported = domain.session_import(package["data"])

    changes = {
        step["input"]["memory_id"]: step["output"]["memory"]
        for step in store.list_steps(imported["root_frame_id"])
        if step["kind"] == "memory"
    }
    assert set(changes) == {about["memory_id"], own["memory_id"]}
    for memory_id, change in changes.items():
        assert change == {**exported[memory_id], "undo": None}
    store.close()


# --- a checkpoint's memory snapshot ----------------------------------------------

MOVED = "MOVEDAWAY-4P: the cohort list lives in the other study's folder."
DELETED = "DELETEDMEM-2X: the old pipeline used STAR 2.7."


def test_a_checkpoint_keeps_no_text_of_a_memory_since_moved_or_deleted(tmp_path):
    """A checkpoint's state holds the text of every memory the project had
    then. In `snapshots.json` a default package carried the text of one moved
    to another project since and of one deleted since. Their entries keep
    their ids with the text withheld, the state's digest is the digest of
    what the package carries, and the package still imports."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="Heart study", project_id="heart")
    store.create_project(name="Other study", project_id="other")
    moved = store.add_memory(content=MOVED, block="fact", project_id="heart")
    gone = store.add_memory(content=DELETED, block="fact", project_id="heart")
    own = store.add_memory(content=PROJECT_OLD, block="project", project_id="heart")
    root = store.new_frame(project_id="heart", kind="turn", status="ready")
    store.add_message(root_frame_id=root, role="user", content="hello")
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=_workspace_factory(tmp_path)
    )
    domain.create_checkpoint(root, reason="test")
    store.memories.move(moved["memory_id"], "heart", to_project_id="other")
    assert store.delete_memory(gone["memory_id"], project_id="heart")

    package = domain.session_export(root)
    files = _files(package["data"])

    assert _found(files, ("MOVEDAWAY-4P", "DELETEDMEM-2X")) == {}
    (state,) = json.loads(files["snapshots.json"])["checkpoint_states"]
    entries = {item["memory_id"]: item for item in state["state"]["memory"]["entries"]}
    assert entries[moved["memory_id"]]["content"] == WITHHELD_MEMORY
    assert entries[gone["memory_id"]]["content"] == WITHHELD_MEMORY
    assert entries[own["memory_id"]]["content"] == PROJECT_OLD
    # The import reads the state against its digest.
    imported = domain.session_import(package["data"])
    (snapshot,) = store.list_checkpoint_state_snapshots(imported["root_frame_id"])
    kept = store.get_checkpoint_state_snapshot(
        snapshot["checkpoint_id"], include_state=True
    )["state"]["memory"]["entries"]
    assert sorted(item["content"] for item in kept) == sorted(
        [WITHHELD_MEMORY, WITHHELD_MEMORY, PROJECT_OLD]
    )
    every = _files(domain.session_export(root, include_all_memories=True)["data"])
    assert _found(every, ("MOVEDAWAY-4P", "DELETEDMEM-2X")) == {
        "snapshots.json": ["MOVEDAWAY-4P", "DELETEDMEM-2X"]
    }
    store.close()


# --- a host call's arguments preview cut before the memory id -------------------

LONG_ABOUT = "LONGNEW-6R: " + (
    "Dr. Okafor wants every figure checked for colour-blind safety. " * 9
)
LONG_OWN = "OWNLONG-2P: " + (
    "this project's heatmaps use cividis with a grey missing-value colour. " * 8
)


def test_a_memory_change_cut_before_its_id_keeps_no_outside_wording(tmp_path):
    """A host call's arguments preview is its arguments cut at 500
    characters, in the order the model wrote them. A `memory_update` that
    gave long new wording before `memory_id` lost the id to the cut, and a
    default package kept the global memory's new wording in
    `runtime/host_calls.json`. Such a preview is withheld unless the memory
    the call is about, by the row's `memory:` key, is the project's own."""

    cfg = Config(data_dir=tmp_path)
    store = get_store(cfg.db_path)
    store.create_project(name="Heart study", project_id="heart")
    about = store.add_memory(content=ABOUT_YOU, block="user", project_id="global")
    own = store.add_memory(content=PROJECT_OLD, block="project", project_id="heart")
    root = store.new_frame(project_id="heart", kind="turn", status="ready")
    dispatcher = build_dispatcher(cfg, frame_id=root, workspace=tmp_path / "ws")
    ledger = RuntimeActionLedger(store, root, "turn-1", provider="ark", model="m")
    ledger.append_user({"role": "user", "content": "Check every figure."})
    for call_id, memory, content in (
        ("call_g", about, LONG_ABOUT),
        ("call_p", own, LONG_OWN),
    ):
        _call(
            ledger,
            dispatcher,
            call_id,
            "memory_update",
            {"content": content, "memory_id": memory["memory_id"], "reason": "fuller"},
            wire="openai",
        )
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=_workspace_factory(tmp_path)
    )

    files = _files(domain.session_export(root)["data"])

    previews = {
        tuple(call["resource_keys"]): call["args_preview"]
        for call in json.loads(files["runtime/host_calls.json"])["calls"]
        if call["method"] == "memory_update"
    }
    assert previews[(f"memory:{about['memory_id']}",)] == WITHHELD_MEMORY
    own_preview = previews[(f"memory:{own['memory_id']}",)]
    assert own_preview.startswith('[{"content": "OWNLONG-2P')
    assert own["memory_id"] not in own_preview
    assert _found(files, ("LONGNEW-6R",)) == {}
    # With no id left and no `memory:` key, no memory of the project is named.
    row = {"method": "memory_update", "args_preview": own_preview}
    assert withhold_outside_memories(row, frozenset({own["memory_id"]})) == {
        "method": "memory_update",
        "args_preview": WITHHELD_MEMORY,
    }
    every = _files(domain.session_export(root, include_all_memories=True)["data"])
    assert "LONGNEW-6R" in every["runtime/host_calls.json"].decode()
    store.close()


# --- what names no memory ------------------------------------------------------

#: A reference list: it starts with a bracket and names Snakemake's `mem_mb`.
SNAKEMAKE_REFS = (
    "[1] Koster J, Rahmann S. Snakemake. Bioinformatics 2012. "
    "SNAKEREF-9K: each rule sets mem_mb=8000 and runtime=60."
)


def test_text_naming_no_memory_id_is_kept_whole_by_default(tmp_path):
    """`mem_mb` is a word, not a memory id. A message that starts with a
    bracket and a tool result cut at its limit (so not JSON) both named it,
    and a default package replaced each whole with the withheld marker,
    in a session that has no memories at all."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="Heart study", project_id="heart")
    root = store.new_frame(project_id="heart", kind="turn", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # Each job of a Snakemake log starts with a bracketed time.
    (workspace / "snakemake.log").write_text(
        "".join(
            f"[Mon Dec  1 10:{n % 60:02d}:00 2026]\nrule align:\n    jobid: {n}\n"
            f"    resources: tmpdir=/tmp, mem_mb=8000, mem_mib=7630\nLOGLINE-{n}\n"
            for n in range(400)
        )
    )
    dispatcher = build_dispatcher(
        Config(data_dir=tmp_path), frame_id=root, workspace=workspace
    )
    ledger = RuntimeActionLedger(store, root, "turn-1", provider="ark", model="m")
    ledger.append_user({"role": "user", "content": "Why did the run stop?"})
    observation = _call(
        ledger,
        dispatcher,
        "call_r",
        "read_text_file",
        {"path": "snakemake.log"},
        wire="openai",
    )
    assert observation.endswith("[truncated]")
    store.add_message(root_frame_id=root, role="assistant", content=SNAKEMAKE_REFS)
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=_workspace_factory(tmp_path)
    )

    package = domain.session_export(root)
    files = _files(package["data"])

    messages = json.loads(files["session.json"])["messages"]
    assert SNAKEMAKE_REFS in [message["content"] for message in messages]
    kept = _tool_result(json.loads(files["ledger.json"]), "call_r")
    assert kept.startswith("[Tool: read_text_file]\n[Mon Dec  1 10:00:00 2026]")
    assert "LOGLINE-1\n" in kept and "mem_mb=8000" in kept
    assert WITHHELD_MEMORY not in b"".join(files.values()).decode("utf-8", "replace")
    imported = domain.session_import(package["data"])
    texts = [m["content"] for m in store.list_messages(imported["root_frame_id"])]
    assert SNAKEMAKE_REFS in texts
    store.close()


def test_a_cut_text_naming_any_memory_id_the_store_writes_is_still_withheld(
    tmp_path,
):
    """The ids the match knows are every shape the store writes: `mem_` and
    12 hex digits (before sources were recorded), one for each source, and
    one an imported checkpoint brought. Text that cannot be read and names
    such an id from outside the project is withheld whole, as before."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="Heart study", project_id="heart")
    ids = [f"mem_{uuid.uuid4().hex[:12]}"]
    ids += [
        store.add_memory(
            content=f"note by {source}", project_id="heart", source=source
        )["memory_id"]
        for source in ("user", "agent", "auto")
    ]
    root = store.new_frame(project_id="heart", kind="turn", status="ready")
    store.add_message(root_frame_id=root, role="user", content="hello")
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=_workspace_factory(tmp_path)
    )
    domain.create_checkpoint(root, reason="test")
    imported = domain.session_import(domain.session_export(root)["data"])
    (snapshot,) = store.list_checkpoint_state_snapshots(imported["root_frame_id"])
    entries = store.get_checkpoint_state_snapshot(
        snapshot["checkpoint_id"], include_state=True
    )["state"]["memory"]["entries"]
    brought = [entry["memory_id"] for entry in entries]
    assert len(brought) == 3 and all(i.startswith("mem_i_") for i in brought)

    for memory_id in [*ids, *brought]:
        # A host call's arguments preview is cut at 500 characters.
        cut = json.dumps([{"memory_id": memory_id, "content": "OUTSIDE-1F " * 60}])
        cut = cut[:500]
        assert withhold_outside_memories(cut, frozenset()) == WITHHELD_MEMORY
        assert withhold_outside_memories(cut, frozenset({memory_id})) == cut
    store.close()


# --- the route -----------------------------------------------------------------


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _get(runner, path):
    handler = object.__new__(gateway_mod.make_handler(runner.cfg, runner.hub, runner))
    sent: dict = {}

    def _send(code, body, ctype, extra=None, security=None):
        sent.update(code=code, body=body, ctype=ctype)

    handler._send = _send
    handler.command = "GET"
    handler.path = "/api/v1" + path
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(runner.cfg.data_dir) or "",
    }
    handler._route("GET")
    return sent


def test_the_route_leaves_the_text_out_unless_memories_all_is_asked(tmp_path):
    cfg = Config(data_dir=tmp_path, llm=LLMConfig(provider="deepseek", api_key="k"))
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        store = runner.store
        store.create_project(name="Heart study", project_id="heart")
        about = store.add_memory(content=ABOUT_YOU, block="user", project_id="global")
        root = runner.create_session("heart")
        store.add_message(
            root_frame_id=root,
            role="user",
            content="Use a palette I can read.",
            metadata={
                "memories": [
                    {
                        "memory_id": about["memory_id"],
                        "block": "user",
                        "preview": ABOUT_YOU,
                    }
                ]
            },
        )

        default = _get(runner, f"/frames/{root}/session/export")
        project = _get(runner, f"/frames/{root}/session/export?memories=project")
        every = _get(runner, f"/frames/{root}/session/export?memories=all")
        wrong = _get(runner, f"/frames/{root}/session/export?memories=everything")

        assert default["code"] == project["code"] == every["code"] == 200
        assert _found(_files(default["body"]), OUTSIDE) == {}
        assert _found(_files(project["body"]), OUTSIDE) == {}
        assert _found(_files(every["body"]), OUTSIDE) == {
            "session.json": ["ABOUTYOU-7Q", "Okafor"]
        }
        assert wrong["code"] == 400
        assert json.loads(wrong["body"])["code"] == "invalid_memories"
    finally:
        runner.close()
