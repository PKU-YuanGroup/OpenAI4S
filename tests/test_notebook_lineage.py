"""Stage 8 official Notebook path and host-side cross-language lineage."""

from __future__ import annotations

import hashlib
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig, RoadmapFeatureFlags
from openai4s.kernel.r_kernel import resolve_r_interpreter
from openai4s.server import gateway as gateway_mod
from openai4s.server import notebook_lineage
from openai4s.server.artifacts import CONTENT_FINGERPRINT_ENV, ArtifactManager
from openai4s.server.evidence_snapshot import (
    collect_turn_evidence,
    freeze_evidence_snapshot,
)
from openai4s.server.notebook_lineage import (
    MAX_VERIFIED_READ_CELL_BYTES,
    MAX_VERIFIED_READ_FILE_BYTES,
    bind_cell_lineage,
    official_notebook_enabled,
    verified_file_digest,
)
from openai4s.server.session_domain import SessionDomainService
from openai4s.storage.snapshots import WorkspaceCAS
from openai4s.store import get_store


def test_stage8_flag_makes_notebook_official_without_the_old_developer_switch():
    off = Config(roadmap_features=RoadmapFeatureFlags())
    on = Config(roadmap_features=RoadmapFeatureFlags(stage8_live_notebook_lineage=True))
    assert official_notebook_enabled(off) is False
    assert official_notebook_enabled(on) is True


def test_runtime_observation_is_the_only_production_read_set(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "table.csv").write_text("x\n", encoding="utf-8")

    class Store:
        @staticmethod
        def version_for_path(*_args, **_kwargs):
            return None

        @staticmethod
        def list_artifacts(*_args, **_kwargs):
            return []

    assert (
        bind_cell_lineage(
            Store(),
            workspace=workspace,
            artifacts=[],
            root_frame_id="root",
            project_id="project",
            producing_cell_id="cell",
            observed_reads=[],
        )
        == []
    )
    assert bind_cell_lineage(
        Store(),
        workspace=workspace,
        artifacts=[],
        root_frame_id="root",
        project_id="project",
        producing_cell_id="cell",
        observed_reads=["table.csv"],
    ) == ["table.csv"]


def _generation(store, root, language, interpreter, env_name):
    return store.create_kernel_generation(
        root_frame_id=root,
        branch_id=root,
        language=language,
        environment={
            "runtime": language,
            "interpreter": interpreter,
            "environment_name": env_name,
        },
        bootstrap={"status": "ok" if language == "python" else "not_applicable"},
        state="active",
    )


