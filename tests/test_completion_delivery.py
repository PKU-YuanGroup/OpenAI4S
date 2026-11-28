"""Exact-version manifests and atomic/recoverable completion publication."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import itertools
import json
import os
import signal
import sqlite3
import threading
from pathlib import Path

import pytest

try:
    import resource
except ImportError:  # pragma: no cover - not POSIX
    resource = None  # type: ignore[assignment]

from openai4s.config import Config
from openai4s.server.contract import API_ROOT
from openai4s.server.delivery import (
    CompletionDeliveryService,
    DeliveryValidationError,
    ExactReadStagingError,
)
from openai4s.server.urls import artifact_version_url, completion_artifact_url
from openai4s.storage.artifacts import ArtifactDeliveryReferenceError
from openai4s.storage.delivery import (
    COMPLETION_DELIVERY_SCHEMA,
    CompletionDeliveryRepository,
    DeliveryConflictError,
    canonical_json,
)
from openai4s.storage.frames import FrameRepository
from openai4s.store import get_store

_MESSAGE_SCHEMA = """
CREATE TABLE messages (
    message_id TEXT PRIMARY KEY,
    root_frame_id TEXT NOT NULL,
    branch_id TEXT,
    frame_id TEXT,
    seq INTEGER NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    metadata TEXT,
    created_at INTEGER NOT NULL
);
CREATE TABLE artifacts (
    artifact_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    root_frame_id TEXT
);
CREATE TABLE artifact_versions (
    version_id TEXT PRIMARY KEY,
    artifact_id TEXT NOT NULL,
    size_bytes INTEGER,
    checksum TEXT,
    snapshot_path TEXT
);
"""


class _ArtifactStore:
    def __init__(self, *, version: dict, artifact: dict) -> None:
        self.version = version
        self.artifact = artifact

    def version_meta(self, version_id: str) -> dict | None:
        return dict(self.version) if version_id == self.version["version_id"] else None

    def get_artifact(self, artifact_id: str) -> dict | None:
        return (
            dict(self.artifact) if artifact_id == self.artifact["artifact_id"] else None
        )


def _service(tmp_path, *, content=b"measured-data", **version_overrides):
    snapshots = tmp_path / "artifact-versions"
    snapshots.mkdir(parents=True)
    snapshot = snapshots / "v.bin"
    snapshot.write_bytes(content)
    version = {
        "version_id": "version/β 1?#",
        "artifact_id": "artifact-1",
        "filename": "result.csv",
        "content_type": "text/csv",
        "size_bytes": len(content),
        "checksum": hashlib.sha256(content).hexdigest(),
        "snapshot_path": str(snapshot),
        "producing_cell_id": "cell-7",
        "frame_id": "root-1",
    }
    version.update(version_overrides)
    artifact = {
        "artifact_id": "artifact-1",
        "root_frame_id": "root-1",
        "project_id": "project-1",
        "filename": "result.csv",
        "content_type": "text/csv",
    }
    service = CompletionDeliveryService(
        store=_ArtifactStore(version=version, artifact=artifact),
        data_dir=tmp_path,
    )
    return service, snapshot, version, artifact


def _repository():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys=ON")
    connection.executescript(_MESSAGE_SCHEMA)
    connection.executescript(COMPLETION_DELIVERY_SCHEMA)
    connection.execute(
        "INSERT INTO artifacts(artifact_id,project_id,root_frame_id) VALUES(?,?,?)",
        ("artifact-1", "project-1", "root-1"),
    )
    connection.execute(
        "INSERT INTO artifact_versions(version_id,artifact_id,size_bytes,checksum,"
        "snapshot_path) VALUES(?,?,?,?,?)",
        ("version-1", "artifact-1", 4, "a" * 64, "/trusted/version-1"),
    )
    connection.commit()
    ticks = itertools.count(1000)
    identifiers = itertools.count(1)
    repository = CompletionDeliveryRepository(
        connection,
        threading.RLock(),
        clock_ms=lambda: next(ticks),
        id_factory=lambda prefix: f"{prefix}-{next(identifiers)}",
    )
    return connection, repository


def _manifest():
    return {
        "schema_version": 1,
        "root_frame_id": "root-1",
        "project_id": "project-1",
        "artifacts": [
            {
                "artifact_id": "artifact-1",
                "version_id": "version-1",
                "filename": "result.csv",
                "size_bytes": 4,
                "sha256": "a" * 64,
                "url": "/api/v1/artifacts/versions/version-1",
            }
        ],
    }


def _candidate_metadata():
    return {
        "review_status": "candidate",
        "user_truth": "Candidate · provisional / not verified",
        "gates_completion": True,
        "unverified": True,
        "keep": {"origin": "turn"},
    }


def _verified_metadata():
    return {
        "review_status": "verified",
        "user_truth": "Verified",
        "gates_completion": True,
        "unverified": False,
    }


def test_url_helper_preserves_flag_off_and_encodes_one_exact_version_segment():
    # Flag-off keeps its mutable-head (artifact id, else filename) semantics,
    # but under the versioned root the gateway actually serves. The old
    # un-versioned `/api/artifacts/...` form was answered with a 404 by every
    # daemon since the HTTP surface moved to /api/v1.
    assert (
        completion_artifact_url(artifact_id="artifact/legacy", trusted_delivery=False)
        == f"{API_ROOT}/artifacts/artifact%2Flegacy"
    )
    assert (
        completion_artifact_url(filename="报告 1.csv", trusted_delivery=False)
        == f"{API_ROOT}/artifacts/%E6%8A%A5%E5%91%8A%201.csv"
    )
    assert artifact_version_url("version/报告 ?#") == (
        "/api/v1/artifacts/versions/version%2F%E6%8A%A5%E5%91%8A%20%3F%23"
    )
    with pytest.raises(ValueError, match="dot path segment"):
        artifact_version_url("..")
    assert (
        completion_artifact_url(
            artifact_id="mutable", version_id=None, trusted_delivery=True
        )
        is None
    )
    with pytest.raises(ValueError, match="version_id"):
        artifact_version_url("")


def test_manifest_verifies_scope_snapshot_hash_size_and_omits_local_path(tmp_path):
    service, _snapshot, version, _artifact = _service(tmp_path)

    manifest = service.build_manifest(
        root_frame_id="root-1",
        project_id="project-1",
        versions=[{"latest_version_id": version["version_id"]}],
    )

    assert (
        manifest.sha256
        == hashlib.sha256(canonical_json(manifest.value).encode("utf-8")).hexdigest()
    )
    assert manifest.value["artifacts"] == [
        {
            "artifact_id": "artifact-1",
            "version_id": "version/β 1?#",
            "filename": "result.csv",
            "content_type": "text/csv",
            "size_bytes": 13,
            "sha256": hashlib.sha256(b"measured-data").hexdigest(),
            "url": "/api/v1/artifacts/versions/version%2F%CE%B2%201%3F%23",
        }
    ]
    # A reused byte version can have several producing Cells.  The delivery
    # manifest binds bytes and URL; producer truth lives in capture observations.
    assert "producing_cell_id" not in canonical_json(manifest.value)
    assert "snapshot_path" not in canonical_json(manifest.value)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"root": "other-root"}, "different session"),
        ({"project": "other-project"}, "different project"),
        ({"version": {"snapshot_path": None}}, "immutable snapshot"),
        ({"version": {"checksum": "not-a-sha"}}, "valid recorded checksum"),
        ({"version": {"size_bytes": None}}, "valid recorded size"),
    ],
)
def test_manifest_scope_and_metadata_fail_closed(tmp_path, change, error):
    service, _snapshot, version, artifact = _service(
        tmp_path, **change.get("version", {})
    )
    root = change.get("root", "root-1")
    project = change.get("project", "project-1")

    with pytest.raises(DeliveryValidationError, match=error):
        service.build_manifest(
            root_frame_id=root,
            project_id=project,
            versions=[version["version_id"]],
        )

    # The fixture itself remains owned by the intended scope; the mismatch is
    # in the requested delivery boundary, not fabricated in the database row.
    assert artifact["root_frame_id"] == "root-1"


def test_manifest_rejects_missing_tampered_and_untrusted_snapshot(tmp_path):
    service, snapshot, version, _artifact = _service(tmp_path)
    snapshot.write_bytes(b"tampered")
    with pytest.raises(DeliveryValidationError, match="size verification failed"):
        service.build_manifest(
            root_frame_id="root-1",
            project_id="project-1",
            versions=[version["version_id"]],
        )

    snapshot.write_bytes(b"x" * version["size_bytes"])
    with pytest.raises(DeliveryValidationError, match="checksum verification failed"):
        service.build_manifest(
            root_frame_id="root-1",
            project_id="project-1",
            versions=[version["version_id"]],
        )

    outside = tmp_path.parent / f"{tmp_path.name}-outside.bin"
    outside.write_bytes(b"measured-data")
    untrusted, _, external_version, _ = _service(
        tmp_path / "other",
        snapshot_path=str(outside),
    )
    with pytest.raises(DeliveryValidationError, match="outside trusted storage"):
        untrusted.build_manifest(
            root_frame_id="root-1",
            project_id="project-1",
            versions=[external_version["version_id"]],
        )

    with pytest.raises(DeliveryValidationError, match="unavailable"):
        service.build_manifest(
            root_frame_id="root-1",
            project_id="project-1",
            versions=["missing-version"],
        )


def test_manifest_rejects_mid_read_rewrite_with_restored_mtime(tmp_path, monkeypatch):
    original = b"A" * (1024 * 1024 + 4096)
    replacement = b"B" * len(original)
    service, snapshot, version, _artifact = _service(tmp_path, content=original)
    snapshot_stat = snapshot.stat()
    snapshot_identity = (snapshot_stat.st_dev, snapshot_stat.st_ino)
    native_read = os.read
    mutated = False

    def rewrite_after_first_snapshot_read(descriptor, size):
        nonlocal mutated
        chunk = native_read(descriptor, size)
        descriptor_stat = os.fstat(descriptor)
        if (
            chunk
            and not mutated
            and (descriptor_stat.st_dev, descriptor_stat.st_ino) == snapshot_identity
        ):
            mutated = True
            with snapshot.open("r+b", buffering=0) as stream:
                stream.write(replacement)
                os.fsync(stream.fileno())
            os.utime(
                snapshot,
                ns=(snapshot_stat.st_atime_ns, snapshot_stat.st_mtime_ns),
            )
        return chunk

    monkeypatch.setattr(
        "openai4s.server.delivery.os.read", rewrite_after_first_snapshot_read
    )

    with pytest.raises(DeliveryValidationError, match="changed during verification"):
        service.build_manifest(
            root_frame_id="root-1",
            project_id="project-1",
            versions=[version["version_id"]],
        )

    assert mutated is True
    assert snapshot.stat().st_size == len(original)
    assert snapshot.stat().st_mtime_ns == snapshot_stat.st_mtime_ns


# -- P1-2: the one exact-version reader behind /artifacts/versions/{vid} ------


def _track_staging(monkeypatch):
    """Every staged temp file the reader opens, to prove each is released."""
    import tempfile

    created: list = []
    native = tempfile.TemporaryFile

    def tracking(*args, **kwargs):
        handle = native(*args, **kwargs)
        created.append(handle)
        return handle

    monkeypatch.setattr("openai4s.server.delivery.tempfile.TemporaryFile", tracking)
    return created


def test_exact_read_keeps_a_small_snapshot_in_memory_and_stages_nothing(
    tmp_path, monkeypatch
):
    created = _track_staging(monkeypatch)
    service, _snapshot, version, _artifact = _service(tmp_path)

    with service.open_verified_snapshot(version, memory_limit=64) as verified:
        assert verified.body == b"measured-data"
        assert verified.stream is None
        assert (verified.size, verified.sha256) == (
            13,
            hashlib.sha256(b"measured-data").hexdigest(),
        )
    assert created == []
    assert not service.staging_dir.exists()


def test_exact_read_stages_a_large_snapshot_unnamed_private_and_verified(
    tmp_path, monkeypatch
):
    created = _track_staging(monkeypatch)
    content = os.urandom(3 * 1024 * 1024 + 17)
    service, _snapshot, version, _artifact = _service(tmp_path, content=content)

    with service.open_verified_snapshot(version, memory_limit=1024) as verified:
        assert verified.body is None
        assert verified.stream is not None
        # The staged copy has no name: a crash cannot leave it behind, and no
        # other reader of the directory can reach it.
        assert os.listdir(service.staging_dir) == []
        assert verified.stream.read() == content
        assert verified.size == len(content)
    assert service.staging_dir == tmp_path / "artifact-read-staging"
    assert service.staging_dir.stat().st_mode & 0o777 == 0o700
    assert len(created) == 1 and created[0].closed


@pytest.mark.parametrize("staged", [False, True])
def test_exact_read_refuses_a_same_size_rewrite_and_releases_its_copy(
    tmp_path, monkeypatch, staged
):
    created = _track_staging(monkeypatch)
    service, snapshot, version, _artifact = _service(tmp_path)
    snapshot.write_bytes(b"X" * version["size_bytes"])

    with pytest.raises(
        DeliveryValidationError, match="checksum verification failed"
    ) as refused:
        service.open_verified_snapshot(version, memory_limit=4 if staged else 64)

    # Staging worked; the snapshot is what failed, so it is not staging's.
    assert not isinstance(refused.value, ExactReadStagingError)
    assert len(created) == (1 if staged else 0)
    assert all(handle.closed for handle in created)


def test_exact_read_refuses_another_size_before_reading_a_byte(tmp_path, monkeypatch):
    created = _track_staging(monkeypatch)
    service, snapshot, version, _artifact = _service(tmp_path)
    snapshot.write_bytes(b"measured-data plus bytes nobody recorded")
    reads = []
    native_read = os.read
    monkeypatch.setattr(
        "openai4s.server.delivery.os.read",
        lambda fd, size: reads.append(size) or native_read(fd, size),
    )

    with pytest.raises(DeliveryValidationError, match="size verification failed"):
        service.open_verified_snapshot(version, memory_limit=4)

    assert reads == []
    assert created == []


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"snapshot_path": None}, "immutable snapshot"),
        ({"checksum": None}, "valid recorded checksum"),
        ({"checksum": "A" * 64}, "valid recorded checksum"),
        ({"size_bytes": "13"}, "valid recorded size"),
    ],
)
def test_exact_read_fails_closed_on_incomplete_version_metadata(
    tmp_path, overrides, error
):
    service, _snapshot, version, _artifact = _service(tmp_path, **overrides)

    with pytest.raises(DeliveryValidationError, match=error):
        service.open_verified_snapshot(version, memory_limit=64)
    assert service.snapshot_present(version) is False


def test_exact_read_refuses_missing_untrusted_and_special_snapshots(tmp_path):
    service, snapshot, version, _artifact = _service(tmp_path)

    snapshot.unlink()
    with pytest.raises(DeliveryValidationError, match="unavailable"):
        service.open_verified_snapshot(version, memory_limit=64)
    assert service.snapshot_present(version) is False

    # A name in trusted storage that points out of it is judged by its target.
    outside = tmp_path.parent / f"{tmp_path.name}-outside.bin"
    outside.write_bytes(b"measured-data")
    snapshot.symlink_to(outside)
    with pytest.raises(DeliveryValidationError, match="outside trusted storage"):
        service.open_verified_snapshot(version, memory_limit=64)
    assert service.snapshot_present(version) is False
    snapshot.unlink()

    # A FIFO would block a plain open() until a writer appeared; it must be
    # refused at once instead of holding the request thread.
    os.mkfifo(snapshot)
    with pytest.raises(DeliveryValidationError, match="not a regular file"):
        service.open_verified_snapshot(version, memory_limit=64)
    assert service.snapshot_present(version) is False


def test_exact_read_refuses_a_staging_directory_that_is_a_symlink(
    tmp_path, monkeypatch
):
    created = _track_staging(monkeypatch)
    service, _snapshot, version, _artifact = _service(tmp_path)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    service.staging_dir.symlink_to(elsewhere, target_is_directory=True)

    with pytest.raises(ExactReadStagingError, match="staging"):
        service.open_verified_snapshot(version, memory_limit=4)

    assert created == []
    assert os.listdir(elsewhere) == []


def test_exact_read_refuses_a_mid_read_rewrite_while_staging(tmp_path, monkeypatch):
    created = _track_staging(monkeypatch)
    original = b"A" * (1024 * 1024 + 4096)
    service, snapshot, version, _artifact = _service(tmp_path, content=original)
    snapshot_stat = snapshot.stat()
    identity = (snapshot_stat.st_dev, snapshot_stat.st_ino)
    native_read = os.read
    mutated = False

    def rewrite_after_first_read(descriptor, size):
        nonlocal mutated
        chunk = native_read(descriptor, size)
        opened = os.fstat(descriptor)
        if chunk and not mutated and (opened.st_dev, opened.st_ino) == identity:
            mutated = True
            with snapshot.open("r+b", buffering=0) as stream:
                stream.write(b"B" * len(original))
                os.fsync(stream.fileno())
            os.utime(
                snapshot, ns=(snapshot_stat.st_atime_ns, snapshot_stat.st_mtime_ns)
            )
        return chunk

    monkeypatch.setattr("openai4s.server.delivery.os.read", rewrite_after_first_read)

    with pytest.raises(
        DeliveryValidationError, match="changed during verification"
    ) as refused:
        service.open_verified_snapshot(version, memory_limit=1024)

    assert not isinstance(refused.value, ExactReadStagingError)
    assert mutated is True
    assert len(created) == 1 and created[0].closed


@contextlib.contextmanager
def _file_size_limit(limit: int):
    """A real RLIMIT_FSIZE: writes past ``limit`` fail with EFBIG.

    SIGXFSZ is ignored meanwhile, or the kernel would end the process instead
    of failing the write. Both are restored on the way out.
    """
    soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    previous = signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    try:
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))
        yield
    finally:
        resource.setrlimit(resource.RLIMIT_FSIZE, (soft, hard))
        signal.signal(signal.SIGXFSZ, previous)


@contextlib.contextmanager
def _no_free_descriptor():
    """A real EMFILE: every descriptor below a lowered RLIMIT_NOFILE is taken."""
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    lowest = os.open(os.devnull, os.O_RDONLY)
    os.close(lowest)
    held: list[int] = []
    try:
        resource.setrlimit(resource.RLIMIT_NOFILE, (lowest + 8, hard))
        while True:
            try:
                held.append(os.open(os.devnull, os.O_RDONLY))
            except OSError as error:
                assert error.errno == errno.EMFILE, error
                break
        yield
    finally:
        for descriptor in held:
            os.close(descriptor)
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))


@pytest.mark.skipif(
    resource is None or not hasattr(signal, "SIGXFSZ"),
    reason="POSIX resource limits",
)
@pytest.mark.parametrize("failure", ["write", "flush", "directory", "descriptors"])
def test_exact_read_blames_staging_not_the_snapshot_when_staging_fails(
    tmp_path, monkeypatch, failure
):
    """A large read the daemon cannot prepare is not a missing snapshot.

    Each condition is a real OSError on the daemon's side: the staged copy's
    write runs past a file-size limit (as ENOSPC or EDQUOT would), the last
    buffered bytes fail at the flush (whose retry inside ``close`` must not
    replace the refusal), the staging directory refuses a new file, or no
    descriptor is free to open the snapshot with. Each is refused as
    :class:`ExactReadStagingError` -- the route answers it 503, not
    ``404 artifact_version_unavailable`` -- the staged copy is released, the
    snapshot is untouched, and once the condition lifts the same read works.
    """
    if failure == "directory" and hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root writes through directory permissions")
    mib = 1024 * 1024
    # Two whole read chunks, then a tail small enough to wait in the buffer.
    content = os.urandom(2 * mib + 100)
    created = _track_staging(monkeypatch)
    service, snapshot, version, _artifact = _service(tmp_path, content=content)
    condition: contextlib.AbstractContextManager = contextlib.nullcontext()
    if failure == "write":
        condition = _file_size_limit(mib)  # the second chunk crosses it
    elif failure == "flush":
        condition = _file_size_limit(2 * mib)  # the chunks fit; the tail does not
    elif failure == "directory":
        service.staging_dir.mkdir(mode=0o700)
        service.staging_dir.chmod(0o500)
    else:
        condition = _no_free_descriptor()

    try:
        with condition, pytest.raises(ExactReadStagingError):
            service.open_verified_snapshot(version, memory_limit=1024)
    finally:
        if failure == "directory":
            service.staging_dir.chmod(0o700)

    assert all(handle.closed for handle in created)
    assert snapshot.read_bytes() == content
    with service.open_verified_snapshot(version, memory_limit=1024) as verified:
        assert verified.stream is not None
        assert verified.stream.read() == content


def test_snapshot_presence_is_stat_only_and_matches_the_read_preconditions(
    tmp_path, monkeypatch
):
    service, snapshot, version, _artifact = _service(tmp_path)
    monkeypatch.setattr(
        "openai4s.server.delivery.os.open",
        lambda *_a, **_k: pytest.fail("presence must not open the snapshot"),
    )

    assert service.snapshot_present(version) is True
    assert service.snapshot_present(None) is False
    # Nothing is hashed: a same-size corrupt copy is "present" and is refused
    # by the read instead.
    snapshot.write_bytes(b"x" * version["size_bytes"])
    assert service.snapshot_present(version) is True
    snapshot.write_bytes(b"short")
    assert service.snapshot_present(version) is False
    snapshot.unlink()
    snapshot.mkdir()
    assert service.snapshot_present(version) is False


def test_final_message_and_delivery_commit_are_atomic_and_idempotent():
    connection, repository = _repository()

    first = repository.commit_final_message(
        idempotency_key="turn-1:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Delivered [result](/api/v1/artifacts/versions/version-1).",
        manifest=_manifest(),
    )
    again = repository.commit_final_message(
        idempotency_key="turn-1:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Delivered [result](/api/v1/artifacts/versions/version-1).",
        manifest=_manifest(),
    )

    assert again["delivery_id"] == first["delivery_id"]
    assert first["status"] == "committed"
    assert first["message_role"] == "assistant"
    assert first["message_metadata"]["completion_delivery"]["status"] == ("committed")
    assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1
    assert (
        connection.execute("SELECT COUNT(*) FROM completion_deliveries").fetchone()[0]
        == 1
    )
    relation = connection.execute(
        "SELECT artifact_id,version_id,size_bytes,sha256 "
        "FROM completion_delivery_artifacts"
    ).fetchone()
    assert tuple(relation) == ("artifact-1", "version-1", 4, "a" * 64)
    with pytest.raises(DeliveryConflictError, match="different content"):
        repository.commit_final_message(
            idempotency_key="turn-1:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="A different claim.",
            manifest=_manifest(),
        )
    assert connection.in_transaction is False
    assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_candidate_metadata_is_in_the_atomic_commit_and_idempotency_identity():
    connection, repository = _repository()
    candidate = _candidate_metadata()

    first = repository.commit_final_message(
        idempotency_key="turn-candidate:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Candidate bytes.",
        manifest=_manifest(),
        message_metadata=candidate,
    )
    replay = repository.commit_final_message(
        idempotency_key="turn-candidate:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Candidate bytes.",
        manifest=_manifest(),
        message_metadata=candidate,
    )

    assert replay["delivery_id"] == first["delivery_id"]
    assert first["message_metadata"] == {
        **candidate,
        "candidate_content_sha256": hashlib.sha256(b"Candidate bytes.").hexdigest(),
        "completion_delivery": {
            "delivery_id": first["delivery_id"],
            "manifest_sha256": first["manifest_sha256"],
            "status": "committed",
        },
    }
    with pytest.raises(DeliveryConflictError, match="different content"):
        repository.commit_final_message(
            idempotency_key="turn-candidate:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="Candidate bytes.",
            manifest=_manifest(),
            message_metadata={**candidate, "user_truth": "different candidate"},
        )
    with pytest.raises(ValueError, match="metadata digest changed"):
        repository.commit_final_message(
            idempotency_key="turn-wrong-candidate-digest:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="Different candidate bytes.",
            manifest=_manifest(),
            message_metadata={**candidate, "candidate_content_sha256": "0" * 64},
        )
    assert connection.in_transaction is False
    assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_candidate_delivery_promotion_is_exact_atomic_and_idempotent():
    connection, repository = _repository()
    candidate_content = "Candidate n=100."
    promoted_content = "Repaired n=97."
    verdict = _verified_metadata()
    committed = repository.commit_final_message(
        idempotency_key="turn-promote:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content=candidate_content,
        manifest=_manifest(),
        message_metadata=_candidate_metadata(),
    )

    promoted = repository.promote_candidate_delivery(
        delivery_id=committed["delivery_id"],
        message_id=committed["message_id"],
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        expected_content=candidate_content,
        content=promoted_content,
        message_metadata=verdict,
    )
    replay = repository.promote_candidate_delivery(
        delivery_id=committed["delivery_id"],
        message_id=committed["message_id"],
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        expected_content=candidate_content,
        content=promoted_content,
        message_metadata=verdict,
    )

    expected_candidate_hash = hashlib.sha256(candidate_content.encode()).hexdigest()
    expected_content_hash = hashlib.sha256(promoted_content.encode()).hexdigest()
    assert replay == promoted
    assert promoted["message_content"] == promoted_content
    assert promoted["content_sha256"] == expected_content_hash
    assert promoted["message_metadata"]["review_status"] == "verified"
    assert promoted["message_metadata"]["keep"] == {"origin": "turn"}
    assert (
        promoted["message_metadata"]["candidate_content_sha256"]
        == expected_candidate_hash
    )
    assert promoted["message_metadata"]["candidate_verdict_metadata_sha256"] == (
        hashlib.sha256(canonical_json(verdict).encode()).hexdigest()
    )
    durable = connection.execute(
        "SELECT d.content_sha256,m.content FROM completion_deliveries d "
        "JOIN messages m ON m.message_id=d.message_id WHERE d.delivery_id=?",
        (committed["delivery_id"],),
    ).fetchone()
    assert tuple(durable) == (expected_content_hash, promoted_content)

    conflicting_calls = [
        {"expected_content": "Different old bytes."},
        {"content": "Different promoted bytes."},
        {"message_metadata": {**verdict, "user_truth": "different verdict"}},
        {"message_metadata": {"review_status": "verified"}},
        {"branch_id": "other-branch"},
        {"message_id": "other-message"},
    ]
    base = {
        "delivery_id": committed["delivery_id"],
        "message_id": committed["message_id"],
        "root_frame_id": "root-1",
        "branch_id": "branch-1",
        "frame_id": "root-1",
        "expected_content": candidate_content,
        "content": promoted_content,
        "message_metadata": verdict,
    }
    for conflict in conflicting_calls:
        with pytest.raises(DeliveryConflictError):
            repository.promote_candidate_delivery(**{**base, **conflict})
        assert connection.in_transaction is False
    assert repository.get(committed["delivery_id"]) == promoted


def test_candidate_delivery_promotion_fault_rolls_back_message_and_digest():
    connection, repository = _repository()
    candidate_content = "Candidate before injected fault."
    committed = repository.commit_final_message(
        idempotency_key="turn-promote-fault:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content=candidate_content,
        manifest=_manifest(),
        message_metadata=_candidate_metadata(),
    )
    connection.execute(
        "CREATE TRIGGER fail_candidate_digest BEFORE UPDATE OF content_sha256 "
        "ON completion_deliveries BEGIN "
        "SELECT RAISE(ABORT, 'injected candidate digest fault'); END"
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match="candidate digest fault"):
        repository.promote_candidate_delivery(
            delivery_id=committed["delivery_id"],
            message_id=committed["message_id"],
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            expected_content=candidate_content,
            content="This update must roll back.",
            message_metadata=_verified_metadata(),
        )

    assert connection.in_transaction is False
    after = repository.get(committed["delivery_id"])
    assert after["message_content"] == candidate_content
    assert after["message_metadata"] == committed["message_metadata"]
    assert (
        after["content_sha256"]
        == hashlib.sha256(candidate_content.encode()).hexdigest()
    )


def test_unchanged_candidate_can_promote_its_verdict_and_replay():
    _connection, repository = _repository()
    content = "The passing review keeps these exact bytes."
    committed = repository.commit_final_message(
        idempotency_key="turn-unchanged-candidate:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content=content,
        manifest=_manifest(),
        message_metadata=_candidate_metadata(),
    )
    fields = {
        "delivery_id": committed["delivery_id"],
        "message_id": committed["message_id"],
        "root_frame_id": "root-1",
        "branch_id": "branch-1",
        "frame_id": "root-1",
        "expected_content": content,
        "content": content,
        "message_metadata": _verified_metadata(),
    }

    promoted = repository.promote_candidate_delivery(**fields)
    assert repository.promote_candidate_delivery(**fields) == promoted
    assert promoted["message_content"] == content
    assert promoted["message_metadata"]["review_status"] == "verified"
    assert promoted["content_sha256"] == hashlib.sha256(content.encode()).hexdigest()
    published = repository.mark_published(committed["delivery_id"], published_at=2000)
    with pytest.raises(DeliveryConflictError, match="published.*immutable"):
        repository.promote_candidate_delivery(**fields)
    assert repository.get(committed["delivery_id"]) == published


def test_published_candidate_delivery_can_never_be_promoted():
    _connection, repository = _repository()
    candidate_content = "Candidate already published."
    committed = repository.commit_final_message(
        idempotency_key="turn-published-candidate:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content=candidate_content,
        manifest=_manifest(),
        message_metadata=_candidate_metadata(),
    )
    published = repository.mark_published(committed["delivery_id"], published_at=2000)

    with pytest.raises(DeliveryConflictError, match="published.*immutable"):
        repository.promote_candidate_delivery(
            delivery_id=committed["delivery_id"],
            message_id=committed["message_id"],
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            expected_content=candidate_content,
            content="Too late to replace.",
            message_metadata=_verified_metadata(),
        )
    assert repository.get(committed["delivery_id"]) == published


def test_delivery_promotion_refuses_a_committed_non_candidate_message():
    _connection, repository = _repository()
    committed = repository.commit_final_message(
        idempotency_key="turn-ordinary:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Already final, never a candidate.",
        manifest=_manifest(),
    )

    with pytest.raises(DeliveryConflictError, match="conflicts with durable"):
        repository.promote_candidate_delivery(
            delivery_id=committed["delivery_id"],
            message_id=committed["message_id"],
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            expected_content="Already final, never a candidate.",
            content="Attempted replacement.",
            message_metadata=_verified_metadata(),
        )


def test_non_stage1_candidate_message_cas_is_exact_and_replay_safe():
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    connection.executescript(_MESSAGE_SCHEMA)
    lock = threading.RLock()
    frames = FrameRepository(connection, lock, clock_ms=lambda: 1000)
    candidate_content = "Ordinary provisional candidate."
    connection.execute(
        "INSERT INTO messages(message_id,root_frame_id,branch_id,frame_id,seq,role,"
        "content,metadata,created_at) VALUES(?,?,?,?,?,'assistant',?,?,?)",
        (
            "candidate-message",
            "root-1",
            "branch-1",
            "root-1",
            0,
            candidate_content,
            json.dumps(_candidate_metadata()),
            800,
        ),
    )
    connection.commit()
    fields = {
        "message_id": "candidate-message",
        "root_frame_id": "root-1",
        "branch_id": "branch-1",
        "frame_id": "root-1",
        "expected_content": candidate_content,
        "content": "Promoted ordinary answer.",
        "metadata": _verified_metadata(),
    }

    promoted = frames.promote_candidate_message(**fields)
    assert frames.promote_candidate_message(**fields) == promoted
    assert promoted["content"] == "Promoted ordinary answer."
    assert promoted["metadata"]["review_status"] == "verified"
    with pytest.raises(RuntimeError, match="not provisional"):
        frames.promote_candidate_message(
            **{**fields, "expected_content": "different old bytes"}
        )
    with pytest.raises(RuntimeError, match="scope changed"):
        frames.promote_candidate_message(**{**fields, "branch_id": "other"})
    assert connection.in_transaction is False
    connection.close()


def test_delivery_binds_exact_version_until_owning_message_is_deleted():
    connection, repository = _repository()
    committed = repository.commit_final_message(
        idempotency_key="turn-pinned:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Exact bytes stay addressable.",
        manifest=_manifest(),
    )

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        connection.execute("DELETE FROM artifact_versions WHERE version_id='version-1'")
    connection.rollback()

    connection.execute(
        "DELETE FROM messages WHERE message_id=?",
        (committed["message_id"],),
    )
    connection.commit()
    assert repository.get(committed["delivery_id"]) is None
    connection.execute("DELETE FROM artifact_versions WHERE version_id='version-1'")
    connection.commit()


def test_delivery_rejects_a_manifest_changed_after_service_verification():
    _connection, repository = _repository()

    with pytest.raises(ValueError, match="manifest hash changed"):
        repository.commit_final_message(
            idempotency_key="turn-hash:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="Never committed.",
            manifest=_manifest(),
            expected_manifest_sha256="0" * 64,
        )


def test_delivery_insert_fault_rolls_back_the_final_message():
    connection, repository = _repository()
    connection.execute(
        "CREATE TRIGGER fail_delivery BEFORE INSERT ON completion_deliveries "
        "BEGIN SELECT RAISE(ABORT, 'injected delivery fault'); END"
    )

    with pytest.raises(sqlite3.IntegrityError, match="injected delivery fault"):
        repository.commit_final_message(
            idempotency_key="turn-2:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="This must not survive.",
            manifest=_manifest(),
        )

    assert connection.in_transaction is False
    assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert (
        connection.execute("SELECT COUNT(*) FROM completion_deliveries").fetchone()[0]
        == 0
    )


def test_import_binding_atomically_replaces_source_message_relation_and_urls():
    connection, repository = _repository()
    source_metadata = {
        "keep": {"imported": True},
        "completion_delivery_import_pending": True,
    }
    connection.execute(
        "INSERT INTO messages(message_id,root_frame_id,branch_id,frame_id,seq,role,"
        "content,metadata,created_at) VALUES(?,?,?,?,?,'assistant',?,?,?)",
        (
            "imported-message",
            "root-1",
            "branch-1",
            "root-1",
            0,
            "Source /api/v1/artifacts/versions/source-version",
            json.dumps(source_metadata),
            800,
        ),
    )
    connection.commit()

    imported = repository.bind_imported_message(
        idempotency_key="package:source-delivery",
        message_id="imported-message",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        expected_current_content=("Source /api/v1/artifacts/versions/source-version"),
        content="Local /api/v1/artifacts/versions/version-1",
        manifest=_manifest(),
        status="published",
        created_at=800,
        published_at=900,
    )

    assert imported["delivery_id"] != "source-delivery"
    assert imported["message_content"].endswith("/version-1")
    assert imported["message_metadata"]["keep"] == {"imported": True}
    assert imported["message_metadata"]["completion_delivery"] == {
        "delivery_id": imported["delivery_id"],
        "manifest_sha256": imported["manifest_sha256"],
        "published_at": 900,
        "status": "published",
    }
    assert [row["delivery_id"] for row in repository.for_session("root-1")] == [
        imported["delivery_id"]
    ]


def test_import_binding_fault_rolls_back_message_update_and_ledger():
    connection, repository = _repository()
    source_metadata = {"completion_delivery_import_pending": True}
    source_content = "Source /api/v1/artifacts/versions/source-version"
    connection.execute(
        "INSERT INTO messages(message_id,root_frame_id,branch_id,frame_id,seq,role,"
        "content,metadata,created_at) VALUES(?,?,?,?,?,'assistant',?,?,?)",
        (
            "imported-message",
            "root-1",
            "branch-1",
            "root-1",
            0,
            source_content,
            json.dumps(source_metadata, sort_keys=True),
            800,
        ),
    )
    connection.execute(
        "CREATE TRIGGER fail_import_delivery BEFORE INSERT ON completion_deliveries "
        "BEGIN SELECT RAISE(ABORT, 'injected import delivery fault'); END"
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match="injected import delivery fault"):
        repository.bind_imported_message(
            idempotency_key="package:source-delivery",
            message_id="imported-message",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            expected_current_content=source_content,
            content="Local /api/v1/artifacts/versions/version-1",
            manifest=_manifest(),
            status="committed",
            created_at=800,
        )

    row = connection.execute(
        "SELECT content,metadata FROM messages WHERE message_id='imported-message'"
    ).fetchone()
    assert row["content"] == source_content
    assert json.loads(row["metadata"]) == source_metadata
    assert connection.in_transaction is False
    assert (
        connection.execute("SELECT COUNT(*) FROM completion_deliveries").fetchone()[0]
        == 0
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "DELETE FROM artifact_versions WHERE version_id='version-1'",
        "UPDATE artifact_versions SET checksum='bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb' WHERE version_id='version-1'",
        "UPDATE artifacts SET project_id='other-project' WHERE artifact_id='artifact-1'",
    ],
)
def test_delivery_commit_rechecks_exact_version_visibility_inside_transaction(mutation):
    connection, repository = _repository()
    connection.execute(mutation)
    connection.commit()

    with pytest.raises(RuntimeError, match="changed before commit"):
        repository.commit_final_message(
            idempotency_key="turn-race:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="This claim must not become visible.",
            manifest=_manifest(),
        )

    assert connection.in_transaction is False
    assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 0
    assert (
        connection.execute("SELECT COUNT(*) FROM completion_deliveries").fetchone()[0]
        == 0
    )


def test_publication_is_write_once_and_committed_rows_are_recoverable():
    _connection, repository = _repository()
    committed = repository.commit_final_message(
        idempotency_key="turn-3:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Durable before publication.",
        manifest=_manifest(),
    )
    assert [row["delivery_id"] for row in repository.committed()] == [
        committed["delivery_id"]
    ]

    published = repository.mark_published(committed["delivery_id"], published_at=2000)
    repeated = repository.mark_published(committed["delivery_id"], published_at=9999)

    assert published["status"] == "published"
    assert published["published_at"] == 2000
    assert published["message_metadata"]["completion_delivery"] == {
        "delivery_id": committed["delivery_id"],
        "manifest_sha256": committed["manifest_sha256"],
        "published_at": 2000,
        "status": "published",
    }
    assert repeated["published_at"] == 2000
    assert repository.committed() == []


def test_recovery_fails_closed_if_durable_manifest_hash_no_longer_matches():
    connection, repository = _repository()
    committed = repository.commit_final_message(
        idempotency_key="turn-4:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Verified before corruption.",
        manifest=_manifest(),
    )
    connection.execute(
        "UPDATE completion_deliveries SET manifest_json='{}' WHERE delivery_id=?",
        (committed["delivery_id"],),
    )
    connection.commit()

    with pytest.raises(RuntimeError, match="manifest hash mismatch"):
        repository.get(committed["delivery_id"])


def test_idempotent_retry_fails_closed_if_version_relation_was_lost():
    connection, repository = _repository()
    committed = repository.commit_final_message(
        idempotency_key="turn-relation:completion",
        root_frame_id="root-1",
        branch_id="branch-1",
        frame_id="root-1",
        content="Durable exact relation.",
        manifest=_manifest(),
    )
    connection.execute(
        "DELETE FROM completion_delivery_artifacts WHERE delivery_id=?",
        (committed["delivery_id"],),
    )
    connection.commit()

    with pytest.raises(RuntimeError, match="Artifact relation mismatch"):
        repository.commit_final_message(
            idempotency_key="turn-relation:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content="Durable exact relation.",
            manifest=_manifest(),
        )
    assert connection.in_transaction is False
    assert connection.execute("SELECT COUNT(*) FROM messages").fetchone()[0] == 1


def test_store_delivery_facade_commits_recovers_and_marks_published(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    root = store.new_frame(project_id="project-1", status="ready")
    snapshot = tmp_path / "artifact-versions" / "version-1.bin"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"aaaa")
    checksum = hashlib.sha256(b"aaaa").hexdigest()
    artifact = store.save_artifact(
        path=str(snapshot),
        filename="result.csv",
        content_type="text/csv",
        size_bytes=4,
        checksum=checksum,
        frame_id=root,
        project_id="project-1",
        snapshot_path=str(snapshot),
    )
    manifest = (
        CompletionDeliveryService(
            store=store,
            data_dir=tmp_path,
        )
        .build_manifest(
            root_frame_id=root,
            project_id="project-1",
            versions=[artifact["version_id"]],
        )
        .value
    )

    committed = store.commit_completion_delivery(
        idempotency_key="store-turn:completion",
        root_frame_id=root,
        branch_id=root,
        frame_id=root,
        content="Durable Store delivery.",
        manifest=manifest,
    )

    assert [
        row["delivery_id"]
        for row in store.committed_completion_deliveries(
            root_frame_id=root,
            branch_id=root,
        )
    ] == [committed["delivery_id"]]
    assert store.get_completion_delivery(committed["delivery_id"])["status"] == (
        "committed"
    )
    published = store.mark_completion_delivery_published(
        committed["delivery_id"],
        published_at=int(committed["created_at"]) + 1,
    )
    assert published["status"] == "published"
    assert published["published_at"] == int(committed["created_at"]) + 1
    assert store.committed_completion_deliveries(root_frame_id=root) == []
    with pytest.raises(ArtifactDeliveryReferenceError, match="completion message"):
        store.delete_artifact(artifact["artifact_id"])
    store.close()


def test_service_and_store_facades_commit_and_promote_one_candidate(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    root = store.new_frame(project_id="project-1", status="ready")
    snapshot = tmp_path / "artifact-versions" / "candidate-version.bin"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"candidate-artifact")
    checksum = hashlib.sha256(b"candidate-artifact").hexdigest()
    artifact = store.save_artifact(
        path=str(snapshot),
        filename="candidate.csv",
        content_type="text/csv",
        size_bytes=len(b"candidate-artifact"),
        checksum=checksum,
        frame_id=root,
        project_id="project-1",
        snapshot_path=str(snapshot),
    )
    service = CompletionDeliveryService(store=store, data_dir=tmp_path)
    verified = service.build_manifest(
        root_frame_id=root,
        project_id="project-1",
        versions=[artifact["version_id"]],
    )
    candidate_content = "Candidate through service."
    committed = service.commit_verified_manifest(
        verified=verified,
        idempotency_key="service-candidate:completion",
        root_frame_id=root,
        branch_id=root,
        frame_id=root,
        content=candidate_content,
        message_metadata=_candidate_metadata(),
    )
    promoted_content = "Promoted through service."

    promoted = service.promote_candidate_delivery(
        delivery_id=committed["delivery_id"],
        message_id=committed["message_id"],
        root_frame_id=root,
        branch_id=root,
        frame_id=root,
        expected_content=candidate_content,
        content=promoted_content,
        message_metadata={
            **_verified_metadata(),
            "candidate_content_sha256": hashlib.sha256(
                candidate_content.encode()
            ).hexdigest(),
            "reviewed_content_sha256": hashlib.sha256(
                promoted_content.encode()
            ).hexdigest(),
        },
    )

    assert store.get_completion_delivery(committed["delivery_id"]) == promoted
    assert promoted["message_content"] == promoted_content
    assert promoted["message_metadata"]["review_status"] == "verified"
    assert (
        promoted["content_sha256"]
        == hashlib.sha256(promoted_content.encode()).hexdigest()
    )
    store.close()


@pytest.mark.parametrize(
    "corrupt",
    [
        "manifest",
        "message_role",
        "delivery_scope",
        "committed_publication",
        "orphan_message",
    ],
)
def test_store_reopen_refuses_a_corrupt_completion_delivery(tmp_path, corrupt):
    """A durable link is revalidated before any conversation projects it."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    root = store.new_frame(project_id="project-1", status="ready")
    snapshot = tmp_path / "artifact-versions" / "version-1.bin"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"aaaa")
    checksum = hashlib.sha256(b"aaaa").hexdigest()
    artifact = store.save_artifact(
        path=str(snapshot),
        filename="result.csv",
        content_type="text/csv",
        size_bytes=4,
        checksum=checksum,
        frame_id=root,
        project_id="project-1",
        snapshot_path=str(snapshot),
    )
    verified = CompletionDeliveryService(store=store, data_dir=tmp_path).build_manifest(
        root_frame_id=root,
        project_id="project-1",
        versions=[artifact["version_id"]],
    )
    committed = store.commit_completion_delivery(
        idempotency_key="store-reopen:completion",
        root_frame_id=root,
        branch_id=root,
        frame_id=root,
        content="Durable [result](/api/v1/artifacts/versions/version-1).",
        manifest=verified.value,
        expected_manifest_sha256=verified.sha256,
    )

    assert store.list_branch_message_boundaries(root)[0]["content"].startswith(
        "Durable"
    )
    with store._lock:  # noqa: SLF001 - inject durable corruption at the DB boundary
        if corrupt == "manifest":
            store._conn.execute(  # noqa: SLF001
                "UPDATE completion_deliveries SET manifest_json='{}' "
                "WHERE delivery_id=?",
                (committed["delivery_id"],),
            )
        elif corrupt == "message_role":
            store._conn.execute(  # noqa: SLF001
                "UPDATE messages SET role='user' WHERE message_id=?",
                (committed["message_id"],),
            )
        elif corrupt == "delivery_scope":
            store._conn.execute(  # noqa: SLF001
                "UPDATE completion_deliveries SET branch_id='other-branch' "
                "WHERE delivery_id=?",
                (committed["delivery_id"],),
            )
        elif corrupt == "committed_publication":
            store._conn.execute(  # noqa: SLF001
                "UPDATE completion_deliveries SET published_at=created_at+1 "
                "WHERE delivery_id=?",
                (committed["delivery_id"],),
            )
        else:
            store._conn.execute(  # noqa: SLF001
                "DELETE FROM completion_deliveries WHERE delivery_id=?",
                (committed["delivery_id"],),
            )
        store._conn.commit()  # noqa: SLF001

    with pytest.raises(RuntimeError, match="completion delivery"):
        store.list_branch_message_boundaries(root)
    store.close()


