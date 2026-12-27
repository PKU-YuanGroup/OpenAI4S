"""Direct contracts for versioned workspace artifact capture."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import openai4s.server.artifacts as artifacts_mod
from openai4s.config import Config, LLMConfig, RoadmapFeatureFlags
from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server.artifacts import (
    CONTENT_FINGERPRINT_ENV,
    ArtifactManager,
    ArtifactOperationError,
    artifact_receipt_map,
)
from openai4s.server.execution_sources import output_artifact_bindings
from openai4s.storage.artifact_observations import (
    CAPTURE_KIND_HEAD_CHECKSUM_REUSED,
)
from openai4s.store import get_store


class ArtifactHarness:
    def __init__(self, tmp_path: Path, *, trusted_delivery: bool = False) -> None:
        cfg = Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            roadmap_features=RoadmapFeatureFlags(
                stage1_trusted_delivery=trusted_delivery
            ),
        )
        self.cfg = cfg
        self.store = get_store(cfg.db_path)
        self.frame_id = self.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        self.workspace = cfg.data_dir / "agent-workspaces" / self.frame_id
        self.workspace.mkdir(parents=True)
        self.broadcasts: list[tuple[str, dict]] = []
        self.environment_calls = 0
        self.manager = ArtifactManager(
            data_dir=cfg.data_dir,
            store=self.store,
            workspace_for=lambda frame_id: self.workspace,
            broadcast=lambda frame_id, event: self.broadcasts.append((frame_id, event)),
            guess_content_type=lambda name: (
                "text/csv" if name.endswith(".csv") else "application/octet-stream"
            ),
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
            trusted_delivery=trusted_delivery,
        )
        self.session = SimpleNamespace(
            root_frame_id=self.frame_id,
            project_id="default",
            workspace=self.workspace,
        )

    def count_environment_captures(self) -> None:
        """Freezing once per capture is the invariant, not once per file.

        Previously counted through an injected `environment_snapshot` port;
        the snapshot now comes from the kernel generation, so the counter
        wraps the method that must stay called exactly once.
        """
        original = self.manager.capture_environment

        def counting(*args, **kwargs):
            self.environment_calls += 1
            return original(*args, **kwargs)

        self.manager.capture_environment = counting


def test_register_freezes_version_before_emitting_event(tmp_path):
    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / "result.csv"
    observed = []

    def emit(event):
        version_id = event["artifact"]["version_id"]
        meta = harness.store.version_meta(version_id)
        snapshot = Path(meta["snapshot_path"])
        observed.append((version_id, snapshot.read_bytes()))

    path.write_bytes(b"ALPHA")
    first = harness.manager.register_file(harness.session, path, "cell-1", emit)
    path.write_bytes(b"BETA")
    second = harness.manager.register_file(harness.session, path, "cell-2", emit)

    assert first["artifact_id"] == second["artifact_id"]
    assert observed == [
        (first["version_id"], b"ALPHA"),
        (second["version_id"], b"BETA"),
    ]
    assert (
        Path(
            harness.store.version_meta(first["version_id"])["snapshot_path"]
        ).read_bytes()
        == b"ALPHA"
    )


def test_trusted_register_freezes_verified_snapshot_before_record(
    tmp_path, monkeypatch
):
    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    path = harness.workspace / "verified.csv"
    path.write_bytes(b"a,b\n1,2\n")
    observed = []
    original = harness.store.record_cell_artifact

    def record_after_freeze(**fields):
        snapshot = Path(fields["snapshot_path"])
        raw = snapshot.read_bytes()
        observed.append((snapshot, fields.copy(), raw))
        assert fields["reuse_matching_head"] is True
        assert fields["size_bytes"] == len(raw)
        assert fields["checksum"] == hashlib.sha256(raw).hexdigest()
        return original(**fields)

    monkeypatch.setattr(harness.store, "record_cell_artifact", record_after_freeze)
    result = harness.manager.register_file(
        harness.session, path, "cell-trusted", lambda event: None
    )

    assert len(observed) == 1
    snapshot, _fields, raw = observed[0]
    assert snapshot.is_file()
    assert raw == b"a,b\n1,2\n"
    assert harness.store.version_meta(result["version_id"])["snapshot_path"] == str(
        snapshot
    )
    assert result["version_id"]


def test_trusted_same_bytes_reuse_head_but_record_each_cell_capture(tmp_path):
    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    path = harness.workspace / "same.csv"
    events = []
    path.write_bytes(b"value\n42\n")

    first = harness.manager.register_file(
        harness.session, path, "cell-1", events.append
    )
    second = harness.manager.register_file(
        harness.session, path, "cell-2", events.append
    )

    assert second["version_id"] == first["version_id"]
    assert second["artifact_id"] == first["artifact_id"]
    assert len(harness.store.list_versions(first["artifact_id"])) == 1
    observations = harness.store.list_artifact_capture_observations(
        version_id=first["version_id"]
    )
    assert [row["producing_cell_id"] for row in observations] == ["cell-1", "cell-2"]
    assert observations[-1]["capture_kind"] == CAPTURE_KIND_HEAD_CHECKSUM_REUSED
    # The second pre-freeze was not selected by COALESCE and is removed; only
    # the head's actual immutable snapshot remains.
    snapshots = list(harness.manager.versions_dir().iterdir())
    assert snapshots == [
        Path(harness.store.version_meta(first["version_id"])["snapshot_path"])
    ]


def test_parent_rewrite_after_child_capture_keeps_parent_production(tmp_path):
    """A child claim excludes only the exact unchanged live-file identity."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    child_frame_id = harness.store.new_frame(
        parent_id=harness.frame_id,
        kind="delegate",
        project_id="default",
        status="ready",
    )
    path = harness.workspace / "shared.txt"
    parent_before = harness.manager.snapshot(harness.workspace)
    path.write_text("child bytes", encoding="utf-8")
    child = harness.manager.register_file(
        harness.session,
        path,
        "child-cell",
        lambda _event: None,
        producer_frame_id=child_frame_id,
    )
    assert child is not None
    harness.manager.claim_delegated_artifacts([child], workspace=harness.workspace)

    # The parent genuinely writes different bytes after the child returns.
    # Its fingerprint no longer matches the one-shot exclusion claim, so this
    # must remain a real parent version rather than being suppressed.
    path.write_text("parent bytes are different", encoding="utf-8")
    parent = harness.manager.capture(
        harness.session,
        1,
        "parent-cell",
        parent_before,
        lambda _event: None,
        language="python",
    )

    assert len(parent.artifacts) == 1
    versions = harness.store.list_versions(child["artifact_id"])
    assert len(versions) == 2
    head = harness.store.version_meta(parent.artifacts[0]["version_id"])
    assert head["frame_id"] == harness.frame_id
    assert head["producing_cell_id"] == "parent-cell"


def test_capture_detects_same_length_rewrite_that_restores_mtime(tmp_path):
    """A writer-controlled timestamp cannot hide changed scientific bytes."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    path = harness.workspace / "preserved-time.txt"
    path.write_text("AAAA", encoding="utf-8")
    original_mtime = path.stat().st_mtime_ns
    before = harness.manager.snapshot(harness.workspace)

    path.write_text("BBBB", encoding="utf-8")
    os.utime(path, ns=(original_mtime, original_mtime))
    captured = harness.manager.capture(
        harness.session,
        1,
        "cell-preserved-time",
        before,
        lambda _event: None,
        language="python",
    )

    assert [artifact["filename"] for artifact in captured.artifacts] == [
        "preserved-time.txt"
    ]
    version = harness.store.version_meta(captured.artifacts[0]["version_id"])
    assert Path(version["snapshot_path"]).read_text(encoding="utf-8") == "BBBB"
    assert version["producing_cell_id"] == "cell-preserved-time"


def test_trusted_register_rejects_mid_freeze_rewrite_with_restored_mtime(
    tmp_path, monkeypatch
):
    """A same-size rewrite during the descriptor stream leaves no claim."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    path = harness.workspace / "mid-freeze.bin"
    original = b"A" * (1024 * 1024 + 4096)
    replacement = b"B" * len(original)
    path.write_bytes(original)
    source_stat = path.stat()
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
            with path.open("r+b", buffering=0) as stream:
                stream.write(replacement)
                os.fsync(stream.fileno())
            os.utime(
                path,
                ns=(source_stat.st_atime_ns, source_stat.st_mtime_ns),
            )
        return chunk

    monkeypatch.setattr(
        "openai4s.server.artifacts.os.read", rewrite_after_first_source_read
    )

    with pytest.raises(ArtifactOperationError, match="snapshot freeze failed"):
        harness.manager.register_file(
            harness.session,
            path,
            "cell-mid-freeze",
            lambda _event: None,
        )

    assert mutated is True
    assert path.stat().st_size == len(original)
    assert path.stat().st_mtime_ns == source_stat.st_mtime_ns
    assert (
        harness.store.list_artifacts(
            {"root_frame_id": harness.frame_id, "project_id": "default"}
        )
        == []
    )
    assert harness.store.list_artifact_capture_observations() == []
    assert (
        harness.store._conn.execute(  # noqa: SLF001 - assert no hidden version row
            "SELECT COUNT(*) FROM artifact_versions"
        ).fetchone()[0]
        == 0
    )
    assert list(harness.manager.versions_dir().iterdir()) == []


def test_child_claim_survives_every_nested_ancestor_sweep(tmp_path):
    """A grandchild must not be reassigned first to its parent, then root."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    child_frame_id = harness.store.new_frame(
        parent_id=harness.frame_id,
        kind="delegate",
        project_id="default",
        status="ready",
    )
    grandchild_frame_id = harness.store.new_frame(
        parent_id=child_frame_id,
        kind="delegate",
        project_id="default",
        status="ready",
    )
    path = harness.workspace / "nested.txt"
    root_before = harness.manager.snapshot(harness.workspace)
    child_before = harness.manager.snapshot(harness.workspace)
    path.write_text("grandchild bytes", encoding="utf-8")
    grandchild = harness.manager.register_file(
        harness.session,
        path,
        "grandchild-cell",
        lambda _event: None,
        producer_frame_id=grandchild_frame_id,
    )
    assert grandchild is not None
    harness.manager.claim_delegated_artifacts([grandchild], workspace=harness.workspace)

    child_capture = harness.manager.capture(
        harness.session,
        1,
        "child-cell",
        child_before,
        lambda _event: None,
        language="python",
        producer_frame_id=child_frame_id,
    )
    root_capture = harness.manager.capture(
        harness.session,
        1,
        "root-cell",
        root_before,
        lambda _event: None,
        language="python",
    )

    assert child_capture.artifacts == []
    assert root_capture.artifacts == []
    assert harness.manager._delegated_claims == {}
    versions = harness.store.list_versions(grandchild["artifact_id"])
    assert len(versions) == 1
    metadata = harness.store.version_meta(grandchild["version_id"])
    assert metadata["frame_id"] == grandchild_frame_id
    observations = harness.store.list_artifact_capture_observations(
        version_id=grandchild["version_id"]
    )
    assert [(row["frame_id"], row["producing_cell_id"]) for row in observations] == [
        (grandchild_frame_id, "grandchild-cell")
    ]


def test_failed_child_capture_cannot_be_laundered_by_parent_sweep(
    tmp_path, monkeypatch
):
    """Trusted capture failure is sticky for the exact unchanged child bytes."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    child_frame_id = harness.store.new_frame(
        parent_id=harness.frame_id,
        kind="delegate",
        project_id="default",
        status="ready",
    )
    hooks = harness.manager.delegated_cell_hooks(
        harness.session, child_frame_id, lambda _event: None
    )
    action = SimpleNamespace(language="python")
    token = hooks.before(action)
    path = harness.workspace / "uncaptured-child.txt"
    path.write_text("child bytes", encoding="utf-8")
    original_register = harness.manager.register_file
    monkeypatch.setattr(
        harness.manager,
        "register_file",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            RuntimeError("injected child capture fault")
        ),
    )

    with pytest.raises(RuntimeError, match="injected child capture fault"):
        hooks.after(action, token, {"id": "child-cell"})

    monkeypatch.setattr(harness.manager, "register_file", original_register)
    with pytest.raises(
        ArtifactOperationError, match="delegated artifact capture failed"
    ):
        harness.manager.capture(
            harness.session,
            1,
            "parent-cell",
            token.before,
            lambda _event: None,
            language="python",
        )
    assert (
        harness.store.artifact_by_filename(
            "uncaptured-child.txt", harness.frame_id, strict=True
        )
        is None
    )


