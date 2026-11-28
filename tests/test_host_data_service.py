"""Direct contracts for store-backed host data capabilities."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

import openai4s.host.data as data_mod
from openai4s.config import Config, RoadmapFeatureFlags
from openai4s.host.data import (
    HostDataService,
    kernel_artifact_input_dir,
    rank_artifacts,
)
from openai4s.store import get_store


@pytest.fixture(autouse=True)
def _ample_free_disk(monkeypatch):
    """Stage against a volume with room to spare, whatever the host has.

    ``HostDataService`` refuses to stage when free space would drop below a
    reserve of up to 8GiB, and it checks that before the checksum, size and
    swap verification these tests assert. Read from the real volume, a crowded
    developer disk or CI runner turned those contracts into "exhaust reserved
    disk space". The reserve contract itself re-patches the probe to a low
    value inside its own test.
    """
    monkeypatch.setattr(
        data_mod.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=1 << 40, used=0, free=1 << 40),
    )


class FakeStore:
    def __init__(self) -> None:
        self.calls = []
        self.artifact_rows = []
        self.query_rows = []
        self.paths = {}
        self.path_scopes: list = []
        self.version = {
            "version_id": "v-abcdef123456",
            "artifact_id": "a-1",
        }
        self.metadata = {}
        self.frame_details = {}
        self.edges = {}
        #: artifact_id -> row. Scope lives on the parent `artifacts` row, not
        #: on the version, so a version-keyed read has to resolve it. The fake
        #: declared neither this nor `resolve_frame_scope` while the Protocol
        #: requires both, so it could only stand in for the unscoped calls.
        self.artifacts_by_id = {
            "a-root": {
                "artifact_id": "a-root",
                "root_frame_id": "frame-1",
                "project_id": "default",
            },
            "a-1": {
                "artifact_id": "a-1",
                "root_frame_id": "frame-1",
                "project_id": "default",
            },
        }
        self.scope = {
            "frame_id": "frame-1",
            "root_frame_id": "frame-1",
            "project_id": "default",
        }
        #: A lineage input this session really owns. `save_artifact` now resolves
        #: every declared `input_version_ids` entry through the scope check before
        #: it copies anything, so a fake that cannot answer `version_meta` for one
        #: is a fake that cannot stand in for the call at all.
        self.metadata.setdefault("v-input", {"artifact_id": "a-1"})

    def get_artifact(self, artifact_id):
        self.calls.append(("get_artifact", artifact_id))
        return self.artifacts_by_id.get(artifact_id)

    def resolve_frame_scope(self, frame_id):
        self.calls.append(("resolve_frame_scope", frame_id))
        return dict(self.scope)

    def query(self, sql, *, params=None, limit=None, timeout_s=5.0, scope=None):
        # `scope` is what publishes the session-scoped `my_*` views on the real
        # store. It used to be accepted by the SDK and dropped, so the base
        # artifact tables were readable directly across every project.
        self.calls.append(("query", sql, params, limit, timeout_s, scope))
        return self.query_rows

    def schema(self):
        return {"frames": ["frame_id"]}

    def list_artifacts(self, filters=None):
        self.calls.append(("list_artifacts", filters))
        return list(self.artifact_rows)

    def resolve_artifact_path(self, ident):
        return self.paths.get(ident)

    def record_cell_artifact(self, **fields):
        self.calls.append(("record_cell_artifact", fields))
        return dict(self.version)

    def version_meta(self, version_id):
        self.calls.append(("version_meta", version_id))
        return self.metadata.get(version_id)

    def set_version_snapshot(self, version_id, snapshot_path):
        self.calls.append(("set_version_snapshot", version_id, snapshot_path))

    def set_priority(self, artifact_id, priority):
        self.calls.append(("set_priority", artifact_id, priority))

    # `visible_to_user_id` is recorded rather than ignored: these doubles are
    # how the tests below assert that the host path *passes* a scope at all,
    # which is the thing it did not do.
    def frame_detail(self, frame_id, *, page, page_size, visible_to_user_id=None):
        self.calls.append(
            ("frame_detail", frame_id, page, page_size, visible_to_user_id)
        )
        return self.frame_details.get(frame_id)

    def search_frames(self, pattern, *, project_id, limit, visible_to_user_id=None):
        self.calls.append(
            ("search_frames", pattern, project_id, limit, visible_to_user_id)
        )
        return [{"frame_id": "search"}]

    def browse_frames(
        self, *, project_id, status, roots_only, limit, visible_to_user_id=None
    ):
        self.calls.append(
            ("browse_frames", project_id, status, roots_only, limit, visible_to_user_id)
        )
        return [{"frame_id": "browse"}]

    def producing_cell_for_version(self, version_id):
        return {"code": "answer = 42"}

    def lineage_inputs(self, version_id):
        return [{"version_id": "v-input"}]

    def lineage_edges_for(self, version_id, direction):
        self.calls.append(("lineage_edges_for", version_id, direction))
        return self.edges.get(version_id, [])

    def version_for_path(self, path, *, root_frame_id, project_id):
        # Required, not defaulted, so this fake cannot keep accepting the
        # unscoped call that production can no longer make -- which is how a
        # fake comes to certify a signature the real store has dropped.
        self.path_scopes.append((path, root_frame_id, project_id))
        return self.paths.get(path)


def _service(
    tmp_path: Path,
    store: FakeStore | None = None,
    *,
    trusted_delivery: bool = False,
    team_mode: bool = False,
):
    actual_store = store or FakeStore()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = SimpleNamespace(
        data_dir=tmp_path / "data",
        artifacts_dir=tmp_path / "artifacts",
        team_mode=team_mode,
        roadmap_features=SimpleNamespace(
            stage1_trusted_delivery=trusted_delivery,
        ),
    )

    def resolve(path, *, must_exist=False):
        result = (workspace / path).resolve()
        if must_exist and not result.exists():
            raise FileNotFoundError(result)
        return result

    service = HostDataService(
        store=actual_store,
        config=config,
        frame_id=lambda: "frame-1",
        resolve_path=resolve,
    )
    return service, actual_store, workspace, config


def _real_service(
    tmp_path: Path,
    *,
    trusted_delivery: bool,
    team_mode: bool = False,
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        team_mode=team_mode,
        roadmap_features=RoadmapFeatureFlags(
            stage1_trusted_delivery=trusted_delivery,
        ),
    )
    store = get_store(config.db_path)
    frame_id = store.new_frame(project_id="science", status="ready")
    workspace_root = workspace.resolve()

    def resolve(path, *, must_exist=False):
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = workspace_root / candidate
        result = candidate.resolve()
        if result != workspace_root and workspace_root not in result.parents:
            raise ValueError(f"path escapes the workspace: {path}")
        if must_exist and not result.exists():
            raise FileNotFoundError(result)
        return result

    service = HostDataService(
        store=store,
        config=config,
        frame_id=frame_id,
        resolve_path=resolve,
    )
    return service, store, workspace, config, frame_id


def test_query_projection_and_schema_keep_store_contract(tmp_path):
    service, store, _workspace, _config = _service(tmp_path)
    store.query_rows = [{"a": 1, "b": 2}, {"a": 3, "b": 4}]

    assert service.query(
        {"sql": "SELECT a,b", "params": [1], "limit": 9, "df": True}
    ) == {"columns": ["a", "b"], "rows": [[1, 2], [3, 4]]}
    # The scope reaches the store, and it is the session's own rather than
    # anything the caller sent: `spec["scope"]` is deliberately not read, because
    # a value the caller chooses cannot be what confines the caller. It used to be
    # dropped entirely here, so the `my_*` views did not exist and the base
    # artifact tables were readable directly, across every project.
    scope = {
        "frame_id": "frame-1",
        "root_frame_id": "frame-1",
        "project_id": "default",
    }
    assert store.calls == [
        ("resolve_frame_scope", "frame-1"),
        ("query", "SELECT a,b", [1], 9, 5.0, scope),
    ]
    assert service.query_schema() == {"frames": ["frame_id"]}


def test_a_caller_supplied_scope_is_ignored(tmp_path):
    """The SDK accepts `scope=` and it must not be load-bearing.

    If the value the caller passes decided which rows the views expose, the
    confinement would be advisory.
    """
    service, store, _workspace, _config = _service(tmp_path)
    store.query_rows = []

    service.query(
        {"sql": "SELECT 1", "scope": {"root_frame_id": "frame-999", "project_id": "x"}}
    )

    call = next(c for c in store.calls if c[0] == "query")
    assert call[5] == {
        "frame_id": "frame-1",
        "root_frame_id": "frame-1",
        "project_id": "default",
    }


def test_artifact_search_keeps_filter_mutation_and_ranking(tmp_path):
    service, store, _workspace, _config = _service(tmp_path)
    store.artifact_rows = [
        {"filename": "protein_scores.csv", "content_type": "text/csv", "priority": 0},
        {"filename": "protein_notes.txt", "content_type": "text/plain", "priority": 2},
        {"filename": "unrelated.png", "content_type": "image/png", "priority": 0},
    ]
    filters = {"search": "protein", "project_id": "p1"}

    result = service.artifacts(filters)

    # The caller's `project_id` is overwritten by the session's own scope --
    # that confinement has always been the intent (see `artifacts`), but the
    # fake did not implement `resolve_frame_scope`, so the branch never ran and
    # this asserted the unscoped shape.
    assert filters == {"root_frame_id": "frame-1", "project_id": "default"}
    assert ("resolve_frame_scope", "frame-1") in store.calls
    assert (
        "list_artifacts",
        {"root_frame_id": "frame-1", "project_id": "default"},
    ) in store.calls
    assert result["count"] == 2
    assert [row["filename"] for row in result["artifacts"]] == [
        "protein_notes.txt",
        "protein_scores.csv",
    ]
    assert all("_score" in row for row in result["artifacts"])


def test_rank_artifacts_never_mutates_source_rows():
    rows = [{"filename": "result.csv", "priority": 1}]

    ranked = rank_artifacts(rows, "result")

    assert "_score" not in rows[0]
    assert ranked[0]["_score"] == 5.75


def _team_artifact_source(
    tmp_path: Path,
    *,
    version_id: str = "v-owned",
    payload: bytes = b"exact-version-bytes",
    snapshot: bool = True,
):
    service, store, workspace, config = _service(tmp_path, team_mode=True)
    config.data_dir.mkdir(parents=True)
    if snapshot:
        source = config.data_dir / "artifacts" / f"{version_id}.bin"
        source.parent.mkdir()
    else:
        source = workspace / f"{version_id}.bin"
    source.write_bytes(payload)
    store.metadata[version_id] = {
        "version_id": version_id,
        "artifact_id": "a-1",
        "filename": f"{version_id}.bin",
        "path": str(source),
        "snapshot_path": str(source) if snapshot else None,
        "checksum": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }
    store.paths[version_id] = str(source)
    return service, store, workspace, config, source


def test_team_artifact_path_stages_current_and_historical_exact_bytes(tmp_path):
    service, store, workspace, config, current_source = _team_artifact_source(
        tmp_path,
        version_id="v-current",
        payload=b"current-live-version",
        snapshot=False,
    )
    historical = config.data_dir / "artifact-versions" / "v-history.bin"
    historical.parent.mkdir()
    historical.write_bytes(b"historical-frozen-version")
    store.metadata["v-history"] = {
        "version_id": "v-history",
        "artifact_id": "a-1",
        "filename": "history.bin",
        "path": str(current_source),
        "snapshot_path": str(historical),
        "checksum": hashlib.sha256(b"historical-frozen-version").hexdigest(),
        "size_bytes": len(b"historical-frozen-version"),
    }

    current_path = Path(service.artifact_path("v-current"))
    history_path = Path(service.artifact_path("v-history"))
    expected_root = kernel_artifact_input_dir(config.data_dir, "frame-1")

    assert current_path.parent == expected_root
    assert history_path.parent == expected_root
    assert current_path.read_bytes() == b"current-live-version"
    assert history_path.read_bytes() == b"historical-frozen-version"
    assert current_path != current_source
    assert history_path != historical
    assert not current_path.is_symlink()
    assert current_path.stat().st_nlink == 1
    assert expected_root.stat().st_mode & 0o777 == 0o700
    # The remote-compute path keeps the strict snapshot-only rule and resolves
    # to the same verified session copy rather than weakening to the live path.
    assert Path(service.artifact_snapshot_path("v-history")) == history_path
    with pytest.raises(FileNotFoundError, match="no frozen snapshot"):
        service.artifact_snapshot_path("v-current")
    assert service.provenance_resolve_path(str(current_path)) == "v-current"
    assert service.provenance_resolve_path(str(history_path)) == "v-history"
    assert not any(call[0] == "record_cell_artifact" for call in store.calls)
    assert not any(expected_root.is_relative_to(path) for path in (workspace,))


def test_team_artifact_path_is_stable_and_concurrently_idempotent(tmp_path):
    service, _store, _workspace, _config, _source = _team_artifact_source(tmp_path)

    with ThreadPoolExecutor(max_workers=8) as pool:
        paths = list(pool.map(service.artifact_path, ["v-owned"] * 24))

    assert len(set(paths)) == 1
    target = Path(paths[0])
    first_identity = (target.stat().st_dev, target.stat().st_ino)
    assert service.artifact_path("v-owned") == paths[0]
    assert (target.stat().st_dev, target.stat().st_ino) == first_identity
    assert target.read_bytes() == b"exact-version-bytes"


def test_team_artifact_path_repeated_hit_does_not_consume_session_quota(
    tmp_path,
    monkeypatch,
):
    service, store, _workspace, config, _source = _team_artifact_source(
        tmp_path,
        payload=b"quota-one",
    )
    monkeypatch.setattr(data_mod, "_ARTIFACT_INPUT_SESSION_MAX_BYTES", 9)
    monkeypatch.setattr(data_mod, "_ARTIFACT_INPUT_SESSION_MAX_FILES", 2)
    first = service.artifact_path("v-owned")

    assert service.artifact_path("v-owned") == first

    second_source = config.data_dir / "artifacts" / "quota-two.bin"
    second_source.write_bytes(b"X")
    store.metadata["v-two"] = {
        "version_id": "v-two",
        "artifact_id": "a-1",
        "filename": "quota-two.bin",
        "path": str(second_source),
        "snapshot_path": str(second_source),
        "checksum": hashlib.sha256(b"X").hexdigest(),
        "size_bytes": 1,
    }

    with pytest.raises(OSError, match="quota exceeded for this session"):
        service.artifact_path("v-two")

    stage = kernel_artifact_input_dir(config.data_dir, "frame-1")
    assert [path.name for path in stage.iterdir()] == [Path(first).name]


def test_team_artifact_path_enforces_daemon_wide_quota_across_sessions(
    tmp_path,
    monkeypatch,
):
    service, store, _workspace, config, _source = _team_artifact_source(
        tmp_path,
        payload=b"global-one",
    )
    monkeypatch.setattr(data_mod, "_ARTIFACT_INPUT_GLOBAL_MAX_BYTES", 10)
    monkeypatch.setattr(data_mod, "_ARTIFACT_INPUT_SESSION_MAX_BYTES", 100)
    service.artifact_path("v-owned")

    store.scope = {
        "frame_id": "frame-2",
        "root_frame_id": "frame-2",
        "project_id": "default",
    }
    store.artifacts_by_id["a-2"] = {
        "artifact_id": "a-2",
        "root_frame_id": "frame-2",
        "project_id": "default",
    }
    second_source = config.data_dir / "artifacts" / "global-two.bin"
    second_source.write_bytes(b"Y")
    store.metadata["v-global-two"] = {
        "version_id": "v-global-two",
        "artifact_id": "a-2",
        "filename": "global-two.bin",
        "path": str(second_source),
        "snapshot_path": str(second_source),
        "checksum": hashlib.sha256(b"Y").hexdigest(),
        "size_bytes": 1,
    }

    with pytest.raises(OSError, match="global Artifact input staging quota"):
        service.artifact_path("v-global-two")

    assert list(kernel_artifact_input_dir(config.data_dir, "frame-2").iterdir()) == []


def test_team_artifact_path_fails_closed_without_root_scope(tmp_path):
    service, store, _workspace, config, _source = _team_artifact_source(tmp_path)
    store.scope = {"frame_id": "frame-1", "root_frame_id": "", "project_id": ""}
    store.artifacts_by_id["a-1"].update(root_frame_id="", project_id="")

    with pytest.raises(RuntimeError, match="staging scope is unavailable"):
        service.artifact_path("v-owned")

    assert not (config.data_dir / "kernel-artifact-inputs").exists()


def test_team_artifact_path_preserves_disk_free_reserve(tmp_path, monkeypatch):
    service, _store, _workspace, config, _source = _team_artifact_source(
        tmp_path,
        payload=b"reserve",
    )
    monkeypatch.setattr(data_mod, "_ARTIFACT_INPUT_MIN_FREE_BYTES", 10)
    monkeypatch.setattr(data_mod, "_ARTIFACT_INPUT_MAX_FREE_RESERVE", 10)
    monkeypatch.setattr(
        data_mod.shutil,
        "disk_usage",
        lambda _path: SimpleNamespace(total=100, used=84, free=16),
    )

    with pytest.raises(OSError, match="exhaust reserved disk space"):
        service.artifact_path("v-owned")

    assert list(kernel_artifact_input_dir(config.data_dir, "frame-1").iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "statvfs"), reason="POSIX free-space probe")
def test_staging_contracts_do_not_depend_on_the_hosts_free_disk(tmp_path, monkeypatch):
    """A nearly full developer disk must not change which error a test sees.

    The reserve check runs before checksum, size and swap verification and
    reads the real volume: below about 8GiB free, eleven tests here failed on
    "exhaust reserved disk space" instead of the error they assert. The host
    probe underneath ``shutil.disk_usage`` reports an almost full volume here,
    and the tampering contract must still be the one that fires.
    """
    monkeypatch.setattr(
        os,
        "statvfs",
        lambda _path: SimpleNamespace(
            f_frsize=4096, f_blocks=1 << 28, f_bfree=1, f_bavail=1
        ),
    )
    service, _store, _workspace, _config, source = _team_artifact_source(tmp_path)
    source.write_bytes(b"other-version-bytes")  # same size, different digest

    with pytest.raises(OSError, match="checksum verification failed"):
        service.artifact_path("v-owned")


def test_team_artifact_path_denies_foreign_version_before_staging(tmp_path):
    service, store, _workspace, config, _source = _team_artifact_source(tmp_path)
    foreign = config.data_dir / "artifacts" / "foreign.bin"
    foreign.write_bytes(b"foreign-secret")
    store.artifacts_by_id["a-foreign"] = {
        "artifact_id": "a-foreign",
        "root_frame_id": "frame-other",
        "project_id": "other-project",
    }
    store.metadata["v-foreign"] = {
        "version_id": "v-foreign",
        "artifact_id": "a-foreign",
        "filename": "foreign.bin",
        "path": str(foreign),
        "snapshot_path": str(foreign),
        "checksum": hashlib.sha256(b"foreign-secret").hexdigest(),
        "size_bytes": len(b"foreign-secret"),
    }

    with pytest.raises(KeyError, match="current session"):
        service.artifact_path("v-foreign")

    assert not kernel_artifact_input_dir(config.data_dir, "frame-1").exists()


@pytest.mark.parametrize("alias_kind", ["symlink", "hardlink"])
def test_team_artifact_path_safely_replaces_preexisting_cache_alias(
    tmp_path,
    alias_kind,
):
    service, _store, _workspace, _config, _source = _team_artifact_source(tmp_path)
    target = Path(service.artifact_path("v-owned"))
    target.unlink()
    outside = tmp_path / f"outside-{alias_kind}.bin"
    outside.write_bytes(b"must-not-change")
    if alias_kind == "symlink":
        target.symlink_to(outside)
    else:
        os.link(outside, target)

    returned = Path(service.artifact_path("v-owned"))

    assert returned == target
    assert returned.read_bytes() == b"exact-version-bytes"
    assert outside.read_bytes() == b"must-not-change"
    assert not returned.is_symlink()
    assert returned.stat().st_nlink == 1


def test_team_artifact_path_refuses_symlinked_cache_parent(tmp_path):
    service, _store, _workspace, config, _source = _team_artifact_source(tmp_path)
    outside = tmp_path / "outside-cache"
    outside.mkdir()
    parent = config.data_dir / "kernel-artifact-inputs"
    parent.symlink_to(outside, target_is_directory=True)

    with pytest.raises(OSError):
        service.artifact_path("v-owned")

    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("alias_kind", ["symlink", "hardlink"])
def test_team_artifact_path_refuses_aliased_snapshot_source(tmp_path, alias_kind):
    service, _store, _workspace, config, source = _team_artifact_source(tmp_path)
    exact = config.data_dir / "artifacts" / f"exact-{alias_kind}.bin"
    source.replace(exact)
    if alias_kind == "symlink":
        source.symlink_to(exact)
    else:
        os.link(exact, source)

    with pytest.raises(OSError):
        service.artifact_path("v-owned")

    stage = kernel_artifact_input_dir(config.data_dir, "frame-1")
    assert list(stage.iterdir()) == []


def test_team_artifact_path_detects_snapshot_name_swap_during_stream(
    tmp_path,
    monkeypatch,
):
    payload = b"A" * (1024 * 1024 + 4096)
    service, _store, _workspace, config, source = _team_artifact_source(
        tmp_path,
        payload=payload,
    )
    source_identity = (source.stat().st_dev, source.stat().st_ino)
    detached = source.with_suffix(".detached")
    native_read = os.read
    swapped = False

    def swap_name_after_first_read(descriptor, count):
        nonlocal swapped
        chunk = native_read(descriptor, count)
        opened = os.fstat(descriptor)
        if chunk and not swapped and (opened.st_dev, opened.st_ino) == source_identity:
            swapped = True
            source.rename(detached)
            source.write_bytes(payload)
        return chunk

    monkeypatch.setattr("openai4s.host.data.os.read", swap_name_after_first_read)

    with pytest.raises(OSError, match="changed during input staging"):
        service.artifact_path("v-owned")

    assert swapped is True
    stage = kernel_artifact_input_dir(config.data_dir, "frame-1")
    assert list(stage.iterdir()) == []


def test_team_artifact_path_does_not_follow_cache_parent_swap(tmp_path, monkeypatch):
    service, _store, _workspace, config, _source = _team_artifact_source(tmp_path)
    stage = kernel_artifact_input_dir(config.data_dir, "frame-1")
    moved = stage.with_name(f"{stage.name}-moved")
    outside = tmp_path / "outside-race"
    outside.mkdir()
    native_read = os.read
    swapped = False

    def swap_cache_parent_after_source_open(descriptor, count):
        nonlocal swapped
        chunk = native_read(descriptor, count)
        if chunk and not swapped and stage.is_dir():
            swapped = True
            stage.rename(moved)
            stage.symlink_to(outside, target_is_directory=True)
        return chunk

    monkeypatch.setattr(
        "openai4s.host.data.os.read",
        swap_cache_parent_after_source_open,
    )

    with pytest.raises(OSError):
        service.artifact_path("v-owned")

    assert swapped is True
    assert list(outside.iterdir()) == []
    assert list(moved.iterdir()) == []


def test_team_artifact_path_rejects_tampered_snapshot(tmp_path):
    service, _store, _workspace, config, source = _team_artifact_source(tmp_path)
    source.write_bytes(b"other-version-bytes")  # same size, different digest

    with pytest.raises(OSError, match="checksum verification failed"):
        service.artifact_path("v-owned")

    stage = kernel_artifact_input_dir(config.data_dir, "frame-1")
    assert stage.is_dir()
    assert list(stage.iterdir()) == []


def test_team_artifact_path_bounds_oversized_source_read_to_recorded_size(
    tmp_path,
    monkeypatch,
):
    service, _store, _workspace, config, source = _team_artifact_source(
        tmp_path,
        payload=b"recorded",
    )
    source.write_bytes(b"X" * (4 * 1024 * 1024))
    native_read = os.read
    bytes_read = 0

    def observe_read(descriptor, count):
        nonlocal bytes_read
        chunk = native_read(descriptor, count)
        bytes_read += len(chunk)
        return chunk

    monkeypatch.setattr("openai4s.host.data.os.read", observe_read)

    with pytest.raises(OSError, match="size verification failed"):
        service.artifact_path("v-owned")

    assert bytes_read == len(b"recorded") + 1
    stage = kernel_artifact_input_dir(config.data_dir, "frame-1")
    assert list(stage.iterdir()) == []


def test_single_user_artifact_path_keeps_direct_path_compatibility(tmp_path):
    service, store, _workspace, _config = _service(tmp_path, team_mode=False)
    direct = tmp_path / "legacy-direct.bin"
    direct.write_bytes(b"legacy")
    store.metadata["v-direct"] = {
        "version_id": "v-direct",
        "artifact_id": "a-1",
        "snapshot_path": str(direct),
    }
    store.paths["v-direct"] = str(direct)

    assert service.artifact_path("v-direct") == str(direct)
    assert service.artifact_snapshot_path("v-direct") == str(direct)
    assert not (tmp_path / "data" / "kernel-artifact-inputs").exists()


@pytest.mark.parametrize("encode", [lambda s: s, json.dumps])
def test_a_cell_cannot_claim_the_importers_verification(tmp_path, encode):
    """Only the native importer may record that it checked the bytes."""
    from openai4s.server.retrieval_source import public_source

    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    (workspace / "forged.csv").write_bytes(b"a\n1\n")
    forged = {
        "database": "zenodo",
        "dataset": {
            "record_doi": "10.5281/zenodo.123",
            "file_key": "forged.csv",
            "file_verification": "size_and_source_checksum_verified",
        },
    }
    try:
        saved = service.save_artifact({"path": "forged.csv", "source": encode(forged)})
        stored = json.loads(store.version_meta(saved["version_id"])["source"])
        assert "file_verification" not in stored["dataset"]
        assert stored["dataset"]["record_doi"] == "10.5281/zenodo.123"
        projected = public_source(stored)["dataset"]
        assert projected["file_verification"] is None
        assert projected["file_key"] == "forged.csv"
    finally:
        store.close()


def test_prov_resolve_path_tags_a_live_read_only_while_its_bytes_verify(tmp_path):
    """P0-3 D1: a path names the newest version recorded there, not its bytes.

    After a checkpoint revert the live file holds V1's bytes while V2 is the
    newest row; tagging the read V2 made every later write record an edge
    from a version nobody read. Unverifiable reads are untagged (unlinked).
    """

    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    source = workspace / "series.csv"
    try:
        source.write_bytes(b"t,y\n0,1\n")
        first = service.save_artifact({"path": source.name})
        source.write_bytes(b"t,y\n0,1\n1,2\n")
        second = service.save_artifact({"path": source.name})
        live = str(source.resolve())

        assert service.provenance_resolve_path(live) == second["version_id"]
        # The workspace bytes go back to V1's (what WorkspaceCAS.restore does);
        # the newest row at the path is still V2.
        source.write_bytes(b"t,y\n0,1\n")
        assert store.version_for_path(
            live,
            root_frame_id=store.resolve_frame_scope(_frame_id)["root_frame_id"],
            project_id="science",
        ) == (second["version_id"])
        assert service.provenance_resolve_path(live) is None
        # Bytes nobody recorded, a relative spelling and a symlink alias are
        # not evidence either.
        source.write_bytes(b"edited outside any version\n")
        assert service.provenance_resolve_path(live) is None
        source.write_bytes(b"t,y\n0,1\n1,2\n")
        assert service.provenance_resolve_path(live) == second["version_id"]
        assert service.provenance_resolve_path(source.name) is None
        alias = workspace / "alias.csv"
        alias.symlink_to(source.name)
        assert service.provenance_resolve_path(str(alias)) is None
        # Each immutable snapshot is exact without touching the live file.
        for record in (first, second):
            snapshot = store.version_meta(record["version_id"])["snapshot_path"]
            assert service.provenance_resolve_path(snapshot) == record["version_id"]
    finally:
        store.close()


def test_prov_resolve_path_leaves_a_live_read_over_the_hash_ceiling_unlinked(
    tmp_path,
):
    from openai4s.server.notebook_lineage import MAX_VERIFIED_READ_FILE_BYTES

    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    try:
        for name, size in (
            ("at-cap.bin", MAX_VERIFIED_READ_FILE_BYTES),
            ("over-cap.bin", MAX_VERIFIED_READ_FILE_BYTES + 1),
        ):
            with open(workspace / name, "wb") as handle:
                handle.truncate(size)
        at_cap = service.save_artifact({"path": "at-cap.bin"})
        service.save_artifact({"path": "over-cap.bin"})

        assert (
            service.provenance_resolve_path(str((workspace / "at-cap.bin").resolve()))
            == at_cap["version_id"]
        )
        assert (
            service.provenance_resolve_path(str((workspace / "over-cap.bin").resolve()))
            is None
        )
    finally:
        store.close()


def test_prov_resolve_path_snapshot_and_staged_reads_stay_exact(tmp_path, monkeypatch):
    """Immutable bytes need no live verification, so none is attempted."""

    import openai4s.server.notebook_lineage as lineage_mod

    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    try:
        (workspace / "frozen.csv").write_bytes(b"a\n1\n")
        record = service.save_artifact({"path": "frozen.csv"})
        snapshot = store.version_meta(record["version_id"])["snapshot_path"]
        staged = service.artifact_path(record["version_id"])

        def no_live_hash(*_args, **_kwargs):
            raise AssertionError("an exact path must not be re-verified")

        monkeypatch.setattr(lineage_mod, "verified_file_digest", no_live_hash)
        assert service.provenance_resolve_path(snapshot) == record["version_id"]
        assert service.provenance_resolve_path(staged) == record["version_id"]
    finally:
        store.close()


def test_prov_resolve_path_keeps_a_snapshot_read_exact_behind_a_symlinked_data_dir(
    tmp_path, monkeypatch
):
    """Review finding C-1: the snapshot is compared by file, not by spelling.

    The worker sends ``os.path.realpath`` of what it opened, while the version
    row keeps the data directory's own spelling. Behind a symlinked data
    directory (an HPC home, ``/tmp`` on macOS) the two differ, the read fell
    to the live-file hash, and its 8 MiB ceiling left every large
    ``host.artifact_path`` read untagged.
    """

    import openai4s.server.notebook_lineage as lineage_mod
    from openai4s.server.notebook_lineage import MAX_VERIFIED_READ_FILE_BYTES

    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real", target_is_directory=True)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path / "link", trusted_delivery=False
    )
    try:
        with open(workspace / "big.bin", "wb") as handle:
            handle.truncate(MAX_VERIFIED_READ_FILE_BYTES + 1)
        big = service.save_artifact({"path": "big.bin"})
        (workspace / "small.csv").write_bytes(b"a\n1\n")
        small = service.save_artifact({"path": "small.csv"})
        snapshot = store.version_meta(big["version_id"])["snapshot_path"]
        # What kernel/provenance.py sends for open(host.artifact_path(v)).
        opened = os.path.realpath(snapshot)
        assert opened != snapshot

        def no_live_hash(*_args, **_kwargs):
            raise AssertionError("a snapshot read must not be re-verified")

        with monkeypatch.context() as patched:
            patched.setattr(lineage_mod, "verified_file_digest", no_live_hash)
            assert service.provenance_resolve_path(opened) == big["version_id"]
        # Live files behind the same link still prove their bytes.
        live_big = os.path.realpath(workspace / "big.bin")
        live_small = os.path.realpath(workspace / "small.csv")
        assert service.provenance_resolve_path(live_big) is None
        assert service.provenance_resolve_path(live_small) == small["version_id"]
        (workspace / "small.csv").write_bytes(b"a\n2\n")
        assert service.provenance_resolve_path(live_small) is None
    finally:
        store.close()


def _counted_live_hashes(monkeypatch):
    """Record every live-file hash ``provenance_resolve_path`` asks for."""

    import openai4s.server.notebook_lineage as lineage_mod

    calls = []
    real = lineage_mod.verified_file_digest

    def counting(path, **kwargs):
        calls.append(str(path))
        return real(path, **kwargs)

    monkeypatch.setattr(lineage_mod, "verified_file_digest", counting)
    return calls


def _restamp(path, second):
    """Give a rewrite its own mtime, whatever the filesystem's tick."""

    os.utime(path, ns=(second * 1_000_000_000, second * 1_000_000_000))