def test_r_csv_to_python_json_creates_version_lineage_and_two_env_snapshots(
    tmp_path,
):
    cfg = Config(
        data_dir=tmp_path / "data",
        roadmap_features=RoadmapFeatureFlags(stage8_live_notebook_lineage=True),
    )
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = cfg.data_dir / "ws"
    workspace.mkdir(parents=True)
    manager = ArtifactManager(
        data_dir=cfg.data_dir,
        store=store,
        workspace_for=lambda _frame: workspace,
        broadcast=lambda *_args: None,
        guess_content_type=lambda name: (
            "text/csv" if name.endswith(".csv") else "application/json"
        ),
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    session = SimpleNamespace(
        root_frame_id=root, project_id="default", workspace=workspace
    )
    _generation(store, root, "r", "/usr/bin/Rscript", "r-mini")
    _generation(store, root, "python", sys.executable, "base")

    before_r = manager.snapshot(workspace)
    (workspace / "table.csv").write_text("value\n1\n2\n", encoding="utf-8")
    r_capture = manager.capture(
        session,
        1,
        "cell-r",
        before_r,
        lambda event: None,
        language="r",
    )
    bind_cell_lineage(
        store,
        workspace=workspace,
        artifacts=r_capture.artifacts,
        root_frame_id=root,
        project_id="default",
        producing_cell_id="cell-r",
        observed_reads=[],
        before=before_r,
    )

    before_py = manager.snapshot(workspace)
    (workspace / "table.json").write_text('{"n": 2}\n', encoding="utf-8")
    py_capture = manager.capture(
        session,
        2,
        "cell-py",
        before_py,
        lambda event: None,
        language="python",
    )
    reads = bind_cell_lineage(
        store,
        workspace=workspace,
        artifacts=py_capture.artifacts,
        root_frame_id=root,
        project_id="default",
        producing_cell_id="cell-py",
        observed_reads=["table.csv"],
        before=before_py,
    )

    assert reads == ["table.csv"]
    csv_version = r_capture.artifacts[0]["version_id"]
    json_version = py_capture.artifacts[0]["version_id"]
    inputs = store.lineage_inputs(json_version)
    assert csv_version in {item["version_id"] for item in inputs}

    csv_env = store.get_env_snapshot(store.version_meta(csv_version)["env_snapshot_id"])
    json_env = store.get_env_snapshot(
        store.version_meta(json_version)["env_snapshot_id"]
    )
    assert csv_env["kind"] == "r"
    assert csv_env["interpreter"] == "/usr/bin/Rscript"
    assert json_env["kind"] == "python"
    assert json_env["interpreter"] == sys.executable
    assert csv_env["generation_id"] != json_env["generation_id"]

    snapshot = freeze_evidence_snapshot(
        {
            "identity": {
                "root_frame_id": root,
                "branch_id": root,
                "turn_id": "turn-1",
                "execution_id": "exec-1",
            },
            "user_request": "R csv then Python json",
            "candidate_answer": "table.json",
            "artifacts": [
                {
                    "artifact_id": py_capture.artifacts[0]["artifact_id"],
                    "filename": "table.json",
                    "version_id": json_version,
                    "checksum": "ab" * 32,
                    "exists": True,
                }
            ],
            "cells": [
                {
                    "cell_id": "cell-py",
                    "files_read": ["table.csv"],
                    "read_versions": [csv_version],
                }
            ],
            "lineage": [
                {
                    "input_version_id": csv_version,
                    "output_version_id": json_version,
                }
            ],
        }
    )
    refs = {item["ref_id"] for item in snapshot["evidence_refs"]}
    assert f"art:{csv_version}" in refs
    assert f"lineage:{csv_version}->{json_version}" in refs

    collected = collect_turn_evidence(
        store,
        root_frame_id=root,
        branch_id=root,
        turn_id="turn-1",
        execution_id="exec-1",
        user_request="R csv then Python json",
        candidate_answer="table.json",
    )
    collected_refs = {item["ref_id"] for item in collected["evidence_refs"]}
    assert f"lineage:{csv_version}->{json_version}" in collected_refs
    store.close()


def _data_service(cfg, store, root, workspace):
    """The real Host data service a Python Cell's provenance hooks call."""

    from openai4s.host.data import HostDataService

    resolved_workspace = workspace.resolve()

    def resolve(path, *, must_exist=False):
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = resolved_workspace / candidate
        result = candidate.resolve()
        if result != resolved_workspace and resolved_workspace not in result.parents:
            raise ValueError(f"path escapes the workspace: {path}")
        if must_exist and not result.exists():
            raise FileNotFoundError(result)
        return result

    return HostDataService(
        store=store, config=cfg, frame_id=lambda: root, resolve_path=resolve
    )


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_overwrite_of_the_read_path_links_only_with_read_time_evidence(
    tmp_path, read_time_evidence
):
    """A Cell reads table.csv and overwrites it.

    The binder alone cannot pin what was read: the path changed during the
    Cell, and a filename or a pre-Cell fingerprint does not prove the bytes
    the read saw. The read stays observed and unlinked. A Python read that
    went through the provenance hooks resolves its version *at read time* and
    the write reports it (``host.prov_resolve_path`` -> ``host.prov_record``),
    which is evidence: then the overwrite links to exactly V2.
    """

    cfg = Config(
        data_dir=tmp_path / "data",
        roadmap_features=RoadmapFeatureFlags(stage8_live_notebook_lineage=True),
    )
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = cfg.data_dir / "ws"
    workspace.mkdir(parents=True)
    manager = ArtifactManager(
        data_dir=cfg.data_dir,
        store=store,
        workspace_for=lambda _frame: workspace,
        broadcast=lambda *_args: None,
        guess_content_type=lambda _name: "text/csv",
        checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    session = SimpleNamespace(
        root_frame_id=root, project_id="default", workspace=workspace
    )
    _generation(store, root, "python", sys.executable, "base")
    (workspace / "table.csv").write_text("value\n1\n", encoding="utf-8")
    first = manager.capture(
        session, 1, "cell-1", {}, lambda event: None, language="python"
    )
    first_version = first.artifacts[0]["version_id"]

    before = manager.snapshot(workspace)
    (workspace / "table.csv").write_text("value\n1\n2\n", encoding="utf-8")
    second = manager.capture(
        session, 2, "cell-2", before, lambda event: None, language="python"
    )
    second_version = second.artifacts[0]["version_id"]

    before = manager.snapshot(workspace)
    service = _data_service(cfg, store, root, workspace)
    read_tag = service.provenance_resolve_path(str(workspace / "table.csv"))
    assert read_tag == second_version
    (workspace / "table.csv").write_text("value\n1\n2\n3\n", encoding="utf-8")
    if read_time_evidence:
        service.provenance_record(
            {
                "path": "table.csv",
                "filename": "table.csv",
                "input_version_ids": [read_tag],
                "execution_cell_id": "cell-3",
            }
        )
    third = manager.capture(
        session, 3, "cell-3", before, lambda event: None, language="python"
    )
    reads = bind_cell_lineage(
        store,
        workspace=workspace,
        artifacts=third.artifacts,
        root_frame_id=root,
        project_id="default",
        producing_cell_id="cell-3",
        observed_reads=["table.csv"],
        before=before,
    )
    third_version = third.artifacts[0]["version_id"]
    assert reads == ["table.csv"]
    assert second_version != first_version
    assert third_version not in {first_version, second_version}
    inputs = {item["version_id"] for item in store.lineage_inputs(third_version)}
    assert inputs == ({second_version} if read_time_evidence else set())
    # Never the oldest version by guess, and history keeps its own edges.
    assert store.lineage_inputs(second_version) == []
    store.close()


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None

    def has_subscriber(self, root_frame_id):
        return False

    def drop_frame(self, root_frame_id):
        return None


def test_stage8_flag_opens_repl_routes_without_the_developer_switch(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        roadmap_features=RoadmapFeatureFlags(stage8_live_notebook_lineage=True),
    )
    assert cfg.notebook_repl is False
    assert official_notebook_enabled(cfg) is True
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    hits = []
    ticket = SimpleNamespace(
        job_id="job-stage8",
        execution_id="repl-stage8",
        execution_owner={"kind": "user_repl", "id": "repl-stage8"},
        wait_result=lambda: {"cell": {"cell_index": 1}},
    )
    runner.submit_repl = lambda rfid, pid, code, **kwargs: (
        hits.append((rfid, pid, code, kwargs)) or ticket
    )
    runner.start_kernel = lambda *args, **kwargs: {"ok": True, "state": "running"}
    runner.stop_kernel = lambda *args, **kwargs: {"ok": True}
    runner.restart_kernel = lambda *args, **kwargs: {"ok": True}
    runner.set_env = lambda *args, **kwargs: {"ok": True}
    runner.interrupt_kernel = lambda *args, **kwargs: {"ok": True}

    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._body = lambda: {
        "code": "print(1)",
        "language": "python",
        "execution_id": "repl-stage8",
        "owner": {"kind": "user_repl", "id": "repl-stage8"},
    }
    handler._json = lambda value, code=200: replies.append((code, value))

    handler._api("POST", f"/frames/{fid}/kernel/execute")
    assert replies[-1][0] == 202
    assert hits and hits[0][2] == "print(1)"
    for action in ("env", "restart", "stop", "start", "interrupt"):
        handler._api("POST", f"/frames/{fid}/kernel/{action}")
        assert replies[-1][0] != 403
    runner.close()


def test_user_repl_reads_agent_namespace_on_the_shared_generation(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        roadmap_features=RoadmapFeatureFlags(stage8_live_notebook_lineage=True),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        st = runner._state(fid, "default")
        with runner._session_execution(
            st,
            owner="agent",
            owner_id="agent-1",
            execution_id="agent-1",
            language="python",
            reason="agent cell",
        ):
            info = runner._execute_and_log(
                st, "agent_marker = 91", "agent", lambda event: None
            )
        assert info["result"].get("error") is None
        result = runner.run_repl(fid, "default", "print(agent_marker)")
        assert result["cell"]["status"] == "ok"
        assert result["cell"]["stdout"].strip() == "91"
        assert result["cell"]["generation_id"]
        assert result["cell"]["generation_id"] == info["generation_id"]
        inspected = runner.variables.inspect(fid, "python")
        names = {item.get("name") for item in inspected.get("variables") or []}
        assert "agent_marker" in names
    finally:
        runner.close()


def test_cell_lineage_is_recorded_without_the_stage8_flag(tmp_path):
    """ART-14: the read -> version mapping sat behind the Stage 8 flag, and the
    gated binding *returned* ``[]``, which the Cell stored as its read set. With
    the flag off (the default) every observed read was erased, so provenance
    showed "no recorded inputs" even for ``read_csv('upload.csv').to_csv('x.csv')``.
    """
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    assert cfg.roadmap_features.stage8_live_notebook_lineage is False
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        store = runner.store
        root = store.new_frame(kind="turn", project_id="default", status="ready")
        workspace = cfg.data_dir / "ws"
        workspace.mkdir(parents=True)
        manager = ArtifactManager(
            data_dir=cfg.data_dir,
            store=store,
            workspace_for=lambda _frame: workspace,
            broadcast=lambda *_args: None,
            guess_content_type=lambda _name: "text/csv",
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        session = SimpleNamespace(
            root_frame_id=root, project_id="default", workspace=workspace
        )
        _generation(store, root, "python", sys.executable, "base")
        (workspace / "upload.csv").write_text("v\n1\n", encoding="utf-8")
        uploaded = manager.capture(
            session, 1, "cell-1", {}, lambda event: None, language="python"
        )

        before = manager.snapshot(workspace)
        (workspace / "x.csv").write_text("v\n1\n", encoding="utf-8")
        derived = manager.capture(
            session, 2, "cell-2", before, lambda event: None, language="python"
        )
        derived.files_read = ["upload.csv"]  # what the worker observed

        reads = runner._bind_notebook_lineage(  # noqa: SLF001
            session, None, before, derived, "cell-2"
        )

        assert reads == ["upload.csv"]
        inputs = store.lineage_inputs(derived.artifacts[0]["version_id"])
        assert {item["version_id"] for item in inputs} == {
            uploaded.artifacts[0]["version_id"]
        }
    finally:
        runner.close()


def test_persisted_artifact_step_drops_the_binder_only_capture_keys(tmp_path):
    """P0-3 D5: the step row and its live events keep their frozen shape.

    ``_emit_artifact_step`` runs before the binder on the same list, so it must
    strip a copy: the binder still needs the classification afterwards.
    """

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        st = runner._state(fid, "default")  # noqa: SLF001
        saved = [
            {
                "artifact_id": "a-1",
                "version_id": "v-1",
                "version_number": 1,
                "filename": "a.csv",
                "content_type": "text/csv",
                "size_bytes": 4,
                "checksum": "ab" * 32,
                "storage_path": str(st.workspace / "a.csv"),
                "capture_kind": "head_checksum_reused",
                "version_created": False,
            }
        ]
        events = []
        runner._emit_artifact_step(  # noqa: SLF001
            st, "Running analysis", saved, events.append
        )

        steps = [s for s in runner.store.list_steps(fid) if s.get("kind") == "artifact"]
        assert len(steps) == 1
        persisted = steps[0]["output"]["artifacts"]
        streamed = [e for e in events if e.get("type") == "step_update"]
        assert streamed and streamed[0]["output"]["artifacts"] == persisted
        for record in persisted:
            assert "capture_kind" not in record
            assert "version_created" not in record
            assert record["version_id"] == "v-1"
        # The caller's list still classifies the capture for the binder.
        assert saved[0]["capture_kind"] == "head_checksum_reused"
    finally:
        runner.close()


def test_binder_gives_no_edge_when_every_capture_reused_another_cells_head(
    tmp_path,
):
    """A Cell that only reused history owns no output, so nothing is written.

    The read has a real Cell-start snapshot, so the ownership rule is what
    stops the binder rather than missing evidence (review finding C-4).
    """

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "a.csv").write_text("v\n1\n", encoding="utf-8")
    before = {
        str(workspace / "a.csv"): ArtifactManager._live_fingerprint(  # noqa: SLF001
            workspace / "a.csv"
        )
    }

    class Store:
        def __init__(self):
            self.calls = []

        def __getattr__(self, name):
            def record(*args, **kwargs):
                self.calls.append(name)
                return None

            return record

    store = Store()
    reads = bind_cell_lineage(
        store,
        workspace=workspace,
        artifacts=[
            {
                "artifact_id": "a-1",
                "version_id": "v-2",
                "filename": "a.csv",
                "capture_kind": "head_checksum_reused",
                "version_created": False,
            }
        ],
        root_frame_id="root",
        project_id="project",
        producing_cell_id="cell-3",
        observed_reads=["a.csv"],
        before=before,
    )
    assert reads == ["a.csv"]
    assert store.calls == []


# ---------------------------------------------------------------------------
# NV-07 / P0-3 · Notebook lineage when a Cell rewrites an Artifact
# ---------------------------------------------------------------------------
#
# Sample: Artifact ``a.csv`` already has V1 (cell-1) and V2 (cell-2).  A Cell
# reads ``a.csv``, writes it back (same or different bytes), and also writes
# ``b.csv`` (VB).  Every case runs the real capture path
# (``ArtifactManager.capture`` -> ``register_file`` -> ``record_cell_artifact``)
# and then ``bind_cell_lineage`` with the Cell-start snapshot, in the order
# ``CellExecutionService`` uses: snapshot, run, capture, bind.
#
# What main@53e161b0 got wrong (fixed by P0-3, each pinned below):
#
# * Trusted capture, same bytes: V2 was reused (``head_checksum_reused``), the
#   binder still counted it as this Cell's output, fell back to the
#   next-newest version and wrote VB <- V1 plus a new V1 -> V2 edge on history.
# * Restore V1 as V3, then the same bytes: VB <- V2, and V3 gained V2 beside
#   its restore edge, although V2's bytes were never on disk.
# * Checkpoint revert to V1's bytes (the head stays V2), then the same bytes:
#   VB <- V2 and V3 <- V2 although the Cell read V1's bytes.
#
# The rules now (``openai4s/server/notebook_lineage.py``):
#
# 1. ``register_file`` hands the repository's ``capture_kind`` /
#    ``version_created`` to the binder inside ``CaptureResult.artifacts``.
# 2. Only versions this Cell owns (``version_created``, ``same_cell_merge``, or
#    no kind on the default path) are outputs and receive edges.  A
#    ``head_checksum_reused`` version is history: no new edge; it may be an
#    input.
# 3. A read links only when its bytes are proven: the file is unchanged across
#    the Cell (the capture snapshot's own identity), it was opened by its own
#    name, a digest within budget (8 MiB per file, 32 MiB per Cell) equals a
#    version of this session's Artifact at that path -- head first, then
#    newest -- and the file did not change while it was hashed.  Nothing falls
#    back to a version by history order.
# 4. Everything else stays in ``files_read``, observed but not linked: a path
#    the Cell wrote (read-then-write and write-then-read alike), a file it
#    created, an alias, a file over budget, an unreadable or concurrently
#    changed file, a read this session holds no matching version for.  A
#    filename, an open order or a Cell-start fingerprint does not prove which
#    bytes a read saw.
# 5. Read-time evidence still links a rewritten path.  A Python read through
#    the provenance hooks resolves its version when it reads
#    (``host.prov_resolve_path``) and the write records it
#    (``host.prov_record``).  The ``read_time_evidence`` variants drive that
#    path through the real Host data service.
#
# Acceptance: no historical version gains a self-loop or a new edge, nothing
# links by guess, and existing version rows and snapshot bytes are untouched.

_NV07_A1 = "v\n1\n"
_NV07_A2 = "v\n1\n2\n"


@pytest.fixture
def nv07_world(tmp_path):
    """Build one session world per call: store, real ArtifactManager, workspace."""

    opened = []

    def make(*, trusted: bool = True):
        base = (tmp_path / f"world-{len(opened)}").resolve()
        cfg = Config(
            data_dir=base / "data",
            roadmap_features=RoadmapFeatureFlags(stage1_trusted_delivery=trusted),
        )
        store = get_store(cfg.db_path)
        root = store.new_frame(kind="turn", project_id="default", status="ready")
        # The managed workspace root, so ArtifactManager.restore accepts the path.
        workspace = cfg.data_dir / "agent-workspaces" / root
        workspace.mkdir(parents=True)
        manager = ArtifactManager(
            data_dir=cfg.data_dir,
            store=store,
            workspace_for=lambda _frame: workspace,
            broadcast=lambda *_args: None,
            guess_content_type=lambda _name: "text/csv",
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
            trusted_delivery=trusted,
        )
        _generation(store, root, "python", sys.executable, "base")
        world = SimpleNamespace(
            cfg=cfg,
            store=store,
            manager=manager,
            workspace=workspace,
            root=root,
            session=SimpleNamespace(
                root_frame_id=root, project_id="default", workspace=workspace
            ),
            data=_data_service(cfg, store, root, workspace),
        )
        opened.append(world)
        return world

    yield make
    for world in opened:
        world.store.close()


def _nv07_cell(
    world,
    index,
    cell_id,
    writes,
    reads=(),
    *,
    capture_passes=1,
    read_time_evidence=False,
):
    """One Cell: write files, capture them, then bind the observed reads.

    ``read_time_evidence`` models a Python Cell whose reads and writes went
    through the provenance hooks: each read resolves its version before the
    writes happen, and each write reports those versions, which is what
    ``open().read()`` -> ``open('w').write()`` sends over ``host_call``.
    """

    before = world.manager.snapshot(world.workspace)
    tags = []
    if read_time_evidence:
        for name in reads:
            resolved = world.data.provenance_resolve_path(str(world.workspace / name))
            if resolved and resolved not in tags:
                tags.append(resolved)
    for name, text in writes.items():
        (world.workspace / name).write_text(text, encoding="utf-8")
        if tags:
            world.data.provenance_record(
                {
                    "path": name,
                    "filename": name,
                    "input_version_ids": tags,
                    "execution_cell_id": cell_id,
                }
            )
    artifacts = []
    for _ in range(capture_passes):
        artifacts += world.manager.capture(
            world.session, index, cell_id, before, lambda event: None
        ).artifacts
    files_read = bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id=cell_id,
        observed_reads=list(reads),
        before=before,
    )
    return {item["filename"]: item for item in artifacts}, files_read


def _nv07_a_with_two_versions(world):
    first, _ = _nv07_cell(world, 1, "cell-1", {"a.csv": _NV07_A1})
    second, _ = _nv07_cell(world, 2, "cell-2", {"a.csv": _NV07_A2})
    return first["a.csv"]["version_id"], second["a.csv"]["version_id"]


def _nv07_inputs(store, version_id, **kwargs):
    return {item["version_id"] for item in store.lineage_inputs(version_id, **kwargs)}


def test_nv07_trusted_same_content_rewrite_reuses_v2_without_touching_it(
    nv07_world,
):
    """The capture half of the sample, right today: an observation on V2."""

    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)
    v2_row = world.store.version_meta(v2)

    out, files_read = _nv07_cell(
        world, 3, "cell-3", {"a.csv": _NV07_A2, "b.csv": "n\n2\n"}, ["a.csv"]
    )

    artifact_id = out["a.csv"]["artifact_id"]
    assert out["a.csv"]["version_id"] == v2
    assert out["b.csv"]["version_id"] not in {v1, v2}
    assert files_read == ["a.csv"]
    assert [row["version_id"] for row in world.store.list_versions(artifact_id)] == [
        v2,
        v1,
    ]
    assert world.store.version_meta(v2) == v2_row
    observed = world.store.list_artifact_capture_observations(artifact_id=artifact_id)
    assert [
        (row["producing_cell_id"], row["capture_kind"], row["version_id"])
        for row in observed
    ] == [
        ("cell-1", "version_created", v1),
        ("cell-2", "version_created", v2),
        ("cell-3", "head_checksum_reused", v2),
    ]


def test_nv07_capture_result_says_which_version_was_reused(nv07_world):
    world = nv07_world()
    _nv07_a_with_two_versions(world)

    out, _ = _nv07_cell(
        world, 3, "cell-3", {"a.csv": _NV07_A2, "b.csv": "n\n2\n"}, ["a.csv"]
    )

    assert out["a.csv"].get("capture_kind") == "head_checksum_reused"
    assert out["b.csv"].get("capture_kind") == "version_created"


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_nv07_same_content_rewrite_links_b_to_the_version_read(
    nv07_world, read_time_evidence
):
    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)
    v2_inputs = world.store.lineage_inputs(v2)

    out, files_read = _nv07_cell(
        world,
        3,
        "cell-3",
        {"a.csv": _NV07_A2, "b.csv": "n\n2\n"},
        ["a.csv"],
        read_time_evidence=read_time_evidence,
    )

    b = out["b.csv"]["version_id"]
    assert out["a.csv"]["version_id"] == v2
    assert files_read == ["a.csv"]
    # V2 (the head the Cell started from) when provable, otherwise unlinked.
    assert _nv07_inputs(world.store, b) == ({v2} if read_time_evidence else set())
    assert v1 not in _nv07_inputs(world.store, b)
    # V2 is history: no new edge from this Cell, no V2 -> V2 self-loop.
    assert world.store.lineage_inputs(v2, producing_cell_id="cell-3") == []
    assert world.store.lineage_inputs(v2) == v2_inputs


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_nv07_different_content_overwrite_links_v2_only_with_read_time_evidence(
    nv07_world, read_time_evidence
):
    """Read a.csv, overwrite it with new bytes, write b.csv.

    Before P0-3 both outputs got V2 from the history-order fallback. The path
    changed during the Cell, so the binder cannot prove the read: observed,
    unlinked. The provenance hooks' read-time resolution is evidence.
    """

    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)

    out, files_read = _nv07_cell(
        world,
        3,
        "cell-3",
        {"a.csv": "v\n1\n2\n3\n", "b.csv": "n\n3\n"},
        ["a.csv"],
        read_time_evidence=read_time_evidence,
    )

    v3, b = out["a.csv"]["version_id"], out["b.csv"]["version_id"]
    expected = {v2} if read_time_evidence else set()
    assert v3 not in {v1, v2}
    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, v3) == expected
    assert _nv07_inputs(world.store, b) == expected
    assert world.store.lineage_inputs(v2) == []


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_nv07_same_cell_merge_is_one_output_linked_only_with_read_time_evidence(
    nv07_world, read_time_evidence
):
    """Two captures in one Cell merge into one version that keeps one baseline.

    The merged version is this Cell's own output either way. Its input is the
    Cell-start state, which here was rewritten in the Cell: unlinked without
    read-time evidence, V2 with it.
    """

    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)

    out, files_read = _nv07_cell(
        world,
        3,
        "cell-3",
        {"a.csv": "v\n1\n2\n3\n", "b.csv": "n\n3\n"},
        ["a.csv"],
        capture_passes=2,
        read_time_evidence=read_time_evidence,
    )

    v3, b = out["a.csv"]["version_id"], out["b.csv"]["version_id"]
    expected = {v2} if read_time_evidence else set()
    assert v3 not in {v1, v2}
    assert len(world.store.list_versions(out["a.csv"]["artifact_id"])) == 3
    observed = world.store.list_artifact_capture_observations(version_id=v3)
    assert [row["producing_cell_id"] for row in observed] == ["cell-3"]
    assert observed[-1]["capture_kind"] == "same_cell_merge"
    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, v3) == expected
    assert _nv07_inputs(world.store, b) == expected
    assert world.store.lineage_inputs(v2) == []


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_nv07_untrusted_same_content_rewrite_is_new_and_linked_only_with_evidence(
    nv07_world, read_time_evidence
):
    world = nv07_world(trusted=False)
    v1, v2 = _nv07_a_with_two_versions(world)

    out, files_read = _nv07_cell(
        world,
        3,
        "cell-3",
        {"a.csv": _NV07_A2, "b.csv": "n\n2\n"},
        ["a.csv"],
        read_time_evidence=read_time_evidence,
    )

    v3, b = out["a.csv"]["version_id"], out["b.csv"]["version_id"]
    expected = {v2} if read_time_evidence else set()
    assert v3 not in {v1, v2}
    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, v3) == expected
    assert _nv07_inputs(world.store, b) == expected