def test_receipt_set_is_fully_verified_before_any_artifact_is_published(tmp_path):
    """A later bad receipt cannot leave a committed prefix or event behind."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    before = harness.manager.snapshot(harness.workspace)
    first = harness.workspace / "first.txt"
    second = harness.workspace / "second.txt"
    first.write_bytes(b"first\n")
    second.write_bytes(b"second\n")
    events = []
    receipts = artifact_receipt_map(
        [
            {
                "filename": first.name,
                "checksum": hashlib.sha256(first.read_bytes()).hexdigest(),
                "source": {"kind": "test", "ordinal": 1},
            },
            {
                "filename": second.name,
                "checksum": "0" * 64,
                "source": {"kind": "test", "ordinal": 2},
            },
        ]
    )

    with pytest.raises(
        ArtifactOperationError, match="receipt did not match captured bytes"
    ):
        harness.manager.capture(
            harness.session,
            1,
            "cell-receipts",
            before,
            events.append,
            artifact_receipts=receipts,
        )

    assert events == []
    assert (
        harness.store.artifact_by_filename(first.name, harness.frame_id, strict=True)
        is None
    )
    assert (
        harness.store.artifact_by_filename(second.name, harness.frame_id, strict=True)
        is None
    )


@pytest.mark.parametrize("invalid_input", ["foreign", "absent"])
def test_receipt_lineage_set_is_scoped_before_any_artifact_is_published(
    tmp_path, invalid_input
):
    """Receipt N cannot publish an earlier prefix with invalid lineage."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=False)
    if invalid_input == "foreign":
        foreign_frame = harness.store.new_frame(
            kind="turn", project_id="foreign-project", status="ready"
        )
        foreign_path = tmp_path / "foreign-input.txt"
        foreign_path.write_bytes(b"foreign\n")
        foreign = harness.store.save_artifact(
            path=str(foreign_path),
            filename=foreign_path.name,
            content_type="text/plain",
            size_bytes=foreign_path.stat().st_size,
            checksum=hashlib.sha256(foreign_path.read_bytes()).hexdigest(),
            frame_id=foreign_frame,
        )
        invalid_version_id = foreign["version_id"]
    else:
        invalid_version_id = "v-absent"

    before = harness.manager.snapshot(harness.workspace)
    first = harness.workspace / "first.txt"
    second = harness.workspace / "second.txt"
    first.write_bytes(b"first\n")
    second.write_bytes(b"second\n")
    receipts = artifact_receipt_map(
        [
            {
                "filename": first.name,
                "checksum": hashlib.sha256(first.read_bytes()).hexdigest(),
                "source": {
                    "kind": "remote_compute",
                    "input_versions": [],
                },
            },
            {
                "filename": second.name,
                "checksum": hashlib.sha256(second.read_bytes()).hexdigest(),
                "source": {
                    "kind": "remote_compute",
                    "input_versions": [invalid_version_id],
                },
            },
        ]
    )
    events = []

    with pytest.raises(
        ArtifactOperationError, match="receipt lineage evidence is invalid"
    ):
        harness.manager.capture(
            harness.session,
            1,
            "cell-invalid-lineage",
            before,
            events.append,
            artifact_receipts=receipts,
        )

    assert events == []
    for path in (first, second):
        assert (
            harness.store.artifact_by_filename(path.name, harness.frame_id, strict=True)
            is None
        )
    assert list(harness.manager.versions_dir().iterdir()) == []


def test_receipt_prefreeze_race_publishes_no_partial_artifacts(tmp_path, monkeypatch):
    """A rewrite while the receipt set freezes fails before row/event one."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=False)
    before = harness.manager.snapshot(harness.workspace)
    first = harness.workspace / "first.txt"
    second = harness.workspace / "second.txt"
    first.write_bytes(b"first\n")
    second.write_bytes(b"second\n")
    receipts = artifact_receipt_map(
        [
            {
                "filename": first.name,
                "checksum": hashlib.sha256(first.read_bytes()).hexdigest(),
                "source": {"kind": "test", "ordinal": 1},
            },
            {
                "filename": second.name,
                "checksum": hashlib.sha256(second.read_bytes()).hexdigest(),
                "source": {"kind": "test", "ordinal": 2},
            },
        ]
    )
    original_freeze = harness.manager.freeze_capture_snapshot

    def freeze_then_race(filename, source_path):
        frozen = original_freeze(filename, source_path)
        if filename == first.name:
            second.write_bytes(b"kernel-thread-rewrite\n")
        return frozen

    monkeypatch.setattr(harness.manager, "freeze_capture_snapshot", freeze_then_race)
    events = []
    with pytest.raises(
        ArtifactOperationError, match="receipt did not match captured bytes"
    ):
        harness.manager.capture(
            harness.session,
            1,
            "cell-raced-receipts",
            before,
            events.append,
            artifact_receipts=receipts,
        )

    assert events == []
    assert (
        harness.store.list_artifacts(
            {"root_frame_id": harness.frame_id, "project_id": "default"}
        )
        == []
    )
    assert harness.store.list_artifact_capture_observations() == []
    assert (
        harness.store._conn.execute(  # noqa: SLF001 - no hidden partial row
            "SELECT COUNT(*) FROM artifact_versions"
        ).fetchone()[0]
        == 0
    )
    assert list(harness.manager.versions_dir().iterdir()) == []


def test_receipts_reuse_prefrozen_bytes_when_trusted_delivery_is_off(
    tmp_path, monkeypatch
):
    """Stage 10/11 evidence stays immutable independently of Stage 1."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=False)
    before = harness.manager.snapshot(harness.workspace)
    first = harness.workspace / "first.txt"
    second = harness.workspace / "second.txt"
    first_bytes = b"first\n"
    second_bytes = b"second\n"
    first.write_bytes(first_bytes)
    second.write_bytes(second_bytes)
    receipts = artifact_receipt_map(
        [
            {
                "filename": first.name,
                "checksum": hashlib.sha256(first_bytes).hexdigest(),
                "source": {"kind": "test", "ordinal": 1},
            },
            {
                "filename": second.name,
                "checksum": hashlib.sha256(second_bytes).hexdigest(),
                "source": {"kind": "test", "ordinal": 2},
            },
        ]
    )
    original_register = harness.manager.register_file

    def register_then_race(session, path, cell_id, emit, *args, **kwargs):
        result = original_register(session, path, cell_id, emit, *args, **kwargs)
        if path.name == first.name:
            second.write_bytes(b"late-kernel-thread-rewrite\n")
        return result

    monkeypatch.setattr(harness.manager, "register_file", register_then_race)
    events = []
    captured = harness.manager.capture(
        harness.session,
        1,
        "cell-prefrozen-receipts",
        before,
        events.append,
        artifact_receipts=receipts,
    )

    assert len(captured.artifacts) == 2
    assert len(events) == 2
    second_artifact = next(
        item for item in captured.artifacts if item["filename"] == second.name
    )
    second_meta = harness.store.version_meta(second_artifact["version_id"])
    second_snapshot = Path(second_meta["snapshot_path"])
    assert second_snapshot.read_bytes() == second_bytes
    assert second_meta["checksum"] == hashlib.sha256(second_bytes).hexdigest()
    assert second.read_bytes() == b"late-kernel-thread-rewrite\n"


def test_duplicate_delegated_receipt_is_rejected_and_claimed_failed(tmp_path):
    """One final file cannot consume two child Host-call receipts."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    child_frame_id = harness.store.new_frame(
        parent_id=harness.frame_id,
        kind="delegate",
        project_id="default",
        status="ready",
    )
    hooks = harness.manager.delegated_cell_hooks(
        harness.session, child_frame_id, lambda _event: None
    )
    action = SimpleNamespace(language="python")
    token = hooks.before(action)
    path = harness.workspace / "duplicate-child.txt"
    path.write_bytes(b"child\n")
    receipt = {
        "filename": path.name,
        "checksum": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source": {"kind": "test"},
    }

    with pytest.raises(ArtifactOperationError, match="claimed more than once"):
        hooks.after(
            action,
            token,
            {
                "id": "child-cell",
                "_openai4s_artifact_receipts": [receipt, dict(receipt)],
            },
        )

    assert (
        harness.store.artifact_by_filename(path.name, harness.frame_id, strict=True)
        is None
    )
    with pytest.raises(
        ArtifactOperationError, match="delegated artifact capture failed"
    ):
        harness.manager.capture(
            harness.session,
            1,
            "parent-cell",
            token.before,
            lambda _event: None,
            language="python",
        )


def test_delegated_claim_capacity_fails_closed_instead_of_evicting(
    tmp_path, monkeypatch
):
    """Losing an old claim at the cap would make its bytes become parent's."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    monkeypatch.setattr(harness.manager, "_DELEGATED_CLAIM_MAX", 1)
    child_frame_id = harness.store.new_frame(
        parent_id=harness.frame_id,
        kind="delegate",
        project_id="default",
        status="ready",
    )
    parent_before = harness.manager.snapshot(harness.workspace)

    captured = []
    for index in range(2):
        path = harness.workspace / f"child-{index}.txt"
        path.write_text(f"child {index}", encoding="utf-8")
        artifact = harness.manager.register_file(
            harness.session,
            path,
            f"child-cell-{index}",
            lambda _event: None,
            producer_frame_id=child_frame_id,
        )
        assert artifact is not None
        captured.append(artifact)

    harness.manager.claim_delegated_artifacts(
        [captured[0]], workspace=harness.workspace
    )
    with pytest.raises(
        ArtifactOperationError, match="delegated artifact claim capacity exceeded"
    ):
        harness.manager.claim_delegated_artifacts(
            [captured[1]], workspace=harness.workspace
        )

    # Both versions are already child-owned. The critical assertion is that an
    # enclosing sweep cannot continue after exact exclusion state overflowed.
    with pytest.raises(
        ArtifactOperationError, match="delegated artifact claim capacity exceeded"
    ):
        harness.manager.capture(
            harness.session,
            1,
            "parent-cell",
            parent_before,
            lambda _event: None,
            language="python",
        )
    for artifact in captured:
        observations = harness.store.list_artifact_capture_observations(
            version_id=artifact["version_id"]
        )
        assert len(observations) == 1
        assert observations[0]["frame_id"] == child_frame_id
        assert observations[0]["producing_cell_id"].startswith("child-cell-")

    # Capacity loss is scoped to the affected session workspace. A single
    # pathological session must not brick Artifact capture for the daemon.
    other_frame = harness.store.new_frame(
        kind="turn", project_id="default", status="ready"
    )
    other_workspace = harness.cfg.data_dir / "agent-workspaces" / other_frame
    other_workspace.mkdir(parents=True)
    other_session = SimpleNamespace(
        root_frame_id=other_frame,
        project_id="default",
        workspace=other_workspace,
    )
    other_before = harness.manager.snapshot(other_workspace)
    (other_workspace / "independent.txt").write_text("safe", encoding="utf-8")
    independent = harness.manager.capture(
        other_session,
        1,
        "other-cell",
        other_before,
        lambda _event: None,
        language="python",
    )
    assert [item["filename"] for item in independent.artifacts] == ["independent.txt"]


def test_trusted_record_fault_removes_unreferenced_prefreeze(tmp_path, monkeypatch):
    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    path = harness.workspace / "fault.csv"
    path.write_bytes(b"x\n1\n")
    frozen_paths = []

    def fail_record(**fields):
        frozen = Path(fields["snapshot_path"])
        assert frozen.is_file()
        frozen_paths.append(frozen)
        raise RuntimeError("injected record failure")

    monkeypatch.setattr(harness.store, "record_cell_artifact", fail_record)
    emitted = []
    with pytest.raises(RuntimeError, match="injected record failure"):
        harness.manager.register_file(
            harness.session, path, "cell-fault", emitted.append
        )

    assert emitted == []
    assert frozen_paths and not frozen_paths[0].exists()
    assert list(harness.manager.versions_dir().iterdir()) == []


def test_trusted_snapshot_verification_failure_never_records_or_leaves_bytes(
    tmp_path, monkeypatch
):
    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    path = harness.workspace / "mismatch.csv"
    path.write_bytes(b"x\n1\n")
    monkeypatch.setattr(harness.manager, "checksum", lambda _path: "0" * 64)

    with pytest.raises(ArtifactOperationError, match="snapshot freeze failed"):
        harness.manager.register_file(
            harness.session, path, "cell-mismatch", lambda event: None
        )

    assert (
        harness.store.artifact_by_filename(path.name, harness.frame_id, strict=True)
        is None
    )
    assert list(harness.manager.versions_dir().iterdir()) == []


