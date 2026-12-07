"""Property tests for which version a Cell's file read is tagged with.

``provenance_resolve_path`` runs on every read-mode ``open`` a Python Cell
makes (the provenance hooks wrap the reader), and its answer becomes the
input edge of whatever the Cell writes next. The versions are real Store
rows saved through a real ``HostDataService``, under a data directory that
sits behind a symlink, the way an HPC home or ``/tmp`` on macOS does.

| bug class | property | fixes |
|-----------|----------|-------|
| a read was tagged with the newest version at its path, or lost the tag of the snapshot it read | `test_a_read_is_tagged_with_a_version_only_when_it_reads_that_versions_bytes` | ae134e94f, 0d921cc90 |
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import openai4s.server.notebook_lineage as lineage_mod
from openai4s.config import Config, RoadmapFeatureFlags
from openai4s.host.data import HostDataService
from openai4s.store import Store


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    """A service whose data directory and workspace sit behind a symlink."""

    base = tmp_path_factory.mktemp("provenance-reads")
    (base / "real").mkdir()
    (base / "link").symlink_to(base / "real", target_is_directory=True)
    top = base / "link"
    workspace = top / "workspace"
    workspace.mkdir()
    config = Config(
        data_dir=top / "data",
        roadmap_features=RoadmapFeatureFlags(stage1_trusted_delivery=False),
    )
    # A Store of its own: the suite closes the shared ones between tests.
    store = Store(config.db_path)
    frame_id = store.new_frame(project_id="science", status="ready")
    root = workspace.resolve()

    def resolve(path, *, must_exist=False):
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = root / candidate
        result = candidate.resolve()
        if result != root and root not in result.parents:
            raise ValueError(f"path escapes the workspace: {path}")
        if must_exist and not result.exists():
            raise FileNotFoundError(result)
        return result

    service = HostDataService(
        store=store, config=config, frame_id=frame_id, resolve_path=resolve
    )
    try:
        yield service, store, workspace
    finally:
        store.close()


#: How the read names the file: the live file as the worker sends it (its
#: real path), a relative spelling, a symlink beside it, or a version's
#: immutable snapshot by the row's spelling or the physical file.
_SPELLINGS = ("live", "relative", "alias", "snapshot", "snapshot physical")


@given(
    bodies=st.lists(
        st.binary(min_size=0, max_size=6), min_size=1, max_size=3, unique=True
    ),
    final=st.one_of(st.integers(0, 2), st.binary(min_size=0, max_size=6)),
    spelling=st.sampled_from(_SPELLINGS),
    pick=st.integers(0, 2),
    ceiling=st.sampled_from((10, 13, 8 * 1024 * 1024)),
)
@example(
    bodies=[b"t,y\n0,1", b"t,y\n0,1\n1,2"],
    final=0,
    spelling="live",
    pick=0,
    ceiling=8 * 1024 * 1024,
)
@example(bodies=[b"abcdef"], final=0, spelling="snapshot physical", pick=0, ceiling=10)
def test_a_read_is_tagged_with_a_version_only_when_it_reads_that_versions_bytes(
    world, bodies, final, spelling, pick, ceiling
):
    """A read of a live file is tagged with the newest version saved there
    only while the file holds that version's bytes, and only when those bytes
    can be checked within the read ceiling; a relative spelling or a symlink
    alias is never evidence. A read of a version's snapshot is that version,
    by the row's spelling or the physical file's, whatever its size.

    Generalises: ae134e94f, 0d921cc90.
    """

    service, store, workspace = world
    nonce = uuid.uuid4().hex[:8].encode()
    contents = [nonce + body for body in bodies]
    name = f"{nonce.decode()}.bin"
    target = workspace / name
    versions = []
    for content in contents:
        target.write_bytes(content)
        versions.append(service.save_artifact({"path": name})["version_id"])
    now = contents[final % len(contents)] if isinstance(final, int) else nonce + final
    target.write_bytes(now)
    chosen = pick % len(versions)
    if spelling == "live":
        path = os.path.realpath(target)
        expected = versions[-1] if now == contents[-1] and len(now) <= ceiling else None
    elif spelling == "relative":
        path, expected = name, None
    elif spelling == "alias":
        alias = workspace / f"alias-{name}"
        alias.symlink_to(name)
        path, expected = str(alias), None
    else:
        snapshot = store.version_meta(versions[chosen])["snapshot_path"]
        path = os.path.realpath(snapshot) if spelling.endswith("physical") else snapshot
        expected = versions[chosen]
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(lineage_mod, "MAX_VERIFIED_READ_FILE_BYTES", ceiling)
        assert service.provenance_resolve_path(path) == expected, (spelling, path)