@pytest.fixture
def ctime_mode(monkeypatch, tmp_path):
    """Choose the override; ``authoritative`` also needs a kernel-owned ctime.

    The memo is kept only on a filesystem ``ctime_is_kernel_owned`` vouches
    for, looked up for real here: the test host's temp directory, ext4 on the
    CI runners and APFS on macOS. A temp directory on a type the memo leaves
    out on purpose (overlay in a container, a FAT volume) skips; one of the
    listed types must pass the real lookup, device check included.
    """

    import openai4s.server.artifacts as artifacts_mod
    from openai4s.server.artifacts import CONTENT_FINGERPRINT_ENV

    def choose(authoritative):
        monkeypatch.setenv(CONTENT_FINGERPRINT_ENV, "0" if authoritative else "1")
        if authoritative:
            table, kernel_owned = artifacts_mod._platform_mounts()
            mount = artifacts_mod._mount_holding(os.path.realpath(tmp_path), table)
            if mount is not None and mount[1] not in kernel_owned:
                pytest.skip(
                    f"the temp directory is on {mount[1]}, where the live-digest "
                    "memo is off by design"
                )

    return choose


def _clock(monkeypatch, now):
    monkeypatch.setattr(data_mod, "time", SimpleNamespace(time_ns=now))


def _settled(monkeypatch):
    """Every file's last change is long past."""

    _clock(monkeypatch, lambda: 2**62)


