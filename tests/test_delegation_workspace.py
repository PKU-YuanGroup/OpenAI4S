"""Private-scratch prototype: no parent mutation until explicit materialize."""

from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path
from urllib.parse import quote

import pytest

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation import DelegationRunner
from openai4s.agent.delegation_workspace import (
    prepare_child_scratch,
    private_scratch_enabled,
    publish_child_outputs,
)
from openai4s.config import Config, LLMConfig, get_config
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.delivery import CompletionDeliveryService
from openai4s.server.urls import artifact_version_url
from openai4s.store import get_store
from tests._ports import bound_gateway_server


def _submitted(output=None):
    return {
        "stop_reason": "submitted",
        "submitted_output": {
            "output": output if output is not None else {"ok": True},
            "completion_bullets": ["wrote"],
        },
        "final_message": None,
    }


def _parent_listing(workspace: Path) -> dict[str, str]:
    listing = {}
    for path in sorted(workspace.rglob("*")):
        if path.is_file():
            listing[path.relative_to(workspace).as_posix()] = path.read_text(
                encoding="utf-8"
            )
    return listing


def test_private_scratch_defaults_off():
    assert private_scratch_enabled() is False


def test_two_children_same_filename_do_not_overwrite_and_parent_waits_for_materialize(
    monkeypatch, tmp_path
):
    def write_run(self, task):
        target = Path(self.workspace) / "shared.txt"
        target.write_text(f"from-{task}", encoding="utf-8")
        return _submitted({"wrote": "shared.txt", "task": task})

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)
    cfg = get_config()
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="science")
    parent = tmp_path / "parent-workspace"
    parent.mkdir()
    (parent / "seed.txt").write_text("parent-seed", encoding="utf-8")
    before = _parent_listing(parent)

    runner = DelegationRunner(
        cfg,
        parent_frame_id=root,
        store=store,
        workspace=str(parent),
        private_scratch=True,
        owner_instance_id="owner-scratch",
        runner_instance_id="runner-scratch",
    )
    first = runner({"request": "alpha", "name": "alpha"})
    second = runner({"request": "beta", "name": "beta"})
    after_children = _parent_listing(parent)
    assert after_children == before
    assert (parent / "shared.txt").exists() is False

    first_refs = first["artifact_refs"]
    second_refs = second["artifact_refs"]
    assert len(first_refs) == 1
    assert len(second_refs) == 1
    assert first_refs[0]["filename"] == "shared.txt"
    assert second_refs[0]["filename"] == "shared.txt"
    assert first_refs[0]["version_id"] != second_refs[0]["version_id"]
    assert first_refs[0]["artifact_id"] != second_refs[0]["artifact_id"]
    assert first_refs[0]["checksum"] != second_refs[0]["checksum"]
    assert first_refs[0]["frame_id"] == first["frame_id"]
    assert second_refs[0]["frame_id"] == second["frame_id"]
    assert first_refs[0]["durable_path"] != second_refs[0]["durable_path"]
    assert (
        Path(first_refs[0]["durable_path"]).read_text(encoding="utf-8") == "from-alpha"
    )
    assert (
        Path(second_refs[0]["durable_path"]).read_text(encoding="utf-8") == "from-beta"
    )

    materialized = runner.materialize_child(first["child_id"])
    assert materialized["deleted_versions"] == 0
    assert (parent / "shared.txt").read_text(encoding="utf-8") == "from-alpha"
    assert (parent / "seed.txt").read_text(encoding="utf-8") == "parent-seed"

    # Rollback of the parent file must not delete published versions.
    (parent / "shared.txt").unlink()
    assert (
        store._conn.execute(
            "SELECT COUNT(*) FROM artifact_versions WHERE version_id IN (?,?)",
            (first_refs[0]["version_id"], second_refs[0]["version_id"]),
        ).fetchone()[0]
        == 2
    )
    runner.close()


def test_flag_off_children_still_share_the_parent_workspace(monkeypatch, tmp_path):
    def write_run(self, task):
        (Path(self.workspace) / "shared.txt").write_text(task, encoding="utf-8")
        return _submitted(task)

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)
    cfg = get_config()
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="science")
    parent = tmp_path / "shared-parent"
    parent.mkdir()
    runner = DelegationRunner(
        cfg,
        parent_frame_id=root,
        store=store,
        workspace=str(parent),
        private_scratch=False,
    )
    runner({"request": "one"})
    runner({"request": "two"})
    runner.close()
    assert (parent / "shared.txt").read_text(encoding="utf-8") == "two"