def _nv07_restore_v1(world):
    v1, v2 = _nv07_a_with_two_versions(world)
    artifact_id = world.store.version_meta(v1)["artifact_id"]
    restored = world.manager.restore(artifact_id, v1)
    return v1, v2, restored["version_id"]


def test_nv07_restore_then_same_content_rewrite_reuses_the_restored_head(
    nv07_world,
):
    world = nv07_world()
    v1, v2, v3 = _nv07_restore_v1(world)
    assert v3 not in {v1, v2}
    assert (world.workspace / "a.csv").read_text(encoding="utf-8") == _NV07_A1
    assert _nv07_inputs(world.store, v3) == {v1}

    out, _ = _nv07_cell(
        world, 4, "cell-4", {"a.csv": _NV07_A1, "b.csv": "n\n1\n"}, ["a.csv"]
    )

    assert out["a.csv"]["version_id"] == v3
    observed = world.store.list_artifact_capture_observations(version_id=v3)
    assert [(row["producing_cell_id"], row["capture_kind"]) for row in observed] == [
        ("cell-4", "head_checksum_reused")
    ]


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_nv07_restore_then_same_content_rewrite_links_b_to_the_restored_head(
    nv07_world, read_time_evidence
):
    world = nv07_world()
    _v1, v2, v3 = _nv07_restore_v1(world)
    v3_inputs = world.store.lineage_inputs(v3)

    out, files_read = _nv07_cell(
        world,
        4,
        "cell-4",
        {"a.csv": _NV07_A1, "b.csv": "n\n1\n"},
        ["a.csv"],
        read_time_evidence=read_time_evidence,
    )

    b = out["b.csv"]["version_id"]
    assert out["a.csv"]["version_id"] == v3
    assert files_read == ["a.csv"]
    # V2's bytes were never on disk during this Cell.
    assert _nv07_inputs(world.store, b) == ({v3} if read_time_evidence else set())
    assert v2 not in _nv07_inputs(world.store, b)
    # The restored version keeps exactly its restore edge from V1.
    assert world.store.lineage_inputs(v3) == v3_inputs