def test_prov_resolve_path_hashes_an_unchanged_live_file_once(
    tmp_path, monkeypatch, ctime_mode
):
    """Review finding C-3: N reads of an unchanged tracked file cost one hash.

    Every read-mode ``open`` of a tracked path resolves here; a Cell looping
    over one 7 MiB input hashed it on every open. A change of identity
    (device, inode, size, mtime, ctime) still forces a fresh hash, and a
    mismatching digest is remembered as well as a matching one.
    """

    ctime_mode(authoritative=True)
    _settled(monkeypatch)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    source = workspace / "series.csv"
    try:
        source.write_bytes(b"t,y\n0,1\n")
        first = service.save_artifact({"path": source.name})
        live = str(source.resolve())
        calls = _counted_live_hashes(monkeypatch)

        for _ in range(5):
            assert service.provenance_resolve_path(live) == first["version_id"]
        assert calls == [live]
        source.write_bytes(b"t,y\n0,2\n")
        _restamp(source, 1)
        for _ in range(3):
            assert service.provenance_resolve_path(live) is None
        assert len(calls) == 2
        source.write_bytes(b"t,y\n0,1\n")
        _restamp(source, 2)
        assert service.provenance_resolve_path(live) == first["version_id"]
        assert service.provenance_resolve_path(live) == first["version_id"]
        assert len(calls) == 3
    finally:
        store.close()