def test_capture_finalizes_provenance_version_without_duplicating_it(tmp_path):
    harness = ArtifactHarness(tmp_path)
    source = harness.workspace / "input.txt"
    source.write_text("science")
    source_record = harness.store.save_artifact(
        path=str(source),
        filename=source.name,
        content_type="text/plain",
        size_bytes=7,
        # The real digest: a read is tagged only when the live bytes verify.
        checksum=hashlib.sha256(b"science").hexdigest(),
        frame_id=harness.frame_id,
        project_id="default",
    )
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    events = []

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        before = harness.manager.snapshot(harness.workspace)
        first_result = kernel.execute(
            "text = open('input.txt').read()\n"
            "with open('derived.txt', 'w') as handle:\n"
            "    handle.write(text.upper())\n",
            cell_id="cell-derived-1",
        )
        assert first_result["error"] is None
        output = harness.store.artifact_by_filename(
            "derived.txt", harness.frame_id, strict=True
        )
        assert output is not None
        provenance_version = output["latest_version_id"]
        assert len(harness.store.list_versions(output["artifact_id"])) == 1

        first_capture = harness.manager.capture(
            harness.session,
            1,
            "cell-derived-1",
            before,
            events.append,
            language="python",
        )

        assert first_capture.artifacts[0]["version_id"] == provenance_version
        assert events[0]["artifact"]["version_id"] == provenance_version
        assert events[0]["producing_cell_id"] == "cell-derived-1"
        assert events[0]["artifact"]["producing_cell_id"] == "cell-derived-1"
        output = harness.store.get_artifact(output["artifact_id"])
        assert output["latest_version_id"] == provenance_version
        assert len(harness.store.list_versions(output["artifact_id"])) == 1
        metadata = harness.store.version_meta(provenance_version)
        assert metadata["env_snapshot_id"] is not None
        assert Path(metadata["snapshot_path"]).read_text() == "SCIENCE"
        assert harness.store.lineage_inputs(provenance_version) == [
            {
                "version_id": source_record["version_id"],
                "filename": "input.txt",
                "path": str(source),
            }
        ]

        before_second = harness.manager.snapshot(harness.workspace)
        second_result = kernel.execute(
            "text = open('input.txt').read()\n"
            "with open('derived.txt', 'w') as handle:\n"
            "    handle.write(text.lower())\n",
            cell_id="cell-derived-2",
        )
        assert second_result["error"] is None
        second_capture = harness.manager.capture(
            harness.session,
            2,
            "cell-derived-2",
            before_second,
            events.append,
            language="python",
        )

    assert second_capture.artifacts[0]["artifact_id"] == output["artifact_id"]
    second_version = second_capture.artifacts[0]["version_id"]
    assert second_version != provenance_version
    assert len(harness.store.list_versions(output["artifact_id"])) == 2
    assert Path(
        harness.store.resolve_artifact_path(provenance_version)
    ).read_text() == ("SCIENCE")
    assert Path(harness.store.resolve_artifact_path(second_version)).read_text() == (
        "science"
    )
    assert (
        len(
            harness.store.list_artifacts(
                {"root_frame_id": harness.frame_id, "filename": "derived.txt"}
            )
        )
        == 1
    )


def test_explicit_save_merges_provenance_and_capture_into_one_complete_version(
    tmp_path,
):
    harness = ArtifactHarness(tmp_path)
    source = harness.workspace / "input.txt"
    source.write_text("science")
    source_record = harness.store.save_artifact(
        path=str(source),
        filename=source.name,
        content_type="text/plain",
        size_bytes=7,
        # The real digest: a read is tagged only when the live bytes verify.
        checksum=hashlib.sha256(b"science").hexdigest(),
        frame_id=harness.frame_id,
        project_id="default",
    )
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    events = []

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        before = harness.manager.snapshot(harness.workspace)
        result = kernel.execute(
            "text = open('input.txt').read()\n"
            "with open('manual.csv', 'w') as handle:\n"
            "    handle.write(text.upper())\n"
            "saved = host.save_artifact(\n"
            "    'manual.csv', 'published/result.csv',\n"
            "    content_type='application/x-science',\n"
            f"    input_version_ids=['{source_record['version_id']}'],\n"
            "    producing_cell_id='declared-producer',\n"
            "    priority=2,\n"
            ")\n"
            "print(saved['version_id'])\n"
            "print(saved['path'])\n",
            cell_id="cell-explicit",
        )
        assert result["error"] is None
        saved_version, returned_path = result["stdout"].splitlines()
        before_capture = harness.store.version_meta(saved_version)
        capture = harness.manager.capture(
            harness.session,
            1,
            "cell-explicit",
            before,
            events.append,
            language="python",
        )

    artifact = harness.store.artifact_by_filename(
        "published/result.csv", harness.frame_id, strict=True
    )
    assert artifact is not None
    assert artifact["priority"] == 2
    assert artifact["latest_version_id"] == saved_version
    assert len(harness.store.list_versions(artifact["artifact_id"])) == 1
    assert capture.files_written == ["manual.csv"]
    assert capture.artifacts[0]["version_id"] == saved_version
    assert capture.artifacts[0]["filename"] == "published/result.csv"
    assert events[0]["artifact"]["filename"] == "published/result.csv"
    metadata = harness.store.version_meta(saved_version)
    assert metadata["producing_cell_id"] == "cell-explicit"
    assert metadata["content_type"] == "application/x-science"
    assert artifact["content_type"] == "application/x-science"
    assert capture.artifacts[0]["content_type"] == "application/x-science"
    assert metadata["path"] == str(harness.workspace / "manual.csv")
    assert metadata["snapshot_path"] == before_capture["snapshot_path"]
    assert returned_path == metadata["snapshot_path"]
    assert Path(metadata["snapshot_path"]).read_text() == "SCIENCE"
    assert metadata["env_snapshot_id"] is not None
    assert harness.store.lineage_inputs(saved_version) == [
        {
            "version_id": source_record["version_id"],
            "filename": "input.txt",
            "path": str(source),
        }
    ]
    assert (
        harness.store.artifact_by_filename("manual.csv", harness.frame_id, strict=True)
        is None
    )


def test_trusted_provenance_record_reuses_same_bytes_across_cells(tmp_path):
    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    source = harness.workspace / "source.txt"
    source.write_text("same")
    harness.store.save_artifact(
        path=str(source),
        filename=source.name,
        content_type="text/plain",
        size_bytes=4,
        checksum=hashlib.sha256(b"same").hexdigest(),
        frame_id=harness.frame_id,
        project_id="default",
    )
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        first = kernel.execute(
            "text = open('source.txt').read()\n"
            "with open('derived.txt', 'w') as handle:\n"
            "    handle.write(text)\n",
            cell_id="cell-provenance-first",
        )
        second = kernel.execute(
            "text = open('source.txt').read()\n"
            "with open('derived.txt', 'w') as handle:\n"
            "    handle.write(text)\n",
            cell_id="cell-provenance-second",
        )

    assert first["error"] is None and second["error"] is None
    artifact = harness.store.artifact_by_filename(
        "derived.txt", harness.frame_id, strict=True
    )
    assert len(harness.store.list_versions(artifact["artifact_id"])) == 1
    observations = harness.store.list_artifact_capture_observations(
        artifact_id=artifact["artifact_id"]
    )
    assert [row["producing_cell_id"] for row in observations] == [
        "cell-provenance-first",
        "cell-provenance-second",
    ]


def test_repeated_explicit_saves_remain_versions_and_capture_adds_no_third(tmp_path):
    harness = ArtifactHarness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        before = harness.manager.snapshot(harness.workspace)
        result = kernel.execute(
            "open('repeat.txt', 'w').write('same')\n"
            "first = host.save_artifact('repeat.txt')\n"
            "second = host.save_artifact('repeat.txt')\n"
            "print(first['version_id'])\n"
            "print(second['version_id'])\n",
            cell_id="cell-repeat",
        )
        assert result["error"] is None
        first_version, second_version = result["stdout"].splitlines()
        capture = harness.manager.capture(
            harness.session,
            1,
            "cell-repeat",
            before,
            lambda event: None,
            language="python",
        )

    artifact = harness.store.artifact_by_filename(
        "repeat.txt", harness.frame_id, strict=True
    )
    assert first_version != second_version
    assert artifact["latest_version_id"] == second_version
    assert capture.artifacts[0]["version_id"] == second_version
    versions = harness.store.list_versions(artifact["artifact_id"])
    assert {version["version_id"] for version in versions} == {
        first_version,
        second_version,
    }
    assert all(
        Path(
            harness.store.version_meta(version["version_id"])["snapshot_path"]
        ).is_file()
        for version in versions
    )


def test_trusted_explicit_save_reuses_same_bytes_across_cells_with_observations(
    tmp_path,
):
    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        first = kernel.execute(
            "open('repeat.txt', 'w').write('same')\n"
            "print(host.save_artifact('repeat.txt')['version_id'])\n",
            cell_id="cell-explicit-first",
        )
        second = kernel.execute(
            "open('repeat.txt', 'w').write('same')\n"
            "print(host.save_artifact('repeat.txt')['version_id'])\n",
            cell_id="cell-explicit-second",
        )

    assert first["error"] is None and second["error"] is None
    assert first["stdout"].strip() == second["stdout"].strip()
    artifact = harness.store.artifact_by_filename(
        "repeat.txt", harness.frame_id, strict=True
    )
    assert len(harness.store.list_versions(artifact["artifact_id"])) == 1
    observations = harness.store.list_artifact_capture_observations(
        artifact_id=artifact["artifact_id"]
    )
    assert [row["producing_cell_id"] for row in observations] == [
        "cell-explicit-first",
        "cell-explicit-second",
    ]
    assert observations[-1]["capture_kind"] == CAPTURE_KIND_HEAD_CHECKSUM_REUSED


def test_protect_latest_backfills_live_bytes_for_legacy_version(tmp_path):
    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / "legacy.txt"
    path.write_bytes(b"ALPHA")
    legacy = harness.store.save_artifact(
        path=str(path),
        filename=path.name,
        content_type="text/plain",
        size_bytes=5,
        checksum=hashlib.sha256(b"ALPHA").hexdigest(),
        producing_cell_id="cell-legacy",
        frame_id=harness.frame_id,
        project_id="default",
    )

    harness.manager.protect_latest(harness.session)

    metadata = harness.store.version_meta(legacy["version_id"])
    assert Path(metadata["snapshot_path"]).read_bytes() == b"ALPHA"


def test_restore_backfills_legacy_latest_before_broadcast(tmp_path):
    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / "report.txt"
    path.write_bytes(b"ALPHA")
    first = harness.manager.register_file(
        harness.session, path, "cell-1", lambda event: None
    )

    # Simulate a pre-snapshot version: latest points at the mutable live path.
    path.write_bytes(b"BETA")
    legacy = harness.store.save_artifact(
        path=str(path),
        filename=path.name,
        content_type="text/plain",
        size_bytes=4,
        checksum=hashlib.sha256(b"BETA").hexdigest(),
        producing_cell_id="cell-2",
        frame_id=harness.frame_id,
        project_id="default",
        artifact_id=first["artifact_id"],
    )
    checked_during_broadcast = []

    def broadcast(frame_id, event):
        legacy_meta = harness.store.version_meta(legacy["version_id"])
        checked_during_broadcast.append(
            (
                path.read_bytes(),
                Path(legacy_meta["snapshot_path"]).read_bytes(),
                harness.store.get_artifact(first["artifact_id"])["latest_version_id"],
            )
        )

    harness.manager.broadcast = broadcast
    result = harness.manager.restore(first["artifact_id"], first["version_id"])

    assert result["ok"] is True
    restored_version_id = result["version_id"]
    assert restored_version_id not in {
        first["version_id"],
        legacy["version_id"],
    }
    assert result["restored_from_version_id"] == first["version_id"]
    assert checked_during_broadcast == [(b"ALPHA", b"BETA", restored_version_id)]
    assert harness.store.lineage_edges_for(restored_version_id, "up") == [
        first["version_id"]
    ]


def test_restore_carries_the_retrieval_provenance_forward(tmp_path):
    """A restored version must keep the source row's retrieval envelope — the URL,
    timestamp and response hash that say where the bytes came from.

    `record_artifact_restore` inserted the new latest row copying only
    `env_snapshot_id`, so a retrieval-backed version looked *unsourced* after a
    restore in latest-version exports and evidence checks, even though the
    historical row it was restored from was fully sourced.
    """
    harness = ArtifactHarness(tmp_path)
    snap = harness.workspace / ".snap-alpha"
    snap.write_bytes(b"ALPHA")
    envelope = {
        "url": "https://example.org/data.csv",
        "retrieved_at": 1_700_000_000,
        "sha256": hashlib.sha256(b"ALPHA").hexdigest(),
    }
    first = harness.store.save_artifact(
        path=str(harness.workspace / "data.csv"),
        filename="data.csv",
        content_type="text/csv",
        size_bytes=5,
        checksum=hashlib.sha256(b"ALPHA").hexdigest(),
        producing_cell_id="cell-1",
        frame_id=harness.frame_id,
        project_id="default",
        snapshot_path=str(snap),
        source=envelope,
    )
    # A newer version becomes latest, so the sourced row is a historical one.
    second = harness.store.save_artifact(
        path=str(harness.workspace / "data.csv"),
        filename="data.csv",
        content_type="text/csv",
        size_bytes=4,
        checksum=hashlib.sha256(b"BETA").hexdigest(),
        producing_cell_id="cell-2",
        frame_id=harness.frame_id,
        project_id="default",
        artifact_id=first["artifact_id"],
    )

    restored = harness.store.record_artifact_restore(
        artifact_id=first["artifact_id"],
        source_version_id=first["version_id"],
        expected_latest_version_id=second["version_id"],
        version_id="v-restored-provenance",
        path=str(harness.workspace / "data.csv"),
        snapshot_path=str(snap),
        size_bytes=5,
        checksum=hashlib.sha256(b"ALPHA").hexdigest(),
        frame_id=harness.frame_id,
    )

    restored_meta = harness.store.version_meta(restored["version_id"])
    source_meta = harness.store.version_meta(first["version_id"])
    assert restored_meta["source"], "restored version lost its retrieval envelope"
    assert restored_meta["source"] == source_meta["source"]
    assert "example.org/data.csv" in restored_meta["source"]