def _nv07_revert_to_v1(world, cas_root):
    """Two versions, then the workspace transition a checkpoint revert applies.

    ``SessionBranching.revert_and_continue`` restores workspace bytes through
    ``WorkspaceCAS.restore``; it does not move Artifact heads, so ``a.csv``
    holds V1's bytes while its head stays V2.
    """

    cas = WorkspaceCAS(cas_root)
    first, _ = _nv07_cell(world, 1, "cell-1", {"a.csv": _NV07_A1})
    tree_v1 = cas.capture(world.workspace)["tree_id"]
    second, _ = _nv07_cell(world, 2, "cell-2", {"a.csv": _NV07_A2})
    tree_v2 = cas.capture(world.workspace)["tree_id"]
    applied = cas.restore(tree_v1, world.workspace, baseline_tree_id=tree_v2)
    return first["a.csv"]["version_id"], second["a.csv"]["version_id"], applied


def test_nv07_revert_keeps_the_head_and_the_rewrite_is_a_new_version(
    nv07_world, tmp_path
):
    world = nv07_world()
    v1, v2, applied = _nv07_revert_to_v1(world, tmp_path / "cas")
    assert applied["applied"] is True
    assert (world.workspace / "a.csv").read_text(encoding="utf-8") == _NV07_A1
    artifact_id = world.store.version_meta(v1)["artifact_id"]
    assert world.store.get_artifact(artifact_id)["latest_version_id"] == v2

    out, _ = _nv07_cell(
        world, 3, "cell-3", {"a.csv": _NV07_A1, "b.csv": "n\n1\n"}, ["a.csv"]
    )

    v3 = out["a.csv"]["version_id"]
    assert v3 not in {v1, v2}
    assert (
        world.store.version_meta(v3)["checksum"]
        == world.store.version_meta(v1)["checksum"]
    )