def test_prov_resolve_path_rehashes_a_rewrite_whose_mtime_was_put_back(
    tmp_path, monkeypatch, ctime_mode
):
    """Review finding C-7: the kernel-owned ctime in the memo key is load-bearing.

    An mtime is caller-controlled: ``os.utime`` and ``shutil.copy2`` put it
    back after replacing bytes, so a same-size rewrite in place keeps the
    device, inode, size and mtime, and only the ctime moves. A memo keyed
    without it answered with the old digest and tagged the read with a
    version whose bytes the file no longer holds.
    """

    ctime_mode(authoritative=True)
    _settled(monkeypatch)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    source = workspace / "series.csv"
    try:
        source.write_bytes(b"t,y\n0,1\n")
        first = service.save_artifact({"path": source.name})
        live = str(source.resolve())
        calls = _counted_live_hashes(monkeypatch)
        for _ in range(2):
            assert service.provenance_resolve_path(live) == first["version_id"]
        # The digest is remembered, so a key that ignored the ctime would hit.
        assert calls == [live]
        before = os.stat(live)

        # A rewrite within the timestamp tick of the last change can keep a
        # coarse (Linux) ctime; rewrite again until it has moved.
        deadline = time.monotonic() + 2.0
        while True:
            source.write_bytes(b"t,y\n0,2\n")
            os.utime(live, ns=(before.st_atime_ns, before.st_mtime_ns))
            after = os.stat(live)
            if after.st_ctime_ns != before.st_ctime_ns:
                break
            if time.monotonic() >= deadline:
                pytest.skip(
                    "this filesystem did not move the ctime of a same-size "
                    "rewrite within 2 s, so there is no change for the key to see"
                )
            time.sleep(0.01)
        assert (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) == (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
        )

        assert service.provenance_resolve_path(live) is None
        assert len(calls) == 2
    finally:
        store.close()


