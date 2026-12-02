"""R1-ART-23: deleting one Artifact removes the files beside its snapshot.

A version's snapshot can carry files beside it in ``artifact-versions``: a
figure's PDF twin (G-101), a PDF figure's page preview (H-90) and the note
saying why a dense figure has no twin (R1-ART-19). Deleting a whole session
removed them with the snapshot; deleting one Artifact removed the snapshot
and left them on disk, so the PDF and the thumbnail of a figure the user
deleted stayed behind with nothing left that names them.

Both deletes now remove the same list, `SNAPSHOT_SIDECAR_SUFFIXES`. The first
test pins that list to what the readers look for beside a snapshot; the other
two drive each delete over every entry of it, so a kind one delete knows and
the other does not fails here.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.server.artifacts import SNAPSHOT_SIDECAR_SUFFIXES, vector_twin_path
from openai4s.server.session_deletion import SessionDeletionService
from openai4s.storage.artifacts import page_preview_path
from openai4s.storage.snapshots import WorkspaceCAS
from tests.test_g101_figure_vector_twin import _Harness

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _figure(harness: _Harness) -> tuple[dict, dict]:
    target = harness.workspace / "fig.png"
    target.write_bytes(_PNG)
    record = harness.manager.register_file(
        harness.session, target, "cell-1", lambda event: None
    )
    meta = dict(harness.store.version_meta(record["version_id"]) or {})
    assert meta.get("snapshot_path"), "the version has no snapshot to test beside"
    return record, meta


def _beside(meta: dict, suffix: str) -> Path:
    sidecar = Path(str(meta["snapshot_path"]) + suffix)
    sidecar.write_bytes(b"sidecar")
    return sidecar


def test_every_file_a_reader_looks_for_beside_a_snapshot_is_a_sidecar(tmp_path):
    harness = _Harness(tmp_path)
    _record, meta = _figure(harness)
    snapshot = str(meta["snapshot_path"])
    read = [
        vector_twin_path(meta),
        page_preview_path(meta),
        harness.manager._vector_twin_omitted_target(meta),
    ]

    assert all(path is not None for path in read)
    assert sorted(str(path)[len(snapshot) :] for path in read) == sorted(
        SNAPSHOT_SIDECAR_SUFFIXES
    )


@pytest.mark.parametrize("suffix", SNAPSHOT_SIDECAR_SUFFIXES)
def test_deleting_an_artifact_removes_each_sidecar_of_its_snapshot(tmp_path, suffix):
    harness = _Harness(tmp_path)
    record, meta = _figure(harness)
    sidecar = _beside(meta, suffix)
    # A workspace file that only shares the naming pattern is the user's.
    workspace_lookalike = harness.workspace / f"fig.png{suffix}"
    workspace_lookalike.write_bytes(b"mine")

    assert harness.manager.delete(record["artifact_id"]) == {"ok": True}

    assert not Path(meta["snapshot_path"]).exists()
    assert not sidecar.exists(), sorted(sidecar.parent.iterdir())
    assert workspace_lookalike.read_bytes() == b"mine"


@pytest.mark.parametrize("suffix", SNAPSHOT_SIDECAR_SUFFIXES)
def test_deleting_a_session_removes_each_sidecar_of_its_snapshots(tmp_path, suffix):
    harness = _Harness(tmp_path)
    _record, meta = _figure(harness)
    sidecar = _beside(meta, suffix)
    service = SessionDeletionService(
        harness.store,
        data_dir=harness.cfg.data_dir,
        cas=WorkspaceCAS(tmp_path / "workspace-cas"),
        drop_runtime=lambda root, reason: None,
        drop_resume_window=lambda root: None,
    )

    assert service.delete_session(harness.frame_id)["ok"] is True

    assert not Path(meta["snapshot_path"]).exists()
    assert not sidecar.exists()