@pytest.mark.parametrize("read_time_evidence", [False, True])
def test_nv07_revert_then_rewrite_never_links_to_the_unread_head(
    nv07_world, tmp_path, read_time_evidence
):
    """The rewrite stays unlinked; read-time provenance refuses V2 too.

    The newest row at the path is V2 while the bytes are V1's, so the read's
    resolution does not verify and the provenance hooks report nothing.
    """

    world = nv07_world()
    v1, v2, _applied = _nv07_revert_to_v1(world, tmp_path / "cas")

    out, files_read = _nv07_cell(
        world,
        3,
        "cell-3",
        {"a.csv": _NV07_A1, "b.csv": "n\n1\n"},
        ["a.csv"],
        read_time_evidence=read_time_evidence,
    )

    v3, b = out["a.csv"]["version_id"], out["b.csv"]["version_id"]
    assert files_read == ["a.csv"]
    # The Cell read V1's bytes: V1 when provable, otherwise unlinked, never V2.
    assert v2 not in _nv07_inputs(world.store, b)
    assert _nv07_inputs(world.store, b) == set()
    assert _nv07_inputs(world.store, v3) == set()
    assert world.store.lineage_inputs(v1) == world.store.lineage_inputs(v2) == []


# ---------------------------------------------------------------------------
# P0-3 · a read links only to the version whose bytes it provably read
# ---------------------------------------------------------------------------
#
# Each case runs with the capture snapshot in both modes: digests on
# (``OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT=1``, as on WSL/overlay) and
# metadata only (``=0``, as on macOS and ordinary Linux), so "unchanged since
# the Cell started" is proven the way capture itself proves it on each.


@pytest.fixture(params=["1", "0"], ids=["digest-snapshot", "metadata-snapshot"])
def fingerprint_mode(request, monkeypatch):
    monkeypatch.setenv(CONTENT_FINGERPRINT_ENV, request.param)
    return request.param


def _history(world, *version_ids):
    """Rows, edges and snapshot bytes of versions binding must leave alone."""

    state = {}
    for version_id in version_ids:
        meta = world.store.version_meta(version_id)
        snapshot = meta.get("snapshot_path")
        state[version_id] = (
            meta,
            sorted(row["version_id"] for row in world.store.lineage_inputs(version_id)),
            Path(snapshot).read_bytes() if snapshot else None,
        )
    return state


def _edge_rows(store, output_version_id):
    return store._conn.execute(  # noqa: SLF001 - DISTINCT readers hide duplicates
        "SELECT input_version_id, producing_cell_id FROM lineage_edges "
        "WHERE output_version_id=? ORDER BY input_version_id",
        (output_version_id,),
    ).fetchall()


def test_p03_budgets_are_the_reports_numbers():
    assert MAX_VERIFIED_READ_FILE_BYTES == 8 * 1024 * 1024
    assert MAX_VERIFIED_READ_CELL_BYTES == 32 * 1024 * 1024


def test_p03_unchanged_read_links_the_head_and_leaves_history_alone(
    nv07_world, fingerprint_mode
):
    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)
    history = _history(world, v1, v2)

    before = world.manager.snapshot(world.workspace)
    (world.workspace / "b.csv").write_text("n\n2\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )
    bind = dict(
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id="cell-3",
        observed_reads=["a.csv"],
        before=before,
    )
    assert bind_cell_lineage(world.store, **bind) == ["a.csv"]
    # Binding again (a retried capture) adds no second row.
    assert bind_cell_lineage(world.store, **bind) == ["a.csv"]

    b = capture.artifacts[0]["version_id"]
    assert [tuple(row) for row in _edge_rows(world.store, b)] == [(v2, "cell-3")]
    assert _history(world, v1, v2) == history


def test_p03_after_a_revert_an_unchanged_read_links_v1_never_the_head(
    nv07_world, tmp_path, fingerprint_mode
):
    """The head stays V2 while the bytes are V1's: bind to the verified one."""

    world = nv07_world()
    v1, v2, applied = _nv07_revert_to_v1(world, tmp_path / "cas")
    assert applied["applied"] is True
    history = _history(world, v1, v2)

    out, files_read = _nv07_cell(world, 3, "cell-3", {"b.csv": "n\n1\n"}, ["a.csv"])

    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == {v1}
    assert _history(world, v1, v2) == history


def test_p03_after_a_restore_an_unchanged_read_prefers_the_restored_head(
    nv07_world, fingerprint_mode
):
    """V3 restores V1's bytes; both match, and the head wins."""

    world = nv07_world()
    v1, _v2, v3 = _nv07_restore_v1(world)
    v3_inputs = world.store.lineage_inputs(v3)

    out, _ = _nv07_cell(world, 4, "cell-4", {"b.csv": "n\n1\n"}, ["a.csv"])

    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == {v3}
    assert world.store.lineage_inputs(v3) == v3_inputs
    assert world.store.lineage_inputs(v1) == []


def test_p03_after_an_activation_an_unchanged_read_binds_the_older_head(
    nv07_world, fingerprint_mode
):
    """Head first, then newest (D3), where the two differ (review finding C-6).

    After a restore the head is also the newest version with those bytes, so
    the case above cannot tell the two orders apart. Activating a checkpoint
    moves the head back: V1 is the head again while the newer V3 holds the
    same bytes, and the read binds to the head the session is on.
    """

    world = nv07_world(trusted=False)
    one, _ = _nv07_cell(world, 1, "cell-1", {"a.csv": _NV07_A1})
    v1, artifact_id = one["a.csv"]["version_id"], one["a.csv"]["artifact_id"]
    domain = SessionDomainService(
        world.store,
        data_dir=world.cfg.data_dir,
        workspace=lambda _root, _branch: world.workspace,
    )
    checkpoint = domain.create_checkpoint(world.root, reason="P0-3 head first")
    _nv07_cell(world, 2, "cell-2", {"a.csv": _NV07_A2})
    three, _ = _nv07_cell(world, 3, "cell-3", {"a.csv": _NV07_A1})
    v3 = three["a.csv"]["version_id"]
    world.store.activate_session_branch_checkpoint(
        root_frame_id=world.root,
        branch_id=world.root,
        checkpoint_id=checkpoint["checkpoint_id"],
        expected_current_branch_id=world.root,
    )
    # What separates the two orders: an older head, a newer twin.
    assert world.store.get_artifact(artifact_id)["latest_version_id"] == v1
    assert world.store.list_versions(artifact_id)[0]["version_id"] == v3
    assert (
        world.store.version_meta(v3)["checksum"]
        == world.store.version_meta(v1)["checksum"]
    )
    history = _history(world, v1, v3)

    out, files_read = _nv07_cell(world, 4, "cell-4", {"b.csv": "n\n1\n"}, ["a.csv"])

    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == {v1}
    assert _history(world, v1, v3) == history


def test_p03_a_reused_head_gains_no_edge_while_the_cells_new_output_links(
    nv07_world, fingerprint_mode
):
    """D6 with a proven read that does reach the outputs (review finding C-4).

    Trusted delivery. Cell 3 re-runs earlier code: it reads the unchanged
    x.csv, rewrites y.csv with its head's bytes (``head_checksum_reused``, so
    still cell-1's version) and writes z.csv. The read is proven, so it links
    to z.csv, the one output cell-3 owns; the reused head keeps exactly the
    history it had and gains no edge from cell-3.
    """

    world = nv07_world(trusted=True)
    first, _ = _nv07_cell(world, 1, "cell-1", {"y.csv": "y\n1\n"})
    second, _ = _nv07_cell(world, 2, "cell-2", {"x.csv": "x\n1\n"})
    vy, vx = first["y.csv"]["version_id"], second["x.csv"]["version_id"]
    history = _history(world, vx, vy)

    out, files_read = _nv07_cell(
        world, 3, "cell-3", {"y.csv": "y\n1\n", "z.csv": "z\n"}, ["x.csv"]
    )

    assert files_read == ["x.csv"]
    assert out["y.csv"]["version_id"] == vy
    assert out["y.csv"]["capture_kind"] == "head_checksum_reused"
    vz = out["z.csv"]["version_id"]
    assert [tuple(row) for row in _edge_rows(world.store, vz)] == [(vx, "cell-3")]
    assert _edge_rows(world.store, vy) == []
    assert _history(world, vx, vy) == history


def test_p03_write_then_read_stays_observed_but_unlinked(nv07_world, fingerprint_mode):
    """A file the Cell created, or rewrote, and then read proves nothing."""

    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)

    out, files_read = _nv07_cell(
        world,
        3,
        "cell-3",
        {"c.csv": "made here\n", "a.csv": _NV07_A2 + "4\n", "b.csv": "n\n4\n"},
        ["c.csv", "a.csv"],
    )

    assert files_read == ["c.csv", "a.csv"]
    for name in ("a.csv", "b.csv", "c.csv"):
        assert _nv07_inputs(world.store, out[name]["version_id"]) == set()
    assert world.store.lineage_inputs(v2) == []