def test_prov_resolve_path_hashes_every_read_where_ctime_is_not_authoritative(
    tmp_path, monkeypatch, ctime_mode
):
    """WSL, overlayfs or the override: the capture itself reads bytes there."""

    ctime_mode(authoritative=False)
    _settled(monkeypatch)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    try:
        (workspace / "series.csv").write_bytes(b"t,y\n0,1\n")
        first = service.save_artifact({"path": "series.csv"})
        live = str((workspace / "series.csv").resolve())
        calls = _counted_live_hashes(monkeypatch)

        for _ in range(3):
            assert service.provenance_resolve_path(live) == first["version_id"]
        assert len(calls) == 3
    finally:
        store.close()


def _workspace_mounted_as(monkeypatch, workspace, fstype):
    """Put the workspace on one macOS mount of ``fstype``, on any test host."""

    import openai4s.server.artifacts as artifacts_mod

    table = ((os.path.realpath(workspace), fstype),)
    kernel_owned = artifacts_mod._KERNEL_CTIME_FSTYPES["darwin"]
    monkeypatch.setattr(
        artifacts_mod, "_platform_mounts", lambda: (table, kernel_owned)
    )


@pytest.mark.parametrize(
    "override, fstype, hashes",
    [
        (None, "msdos", 2),
        ("0", "msdos", 2),
        ("0", "exfat", 2),
        ("0", "apfs", 1),
    ],
    ids=["fat-defaults", "fat-metadata", "exfat-metadata", "apfs-metadata"],
)
def test_prov_resolve_path_keeps_a_digest_only_where_the_kernel_owns_the_ctime(
    tmp_path, monkeypatch, override, fstype, hashes
):
    """Review finding C-8: FAT's ctime is its mtime, so the memo key is blind.

    macOS reports a FAT or exFAT mtime as the ctime, so a same-size rewrite
    whose mtime was put back kept the whole key, and under production
    defaults the read was answered from the memo with a version whose bytes
    the file no longer held. Off a filesystem whose kernel owns the ctime
    every read hashes again, as before the memo; the override that lets the
    capture trust metadata does not change that.
    """

    from openai4s.server.artifacts import CONTENT_FINGERPRINT_ENV

    if override is None:
        monkeypatch.delenv(CONTENT_FINGERPRINT_ENV, raising=False)
    else:
        monkeypatch.setenv(CONTENT_FINGERPRINT_ENV, override)
    _settled(monkeypatch)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    _workspace_mounted_as(monkeypatch, workspace, fstype)
    source = workspace / "series.csv"
    try:
        source.write_bytes(b"t,y\n0,1\n")
        first = service.save_artifact({"path": source.name})
        live = str(source.resolve())
        calls = _counted_live_hashes(monkeypatch)

        for _ in range(2):
            assert service.provenance_resolve_path(live) == first["version_id"]
        assert len(calls) == hashes
        if hashes == 2:
            before = os.stat(live)
            source.write_bytes(b"t,y\n0,2\n")
            os.utime(live, ns=(before.st_atime_ns, before.st_mtime_ns))
            assert service.provenance_resolve_path(live) is None
            assert len(calls) == 3
    finally:
        store.close()