def test_store_reopen_validates_delivery_projection_with_bounded_queries(tmp_path):
    """A long mixed history must not validate its delivery ledger row by row."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    root = store.new_frame(project_id="project-1", status="ready")
    snapshot = tmp_path / "artifact-versions" / "version-1.bin"
    snapshot.parent.mkdir(parents=True)
    snapshot.write_bytes(b"aaaa")
    checksum = hashlib.sha256(b"aaaa").hexdigest()
    artifact = store.save_artifact(
        path=str(snapshot),
        filename="result.csv",
        content_type="text/csv",
        size_bytes=4,
        checksum=checksum,
        frame_id=root,
        project_id="project-1",
        snapshot_path=str(snapshot),
    )
    manifest = CompletionDeliveryService(
        store=store,
        data_dir=tmp_path,
    ).build_manifest(
        root_frame_id=root,
        project_id="project-1",
        versions=[artifact["version_id"]],
    )
    for index in range(64):
        store.add_message(
            root_frame_id=root,
            branch_id=root,
            frame_id=root,
            role="user",
            content=f"ordinary-{index}",
        )
        store.commit_completion_delivery(
            idempotency_key=f"mixed-{index}:completion",
            root_frame_id=root,
            branch_id=root,
            frame_id=root,
            content=f"delivery-{index}",
            manifest=manifest.value,
            expected_manifest_sha256=manifest.sha256,
        )

    statements: list[str] = []
    with store._lock:  # noqa: SLF001 - observe the exact SQLite read contract
        store._conn.set_trace_callback(statements.append)  # noqa: SLF001
    try:
        messages = store.list_branch_messages(root, limit=None)
    finally:
        with store._lock:  # noqa: SLF001
            store._conn.set_trace_callback(None)  # noqa: SLF001

    assert len(messages) == 128
    assert all("message_id" not in message for message in messages)
    delivery_reads = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and (
            "completion_deliveries" in statement
            or "completion_delivery_artifacts" in statement
        )
    ]
    assert len(delivery_reads) == 2, delivery_reads
    store.close()


def test_delivery_projection_batches_past_sql_parameter_boundary():
    """The 401st delivery opens a second bounded query, not an N+1 loop."""

    connection, repository = _repository()
    for index in range(401):
        repository.commit_final_message(
            idempotency_key=f"batch-{index}:completion",
            root_frame_id="root-1",
            branch_id="branch-1",
            frame_id="root-1",
            content=f"delivery-{index}",
            manifest=_manifest(),
        )
    rows = connection.execute(
        "SELECT seq,role,content,metadata,created_at FROM messages "
        "WHERE root_frame_id='root-1' ORDER BY seq"
    ).fetchall()
    messages = []
    for row in rows:
        message = dict(row)
        message["metadata"] = json.loads(message["metadata"])
        messages.append(message)

    statements: list[str] = []
    connection.set_trace_callback(statements.append)
    try:
        validated = repository.validate_message_projection("root-1", messages)
    finally:
        connection.set_trace_callback(None)

    assert validated == messages
    delivery_reads = [
        statement
        for statement in statements
        if statement.lstrip().upper().startswith("SELECT")
        and (
            "completion_deliveries" in statement
            or "completion_delivery_artifacts" in statement
        )
    ]
    assert len(delivery_reads) == 4, delivery_reads
