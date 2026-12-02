"""Verified manifests for recoverable completion delivery.

This service sits between Artifact capture and message persistence.  It accepts
only exact version ids, verifies the immutable snapshot bytes against their
durable metadata and ownership scope, and returns a path-free manifest suitable
for :class:`openai4s.storage.delivery.CompletionDeliveryRepository`.

It is also the one reader behind ``/api/v1/artifacts/versions/{version_id}`` in
every posture (:meth:`CompletionDeliveryService.open_verified_snapshot`), so a
link a delivery manifest verified and a link a default completion wrote can
never disagree about which bytes, if any, the version has.
"""

from __future__ import annotations

import errno
import hashlib
import io
import os
import re
import stat
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, Protocol

from openai4s.artifact_restore import trusted_snapshot_roots
from openai4s.server.urls import artifact_version_url
from openai4s.storage.delivery import canonical_json

_SHA256 = re.compile(r"[0-9a-f]{64}")
_CHUNK_BYTES = 1024 * 1024
_SNAPSHOT_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_CLOEXEC", 0)
    # A FIFO where a snapshot should be would block `open` until some writer
    # appeared, holding the request thread forever. Non-blocking, it opens at
    # once and is refused as not a regular file; a regular file reads the same.
    | getattr(os, "O_NONBLOCK", 0)
)
#: Large exact-version reads are staged here, under the data directory: the
#: copy lands on the filesystem the snapshot already lives on, never in a
#: system temp directory that may be RAM-backed.
EXACT_READ_STAGING_DIR = "artifact-read-staging"
#: Opening a snapshot found no free file descriptor (the process's limit or
#: the system's): a state of the daemon a later read may not meet, not a fact
#: about the snapshot.
_DESCRIPTORS_EXHAUSTED = frozenset({errno.EMFILE, errno.ENFILE})
#: R1-ART-15: how many large verified snapshots one reader remembers.
_REMEMBERED_MAX = 64
#: A snapshot is remembered only when its last change (ctime) is at least this
#: much older than the end of its verification, so any later write gets a
#: different ctime even where the filesystem clock ticks coarsely.
_SETTLED_NS = 2_000_000_000

#: (device, inode, size, mtime_ns, ctime_ns) of an open descriptor.
_Identity = tuple[int, int, int, int, int]


def _identity(info: os.stat_result) -> _Identity:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


class CompletionDeliveryStore(Protocol):
    def version_meta(self, version_id: str) -> dict | None: ...

    def get_artifact(self, artifact_id: str) -> dict | None: ...

    def commit_completion_delivery(self, **fields: Any) -> dict[str, Any]: ...

    def promote_candidate_delivery(self, **fields: Any) -> dict[str, Any]: ...

    def get_completion_delivery(self, delivery_id: str) -> dict[str, Any] | None: ...


class DeliveryValidationError(RuntimeError):
    """A version cannot safely be claimed in a completion message."""


class ExactReadStagingError(DeliveryValidationError):
    """An exact read could not be prepared; the snapshot is not in question.

    The daemon's side of the read failed: the private staging directory or
    the unnamed copy in it could not be made, the verified copy could not be
    written there (ENOSPC, EFBIG, EDQUOT on the data volume), or no file
    descriptor was free to open the snapshot. Each is a condition a later
    attempt may not meet, so it must not read as a missing or corrupt
    snapshot. A subclass, so a caller that knows only
    :class:`DeliveryValidationError` still refuses the read.
    """


@dataclass(frozen=True)
class VerifiedDeliveryManifest:
    """A canonical manifest and the digest committed beside its message."""

    value: dict[str, Any]
    sha256: str


@dataclass
class VerifiedSnapshot:
    """One exact version's verified bytes, held for one response.

    ``body`` holds a snapshot read into memory. A larger one is ``stream``: an
    unnamed private file the bytes were copied into while they were hashed,
    rewound to its start, so what is sent is exactly what matched the version
    row -- never whatever the snapshot's name points at by the time a slow
    client gets to the end. ``close`` (or leaving the ``with`` block) releases
    the staged copy; being unnamed, it is also gone if the process dies.
    """

    size: int
    sha256: str
    body: bytes | None = None
    stream: BinaryIO | None = None

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()

    def __enter__(self) -> VerifiedSnapshot:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