@pytest.mark.parametrize("rewrite", ["same_bytes", "touch"])
def test_p03_a_rewrite_with_the_same_bytes_is_still_a_rewrite(
    nv07_world, fingerprint_mode, rewrite
):
    """Same bytes at bind time do not prove what an earlier read saw.

    The Cell may have written other bytes in between, so the read stays
    unlinked although the reused head V2 holds exactly the bytes now on disk.
    """

    world = nv07_world()
    _v1, v2 = _nv07_a_with_two_versions(world)
    target = world.workspace / "a.csv"
    before = world.manager.snapshot(world.workspace)
    if rewrite == "same_bytes":
        target.write_text("v\nsomething else\n", encoding="utf-8")
        target.write_text(_NV07_A2, encoding="utf-8")
    else:
        stamp = target.stat()
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns + 1_000_000))
    (world.workspace / "b.csv").write_text("n\n2\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )
    bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id="cell-3",
        observed_reads=["a.csv"],
        before=before,
    )

    out = {item["filename"]: item for item in capture.artifacts}
    assert out["a.csv"]["version_id"] == v2
    assert out["a.csv"]["capture_kind"] == "head_checksum_reused"
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == set()
    assert world.store.lineage_inputs(v2, producing_cell_id="cell-3") == []


def test_p03_without_cell_start_evidence_nothing_is_linked(nv07_world):
    """A caller that passes no snapshot fails closed instead of guessing."""

    world = nv07_world()
    _nv07_a_with_two_versions(world)
    before = world.manager.snapshot(world.workspace)
    (world.workspace / "b.csv").write_text("n\n2\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )

    reads = bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id="cell-3",
        observed_reads=["a.csv"],
    )

    assert reads == ["a.csv"]
    assert _nv07_inputs(world.store, capture.artifacts[0]["version_id"]) == set()


@pytest.mark.parametrize(
    "damage", ["unreadable", "deleted_in_the_cell", "bytes_no_version_holds"]
)
def test_p03_a_read_without_byte_evidence_stays_unlinked(
    nv07_world, fingerprint_mode, damage
):
    world = nv07_world()
    v1, v2 = _nv07_a_with_two_versions(world)
    target = world.workspace / "a.csv"
    if damage == "bytes_no_version_holds":
        # Edited between Cells by something that is not a Cell.
        target.write_text("v\nedited elsewhere\n", encoding="utf-8")
    if damage == "unreadable":
        target.chmod(0)
    try:
        before = world.manager.snapshot(world.workspace)
        (world.workspace / "b.csv").write_text("n\n2\n", encoding="utf-8")
        if damage == "deleted_in_the_cell":
            target.unlink()
        capture = world.manager.capture(
            world.session, 3, "cell-3", before, lambda event: None
        )
        reads = bind_cell_lineage(
            world.store,
            workspace=world.workspace,
            artifacts=capture.artifacts,
            root_frame_id=world.root,
            project_id="default",
            producing_cell_id="cell-3",
            observed_reads=["a.csv"],
            before=before,
        )
    finally:
        if target.exists():
            target.chmod(0o644)

    b = next(item for item in capture.artifacts if item["filename"] == "b.csv")
    assert reads == ["a.csv"]
    assert _nv07_inputs(world.store, b["version_id"]) == set()
    assert world.store.lineage_inputs(v1) == world.store.lineage_inputs(v2) == []


def test_p03_a_read_over_the_per_file_budget_stays_unlinked(nv07_world):
    """At the cap a read is hashed and linked; one byte over, it is not hashed."""

    world = nv07_world(trusted=False)
    before = world.manager.snapshot(world.workspace)
    for name, size in (
        ("at-cap.bin", MAX_VERIFIED_READ_FILE_BYTES),
        ("over-cap.bin", MAX_VERIFIED_READ_FILE_BYTES + 1),
    ):
        with open(world.workspace / name, "wb") as handle:
            handle.truncate(size)
    inputs = {
        item["filename"]: item["version_id"]
        for item in world.manager.capture(
            world.session, 1, "cell-1", before, lambda event: None
        ).artifacts
    }

    out, files_read = _nv07_cell(
        world, 2, "cell-2", {"b.csv": "n\n"}, ["at-cap.bin", "over-cap.bin"]
    )

    assert files_read == ["at-cap.bin", "over-cap.bin"]
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == {
        inputs["at-cap.bin"]
    }


def test_p03_reads_past_the_per_cell_budget_stay_unlinked(nv07_world, fingerprint_mode):
    world = nv07_world()
    first, _ = _nv07_cell(
        world,
        1,
        "cell-1",
        {f"r{index}.csv": f"row,{index:04d}\n" for index in range(1, 4)},
    )
    assert {item["size_bytes"] for item in first.values()} == {9}
    before = world.manager.snapshot(world.workspace)
    (world.workspace / "out.csv").write_text("o\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 2, "cell-2", before, lambda event: None
    )

    bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id="cell-2",
        observed_reads=["r1.csv", "r2.csv", "r3.csv"],
        before=before,
        max_file_bytes=16,
        max_cell_bytes=20,
    )

    # 9 + 9 bytes fit in 20; the third read would need 27.
    assert _nv07_inputs(world.store, capture.artifacts[0]["version_id"]) == {
        first["r1.csv"]["version_id"],
        first["r2.csv"]["version_id"],
    }


def test_p03_the_same_bytes_in_another_scope_are_never_a_candidate(
    nv07_world, fingerprint_mode
):
    """Scope is this session's Artifact at the path, never a checksum search."""

    world = nv07_world()
    other_root = world.store.new_frame(
        kind="turn", project_id="default", status="ready"
    )
    other_workspace = world.cfg.data_dir / "agent-workspaces" / other_root
    other_workspace.mkdir(parents=True)
    (other_workspace / "a.csv").write_text(_NV07_A1, encoding="utf-8")
    world.store.record_cell_artifact(
        path=str(other_workspace / "a.csv"),
        filename="a.csv",
        content_type="text/csv",
        size_bytes=len(_NV07_A1),
        checksum=hashlib.sha256(_NV07_A1.encode()).hexdigest(),
        producing_cell_id="cell-elsewhere",
        frame_id=other_root,
    )
    # This session has the same bytes under the same name, never captured.
    (world.workspace / "a.csv").write_text(_NV07_A1, encoding="utf-8")

    out, files_read = _nv07_cell(world, 1, "cell-1", {"b.csv": "n\n1\n"}, ["a.csv"])

    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == set()

    # And this session's own Artifact is not a candidate under another project.
    v_a = world.manager.register_file(
        world.session, world.workspace / "a.csv", "cell-2", lambda event: None
    )["version_id"]
    before = world.manager.snapshot(world.workspace)
    (world.workspace / "c.csv").write_text("n\n2\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )
    bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="another-project",
        producing_cell_id="cell-3",
        observed_reads=["a.csv"],
        before=before,
    )
    c = capture.artifacts[0]["version_id"]
    assert v_a not in _nv07_inputs(world.store, c)
    assert _nv07_inputs(world.store, c) == set()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs FIFOs")