def test_restore_rejects_corrupt_snapshot_and_workspace_drift(tmp_path):
    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / "result.txt"
    path.write_bytes(b"ALPHA")
    first = harness.manager.register_file(
        harness.session, path, "cell-1", lambda event: None
    )
    path.write_bytes(b"BETA")
    second = harness.manager.register_file(
        harness.session, path, "cell-2", lambda event: None
    )

    source = harness.store.version_meta(first["version_id"])
    Path(source["snapshot_path"]).write_bytes(b"tampered")
    result = harness.manager.restore(first["artifact_id"], first["version_id"])
    assert "checksum verification failed" in result["error"]
    assert path.read_bytes() == b"BETA"
    assert (
        harness.store.get_artifact(first["artifact_id"])["latest_version_id"]
        == second["version_id"]
    )
    assert len(harness.store.list_versions(first["artifact_id"])) == 2

    outside = tmp_path / "outside-snapshot"
    outside.write_bytes(b"ALPHA")
    harness.store.set_version_snapshot(first["version_id"], str(outside))
    result = harness.manager.restore(first["artifact_id"], first["version_id"])
    assert "outside trusted storage" in result["error"]
    assert path.read_bytes() == b"BETA"

    Path(source["snapshot_path"]).write_bytes(b"ALPHA")
    harness.store.set_version_snapshot(first["version_id"], source["snapshot_path"])
    path.write_bytes(b"external edit")
    result = harness.manager.restore(first["artifact_id"], first["version_id"])
    assert "unversioned changes" in result["error"]
    assert path.read_bytes() == b"external edit"
    assert len(harness.store.list_versions(first["artifact_id"])) == 2


def test_restore_expected_latest_cas_rolls_back_live_and_new_snapshot(
    tmp_path, monkeypatch
):
    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / "result.txt"
    path.write_bytes(b"ALPHA")
    first = harness.manager.register_file(
        harness.session, path, "cell-1", lambda event: None
    )
    path.write_bytes(b"BETA")
    second = harness.manager.register_file(
        harness.session, path, "cell-2", lambda event: None
    )
    snapshots_before = set(harness.manager.versions_dir().iterdir())
    original_record = harness.store.record_artifact_restore
    raced = {}

    def race_then_record(**fields):
        race_path = harness.workspace / "race.txt"
        race_path.write_bytes(b"GAMMA")
        race_snapshot = harness.manager.versions_dir() / "race-gamma"
        race_snapshot.write_bytes(b"GAMMA")
        raced.update(
            harness.store.save_artifact(
                path=str(race_path),
                filename="result.txt",
                content_type="text/plain",
                size_bytes=5,
                checksum=hashlib.sha256(b"GAMMA").hexdigest(),
                frame_id=harness.frame_id,
                artifact_id=first["artifact_id"],
                snapshot_path=str(race_snapshot),
            )
        )
        return original_record(**fields)

    monkeypatch.setattr(harness.store, "record_artifact_restore", race_then_record)
    result = harness.manager.restore(first["artifact_id"], first["version_id"])

    assert "changed concurrently" in result["error"]
    assert path.read_bytes() == b"BETA"
    assert (
        harness.store.get_artifact(first["artifact_id"])["latest_version_id"]
        == raced["version_id"]
    )
    assert harness.store.version_meta(second["version_id"])["checksum"] == (
        hashlib.sha256(b"BETA").hexdigest()
    )
    assert len(harness.store.list_versions(first["artifact_id"])) == 3
    assert harness.store.lineage_edges_for(first["version_id"], "down") == []
    added_snapshots = set(harness.manager.versions_dir().iterdir()) - snapshots_before
    assert added_snapshots == {harness.manager.versions_dir() / "race-gamma"}


def test_python_capture_uses_one_environment_and_orders_figure_first(tmp_path):
    harness = ArtifactHarness(tmp_path)
    before = harness.manager.snapshot(harness.workspace)
    (harness.workspace / "table.csv").write_text("x\n1\n")
    remote_calls = 0
    events = []

    def run_system_cell(code):
        assert "matplotlib" in code
        (harness.workspace / "figure_cell1_1.png").write_bytes(b"PNG")
        return {"stdout": '__OSFIGS__["figure_cell1_1.png"]\n'}

    def drain_remote():
        nonlocal remote_calls
        remote_calls += 1
        return [{"provider": "gpu-test", "job_id": "job-1"}]

    def emit(event):
        version = harness.store.version_meta(event["artifact"]["version_id"])
        assert Path(version["snapshot_path"]).is_file()
        events.append(event)

    harness.count_environment_captures()
    captured = harness.manager.capture(
        harness.session,
        1,
        "cell-1",
        before,
        emit,
        language="python",
        run_system_cell=run_system_cell,
        drain_remote_provenance=drain_remote,
    )

    assert harness.environment_calls == remote_calls == 1
    assert captured.figures == ["figure_cell1_1.png"]
    assert captured.files_written == ["table.csv"]
    assert [item["filename"] for item in captured.artifacts] == [
        "figure_cell1_1.png",
        "table.csv",
    ]
    assert [event["artifact"]["filename"] for event in events] == [
        "figure_cell1_1.png",
        "table.csv",
    ]
    env_ids = {
        harness.store.version_meta(item["version_id"])["env_snapshot_id"]
        for item in captured.artifacts
    }
    assert len(env_ids) == 1
    snapshot = harness.store.get_env_snapshot(env_ids.pop())
    assert snapshot["remote"] == [{"provider": "gpu-test", "job_id": "job-1"}]


def _require_matplotlib_in_the_kernel() -> None:
    # `find_spec`, not `importorskip`: importing matplotlib into the test
    # process is the cost these tests are about, and not theirs to pay.
    import importlib.util

    if importlib.util.find_spec("matplotlib") is None:
        pytest.skip("matplotlib is not installed")


# A first `import matplotlib.pyplot` stopped part-way: the parent package is
# already in sys.modules, pyplot is not. A finder that raises
# KeyboardInterrupt for pyplot reaches that state without a timing race.
_INTERRUPTED_PYPLOT_IMPORT = (
    "import sys\n"
    "class _StopAtPyplot:\n"
    "    def find_spec(self, name, path=None, target=None):\n"
    "        if name == 'matplotlib.pyplot':\n"
    "            raise KeyboardInterrupt\n"
    "        return None\n"
    "_stop = _StopAtPyplot()\n"
    "sys.meta_path.insert(0, _stop)\n"
    "try:\n"
    "    import matplotlib.pyplot\n"
    "finally:\n"
    "    sys.meta_path.remove(_stop)\n"
)

_PYPLOT_STATE_PROBE = (
    "import sys\n"
    "print(sorted(name for name in ('matplotlib', 'matplotlib.font_manager',"
    " 'matplotlib.pyplot') if name in sys.modules))"
)


@pytest.mark.parametrize(
    "cell",
    ["import matplotlib\n", _INTERRUPTED_PYPLOT_IMPORT],
    ids=["imported-matplotlib-only", "interrupted-pyplot-import"],
)
def test_figure_capture_never_imports_pyplot_for_a_cell_that_did_not(tmp_path, cell):
    """The post-Cell figure probe imported pyplot whenever `matplotlib` was
    loaded. Importing pyplot builds matplotlib's font list, and an enforced
    sandbox gives each kernel an empty private MPLCONFIGDIR, so a Cell that
    only imported `matplotlib` -- or a first pyplot import the user stopped --
    was followed by a font scan (8-48 seconds on macOS) that the Stop and the
    daemon shutdown then waited out. A process that has not imported pyplot
    has no pyplot figures, so the probe has nothing to find there."""

    _require_matplotlib_in_the_kernel()
    harness = ArtifactHarness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        before = harness.manager.snapshot(harness.workspace)
        kernel.execute(cell, cell_id="cell-mpl")
        precondition = kernel.execute(_PYPLOT_STATE_PROBE)
        captured = harness.manager.capture(
            harness.session,
            1,
            "cell-mpl",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
        )
        probe = kernel.execute(_PYPLOT_STATE_PROBE)

    assert precondition["stdout"].strip() == "['matplotlib']"
    assert captured.figures == []
    assert probe["error"] is None
    assert probe["stdout"].strip() == "['matplotlib']"


def test_figure_capture_still_saves_and_closes_a_pyplot_figure(tmp_path):
    _require_matplotlib_in_the_kernel()
    harness = ArtifactHarness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        before = harness.manager.snapshot(harness.workspace)
        plotted = kernel.execute(
            "import matplotlib\n"
            "matplotlib.use('Agg')\n"
            "import matplotlib.pyplot as plt\n"
            "plt.figure()\n"
            "plt.plot([1, 2])\n",
            cell_id="cell-plot",
        )
        captured = harness.manager.capture(
            harness.session,
            3,
            "cell-plot",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
        )
        open_figures = kernel.execute(
            "import matplotlib.pyplot as plt\nprint(plt.get_fignums())"
        )

    assert plotted["error"] is None
    # H-16: an untitled figure is named by a hash of its PNG, no Cell number.
    [name] = captured.figures
    assert re.fullmatch(r"auto_figures/figure_[0-9a-f]{10}\.png", name)
    assert (harness.workspace / name).is_file()
    assert [item["filename"] for item in captured.artifacts] == [name]
    assert open_figures["stdout"].strip() == "[]"


def test_an_auto_captured_figure_is_named_after_its_title(tmp_path):
    """SCI-28: auto-captured figures were all `figure_cellN_k.png`, so a report
    that cited "the hydropathy profile" could not be matched to its file. The
    suptitle, else the first axes title, is appended; an untitled figure keeps
    the plain name. H-16: the title alone names it, without the Cell number."""
    _require_matplotlib_in_the_kernel()
    harness = ArtifactHarness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        before = harness.manager.snapshot(harness.workspace)
        plotted = kernel.execute(
            "import matplotlib\nmatplotlib.use('Agg')\n"
            "import matplotlib.pyplot as plt\n"
            "fig, ax = plt.subplots()\nax.plot([1, 2])\n"
            "ax.set_title('Kyte-Doolittle hydropathy (window 9)')\n"
            "fig2, (a, b) = plt.subplots(1, 2)\na.plot([1])\n"
            "a.set_title('left')\nfig2.suptitle('OD600 vs dose / by strain')\n"
            "fig3, c = plt.subplots()\nc.plot([3])\n"
            "fig4, d = plt.subplots()\nd.plot([4])\nd.set_title('生长曲线')\n",
            cell_id="cell-titled",
        )
        captured = harness.manager.capture(
            harness.session,
            3,
            "cell-titled",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
        )

    assert plotted["error"] is None
    # H-16: the title alone names the file; an untitled one, its PNG's hash.
    assert captured.figures[:2] == [
        "auto_figures/Kyte_Doolittle_hydropathy_window_9.png",
        "auto_figures/OD600_vs_dose_by_strain.png",
    ]
    assert re.fullmatch(r"auto_figures/figure_[0-9a-f]{10}\.png", captured.figures[2])
    assert captured.figures[3:] == ["auto_figures/生长曲线.png"]
    for name in captured.figures:
        assert (harness.workspace / name).is_file()


def test_figure_capture_skips_saved_figures_and_failed_cells(tmp_path):
    """ART-7: a figure the Cell saved itself was saved again as
    figure_cellN_k.png, and a Cell that failed mid-plot left its half-drawn
    figure as a deliverable. Saved-and-unchanged figures and failed Cells'
    figures are now closed without a second file; a figure with unsaved
    drawing is still captured. Run against the real kernel and matplotlib
    because `stale` and savefig are matplotlib's behaviour, not ours."""
    _require_matplotlib_in_the_kernel()
    harness = ArtifactHarness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    def run(kernel, index, code, *, failed=False):
        before = harness.manager.snapshot(harness.workspace)
        result = kernel.execute(code, cell_id=f"cell-{index}")
        captured = harness.manager.capture(
            harness.session,
            index,
            f"cell-{index}",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
            cell_failed=failed,
        )
        return result, captured

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        # First plotting Cell: the savefig wrapper does not exist yet, so a
        # rendered and unchanged figure counts as saved.
        result, first = run(
            kernel,
            1,
            "import matplotlib\nmatplotlib.use('Agg')\n"
            "import matplotlib.pyplot as plt\n"
            "plt.plot([1, 2])\nplt.savefig('fig1.png')\n",
        )
        assert result["error"] is None
        assert first.figures == []
        assert sorted(a["filename"] for a in first.artifacts) == ["fig1.png"]

        # Later Cells: the wrapper marks what was saved to a file.
        _result, saved = run(kernel, 2, "plt.plot([3, 4])\nplt.savefig('fig2.png')\n")
        assert saved.figures == []
        assert [a["filename"] for a in saved.artifacts] == ["fig2.png"]

        # Changed after the save: the drawing on screen is not on disk.
        _result, changed = run(
            kernel,
            3,
            "plt.plot([5, 6])\nplt.savefig('fig3.png')\nplt.title('later')\n",
        )
        # Named after its title (SCI-28).
        assert changed.figures == ["auto_figures/later.png"]

        # Saved only into a buffer (an inline display): still captured.
        _result, buffered = run(
            kernel,
            4,
            "import io\nplt.plot([7, 8])\nplt.savefig(io.BytesIO(), format='png')\n",
        )
        assert len(buffered.figures) == 1
        assert re.fullmatch(
            r"auto_figures/figure_[0-9a-f]{10}\.png", buffered.figures[0]
        )

        # A failed Cell's half-drawn figure is closed, not delivered.
        failed, broken = run(
            kernel, 5, "plt.plot([9, 10])\nraise TypeError('half way')\n", failed=True
        )
        assert failed["error"]
        assert broken.figures == []
        assert broken.artifacts == []
        open_figures = kernel.execute("print(plt.get_fignums())")
    assert open_figures["stdout"].strip() == "[]"