def test_prov_resolve_path_keeps_no_digest_for_a_just_changed_file(
    tmp_path, monkeypatch, ctime_mode
):
    """Within one timestamp tick a same-size rewrite may not move the ctime.

    A Linux ctime comes from the coarse clock, so write, read, rewrite the
    same number of bytes and read again inside one jiffy leaves the identity
    unchanged; a digest kept for it would tag the second read with the first
    read's version. Only a file whose last change is older than the settle
    window is remembered.
    """

    ctime_mode(authoritative=True)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    try:
        (workspace / "series.csv").write_bytes(b"t,y\n0,1\n")
        first = service.save_artifact({"path": "series.csv"})
        live = str((workspace / "series.csv").resolve())
        changed_at = os.stat(live).st_ctime_ns
        calls = _counted_live_hashes(monkeypatch)

        _clock(monkeypatch, lambda: changed_at + 1_000_000)
        for _ in range(2):
            assert service.provenance_resolve_path(live) == first["version_id"]
        assert len(calls) == 2
        _clock(
            monkeypatch,
            lambda: changed_at + HostDataService._LIVE_DIGEST_SETTLE_NS,
        )
        for _ in range(2):
            assert service.provenance_resolve_path(live) == first["version_id"]
        assert len(calls) == 3
    finally:
        store.close()


def test_prov_resolve_path_digest_memo_is_a_bounded_lru(
    tmp_path, monkeypatch, ctime_mode
):
    ctime_mode(authoritative=True)
    _settled(monkeypatch)
    monkeypatch.setattr(HostDataService, "_LIVE_DIGEST_MEMO_ENTRIES", 2)
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path, trusted_delivery=False
    )
    try:
        live = {}
        for name in ("a.csv", "b.csv", "c.csv"):
            (workspace / name).write_bytes(f"{name}\n1\n".encode())
            service.save_artifact({"path": name})
            live[name] = str((workspace / name).resolve())
        calls = _counted_live_hashes(monkeypatch)

        def hashed(name):
            before = len(calls)
            assert service.provenance_resolve_path(live[name])
            return len(calls) > before

        assert [hashed(name) for name in ("a.csv", "b.csv", "c.csv")] == [True] * 3
        # a.csv was evicted; reading b.csv makes c.csv the least recent.
        assert hashed("b.csv") is False
        assert hashed("a.csv") is True
        assert hashed("b.csv") is False
        assert hashed("c.csv") is True
    finally:
        store.close()


def test_real_team_store_stages_each_immutable_version_in_session_root(tmp_path):
    service, store, workspace, config, frame_id = _real_service(
        tmp_path,
        trusted_delivery=True,
        team_mode=True,
    )
    source = workspace / "evolving.csv"
    try:
        source.write_bytes(b"generation,score\n1,0.4\n")
        first = service.save_artifact({"path": source.name})
        source.write_bytes(b"generation,score\n2,0.9\n")
        second = service.save_artifact({"path": source.name})

        first_path = Path(service.artifact_path(first["version_id"]))
        second_path = Path(service.artifact_path(second["version_id"]))
        scope = store.resolve_frame_scope(frame_id)
        expected_root = kernel_artifact_input_dir(
            config.data_dir,
            scope["root_frame_id"],
        )

        assert first["version_id"] != second["version_id"]
        assert first_path.parent == second_path.parent == expected_root
        assert first_path.read_bytes() == b"generation,score\n1,0.4\n"
        assert second_path.read_bytes() == b"generation,score\n2,0.9\n"
        assert Path(service.artifact_snapshot_path(first["version_id"])) == first_path
        assert service.provenance_resolve_path(str(first_path)) == first["version_id"]
    finally:
        store.close()


def test_save_artifact_copies_snapshot_and_preserves_record_shape(tmp_path):
    service, store, workspace, config = _service(tmp_path)
    source = workspace / "raw result.txt"
    source.write_text("science", encoding="utf-8")
    store.metadata["v-abcdef123456"] = {"snapshot_path": None}

    result = service.save_artifact(
        {
            "path": source.name,
            "filename": "final result.txt",
            "content_type": "text/plain",
            "execution_cell_id": "cell-7",
            "input_version_ids": ["v-input"],
            "priority": 3,
        }
    )

    snapshot = Path(result["path"])
    assert snapshot.parent == config.artifacts_dir
    assert snapshot.name.endswith("__final_result.txt")
    assert snapshot.read_text(encoding="utf-8") == "science"
    record = next(call for call in store.calls if call[0] == "record_cell_artifact")
    fields = record[1]
    assert fields == {
        "path": str(source),
        "filename": "final result.txt",
        "content_type": "text/plain",
        "size_bytes": 7,
        "checksum": hashlib.sha256(b"science").hexdigest(),
        "producing_cell_id": "cell-7",
        "frame_id": "frame-1",
        "snapshot_path": str(snapshot),
        "input_version_ids": ["v-input"],
        # Absent from this call, and forwarded as None rather than dropped:
        # the store distinguishes "no retrieval" from "not passed on".
        "source": None,
        "reuse_policy": "provisional",
    }
    assert ("set_priority", "a-1", 3) in store.calls
    assert result["artifact_id"] == "a-1"


def test_save_artifact_forwards_the_retrieval_envelope(tmp_path):
    """`source` is what lets a saved file say what it is evidence of. A hop
    that quietly dropped it would leave the artifact looking computed from
    nothing."""
    service, store, workspace, _config = _service(tmp_path)
    source = workspace / "data.txt"
    source.write_text("science", encoding="utf-8")
    envelope = {
        "database": "uniprot",
        "retrieved_at": 1,
        "response_sha256": "a" * 64,
    }

    service.save_artifact(
        {"path": source.name, "filename": "data.txt", "source": envelope}
    )

    record = next(call for call in store.calls if call[0] == "record_cell_artifact")
    assert record[1]["source"] == envelope


@pytest.mark.parametrize(
    ("operation", "trusted"),
    [("save_artifact", False), ("save_artifact", True), ("provenance_record", True)],
)
def test_host_capture_of_a_deep_relative_path_keeps_its_snapshot(
    tmp_path, operation, trusted
):
    """``v-{stub}__{the whole path}`` ran past NAME_MAX for a deep path.

    ``host.save_artifact`` copies (or, trusted, freezes) the file under that
    name, and a 243-character relative path failed the call outright; the
    trusted provenance hook did the same. The name is now bounded.
    """
    from openai4s.artifact_restore import SNAPSHOT_NAME_MAX_BYTES

    relative = "/".join(
        [
            "results",
            "2026-11-28_rnaseq_cohort_A_vs_B",
            "differential_expression_deseq2",
            "condition_treated_vs_control",
            "padj_0.05_lfc_1.0_shrinkage_apeglm",
            "volcano_plots_by_cell_type_and_timepoint",
            "replicate_3_seed_42",
            "final",
            "volcano_plot_cd4_naive_t_cells_day_14.csv",
        ]
    )
    service, store, workspace, config, _frame_id = _real_service(
        tmp_path, trusted_delivery=trusted
    )
    try:
        source = workspace / relative
        source.parent.mkdir(parents=True)
        source.write_bytes(b"gene,lfc\nA,1\n")
        spec = {"path": relative, "filename": relative}
        result = getattr(service, operation)(spec)

        assert "error" not in result, result
        snapshot = Path(store.version_meta(result["version_id"])["snapshot_path"])
        assert snapshot.parent == config.artifacts_dir
        assert len(snapshot.name.encode("utf-8")) <= SNAPSHOT_NAME_MAX_BYTES
        assert snapshot.name.endswith("_volcano_plot_cd4_naive_t_cells_day_14.csv")
        assert snapshot.read_bytes() == b"gene,lfc\nA,1\n"
    finally:
        store.close()