def test_p03_a_fifo_swapped_in_for_a_read_file_cannot_block_binding(nv07_world):
    world = nv07_world()
    _nv07_a_with_two_versions(world)
    before = world.manager.snapshot(world.workspace)
    target = world.workspace / "a.csv"
    target.unlink()
    os.mkfifo(target)
    (world.workspace / "b.csv").write_text("n\n2\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )
    finished = threading.Event()

    def bind():
        bind_cell_lineage(
            world.store,
            workspace=world.workspace,
            artifacts=capture.artifacts,
            root_frame_id=world.root,
            project_id="default",
            producing_cell_id="cell-3",
            observed_reads=["a.csv"],
            before=before,
        )
        finished.set()

    threading.Thread(target=bind, daemon=True).start()
    assert finished.wait(10), "binding blocked on a writer-less FIFO"
    b = next(item for item in capture.artifacts if item["filename"] == "b.csv")
    assert _nv07_inputs(world.store, b["version_id"]) == set()


def test_p03_a_read_through_a_symlink_alias_stays_unlinked(
    nv07_world, fingerprint_mode
):
    """A Python read names the link; its target may have moved since."""

    world = nv07_world()
    _nv07_a_with_two_versions(world)
    (world.workspace / "alias.csv").symlink_to("a.csv")

    out, files_read = _nv07_cell(world, 3, "cell-3", {"b.csv": "n\n2\n"}, ["alias.csv"])

    assert files_read == ["a.csv"]
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == set()


def test_p03_a_read_file_swapped_for_a_symlink_stays_unlinked(nv07_world):
    world = nv07_world()
    _v1, v2 = _nv07_a_with_two_versions(world)
    (world.workspace / "same-bytes.csv").write_text(_NV07_A2, encoding="utf-8")
    before = world.manager.snapshot(world.workspace)
    (world.workspace / "a.csv").unlink()
    (world.workspace / "a.csv").symlink_to("same-bytes.csv")
    (world.workspace / "b.csv").write_text("n\n2\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )

    bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id="cell-3",
        observed_reads=["a.csv"],
        before=before,
    )

    b = next(item for item in capture.artifacts if item["filename"] == "b.csv")
    assert v2 not in _nv07_inputs(world.store, b["version_id"])
    assert _nv07_inputs(world.store, b["version_id"]) == set()


def test_p03_a_file_changed_while_it_is_hashed_stays_unlinked(nv07_world, monkeypatch):
    """A background job, a persistent thread or an editor can write mid-hash."""

    world = nv07_world()
    _v1, v2 = _nv07_a_with_two_versions(world)
    real_hash = notebook_lineage._hash_descriptor  # noqa: SLF001

    def racing(descriptor, size):
        digest = real_hash(descriptor, size)
        with open(world.workspace / "a.csv", "a", encoding="utf-8") as handle:
            handle.write("3\n")
        return digest

    monkeypatch.setattr(notebook_lineage, "_hash_descriptor", racing)

    out, _ = _nv07_cell(world, 3, "cell-3", {"b.csv": "n\n2\n"}, ["a.csv"])

    assert v2 not in _nv07_inputs(world.store, out["b.csv"]["version_id"])
    assert _nv07_inputs(world.store, out["b.csv"]["version_id"]) == set()


def _spelled_workspaces(tmp_path, spelling):
    """(capture spelling, other spelling) of one real workspace directory."""

    real = (tmp_path / "real").resolve()
    workspace = real / "data" / "ws"
    workspace.mkdir(parents=True)
    if spelling == "var":
        text = str(workspace)
        if sys.platform != "darwin" or not text.startswith("/private/var/"):
            pytest.skip("the /var -> /private/var alias is macOS's")
        return Path(text[len("/private") :]), workspace
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)
    return alias / "data" / "ws", workspace