def test_a_figure_saved_with_fig_savefig_is_not_captured_again(tmp_path):
    """ART-1: every figure was stored twice. The agent writes
    `fig.savefig(...)`, after which matplotlib 3.11 leaves `fig.stale` True
    (only `plt.savefig` redraws), so the "saved and unchanged" test built on
    `stale` never held and each figure got a figure_cellN_k.png twin -- the
    blank figure a bare `plt.gcf()` makes included. Real kernel, real
    matplotlib: the answer is matplotlib's behaviour, not ours."""
    _require_matplotlib_in_the_kernel()
    harness = ArtifactHarness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)

    def run(kernel, index, code):
        before = harness.manager.snapshot(harness.workspace)
        result = kernel.execute(code, cell_id=f"cell-{index}")
        assert result["error"] is None, result["error"]
        return harness.manager.capture(
            harness.session,
            index,
            f"cell-{index}",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
        )

    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        # Import, plot and save in the kernel's first plotting Cell, the way
        # the agent does: PNG at print resolution plus an SVG.
        first = run(
            kernel,
            1,
            "import matplotlib\nmatplotlib.use('Agg')\n"
            "import matplotlib.pyplot as plt\n"
            "fig, axes = plt.subplots(1, 2, layout='constrained')\n"
            "axes[0].plot([1, 2])\naxes[0].set_title('growth')\n"
            "fig.savefig('Fig1.png', dpi=300, bbox_inches='tight')\n"
            "fig.savefig('Fig1.svg')\n",
        )
        assert first.figures == []
        assert sorted(a["filename"] for a in first.artifacts) == [
            "Fig1.png",
            "Fig1.svg",
        ]

        # Inspecting a saved figure (a draw, text extents, an inline copy
        # into a buffer) does not change what it shows.
        checked = run(
            kernel,
            2,
            "import io\nfig, ax = plt.subplots()\nax.plot([3, 4])\n"
            "fig.savefig('Fig2.png')\n"
            "fig.canvas.draw()\nr = fig.canvas.get_renderer()\n"
            "boxes = [t.get_window_extent(r) for t in fig.findobj(matplotlib.text.Text)]\n"
            "fig.savefig(io.BytesIO(), format='png')\n",
        )
        assert checked.figures == []

        # Saved, then changed: what the figure shows is not in the file.
        changed = run(
            kernel,
            3,
            "fig, ax = plt.subplots()\nax.plot([5, 6])\n"
            "fig.savefig('Fig3.png')\nax.set_title('later')\n",
        )
        assert changed.figures == ["auto_figures/later.png"]

        # Never saved to a file: captured.
        unsaved = run(kernel, 4, "fig, ax = plt.subplots()\nax.plot([7, 8])\n")
        assert len(unsaved.figures) == 1
        assert re.fullmatch(
            r"auto_figures/figure_[0-9a-f]{10}\.png", unsaved.figures[0]
        )

        # `plt.gcf()` with no open figure makes an empty one: nothing to keep.
        blank = run(kernel, 5, "fig = plt.gcf()\nfig.canvas.draw()\n")
        assert blank.figures == []
        assert blank.artifacts == []
        open_figures = kernel.execute("print(plt.get_fignums())")
    assert open_figures["stdout"].strip() == "[]"


def test_r_capture_never_runs_python_figure_probe(tmp_path):
    harness = ArtifactHarness(tmp_path)
    before = harness.manager.snapshot(harness.workspace)
    (harness.workspace / "Rplots.pdf").write_bytes(b"PDF")

    def forbidden_probe(code):
        raise AssertionError("R capture must not execute a Python system cell")

    captured = harness.manager.capture(
        harness.session,
        1,
        "cell-r",
        before,
        lambda event: None,
        language="r",
        run_system_cell=forbidden_probe,
    )

    assert captured.figures == []
    assert captured.files_written == ["Rplots.pdf"]
    assert [item["filename"] for item in captured.artifacts] == ["Rplots.pdf"]


def test_no_changes_skip_environment_and_remote_provenance(tmp_path):
    harness = ArtifactHarness(tmp_path)
    # Without this the counter is never wrapped, so `environment_calls` stays 0
    # whatever the code does — the assertion below asserted nothing at all.
    # Found by mutating the gate away and watching the test stay green.
    harness.count_environment_captures()
    before = harness.manager.snapshot(harness.workspace)
    remote_calls = 0

    def drain_remote():
        nonlocal remote_calls
        remote_calls += 1
        return [{"job_id": "must-not-outlive-this-cell"}]

    captured = harness.manager.capture(
        harness.session,
        1,
        "cell-empty",
        before,
        lambda event: None,
        language="r",
        drain_remote_provenance=drain_remote,
    )

    assert captured.artifacts == []
    # The environment freeze is still skipped: it lists packages, and there is
    # no artifact here for it to describe.
    assert harness.environment_calls == 0
    # The drain is NOT skipped, and this is the assertion that changed. The
    # fixture above still calls its entry "should-remain-buffered", which is
    # what the old contract wanted — and what made a remote job in a cell that
    # wrote nothing reappear as the provenance of the next cell's artifact.
    # A buffer that survives its own cell is how provenance becomes wrong
    # rather than absent.
    assert remote_calls == 1


def test_snapshot_ignores_hidden_junk_and_nested_git_repositories(tmp_path):
    harness = ArtifactHarness(tmp_path)
    (harness.workspace / "deliverable.txt").write_text("keep")
    (harness.workspace / ".hidden.txt").write_text("ignore")
    junk = harness.workspace / "node_modules"
    junk.mkdir()
    (junk / "dependency.js").write_text("ignore")
    nested = harness.workspace / "cloned-tool"
    (nested / ".git").mkdir(parents=True)
    (nested / "weights.bin").write_bytes(b"ignore")

    snapshot = harness.manager.snapshot(harness.workspace)

    assert set(snapshot) == {str(harness.workspace / "deliverable.txt")}


def test_promote_cell_freezes_code_and_output_as_markdown_artifact(tmp_path):
    harness = ArtifactHarness(tmp_path)
    events: list[dict] = []
    cell = {
        "producing_cell_id": "cell-abc",
        "cell_index": 2,
        "language": "python",
        "source": "print('hi')\ndf.to_csv('out.csv')",
        "stdout": "hi",
        "figures": ["figure_cell2_1.png"],
        "files_written": ["out.csv"],
    }

    meta = harness.manager.promote_cell(harness.session, cell, events.append)

    assert meta is not None
    assert meta["filename"].endswith(".md")
    promoted = list((harness.workspace / "promoted").glob("*.md"))
    assert len(promoted) == 1
    text = promoted[0].read_text("utf-8")
    assert "```python" in text
    assert "print('hi')" in text
    assert "## Output" in text and "hi" in text
    assert "figure_cell2_1.png" in text  # figure reference preserved
    assert "`out.csv`" in text  # produced-file pointer preserved
    # A real artifact_created event fires so the Files panel refreshes.
    assert any(event.get("type") == "artifact_created" for event in events)


def test_promote_cell_reuses_one_artifact_and_versions_on_change(tmp_path):
    harness = ArtifactHarness(tmp_path)
    cell = {"producing_cell_id": "cell-x", "cell_index": 1, "source": "x = 1"}

    first = harness.manager.promote_cell(harness.session, cell, lambda event: None)
    same = harness.manager.promote_cell(harness.session, cell, lambda event: None)

    # Re-promoting the identical cell rewrites the same stable path: one
    # artifact, one file, no duplicate (identical bytes dedupe to one version).
    assert same["artifact_id"] == first["artifact_id"]
    assert same["version_id"] == first["version_id"]
    assert len(list((harness.workspace / "promoted").glob("*.md"))) == 1

    # An edited cell (same id) writes a fresh version of that same artifact.
    cell["source"] = "x = 2"
    changed = harness.manager.promote_cell(harness.session, cell, lambda event: None)
    assert changed["artifact_id"] == first["artifact_id"]
    assert changed["version_id"] != first["version_id"]
    assert len(list((harness.workspace / "promoted").glob("*.md"))) == 1


def test_register_file_hands_the_capture_kind_to_the_binder_only_when_classified(
    tmp_path,
):
    """P0-3: the repository's classification reaches CaptureResult.artifacts.

    The reuse-enabled (trusted) path classifies every capture; the default path
    never reuses another Cell's head and keeps the repository's historical
    return shape, so no kind is invented there.
    """

    trusted = ArtifactHarness(tmp_path / "trusted", trusted_delivery=True)
    path = trusted.workspace / "a.csv"
    path.write_text("v\n1\n", encoding="utf-8")
    first = trusted.manager.register_file(
        trusted.session, path, "cell-1", lambda e: None
    )
    reused = trusted.manager.register_file(
        trusted.session, path, "cell-2", lambda e: None
    )
    merged = trusted.manager.register_file(
        trusted.session, path, "cell-1", lambda e: None
    )
    assert (first["capture_kind"], first["version_created"]) == (
        "version_created",
        True,
    )
    assert reused["version_id"] == first["version_id"]
    assert (reused["capture_kind"], reused["version_created"]) == (
        CAPTURE_KIND_HEAD_CHECKSUM_REUSED,
        False,
    )
    assert merged["capture_kind"] == "same_cell_merge"
    assert merged["version_created"] is False

    default = ArtifactHarness(tmp_path / "default", trusted_delivery=False)
    path = default.workspace / "a.csv"
    path.write_text("v\n1\n", encoding="utf-8")
    plain = default.manager.register_file(
        default.session, path, "cell-1", lambda e: None
    )
    assert "capture_kind" not in plain
    assert "version_created" not in plain


def test_promote_response_never_carries_the_internal_capture_keys(tmp_path):
    """P0-3 D5: the promote route's frozen shape is unchanged in trusted mode."""

    harness = ArtifactHarness(tmp_path, trusted_delivery=True)
    cell = {"producing_cell_id": "cell-x", "cell_index": 1, "source": "x = 1"}

    first = harness.manager.promote_cell(harness.session, cell, lambda event: None)
    again = harness.manager.promote_cell(harness.session, cell, lambda event: None)

    for meta in (first, again):
        assert meta is not None
        assert "capture_kind" not in meta
        assert "version_created" not in meta
    assert again["version_id"] == first["version_id"]


def test_promote_cell_fences_longer_than_backtick_runs_in_output(tmp_path):
    harness = ArtifactHarness(tmp_path)
    # A cell whose output contains a Markdown fence must not break out of the
    # code block — the surrounding fence has to be longer than any run inside.
    cell = {
        "producing_cell_id": "cell-md",
        "cell_index": 3,
        "source": "print('markdown')",
        "stdout": "```\nnested fence\n```",
    }

    meta = harness.manager.promote_cell(harness.session, cell, lambda event: None)

    assert meta is not None
    text = list((harness.workspace / "promoted").glob("*.md"))[0].read_text("utf-8")
    assert "````" in text  # output fence grew to 4 backticks around the 3-run body


def test_promote_cell_survives_symlinked_workspace_prefix(tmp_path):
    harness = ArtifactHarness(tmp_path)
    # A workspace reached through a symlinked parent (mirrors /tmp -> /private/tmp
    # on macOS, or a relative OPENAI4S_DATA_DIR): _write_confined_text returns a
    # resolved path while register_file relativizes against the unresolved
    # workspace. If the two diverge, promotion must still succeed rather than
    # raising an uncaught ValueError.
    real = tmp_path / "real-root"
    real.mkdir()
    link = tmp_path / "linked-root"
    link.symlink_to(real, target_is_directory=True)
    workspace = link / "ws"
    workspace.mkdir()
    session = SimpleNamespace(
        root_frame_id=harness.frame_id,
        project_id="default",
        workspace=workspace,
    )

    meta = harness.manager.promote_cell(
        session,
        {"producing_cell_id": "cell-sym", "cell_index": 7, "source": "x = 1"},
        lambda event: None,
    )

    assert meta is not None
    assert meta["filename"].endswith(".md")
    assert list((workspace / "promoted").glob("*.md"))