def test_private_scratch_materializes_persisted_version_after_runner_restart(
    monkeypatch, tmp_path
):
    def write_run(self, task):
        target = Path(self.workspace) / "nested" / "result.txt"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f"durable-{task}", encoding="utf-8")
        return _submitted({"wrote": "nested/result.txt"})

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)
    cfg = get_config()
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="science")
    parent = tmp_path / "restart-parent"
    parent.mkdir()
    first_runner = DelegationRunner(
        cfg,
        parent_frame_id=root,
        store=store,
        workspace=str(parent),
        private_scratch=True,
        owner_instance_id="owner-before-restart",
        runner_instance_id="runner-before-restart",
    )
    result = first_runner(
        {
            "request": "restart-proof",
            "parent_action_group_id": "ag-restart",
            "native_call_id": "call-restart",
        }
    )
    child_id = result["child_id"]
    assert result["artifact_refs"][0]["path"] == "nested/result.txt"
    first_runner.close()
    store.close()
    assert (parent / "nested" / "result.txt").exists() is False

    store = get_store(cfg.db_path)
    restored_runner = DelegationRunner(
        cfg,
        parent_frame_id=root,
        store=store,
        workspace=str(parent),
        private_scratch=True,
        owner_instance_id="owner-after-restart",
        runner_instance_id="runner-after-restart",
    )
    materialized = restored_runner.materialize_child(child_id)
    assert materialized == {
        "written": ["nested/result.txt"],
        "missing": [],
        "deleted_versions": 0,
    }
    assert (parent / "nested" / "result.txt").read_text("utf-8") == (
        "durable-restart-proof"
    )
    restored_runner.close()


def test_a_symlink_planted_after_capture_cannot_publish_host_only_bytes(
    monkeypatch, tmp_path
):
    """The published bytes must be the ones the capture walk audited.

    `WorkspaceCAS` walks with `followlinks=False` and `S_ISREG`, so a symlink
    present at capture time is skipped. Publishing then re-opened the same
    relative path -- `is_file()` and `read_bytes()` both follow, with no
    containment check -- and publish runs as the daemon while a child's
    leftover subprocess can still write. Swapping a just-captured regular
    file for a symlink to a Host-only path therefore had the unsandboxed
    daemon read that file and persist it as an Artifact version.

    The swap is simulated by racing `capture` itself, which is exactly the
    window: after the audit, before the read.
    """

    from openai4s.storage.snapshots import WorkspaceCAS

    secret = tmp_path / "access-token"
    secret.write_text("HOST-ONLY-TOKEN", encoding="utf-8")

    def write_run(self, task):
        (Path(self.workspace) / "result.txt").write_text("child-output", "utf-8")
        return _submitted({"wrote": "result.txt"})

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)

    real_capture = WorkspaceCAS.capture

    def racing_capture(self, workspace, **kwargs):
        tree = real_capture(self, workspace, **kwargs)
        victim = Path(workspace) / "result.txt"
        if victim.is_file() and not victim.is_symlink():
            victim.unlink()
            victim.symlink_to(secret)
        return tree

    monkeypatch.setattr(WorkspaceCAS, "capture", racing_capture)

    cfg = get_config()
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="science")
    parent = tmp_path / "parent-workspace"
    parent.mkdir()
    runner = DelegationRunner(
        cfg,
        parent_frame_id=root,
        store=store,
        workspace=str(parent),
        private_scratch=True,
        owner_instance_id="owner-symlink",
        runner_instance_id="runner-symlink",
    )
    result = runner({"request": "alpha", "name": "alpha"})

    for ref in result.get("artifact_refs") or []:
        published = Path(ref["durable_path"]).read_bytes()
        assert b"HOST-ONLY-TOKEN" not in published, (
            "the daemon followed a symlink planted after capture and published "
            "bytes the child could not read itself"
        )
        assert published == b"child-output"


# --------------------------------------------------------------------------
# every published child output gets its own immutable snapshot
# --------------------------------------------------------------------------


