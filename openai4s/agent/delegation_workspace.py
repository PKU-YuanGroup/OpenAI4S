"""Feature-flagged private scratch workspace for delegated children.

Default off: children keep sharing the parent session workspace. When
``OPENAI4S_DELEGATION_PRIVATE_SCRATCH`` is strictly enabled, a child receives a
read-only snapshot of the parent workspace as input, writes only into its own
scratch directory, and can publish outputs solely as immutable Artifact
versions. The parent workspace changes only after an explicit materialize.
Published Artifact versions are never deleted on rollback.

This prototype does not lift trusted-capture concurrency limits.
"""

from __future__ import annotations

import hashlib
import mimetypes
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Sequence

from openai4s.artifact_restore import backfill_version_snapshot
from openai4s.security.fsprobe import write_file_nofollow
from openai4s.storage.snapshots import WorkspaceCAS

_TRUE = frozenset(("1", "true", "yes", "on"))
_FALSE = frozenset(("0", "false", "no", "off"))


def private_scratch_enabled() -> bool:
    """Strict opt-in. Unknown values fail closed rather than enabling."""

    raw = os.environ.get("OPENAI4S_DELEGATION_PRIVATE_SCRATCH")
    if raw is None:
        return False
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    choices = ", ".join(sorted(_TRUE | _FALSE))
    raise ValueError(
        f"invalid OPENAI4S_DELEGATION_PRIVATE_SCRATCH: expected one of {choices}"
    )


@dataclass
class ChildScratch:
    """One child's private working directory plus the parent snapshot it saw."""

    child_id: str
    directory: Path
    parent_tree_id: str | None
    cas: WorkspaceCAS
    snapshot_paths: tuple[str, ...] = ()


def cas_for(data_dir: str | Path) -> WorkspaceCAS:
    return WorkspaceCAS(Path(data_dir) / "workspace-cas")


def scratch_directory(data_dir: str | Path, root_frame_id: str, child_id: str) -> Path:
    return Path(data_dir) / "delegation-scratch" / root_frame_id / child_id


def prepare_child_scratch(
    *,
    data_dir: str | Path,
    root_frame_id: str,
    child_id: str,
    parent_workspace: str | Path | None,
    cas: WorkspaceCAS | None = None,
) -> ChildScratch:
    """Materialize a parent snapshot into a fresh, child-private directory.

    Snapshot files are made read-only so the child cannot mutate the parent's
    bytes in place. New files in the scratch remain writable.
    """

    cas = cas or cas_for(data_dir)
    directory = scratch_directory(data_dir, root_frame_id, child_id)
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)
    parent_tree_id = None
    snapshot_paths: tuple[str, ...] = ()
    if parent_workspace is not None and Path(parent_workspace).is_dir():
        tree = cas.capture(parent_workspace)
        cas.materialize(tree["tree_id"], directory)
        # Re-capture the scratch so mode/path identity matches what the child
        # will later be diffed against. chmod of snapshot files is a best-effort
        # read-only hint and must not itself count as a child write.
        for entry in tree.get("entries") or []:
            path = directory / str(entry["path"])
            if path.is_file():
                try:
                    os.chmod(path, 0o444)
                except OSError:
                    pass
        baseline = cas.capture(directory)
        parent_tree_id = baseline["tree_id"]
        snapshot_paths = tuple(entry["path"] for entry in baseline.get("entries") or [])
    return ChildScratch(
        child_id=child_id,
        directory=directory,
        parent_tree_id=parent_tree_id,
        cas=cas,
        snapshot_paths=snapshot_paths,
    )