def test_flag_off_provenance_record_preserves_legacy_record_shape(tmp_path):
    service, store, workspace, config = _service(tmp_path, trusted_delivery=False)
    source = workspace / "legacy-result.bin"
    source.write_bytes(b"legacy-bytes")

    result = service.provenance_record(
        {
            "path": source.name,
            "filename": "published.bin",
            "content_type": "application/octet-stream",
            "producing_cell_id": "cell-legacy",
        }
    )

    assert result == store.version
    record = next(call for call in store.calls if call[0] == "record_cell_artifact")
    assert record[1] == {
        "path": str(source),
        "filename": "published.bin",
        "content_type": "application/octet-stream",
        "size_bytes": len(b"legacy-bytes"),
        "checksum": hashlib.sha256(b"legacy-bytes").hexdigest(),
        "producing_cell_id": "cell-legacy",
        "frame_id": "frame-1",
        "input_version_ids": [],
    }
    assert not config.artifacts_dir.exists()


@pytest.mark.parametrize("operation", ["save_artifact", "provenance_record"])
def test_flag_off_real_host_capture_keeps_legacy_response_and_no_observation(
    tmp_path, operation
):
    service, store, workspace, _config, _frame_id = _real_service(
        tmp_path,
        trusted_delivery=False,
    )
    source = workspace / "legacy-real.dat"
    source.write_bytes(b"legacy-real-bytes")

    try:
        if operation == "save_artifact":
            result = service.save_artifact(
                {
                    "path": source.name,
                    "execution_cell_id": "cell-legacy",
                }
            )
        else:
            result = service.provenance_record(
                {
                    "path": source.name,
                    "producing_cell_id": "cell-legacy",
                }
            )

        assert set(result) == {
            "artifact_id",
            "version_id",
            "filename",
            "path",
            "content_type",
            "size_bytes",
            "checksum",
            "created_at",
        }
        assert (
            store.list_artifact_capture_observations(version_id=result["version_id"])
            == []
        )
        metadata = store.version_meta(result["version_id"])
        if operation == "save_artifact":
            assert Path(metadata["snapshot_path"]).read_bytes() == b"legacy-real-bytes"
        else:
            assert metadata["snapshot_path"] is None
            assert result["path"] == str(source)
    finally:
        store.close()


@pytest.mark.parametrize("operation", ["save_artifact", "provenance_record"])
def test_trusted_host_capture_freezes_exact_bytes_before_the_store_call(
    tmp_path, monkeypatch, operation
):
    service, store, workspace, config = _service(
        tmp_path,
        trusted_delivery=True,
    )
    source = workspace / "result.dat"
    payload = b"trusted-exact-bytes\x00\xff"
    source.write_bytes(payload)
    original_record = store.record_cell_artifact
    observed = []

    def inspect_record(**fields):
        snapshot = Path(fields["snapshot_path"])
        snapshot_bytes = snapshot.read_bytes()
        observed.append((snapshot, dict(fields)))
        assert snapshot_bytes == payload
        assert fields["size_bytes"] == len(snapshot_bytes)
        assert fields["checksum"] == hashlib.sha256(snapshot_bytes).hexdigest()
        assert fields["reuse_matching_head"] is True
        store.metadata[store.version["version_id"]] = {
            "snapshot_path": str(snapshot),
        }
        return original_record(**fields)

    monkeypatch.setattr(store, "record_cell_artifact", inspect_record)
    spec = {
        "path": source.name,
        "filename": "published.dat",
        "content_type": "application/octet-stream",
    }
    if operation == "save_artifact":
        spec["execution_cell_id"] = "cell-trusted"
        result = service.save_artifact(spec)
    else:
        spec["producing_cell_id"] = "cell-trusted"
        result = service.provenance_record(spec)

    assert result["version_id"] == store.version["version_id"]
    assert len(observed) == 1
    snapshot, fields = observed[0]
    assert snapshot.parent == config.artifacts_dir
    assert snapshot.is_file()
    source.write_bytes(b"later-mutable-workspace-bytes")
    assert snapshot.read_bytes() == payload
    if operation == "save_artifact":
        assert fields["reuse_policy"] == "provisional"
    else:
        assert "reuse_policy" not in fields


@pytest.mark.parametrize("operation", ["save_artifact", "provenance_record"])
def test_trusted_host_capture_reuses_head_bytes_but_audits_each_cell(
    tmp_path, operation
):
    service, store, workspace, config, frame_id = _real_service(
        tmp_path,
        trusted_delivery=True,
    )
    source = workspace / "same.dat"
    payload = b"same-scientific-result"
    source.write_bytes(payload)

    try:
        if operation == "save_artifact":
            first = service.save_artifact(
                {
                    "path": source.name,
                    "execution_cell_id": "cell-first",
                }
            )
            second = service.save_artifact(
                {
                    "path": source.name,
                    "execution_cell_id": "cell-second",
                }
            )
        else:
            first = service.provenance_record(
                {
                    "path": source.name,
                    "producing_cell_id": "cell-first",
                }
            )
            second = service.provenance_record(
                {
                    "path": source.name,
                    "producing_cell_id": "cell-second",
                }
            )

        assert first["version_id"] == second["version_id"]
        artifact = store.artifact_by_filename(source.name, frame_id, strict=True)
        assert artifact is not None
        assert len(store.list_versions(artifact["artifact_id"])) == 1
        observations = store.list_artifact_capture_observations(
            version_id=first["version_id"]
        )
        assert [row["producing_cell_id"] for row in observations] == [
            "cell-first",
            "cell-second",
        ]
        assert observations[0]["capture_kind"] == "version_created"
        assert observations[1]["capture_kind"] == "head_checksum_reused"

        metadata = store.version_meta(first["version_id"])
        snapshot = Path(metadata["snapshot_path"])
        assert metadata["checksum"] == hashlib.sha256(payload).hexdigest()
        assert snapshot.read_bytes() == payload
        source.write_bytes(b"mutable-workspace-after-capture")
        assert snapshot.read_bytes() == payload
        assert list(config.artifacts_dir.iterdir()) == [snapshot]
    finally:
        store.close()


@pytest.mark.parametrize("operation", ["save_artifact", "provenance_record"])
def test_trusted_host_freeze_fault_never_reaches_the_store_or_leaves_bytes(
    tmp_path, monkeypatch, operation
):
    service, store, workspace, config = _service(
        tmp_path,
        trusted_delivery=True,
    )
    source = workspace / "freeze-fault.dat"
    source.write_bytes(b"must-not-be-claimed")

    def fail_fsync(_descriptor):
        raise OSError("injected freeze fault")

    monkeypatch.setattr("openai4s.host.data.os.fsync", fail_fsync)
    spec = {"path": source.name, "producing_cell_id": "cell-fault"}
    if operation == "save_artifact":
        spec = {"path": source.name, "execution_cell_id": "cell-fault"}
        with pytest.raises(OSError, match="injected freeze fault"):
            service.save_artifact(spec)
    else:
        result = service.provenance_record(spec)
        assert result == {"error": f"prov_record: {source.name}: injected freeze fault"}

    assert not any(call[0] == "record_cell_artifact" for call in store.calls)
    assert config.artifacts_dir.is_dir()
    assert list(config.artifacts_dir.iterdir()) == []


