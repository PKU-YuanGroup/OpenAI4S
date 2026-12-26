"""Shared append-only Artifact restore safety and filesystem transaction.

Both the native control plane and the Web Artifact manager delegate here so a
restore has one meaning everywhere: verified immutable source bytes are copied
to the confined workspace, a fresh version becomes current, and the historical
source row remains untouched.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any, Callable, Protocol


class ArtifactRestoreRefused(RuntimeError):
    """A refusal this module wrote, safe to show whoever asked for the restore.

    The distinction is the same one `server/errors.py` draws between a
    `GatewayError` and an `except Exception`: an author-written message is the
    product and must survive to the caller, while the text of an exception that
    escaped from the OS layer is not the caller's and routinely names an
    absolute path. Both used to arrive at `ArtifactManager.restore` as bare
    `RuntimeError`s, so the caller could either forward every message -- and
    with it the snapshot path, and the account's username -- or suppress every
    message, including "checksum verification failed", which is the one thing
    the user actually needs to be told.

    It subclasses `RuntimeError` rather than `Exception` so nothing that already
    catches this module's refusals has to learn a new type -- including the Host
    dispatcher, whose soft-fail contract turns exactly that into the
    agent-visible error.
    """


class ArtifactRestoreDenied(ArtifactRestoreRefused, PermissionError):
    """A refusal that is specifically about where the bytes live.

    Both bases carry weight. `ArtifactRestoreRefused` is what lets the message
    through to the caller; `PermissionError` is the type callers and tests
    already match on, and it says something the generic refusal does not --
    this snapshot is outside trusted storage, which is a boundary decision
    rather than a corrupt file.
    """


class ArtifactSnapshotTooLarge(ArtifactRestoreRefused):
    """The snapshot holds more bytes than the caller agreed to read.

    Raised for the optional ``max_bytes`` of `verified_snapshot_bytes`, so a
    caller that embeds bounded bytes (a promoted Cell's figures) can tell an
    over-budget figure from one whose snapshot is gone or fails verification.
    """


class ArtifactRestoreStore(Protocol):
    """Persistence surface required by :class:`ArtifactRestoreService`."""

    def version_meta(self, version_id: str) -> dict | None: ...

    def set_version_snapshot(self, version_id: str, snapshot_path: str) -> None: ...

    def record_artifact_restore(self, **fields: Any) -> dict: ...


LivePathResolver = Callable[[dict, dict], Path]


def trusted_snapshot_roots(data_dir: Path | str) -> tuple[Path, ...]:
    """Every directory the daemon itself writes immutable snapshots into.

    Derived in one place because the two call sites had drifted into listing
    the same two directories in opposite orders, and neither listed the third.
    Session import writes its snapshots under ``session-imports/<root>/artifacts/``
    and points the version rows at them, so `verified_snapshot_bytes` refused
    every imported artifact with "artifact snapshot is outside trusted
    storage". Two lists maintained by hand is how a directory comes to be
    written to but not readable.

    This is a containment boundary, not the integrity check. The bytes are
    still verified against the version row's recorded sha256 and size on every
    read, so widening the boundary to a directory the daemon owns does not
    weaken what a restore proves -- it stops the daemon refusing to read its
    own storage.
    """
    root = Path(data_dir).expanduser()
    return (
        root / "artifacts",
        root / "artifact-versions",
        root / "session-imports",
    )


#: A snapshot's file name stays well under NAME_MAX (255 bytes on the
#: filesystems the daemon writes to), leaving room for what writers add while
#: a copy is in flight: ``.{name}.{32 hex}.part`` is 39 bytes more.
SNAPSHOT_NAME_MAX_BYTES = 200
_SNAPSHOT_NAME_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def snapshot_file_name(prefix: str, filename: str | None) -> str:
    """``{prefix}__{filename}``, sanitized and short enough to be one name.

    ``filename`` is an Artifact's whole relative path; every run of unsafe
    characters (``/`` included) becomes ``_``. A deep results tree made that
    longer than a directory entry can be, so the copy failed with
    ENAMETOOLONG and the version never got a snapshot -- its exact link,
    pinned tab and Notebook output all said the snapshot was unavailable.

    A name within :data:`SNAPSHOT_NAME_MAX_BYTES` is returned unchanged. A
    longer one keeps ``prefix``, 16 hex of the whole sanitized name's SHA-256
    (two long paths with the same ending stay apart) and as much of its tail
    -- the file's own name and extension -- as fits, cut on a UTF-8 boundary.
    No reader finds a version by such a name: each takes the path recorded in
    the version row. But ``execution_sources`` compares what follows the
    prefix with a file's name, to tell which file a version was made from, so
    the same file name must go on giving the same one.
    """
    safe = _SNAPSHOT_NAME_UNSAFE.sub("_", filename or "artifact")
    name = f"{prefix}__{safe}"
    if len(name.encode("utf-8")) <= SNAPSHOT_NAME_MAX_BYTES:
        return name
    encoded = safe.encode("utf-8")
    head = f"{prefix}__{hashlib.sha256(encoded).hexdigest()[:16]}_"
    room = max(0, SNAPSHOT_NAME_MAX_BYTES - len(head.encode("utf-8")))
    # The budget is in bytes. The sanitizer leaves only ASCII, so the cut is
    # on a character boundary; decoding drops any partial leading character,
    # which keeps that true if the sanitizer ever passes more.
    return head + encoded[len(encoded) - room :].decode("utf-8", errors="ignore")


class VersionSnapshotStore(Protocol):
    """Persistence surface required by :func:`backfill_version_snapshot`."""

    def version_meta(self, version_id: str) -> dict | None: ...

    def set_version_snapshot(self, version_id: str, snapshot_path: str) -> None: ...


def backfill_version_snapshot(
    store: VersionSnapshotStore,
    data_dir: Path | str,
    version_id: str,
    filename: str | None,
    *,
    src_path: Path | None = None,
    data: bytes | None = None,
) -> None:
    """Freeze one recorded version's bytes and bind them to its row.

    The record-then-backfill writer: the version row already exists and its
    ``path`` may stay live and mutable, so the copy is taken from ``data`` (or
    ``src_path``) into ``<data_dir>/artifact-versions`` under
    :func:`snapshot_file_name`, and only then named by the row. A row whose
    snapshot file is already there keeps it. Default capture, the
    ``protect_latest`` backfill and a delegated child's published outputs all
    write here, so session-package export, deletion and restore find every
    such snapshot the same way. An ``OSError`` reaches the caller, which
    decides how to report it.
    """
    current = store.version_meta(version_id)
    existing = (current or {}).get("snapshot_path")
    if existing and Path(existing).is_file():
        return
    directory = Path(data_dir) / "artifact-versions"
    directory.mkdir(parents=True, exist_ok=True)
    snapshot = directory / snapshot_file_name(version_id, filename)
    if data is not None:
        snapshot.write_bytes(data)
    elif src_path is not None:
        shutil.copyfile(src_path, snapshot)
    else:
        return
    store.set_version_snapshot(version_id, str(snapshot))


class ArtifactRestoreService:
    """Verify immutable restore sources before the exact writer publishes them.

    Filesystem mutation intentionally does not live here.  The old service used
    pathname ``atomic_write`` for both the live file and rollback, creating a
    second, raceable restore implementation beside the Artifact upload journal.
    Callers now feed these verified bytes into that one pinned-parent writer.
    """

    def __init__(
        self,
        *,
        store: ArtifactRestoreStore,
        primary_snapshot_dir: Path,
        trusted_snapshot_dirs: tuple[Path, ...],
        resolve_live_path: LivePathResolver,
    ) -> None:
        self.store = store
        self.primary_snapshot_dir = Path(primary_snapshot_dir).expanduser()
        roots = (self.primary_snapshot_dir, *trusted_snapshot_dirs)
        self.trusted_snapshot_dirs = tuple(
            dict.fromkeys(path.expanduser().resolve() for path in roots)
        )
        self.resolve_live_path = resolve_live_path

    def verified_snapshot_bytes(
        self, version: dict, *, max_bytes: int | None = None
    ) -> tuple[Path, bytes]:
        """Read one immutable snapshot only after root, hash, and size checks.

        ``max_bytes`` bounds the read. A descriptor that reports more is refused
        before anything is read, and at most ``max_bytes + 1`` bytes are read
        either way, so a file that grows between the check and the read is
        refused rather than loaded. What is read is still verified against the
        trusted roots, the recorded checksum and the recorded size.
        """
        raw_path = version.get("snapshot_path")
        if not raw_path:
            raise ArtifactRestoreRefused(
                f"artifact version {version.get('version_id')!r} has no "
                "immutable snapshot"
            )
        try:
            lexical = Path(os.path.abspath(Path(raw_path).expanduser()))
            parent = lexical.parent.resolve(strict=True)
            path = parent / lexical.name
        except OSError as error:
            # The path is deliberately not quoted: it is absolute, under the
            # data directory, and this message is shown to whoever asked for
            # the restore. `version_id` identifies the same row and is theirs.
            raise ArtifactRestoreRefused("artifact snapshot is unavailable") from error
        if not any(parent.is_relative_to(root) for root in self.trusted_snapshot_dirs):
            raise ArtifactRestoreDenied("artifact snapshot is outside trusted storage")
        descriptor: int | None = None
        try:
            descriptor = os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NONBLOCK", 0),
            )
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode) or int(before.st_nlink) != 1:
                raise ArtifactRestoreRefused(
                    "artifact snapshot is not a private regular file"
                )
            if max_bytes is not None and int(before.st_size) > max_bytes:
                raise ArtifactSnapshotTooLarge(
                    "artifact snapshot exceeds the read limit"
                )
            limit = None if max_bytes is None else max_bytes + 1
            chunks: list[bytes] = []
            total = 0
            while limit is None or total < limit:
                want = 1024 * 1024 if limit is None else min(1024 * 1024, limit - total)
                chunk = os.read(descriptor, want)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
            if max_bytes is not None and total > max_bytes:
                raise ArtifactSnapshotTooLarge(
                    "artifact snapshot exceeds the read limit"
                )
            after = os.fstat(descriptor)
            named = os.stat(path, follow_symlinks=False)
            before_state = (
                before.st_dev,
                before.st_ino,
                before.st_size,
                before.st_mtime_ns,
                before.st_ctime_ns,
                before.st_nlink,
            )
            after_state = (
                after.st_dev,
                after.st_ino,
                after.st_size,
                after.st_mtime_ns,
                after.st_ctime_ns,
                after.st_nlink,
            )
            named_state = (
                named.st_dev,
                named.st_ino,
                named.st_size,
                named.st_mtime_ns,
                named.st_ctime_ns,
                named.st_nlink,
            )
            data = b"".join(chunks)
            if (
                before_state != after_state
                or not os.path.samestat(after, named)
                or after_state != named_state
                or len(data) != int(after.st_size)
            ):
                raise ArtifactRestoreRefused(
                    "artifact snapshot changed while it was verified"
                )
        except ArtifactRestoreRefused:
            raise
        except OSError as error:
            raise ArtifactRestoreRefused("artifact snapshot is unavailable") from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
        expected_checksum = str(version.get("checksum") or "")
        if not expected_checksum:
            raise ArtifactRestoreRefused("artifact snapshot has no recorded checksum")
        actual_checksum = hashlib.sha256(data).hexdigest()
        if actual_checksum != expected_checksum:
            raise ArtifactRestoreRefused(
                "artifact snapshot checksum verification failed"
            )
        expected_size = version.get("size_bytes")
        if expected_size is not None and len(data) != int(expected_size):
            raise ArtifactRestoreRefused("artifact snapshot size verification failed")
        return path, data


__all__ = ["ArtifactRestoreService", "ArtifactRestoreStore"]