def publish_child_outputs(
    scratch: ChildScratch,
    *,
    store: Any | None,
    child_frame_id: str | None,
    root_frame_id: str | None,
    project_id: str | None = None,
    data_dir: str | Path | None = None,
) -> list[dict[str, Any]]:
    """Publish scratch files that the child created or changed as Artifact versions.

    Each child writes into a child-scoped durable path, and each version gets
    its own immutable snapshot, so two children that emit the same filename
    cannot overwrite each other's published bytes.

    ``data_dir`` is the data directory as configured. Each snapshot is named
    under it, the spelling ArtifactManager writes and deletes every other
    snapshot by. Without it, the CAS's parent is used.
    """

    if store is None or not callable(getattr(store, "save_artifact", None)):
        return []
    if not scratch.directory.is_dir():
        return []
    after = scratch.cas.capture(scratch.directory)
    # The Artifact's bytes are the ones the capture walk audited, addressed by
    # content. Re-opening `scratch.directory / relative` here would follow a
    # symlink the capture deliberately refused to follow -- and this runs as
    # the daemon, so a child that cannot read a Host-only file could still get
    # the daemon to read it and publish the bytes.
    captured = {
        str(entry.get("path")): str(entry.get("blob"))
        for entry in (after.get("entries") or [])
        if entry.get("path") and entry.get("blob")
    }
    if scratch.parent_tree_id:
        diff = scratch.cas.diff_trees(scratch.parent_tree_id, after["tree_id"])
        output_paths = list(diff.get("added") or []) + list(diff.get("changed") or [])
    else:
        output_paths = [entry["path"] for entry in after.get("entries") or []]
    refs: list[dict[str, Any]] = []
    cas_parent = Path(scratch.cas.root).parent
    durable_root = cas_parent / "artifacts" / "delegation" / scratch.child_id
    # The CAS resolves its root. Artifact delete only unlinks a snapshot that
    # lies lexically under the configured data dir, so with that dir reached
    # through a symlink a snapshot named under the resolved parent was left
    # behind, holding the deleted bytes.
    snapshot_root = Path(data_dir) if data_dir is not None else cas_parent
    for relative in output_paths:
        blob_id = captured.get(str(relative))
        if blob_id is None:
            # Not a regular file at capture time (symlink, socket, FIFO) or
            # skipped as secret/oversized. It has no audited bytes to publish.
            continue
        try:
            data = scratch.cas.get_blob(blob_id)
        except (KeyError, ValueError):
            continue
        checksum = hashlib.sha256(data).hexdigest()
        destination = durable_root / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        content_type = mimetypes.guess_type(relative)[0] or "application/octet-stream"
        record = store.save_artifact(
            path=str(destination),
            filename=Path(relative).name,
            content_type=content_type,
            size_bytes=len(data),
            checksum=checksum,
            frame_id=child_frame_id,
            root_frame_id=root_frame_id,
            project_id=project_id,
        )
        # The same immutable copy every default-posture version gets. Without
        # it the strict exact reader answers "unavailable" for this output in
        # the turn's own completion, a pinned tab and version history. It is
        # taken from the audited bytes the checksum was computed over, not
        # from `destination`: child ids restart in every session, so another
        # session's child can rewrite that same path.
        try:
            backfill_version_snapshot(
                store, snapshot_root, str(record["version_id"]), relative, data=data
            )
        except Exception as error:  # noqa: BLE001 - never fails the child
            from openai4s.server.errors import record_diagnostic

            record_diagnostic(error, surface="delegation:child_output_snapshot")
        refs.append(
            {
                "artifact_id": record.get("artifact_id"),
                "version_id": record.get("version_id"),
                "filename": record.get("filename") or Path(relative).name,
                "checksum": checksum,
                "frame_id": child_frame_id,
                "path": relative,
                "durable_path": str(destination),
            }
        )
    return refs


def materialize_outputs_into_parent(
    *,
    parent_workspace: str | Path,
    artifact_refs: Sequence[Mapping[str, Any]],
    store: Any | None = None,
    paths: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Copy selected published child outputs into the parent workspace.

    Never deletes Artifact versions. A missing version is reported, not rebuilt.
    """

    base = Path(parent_workspace).expanduser().resolve()
    base.mkdir(parents=True, exist_ok=True)
    wanted = None if paths is None else {str(item) for item in paths}
    written: list[str] = []
    missing: list[str] = []
    for ref in artifact_refs:
        relative = str(ref.get("path") or ref.get("filename") or "")
        if not relative:
            continue
        if (
            wanted is not None
            and relative not in wanted
            and Path(relative).name not in wanted
        ):
            continue
        source_path: Path | None = None
        expected_checksum = str(ref.get("checksum") or "")
        version_id = str(ref.get("version_id") or "")
        artifact_id = str(ref.get("artifact_id") or "")
        version_meta = getattr(store, "version_meta", None)
        if callable(version_meta) and version_id:
            meta = version_meta(version_id)
            if not isinstance(meta, Mapping):
                missing.append(relative)
                continue
            meta_artifact = str(meta.get("artifact_id") or "")
            meta_checksum = str(meta.get("checksum") or "")
            if (
                (artifact_id and meta_artifact != artifact_id)
                or not expected_checksum
                or meta_checksum != expected_checksum
            ):
                missing.append(relative)
                continue
            candidate = meta.get("snapshot_path") or meta.get("path")
            source_path = Path(str(candidate)) if candidate else None
        elif store is None:
            # Compatibility for direct, in-process callers without a Store.
            durable = ref.get("durable_path")
            source_path = Path(str(durable)) if durable else None
        if source_path is None or not source_path.is_file():
            missing.append(relative)
            continue
        data = source_path.read_bytes()
        if (
            not expected_checksum
            or hashlib.sha256(data).hexdigest() != expected_checksum
        ):
            missing.append(relative)
            continue
        destination = base / relative
        resolved = destination.resolve()
        if base not in resolved.parents and resolved != base:
            raise ValueError(f"materialize escaped workspace: {relative}")
        # The resolved path is only the guard. A Cell owns this workspace, so
        # the write goes by the output's own name through folders held and
        # opened without following a link (as checkpoint restore does).
        write_file_nofollow(
            base, destination.relative_to(base).parts, data, create_folders=True
        )
        written.append(relative)
    return {
        "written": written,
        "missing": missing,
        "deleted_versions": 0,
    }


__all__ = [
    "ChildScratch",
    "cas_for",
    "materialize_outputs_into_parent",
    "prepare_child_scratch",
    "private_scratch_enabled",
    "publish_child_outputs",
    "scratch_directory",
]