@pytest.mark.parametrize("spelling", ["symlinked-prefix", "var"])
@pytest.mark.parametrize("snapshot_side", ["unresolved", "resolved"])
def test_p03_snapshot_keys_in_either_spelling_of_the_workspace_still_verify(
    tmp_path, fingerprint_mode, spelling, snapshot_side
):
    """Snapshot keys are unresolved ``str(workspace / rel)``; reads resolve.

    A key mismatch would not raise: it would make every read unlinked on the
    platform whose temp or data directory sits behind a symlink.
    """

    unresolved, resolved = _spelled_workspaces(tmp_path, spelling)
    cfg = Config(data_dir=unresolved.parent)
    store = get_store(cfg.db_path)
    try:
        root = store.new_frame(kind="turn", project_id="default", status="ready")
        manager = ArtifactManager(
            data_dir=cfg.data_dir,
            store=store,
            workspace_for=lambda _frame: unresolved,
            broadcast=lambda *_args: None,
            guess_content_type=lambda _name: "text/csv",
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        session = SimpleNamespace(
            root_frame_id=root, project_id="default", workspace=unresolved
        )
        _generation(store, root, "python", sys.executable, "base")
        before = manager.snapshot(unresolved)
        (unresolved / "in.csv").write_text("x\n1\n", encoding="utf-8")
        source = manager.capture(session, 1, "cell-1", before, lambda e: None)

        snapshot_root, bind_root = (
            (unresolved, resolved)
            if snapshot_side == "unresolved"
            else (resolved, unresolved)
        )
        before_capture = manager.snapshot(unresolved)
        before_bind = manager.snapshot(snapshot_root)
        (unresolved / "out.csv").write_text("y\n", encoding="utf-8")
        derived = manager.capture(session, 2, "cell-2", before_capture, lambda e: None)
        reads = bind_cell_lineage(
            store,
            workspace=bind_root,
            artifacts=derived.artifacts,
            root_frame_id=root,
            project_id="default",
            producing_cell_id="cell-2",
            observed_reads=["in.csv"],
            before=before_bind,
        )

        assert reads == ["in.csv"]
        assert {
            row["version_id"]
            for row in store.lineage_inputs(derived.artifacts[0]["version_id"])
        } == {source.artifacts[0]["version_id"]}
    finally:
        store.close()


def test_p03_a_genuine_miss_does_not_resolve_every_snapshot_directory(
    nv07_world, monkeypatch
):
    """Write-then-read is common; its miss must stay an O(1) lookup."""

    world = nv07_world()
    _v1, v2 = _nv07_a_with_two_versions(world)

    def no_resolution(_self):
        raise AssertionError("the snapshot uses the binder's own spelling")

    before = world.manager.snapshot(world.workspace)
    (world.workspace / "made.csv").write_text("m\n", encoding="utf-8")
    capture = world.manager.capture(
        world.session, 3, "cell-3", before, lambda event: None
    )
    monkeypatch.setattr(
        notebook_lineage._BeforeIndex, "_resolve_keys", no_resolution  # noqa: SLF001
    )
    bind_cell_lineage(
        world.store,
        workspace=world.workspace,
        artifacts=capture.artifacts,
        root_frame_id=world.root,
        project_id="default",
        producing_cell_id="cell-3",
        observed_reads=["made.csv", "a.csv"],
        before=before,
    )

    made = capture.artifacts[0]["version_id"]
    assert _nv07_inputs(world.store, made) == {v2}


def test_p03_verified_file_digest_names_why_a_file_is_not_evidence(tmp_path):
    regular = tmp_path / "regular.csv"
    regular.write_bytes(b"abc")
    state = (
        *notebook_lineage._file_identity(regular.stat()),  # noqa: SLF001
        None,
    )
    digest, reason, spent = verified_file_digest(regular, max_bytes=16, expected=state)
    assert (digest, reason, spent) == (
        hashlib.sha256(b"abc").hexdigest(),
        "verified",
        3,
    )
    assert verified_file_digest(regular, max_bytes=2, expected=state)[1] == (
        "over_budget"
    )
    assert (
        verified_file_digest(regular, max_bytes=16, expected=(*state[:5], "0" * 64))[1]
        == "changed"
    )
    assert verified_file_digest(tmp_path / "gone.csv", max_bytes=16)[1] == "missing"
    (tmp_path / "link.csv").symlink_to(regular)
    assert verified_file_digest(tmp_path / "link.csv", max_bytes=16)[1] == "unreadable"
    assert verified_file_digest(tmp_path, max_bytes=16)[1] == "not_regular"
    regular.write_bytes(b"abcd")
    assert verified_file_digest(regular, max_bytes=16, expected=state)[1] == "changed"


def test_p03_a_real_cell_links_its_unchanged_reads_and_not_its_rewrites(tmp_path):
    """End to end through SessionRunner -> CellExecutionService and a real kernel.

    ``pathlib`` reads go through ``io.open``: the audit hook observes them, but
    the provenance hooks wrap only ``builtins.open``, so the out.csv <- in.csv
    edge can only come from the binder. ``opened.csv`` is opened and never
    read (a read-mode open counts as a read); ``rewrite.csv`` is read and then
    rewritten, and ``fresh.csv`` is written and then read: both stay unlinked.
    """

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        st = runner._state(fid, "default")  # noqa: SLF001

        def run(code, execution_id):
            with runner._session_execution(  # noqa: SLF001
                st,
                owner="agent",
                owner_id=execution_id,
                execution_id=execution_id,
                language="python",
                reason="P0-3 lineage",
            ):
                info = runner._execute_and_log(  # noqa: SLF001
                    st, code, "agent", lambda event: None
                )
            assert info["result"].get("error") is None, info["result"]
            return info, {item["filename"]: item for item in info["saved"]}

        _first, made = run(
            "from pathlib import Path\n"
            "Path('in.csv').write_text('v\\n1\\n')\n"
            "Path('opened.csv').write_text('o\\n')\n"
            "Path('rewrite.csv').write_text('r\\n1\\n')\n",
            "agent-1",
        )
        second, wrote = run(
            "from pathlib import Path\n"
            "text = Path('in.csv').read_text()\n"
            "handle = open('opened.csv')\n"
            "handle.close()\n"
            "old = Path('rewrite.csv').read_text()\n"
            "Path('rewrite.csv').write_text(old + '2\\n')\n"
            "Path('fresh.csv').write_text('f\\n')\n"
            "Path('fresh.csv').read_text()\n"
            "Path('out.csv').write_text(text.upper())\n",
            "agent-2",
        )

        cell_id = second["cell_id"]
        assert second["files_read"] == [
            "in.csv",
            "opened.csv",
            "rewrite.csv",
            "fresh.csv",
        ]
        bound = {
            made["in.csv"]["version_id"],
            made["opened.csv"]["version_id"],
        }
        for name in ("out.csv", "rewrite.csv", "fresh.csv"):
            rows = runner.store.lineage_inputs(
                wrote[name]["version_id"], producing_cell_id=cell_id
            )
            assert {row["version_id"] for row in rows} == bound, name
        # The rewritten input is history: never an input, never given an edge.
        assert made["rewrite.csv"]["version_id"] not in {
            row["version_id"]
            for name in ("out.csv", "rewrite.csv", "fresh.csv")
            for row in runner.store.lineage_inputs(wrote[name]["version_id"])
        }
        assert runner.store.lineage_inputs(made["rewrite.csv"]["version_id"]) == []
        # The durable Cell record keeps every observed read, linked or not.
        recorded = runner.store.cell_detail(cell_id)
        assert recorded["files_read"] == second["files_read"]
    finally:
        runner.close()


@pytest.mark.skipif(
    resolve_r_interpreter() is None, reason="no Rscript resolvable on this machine"
)
def test_p03_a_real_r_cell_links_its_unchanged_read_and_not_its_rewrite(tmp_path):
    """The same rule for R, whose tracers report normalizePath'd names."""

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        st = runner._state(fid, "default")  # noqa: SLF001

        def run(code, execution_id):
            with runner._session_execution(  # noqa: SLF001
                st,
                owner="agent",
                owner_id=execution_id,
                execution_id=execution_id,
                language="r",
                reason="P0-3 R lineage",
            ):
                info = runner._execute_and_log(  # noqa: SLF001
                    st, code, "agent", lambda event: None, language="r"
                )
            assert info["result"].get("error") is None, info["result"]
            return info, {item["filename"]: item for item in info["saved"]}

        _first, made = run(
            "writeLines(c('v', '1'), 'in.csv')\nwriteLines(c('r', '1'), 'rw.csv')",
            "agent-r1",
        )
        # read.csv is a traced reader; readLines(<name>) is not observed today
        # (its `con` is already a connection when the exit tracer runs).
        second, wrote = run(
            "df <- read.csv('in.csv')\n"
            "old <- read.csv('rw.csv')\n"
            "write.csv(rbind(old, data.frame(r = 2)), 'rw.csv', row.names = FALSE)\n"
            "write.csv(df, 'out.csv', row.names = FALSE)",
            "agent-r2",
        )

        cell_id = second["cell_id"]
        assert sorted(second["files_read"]) == ["in.csv", "rw.csv"]
        bound = {made["in.csv"]["version_id"]}
        for name in ("out.csv", "rw.csv"):
            rows = runner.store.lineage_inputs(
                wrote[name]["version_id"], producing_cell_id=cell_id
            )
            assert {row["version_id"] for row in rows} == bound, name
        assert runner.store.lineage_inputs(made["rw.csv"]["version_id"]) == []
    finally:
        runner.close()


@pytest.mark.parametrize("reverted", [False, True], ids=["head", "reverted"])
def test_p03_real_object_provenance_tags_only_the_bytes_a_read_saw(tmp_path, reverted):
    """``open().read()`` -> ``open('w').write()`` in a real kernel (D1).

    The provenance hooks resolve the read when it happens and the write
    reports it through ``host.prov_record``, independent of the binder. After
    a checkpoint revert the file holds V1's bytes while V2 is still the newest
    row at the path: that read must not be tagged V2. Without the revert it is
    V2, and the overwrite links to exactly V2.
    """

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        fid = runner.store.new_frame(kind="turn", project_id="default", status="ready")
        st = runner._state(fid, "default")  # noqa: SLF001
        cas = WorkspaceCAS(tmp_path / "cas")

        def run(code, execution_id):
            with runner._session_execution(  # noqa: SLF001
                st,
                owner="agent",
                owner_id=execution_id,
                execution_id=execution_id,
                language="python",
                reason="P0-3 object provenance",
            ):
                info = runner._execute_and_log(  # noqa: SLF001
                    st, code, "agent", lambda event: None
                )
            assert info["result"].get("error") is None, info["result"]
            return info, {item["filename"]: item for item in info["saved"]}

        _one, made_v1 = run("open('a.csv', 'w').write('v\\n1\\n')", "agent-1")
        tree_v1 = cas.capture(st.workspace)["tree_id"]
        _two, made_v2 = run("open('a.csv', 'w').write('v\\n1\\n2\\n')", "agent-2")
        v1, v2 = made_v1["a.csv"]["version_id"], made_v2["a.csv"]["version_id"]
        if reverted:
            tree_v2 = cas.capture(st.workspace)["tree_id"]
            applied = cas.restore(tree_v1, st.workspace, baseline_tree_id=tree_v2)
            assert applied["applied"] is True
            assert (st.workspace / "a.csv").read_text() == "v\n1\n"

        # The provenance writer reports when the handle closes.
        third, wrote = run(
            "with open('a.csv') as handle:\n"
            "    text = handle.read()\n"
            "with open('a.csv', 'w') as handle:\n"
            "    handle.write(text + '3\\n')\n"
            "with open('b.csv', 'w') as handle:\n"
            "    handle.write(text)\n",
            "agent-3",
        )

        cell_id = third["cell_id"]
        assert third["files_read"] == ["a.csv"]
        expected = set() if reverted else {v2}
        for name in ("a.csv", "b.csv"):
            inputs = {
                row["version_id"]
                for row in runner.store.lineage_inputs(
                    wrote[name]["version_id"], producing_cell_id=cell_id
                )
            }
            assert inputs == expected, name
            assert v2 not in inputs or not reverted
        assert runner.store.lineage_inputs(v1) == []
        assert runner.store.lineage_inputs(v2) == []
    finally:
        runner.close()