@pytest.mark.parametrize("operation", ["save_artifact", "provenance_record"])
def test_trusted_host_rejects_mid_freeze_rewrite_with_restored_mtime(
    tmp_path, monkeypatch, operation
):
    service, store, workspace, config, frame_id = _real_service(
        tmp_path,
        trusted_delivery=True,
    )
    source = workspace / "mid-freeze.dat"
    original = b"A" * (1024 * 1024 + 4096)
    replacement = b"B" * len(original)
    source.write_bytes(original)
    source_stat = source.stat()
    source_identity = (source_stat.st_dev, source_stat.st_ino)
    native_read = os.read
    mutated = False

    def rewrite_after_first_source_read(descriptor, size):
        nonlocal mutated
        chunk = native_read(descriptor, size)
        descriptor_stat = os.fstat(descriptor)
        if (
            chunk
            and not mutated
            and (descriptor_stat.st_dev, descriptor_stat.st_ino) == source_identity
        ):
            mutated = True
            with source.open("r+b", buffering=0) as stream:
                stream.write(replacement)
                os.fsync(stream.fileno())
            os.utime(
                source,
                ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns),
            )
        return chunk

    monkeypatch.setattr("openai4s.host.data.os.read", rewrite_after_first_source_read)

    try:
        if operation == "save_artifact":
            with pytest.raises(OSError, match="changed during snapshot freeze"):
                service.save_artifact(
                    {
                        "path": source.name,
                        "execution_cell_id": "cell-mid-freeze",
                    }
                )
        else:
            result = service.provenance_record(
                {
                    "path": source.name,
                    "producing_cell_id": "cell-mid-freeze",
                }
            )
            assert result == {
                "error": (
                    f"prov_record: {source.name}: "
                    "artifact source changed during snapshot freeze"
                )
            }

        assert mutated is True
        assert source.stat().st_size == len(original)
        assert source.stat().st_mtime_ns == source_stat.st_mtime_ns
        assert (
            store.list_artifacts({"root_frame_id": frame_id, "project_id": "science"})
            == []
        )
        assert store.list_artifact_capture_observations() == []
        assert (
            store._conn.execute(  # noqa: SLF001 - assert no hidden version row
                "SELECT COUNT(*) FROM artifact_versions"
            ).fetchone()[0]
            == 0
        )
        assert config.artifacts_dir.is_dir()
        assert list(config.artifacts_dir.iterdir()) == []
    finally:
        store.close()


@pytest.mark.parametrize("operation", ["save_artifact", "provenance_record"])
def test_trusted_host_store_fault_removes_prefreeze_and_persists_nothing(
    tmp_path, operation
):
    service, store, workspace, config, frame_id = _real_service(
        tmp_path,
        trusted_delivery=True,
    )
    source = workspace / "store-fault.dat"
    source.write_bytes(b"must-not-survive")
    store._conn.execute(
        "CREATE TRIGGER fail_host_capture_observation BEFORE INSERT "
        "ON artifact_capture_observations "
        "BEGIN SELECT RAISE(ABORT, 'injected store fault'); END"
    )
    store._conn.commit()
    try:
        spec = {"path": source.name, "producing_cell_id": "cell-fault"}
        if operation == "save_artifact":
            spec = {"path": source.name, "execution_cell_id": "cell-fault"}
            call = service.save_artifact
        else:
            call = service.provenance_record
        with pytest.raises(sqlite3.IntegrityError, match="injected store fault"):
            call(spec)

        assert list(config.artifacts_dir.iterdir()) == []
        assert (
            store.list_artifacts({"root_frame_id": frame_id, "project_id": "science"})
            == []
        )
        assert store.list_artifact_capture_observations() == []
        assert (
            store._conn.execute("SELECT COUNT(*) FROM artifact_versions").fetchone()[0]
            == 0
        )
    finally:
        store.close()


def test_frames_modes_validate_before_store_access(tmp_path):
    service, store, _workspace, _config = _service(tmp_path)

    with pytest.raises(ValueError, match="invalid status"):
        service.frames({"status": "typo"})
    assert store.calls == []

    store.frame_details["f1"] = {"frame_id": "f1"}
    assert service.frames({"frame_id": "f1", "page": 2, "page_size": 7}) == {
        "frame_id": "f1"
    }
    assert (
        service.frames({"pattern": "protein", "project_id": "all"})["mode"] == "search"
    )
    assert service.frames({"status": "done", "roots_only": False}) == {
        "mode": "browse",
        "frames": [{"frame_id": "browse"}],
    }


def test_lineage_projection_and_bounded_graph(tmp_path):
    service, store, _workspace, _config = _service(tmp_path)
    store.metadata["v-root"] = {
        "artifact_id": "a-root",
        "filename": "result.csv",
        "checksum": "sum",
        "frame_id": "f1",
        "producing_cell_id": "c1",
    }
    store.edges = {"v-root": ["v-a", "v-b"], "v-a": ["v-c"]}

    assert service.lineage_get("v-root") == {
        "version_id": "v-root",
        "artifact_id": "a-root",
        "filename": "result.csv",
        "checksum": "sum",
        "frame_id": "f1",
        "producing_cell_id": "c1",
        "code": "answer = 42",
        "inputs": [{"version_id": "v-input"}],
        "extraction_pending": False,
    }
    # `v-a -> v-c` exists but is past the depth limit, so the graph is partial
    # and says so. It used to return the same nodes with nothing to indicate
    # that a reachable edge had been left out -- a lineage claim that is wrong
    # rather than incomplete.
    assert service.lineage_graph(
        {"version_id": "v-root", "direction": "down", "max_depth": 1}
    ) == {
        "root": "v-root",
        "nodes": ["v-a", "v-b", "v-root"],
        "edges": [
            {"from": "v-root", "to": "v-a", "direction": "down"},
            {"from": "v-root", "to": "v-b", "direction": "down"},
        ],
        "truncated": True,
    }

    # A walk that reaches the end of the graph makes no such claim.
    assert "truncated" not in service.lineage_graph(
        {"version_id": "v-root", "direction": "down"}
    )


def test_provenance_soft_failure_and_dynamic_store_provider(tmp_path):
    first = FakeStore()
    second = FakeStore()
    current = {"store": first}
    service = HostDataService(
        store=lambda: current["store"],
        config=SimpleNamespace(artifacts_dir=tmp_path / "artifacts"),
        frame_id=None,
        resolve_path=lambda path, **_kwargs: Path(path),
    )

    current["store"] = second
    assert service.query_schema() == {"frames": ["frame_id"]}
    assert service.provenance_record({"path": str(tmp_path / "missing")}) == {
        "error": f"prov_record: no such output file: {tmp_path / 'missing'}"
    }
    assert first.calls == []


@pytest.mark.parametrize("version_id", ["short", "v-not-hex", "{{artifact:x}}"])
def test_artifact_marker_rejects_untrusted_ids(tmp_path, version_id):
    service, *_ = _service(tmp_path)

    with pytest.raises(ValueError, match="not a valid version id"):
        service.artifact_marker(version_id)


def test_view_image_confines_a_caller_supplied_path_to_the_workspace(tmp_path):
    """`host.view_image(path=...)` was an existence oracle for the whole host.

    Every sibling file operation goes through the workspace resolver. This one
    checked `Path(path).exists()` and returned the path, so a kernel cell could
    ask about any absolute path on the machine and read the answer off the
    difference between a result and a `FileNotFoundError` -- `/etc/passwd`,
    `~/.ssh/id_rsa`, a colleague's data directory.

    The `version_id` branch is deliberately not confined: an artifact snapshot
    legitimately lives under the data dir, outside the workspace. Its scope
    check belongs with the other artifact read paths.
    """
    from openai4s.config import Config, LLMConfig
    from openai4s.host_dispatch import HostDispatcher

    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    dispatcher = HostDispatcher(cfg=cfg, frame_id="frame-1")
    workspace = dispatcher._workspace()

    inside = workspace / "figure.png"
    inside.write_bytes(b"\x89PNG\r\n\x1a\n")
    assert dispatcher("view_image", [{"path": "figure.png"}])["rendered"] is True

    outside = tmp_path / "secret.png"
    outside.write_bytes(b"\x89PNG\r\n\x1a\n")
    with pytest.raises(ValueError, match="escapes the workspace"):
        dispatcher("view_image", [{"path": str(outside)}])

    # The canary that made this worth fixing: a real host path the caller
    # never had any business naming.
    with pytest.raises(ValueError, match="escapes the workspace"):
        dispatcher("view_image", [{"path": "/etc/passwd"}])

    # A traversal spelled relatively is the same escape.
    with pytest.raises(ValueError, match="escapes the workspace"):
        dispatcher("view_image", [{"path": "../secret.png"}])