class _RememberedSnapshot(io.RawIOBase):
    """A remembered snapshot's own descriptor, re-checked after every read.

    R1-ART-15: every chunk is handed on only after an ``fstat`` taken after
    it was read still shows the identity that was verified, so a write to the
    file after it was opened ends the read instead of being sent.
    """

    def __init__(
        self, descriptor: int, identity: _Identity, forget: Callable[[], None]
    ) -> None:
        super().__init__()
        self._descriptor = descriptor
        self._identity = identity
        self._forget = forget

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def readinto(self, buffer: Any) -> int:
        data = os.read(self._descriptor, len(buffer))
        if _identity(os.fstat(self._descriptor)) != self._identity:
            self._forget()
            raise OSError("completion Artifact snapshot changed after verification")
        buffer[: len(data)] = data
        return len(data)

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        return os.lseek(self._descriptor, offset, whence)

    def tell(self) -> int:
        return os.lseek(self._descriptor, 0, os.SEEK_CUR)

    def close(self) -> None:
        if not self.closed:
            try:
                os.close(self._descriptor)
            finally:
                super().close()


class CompletionDeliveryService:
    """Build exact-version manifests after verifying persisted snapshot bytes."""

    def __init__(
        self,
        *,
        store: CompletionDeliveryStore,
        data_dir: Path | str,
        snapshot_roots: Iterable[Path | str] | None = None,
    ) -> None:
        self.store = store
        roots = (
            tuple(Path(path).expanduser() for path in snapshot_roots)
            if snapshot_roots is not None
            else trusted_snapshot_roots(data_dir)
        )
        self.snapshot_roots = tuple(dict.fromkeys(path.resolve() for path in roots))
        if not self.snapshot_roots:
            raise ValueError("completion delivery needs a trusted snapshot root")
        # Created on the first large read, not here: most daemons never stage.
        self.staging_dir = Path(data_dir).expanduser() / EXACT_READ_STAGING_DIR
        # R1-ART-15: large snapshots already verified, by the identity of the
        # descriptor that was hashed; least recently used first.
        self._remembered: OrderedDict[tuple[str, str, int], _Identity] = OrderedDict()
        self._remembered_lock = threading.Lock()

    def build_manifest(
        self,
        *,
        root_frame_id: str,
        project_id: str,
        versions: Iterable[str | Mapping[str, Any]],
    ) -> VerifiedDeliveryManifest:
        """Verify ``versions`` and return their canonical delivery manifest.

        A mapping may carry ``version_id`` or ``latest_version_id`` so callers
        can pass the Artifact rows already used by completion projection.  No
        Artifact-id or filename fallback exists here.
        """
        root = self._required_text("root_frame_id", root_frame_id)
        project = self._required_text("project_id", project_id)
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        for candidate in versions:
            version_id = self._version_id(candidate)
            if version_id in seen:
                continue
            seen.add(version_id)
            entries.append(
                self._verified_entry(version_id, root_frame_id=root, project_id=project)
            )
        if not entries:
            raise DeliveryValidationError(
                "completion delivery has no exact Artifact versions"
            )
        value: dict[str, Any] = {
            "schema_version": 1,
            "root_frame_id": root,
            "project_id": project,
            "artifacts": entries,
        }
        encoded = canonical_json(value).encode("utf-8")
        return VerifiedDeliveryManifest(
            value=value,
            sha256=hashlib.sha256(encoded).hexdigest(),
        )

    def commit_verified_manifest(
        self,
        *,
        verified: VerifiedDeliveryManifest,
        idempotency_key: str,
        root_frame_id: str,
        branch_id: str | None,
        frame_id: str | None,
        content: str,
        message_metadata: Mapping[str, Any] | None = None,
        created_at: int | None = None,
    ) -> dict[str, Any]:
        """Commit only while every manifest snapshot still matches its bytes.

        The repository invokes ``snapshot_verifier`` after opening its write
        transaction and after resolving the exact version row.  That closes
        the scheduling gap between :meth:`build_manifest` and final-message
        persistence without putting filesystem policy into the Store facade.
        """
        return self.store.commit_completion_delivery(
            idempotency_key=idempotency_key,
            root_frame_id=root_frame_id,
            branch_id=branch_id,
            frame_id=frame_id,
            content=content,
            manifest=verified.value,
            message_metadata=message_metadata,
            expected_manifest_sha256=verified.sha256,
            created_at=created_at,
            snapshot_verifier=self.verify_snapshot,
        )

    def promote_candidate_delivery(
        self,
        *,
        delivery_id: str,
        message_id: str,
        root_frame_id: str,
        branch_id: str | None,
        frame_id: str | None,
        expected_content: str,
        content: str,
        message_metadata: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Promote an exact committed candidate before socket publication."""

        return self.store.promote_candidate_delivery(
            delivery_id=delivery_id,
            message_id=message_id,
            root_frame_id=root_frame_id,
            branch_id=branch_id,
            frame_id=frame_id,
            expected_content=expected_content,
            content=content,
            message_metadata=message_metadata,
        )

    def assert_review_matches_delivery(
        self,
        *,
        delivery_id: str,
        reviewed_snapshot: Mapping[str, Any],
        promoted_content: str,
    ) -> None:
        """Require Stage 5's final evidence to match the committed manifest.

        Candidate delivery is intentionally committed before review. A repair
        may change prose, but publishing that old manifest is safe only when
        the final re-review still names the same immutable Artifact versions
        and the promoted bytes still contain their server-authored URLs.
        """

        delivery = self.store.get_completion_delivery(str(delivery_id))
        if not isinstance(delivery, Mapping) or delivery.get("status") != "committed":
            raise DeliveryValidationError(
                "candidate completion delivery is not committed"
            )
        manifest = delivery.get("manifest")
        manifest = manifest if isinstance(manifest, Mapping) else {}
        manifest_rows = manifest.get("artifacts")
        snapshot_rows = reviewed_snapshot.get("artifacts")
        if not isinstance(manifest_rows, list) or not isinstance(snapshot_rows, list):
            raise DeliveryValidationError(
                "reviewed completion Artifact set is unavailable"
            )

        def manifest_identity(row: Mapping[str, Any]) -> tuple[str, str, int, str]:
            try:
                size = int(row.get("size_bytes"))
            except (TypeError, ValueError) as error:
                raise DeliveryValidationError(
                    "completion manifest Artifact size is invalid"
                ) from error
            return (
                str(row.get("artifact_id") or ""),
                str(row.get("version_id") or ""),
                size,
                str(row.get("sha256") or ""),
            )

        def review_identity(row: Mapping[str, Any]) -> tuple[str, str, int, str]:
            try:
                size = int(row.get("size_bytes"))
            except (TypeError, ValueError) as error:
                raise DeliveryValidationError(
                    "reviewed Artifact size is invalid"
                ) from error
            return (
                str(row.get("artifact_id") or ""),
                str(row.get("version_id") or ""),
                size,
                str(row.get("checksum") or ""),
            )

        expected = {
            manifest_identity(row) for row in manifest_rows if isinstance(row, Mapping)
        }
        reviewed = {
            review_identity(row) for row in snapshot_rows if isinstance(row, Mapping)
        }
        if (
            len(expected) != len(manifest_rows)
            or len(reviewed) != len(snapshot_rows)
            or expected != reviewed
        ):
            raise DeliveryValidationError(
                "reviewed Artifact set differs from the completion manifest"
            )
        for row in manifest_rows:
            assert isinstance(row, Mapping)
            version_id = str(row.get("version_id") or "")
            url = str(row.get("url") or "")
            if url != artifact_version_url(version_id) or url not in promoted_content:
                raise DeliveryValidationError(
                    "promoted answer does not carry its committed Artifact URL"
                )

    def _verified_entry(
        self, version_id: str, *, root_frame_id: str, project_id: str
    ) -> dict[str, Any]:
        version = self.store.version_meta(version_id)
        if not isinstance(version, dict):
            raise DeliveryValidationError("completion Artifact version is unavailable")
        if version.get("version_id") != version_id:
            raise DeliveryValidationError(
                "completion Artifact version identity changed"
            )
        artifact_id = version.get("artifact_id")
        if not isinstance(artifact_id, str) or not artifact_id:
            raise DeliveryValidationError("completion Artifact ownership is missing")
        artifact = self.store.get_artifact(artifact_id)
        if not isinstance(artifact, dict):
            raise DeliveryValidationError("completion Artifact is unavailable")
        if artifact.get("artifact_id") not in (None, artifact_id):
            raise DeliveryValidationError("completion Artifact identity changed")
        if artifact.get("root_frame_id") != root_frame_id:
            raise DeliveryValidationError(
                "completion Artifact belongs to a different session"
            )
        if artifact.get("project_id") != project_id:
            raise DeliveryValidationError(
                "completion Artifact belongs to a different project"
            )

        actual_size, actual_checksum = self.verify_snapshot(version)

        filename = version.get("filename") or artifact.get("filename") or "artifact"
        entry: dict[str, Any] = {
            "artifact_id": artifact_id,
            "version_id": version_id,
            "filename": str(filename),
            "content_type": str(
                version.get("content_type") or artifact.get("content_type") or ""
            ),
            "size_bytes": actual_size,
            "sha256": actual_checksum,
            "url": artifact_version_url(version_id),
        }
        # Producer identity belongs to a capture observation, not necessarily
        # to the immutable version row: checksum-equal bytes may have been
        # produced again by another Cell.  The delivery manifest binds bytes
        # and URL only; per-capture producer/lineage truth is projected from
        # ``artifact_capture_observations``.
        return entry

    def verify_snapshot(self, version: Mapping[str, Any]) -> tuple[int, str]:
        """Verify one version row against its trusted snapshot bytes."""
        actual_size, actual_checksum, _body = self._verified_snapshot(
            version,
            capture_bytes=False,
        )
        return actual_size, actual_checksum

    def read_verified_snapshot(self, version: Mapping[str, Any]) -> bytes:
        """Return the exact bytes that passed the version row's identity check."""
        _actual_size, _actual_checksum, body = self._verified_snapshot(
            version,
            capture_bytes=True,
        )
        if body is None:  # pragma: no cover - capture_bytes=True is authoritative
            raise DeliveryValidationError("completion Artifact snapshot is unavailable")
        return body

    def snapshot_present(self, version: Mapping[str, Any] | None) -> bool:
        """Whether ``version`` has a snapshot to read, decided without reading it.

        The cheap half of the read's checks: a recorded SHA-256 and size, and a
        snapshot inside trusted storage that is a regular file of that size.
        It answers a caller that must choose before anyone asks for the bytes
        -- a completion message picking an exact link or "unavailable", a
        version list. Nothing is hashed, so a same-size corrupt copy still
        passes here; :meth:`open_verified_snapshot` refuses it when it is read.
        """
        if not isinstance(version, Mapping):
            return False
        try:
            _checksum, expected_size = self._expected_identity(version)
            info = os.lstat(self._snapshot_path(version))
        except (DeliveryValidationError, OSError):
            return False
        return stat.S_ISREG(info.st_mode) and info.st_size == expected_size

    def open_verified_snapshot(
        self, version: Mapping[str, Any], *, memory_limit: int
    ) -> VerifiedSnapshot:
        """The exact bytes recorded for ``version``, verified, ready to serve.

        The checks are :meth:`verify_snapshot`'s -- trusted root, regular file,
        recorded size and SHA-256, the descriptor unchanged across the read --
        plus a bound: nothing past one byte over the recorded size is read, and
        a descriptor that reports another size is refused before any byte is.
        A snapshot of at most ``memory_limit`` bytes comes back as ``body``.
        A larger one is copied, while it is hashed, into an unnamed temporary
        file under :attr:`staging_dir`, and comes back as that rewound
        ``stream`` -- so a large read never sits in memory, and the bytes sent
        are the copy that was verified. R1-ART-15: a large snapshot this
        reader verified before and finds with the same descriptor identity
        comes back as its own descriptor instead, re-checked after every read
        (:class:`_RememberedSnapshot`). What such an entry no longer detects,
        until the daemon restarts or the entry leaves the table, is what only
        a full re-hash sees: bytes changed on disk with no timestamp moving (a
        failing disk), and a second write through a shared mapping inside one
        dirty-page cycle, which Linux does not stamp. A file put back after a
        delete, or a restored version's new snapshot, has another identity and
        is hashed in full. Every refusal is a
        :class:`DeliveryValidationError`; the staged copy is released on it.
        A failure on the daemon's side rather than the snapshot's -- staging,
        or no free descriptor -- is the :class:`ExactReadStagingError` one.
        """
        expected_checksum, expected_size = self._expected_identity(version)
        path = self._snapshot_path(version)
        descriptor: int | None = None
        staged: BinaryIO | None = None
        try:
            descriptor = os.open(path, _SNAPSHOT_OPEN_FLAGS)
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise DeliveryValidationError(
                    "completion Artifact snapshot is not a regular file"
                )
            if before.st_size != expected_size:
                raise DeliveryValidationError(
                    "completion Artifact size verification failed"
                )
            # R1-ART-15: a large snapshot this reader already verified, opened
            # again with the very identity it had then, is served from this
            # descriptor without hashing (and staging) the whole file again.
            key = (str(path), expected_checksum, expected_size)
            if expected_size > memory_limit and self._is_remembered(
                key, _identity(before)
            ):
                reader = _RememberedSnapshot(
                    descriptor, _identity(before), lambda: self._forget(key)
                )
                descriptor = None  # the reader owns it now
                return VerifiedSnapshot(
                    size=expected_size, sha256=expected_checksum, stream=reader
                )
            chunks: list[bytes] = []
            if expected_size > memory_limit:
                staged = self._staging_file()
                sink: Callable[[bytes], object] = self._staging_writer(staged)
            else:
                sink = chunks.append
            size, checksum = self._digest_descriptor(
                descriptor, before, sink, limit=expected_size + 1
            )
            if size != expected_size:
                raise DeliveryValidationError(
                    "completion Artifact size verification failed"
                )
            if checksum != expected_checksum:
                raise DeliveryValidationError(
                    "completion Artifact checksum verification failed"
                )
            if staged is None:
                return VerifiedSnapshot(
                    size=size, sha256=checksum, body=b"".join(chunks)
                )
            try:
                staged.flush()
                staged.seek(0)
            except OSError as error:
                raise ExactReadStagingError(
                    "exact-version staging write failed"
                ) from error
            verified = VerifiedSnapshot(size=size, sha256=checksum, stream=staged)
            staged = None  # the caller owns it now
            self._remember(key, before)
            return verified
        except DeliveryValidationError:
            raise
        except OSError as error:
            if error.errno in _DESCRIPTORS_EXHAUSTED:
                raise ExactReadStagingError(
                    "exact-version read has no free file descriptor"
                ) from error
            raise DeliveryValidationError(
                "completion Artifact snapshot is unavailable"
            ) from error
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if staged is not None:
                try:
                    staged.close()
                except OSError:
                    # A copy whose last write failed fails its close the same
                    # way (close retries the flush). The descriptor is released
                    # regardless, and that second report must not replace the
                    # refusal already on its way out.
                    pass

    def _is_remembered(self, key: tuple[str, str, int], identity: _Identity) -> bool:
        with self._remembered_lock:
            if self._remembered.get(key) != identity:
                return False
            self._remembered.move_to_end(key)
            return True

    def _remember(self, key: tuple[str, str, int], verified: os.stat_result) -> None:
        """Remember a snapshot whose whole read just matched its version row.

        ``verified`` is the descriptor's identity, unchanged across that read.
        A snapshot changed less than ``_SETTLED_NS`` ago is not remembered: on
        a coarse filesystem clock a write right after the read could share its
        ctime, and the next read would not see it.
        """
        if time.time_ns() - verified.st_ctime_ns < _SETTLED_NS:
            return
        with self._remembered_lock:
            self._remembered[key] = _identity(verified)
            self._remembered.move_to_end(key)
            while len(self._remembered) > _REMEMBERED_MAX:
                self._remembered.popitem(last=False)

    def _forget(self, key: tuple[str, str, int]) -> None:
        with self._remembered_lock:
            self._remembered.pop(key, None)

    @staticmethod
    def _staging_writer(staged: BinaryIO) -> Callable[[bytes], object]:
        """``staged.write``, a failure of which is staging's, not the snapshot's."""

        def write(chunk: bytes) -> object:
            try:
                return staged.write(chunk)
            except OSError as error:
                raise ExactReadStagingError(
                    "exact-version staging write failed"
                ) from error

        return write

    def _staging_file(self) -> BinaryIO:
        """An unnamed temporary file in the daemon's private staging directory."""
        directory = self.staging_dir
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            info = os.lstat(directory)
            # A symlink planted here would put verified copies wherever it
            # pointed; lstat sees the link itself, so it is refused.
            if not stat.S_ISDIR(info.st_mode):
                raise ExactReadStagingError(
                    "exact-version staging directory is not a directory"
                )
            if stat.S_IMODE(info.st_mode) & 0o077:
                os.chmod(directory, 0o700)
            return tempfile.TemporaryFile(dir=directory)
        except OSError as error:
            raise ExactReadStagingError(
                "exact-version staging is unavailable"
            ) from error

    def _verified_snapshot(
        self,
        version: Mapping[str, Any],
        *,
        capture_bytes: bool,
    ) -> tuple[int, str, bytes | None]:
        expected_checksum, expected_size = self._expected_identity(version)
        actual_size, actual_checksum, body = self._read_snapshot(
            version,
            capture_bytes=capture_bytes,
        )
        if actual_size != expected_size:
            raise DeliveryValidationError(
                "completion Artifact size verification failed"
            )
        if actual_checksum != expected_checksum:
            raise DeliveryValidationError(
                "completion Artifact checksum verification failed"
            )
        return actual_size, actual_checksum, body

    @staticmethod
    def _expected_identity(version: Mapping[str, Any]) -> tuple[str, int]:
        expected_checksum = version.get("checksum")
        if not isinstance(expected_checksum, str) or not _SHA256.fullmatch(
            expected_checksum
        ):
            raise DeliveryValidationError(
                "completion Artifact has no valid recorded checksum"
            )
        expected_size = version.get("size_bytes")
        if (
            isinstance(expected_size, bool)
            or not isinstance(expected_size, int)
            or expected_size < 0
        ):
            raise DeliveryValidationError(
                "completion Artifact has no valid recorded size"
            )
        return expected_checksum, expected_size

    def _snapshot_path(self, version: Mapping[str, Any]) -> Path:
        raw_path = version.get("snapshot_path")
        if not isinstance(raw_path, str) or not raw_path:
            raise DeliveryValidationError(
                "completion Artifact has no immutable snapshot"
            )
        try:
            path = Path(raw_path).expanduser().resolve(strict=True)
        except (OSError, RuntimeError, ValueError) as error:
            # RuntimeError: a symlink loop on Python < 3.13; ValueError: a NUL.
            raise DeliveryValidationError(
                "completion Artifact snapshot is unavailable"
            ) from error
        if not any(path.is_relative_to(root) for root in self.snapshot_roots):
            raise DeliveryValidationError(
                "completion Artifact snapshot is outside trusted storage"
            )
        return path

    def _read_snapshot(
        self,
        version: Mapping[str, Any],
        *,
        capture_bytes: bool,
    ) -> tuple[int, str, bytes | None]:
        path = self._snapshot_path(version)
        descriptor: int | None = None
        try:
            descriptor = os.open(path, _SNAPSHOT_OPEN_FLAGS)
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise DeliveryValidationError(
                    "completion Artifact snapshot is not a regular file"
                )
            chunks: list[bytes] | None = [] if capture_bytes else None
            size, checksum = self._digest_descriptor(
                descriptor,
                before,
                chunks.append if chunks is not None else None,
                limit=None,
            )
            return (
                size,
                checksum,
                b"".join(chunks) if chunks is not None else None,
            )
        except DeliveryValidationError:
            raise
        except OSError as error:
            raise DeliveryValidationError(
                "completion Artifact snapshot is unavailable"
            ) from error
        finally:
            if descriptor is not None:
                os.close(descriptor)

    @staticmethod
    def _digest_descriptor(
        descriptor: int,
        before: os.stat_result,
        sink: Callable[[bytes], object] | None,
        *,
        limit: int | None,
    ) -> tuple[int, str]:
        """Hash (and hand on) at most ``limit`` bytes of one open snapshot.

        The descriptor's identity must be the same after the read as before
        it, and the bytes read must be all it holds: a rewrite in place that
        restored the mtime still moves the ctime.
        """
        digest = hashlib.sha256()
        size = 0
        while limit is None or size < limit:
            want = _CHUNK_BYTES if limit is None else min(_CHUNK_BYTES, limit - size)
            chunk = os.read(descriptor, want)
            if not chunk:
                break
            size += len(chunk)
            digest.update(chunk)
            if sink is not None:
                sink(chunk)
        after = os.fstat(descriptor)
        if (
            before.st_dev != after.st_dev
            or before.st_ino != after.st_ino
            or before.st_size != after.st_size
            or before.st_mtime_ns != after.st_mtime_ns
            or before.st_ctime_ns != after.st_ctime_ns
            or size != after.st_size
        ):
            raise DeliveryValidationError(
                "completion Artifact snapshot changed during verification"
            )
        return size, digest.hexdigest()

    @staticmethod
    def _version_id(candidate: str | Mapping[str, Any]) -> str:
        if isinstance(candidate, str):
            value: Any = candidate
        elif isinstance(candidate, Mapping):
            value = candidate.get("version_id") or candidate.get("latest_version_id")
        else:
            value = None
        if not isinstance(value, str) or not value:
            raise DeliveryValidationError(
                "completion Artifact is missing an exact version id"
            )
        return value

    @staticmethod
    def _required_text(name: str, value: Any) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{name} must be a non-empty string")
        return value


__all__ = [
    "EXACT_READ_STAGING_DIR",
    "CompletionDeliveryService",
    "CompletionDeliveryStore",
    "DeliveryValidationError",
    "ExactReadStagingError",
    "VerifiedDeliveryManifest",
    "VerifiedSnapshot",
]