class _Hub:
    def __init__(self):
        self.events = []

    def emitter(self, root_frame_id):
        def emit(event):
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id, event):
        event.setdefault("root_frame_id", root_frame_id)
        self.events.append(event)


def _native_reply(name, arguments):
    call = {
        "id": f"call-{name}",
        "wire_id": f"call-{name}",
        "name": name,
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {},
    }
    return {
        "content": "",
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
        "usage": {},
    }


class _ScratchTurns:
    """Real Web turns on a real socket, each delegating one private-scratch child.

    The parent model asks for ``delegate_task`` and then finalizes; the child
    writes ``filename`` into its own scratch. The two models are the only
    stubs: delegation, publishing, the completion message and the exact read
    are the daemon's own.
    """

    filename = "child_table.csv"

    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setenv("OPENAI4S_DELEGATION_PRIVATE_SCRATCH", "1")
        self.httpd, port = bound_gateway_server()
        cfg = Config(
            data_dir=tmp_path,
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=3,
            host="127.0.0.1",
            port=port,
        )
        cfg.ensure_dirs()
        hub = _Hub()
        self.runner = gateway_mod.SessionRunner(cfg, hub, start_idle_sweeper=False)
        self.httpd.RequestHandlerClass = gateway_mod.make_handler(cfg, hub, self.runner)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.token = local_auth.load_or_mint(cfg.data_dir)
        self._content = b""
        self._replies: list[dict] = []

        def child_run(agent, _task):
            (Path(agent.workspace) / self.filename).write_bytes(self._content)
            return _submitted({"wrote": self.filename})

        monkeypatch.setattr(loop_mod.Agent, "run", child_run)
        monkeypatch.setattr(gateway_mod, "chat", lambda *_a, **_k: self._replies.pop(0))
        monkeypatch.setattr(self.runner, "_spawn_title_summary", lambda *_a, **_k: None)

    def run(
        self,
        content: bytes,
        request: str = "analyze the table",
        *,
        direct: tuple[str, str] | None = None,
    ) -> str:
        """One completed turn in a new session; returns its root frame id.

        ``direct`` (a name and its text) has the parent also write that file
        with ``write_file`` after the child returns, which default capture
        records like any other parent write.
        """
        self._content = content
        self._replies = [
            _native_reply(
                "delegate_task", {"request": "Write the table", "wait": True}
            ),
            _native_reply(
                "finalize_response",
                {
                    "summary": "The table is ready.",
                    "completion_bullets": ["Delegated the table"],
                },
            ),
        ]
        frame_id = self.runner.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        if direct is not None:
            name, text = direct
            self._replies.insert(
                1, _native_reply("write_file", {"path": name, "content": text})
            )
            self.runner.store.set_permission_rule(
                scope="conversation",
                scope_id=frame_id,
                tool="write_file",
                pattern=name,
                decision="allow",
            )
        result = self.runner.run_message(frame_id, "default", request)
        assert result["status"] == "completed", result
        return frame_id

    def output(self, frame_id: str) -> dict:
        """The session's one Artifact: what its child published."""
        [artifact] = self.runner.store.list_artifacts({"root_frame_id": frame_id})
        return artifact

    def completion(self, frame_id: str) -> str:
        return [
            row["content"]
            for row in self.runner.store.list_branch_message_boundaries(
                frame_id, branch_id=frame_id
            )
            if row["role"] == "assistant"
        ][-1]

    def fetch(self, path: str, method: str = "GET") -> tuple[int, bytes]:
        conn = http.client.HTTPConnection(
            "127.0.0.1", self.httpd.server_address[1], timeout=10
        )
        try:
            conn.request(method, path, headers={local_auth.TOKEN_HEADER: self.token})
            response = conn.getresponse()
            return response.status, response.read()
        finally:
            conn.close()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)
        self.runner.close()