def test_promote_cell_rejects_symlinked_output_directory(tmp_path):
    harness = ArtifactHarness(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (harness.workspace / "promoted").symlink_to(outside, target_is_directory=True)

    result = harness.manager.promote_cell(
        harness.session,
        {"producing_cell_id": "cell-link", "cell_index": 4, "source": "x = 1"},
        lambda event: None,
    )

    assert result is None
    assert list(outside.iterdir()) == []


def test_promote_cell_rejects_symlinked_output_file(tmp_path):
    harness = ArtifactHarness(tmp_path)
    cell = {"producing_cell_id": "cell-link", "cell_index": 4, "source": "x = 1"}
    first = harness.manager.promote_cell(harness.session, cell, lambda event: None)
    assert first is not None
    target = next((harness.workspace / "promoted").glob("*.md"))
    outside = tmp_path / "outside.md"
    outside.write_text("keep", encoding="utf-8")
    target.unlink()
    target.symlink_to(outside)

    result = harness.manager.promote_cell(harness.session, cell, lambda event: None)

    assert result is None
    assert outside.read_text(encoding="utf-8") == "keep"


def _recorded_figure_cell(harness, cell_id, figures, *, cell_index=5):
    """A Notebook cell as the execution log projects it: its figures and the
    exact versions the session recorded for them (NV-02)."""
    bindings = output_artifact_bindings(
        harness.store,
        harness.frame_id,
        cell_ids={cell_id},
        producer_frame_id=harness.frame_id,
        newest_only=True,
    )
    return {
        "producing_cell_id": cell_id,
        "cell_index": cell_index,
        "source": "plot()",
        "stdout": "plotted",
        "figures": list(figures),
        "output_artifacts": bindings.get(cell_id, []),
    }


def _record_figure(harness, name, data, cell_id):
    path = harness.workspace / name
    path.write_bytes(data)
    return harness.manager.register_file(harness.session, path, cell_id, lambda e: None)


def _promoted_text(harness, cell):
    meta = harness.manager.promote_cell(harness.session, cell, lambda e: None)
    assert meta is not None
    return (harness.workspace / meta["filename"]).read_text("utf-8")


def _embedded_images(text):
    return [
        base64.b64decode(encoded)
        for encoded in re.findall(
            r"\]\(data:image/png;base64,([A-Za-z0-9+/=]+)\)", text
        )
    ]


_PNG = b"\x89PNG\r\n\x1a\n"


def test_promote_cell_embeds_recorded_figure_versions_as_safe_data_urls(tmp_path):
    harness = ArtifactHarness(tmp_path)
    _record_figure(harness, "figure_cell5_1.png", _PNG + b"figure-bytes", "cell-figure")
    cell = _recorded_figure_cell(harness, "cell-figure", ["figure_cell5_1.png"])

    text = _promoted_text(harness, cell)

    assert "![figure_cell5_1.png](data:image/png;base64," in text
    assert "](figure_cell5_1.png)" not in text
    assert _embedded_images(text) == [_PNG + b"figure-bytes"]


@pytest.mark.parametrize("trusted_delivery", [False, True])
def test_promote_cell_embeds_the_version_its_cell_made_not_the_workspace_file(
    tmp_path, trusted_delivery
):
    """NV-02: a later Cell overwrote the figure; promoting the earlier Cell
    used to read that newer file from the workspace and freeze it beside the
    earlier Cell's code and output. Both capture paths keep a readable
    snapshot: the copied one and the trusted frozen one."""
    harness = ArtifactHarness(tmp_path, trusted_delivery=trusted_delivery)
    v1 = _record_figure(harness, "fig.png", _PNG + b"version one", "cell-1")
    v2 = _record_figure(harness, "fig.png", _PNG + b"version two", "cell-2")
    assert v1["artifact_id"] == v2["artifact_id"]
    assert v1["version_id"] != v2["version_id"]
    assert (harness.workspace / "fig.png").read_bytes() == _PNG + b"version two"

    first = _embedded_images(
        _promoted_text(harness, _recorded_figure_cell(harness, "cell-1", ["fig.png"]))
    )
    assert [hashlib.sha256(data).hexdigest() for data in first] == [v1["checksum"]]
    second = _embedded_images(
        _promoted_text(
            harness,
            _recorded_figure_cell(harness, "cell-2", ["fig.png"], cell_index=6),
        )
    )
    assert [hashlib.sha256(data).hexdigest() for data in second] == [v2["checksum"]]


def _assert_pointer_only(text, figure, reason):
    assert _embedded_images(text) == []
    assert f"- Figure artifact: `{figure}` (not embedded: {reason})" in text
    # The rest of the document is still written.
    assert "plot()" in text and "## Output" in text and "plotted" in text


def test_promote_cell_without_a_recorded_version_keeps_a_pointer(tmp_path):
    harness = ArtifactHarness(tmp_path)
    # The workspace has a file of that name, but no version is bound to the
    # Cell: it is not evidence of what the Cell drew.
    (harness.workspace / "fig.png").write_bytes(_PNG + b"live bytes")
    cell = _recorded_figure_cell(harness, "cell-1", ["fig.png"])
    assert cell["output_artifacts"] == []

    _assert_pointer_only(
        _promoted_text(harness, cell),
        "fig.png",
        "no version of it is recorded for this Cell",
    )


def test_promote_cell_refuses_a_binding_outside_the_session_or_its_artifact(
    tmp_path,
):
    harness = ArtifactHarness(tmp_path)
    own = _record_figure(harness, "fig.png", _PNG + b"own", "cell-1")
    other_name = _record_figure(harness, "other.png", _PNG + b"other", "cell-1")
    # A second session's figure: its version exists, but not for this session.
    foreign_frame = harness.store.new_frame(
        kind="turn", project_id="default", status="ready"
    )
    foreign_workspace = harness.cfg.data_dir / "agent-workspaces" / foreign_frame
    foreign_workspace.mkdir(parents=True)
    (foreign_workspace / "fig.png").write_bytes(_PNG + b"foreign")
    foreign = harness.manager.register_file(
        SimpleNamespace(
            root_frame_id=foreign_frame,
            project_id="default",
            workspace=foreign_workspace,
        ),
        foreign_workspace / "fig.png",
        "cell-foreign",
        lambda e: None,
    )
    reason = "its recorded version is not available here"
    for row in (
        # Another session's Artifact and version.
        {"artifact_id": foreign["artifact_id"], "version_id": foreign["version_id"]},
        # This session's version, claimed for a different Artifact.
        {"artifact_id": other_name["artifact_id"], "version_id": own["version_id"]},
        # A version that does not exist.
        {"artifact_id": own["artifact_id"], "version_id": "v-missing"},
    ):
        cell = _recorded_figure_cell(harness, "cell-1", ["fig.png"])
        cell["output_artifacts"] = [{"filename": "fig.png", **row}]
        _assert_pointer_only(_promoted_text(harness, cell), "fig.png", reason)


def test_promote_cell_refuses_two_versions_for_one_figure(tmp_path):
    harness = ArtifactHarness(tmp_path)
    first = _record_figure(harness, "fig.png", _PNG + b"one", "cell-1")
    second = _record_figure(harness, "fig.png", _PNG + b"two", "cell-1")
    cell = _recorded_figure_cell(harness, "cell-1", ["fig.png"])
    cell["output_artifacts"] = [
        {
            "filename": "fig.png",
            "artifact_id": row["artifact_id"],
            "version_id": row["version_id"],
        }
        for row in (first, second)
    ]

    _assert_pointer_only(
        _promoted_text(harness, cell),
        "fig.png",
        "more than one version of it is recorded for this Cell",
    )


def test_promote_cell_refuses_a_missing_or_tampered_snapshot(tmp_path):
    harness = ArtifactHarness(tmp_path)
    recorded = _record_figure(harness, "fig.png", _PNG + b"recorded", "cell-1")
    cell = _recorded_figure_cell(harness, "cell-1", ["fig.png"])
    snapshot = Path(harness.store.version_meta(recorded["version_id"])["snapshot_path"])
    reason = "its recorded snapshot is missing or failed verification"

    # Same length, different bytes: only the checksum can tell.
    snapshot.write_bytes(_PNG + b"tampered")
    _assert_pointer_only(_promoted_text(harness, cell), "fig.png", reason)

    snapshot.unlink()
    _assert_pointer_only(_promoted_text(harness, cell), "fig.png", reason)


def test_promote_cell_caps_one_figure_and_the_whole_document(tmp_path):
    """8 MiB per image and 8 MiB of raw image bytes per Markdown document."""
    harness = ArtifactHarness(tmp_path)
    mib = 1024 * 1024
    big = _PNG + b"\0" * (8 * mib + 1 - len(_PNG))
    half = _PNG + b"\1" * (5 * mib - len(_PNG))
    small = _PNG + b"small"
    _record_figure(harness, "big.png", big, "cell-1")
    _record_figure(harness, "a.png", half, "cell-1")
    _record_figure(harness, "b.png", half[:-1] + b"\2", "cell-1")
    _record_figure(harness, "c.png", small, "cell-1")
    cell = _recorded_figure_cell(
        harness, "cell-1", ["big.png", "a.png", "b.png", "c.png"]
    )

    text = _promoted_text(harness, cell)

    # Over the per-image cap: pointer. a.png fits; b.png would take the
    # document past its budget: pointer; c.png still fits in what is left.
    assert _embedded_images(text) == [half, small]
    assert (
        "- Figure artifact: `big.png` (not embedded: it is larger than the "
        "8 MiB limit for one image)" in text
    )
    assert (
        "- Figure artifact: `b.png` (not embedded: it would exceed this "
        "document's 8 MiB image budget)" in text
    )
    assert "plot()" in text and "plotted" in text


def test_imported_session_snapshots_are_inside_trusted_storage(tmp_path):
    """The daemon refused to read a directory it writes itself.

    Session import writes each version's immutable bytes to
    ``<data_dir>/session-imports/<root>/artifacts/`` and points the version row
    at them. Both `ArtifactRestoreService` construction sites listed only
    ``artifacts/`` and ``artifact-versions/`` -- the same two directories, in
    opposite orders -- so `verified_snapshot_bytes` answered every imported
    artifact with "artifact snapshot is outside trusted storage".

    The boundary is containment, not integrity: the bytes are still checked
    against the version row's recorded sha256 and size on every read. Widening
    it to a directory the daemon owns does not weaken what a restore proves.

    Pinned as one shared derivation rather than two lists, because two lists
    maintained by hand is how the third directory came to be written to and not
    readable.
    """
    import hashlib as _hashlib

    from openai4s.artifact_restore import ArtifactRestoreService, trusted_snapshot_roots

    data_dir = tmp_path / "data"
    snapshot = (
        data_dir / "session-imports" / "f-imported" / "artifacts" / "000000-abc.bin"
    )
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    payload = b"imported bytes\n"
    snapshot.write_bytes(payload)
    version = {
        "version_id": "v-1",
        "snapshot_path": str(snapshot),
        "checksum": _hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }

    service = ArtifactRestoreService(
        store=None,
        primary_snapshot_dir=data_dir / "artifact-versions",
        trusted_snapshot_dirs=trusted_snapshot_roots(data_dir),
        resolve_live_path=lambda artifact, current: tmp_path / "live",
    )
    path, data = service.verified_snapshot_bytes(version)
    assert data == payload
    assert path == snapshot.resolve()

    # The integrity check is untouched by the wider boundary.
    tampered = dict(version, checksum="0" * 64)
    with pytest.raises(RuntimeError, match="checksum verification failed"):
        service.verified_snapshot_bytes(tampered)

    # And the boundary still is one: an arbitrary path stays refused.
    outside = tmp_path / "elsewhere.bin"
    outside.write_bytes(payload)
    with pytest.raises(PermissionError, match="outside trusted storage"):
        service.verified_snapshot_bytes(dict(version, snapshot_path=str(outside)))


def test_verified_snapshot_bytes_reads_at_most_its_cap(tmp_path, monkeypatch):
    """NV-02: the optional cap refuses a larger snapshot without loading it
    and leaves every other check in force for one that fits."""
    import openai4s.artifact_restore as restore_module
    from openai4s.artifact_restore import (
        ArtifactRestoreService,
        ArtifactSnapshotTooLarge,
        trusted_snapshot_roots,
    )

    data_dir = tmp_path / "data"
    snapshot = data_dir / "artifact-versions" / "v-1__fig.png"
    snapshot.parent.mkdir(parents=True)
    payload = b"x" * 4096
    snapshot.write_bytes(payload)
    version = {
        "version_id": "v-1",
        "snapshot_path": str(snapshot),
        "checksum": hashlib.sha256(payload).hexdigest(),
        "size_bytes": len(payload),
    }
    service = ArtifactRestoreService(
        store=None,
        primary_snapshot_dir=data_dir / "artifact-versions",
        trusted_snapshot_dirs=trusted_snapshot_roots(data_dir),
        resolve_live_path=lambda artifact, current: tmp_path / "live",
    )
    read = []
    real_read = os.read

    def counting_read(fd, size):
        chunk = real_read(fd, size)
        read.append(len(chunk))
        return chunk

    monkeypatch.setattr(restore_module.os, "read", counting_read)

    with pytest.raises(ArtifactSnapshotTooLarge):
        service.verified_snapshot_bytes(version, max_bytes=len(payload) - 1)
    assert read == []  # refused on the descriptor's size, before any read

    # The descriptor's size passes, but the file grows before it is read: at
    # most cap + 1 bytes come in, and the extra one refuses it.
    read.clear()
    real_fstat = os.fstat
    monkeypatch.setattr(
        restore_module.os,
        "fstat",
        lambda fd: SimpleNamespace(
            **{
                name: getattr(real_fstat(fd), name)
                for name in ("st_mode", "st_nlink", "st_dev", "st_ino")
            },
            st_size=16,
            st_mtime_ns=0,
            st_ctime_ns=0,
        ),
    )
    with pytest.raises(ArtifactSnapshotTooLarge):
        service.verified_snapshot_bytes(version, max_bytes=16)
    assert sum(read) == 17
    monkeypatch.setattr(restore_module.os, "fstat", real_fstat)

    path, data = service.verified_snapshot_bytes(version, max_bytes=len(payload))
    assert data == payload and path == snapshot.resolve()
    with pytest.raises(RuntimeError, match="checksum verification failed"):
        service.verified_snapshot_bytes(
            dict(version, checksum="0" * 64), max_bytes=len(payload)
        )
    outside = tmp_path / "elsewhere.bin"
    outside.write_bytes(payload)
    with pytest.raises(PermissionError, match="outside trusted storage"):
        service.verified_snapshot_bytes(
            dict(version, snapshot_path=str(outside)), max_bytes=len(payload)
        )


#: An ordinary deep results tree: every segment short and legal, 243 in all.
_DEEP_RELATIVE = "/".join(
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


def test_snapshot_file_names_stay_one_directory_entry():
    """Short names are unchanged; long ones keep the id, a digest and the tail.

    ``{prefix}__{the whole relative path, "/" as "_"}`` ran past NAME_MAX for
    a deep path, and the snapshot copy failed. Every name that fit the budget
    is byte-for-byte what it always was.
    """
    from openai4s.artifact_restore import SNAPSHOT_NAME_MAX_BYTES, snapshot_file_name

    def legacy(prefix, filename):
        return f"{prefix}__{re.sub(r'[^A-Za-z0-9._-]+', '_', filename or 'artifact')}"

    prefix = "v-0123456789ab"
    fits = "a" * (SNAPSHOT_NAME_MAX_BYTES - len(prefix) - 2)
    for filename in (
        "result.csv",
        "out/raw signal [v1].bin",
        "图表/结果.png",
        "",
        None,
        fits,
    ):
        assert snapshot_file_name(prefix, filename) == legacy(prefix, filename)
    assert len(legacy(prefix, fits).encode("utf-8")) == SNAPSHOT_NAME_MAX_BYTES

    for filename in (fits + "b", _DEEP_RELATIVE, "数据-" * 120 + "最终.csv"):
        name = snapshot_file_name(prefix, filename)
        assert len(name.encode("utf-8")) <= SNAPSHOT_NAME_MAX_BYTES
        assert name.startswith(f"{prefix}__")
        assert re.fullmatch(r"[A-Za-z0-9._-]+", name), name
    deep = snapshot_file_name(prefix, _DEEP_RELATIVE)
    assert deep.endswith("_volcano_plot_cd4_naive_t_cells_day_14.csv")
    # Two long paths that end alike are still two names.
    other = snapshot_file_name(prefix, "other/" + _DEEP_RELATIVE)
    assert other != deep and other[-60:] == deep[-60:]
    assert snapshot_file_name(prefix, _DEEP_RELATIVE) == deep  # deterministic


@pytest.mark.parametrize("trusted", [False, True])
def test_a_deep_relative_path_is_captured_with_a_snapshot(tmp_path, trusted):
    """Default capture copies after recording, trusted capture freezes first.

    Both named the copy after the whole relative path, so a 243-character
    one never got a snapshot: by default the failed copy was swallowed and
    the version kept ``snapshot_path`` NULL; trusted capture refused the
    file outright.
    """
    from openai4s.artifact_restore import SNAPSHOT_NAME_MAX_BYTES

    harness = ArtifactHarness(tmp_path, trusted_delivery=trusted)
    path = harness.workspace / _DEEP_RELATIVE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"gene,lfc\nA,1\n")

    record = harness.manager.register_file(
        harness.session, path, "cell-1", lambda _event: None
    )

    snapshot = Path(harness.store.version_meta(record["version_id"])["snapshot_path"])
    assert snapshot.parent == harness.manager.versions_dir()
    assert len(snapshot.name.encode("utf-8")) <= SNAPSHOT_NAME_MAX_BYTES
    assert snapshot.name.endswith("_volcano_plot_cd4_naive_t_cells_day_14.csv")
    assert snapshot.read_bytes() == b"gene,lfc\nA,1\n"


def test_protect_latest_backfills_a_deep_path_and_a_failed_copy_is_reported(
    tmp_path, monkeypatch
):
    """The backfill names its copy the same way, and a failure is not silent.

    A version left without a snapshot (an older row, a copy that failed) is
    backfilled from its live file before a later Cell can overwrite it. That
    copy used the same over-long name and failed the same way, every time,
    behind a bare ``pass``; a failure now leaves a diagnostic for the
    operator.
    """
    from openai4s.server import artifacts as artifacts_module

    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / _DEEP_RELATIVE
    path.parent.mkdir(parents=True)
    path.write_bytes(b"gene,lfc\nA,1\n")
    record = harness.manager.register_file(
        harness.session, path, "cell-1", lambda _event: None
    )
    Path(harness.store.version_meta(record["version_id"])["snapshot_path"]).unlink()
    harness.store._conn.execute(  # noqa: SLF001 - a version without a snapshot
        "UPDATE artifact_versions SET snapshot_path=NULL WHERE version_id=?",
        (record["version_id"],),
    )
    harness.store._conn.commit()  # noqa: SLF001

    harness.manager.protect_latest(harness.session)

    backfilled = harness.store.version_meta(record["version_id"])["snapshot_path"]
    assert backfilled and Path(backfilled).read_bytes() == b"gene,lfc\nA,1\n"

    reported: list[tuple[type, str]] = []
    monkeypatch.setattr(
        artifacts_module,
        "record_diagnostic",
        lambda error, *, surface: reported.append((type(error), surface)),
    )
    harness.manager.write_version_snapshot(
        "v-missing-source", "gone.csv", src_path=harness.workspace / "gone.csv"
    )
    assert reported == [(FileNotFoundError, "artifacts:version_snapshot")]


@pytest.mark.skipif(os.name != "posix", reason="mkfifo and mode bits are POSIX")
def test_snapshot_survives_the_file_types_a_cell_can_leave_behind(
    tmp_path, monkeypatch
):
    """The workspace walk must not block, and must not lose a file it cannot read.

    ``snapshot`` runs on both sides of every Cell over a directory tree the
    agent controls, so its per-entry probe has to answer for whatever is
    there. Two entries are enough to break a naive ``os.open``:

    * a FIFO — ``os.open(fifo, O_RDONLY)`` blocks until a writer appears, and
      the ``S_ISREG`` rejection runs *after* the open, so it cannot save it.
      One ``os.mkfifo`` in a streaming pipeline wedged the Cell boundary
      forever, and the FIFO persists, so every later Cell re-wedged on it.
    * a regular file the daemon cannot read — ``lstat`` needs only search
      permission on the parent, ``open`` needs read permission on the file.
      Dropping it removes it from *both* snapshots, so it can never register
      as changed and one ``chmod 000`` hides a deliverable from capture.

    Asserted with a hard timeout rather than by calling and hoping: a hang is
    the failure mode, and a test that hangs reports nothing.
    """

    import threading

    # Pin the digest on: whether the snapshot reads bytes is a property of the
    # filesystem, and this test is about which entries survive the walk, not
    # about where the digest applies.
    monkeypatch.setenv(CONTENT_FINGERPRINT_ENV, "1")
    harness = ArtifactHarness(tmp_path)
    readable = harness.workspace / "result.csv"
    readable.write_bytes(b"a,b\n1,2\n")
    unreadable = harness.workspace / "locked.csv"
    unreadable.write_bytes(b"x,y\n3,4\n")
    os.chmod(unreadable, 0o000)
    os.mkfifo(harness.workspace / "stream.fifo")
    (harness.workspace / "subdir").mkdir()

    result: dict[str, object] = {}
    worker = threading.Thread(
        target=lambda: result.update(
            snapshot=harness.manager.snapshot(harness.workspace)
        ),
        daemon=True,
    )
    worker.start()
    worker.join(timeout=20)
    assert not worker.is_alive(), "snapshot() blocked on a non-regular workspace entry"

    snapshot = result["snapshot"]
    assert str(readable) in snapshot
    assert str(unreadable) in snapshot, "an unreadable regular file left provenance"
    assert str(harness.workspace / "stream.fifo") not in snapshot
    assert str(harness.workspace / "subdir") not in snapshot

    # The readable file carries a digest; the unreadable one falls back to the
    # metadata-only identity rather than disappearing.
    assert snapshot[str(readable)][-1] == hashlib.sha256(b"a,b\n1,2\n").hexdigest()
    assert snapshot[str(unreadable)][-1] is None

    os.chmod(unreadable, 0o600)


def test_the_content_digest_is_paid_only_where_the_ctime_can_lag(tmp_path, monkeypatch):
    """The read cost is gated on the filesystem, not charged to every platform.

    The digest exists for one defect: WSL's ext4-on-VHD can report the same
    ctime tick after a same-length rewrite whose mtime was restored. The size
    ceiling is per *file*, so leaving the digest unconditional reads the whole
    workspace on both sides of every Cell — ~190-330x the metadata walk — on
    hosts where the kernel-owned ctime is already authoritative.

    Both directions are asserted, because a gate that never opens is the same
    bug as a gate that never closes.
    """

    harness = ArtifactHarness(tmp_path)
    path = harness.workspace / "result.csv"
    path.write_bytes(b"a,b\n1,2\n")
    digest = hashlib.sha256(b"a,b\n1,2\n").hexdigest()

    monkeypatch.setenv(CONTENT_FINGERPRINT_ENV, "0")
    assert harness.manager.snapshot(harness.workspace)[str(path)][-1] is None

    monkeypatch.setenv(CONTENT_FINGERPRINT_ENV, "1")
    assert harness.manager.snapshot(harness.workspace)[str(path)][-1] == digest

    # With no override the answer comes from the probe, and it must be one
    # answer for the whole process: a `before` and an `after` that disagreed
    # would report every bounded file as changed.
    monkeypatch.delenv(CONTENT_FINGERPRINT_ENV, raising=False)
    first = harness.manager.snapshot(harness.workspace)[str(path)]
    second = harness.manager.snapshot(harness.workspace)[str(path)]
    assert first == second


# Review finding C-8: the live-digest memo trusts a file's ctime only on a
# filesystem whose kernel owns it. These pin the lookup that decides that.


@pytest.fixture
def fresh_mount_tables():
    """Read the per-process mount tables again, before and after the test.

    A synthetic table left in the cache would classify every later test's
    files, the capture snapshot's overlay check included.
    """

    artifacts_mod._mount_table.cache_clear()
    artifacts_mod._darwin_mount_table.cache_clear()
    yield
    artifacts_mod._mount_table.cache_clear()
    artifacts_mod._darwin_mount_table.cache_clear()


def _file_in(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "series.csv"
    path.write_bytes(b"t,y\n0,1\n")
    real = os.path.realpath(path)
    return real, os.stat(real).st_dev


def test_darwin_mount_listing_parses_to_longest_mount_point_first():
    listing = "\n".join(
        [
            "/dev/disk5s2s1 on / (apfs, sealed, local, read-only, journaled)",
            "devfs on /dev (devfs, local, nobrowse)",
            "/dev/disk5s1 on /System/Volumes/Data (apfs, local, journaled, nobrowse)",
            "map auto_home on /System/Volumes/Data/home (autofs, automounted)",
            "/dev/disk4s1 on /Volumes/USB STICK (msdos, local, nodev, nosuid)",
            "/dev/disk6s1 on /Volumes/EXFAT (exfat, local, nodev, nosuid)",
            "/dev/disk7s2 on /Volumes/Old Mac (hfs, local, journaled)",
            "/dev/disk8s1 on /Volumes/Disk (2) (apfs, local, journaled)",
            "//guest@nas/Notes on Disk on /Volumes/Notes on Disk (smbfs, nodev)",
            "",
            "this line is garbage",
            "/dev/disk9s1 on relative/point (apfs, local)",
            "/dev/disk9s2 on /no/options/parenthesis apfs",
            "/dev/disk9s3 on /unclosed (apfs, local",
        ]
    )

    assert artifacts_mod._parse_darwin_mounts(listing) == (
        ("/System/Volumes/Data/home", "autofs"),
        ("/Volumes/Notes on Disk", "smbfs"),
        ("/System/Volumes/Data", "apfs"),
        ("/Volumes/USB STICK", "msdos"),
        ("/Volumes/Disk (2)", "apfs"),
        ("/Volumes/Old Mac", "hfs"),
        ("/Volumes/EXFAT", "exfat"),
        ("/dev", "devfs"),
        ("/", "apfs"),
    )
    assert artifacts_mod._parse_darwin_mounts("") == ()


def test_darwin_mount_table_runs_mount_by_absolute_path_and_never_a_shell(
    monkeypatch, fresh_mount_tables
):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return SimpleNamespace(
            stdout=b"/dev/disk1s1 on / (apfs, local)\n"
            b"/dev/disk4s1 on /Volumes/USB STICK (msdos, local, nodev)\n"
        )

    monkeypatch.setattr(artifacts_mod.subprocess, "run", run)
    monkeypatch.setattr(artifacts_mod.sys, "platform", "darwin")
    expected = (("/Volumes/USB STICK", "msdos"), ("/", "apfs"))

    assert artifacts_mod._darwin_mount_table() == expected
    assert artifacts_mod._darwin_mount_table() == expected
    assert len(calls) == 1, "read once per process"
    argv, kwargs = calls[0]
    assert argv == ["/sbin/mount"]
    assert not kwargs.get("shell")
    assert 0 < kwargs["timeout"] <= 5
    assert kwargs["stdin"] is subprocess.DEVNULL
    # The daemon's environment, with its credentials, stays out of mount(8).
    assert kwargs["env"] == {"PATH": "/usr/bin:/bin"}


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError("/sbin/mount"),
        subprocess.TimeoutExpired(["/sbin/mount"], 5),
        subprocess.CalledProcessError(1, ["/sbin/mount"]),
    ],
    ids=["missing", "slow", "failed"],
)
def test_a_failed_darwin_mount_listing_classifies_nothing(
    failure, tmp_path, monkeypatch, fresh_mount_tables
):
    def run(argv, **kwargs):
        raise failure

    monkeypatch.setattr(artifacts_mod.subprocess, "run", run)
    monkeypatch.setattr(artifacts_mod.sys, "platform", "darwin")
    real, device = _file_in(tmp_path / "workspace")

    assert artifacts_mod._darwin_mount_table() == ()
    assert artifacts_mod.ctime_is_kernel_owned(real, device) is False