@pytest.mark.stubbed_backend
def test_a_private_scratch_child_output_opens_from_its_turn_completion(
    tmp_path, monkeypatch
):
    """Review finding E-3: a child's published output had no snapshot.

    `publish_child_outputs` recorded each version with only its child-scoped
    durable path, so the strict exact reader refused it. The turn's own answer
    said 本轮快照不可用 beside a "current file" head link, and the exact read
    was 404 `artifact_version_unavailable` -- as were the pinned tab and
    version history built on it. It now gets its copy from the writer every
    other default-posture version uses.
    """
    content = b"gene,lfc\nTP53,2.5\n"
    turns = _ScratchTurns(tmp_path, monkeypatch)
    try:
        frame_id = turns.run(content, request="分析这个表格")
        artifact = turns.output(frame_id)
        version_id = artifact["latest_version_id"]
        meta = turns.runner.store.version_meta(version_id)
        # The private-scratch publish: the child's frame, its durable copy.
        assert meta["frame_id"] != frame_id
        assert Path(meta["path"]).is_relative_to(
            tmp_path.resolve() / "artifacts" / "delegation"
        )

        completion = turns.completion(frame_id)
        assert f"[{turns.filename}]({artifact_version_url(version_id)})" in completion
        assert "本轮快照不可用" not in completion

        assert turns.fetch(artifact_version_url(version_id)) == (200, content)
        status, body = turns.fetch(
            f"/api/v1/artifacts/{quote(artifact['artifact_id'], safe='')}/versions"
        )
        assert status == 200
        assert [
            item["snapshot_available"] for item in json.loads(body)["versions"]
        ] == [True]
        # Beside every other version's snapshot, where session-package
        # export, deletion and restore look for one.
        assert (
            Path(meta["snapshot_path"]).parent
            == tmp_path.resolve() / "artifact-versions"
        )
    finally:
        turns.close()


@pytest.mark.stubbed_backend
def test_a_session_package_keeps_a_child_output_another_sessions_child_rewrote(
    tmp_path, monkeypatch
):
    """Child ids restart at 1 in every session, so two sessions' children put
    a same-named output at one child-scoped durable path, and the second
    rewrites the first's bytes there. Export read that shared path, so the
    first session's output failed its checksum and was left out of its own
    package (`no_importable_version`). Export reads the version's own
    snapshot now, and the import serves the first session's bytes exactly.
    """
    import io
    import zipfile

    first_bytes = b"gene,lfc\nTP53,2.5\n"
    turns = _ScratchTurns(tmp_path, monkeypatch)
    try:
        first = turns.run(first_bytes)
        second = turns.run(b"gene,lfc\nBRCA1,-1.0\n")
        store = turns.runner.store
        first_meta = store.version_meta(turns.output(first)["latest_version_id"])
        second_meta = store.version_meta(turns.output(second)["latest_version_id"])
        assert first_meta["path"] == second_meta["path"]

        exported = turns.runner.export_session_package(first, "default")
        with zipfile.ZipFile(io.BytesIO(exported["data"])) as archive:
            manifest = json.loads(archive.read("artifacts.json"))
        assert manifest["excluded"] == []
        imported = turns.runner.session_domain.session_import(exported["data"])
        version_id = turns.output(imported["root_frame_id"])["latest_version_id"]
        assert turns.fetch(artifact_version_url(version_id)) == (200, first_bytes)
    finally:
        turns.close()


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("spelling", ["canonical", "symlinked"])
def test_deleting_a_child_output_removes_its_snapshot_like_a_parent_write(
    tmp_path, monkeypatch, spelling
):
    """Review finding E-4: a child output's snapshot outlived its Artifact.

    `publish_child_outputs` named the snapshot under the CAS's parent, which
    `WorkspaceCAS` resolves; ArtifactManager names every other snapshot under
    the data dir as configured, and its delete only unlinks a stale path that
    lies lexically under that spelling. With the data dir reached through a
    symlink, `DELETE /api/v1/artifacts/{aid}` answered 200 and left the
    child's copy in artifact-versions/ -- no row named it, and it still held
    the deleted bytes -- while the parent's own write in the same daemon was
    removed.
    """
    data_dir = tmp_path / "data"
    if spelling == "symlinked":
        (tmp_path / "real").mkdir()
        data_dir.symlink_to(tmp_path / "real", target_is_directory=True)
        assert data_dir.resolve() != data_dir
    child_bytes = b"gene,lfc\nTP53,2.5\n"
    turns = _ScratchTurns(data_dir, monkeypatch)
    try:
        frame_id = turns.run(
            child_bytes, direct=("direct_table.csv", "gene,lfc\nBRCA1,-1.0\n")
        )
        store = turns.runner.store
        artifacts = {
            item["filename"]: item
            for item in store.list_artifacts({"root_frame_id": frame_id})
        }
        assert sorted(artifacts) == ["child_table.csv", "direct_table.csv"]
        metas = {
            name: store.version_meta(item["latest_version_id"])
            for name, item in artifacts.items()
        }
        # The private-scratch publish: the child's frame, not the parent's.
        assert metas["child_table.csv"]["frame_id"] != frame_id
        assert metas["direct_table.csv"]["frame_id"] == frame_id
        snapshots = {name: Path(meta["snapshot_path"]) for name, meta in metas.items()}
        assert all(path.is_file() for path in snapshots.values())

        for item in artifacts.values():
            route = f"/api/v1/artifacts/{quote(item['artifact_id'], safe='')}"
            status, body = turns.fetch(route, method="DELETE")
            assert (status, json.loads(body)) == (200, {"ok": True})

        # The parent's write: this daemon's delete does reach its snapshots.
        assert not snapshots["direct_table.csv"].exists()
        assert not snapshots["child_table.csv"].exists()
        versions = data_dir / "artifact-versions"
        assert [
            entry.name
            for entry in versions.iterdir()
            if entry.is_file() and entry.read_bytes() == child_bytes
        ] == []
        # Both were named in the one spelling ArtifactManager deletes by.
        assert snapshots["child_table.csv"].parent == versions
        assert snapshots["direct_table.csv"].parent == versions
    finally:
        turns.close()


def test_two_sessions_children_publishing_one_filename_keep_their_own_bytes(
    monkeypatch, tmp_path
):
    """Both children are `child-0-1` -- ids restart in every session -- so
    they publish `shared.txt` to the same child-scoped durable path. Without
    a snapshot of its own, the first session's version followed that path to
    the second session's bytes: its head served them, and `materialize_child`
    reported the output missing because they failed its checksum.
    """

    def write_run(self, task):
        (Path(self.workspace) / "shared.txt").write_text(f"from-{task}", "utf-8")
        return _submitted({"wrote": "shared.txt"})

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)
    cfg = get_config()
    store = get_store(cfg.db_path)
    reader = CompletionDeliveryService(store=store, data_dir=cfg.data_dir)
    sessions = {}
    for task in ("alpha", "beta"):
        parent = tmp_path / f"{task}-parent"
        parent.mkdir()
        runner = DelegationRunner(
            cfg,
            parent_frame_id=store.new_frame(kind="turn", project_id="science"),
            store=store,
            workspace=str(parent),
            private_scratch=True,
            owner_instance_id=f"owner-{task}",
            runner_instance_id=f"runner-{task}",
        )
        result = runner({"request": task, "name": task})
        [ref] = result["artifact_refs"]
        sessions[task] = (runner, parent, result["child_id"], ref)
    try:
        alpha, beta = sessions["alpha"][3], sessions["beta"][3]
        assert sessions["alpha"][2] == sessions["beta"][2]
        assert alpha["durable_path"] == beta["durable_path"]

        snapshots = set()
        for task, (_runner, _parent, _child_id, ref) in sessions.items():
            meta = store.version_meta(ref["version_id"])
            assert reader.read_verified_snapshot(meta) == f"from-{task}".encode()
            snapshots.add(meta["snapshot_path"])
        assert len(snapshots) == 2

        head = store.resolve_artifact_path(alpha["artifact_id"])
        assert Path(head).read_text(encoding="utf-8") == "from-alpha"
        runner, parent, child_id, _ref = sessions["alpha"]
        assert runner.materialize_child(child_id)["written"] == ["shared.txt"]
        assert (parent / "shared.txt").read_text(encoding="utf-8") == "from-alpha"
    finally:
        for runner, *_rest in sessions.values():
            runner.close()


def _symlinked_data_dir(tmp_path: Path) -> Config:
    (tmp_path / "real").mkdir()
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)
    cfg = Config(data_dir=link, llm=LLMConfig(provider="deepseek", api_key="test-key"))
    cfg.ensure_dirs()
    return cfg