def test_darwin_classification_takes_the_mount_on_the_files_own_device(
    tmp_path, monkeypatch
):
    root = Path(os.path.realpath(tmp_path)) / "root"
    table = artifacts_mod._parse_darwin_mounts(
        "\n".join(
            [
                f"/dev/disk1s1 on {root} (apfs, local, journaled)",
                f"/dev/disk4s1 on {root}/Volumes/USB STICK (msdos, local, nodev)",
                f"/dev/disk6s1 on {root}/Volumes/EXFAT (exfat, local, nodev)",
                f"/dev/disk7s2 on {root}/Volumes/Old Mac (hfs, local, journaled)",
            ]
        )
    )
    monkeypatch.setattr(artifacts_mod.sys, "platform", "darwin")
    monkeypatch.setattr(artifacts_mod, "_darwin_mount_table", lambda: table)

    def owned(*parts):
        return artifacts_mod.ctime_is_kernel_owned(*_file_in(root.joinpath(*parts)))

    assert owned("Volumes", "USB STICK", "ws") is False
    assert owned("Volumes", "EXFAT") is False
    assert owned("Volumes", "Old Mac") is True
    assert owned("ws") is True
    # A longer name is not inside the mount: its parent's type applies.
    assert owned("Volumes", "USB STICKY") is True
    real, device = _file_in(root / "ws")
    # A table read before this volume was mounted names the parent mount,
    # whose device is not the file's: unknown, never the parent's type.
    assert artifacts_mod.ctime_is_kernel_owned(real, device + 1) is False
    assert artifacts_mod.ctime_is_kernel_owned(*_file_in(tmp_path / "out")) is False


def test_linux_classification_reads_proc_mounts(
    tmp_path, monkeypatch, fresh_mount_tables
):
    """vfat, exfat and overlay hash every read; ext4 may keep a digest."""

    names = ("vfat", "ex fat", "ext 4", "overlay", "stacked")
    base = Path(os.path.realpath(tmp_path))
    points = {name: base / name for name in names}
    rows = [
        ("/dev/sdb1", "vfat", "vfat"),
        ("/dev/sdc1", "ex fat", "exfat"),
        ("/dev/sda1", "ext 4", "ext4"),
        ("overlay", "overlay", "overlay"),
        # A later mount on the same point covers the earlier one.
        ("/dev/sdd1", "stacked", "ext4"),
        ("/dev/sde1", "stacked", "vfat"),
    ]

    def escaped(name):
        # /proc/mounts writes a space in a mount point as \040.
        return str(points[name]).replace(" ", "\\040")

    proc_mounts = "".join(
        f"{device} {escaped(name)} {fstype} rw,relatime 0 0\n"
        for device, name, fstype in rows
    )
    real_open = open

    def fake_open(file, *args, **kwargs):
        if file == "/proc/mounts":
            return io.StringIO(proc_mounts)
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(artifacts_mod, "open", fake_open, raising=False)
    monkeypatch.setattr(artifacts_mod.sys, "platform", "linux")
    verdicts = {
        name: artifacts_mod.ctime_is_kernel_owned(*_file_in(points[name]))
        for name in names
    }

    assert verdicts == {
        "vfat": False,
        "ex fat": False,
        "ext 4": True,
        "overlay": False,
        "stacked": False,
    }
    real, device = _file_in(points["ext 4"])
    assert artifacts_mod.ctime_is_kernel_owned(real, device + 1) is False
    assert artifacts_mod.ctime_is_kernel_owned(*_file_in(tmp_path / "out")) is False


@pytest.mark.parametrize("platform", ["win32", "freebsd14", "cygwin"])
def test_other_platforms_never_vouch_for_a_ctime(platform, tmp_path, monkeypatch):
    monkeypatch.setattr(artifacts_mod.sys, "platform", platform)

    assert artifacts_mod._platform_mounts() == ((), frozenset())
    assert artifacts_mod.ctime_is_kernel_owned(*_file_in(tmp_path)) is False


@pytest.mark.skipif(sys.platform != "darwin", reason="reads this Mac's mount(8)")
def test_this_macs_mount_listing_names_an_apfs_root(fresh_mount_tables):
    assert ("/", "apfs") in artifacts_mod._darwin_mount_table()


def test_a_background_cell_s_files_are_captured_when_it_finishes(tmp_path):
    """ART-5: an exec_background job wrote a figure and tables between Cells;
    foreground capture only diffs the workspace around a Cell, so they never
    became Artifacts while the completion said they were produced. The job's
    lifetime now captures what it wrote, attributed to the job, and does not
    re-version bytes a foreground Cell already captured."""
    import threading
    from contextlib import nullcontext

    from openai4s.kernel.background import BackgroundExecutor
    from openai4s.server.artifacts import BackgroundCaptureLifetime

    harness = ArtifactHarness(tmp_path)
    workspace = harness.workspace
    (workspace / "shared.csv").write_text("a\n1\n", encoding="utf-8")
    already = harness.manager.register_file(
        harness.session, workspace / "shared.csv", "cell-fg", lambda event: None
    )
    go = threading.Event()

    class _WritingKernel:
        def execute(self, code, origin="agent", on_chunk=None):
            go.wait(5)
            (workspace / "ddct_barplot.png").write_bytes(b"\x89PNG\r\n\x1a\nbar")
            (workspace / "results").mkdir(exist_ok=True)
            (workspace / "results" / "ddct.csv").write_text("g,ddct\nA,1.2\n")
            # Touched with identical bytes: already captured, not a new version.
            (workspace / "shared.csv").write_text("a\n1\n", encoding="utf-8")
            return {"stdout": "", "error": None}

        def interrupt(self):
            return None

        def shutdown(self):
            return None

    events: list[dict] = []
    executor = BackgroundExecutor(
        lambda: _WritingKernel(),
        dispatcher=None,
        lifetime_factory=lambda: BackgroundCaptureLifetime(
            harness.manager, harness.session, nullcontext(), events.append
        ),
    )
    launched = executor.launch("make_figures()")
    go.set()
    job = executor._get(launched["exec_id"])
    job._thread.join(5)
    assert executor.peek(launched["exec_id"])["status"] == "done"

    rows = {
        row["filename"]: row
        for row in harness.store.list_artifacts({"root_frame_id": harness.frame_id})
    }
    assert {"ddct_barplot.png", "results/ddct.csv", "shared.csv"} <= set(rows)
    produced = {
        event["artifact"]["filename"]: event["artifact"]["producing_cell_id"]
        for event in events
        if event.get("type") == "artifact_created"
    }
    assert produced == {
        "ddct_barplot.png": launched["exec_id"],
        "results/ddct.csv": launched["exec_id"],
    }
    assert len(harness.store.list_versions(already["artifact_id"])) == 1


def test_a_finished_background_job_is_a_notebook_cell(tmp_path):
    """TEAM-11: the code an exec_background job ran was in no Notebook, .ipynb
    or session package -- only the files it wrote were captured, naming a
    producer no cell answered to. The finished job is now a cell of its own:
    its id is the job id the files name, its source and output are the job's,
    it is shown under a background runtime and never replayed, and its
    revision is past every revision the session already used."""
    import threading
    from contextlib import nullcontext

    from openai4s.kernel.background import BackgroundExecutor
    from openai4s.server.artifacts import (
        BACKGROUND_KERNEL_ID,
        BackgroundCaptureLifetime,
    )

    harness = ArtifactHarness(tmp_path)
    workspace = harness.workspace
    session = harness.session
    harness.store.log_cell(  # foreground cells already ran this far
        frame_id=harness.frame_id,
        root_frame_id=harness.frame_id,
        code="x = 1",
        result={"id": "c-4"},
        cell_index=4,
    )
    go = threading.Event()
    code = "import random\nrandom.seed(42)\nmake_scatter('scatter.png')\n"

    class _WritingKernel:
        def execute(self, code, origin="agent", on_chunk=None):
            go.wait(5)
            (workspace / "scatter.png").write_bytes(b"\x89PNG\r\n\x1a\nscatter")
            on_chunk("50 points written\n")
            return {"stdout": "50 points written\n", "error": None}

        def interrupt(self):
            return None

        def shutdown(self):
            return None

    events: list[dict] = []
    executor = BackgroundExecutor(
        lambda: _WritingKernel(),
        dispatcher=None,
        lifetime_factory=lambda: BackgroundCaptureLifetime(
            harness.manager, session, nullcontext(), events.append
        ),
    )
    launched = executor.launch(code)
    exec_id = launched["exec_id"]
    go.set()
    executor._get(exec_id)._thread.join(5)
    assert executor.peek(exec_id)["status"] == "done"

    cells = harness.store.list_cells(harness.frame_id)
    assert [cell["producing_cell_id"] for cell in cells] == ["c-4", exec_id]
    cell = cells[1]
    assert cell["code"] == code
    assert cell["stdout"] == "50 points written\n"
    assert cell["status"] == "ok"
    assert cell["kernel_id"] == BACKGROUND_KERNEL_ID
    assert cell["language"] == "python"
    assert cell["origin"] == "agent"
    assert cell["replay_policy"] == "never"
    assert cell["files_written"] == ["scatter.png"]
    assert cell["state_revision"] == 5
    figure = next(
        row
        for row in harness.store.list_artifacts({"root_frame_id": harness.frame_id})
        if row["filename"] == "scatter.png"
    )
    version = harness.store.version_meta(figure["latest_version_id"])
    assert version["producing_cell_id"] == exec_id
    finished = [e for e in events if e.get("type") == "notebook_cell_finished"]
    assert len(finished) == 1
    assert finished[0]["producing_cell_id"] == exec_id
    assert finished[0]["state_revision"] == 5
    assert finished[0]["source"] == code


def test_a_failed_background_job_is_recorded_with_its_error(tmp_path):
    from contextlib import nullcontext

    from openai4s.kernel.background import BackgroundExecutor
    from openai4s.server.artifacts import BackgroundCaptureLifetime

    harness = ArtifactHarness(tmp_path)

    class _FailingKernel:
        def execute(self, code, origin="agent", on_chunk=None):
            on_chunk("starting\n")
            return {"stdout": "starting\n", "error": "ZeroDivisionError: boom"}

        def interrupt(self):
            return None

        def shutdown(self):
            return None

    executor = BackgroundExecutor(
        lambda: _FailingKernel(),
        dispatcher=None,
        lifetime_factory=lambda: BackgroundCaptureLifetime(
            harness.manager, harness.session, nullcontext(), lambda event: None
        ),
    )
    launched = executor.launch("1/0", origin="user")
    executor._get(launched["exec_id"])._thread.join(5)

    (cell,) = harness.store.list_cells(harness.frame_id)
    assert cell["status"] == "error"
    assert cell["error"] == "ZeroDivisionError: boom"
    assert cell["origin"] == "user"
    assert cell["state_revision"] == 1