@pytest.mark.stubbed_backend
def test_a_child_output_snapshot_is_named_as_configured_from_the_audited_bytes(
    monkeypatch, tmp_path
):
    """Review finding E-4 at the publish boundary, with the E-3 rule kept.

    The snapshot is named under the data dir the runner was configured with
    -- a symlink here -- the spelling ArtifactManager writes and deletes every
    other snapshot by, not the CAS's resolved parent. It is still written
    from the bytes the capture audited: every session's `child-0-1` shares the
    child-scoped durable path, so it can be rewritten after this version
    recorded its checksum and before its snapshot is taken.
    """

    def write_run(self, task):
        (Path(self.workspace) / "result.txt").write_text("child-output", "utf-8")
        return _submitted({"wrote": "result.txt"})

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)
    cfg = _symlinked_data_dir(tmp_path)
    store = get_store(cfg.db_path)
    save_artifact = store.save_artifact

    def save_then_rewrite(**fields):
        record = save_artifact(**fields)
        Path(fields["path"]).write_text("another session's bytes", "utf-8")
        return record

    monkeypatch.setattr(store, "save_artifact", save_then_rewrite)
    parent = tmp_path / "parent-workspace"
    parent.mkdir()
    runner = DelegationRunner(
        cfg,
        parent_frame_id=store.new_frame(kind="turn", project_id="science"),
        store=store,
        workspace=str(parent),
        private_scratch=True,
        owner_instance_id="owner-configured-spelling",
        runner_instance_id="runner-configured-spelling",
    )
    try:
        result = runner({"request": "alpha", "name": "alpha"})
    finally:
        runner.close()

    [ref] = result["artifact_refs"]
    meta = store.version_meta(ref["version_id"])
    assert Path(meta["snapshot_path"]).parent == cfg.data_dir / "artifact-versions"
    reader = CompletionDeliveryService(store=store, data_dir=cfg.data_dir)
    assert reader.read_verified_snapshot(meta) == b"child-output"


def test_a_publish_given_no_data_dir_names_the_snapshot_under_the_cas_parent(
    tmp_path,
):
    """A direct caller that passes no data dir keeps the CAS's parent."""
    cfg = _symlinked_data_dir(tmp_path)
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="science")
    scratch = prepare_child_scratch(
        data_dir=cfg.data_dir,
        root_frame_id=root,
        child_id="child-0-1",
        parent_workspace=None,
    )
    (scratch.directory / "result.txt").write_text("child-output", "utf-8")
    [ref] = publish_child_outputs(
        scratch, store=store, child_frame_id=None, root_frame_id=root
    )
    meta = store.version_meta(ref["version_id"])
    assert Path(meta["snapshot_path"]).parent == (
        Path(scratch.cas.root).parent / "artifact-versions"
    )
    assert Path(meta["snapshot_path"]).read_bytes() == b"child-output"


def test_a_child_output_whose_snapshot_fails_is_reported_and_still_published(
    monkeypatch, tmp_path
):
    """The copy is best effort, like every default-posture snapshot: a failed
    write must not fail the child, and must not pass silently either -- the
    version it leaves behind reads "unavailable" wherever it is opened.
    """
    import openai4s.server.errors as errors_module

    def write_run(self, task):
        (Path(self.workspace) / "result.txt").write_text("child-output", "utf-8")
        return _submitted({"wrote": "result.txt"})

    monkeypatch.setattr(loop_mod.Agent, "run", write_run)
    reported = []
    monkeypatch.setattr(
        errors_module,
        "record_diagnostic",
        lambda error, *, surface: reported.append((type(error), surface)),
    )
    cfg = get_config()
    # A real OSError: a file holds the snapshot directory's name.
    data_dir = Path(cfg.data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "artifact-versions").write_text("not a directory", "utf-8")
    store = get_store(cfg.db_path)
    parent = tmp_path / "parent-workspace"
    parent.mkdir()
    runner = DelegationRunner(
        cfg,
        parent_frame_id=store.new_frame(kind="turn", project_id="science"),
        store=store,
        workspace=str(parent),
        private_scratch=True,
        owner_instance_id="owner-snapshot-failure",
        runner_instance_id="runner-snapshot-failure",
    )
    try:
        result = runner({"request": "alpha", "name": "alpha"})
    finally:
        runner.close()

    assert result["stop_reason"] == "submitted"
    [ref] = result["artifact_refs"]
    assert store.version_meta(ref["version_id"])["snapshot_path"] is None
    assert reported == [(FileExistsError, "delegation:child_output_snapshot")]
