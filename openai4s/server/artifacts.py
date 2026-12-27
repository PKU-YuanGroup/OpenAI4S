"""Versioned workspace artifact capture for persistent scientific sessions."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import mimetypes
import os
import platform as _pf
import re
import stat
import subprocess
import sys
import threading
import time
import uuid
import weakref
from collections.abc import Container, Iterable, Mapping
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator, Protocol

from openai4s.artifact_paths import (
    AUTO_FIGURE_DIR,
    artifact_role,
    harvest_root_name,
    ignored_artifact_path,
)
from openai4s.artifact_restore import (
    ArtifactRestoreDenied,
    ArtifactRestoreRefused,
    ArtifactRestoreService,
    ArtifactSnapshotTooLarge,
    backfill_version_snapshot,
    snapshot_file_name,
    trusted_snapshot_roots,
)
from openai4s.execution import CaptureResult
from openai4s.execution.dependencies import BACKGROUND_KERNEL_ID
from openai4s.host.run_evidence import RUN_EVIDENCE, RunEvidence, run_evidence
from openai4s.security.fsprobe import (
    lstat_is_symlink,
    open_file_nofollow,
    open_folder_nofollow,
    unlink_file_nofollow,
    write_file_nofollow,
)
from openai4s.server import compute_tasks
from openai4s.server.errors import record_diagnostic
from openai4s.storage.artifacts import (
    LEGACY_PYTHON_KERNEL_MODES,
    PAGE_PREVIEW_SUFFIX,
    ArtifactDeliveryReferenceError,
    page_preview_path,
)

_EMBEDDED_IMAGE_TYPES = frozenset(
    {"image/gif", "image/jpeg", "image/png", "image/webp"}
)
_MAX_EMBEDDED_FIGURE_BYTES = 8 * 1024 * 1024
#: NV-02: raw image bytes one promoted Markdown document embeds in total.
_MAX_EMBEDDED_FIGURES_TOTAL_BYTES = 8 * 1024 * 1024
_MAX_ARTIFACT_RECEIPTS = 512
# WSL's ext4/VHD metadata can report the same ctime tick immediately after a
# same-length rewrite whose mtime was restored. Where that happens, hash bounded
# files so that common text/tabular outputs cannot disappear from provenance
# merely because the metadata cache has not advanced yet. Large scientific
# inputs retain the constant-I/O metadata path; capture must not reread
# multi-gigabyte datasets before and after every Cell.
_MAX_WORKSPACE_FINGERPRINT_BYTES = 8 * 1024 * 1024
#: Force the digest on (for a filesystem with coarse timestamps we have not
#: named) or off (for a workspace where the read cost outweighs the risk).
CONTENT_FINGERPRINT_ENV = "OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT"
#: P0-3: the repository's capture classification, carried from
#: ``register_file`` to the Notebook binder inside ``CaptureResult.artifacts``
#: only. Persisted step output and the promote response never carry them.
CAPTURE_INTERNAL_KEYS = ("capture_kind", "version_created")
EventSink = Callable[[dict[str, Any]], None]
Broadcast = Callable[[str, dict[str, Any]], None]


@lru_cache(maxsize=1)
def _metadata_ctime_can_lag() -> bool:
    """True on WSL, whose ext4-on-VHD can defer a ctime update within one tick.

    Cached because the answer must not vary inside a process: the ``before``
    and ``after`` fingerprints of an unchanged file have to compare equal, and
    a probe that flipped mid-Cell would report every bounded file as changed.
    `sys.platform` rather than `platform.system()`, for the reason
    `platform_support` gives: mixing the two vocabularies is how a check
    silently stops matching.
    """

    if not sys.platform.startswith("linux"):
        return False
    try:
        with open("/proc/sys/kernel/osrelease", "rb") as handle:
            return b"microsoft" in handle.read(256).lower()
    except OSError:
        return False


@lru_cache(maxsize=1)
def _mount_table() -> tuple[tuple[str, str], ...]:
    """``(mount point, fstype)`` pairs, longest mount point first (Linux)."""

    if not sys.platform.startswith("linux"):
        return ()
    entries: list[tuple[str, str]] = []
    try:
        with open("/proc/mounts", encoding="utf-8") as mounts:
            for line in mounts:
                fields = line.split(" ")
                if len(fields) > 2:
                    point = re.sub(
                        r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[1]
                    )
                    entries.append((point, fields[2]))
    except OSError:
        return ()
    return tuple(sorted(entries, key=lambda item: len(item[0]), reverse=True))


def _on_overlay(path: Path) -> bool:
    """Whether ``path`` itself lives on overlayfs, by its own mount.

    Container workspaces can be overlayfs, where some layers keep the original
    ctime when a same-size file is rewritten and its utime restored. Only the
    mount holding the file matters: an overlay root elsewhere (the shipped
    image keeps workspaces on its /data volume) must not make every snapshot
    hash every file.
    """

    text = str(path)
    for point, fstype in _mount_table():
        if text == point or text.startswith(point.rstrip("/") + "/"):
            return fstype == "overlay"
    return False


#: Filesystems whose ctime only the kernel sets, by the names /proc/mounts and
#: macOS mount(8) print: a same-size rewrite whose mtime is put back still
#: moves it, so (device, inode, size, mtime, ctime) can key a cached digest.
#: Absent on purpose: FAT and exFAT (macOS reports their mtime as the ctime, so
#: one ``os.utime`` restores both), network, FUSE and overlay mounts, and every
#: filesystem nobody has checked.
_KERNEL_CTIME_FSTYPES = {
    "linux": frozenset(
        {"ext2", "ext3", "ext4", "xfs", "btrfs", "tmpfs", "zfs", "f2fs"}
    ),
    "darwin": frozenset({"apfs", "hfs"}),
}
#: mount(8) by absolute path: no shell and no PATH lookup.
_DARWIN_MOUNT = "/sbin/mount"
#: ``<device> on <mount point> (<fstype>[, <option>...])``. The device and the
#: mount point may hold spaces: the point starts at the first `` on /`` and
#: ends where the last parenthesis opens.
_DARWIN_MOUNT_LINE = re.compile(r"^.+? on (/.*) \(([^,()]+)(?:, [^()]*)?\)$")


def _parse_darwin_mounts(listing: str) -> tuple[tuple[str, str], ...]:
    """``(mount point, fstype)`` pairs from macOS mount(8), longest point first.

    A line without that shape is skipped, so it classifies nothing.
    """

    entries = []
    for line in listing.splitlines():
        found = _DARWIN_MOUNT_LINE.match(line)
        if found is not None:
            entries.append((found.group(1), found.group(2)))
    return tuple(sorted(entries, key=lambda item: len(item[0]), reverse=True))


@lru_cache(maxsize=1)
def _darwin_mount_table() -> tuple[tuple[str, str], ...]:
    """``(mount point, fstype)`` pairs, longest mount point first (macOS).

    macOS has no /proc/mounts. Read once per process, like the Linux table; a
    missing, failing or slow mount(8) is an empty table, which classifies
    nothing.
    """

    if sys.platform != "darwin":
        return ()
    try:
        listing = subprocess.run(  # noqa: S603 - fixed argv, absolute binary
            [_DARWIN_MOUNT],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=5,
            check=True,
            # Nothing the daemon holds in its environment is this tool's business.
            env={"PATH": "/usr/bin:/bin"},
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return ()
    return _parse_darwin_mounts(os.fsdecode(listing))


def _platform_mounts() -> tuple[tuple[tuple[str, str], ...], frozenset[str]]:
    """This platform's mount table, and the fstypes in it with a kernel ctime."""

    if sys.platform.startswith("linux"):
        return _mount_table(), _KERNEL_CTIME_FSTYPES["linux"]
    if sys.platform == "darwin":
        return _darwin_mount_table(), _KERNEL_CTIME_FSTYPES["darwin"]
    return (), frozenset()


def _mount_holding(
    path: str, table: tuple[tuple[str, str], ...]
) -> tuple[str, str] | None:
    """The entry for the mount ``path`` is on: the longest mount point holding
    it and, of mounts stacked on that point, the last listed (the visible one).
    """

    found: tuple[str, str] | None = None
    for point, fstype in table:
        if found is not None and len(point) < len(found[0]):
            break
        if path == point or path.startswith(point.rstrip("/") + "/"):
            found = (point, fstype)
    return found


def ctime_is_kernel_owned(path: str, device: int) -> bool:
    """Whether a file's ctime is a change time that only the kernel sets.

    ``path`` is the file's real path and ``device`` its ``st_dev``. True only on
    Linux or macOS, when the mount holding ``path`` has a type named above and
    is the file's own filesystem: its mount point has the file's device. So a
    table read before a volume was mounted, or a path spelled otherwise than
    the table spells it, finds a mount on another device and answers False
    instead of the parent mount's type. Another platform, an unlisted type and
    a failed lookup are False as well. One case is left: another filesystem
    mounted later on a point the table already lists reads as the listed type;
    ``OPENAI4S_ARTIFACT_CONTENT_FINGERPRINT=1`` hashes every read there.
    """

    table, kernel_owned = _platform_mounts()
    mount = _mount_holding(path, table)
    if mount is None or mount[1] not in kernel_owned:
        return False
    try:
        return os.stat(mount[0]).st_dev == device
    except (OSError, ValueError):
        return False


_ARTIFACT_WRITER_LOCKS: dict[str, threading.RLock] = {}
_ARTIFACT_WRITER_LOCKS_GUARD = threading.Lock()


def _shared_artifact_writer_lock(data_dir: Path) -> threading.RLock:
    """Return the one in-process writer lock for a canonical data directory."""

    key = str(Path(data_dir).expanduser().resolve())
    with _ARTIFACT_WRITER_LOCKS_GUARD:
        lock = _ARTIFACT_WRITER_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _ARTIFACT_WRITER_LOCKS[key] = lock
        return lock


_TEXT_EDIT_EXT = (
    ".txt",
    ".log",
    ".md",
    ".markdown",
    ".csv",
    ".tsv",
    ".json",
    ".py",
    ".js",
    ".ts",
    ".fasta",
    ".fa",
    ".nwk",
    ".treefile",
    ".xml",
    ".yaml",
    ".yml",
    ".sh",
    ".r",
    ".tex",
    ".html",
    ".htm",
    ".css",
)
_BINARY_EXT = (
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".svg",
    ".pdf",
    ".pdb",
    ".cif",
    ".mol",
    ".mol2",
    ".sdf",
    ".xyz",
    ".gz",
    ".gzip",
    ".tgz",
    ".xlsx",
)
#: ART-11: gzip is gzip by its magic number, whatever the file is called. A
#: ``.csv`` holding ``gzip -c`` output was typed ``text/csv``, and its bytes were
#: decoded as a table in the viewer and its thumbnail.
_GZIP_MAGIC = b"\x1f\x8b"


def _content_type_for_bytes(declared: str, head: bytes) -> str:
    return "application/gzip" if head.startswith(_GZIP_MAGIC) else declared


def _file_head(path: Path, size: int = 2) -> bytes:
    try:
        with path.open("rb") as handle:
            return handle.read(size)
    except OSError:
        return b""


class ArtifactOperationError(Exception):
    """An artifact mutation that the HTTP layer can map to a response."""

    def __init__(self, code: int, message: str, error_code: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.error_code = error_code


class ArtifactSession(Protocol):
    root_frame_id: str
    project_id: str
    workspace: Path


WorkspaceFileState = tuple[int, int, int, int, int, str | None]
WorkspaceSnapshot = dict[str, WorkspaceFileState]


#: Where results were computed: one entry for each call to another machine.
_Remote = list[dict[str, Any]]


class _Baseline(dict[str, WorkspaceFileState]):
    """A snapshot that a run is compared with when it is over.

    ``collected`` is what the run must not take for its own work: files of a
    remote job that somebody else brought in meanwhile and registers, each with the
    identity it had then. It is ``None`` once that has failed.

    Whatever else changed may be the work of another run that was under way in the
    same workspace. ``alone`` says that there was none. ``left`` has the files that
    another one surely wrote before it ended: the identity of a file then, and where
    that run had its results computed.

    ``evidence`` is what is known of this run. Once it is ``over``, ``lists`` has the
    files that it puts on the list, and ``wrote`` the ones that it surely wrote.

    A ``background`` run can go on for hours. ``looking`` is held while any run looks
    through the workspace, when it begins and when it is over: until it has done so,
    nobody can tell which files it is going to list.
    """

    __slots__ = (
        "__weakref__",
        "alone",
        "background",
        "collected",
        "evidence",
        "left",
        "lists",
        "looking",
        "over",
        "started",
        "workspace",
        "wrote",
    )

    def __init__(self, workspace: str, *, background: bool = False) -> None:
        super().__init__()
        self.workspace = workspace
        self.background = background
        self.looking = threading.Lock()
        self.collected: dict[str, WorkspaceFileState | None] = {}
        self.started = time.time()
        self.alone = True
        self.over = False
        self.left: dict[str, dict[WorkspaceFileState, _Remote]] = {}
        self.evidence: RunEvidence | None = None
        self.lists: set[str] = set()
        self.wrote: set[str] = set()

    @property
    def remote(self) -> _Remote:
        """What the run had computed on other machines by now."""
        return list(self.evidence.remote) if self.evidence is not None else []


def keep_run_evidence(before: WorkspaceSnapshot, evidence: RunEvidence | None) -> None:
    """Keep what is known of a run with its baseline, for the capture of its files."""
    if isinstance(before, _Baseline):
        before.evidence = evidence


def take_run_evidence(before: WorkspaceSnapshot, result: object) -> None:
    """Do so when the evidence came with the run's result, and take it off that."""
    keep_run_evidence(before, run_evidence(result))
    if isinstance(result, dict):
        result.pop(RUN_EVIDENCE, None)


def give_up_on_run(before: WorkspaceSnapshot) -> None:
    """Say that a run is over whose files nobody is going to look for."""
    if isinstance(before, _Baseline):
        before.over = True


@dataclass(frozen=True)
class PromotionTarget:
    """A minimal ArtifactSession for REST-time cell promotion.

    Promoting a cell happens outside any live kernel session, so the gateway
    supplies just the three fields ``register_file`` needs rather than reviving
    a full SessionState.
    """

    root_frame_id: str
    project_id: str
    workspace: Path


class _FigureNotEmbedded(Exception):
    """Why a promoted Cell's figure stays a pointer; the text says so."""


@dataclass(frozen=True)
class FrozenCaptureSnapshot:
    """A fully-written immutable snapshot verified before SQLite sees it."""

    path: Path
    size_bytes: int
    checksum: str


@dataclass(frozen=True)
class _DelegatedCaptureToken:
    """Workspace baseline held across one delegated Code Cell."""

    before: WorkspaceSnapshot


@dataclass(frozen=True)
class _DelegatedCaptureClaim:
    """Exact live-file identity already captured under a child frame."""

    fingerprint: WorkspaceFileState
    failed: bool = False


def _secure_upload_directory_flags() -> int:
    """Flags required to pin one upload directory without following aliases."""

    nofollow = getattr(os, "O_NOFOLLOW", 0)
    directory = getattr(os, "O_DIRECTORY", 0)
    if os.name != "posix" or not nofollow or not directory:
        raise RuntimeError("secure Artifact writes are unavailable on this platform")
    return (
        os.O_RDONLY
        | nofollow
        | directory
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )


def _require_secure_upload_dirfd() -> None:
    """Fail closed when Python cannot express the required POSIX operations."""

    required = (os.open, os.stat, os.mkdir, os.unlink, os.rename, os.readlink)
    if any(operation not in os.supports_dir_fd for operation in required):
        raise RuntimeError("secure Artifact writes are unavailable on this platform")
    _secure_upload_directory_flags()


def _upload_inode(metadata: os.stat_result) -> tuple[int, int]:
    return (int(metadata.st_dev), int(metadata.st_ino))


class _PinnedUploadDirectory:
    """One no-follow directory chain retained for an upload transaction.

    The kernel may rename a workspace directory or replace its pathname with a
    symlink while the daemon is staging an edit. All live-file operations use
    this descriptor, so such a swap cannot redirect a write. ``assert_current``
    additionally detects when the recorded workspace pathname no longer names
    this inode, allowing the transaction to roll back instead of committing a
    live path whose bytes landed in a detached directory.
    """

    def __init__(
        self,
        descriptor: int,
        *,
        root: Path,
        parts: tuple[str, ...],
    ) -> None:
        self.fd = descriptor
        self.root = root
        self.parts = parts
        self.path = root.joinpath(*parts)
        metadata = os.fstat(descriptor)
        if not stat.S_ISDIR(metadata.st_mode):
            raise OSError("Artifact upload parent is not a directory")
        self.identity = _upload_inode(metadata)

    def __enter__(self) -> "_PinnedUploadDirectory":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    @staticmethod
    def _component(name: str) -> str:
        if (
            not isinstance(name, str)
            or not name
            or name in {".", ".."}
            or "\x00" in name
            or os.sep in name
            or (os.altsep is not None and os.altsep in name)
        ):
            raise OSError("Artifact upload path component is invalid")
        return name

    @classmethod
    def open_under(
        cls,
        root: Path,
        parts: tuple[str, ...],
        *,
        create: bool,
    ) -> "_PinnedUploadDirectory":
        """Open a parent from a trusted root, never following a child link."""

        _require_secure_upload_dirfd()
        root = Path(root)
        clean = tuple(cls._component(part) for part in parts)
        before = os.stat(root, follow_symlinks=False)
        descriptor = os.open(root, _secure_upload_directory_flags())
        try:
            opened = os.fstat(descriptor)
            if not stat.S_ISDIR(opened.st_mode) or _upload_inode(
                before
            ) != _upload_inode(opened):
                raise OSError("Artifact workspace root changed during secure open")
            for part in clean:
                try:
                    child = os.open(
                        part,
                        _secure_upload_directory_flags(),
                        dir_fd=descriptor,
                    )
                except FileNotFoundError:
                    if not create:
                        raise
                    try:
                        os.mkdir(part, 0o777, dir_fd=descriptor)
                    except FileExistsError:
                        pass
                    child = os.open(
                        part,
                        _secure_upload_directory_flags(),
                        dir_fd=descriptor,
                    )
                try:
                    metadata = os.fstat(child)
                    if not stat.S_ISDIR(metadata.st_mode):
                        raise OSError("Artifact upload parent is not a directory")
                except BaseException:
                    os.close(child)
                    raise
                os.close(descriptor)
                descriptor = child
            return cls(descriptor, root=root, parts=clean)
        except BaseException:
            os.close(descriptor)
            raise

    def assert_current(self) -> None:
        """Require the workspace pathname to still identify this directory."""

        with self.open_under(self.root, self.parts, create=False) as current:
            if current.identity != self.identity:
                raise OSError("Artifact upload parent changed during transaction")

    def _name_for(self, path: Path) -> str:
        if path.parent != self.path:
            raise OSError("Artifact transaction path changed parent")
        return self._component(path.name)

    def lstat(self, path: Path) -> os.stat_result:
        return os.stat(self._name_for(path), dir_fd=self.fd, follow_symlinks=False)

    def exists(self, path: Path) -> bool:
        try:
            self.lstat(path)
            return True
        except FileNotFoundError:
            return False

    def readlink(self, path: Path) -> str:
        return os.readlink(self._name_for(path), dir_fd=self.fd)

    def open_read(self, path: Path) -> int:
        return os.open(
            self._name_for(path),
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0),
            dir_fd=self.fd,
        )

    def create_exclusive(self, path: Path, mode: int = 0o600) -> int:
        return os.open(
            self._name_for(path),
            os.O_RDWR
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0),
            mode,
            dir_fd=self.fd,
        )

    def replace(self, source: Path, destination: Path) -> None:
        # POSIX ``rename`` replaces an existing non-directory destination and
        # is the dirfd-capable primitive whose support was checked above.
        os.rename(
            self._name_for(source),
            self._name_for(destination),
            src_dir_fd=self.fd,
            dst_dir_fd=self.fd,
        )

    def unlink(self, path: Path, *, missing_ok: bool = False) -> None:
        try:
            os.unlink(self._name_for(path), dir_fd=self.fd)
        except FileNotFoundError:
            if not missing_ok:
                raise

    def fsync(self) -> None:
        os.fsync(self.fd)


def _upload_file_state(metadata: os.stat_result) -> tuple[int, int, int, int, int, int]:
    """Fields that must remain stable while exact Artifact bytes are read."""

    return (
        int(metadata.st_dev),
        int(metadata.st_ino),
        int(metadata.st_size),
        int(metadata.st_mtime_ns),
        int(metadata.st_ctime_ns),
        int(metadata.st_nlink),
    )


class _PinnedUploadFile:
    """A regular file descriptor kept bound to one name in a pinned parent.

    Opening with ``O_NOFOLLOW`` is not enough: another workspace writer can
    rename the final component immediately after ``open`` and leave the daemon
    hashing a detached inode.  Every verification therefore brackets the read
    with ``fstat``, then requires a no-follow ``lstat`` of the current name to
    be the same inode with the same mutable metadata.  The descriptor remains
    open across publication so the post-rename target can be proved to be the
    exact staged inode rather than merely another file with equal bytes.
    """

    def __init__(
        self,
        descriptor: int,
        *,
        directory: _PinnedUploadDirectory,
        path: Path,
    ) -> None:
        self.fd = descriptor
        self.directory = directory
        self.path = path

    def __enter__(self) -> "_PinnedUploadFile":
        return self

    def __exit__(self, *_args: Any) -> None:
        self.close()

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    @classmethod
    def open_existing(
        cls, directory: _PinnedUploadDirectory, path: Path
    ) -> "_PinnedUploadFile":
        return cls(directory.open_read(path), directory=directory, path=path)

    @classmethod
    def create(
        cls, directory: _PinnedUploadDirectory, path: Path
    ) -> "_PinnedUploadFile":
        return cls(directory.create_exclusive(path), directory=directory, path=path)

    def write(self, data: bytes) -> None:
        view = memoryview(data)
        while view:
            written = os.write(self.fd, view)
            if written <= 0:  # pragma: no cover - OS write contract
                raise OSError("upload stage write made no progress")
            view = view[written:]
        os.fsync(self.fd)

    def verified_bytes(
        self,
        *,
        named_as: Path | None = None,
        size_bytes: int | None = None,
        checksum: str | None = None,
    ) -> bytes:
        """Read stable bytes and prove the requested name still owns this fd."""

        before = os.fstat(self.fd)
        if not stat.S_ISREG(before.st_mode) or int(before.st_nlink) != 1:
            raise OSError("exact Artifact target is not a private regular file")
        os.lseek(self.fd, 0, os.SEEK_SET)
        chunks: list[bytes] = []
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(self.fd, 1024 * 1024)
            if not chunk:
                break
            chunks.append(chunk)
            digest.update(chunk)
            total += len(chunk)
        after = os.fstat(self.fd)
        if _upload_file_state(before) != _upload_file_state(after) or total != int(
            after.st_size
        ):
            raise OSError("exact Artifact target changed while it was read")
        named = self.directory.lstat(named_as or self.path)
        if not os.path.samestat(after, named) or _upload_file_state(
            after
        ) != _upload_file_state(named):
            raise OSError("exact Artifact target name changed during verification")
        actual_checksum = digest.hexdigest()
        if size_bytes is not None and total != size_bytes:
            raise OSError("exact Artifact target size does not match")
        if checksum is not None and actual_checksum != checksum:
            raise OSError("exact Artifact target checksum does not match")
        return b"".join(chunks)


@dataclass
class _PinnedVersionStage:
    """Pending immutable snapshot held through rename and SQLite commit."""

    path: Path
    directory: _PinnedUploadDirectory
    file: _PinnedUploadFile

    def close(self) -> None:
        self.file.close()
        self.directory.close()


def _remote_receipt_input_versions(source: Mapping[str, Any]) -> list[str]:
    """Validate the ordered lineage identities in one Stage 11 receipt."""

    if source.get("kind") != "remote_compute":
        return []
    raw = source.get("input_versions")
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ArtifactOperationError(
            500, "Host Artifact receipt lineage evidence is invalid"
        )
    versions: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item:
            raise ArtifactOperationError(
                500, "Host Artifact receipt lineage evidence is invalid"
            )
        if item not in versions:
            versions.append(item)
    return versions


def artifact_receipt_map(
    receipts: Iterable[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Validate Host-owned evidence without folding duplicate filenames.

    A directory snapshot can prove only the final bytes at one filename.  Two
    receipts for that filename therefore cannot both be consumed exactly once,
    even when their digests happen to match.  Reject the whole set before any
    Artifact row or event is published instead of letting a dict comprehension
    silently turn two Host calls into one provenance claim.
    """

    validated: dict[str, dict[str, Any]] = {}
    for index, raw in enumerate(receipts):
        if index >= _MAX_ARTIFACT_RECEIPTS or not isinstance(raw, Mapping):
            raise ArtifactOperationError(
                500, "Host Artifact receipt evidence is invalid"
            )
        filename = raw.get("filename")
        checksum = raw.get("checksum")
        source = raw.get("source")
        if (
            not isinstance(filename, str)
            or not filename
            or len(filename) > 4096
            or not isinstance(checksum, str)
            or re.fullmatch(r"[0-9a-fA-F]{64}", checksum) is None
            or not isinstance(source, Mapping)
        ):
            raise ArtifactOperationError(
                500, "Host Artifact receipt evidence is invalid"
            )
        if filename in validated:
            raise ArtifactOperationError(
                500, "Host Artifact receipt filename was claimed more than once"
            )
        normalized_source = dict(source)
        if normalized_source.get("kind") == "remote_compute":
            normalized_source["input_versions"] = _remote_receipt_input_versions(
                normalized_source
            )
        item = dict(raw)
        item["checksum"] = checksum.lower()
        item["source"] = normalized_source
        validated[filename] = item
    return validated


def _take_delegated_artifact_receipts(result: object) -> dict[str, dict[str, Any]]:
    if not isinstance(result, dict):
        return {}
    raw = result.pop("_openai4s_artifact_receipts", None)
    if raw is None:
        return {}
    if not isinstance(raw, list):
        raise ArtifactOperationError(500, "Host Artifact receipt evidence is invalid")
    return artifact_receipt_map(raw)


class DelegatedCellCaptureHooks:
    """Bridge a child Agent's Cell boundary to the Web Artifact manager.

    The Agent runtime deliberately knows only the two duck-typed calls.  Frame,
    workspace, durable capture, and parent-sweep reconciliation stay in the
    server-owned Artifact service.
    """

    def __init__(
        self,
        manager: "ArtifactManager",
        session: ArtifactSession,
        producer_frame_id: str,
        emit: EventSink,
    ) -> None:
        self._manager = manager
        self._session = session
        self._producer_frame_id = producer_frame_id
        self._emit = emit

    def before(self, _action: object) -> _DelegatedCaptureToken:
        self._manager.protect_latest(self._session)
        return _DelegatedCaptureToken(self._manager.snapshot(self._session.workspace))

    def after(
        self,
        action: object,
        token: _DelegatedCaptureToken,
        result: dict[str, Any] | None,
    ) -> None:
        language = str(getattr(action, "language", None) or "python")
        producing_cell_id = None
        if isinstance(result, dict) and result.get("id"):
            producing_cell_id = str(result["id"])
        take_run_evidence(token.before, result)
        artifact_receipts = self._validated_receipts_or_claim(token, result)
        self._capture(
            token,
            language=language,
            producing_cell_id=producing_cell_id,
            artifact_receipts=artifact_receipts,
        )

    def before_native(self, action: object) -> _DelegatedCaptureToken:
        """Open the same exact boundary for one writing native Tool call."""

        return self.before(action)

    def after_native(
        self,
        _action: object,
        token: _DelegatedCaptureToken,
        result: object,
    ) -> None:
        """Capture a native write under the child frame, never its parent."""

        self._capture(
            token,
            language="native",
            producing_cell_id=None,
            artifact_receipts=self._validated_receipts_or_claim(token, result),
        )

    def after_native_with_receipts(
        self,
        _action: object,
        token: _DelegatedCaptureToken,
        _result: object,
        receipts: list[dict[str, Any]],
    ) -> None:
        """Capture Host-owned evidence without changing the legacy hook shape."""

        receipt_result = {"_openai4s_artifact_receipts": list(receipts)}
        self._capture(
            token,
            language="native",
            producing_cell_id=None,
            artifact_receipts=self._validated_receipts_or_claim(token, receipt_result),
        )

    def _validated_receipts_or_claim(
        self,
        token: _DelegatedCaptureToken,
        result: object,
    ) -> dict[str, dict[str, Any]]:
        """Keep invalid child evidence from being laundered by its parent."""

        try:
            return _take_delegated_artifact_receipts(result)
        except BaseException:
            self._manager.claim_delegated_changes(
                self._session.workspace, token.before, failed=True
            )
            raise

    def _capture(
        self,
        token: _DelegatedCaptureToken,
        *,
        language: str,
        producing_cell_id: str | None,
        artifact_receipts: Mapping[str, Mapping[str, Any]],
    ) -> None:
        try:
            capture = self._manager.capture(
                self._session,
                0,
                producing_cell_id,
                token.before,
                self._emit,
                language=language,
                producer_frame_id=self._producer_frame_id,
                artifact_receipts=artifact_receipts,
            )
        except BaseException:
            # The child write happened but could not be durably attributed.
            # Mark the exact unchanged files so the parent's outer sweep fails
            # closed instead of laundering them into parent provenance.
            self._manager.claim_delegated_changes(
                self._session.workspace, token.before, failed=True
            )
            raise
        self._manager.claim_delegated_artifacts(
            capture.artifacts,
            workspace=self._session.workspace,
        )


def _md_fence(body: str) -> str:
    """A backtick fence guaranteed longer than any backtick run in ``body``."""
    longest = max((len(run) for run in re.findall(r"`+", body)), default=0)
    return "`" * max(3, longest + 1)


def _write_confined_text(workspace: Path, relative: Path, content: str) -> Path:
    """Write under ``workspace`` without following a symlink.

    R1-ART-25: the text goes to a new file in the held folder, renamed over
    the name, so a name a Cell made a hard link to another file is replaced
    rather than truncated and written through.
    """
    root = workspace.expanduser().resolve()
    directory = root / relative.parent
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise OSError("artifact directory must not be a symlink")
    resolved_directory = directory.resolve(strict=True)
    resolved_directory.relative_to(root)
    target = resolved_directory / relative.name
    if target.is_symlink():
        raise OSError("artifact target must not be a symlink")
    target.resolve(strict=False).relative_to(root)
    write_file_nofollow(
        root,
        (*resolved_directory.relative_to(root).parts, relative.name),
        content.encode("utf-8"),
        mode=0o600,
    )
    if target.is_symlink() or not target.resolve(strict=True).is_relative_to(root):
        raise OSError("artifact target escaped its workspace")
    return target


#: Kernel protocol modes (``Kernel.mode``) that older supervisors persisted as
#: a Python generation's ``runtime``. They name the worker's host facade, not
#: a language. One definition, shared with the Store's read of rows those
#: supervisors' captures already froze.
_LEGACY_PYTHON_KERNEL_MODES = LEGACY_PYTHON_KERNEL_MODES


def _remote_generation(environment: dict[str, Any]) -> bool:
    """Whether a generation's worker ran outside this daemon's machine.

    New rows say so explicitly. Rows written before that are recognised by the
    cluster lease key the gateway gives a remote kernel
    (``("cluster", workload_id, epoch)``), the same test its execution-plane
    check uses.
    """
    if environment.get("execution_plane") == "remote":
        return True
    key = environment.get("key")
    return bool(
        isinstance(key, (list, tuple)) and len(key) >= 1 and key[0] == "cluster"
    )


def _same_interpreter(interpreter: Any, has_generation: bool = False) -> bool:
    """True when the kernel ran in this very process's interpreter.

    Only then may this process's own version strings be attributed to it.

    A *missing* interpreter is the daemon fallback only when there is no
    generation on record. With a generation but no interpreter — a legacy or
    imported one — the runtime is unknown, and stamping the daemon's Python
    version and implementation onto it is the same confidently-wrong provenance
    the package-list path already refuses. So a missing interpreter matches
    only in the no-generation case.
    """
    if not interpreter:
        return not has_generation
    # Same executable *and* same environment. A virtualenv's bin/python is a
    # symlink to the base python, so a resolved-executable match alone would
    # stamp the daemon's version/implementation onto a different environment.
    from openai4s.kernel.preinstall import _is_this_interpreter

    try:
        return _is_this_interpreter(str(interpreter))
    except OSError:
        return False


class ArtifactManager:
    #: A generation ends when its kernel does, so this cannot grow without
    #: bound in practice. The ceiling is a backstop against a session that
    #: restarts its kernel thousands of times, not a tuning knob.
    _FREEZE_CACHE_MAX = 256
    _DELEGATED_CLAIM_MAX = 10_000

    def __init__(
        self,
        *,
        data_dir: Path,
        store: Any,
        workspace_for: Callable[[str], Path],
        broadcast: Callable[[str, dict], None],
        guess_content_type: Callable[[str], str],
        checksum: Callable[[Path], str],
        trusted_delivery: bool = False,
        recover_uploads: bool = True,
        allow_external_workspace_root: bool = False,
    ) -> None:
        self.data_dir = data_dir
        self.store = store
        self.workspace_for = workspace_for
        self.broadcast = broadcast
        self.guess_content_type = guess_content_type
        self.checksum = checksum
        # Rollout is explicitly opt-in.  The flag-off path below remains the
        # pre-Stage-1 record-then-backfill behavior until its gate graduates.
        self.trusted_delivery = bool(trusted_delivery)
        self.allow_external_workspace_root = bool(allow_external_workspace_root)
        # (generation_id, interpreter) -> frozen packages, or None when the
        # interpreter refused to be read. See _frozen_packages.
        self._freeze_cache: dict[tuple[str, str], list[dict[str, Any]] | None] = {}
        self._freeze_lock = threading.Lock()
        # A delegated child is captured before the blocked parent Cell resumes.
        # The parent's later whole-workspace sweep sees the same mtime and would
        # otherwise add a false parent observation. Claims are exact live-file
        # identities and remain valid through every ancestor's nested sweep; a
        # subsequent write invalidates them by fingerprint. The map is bounded
        # independently of session life.
        self._delegated_claims: dict[str, dict[str, _DelegatedCaptureClaim]] = {}
        self._delegated_claim_lock = threading.Lock()
        self._delegated_claim_overflow: set[str] = set()
        # The baselines of the runs under way: a Cell, a tool that writes, a
        # sub-agent's call, a background job. Weak, so that one goes with its
        # run, and what was noted on it for that run goes too.
        self._open_baselines: weakref.WeakValueDictionary[int, _Baseline] = (
            weakref.WeakValueDictionary()
        )
        self._baseline_lock = threading.Lock()
        # The files that are being registered right now, where two can have found the
        # same one: see ``_only_one_registers``.
        self._registering: set[str] = set()
        self._registered = threading.Condition()
        # Upload spans immutable bytes, a live workspace path, and SQLite.  A
        # per-manager lock makes the journal below an exact single-writer
        # protocol for a filename instead of allowing two HTTP workers to
        # restore over one another after a fault.
        self._upload_lock = _shared_artifact_writer_lock(self.data_dir)
        if recover_uploads:
            # A second Web-delegated or direct/CLI manager may share this data
            # directory. Never mistake the first manager's active intent for a
            # crash merely because this instance was constructed mid-write.
            self.recover_upload_journals()
        # Web owns one manager whose workspace resolver understands every
        # session. Delegated HostDispatchers share the Store but otherwise
        # construct a constant-workspace fallback that cannot safely recover a
        # sibling session's retained journal. Publish the first manager on the
        # Store lifetime so every dispatcher reuses the canonical resolver.
        if getattr(self.store, "_artifact_manager_backend", None) is None:
            self.store._artifact_manager_backend = self

    def _role(self, artifact_id: Any, filename: Any) -> str:
        """`artifact_role` with the role the server recorded for this artifact
        (owner decision 33: a plan's JSON is a process file, whatever its name).
        A store without the lookup falls back to the filename."""
        marks: Mapping[str, str] = {}
        try:
            marks = self.store.artifact_role_marks([str(artifact_id or "")])
        except Exception:  # noqa: BLE001 - a label never fails the event
            marks = {}
        return artifact_role(filename, marks.get(str(artifact_id or "")))

    @contextmanager
    def writer_transaction(self) -> Iterator[None]:
        """Serialize an entire higher-level Artifact policy/write boundary."""

        with self._upload_lock:
            yield

    def recover_upload_journals(self) -> None:
        """Reconcile retained intents without racing an active shared writer."""

        with self._upload_lock:
            self._recover_upload_journals()

    def _notify(
        self,
        root_frame_id: str | None,
        event: dict[str, Any],
        broadcast: Broadcast | None,
    ) -> None:
        if root_frame_id:
            (broadcast or self.broadcast)(root_frame_id, event)

    def versions_dir(self) -> Path:
        directory = self.data_dir / "artifact-versions"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def live_path(self, artifact: dict) -> Path:
        root_frame_id = artifact.get("root_frame_id") or "default"
        workspace = self.workspace_for(root_frame_id).expanduser().resolve()
        filename = artifact.get("filename")
        if not isinstance(filename, str) or not filename or "\x00" in filename:
            raise ArtifactOperationError(400, "artifact filename is invalid")
        candidate = Path(filename)
        if candidate.is_absolute():
            raise ArtifactOperationError(400, "artifact path must be relative")
        target = (workspace / candidate).expanduser().resolve()
        try:
            target.relative_to(workspace)
        except ValueError as error:
            raise ArtifactOperationError(
                400, "artifact live path escapes its workspace"
            ) from error
        return target

    def _upload_target(
        self,
        *,
        frame_id: str | None,
        filename: Any,
        exact: bool,
    ) -> tuple[Path, Path, str]:
        """Return a lexical target below the root a dirfd traversal will pin."""

        if exact:
            if not isinstance(filename, str) or not filename or "\x00" in filename:
                raise ArtifactOperationError(400, "artifact filename is invalid")
            candidate = Path(filename)
            if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
                raise ArtifactOperationError(
                    400, "artifact live path escapes its workspace"
                )
            parts = tuple(part for part in candidate.parts if part not in {"", "."})
            if not parts:
                raise ArtifactOperationError(400, "artifact filename is invalid")
            if frame_id:
                root = self._upload_workspace_root(str(frame_id))
                target = root.joinpath(*parts)
            else:
                # A frameless upload lives in the instance's dedicated uploads
                # directory, not in the default Session workspace.  Exact
                # edits must retain that same live namespace: treating a
                # missing frame as the literal frame id ``default`` made an
                # unchanged edit validate the wrong path and fail 500, while a
                # changed edit silently moved the Artifact into a workspace.
                # Keep ``data_dir`` as the trusted root so ``uploads`` is still
                # acquired by the same no-follow dirfd traversal as every
                # nested Session parent.
                root = self.data_dir.expanduser().resolve()
                target = root.joinpath("uploads", *parts)
            return root, target, str(Path(*parts))

        upload_name = Path(str(filename)).name
        if not upload_name or "\x00" in upload_name:
            raise ArtifactOperationError(400, "artifact filename is invalid")
        if frame_id:
            root = self._upload_workspace_root(str(frame_id))
            target = root / upload_name
        else:
            root = self.data_dir.expanduser().resolve()
            target = root / "uploads" / upload_name
        return root, target, upload_name

    def _upload_workspace_root(self, frame_id: str) -> Path:
        """Derive a workspace root without resolving its attacker-owned leaf."""

        lexical_data = Path(os.path.abspath(self.data_dir.expanduser()))
        canonical_data = lexical_data.resolve()
        lexical_workspace = Path(
            os.path.abspath(self.workspace_for(frame_id).expanduser())
        )
        if self.allow_external_workspace_root:
            return lexical_workspace.resolve()
        try:
            relative = lexical_workspace.relative_to(lexical_data)
        except ValueError:
            try:
                relative = lexical_workspace.relative_to(canonical_data)
            except ValueError as error:
                raise OSError(
                    "Artifact workspace escapes its trusted data root"
                ) from error
        # Canonicalizing only the trusted data root preserves configured aliases
        # while leaving the workspace leaf for O_NOFOLLOW to reject if a kernel
        # replaced that directory with a symlink before this transaction began.
        return canonical_data.joinpath(*relative.parts)

    def _exact_artifact_target(self, artifact: dict) -> tuple[Path, Path, str]:
        """Recover an exact live target from its trusted current version path.

        Artifact metadata may be renamed without moving the historical live
        file, so ``artifact.filename`` is not an authority for an exact edit or
        restore.  The current version row is.  Keep the final component lexical
        for the no-follow dirfd open below; resolving it here would turn an
        attacker-created alias into an apparently legitimate outside path.
        """

        version_id = artifact.get("latest_version_id")
        current = self.store.version_meta(version_id) if version_id else None
        if not isinstance(current, dict) or current.get("artifact_id") != artifact.get(
            "artifact_id"
        ):
            raise ArtifactOperationError(409, "artifact head metadata is inconsistent")
        frame_id = artifact.get("root_frame_id")
        if frame_id:
            root = self._upload_workspace_root(str(frame_id))
            live_root = root
        else:
            root = self.data_dir.expanduser().resolve()
            live_root = root / "uploads"
        raw_path = current.get("path")
        if not isinstance(raw_path, str) or not raw_path or "\x00" in raw_path:
            raise ArtifactOperationError(409, "artifact live path is unavailable")
        candidate = Path(raw_path).expanduser()
        target = Path(
            os.path.abspath(
                candidate if candidate.is_absolute() else live_root / candidate
            )
        )
        try:
            relative = target.relative_to(live_root)
        except ValueError as error:
            raise ArtifactOperationError(
                409, "artifact live path escapes its workspace"
            ) from error
        if not relative.parts:
            raise ArtifactOperationError(409, "artifact live path is invalid")
        # ``stored_filename`` is presentation metadata.  It deliberately does
        # not select the filesystem target.
        stored_filename = str(artifact.get("filename") or relative)
        return root, target, stored_filename

    @staticmethod
    def _open_upload_parent(
        root: Path,
        target: Path,
        *,
        create: bool,
    ) -> _PinnedUploadDirectory:
        try:
            relative_parent = target.parent.relative_to(root)
        except ValueError as error:
            raise OSError("Artifact upload parent escapes its trusted root") from error
        return _PinnedUploadDirectory.open_under(
            root,
            tuple(relative_parent.parts),
            create=create,
        )

    def _open_journal_upload_parent(
        self, payload: Mapping[str, Any]
    ) -> _PinnedUploadDirectory:
        frame_id = payload.get("workspace_frame_id", payload.get("frame_id"))
        root = (
            self._upload_workspace_root(str(frame_id))
            if isinstance(frame_id, str) and frame_id
            else self.data_dir.expanduser().resolve()
        )
        target = Path(str(payload["target"]))
        directory = self._open_upload_parent(root, target, create=False)
        expected = (
            int(payload["target_parent_dev"]),
            int(payload["target_parent_ino"]),
        )
        if directory.identity != expected:
            directory.close()
            raise OSError("Artifact upload journal parent identity changed")
        return directory

    def restore_live_path(self, artifact: dict, current: dict) -> Path:
        """Resolve the exact live file while rejecting workspace escapes."""
        current_id = current.get("version_id")
        if current_id != artifact.get("latest_version_id"):
            raise PermissionError("artifact live path is not the current version")
        _root, target, _filename = self._exact_artifact_target(artifact)
        return target

    def _stage_version_bytes_pinned(
        self, filename: str, data: bytes
    ) -> _PinnedVersionStage:
        """Stage immutable bytes while retaining their parent and inode."""

        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", filename or "artifact")
        root = self.data_dir.expanduser().resolve()
        directory = _PinnedUploadDirectory.open_under(
            root, ("artifact-versions",), create=True
        )
        pending = directory.path / f".pending-{uuid.uuid4().hex}__{safe}"
        pinned: _PinnedUploadFile | None = None
        try:
            pinned = _PinnedUploadFile.create(directory, pending)
            pinned.write(data)
            pinned.verified_bytes(
                named_as=pending,
                size_bytes=len(data),
                checksum=hashlib.sha256(data).hexdigest(),
            )
            directory.fsync()
            directory.assert_current()
            return _PinnedVersionStage(pending, directory, pinned)
        except BaseException:
            if pinned is not None:
                pinned.close()
            try:
                directory.unlink(pending, missing_ok=True)
                directory.fsync()
            finally:
                directory.close()
            raise

    @staticmethod
    def _promote_version_stage(
        stage: _PinnedVersionStage,
        final: Path,
        *,
        size_bytes: int,
        checksum: str,
    ) -> None:
        """Rename a held pending inode and prove the final name still owns it."""

        stage.file.verified_bytes(
            named_as=stage.path,
            size_bytes=size_bytes,
            checksum=checksum,
        )
        stage.directory.assert_current()
        stage.directory.replace(stage.path, final)
        stage.file.verified_bytes(
            named_as=final,
            size_bytes=size_bytes,
            checksum=checksum,
        )
        stage.directory.fsync()
        stage.directory.assert_current()

    @staticmethod
    def _upload_path_exists(
        path: Path, directory: _PinnedUploadDirectory | None = None
    ) -> bool:
        if directory is not None:
            return directory.exists(path)
        return os.path.lexists(os.fspath(path))

    @staticmethod
    def _remove_upload_path(
        path: Path, directory: _PinnedUploadDirectory | None = None
    ) -> None:
        if not ArtifactManager._upload_path_exists(path, directory):
            return
        metadata = directory.lstat(path) if directory is not None else path.lstat()
        if stat.S_ISDIR(metadata.st_mode):
            raise OSError("upload transaction path is a directory")
        if directory is not None:
            directory.unlink(path)
        else:
            path.unlink()

    @staticmethod
    def _fsync_directory(
        path: Path, directory: _PinnedUploadDirectory | None = None
    ) -> None:
        if directory is not None:
            if directory.path != path:
                raise OSError("Artifact transaction fsync changed directory")
            directory.fsync()
            return
        descriptor = os.open(
            path,
            os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
        )
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)

    @staticmethod
    def _write_durable_upload_file(
        path: Path,
        data: bytes,
        *,
        directory: _PinnedUploadDirectory | None = None,
    ) -> None:
        descriptor: int | None = None
        try:
            descriptor = (
                directory.create_exclusive(path)
                if directory is not None
                else os.open(
                    path,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
            )
            view = memoryview(data)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:  # pragma: no cover - OS write contract
                    raise OSError("upload stage write made no progress")
                view = view[written:]
            os.fsync(descriptor)
        finally:
            if descriptor is not None:
                os.close(descriptor)
        ArtifactManager._fsync_directory(path.parent, directory)

    @staticmethod
    def _read_upload_journal(journal: Path) -> dict[str, Any]:
        descriptor: int | None = None
        try:
            descriptor = os.open(journal, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode) or status.st_size > 64 * 1024:
                raise OSError("upload journal is not a bounded regular file")
            chunks: list[bytes] = []
            remaining = status.st_size
            while remaining:
                chunk = os.read(descriptor, min(remaining, 64 * 1024))
                if not chunk:
                    raise OSError("upload journal ended before its recorded size")
                chunks.append(chunk)
                remaining -= len(chunk)
            if os.read(descriptor, 1):
                raise OSError("upload journal grew while it was read")
            after = os.fstat(descriptor)
            if (
                status.st_dev != after.st_dev
                or status.st_ino != after.st_ino
                or status.st_size != after.st_size
                or status.st_mtime_ns != after.st_mtime_ns
                or status.st_ctime_ns != after.st_ctime_ns
            ):
                raise OSError("upload journal changed while it was read")
            value = json.loads(b"".join(chunks).decode("utf-8"))
            if not isinstance(value, dict):
                raise ValueError("upload journal is not an object")
            return value
        finally:
            if descriptor is not None:
                os.close(descriptor)

    @staticmethod
    def _upload_file_matches(
        path: Path,
        size_bytes: int,
        checksum: str,
        directory: _PinnedUploadDirectory | None = None,
    ) -> bool:
        descriptor: int | None = None
        try:
            if directory is not None:
                with _PinnedUploadFile.open_existing(directory, path) as pinned:
                    pinned.verified_bytes(
                        size_bytes=size_bytes,
                        checksum=checksum,
                    )
                return True
            descriptor = os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
            )
            status = os.fstat(descriptor)
            if (
                not stat.S_ISREG(status.st_mode)
                or int(status.st_nlink) != 1
                or status.st_size != size_bytes
            ):
                return False
            digest = hashlib.sha256()
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                digest.update(chunk)
            after = os.fstat(descriptor)
            named = os.stat(path, follow_symlinks=False)
            return bool(
                _upload_file_state(status) == _upload_file_state(after)
                and os.path.samestat(after, named)
                and _upload_file_state(after) == _upload_file_state(named)
                and digest.hexdigest() == checksum
            )
        except OSError:
            return False
        finally:
            if descriptor is not None:
                os.close(descriptor)

    @staticmethod
    def _describe_upload_live(
        path: Path,
        directory: _PinnedUploadDirectory | None = None,
        *,
        reject_aliases: bool = False,
    ) -> dict[str, Any]:
        if not ArtifactManager._upload_path_exists(path, directory):
            return {"had_live": False, "previous_kind": "missing"}
        metadata = directory.lstat(path) if directory is not None else path.lstat()
        if stat.S_ISLNK(metadata.st_mode):
            if reject_aliases:
                raise OSError("exact Artifact target must not be a symlink")
            return {
                "had_live": True,
                "previous_kind": "symlink",
                "previous_symlink": (
                    directory.readlink(path)
                    if directory is not None
                    else os.readlink(path)
                ),
            }
        descriptor = (
            directory.open_read(path)
            if directory is not None
            else os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        )
        try:
            if directory is not None:
                pinned = _PinnedUploadFile(
                    descriptor,
                    directory=directory,
                    path=path,
                )
                descriptor = None
                try:
                    data = pinned.verified_bytes()
                finally:
                    pinned.close()
                return {
                    "had_live": True,
                    "previous_kind": "regular",
                    "previous_size_bytes": len(data),
                    "previous_checksum": hashlib.sha256(data).hexdigest(),
                }
            before = os.fstat(descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise OSError("upload target is not a regular file or symlink")
            if int(before.st_nlink) != 1:
                raise OSError("exact Artifact target must not be multiply linked")
            digest = hashlib.sha256()
            size = 0
            while True:
                chunk = os.read(descriptor, 1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                digest.update(chunk)
            after = os.fstat(descriptor)
            if (
                before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or size != after.st_size
            ):
                raise OSError("upload target changed while it was inspected")
            return {
                "had_live": True,
                "previous_kind": "regular",
                "previous_size_bytes": size,
                "previous_checksum": digest.hexdigest(),
            }
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _write_upload_journal(self, journal: Path, payload: dict[str, Any]) -> None:
        encoded = json.dumps(
            payload,
            ensure_ascii=True,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        temporary = journal.with_name(journal.name + ".part")
        descriptor: int | None = None
        try:
            descriptor = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:  # pragma: no cover - OS write contract
                    raise OSError("upload journal write made no progress")
                view = view[written:]
            os.fsync(descriptor)
            os.close(descriptor)
            descriptor = None
            os.replace(temporary, journal)
            self._fsync_directory(journal.parent)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def _parsed_upload_journal(self, journal: Path, payload: Any) -> dict[str, Any]:
        """The journal, if it is one that an upload writes. Not yet: where it points."""

        if journal.is_symlink() or not journal.is_file():
            raise ValueError("upload journal is not a regular file")
        if not isinstance(payload, dict) or payload.get("schema_version") != 4:
            raise ValueError("unsupported upload journal")
        version_id = payload.get("version_id")
        artifact_id = payload.get("artifact_id")
        checksum = payload.get("checksum")
        size_bytes = payload.get("size_bytes")
        if (
            not isinstance(version_id, str)
            or not re.fullmatch(r"v-[A-Za-z0-9_-]+", version_id)
            or journal.name != f".upload-{version_id}.json"
            or not isinstance(artifact_id, str)
            or not artifact_id
            or not isinstance(checksum, str)
            or not re.fullmatch(r"[0-9a-f]{64}", checksum)
            or not isinstance(size_bytes, int)
            or size_bytes < 0
            or not isinstance(payload.get("target_parent_dev"), int)
            or payload["target_parent_dev"] < 0
            or not isinstance(payload.get("target_parent_ino"), int)
            or payload["target_parent_ino"] <= 0
            or not isinstance(payload.get("published_dev"), int)
            or payload["published_dev"] < 0
            or not isinstance(payload.get("published_ino"), int)
            or payload["published_ino"] <= 0
            or not isinstance(payload.get("final_dev"), int)
            or payload["final_dev"] < 0
            or not isinstance(payload.get("final_ino"), int)
            or payload["final_ino"] <= 0
        ):
            raise ValueError("invalid upload journal identity")

        versions_root = self.data_dir.expanduser().resolve() / "artifact-versions"
        if versions_root.is_symlink() or journal.parent != versions_root:
            raise ValueError("upload journal directory is unsafe")
        paths: dict[str, Path] = {}
        for key in ("target", "staged", "pending", "final", "backup"):
            value = payload.get(key)
            if not isinstance(value, str) or not value:
                raise ValueError("invalid upload journal path")
            candidate = Path(os.path.abspath(value))
            if key in {"pending", "final"} and not candidate.is_relative_to(
                versions_root
            ):
                raise ValueError("upload journal path escapes data directory")
            paths[key] = candidate
        if paths["staged"].parent != paths["target"].parent:
            raise ValueError("upload stage is not beside its target")
        if paths["backup"].parent != paths["target"].parent:
            raise ValueError("upload backup is not beside its target")
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", paths["target"].name or "artifact")
        if (
            not re.fullmatch(
                re.escape(paths["target"].name) + r"\.[0-9a-f]{8}\.part",
                paths["staged"].name,
            )
            or not re.fullmatch(
                r"\.pending-[0-9a-f]{32}__" + re.escape(safe),
                paths["pending"].name,
            )
            or paths["final"].name != f"{version_id}__{safe}"
            or paths["backup"].name
            != f".{paths['target'].name}.upload-{version_id}.backup"
        ):
            raise ValueError("upload journal path does not match its transaction")
        if not isinstance(payload.get("had_live"), bool):
            raise ValueError("invalid upload journal live-file state")
        previous_kind = payload.get("previous_kind")
        if previous_kind not in {"missing", "regular", "symlink"}:
            raise ValueError("invalid previous upload file kind")
        if bool(payload["had_live"]) != (previous_kind != "missing"):
            raise ValueError("inconsistent previous upload file state")
        if previous_kind == "regular":
            if (
                not isinstance(payload.get("previous_size_bytes"), int)
                or payload["previous_size_bytes"] < 0
                or not isinstance(payload.get("previous_checksum"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", payload["previous_checksum"])
            ):
                raise ValueError("invalid previous upload checksum")
        if previous_kind == "symlink" and not isinstance(
            payload.get("previous_symlink"), str
        ):
            raise ValueError("invalid previous upload symlink")
        previous_version_id = payload.get("previous_version_id")
        if previous_version_id is not None and not isinstance(previous_version_id, str):
            raise ValueError("invalid previous upload version")
        previous_updated_at = payload.get("previous_updated_at")
        if previous_updated_at is not None and not isinstance(previous_updated_at, int):
            raise ValueError("invalid previous upload timestamp")
        previous_filename = payload.get("previous_filename")
        previous_content_type = payload.get("previous_content_type")
        if previous_filename is None:
            # The upload made a new Artifact. One that existed always has a name,
            # but not always a version: on another branch, or after a revert, its
            # row is there without a current one.
            if previous_version_id is not None or previous_content_type is not None:
                raise ValueError("invalid previous upload metadata")
        elif (
            not isinstance(previous_filename, str)
            or not previous_filename
            or (
                previous_content_type is not None
                and not isinstance(previous_content_type, str)
            )
        ):
            raise ValueError("invalid previous upload metadata")
        frame_id = payload.get("frame_id")
        if frame_id is not None and (not isinstance(frame_id, str) or not frame_id):
            raise ValueError("invalid upload journal frame")
        workspace_frame_id = payload.get("workspace_frame_id", frame_id)
        if workspace_frame_id is not None and (
            not isinstance(workspace_frame_id, str) or not workspace_frame_id
        ):
            raise ValueError("invalid upload journal workspace frame")
        return {**payload, **paths, "journal": journal}

    def _validated_upload_journal(self, journal: Path, payload: Any) -> dict[str, Any]:
        payload = self._parsed_upload_journal(journal, payload)
        workspace_frame_id = payload.get("workspace_frame_id", payload.get("frame_id"))
        expected_root = (
            self._upload_workspace_root(workspace_frame_id)
            if workspace_frame_id is not None
            else self.data_dir.expanduser().resolve() / "uploads"
        )
        # Keep this comparison lexical. The recovery caller subsequently opens
        # every target-parent component from the trusted root by no-follow
        # dirfd traversal and checks the journaled parent inode. Resolving only
        # ``expected_root`` here changes
        # ``/var/...`` into ``/private/var/...`` on macOS while the journal
        # paths remain under the equally valid lexical spelling, causing every
        # frameless upload in a TemporaryDirectory to fail as a false escape.
        # Resolving both sides is not equivalent: an existing final-component
        # symlink is transaction state that publication replaces without
        # following, so resolving it would inspect an unrelated target.
        try:
            payload["target"].relative_to(expected_root)
        except ValueError as error:
            raise ValueError(
                "upload journal target does not match its frame"
            ) from error
        if payload["target"] == expected_root:
            raise ValueError("upload journal target does not match its frame")
        return payload

    def _upload_path_matches_previous(
        self,
        path: Path,
        payload: dict[str, Any],
        directory: _PinnedUploadDirectory | None = None,
    ) -> bool:
        kind = payload["previous_kind"]
        if kind == "missing":
            return not self._upload_path_exists(path, directory)
        if kind == "symlink":
            try:
                metadata = (
                    directory.lstat(path) if directory is not None else path.lstat()
                )
                return (
                    stat.S_ISLNK(metadata.st_mode)
                    and (
                        directory.readlink(path)
                        if directory is not None
                        else os.readlink(path)
                    )
                    == payload["previous_symlink"]
                )
            except OSError:
                return False
        return self._upload_file_matches(
            path,
            payload["previous_size_bytes"],
            payload["previous_checksum"],
            directory,
        )

    def _remove_new_upload_path(
        self,
        path: Path,
        payload: dict[str, Any],
        directory: _PinnedUploadDirectory | None = None,
        *,
        pinned: _PinnedUploadFile | None = None,
    ) -> None:
        if not self._upload_path_exists(path, directory):
            return
        if pinned is not None:
            pinned.verified_bytes(
                named_as=path,
                size_bytes=payload["size_bytes"],
                checksum=payload["checksum"],
            )
        elif not self._upload_file_matches(
            path, payload["size_bytes"], payload["checksum"], directory
        ):
            raise OSError("refusing to remove unverified upload transaction bytes")
        self._remove_upload_path(path, directory)

    def _restore_upload_files(
        self,
        payload: dict[str, Any],
        live_parent: _PinnedUploadDirectory,
        *,
        previous_file: _PinnedUploadFile | None = None,
        previous_bytes: bytes | None = None,
        staged_file: _PinnedUploadFile | None = None,
        version_stage: _PinnedVersionStage | None = None,
    ) -> None:
        target = payload["target"]
        backup = payload["backup"]
        had_live = bool(payload["had_live"])
        if self._upload_path_exists(backup, live_parent):
            backup_is_previous = False
            if previous_file is not None:
                try:
                    previous_file.verified_bytes(
                        named_as=backup,
                        size_bytes=payload.get("previous_size_bytes"),
                        checksum=payload.get("previous_checksum"),
                    )
                    backup_is_previous = True
                except OSError:
                    backup_is_previous = False
            else:
                backup_is_previous = self._upload_path_matches_previous(
                    backup, payload, live_parent
                )
            try:
                self._remove_new_upload_path(
                    target,
                    payload,
                    live_parent,
                    pinned=staged_file,
                )
            except OSError:
                if previous_bytes is None:
                    raise
                # Exact writers hold the exclusive mutation lease. A different
                # final component here is therefore the hostile name swap that
                # caused this rollback, not an independent accepted writer.
                self._remove_upload_path(target, live_parent)
            if backup_is_previous:
                live_parent.replace(backup, target)
                if previous_file is not None:
                    previous_file.verified_bytes(named_as=target)
            elif previous_bytes is not None:
                # A final-component swap between verification and rename can
                # put an attacker-selected inode under our reserved backup
                # name.  Do not bless it merely because its bytes collide;
                # discard that transaction-owned link and reconstruct the
                # previous durable truth from the already-verified held read.
                self._remove_upload_path(backup, live_parent)
                self._restore_previous_upload_bytes(target, previous_bytes, live_parent)
            else:
                raise OSError("upload backup does not match the previous live entry")
            self._fsync_directory(target.parent, live_parent)
        elif not had_live and self._upload_path_exists(target, live_parent):
            try:
                self._remove_new_upload_path(
                    target,
                    payload,
                    live_parent,
                    pinned=staged_file,
                )
            except OSError:
                # The name was proven absent under the process-wide writer
                # lock, then reserved by this journal. A different inode here
                # is the hostile final-component swap that triggered abort,
                # not a separately admitted Artifact writer.
                self._remove_upload_path(target, live_parent)
            self._fsync_directory(target.parent, live_parent)
        elif had_live and not self._upload_path_matches_previous(
            target, payload, live_parent
        ):
            if previous_bytes is None:
                raise OSError("previous upload live entry cannot be recovered")
            self._remove_upload_path(target, live_parent)
            self._restore_previous_upload_bytes(target, previous_bytes, live_parent)
            self._fsync_directory(target.parent, live_parent)

        self._remove_new_upload_path(payload["staged"], payload, live_parent)
        for key in ("pending", "final"):
            try:
                self._remove_new_upload_path(
                    payload[key],
                    payload,
                    version_stage.directory if version_stage is not None else None,
                    pinned=version_stage.file if version_stage is not None else None,
                )
            except OSError:
                if version_stage is None:
                    raise
                # Both names are random transaction-owned entries under the
                # pinned versions directory. A different inode here is the
                # hostile name swap that caused the abort, never historical
                # data, so discard it rather than retaining attacker bytes.
                self._remove_upload_path(payload[key], version_stage.directory)
        if self._upload_path_exists(backup, live_parent):
            if not self._upload_path_matches_previous(backup, payload, live_parent):
                raise OSError("refusing to remove an unverified upload backup")
            self._remove_upload_path(backup, live_parent)
        payload["journal"].unlink(missing_ok=True)
        self._fsync_directory(payload["journal"].parent)

    @staticmethod
    def _restore_previous_upload_bytes(
        target: Path,
        previous_bytes: bytes,
        live_parent: _PinnedUploadDirectory,
    ) -> None:
        rollback = target.with_name(
            f".{target.name}.rollback-{uuid.uuid4().hex[:8]}.part"
        )
        with _PinnedUploadFile.create(live_parent, rollback) as restored:
            restored.write(previous_bytes)
            restored.verified_bytes(named_as=rollback)
            live_parent.replace(rollback, target)
            restored.verified_bytes(
                named_as=target,
                size_bytes=len(previous_bytes),
                checksum=hashlib.sha256(previous_bytes).hexdigest(),
            )

    def _abort_upload(
        self,
        payload: dict[str, Any],
        live_parent: _PinnedUploadDirectory,
        *,
        previous_file: _PinnedUploadFile | None = None,
        previous_bytes: bytes | None = None,
        staged_file: _PinnedUploadFile | None = None,
        version_stage: _PinnedVersionStage | None = None,
    ) -> None:
        if previous_bytes is None and payload.get("previous_kind") == "regular":
            previous_version_id = payload.get("previous_version_id")
            previous_meta = (
                self.store.version_meta(previous_version_id)
                if previous_version_id
                else None
            )
            if isinstance(previous_meta, dict):
                _snapshot, recovered = ArtifactRestoreService(
                    store=self.store,
                    primary_snapshot_dir=self.versions_dir(),
                    trusted_snapshot_dirs=trusted_snapshot_roots(self.data_dir),
                    resolve_live_path=self.restore_live_path,
                ).verified_snapshot_bytes(previous_meta)
                if len(recovered) != payload.get(
                    "previous_size_bytes"
                ) or hashlib.sha256(recovered).hexdigest() != payload.get(
                    "previous_checksum"
                ):
                    raise OSError("previous upload snapshot does not match journal")
                previous_bytes = recovered
        meta = self.store.version_meta(payload["version_id"])
        if isinstance(meta, dict):
            self.store.rollback_artifact_upload(
                artifact_id=payload["artifact_id"],
                version_id=payload["version_id"],
                previous_version_id=payload.get("previous_version_id"),
                previous_updated_at=payload.get("previous_updated_at"),
                previous_filename=payload.get("previous_filename"),
                previous_content_type=payload.get("previous_content_type"),
            )
        else:
            artifact = self.store.get_artifact(payload["artifact_id"])
            previous_version_id = payload.get("previous_version_id")
            if payload.get("previous_filename") is None:
                if artifact is not None:
                    raise RuntimeError(
                        "upload journal does not match the current Artifact"
                    )
            else:
                previous = (
                    self.store.version_meta(previous_version_id)
                    if previous_version_id is not None
                    else {"artifact_id": payload["artifact_id"]}
                )
                if (
                    not isinstance(artifact, dict)
                    or artifact.get("latest_version_id") != previous_version_id
                    or artifact.get("updated_at") != payload.get("previous_updated_at")
                    or not isinstance(previous, dict)
                    or previous.get("artifact_id") != payload["artifact_id"]
                ):
                    raise RuntimeError(
                        "upload journal previous head is no longer current"
                    )
        self._restore_upload_files(
            payload,
            live_parent,
            previous_file=previous_file,
            previous_bytes=previous_bytes,
            staged_file=staged_file,
            version_stage=version_stage,
        )

    def _recover_upload_journal(self, journal: Path) -> None:
        raw_payload = self._read_upload_journal(journal)
        payload = self._parsed_upload_journal(journal, raw_payload)
        if self.store.version_meta(payload["version_id"]) is None and not any(
            self._upload_path_exists(payload[key])
            for key in ("staged", "pending", "final", "backup")
        ):
            # The snapshot is published first and removed last, so without it the
            # live file was never touched, or is as it was. Whatever has that name
            # by now belongs to somebody else. The daemon may have gone on for long:
            # another branch is open, or the session is gone with its folder.
            journal.unlink(missing_ok=True)
            self._fsync_directory(journal.parent)
            return
        payload = self._validated_upload_journal(journal, raw_payload)
        with self._open_journal_upload_parent(payload) as live_parent:
            meta = self.store.version_meta(payload["version_id"])
            artifact = self.store.get_artifact(payload["artifact_id"])
            committed = bool(
                isinstance(meta, dict)
                and isinstance(artifact, dict)
                and artifact.get("latest_version_id") == payload["version_id"]
                and meta.get("artifact_id") == payload["artifact_id"]
                and meta.get("frame_id") == payload.get("frame_id")
                and meta.get("path") == str(payload["target"])
                and meta.get("snapshot_path") == str(payload["final"])
                and meta.get("size_bytes") == payload["size_bytes"]
                and meta.get("checksum") == payload["checksum"]
            )
            if committed:
                final_ok = self._upload_file_matches(
                    payload["final"], payload["size_bytes"], payload["checksum"]
                )
                if final_ok:
                    final_status = os.stat(payload["final"], follow_symlinks=False)
                    final_ok = _upload_inode(final_status) == (
                        payload["final_dev"],
                        payload["final_ino"],
                    )
                target_ok = self._upload_file_matches(
                    payload["target"],
                    payload["size_bytes"],
                    payload["checksum"],
                    live_parent,
                )
                if target_ok:
                    target_status = live_parent.lstat(payload["target"])
                    target_ok = _upload_inode(target_status) == (
                        payload["published_dev"],
                        payload["published_ino"],
                    )
                if final_ok and target_ok:
                    self._remove_new_upload_path(
                        payload["staged"], payload, live_parent
                    )
                    self._remove_new_upload_path(payload["pending"], payload)
                    backup = payload["backup"]
                    if self._upload_path_exists(backup, live_parent):
                        if not self._upload_path_matches_previous(
                            backup, payload, live_parent
                        ):
                            raise OSError("upload recovery backup is not exact")
                        self._remove_upload_path(backup, live_parent)
                    journal.unlink(missing_ok=True)
                    self._fsync_directory(journal.parent)
                    return
            # An uncommitted publish, or a committed row without both promised
            # byte copies, is not a successful upload. Restore the exact previous
            # head and live entry instead of guessing which half should win.
            self._abort_upload(payload, live_parent)

    def _recover_upload_journals(self) -> None:
        directory = self.data_dir / "artifact-versions"
        if directory.is_symlink():
            raise RuntimeError("artifact upload recovery directory is unsafe")
        if not directory.exists():
            return
        if not directory.is_dir():
            raise RuntimeError("artifact upload recovery directory is unsafe")
        for discovered in sorted(directory.glob(".upload-v-*.json")):
            # Canonicalize an equivalent data-dir spelling without resolving
            # the final component: a journal symlink must reach the validator
            # as a symlink and fail closed, never be followed to its target.
            journal = discovered.parent.resolve(strict=True) / discovered.name
            try:
                self._recover_upload_journal(journal)
            except BaseException as error:
                record_diagnostic(error, surface="artifacts:upload:recover")
                # Keep the journal for an operator or the next retry and fail
                # closed. Serving the store while an upload has two unresolved
                # truths (SQLite and the workspace) would make the corrupt head
                # externally visible.
                raise RuntimeError(
                    "artifact upload recovery could not be verified"
                ) from None

    def freeze_capture_snapshot(
        self, filename: str, source_path: Path
    ) -> FrozenCaptureSnapshot:
        """Atomically freeze and verify one live output before its DB record.

        A unique temporary is streamed and fsynced, then atomically renamed to
        its immutable name.  Both the source identity and the final snapshot
        are checked: a file changed while it was copied, a short write, or a
        checksum disagreement leaves no snapshot and cannot reach SQLite.
        """
        token = uuid.uuid4().hex
        directory = self.versions_dir()
        pending = directory / f".capture-{token}.part"
        final = directory / snapshot_file_name(f"capture-{token}", filename)
        source_descriptor: int | None = None
        target_descriptor: int | None = None
        try:
            source_descriptor = os.open(
                source_path,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                # A FIFO would hold this up until somebody writes to it.
                | getattr(os, "O_NONBLOCK", 0),
            )
            before = os.fstat(source_descriptor)
            if not stat.S_ISREG(before.st_mode):
                raise OSError("artifact source is not a regular file")
            target_descriptor = os.open(
                pending,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            digest = hashlib.sha256()
            size = 0
            while True:
                chunk = os.read(source_descriptor, 1024 * 1024)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    written = os.write(target_descriptor, view)
                    if written <= 0:  # pragma: no cover - OS write contract
                        raise OSError("artifact snapshot write made no progress")
                    view = view[written:]
                size += len(chunk)
                digest.update(chunk)
            os.fsync(target_descriptor)
            after = os.fstat(source_descriptor)
            if (
                before.st_dev != after.st_dev
                or before.st_ino != after.st_ino
                or before.st_size != after.st_size
                or before.st_mtime_ns != after.st_mtime_ns
                or before.st_ctime_ns != after.st_ctime_ns
                or size != after.st_size
            ):
                raise OSError("artifact source changed during snapshot freeze")
            os.close(target_descriptor)
            target_descriptor = None
            os.replace(pending, final)
            directory_descriptor = os.open(
                directory,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0),
            )
            try:
                os.fsync(directory_descriptor)
            finally:
                os.close(directory_descriptor)
            checksum = digest.hexdigest()
            if final.stat().st_size != size or self.checksum(final) != checksum:
                raise OSError("artifact snapshot verification failed")
            return FrozenCaptureSnapshot(final, size, checksum)
        except Exception:
            pending.unlink(missing_ok=True)
            final.unlink(missing_ok=True)
            raise
        finally:
            if target_descriptor is not None:
                os.close(target_descriptor)
            if source_descriptor is not None:
                os.close(source_descriptor)

    def _vector_twin_target(self, meta: Mapping[str, Any] | None) -> Path | None:
        """The twin path, only when it is a direct child of trusted storage."""

        return self._trusted_beside(vector_twin_path(meta))

    def _trusted_beside(self, target: Path | None) -> Path | None:
        """``target`` (a file beside a snapshot), only when it is a direct
        child of trusted storage."""

        if target is None:
            return None
        root = Path(os.path.abspath(self.data_dir / "artifact-versions"))
        target = Path(os.path.abspath(target))
        return target if target.parent == root else None

    def _attach_drawn(
        self,
        session: ArtifactSession,
        relative: str,
        metadata: dict,
        *,
        figure: bool = False,
    ) -> None:
        """Keep what a kernel has staged for a figure with this version of it.

        That belongs to what the kernel drew itself, and not to the bytes that a remote
        job left under the same name. ``figure``: the kernel captured it by itself.
        """
        version_id = metadata.get("version_id")
        if not version_id:
            return
        # H-21: a raster image the Cell saved itself has a twin
        # when its savefig staged one (`stage_vector_twin`).
        if figure or relative.lower().endswith(_RASTER_TWIN_SUFFIXES):
            twin = self.attach_vector_twin(str(version_id), session.workspace, relative)
            if twin is not None:
                metadata["vector_twin"] = twin
        # H-90: a PDF figure the Cell saved has a first-page PNG
        # when its savefig staged one (`stage_page_preview`).
        if relative.lower().endswith(".pdf"):
            preview = self.attach_page_preview(
                str(version_id), session.workspace, relative
            )
            if preview is not None:
                metadata["page_preview"] = True

    def attach_page_preview(
        self, version_id: str, workspace: Path, relative: str
    ) -> dict | None:
        """H-90: freeze the PNG the kernel's savefig hook staged for a PDF
        figure (`stage_page_preview`) beside the snapshot of ``version_id``;
        returns ``{"format": "png", "size_bytes"}``. The staged copy is
        removed whatever happens; a symlink, a non-regular file, an oversized
        one or bytes that are not a PNG are ignored."""

        staged = page_preview_staged_name(relative)
        folder = _staging_folder(workspace, PAGE_PREVIEW_STAGING)
        if folder is None:
            return None
        try:
            try:
                info = os.stat(staged, dir_fd=folder, follow_symlinks=False)
            except OSError:
                return None
            if not stat.S_ISREG(info.st_mode) or not (
                8 <= info.st_size <= _PAGE_PREVIEW_MAX_BYTES
            ):
                return None
            target = self._trusted_beside(
                page_preview_path(dict(self.store.version_meta(version_id) or {}))
            )
            if target is None:
                return None
            if not target.exists():
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(staged, flags, dir_fd=folder)
                with os.fdopen(descriptor, "rb") as handle:
                    data = handle.read(_PAGE_PREVIEW_MAX_BYTES + 1)
                if len(data) > _PAGE_PREVIEW_MAX_BYTES or not data.startswith(
                    b"\x89PNG\r\n\x1a\n"
                ):
                    return None
                pending = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
                try:
                    pending.write_bytes(data)
                    os.replace(pending, target)
                finally:
                    pending.unlink(missing_ok=True)
            return {"format": "png", "size_bytes": target.stat().st_size}
        except OSError as error:
            record_diagnostic(error, surface="artifacts:page_preview")
            return None
        finally:
            _consume_staged(folder, staged)

    def page_preview_file(self, meta: Mapping[str, Any] | None) -> Path | None:
        """H-90: the version's page preview as a regular file in trusted storage."""

        target = self._trusted_beside(page_preview_path(dict(meta or {})))
        if target is None:
            return None
        try:
            info = os.lstat(target)
        except OSError:
            return None
        return target if stat.S_ISREG(info.st_mode) else None

    def attach_vector_twin(
        self, version_id: str, workspace: Path, figure: str
    ) -> dict | None:
        """G-101: freeze the staged PDF of ``figure`` beside the snapshot of
        ``version_id``; returns ``{"format", "size_bytes"}``. The PDF is staged
        by the capture snippet for an auto-captured figure and, H-21, by the
        kernel's savefig hook for a raster image a Cell saved itself.

        The staged copy is removed whatever happens. A symlink, a non-regular
        file, an oversized one or bytes that are not a PDF are ignored.
        R1-ART-19: with no PDF staged, the kernel's note saying why (a figure
        too dense for one) is frozen beside the snapshot instead.
        """

        staged = vector_twin_staged_name(figure)
        note = staged + VECTOR_TWIN_OMITTED_SUFFIX
        folder = _staging_folder(workspace, VECTOR_TWIN_STAGING)
        if folder is None:
            return None
        try:
            try:
                info = os.stat(staged, dir_fd=folder, follow_symlinks=False)
            except OSError:
                self._freeze_twin_omission(version_id, folder, note)
                return None
            if not stat.S_ISREG(info.st_mode) or not (
                5 <= info.st_size <= _VECTOR_TWIN_MAX_BYTES
            ):
                return None
            target = self._vector_twin_target(self.store.version_meta(version_id))
            if target is None:
                return None
            if not target.exists():
                flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                descriptor = os.open(staged, flags, dir_fd=folder)
                with os.fdopen(descriptor, "rb") as handle:
                    data = handle.read(_VECTOR_TWIN_MAX_BYTES + 1)
                if len(data) > _VECTOR_TWIN_MAX_BYTES or not data.startswith(b"%PDF-"):
                    return None
                pending = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
                try:
                    pending.write_bytes(data)
                    os.replace(pending, target)
                finally:
                    pending.unlink(missing_ok=True)
            return {"format": "pdf", "size_bytes": target.stat().st_size}
        except OSError as error:
            record_diagnostic(error, surface="artifacts:vector_twin")
            return None
        finally:
            try:
                os.unlink(note, dir_fd=folder)
            except OSError:
                pass
            _consume_staged(folder, staged)

    def _freeze_twin_omission(self, version_id: str, folder: int, note: str) -> None:
        """Freeze what a staged note says beside the snapshot of ``version_id``.

        Read without following a link, as a regular file of at most 1 KiB;
        only the three fields of a well-formed note are kept.
        """

        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            flags |= getattr(os, "O_NONBLOCK", 0)
            descriptor = os.open(note, flags, dir_fd=folder)
        except OSError:
            return
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return
            raw = handle.read(_VECTOR_TWIN_NOTE_MAX_BYTES + 1)
        if len(raw) > _VECTOR_TWIN_NOTE_MAX_BYTES:
            return
        omission = _vector_twin_omission(raw)
        target = self._vector_twin_omitted_target(self.store.version_meta(version_id))
        if omission is None or target is None:
            return
        pending = target.with_name(f".{target.name}.{uuid.uuid4().hex}.tmp")
        try:
            pending.write_text(json.dumps(omission), encoding="utf-8")
            os.replace(pending, target)
        except OSError as error:
            record_diagnostic(error, surface="artifacts:vector_twin")
        finally:
            pending.unlink(missing_ok=True)

    def _vector_twin_omitted_target(
        self, meta: Mapping[str, Any] | None
    ) -> Path | None:
        snapshot = (meta or {}).get("snapshot_path")
        return self._trusted_beside(
            Path(str(snapshot) + VECTOR_TWIN_OMITTED_SIDECAR) if snapshot else None
        )

    def vector_twin_omitted(self, meta: Mapping[str, Any] | None) -> dict | None:
        """R1-ART-19: why the version has no vector copy, when it was too dense
        for one: ``{"reason": "marks" | "points", "count", "limit"}``."""

        if self.vector_twin_file(meta) is not None:
            return None
        target = self._vector_twin_omitted_target(meta)
        if target is None:
            return None
        try:
            info = os.lstat(target)
            if not stat.S_ISREG(info.st_mode) or info.st_size > (
                _VECTOR_TWIN_NOTE_MAX_BYTES
            ):
                return None
            raw = target.read_bytes()
        except OSError:
            return None
        return _vector_twin_omission(raw)

    def vector_twin_file(self, meta: Mapping[str, Any] | None) -> Path | None:
        """The version's vector twin as a regular file in trusted storage."""

        target = self._vector_twin_target(meta)
        if target is None:
            return None
        try:
            info = os.lstat(target)
        except OSError:
            return None
        return target if stat.S_ISREG(info.st_mode) else None

    def vector_twin_info(self, meta: Mapping[str, Any] | None) -> dict | None:
        """``{"format": "pdf", "size_bytes": n}`` when the version has a twin."""

        target = self.vector_twin_file(meta)
        if target is None:
            return None
        try:
            size = target.stat().st_size
        except OSError:
            return None
        return {"format": "pdf", "size_bytes": size}

    def write_version_snapshot(
        self,
        version_id: str,
        filename: str,
        *,
        src_path: Path | None = None,
        data: bytes | None = None,
    ) -> None:
        """Freeze one version's bytes while its DB path stays live/mutable."""
        try:
            backfill_version_snapshot(
                self.store,
                self.data_dir,
                version_id,
                filename,
                src_path=src_path,
                data=data,
            )
        except OSError as error:
            # Still best effort, but no longer silent: a version left without
            # a snapshot reads "unavailable" wherever its exact link is used.
            record_diagnostic(error, surface="artifacts:version_snapshot")

    def protect_latest(self, session: ArtifactSession) -> None:
        """Backfill immutable bytes before a later cell overwrites a live file."""
        try:
            artifacts = self.store.list_artifacts(
                {"root_frame_id": session.root_frame_id}
            )
        except Exception:  # noqa: BLE001
            return
        for artifact in artifacts:
            version_id = artifact.get("latest_version_id")
            if not version_id:
                continue
            try:
                meta = self.store.version_meta(version_id)
                if not meta or meta.get("snapshot_path") or not meta.get("path"):
                    continue
                path = Path(meta["path"])
                if path.is_file():
                    self.write_version_snapshot(
                        version_id,
                        meta.get("filename") or artifact.get("filename") or "artifact",
                        src_path=path,
                    )
            except Exception:  # noqa: BLE001
                continue

    def restore(self, artifact_id: str, version_id: str) -> dict:
        """Restore a historical snapshot as a fresh immutable version."""

        with self._upload_lock:
            return self._restore_locked(artifact_id, version_id)

    def materialise_version(
        self,
        *,
        source_version_id: str,
        filename: str,
        frame_id: str | None,
        workspace_frame_id: str,
        project_id: str,
        raw: bytes,
        producing_cell_id: str | None = None,
    ) -> dict:
        """Materialise a sibling version through the durable upload writer."""

        with self._upload_lock:
            source = self.store.version_meta(source_version_id)
            if not isinstance(source, dict):
                raise ArtifactOperationError(404, "materialisation source not found")
            try:
                _snapshot, verified_raw = ArtifactRestoreService(
                    store=self.store,
                    primary_snapshot_dir=self.versions_dir(),
                    trusted_snapshot_dirs=trusted_snapshot_roots(self.data_dir),
                    resolve_live_path=self.restore_live_path,
                ).verified_snapshot_bytes(source)
            except (OSError, ArtifactRestoreDenied, ArtifactRestoreRefused) as error:
                raise ArtifactOperationError(
                    409, "materialisation source could not be verified"
                ) from error
            if verified_raw != raw:
                raise ArtifactOperationError(
                    409, "materialisation source changed before publication"
                )
            uploaded = self._upload_locked(
                {
                    "filename": filename,
                    "frame_id": frame_id,
                    "workspace_frame_id": workspace_frame_id,
                    "project_id": project_id,
                },
                raw_override=raw,
                materialise_source_version_id=source_version_id,
                producing_cell_id=producing_cell_id,
            )
            artifact = self.store.get_artifact(uploaded["artifact_id"])
            version_id = str((artifact or {}).get("latest_version_id") or "")
            version = self.store.version_meta(version_id) if version_id else None
            if not isinstance(version, dict):
                raise ArtifactOperationError(
                    500, "materialised artifact version is unavailable"
                )
            return {
                **version,
                "materialised_from_version_id": source_version_id,
            }

    def _restore_locked(self, artifact_id: str, version_id: str) -> dict:
        """Restore through the exact upload journal while its writer lock is held."""

        artifact = self.store.get_artifact(artifact_id)
        version = self.store.version_meta(version_id)
        if not artifact or not version or version.get("artifact_id") != artifact_id:
            return {"error": "version not found"}
        try:
            if version_id == artifact.get("latest_version_id"):
                raise ArtifactRestoreRefused(
                    "restore requires a historical, non-current version"
                )
            _snapshot, source_data = ArtifactRestoreService(
                store=self.store,
                primary_snapshot_dir=self.versions_dir(),
                trusted_snapshot_dirs=trusted_snapshot_roots(self.data_dir),
                resolve_live_path=self.restore_live_path,
            ).verified_snapshot_bytes(version)
            self._upload_locked(
                {},
                broadcast=lambda _root, _event: None,
                exact_artifact=artifact,
                raw_override=source_data,
                restore_source_version_id=version_id,
            )
            current_artifact = self.store.get_artifact(artifact_id)
            if not current_artifact or not current_artifact.get("latest_version_id"):
                raise RuntimeError("restored artifact head is unavailable")
            restored_version_id = str(current_artifact["latest_version_id"])
            restored = self.store.version_meta(restored_version_id)
            if not restored or restored.get("artifact_id") != artifact_id:
                raise RuntimeError("restored artifact version is unavailable")
        except ArtifactRestoreDenied as refusal:
            return {"error": f"restore failed: {refusal}", "code": "restore_denied"}
        except ArtifactRestoreRefused as refusal:
            # Author-written, and the product: "checksum verification failed" is
            # exactly what the user has to be told, and suppressing it to be
            # safe would leave them with a restore that failed for no stated
            # reason.
            return {"error": f"restore failed: {refusal}", "code": "restore_refused"}
        except (
            ArtifactOperationError,
            KeyError,
            OSError,
            RuntimeError,
            ValueError,
        ) as error:
            # Anything else escaped from the OS layer with its own text. An
            # `OSError` here names the snapshot it could not read -- an absolute
            # path under the data directory, so the account's username -- and
            # this dict is the body of
            # `POST /artifacts/<id>/versions/<vid>/restore`. The original goes
            # to the operator record, redacted once and paired with the id.
            record_diagnostic(error, surface="artifacts:restore")
            return {"error": "restore failed", "code": "restore_failed"}

        current_artifact = self.store.get_artifact(artifact_id)
        root_frame_id = artifact.get("root_frame_id")
        if root_frame_id:
            self.broadcast(
                root_frame_id,
                {
                    "type": "artifact_created",
                    "root_frame_id": root_frame_id,
                    "artifact": {
                        "id": artifact_id,
                        "artifact_id": artifact_id,
                        "filename": restored.get("filename"),
                        "role": self._role(artifact_id, restored.get("filename")),
                        "content_type": restored.get("content_type"),
                        "version_id": restored_version_id,
                        "root_frame_id": root_frame_id,
                        "restored_from_version_id": version_id,
                    },
                },
            )
        return {
            "ok": True,
            "artifact": current_artifact,
            "version_id": restored_version_id,
            "restored_from_version_id": version_id,
            "snapshot_verified": True,
        }

    def edit(
        self,
        artifact_id: str,
        content: str,
        *,
        expected_version_id: str | None = None,
        broadcast: Broadcast | None = None,
    ) -> dict:
        """Serialize the complete exact edit decision and publication."""

        with self._upload_lock:
            return self._edit_locked(
                artifact_id,
                content,
                expected_version_id=expected_version_id,
                broadcast=broadcast,
            )

    def _edit_locked(
        self,
        artifact_id: str,
        content: str,
        *,
        expected_version_id: str | None = None,
        broadcast: Broadcast | None = None,
    ) -> dict:
        """Save edited text as a new version without changing its live path."""
        artifact = self.store.get_artifact(artifact_id)
        if not artifact:
            raise ArtifactOperationError(404, "artifact not found")
        # Even an unchanged edit can materialize a missing snapshot. Compare
        # the head under the shared writer lock before any such side effect.
        if (
            expected_version_id is not None
            and artifact.get("latest_version_id") != expected_version_id
        ):
            raise ArtifactOperationError(
                409, "artifact version changed", "artifact_version_conflict"
            )
        if not is_text_editable(artifact.get("filename"), artifact.get("content_type")):
            raise ArtifactOperationError(415, "artifact is not text-editable")

        raw = content.encode("utf-8")
        digest = hashlib.sha256(raw).hexdigest()
        try:
            unchanged_version_id = self._validated_unchanged_exact_artifact(
                artifact_id,
                raw=raw,
                checksum=digest,
            )
        except ArtifactOperationError:
            raise
        except (OSError, RuntimeError) as error:
            record_diagnostic(error, surface="artifacts:edit:unchanged_live")
            raise ArtifactOperationError(500, "write failed") from error
        if unchanged_version_id is not None:
            return {
                "ok": True,
                "artifact_id": artifact_id,
                "version_id": unchanged_version_id,
                "size_bytes": len(raw),
                "unchanged": True,
            }
        try:
            # The public edit contract keeps its historical event shape below;
            # the exact-Artifact upload still owns the durable filesystem/SQLite
            # transaction, but its projection is intentionally swallowed here.
            uploaded = self.replace_artifact_text(
                artifact_id,
                content,
                broadcast=lambda _root, _event: None,
            )
        except ArtifactOperationError as error:
            if error.code < 500:
                raise
            # Do not expose the absolute path embedded in an OS failure.
            raise ArtifactOperationError(500, "write failed") from error

        version_id = uploaded.get("version_id")
        if not isinstance(version_id, str) or not version_id:
            raise ArtifactOperationError(500, "write failed")
        root_frame_id = artifact.get("root_frame_id")
        self._notify(
            root_frame_id,
            {
                "type": "artifact_created",
                "artifact": {
                    "id": artifact_id,
                    "filename": artifact["filename"],
                    "role": self._role(artifact_id, artifact["filename"]),
                    "version_id": version_id,
                    "root_frame_id": root_frame_id,
                },
            },
            broadcast,
        )
        return {
            "ok": True,
            "artifact_id": artifact_id,
            "version_id": version_id,
            "size_bytes": len(raw),
            "unchanged": False,
        }

    def _validated_unchanged_exact_artifact(
        self,
        artifact_id: str,
        *,
        raw: bytes,
        checksum: str,
    ) -> str | None:
        """Return an unchanged head only after verifying its exact live inode."""

        with self._upload_lock:
            artifact = self.store.get_artifact(artifact_id)
            if not artifact:
                raise ArtifactOperationError(404, "artifact not found")
            version_id = artifact.get("latest_version_id")
            current = self.store.version_meta(version_id) if version_id else None
            if not current or current.get("checksum") != checksum:
                return None
            if current.get("size_bytes") != len(raw):
                raise OSError("exact Artifact head has inconsistent size metadata")
            root, target, _filename = self._exact_artifact_target(artifact)
            with self._open_upload_parent(root, target, create=False) as live_parent:
                with _PinnedUploadFile.open_existing(live_parent, target) as live_file:
                    live_file.verified_bytes(
                        size_bytes=len(raw),
                        checksum=checksum,
                    )
                    live_parent.assert_current()
                    # Rebind immediately before releasing the transaction lock;
                    # this is the unchanged path's linearization point.
                    live_file.verified_bytes(
                        size_bytes=len(raw),
                        checksum=checksum,
                    )
            if not current.get("snapshot_path"):
                # Preserve edit's legacy opportunistic freeze, but use the
                # caller bytes that were just proven to be this private live
                # inode instead of reopening the pathname after validation.
                self.write_version_snapshot(
                    str(version_id),
                    str(artifact.get("filename") or "artifact"),
                    data=raw,
                )
            return str(version_id)

    def rename(
        self,
        artifact_id: str,
        filename: str | None,
        *,
        broadcast: Broadcast | None = None,
    ) -> dict:
        with self._upload_lock:
            return self._rename_locked(
                artifact_id,
                filename,
                broadcast=broadcast,
            )

    def _rename_locked(
        self,
        artifact_id: str,
        filename: str | None,
        *,
        broadcast: Broadcast | None = None,
    ) -> dict:
        """Rename an Artifact and the live file it names in the workspace (ART-12).

        This used to rename metadata only: the workspace kept the old file, the
        new name could drop the extension, and it could repeat another file's
        name in the same session. Now the name keeps its folder and (when the
        person typed none) its extension, a name another Artifact or another
        workspace file already uses is refused with 409 ``artifact_exists``,
        and the live file moves through the pinned, no-follow parent directory
        with every version that recorded its path. An Artifact whose live file
        is already gone is renamed in metadata and says so (``moved: false``).
        """
        if not filename:
            raise ArtifactOperationError(400, "filename required")
        artifact = self.store.get_artifact(artifact_id)
        if not artifact:
            raise ArtifactOperationError(404, "artifact not found")
        filename = self._renamed_filename(str(artifact.get("filename") or ""), filename)
        self.live_path({**artifact, "filename": filename})
        if filename == artifact.get("filename"):
            return {
                "ok": True,
                "artifact_id": artifact_id,
                "filename": filename,
                "moved": False,
            }
        duplicate = self.store.artifact_by_scope_filename(
            filename,
            root_frame_id=artifact.get("root_frame_id"),
            project_id=str(artifact.get("project_id") or "default"),
        )
        if duplicate is not None and duplicate.get("artifact_id") != artifact_id:
            raise ArtifactOperationError(
                409,
                f"a file named {filename!r} already exists in this session",
                "artifact_exists",
            )
        moved = self._move_live_file(artifact, filename)
        if moved is None:
            self.store.rename_artifact(artifact_id, filename)
        root_frame_id = artifact.get("root_frame_id")
        self._notify(
            root_frame_id,
            {
                "type": "artifact_created",
                "artifact": {
                    "id": artifact_id,
                    "filename": filename,
                    "role": self._role(artifact_id, filename),
                    "root_frame_id": root_frame_id,
                },
            },
            broadcast,
        )
        return {
            "ok": True,
            "artifact_id": artifact_id,
            "filename": filename,
            "moved": moved is not None,
        }

    @staticmethod
    def _renamed_filename(current: str, requested: str) -> str:
        """The new relative name: same folder, and the old extension if none was typed.

        A bare name stays in the file's folder; a name that repeats the folder
        is accepted as written; moving to another folder is refused, because
        that is a move, not a rename.
        """
        requested = requested.strip().replace("\\", "/")
        current_path = PurePosixPath(current.replace("\\", "/"))
        new_path = PurePosixPath(requested)
        if new_path.is_absolute() or ".." in new_path.parts:
            raise ArtifactOperationError(
                400, "artifact live path escapes its workspace"
            )
        if not new_path.name or new_path.name in {".", ".."} or "\x00" in requested:
            raise ArtifactOperationError(400, "filename is invalid")
        if len(new_path.parts) > 1 and new_path.parent != current_path.parent:
            raise ArtifactOperationError(
                400, "rename keeps the file in its folder; give a file name only"
            )
        name = new_path.name
        old_suffix = current_path.suffix
        # "笔记 改名后" for "notes.txt" keeps ".txt": a dropped extension is
        # almost always an accident, and an explicit new one is respected.
        if old_suffix and not PurePosixPath(name).suffix and not name.endswith("."):
            name += old_suffix
        parent = current_path.parent
        return name if str(parent) in {"", "."} else str(parent / name)

    def _move_live_file(self, artifact: dict, filename: str) -> bool | None:
        """Move the live file to ``filename``'s name; None when there is none to move.

        Runs under the upload lock. Both names are resolved inside the pinned,
        no-follow parent directory, so a kernel that swaps a workspace folder
        for a link cannot redirect the move, and a destination that exists is
        refused rather than overwritten. The rows follow the file in one
        transaction; if they cannot, the file goes back.
        """
        try:
            root, old_target, _stored = self._exact_artifact_target(artifact)
        except ArtifactOperationError:
            return None
        new_target = old_target.with_name(PurePosixPath(filename).name)
        current = self.store.version_meta(str(artifact.get("latest_version_id") or ""))
        recorded = str((current or {}).get("path") or "")
        try:
            parent = self._open_upload_parent(root, old_target, create=False)
        except (OSError, RuntimeError):
            return None
        with parent:
            try:
                if not stat.S_ISREG(parent.lstat(old_target).st_mode):
                    return None
            except FileNotFoundError:
                return None
            except OSError as error:
                record_diagnostic(error, surface="artifacts:rename:lstat")
                return None
            if parent.exists(new_target):
                raise ArtifactOperationError(
                    409,
                    f"a file named {new_target.name!r} already exists in the workspace",
                    "artifact_exists",
                )
            try:
                parent.replace(old_target, new_target)
                parent.fsync()
            except OSError as error:
                record_diagnostic(error, surface="artifacts:rename:move")
                raise ArtifactOperationError(500, "renaming the file failed") from error
            new_recorded = (
                str(new_target)
                if Path(recorded).is_absolute() or not recorded
                else str(PurePosixPath(recorded).with_name(new_target.name))
            )
            try:
                self.store.move_artifact(
                    str(artifact.get("artifact_id")),
                    filename,
                    old_path=recorded,
                    new_path=new_recorded,
                )
            except Exception as error:
                try:
                    parent.replace(new_target, old_target)
                except OSError as undo:
                    record_diagnostic(undo, surface="artifacts:rename:undo")
                raise ArtifactOperationError(500, "renaming the file failed") from error
        return True

    @staticmethod
    def _upload_bytes(payload: dict) -> bytes:
        """The exact bytes an upload carries, or a refusal.

        Two ways this used to rewrite scientific data without saying so.

        `b64decode` was called without `validate=True`, and in that mode it
        *silently discards* characters outside the base64 alphabet -- so a
        payload corrupted in transit decodes to different bytes and raises
        nothing. The artifact then carries a checksum computed over the wrong
        content, which is worse than a missing checksum because it is believed.

        And when decoding did raise, the fallback stored
        `encoded.encode("utf-8")`: the literal base64 *text* became the file.
        Upload a `.npy` with one character lost and the artifact contains the
        base64 string, versioned, hashed and indistinguishable from data.

        A caller that wants to upload text says so with `content_text`. A
        caller that sends base64 gets base64 or an error. The three fields are
        mutually exclusive because "which one did you mean" has no safe
        default.
        """
        fields = [
            name
            for name in ("content_base64", "content", "content_text")
            if payload.get(name) not in (None, "")
        ]
        if len(fields) > 1:
            raise ArtifactOperationError(
                400,
                "upload carries "
                + " and ".join(sorted(fields))
                + "; supply exactly one, because which one is authoritative "
                "cannot be guessed",
            )
        if not fields:
            return b""

        field = fields[0]
        value = payload[field]
        if field == "content_text":
            if not isinstance(value, str):
                raise ArtifactOperationError(400, "content_text must be a string")
            return value.encode("utf-8")
        if not isinstance(value, str):
            raise ArtifactOperationError(400, f"{field} must be a base64 string")
        # Whitespace is transport formatting -- plenty of tools wrap base64 at
        # 76 columns -- so it is stripped rather than rejected. Anything else
        # outside the alphabet is corruption, and `validate=True` is what makes
        # the difference visible: without it those characters are dropped and
        # the payload decodes to *different bytes* with no error at all.
        compact = re.sub(r"\s+", "", value)
        try:
            return base64.b64decode(compact, validate=True)
        except (binascii.Error, ValueError) as error:
            raise ArtifactOperationError(
                400,
                f"{field} is not valid base64 ({error}); "
                "send content_text to upload text",
            ) from error

    def upload(
        self,
        payload: dict,
        *,
        broadcast: Broadcast | None = None,
    ) -> dict:
        """Serialize one recoverable upload transaction."""

        with self._upload_lock:
            return self._upload_locked(payload, broadcast=broadcast)

    def replace_artifact_text(
        self,
        artifact_id: str,
        content: str,
        *,
        broadcast: Broadcast | None = None,
    ) -> dict:
        """Publish an exact Artifact version through the upload transaction.

        Unlike the public upload surface, this trusted path preserves an
        existing relative filename, including a nested one.  It still uses
        the same durable snapshot/live/SQLite journal, and it cannot create or
        retarget an Artifact from caller-provided scope fields.
        """

        if not isinstance(content, str):
            raise ArtifactOperationError(400, "content must be a string")
        with self._upload_lock:
            artifact = self.store.get_artifact(artifact_id)
            if not artifact:
                raise ArtifactOperationError(404, "artifact not found")
            uploaded = self._upload_locked(
                {"content_text": content},
                broadcast=broadcast,
                exact_artifact=artifact,
            )
            # Keep the identity returned to the trusted editor inside the same
            # writer critical section.  Re-reading the head after releasing
            # this lock could report a later writer's version as this save.
            current = self.store.get_artifact(artifact_id)
            if not current or not current.get("latest_version_id"):
                raise ArtifactOperationError(500, "artifact version was not recorded")
            return {**uploaded, "version_id": current["latest_version_id"]}

    def _upload_locked(
        self,
        payload: dict,
        *,
        broadcast: Broadcast | None = None,
        exact_artifact: dict[str, Any] | None = None,
        raw_override: bytes | None = None,
        restore_source_version_id: str | None = None,
        materialise_source_version_id: str | None = None,
        producing_cell_id: str | None = None,
    ) -> dict:
        """Decode and register one JSON/base64 upload as a versioned artifact.

        The ordering is the contract. This used to be
        `target.write_bytes(raw)` followed by the same-name lookup and then
        `save_artifact`, whose scope resolution can still refuse -- so a
        `project_id` that did not match the frame's left the previous version's
        row naming a path whose bytes were now the *rejected* upload's. That is
        client-reachable rather than theoretical: `app.js` sends
        `S.project || undefined` and this method defaults the field to
        `"default"`, so an upload into a non-default-project session with the
        field omitted takes exactly that branch.

        Now every refusal happens first and the bytes are durably staged beside
        the target.  The immutable snapshot and live file are then published by
        a callback inside the repository savepoint, before the new head becomes
        visible; a durable journal lets startup either finish committed cleanup
        or restore the previous live file after an interrupted publish.  A
        handled failure leaves the previous live bytes, Artifact head, checksum,
        version count and event count all unchanged.
        """
        filename = (
            exact_artifact.get("filename")
            if exact_artifact is not None
            else payload.get("filename") or f"upload-{uuid.uuid4().hex[:8]}"
        )
        frame_id = (
            exact_artifact.get("root_frame_id")
            if exact_artifact is not None
            else payload.get("frame_id")
        )
        workspace_frame_id = payload.get("workspace_frame_id")
        if workspace_frame_id is None and frame_id:
            scope = self.store.resolve_frame_scope(str(frame_id))
            workspace_frame_id = scope.get("root_frame_id") or frame_id
        # `None` when the client said nothing, not `"default"`.
        #
        # `artifact_write_scope` treats a non-None `project_id` as an assertion
        # about the frame's project and refuses when the two disagree -- which
        # is right. Defaulting here turned "the client did not say" into "the
        # client said `default`", so uploading into any session outside the
        # `default` project raised `project_id conflicts with producer frame`
        # from a request that named no project at all. Every session in a real
        # project was un-uploadable-to. The resolver already falls back to
        # `"default"` itself when there is no producer frame, so the frameless
        # case is unchanged.
        project_id = (
            exact_artifact.get("project_id")
            if exact_artifact is not None
            else payload.get("project_id")
        )
        raw = raw_override if raw_override is not None else self._upload_bytes(payload)

        if_exists = "version"
        if exact_artifact is not None:
            root, target, stored_filename = self._exact_artifact_target(exact_artifact)
        else:
            if_exists = self._upload_if_exists(payload)
            if if_exists == "rename":
                filename = self._free_upload_name(
                    filename,
                    frame_id=frame_id,
                    workspace_frame_id=workspace_frame_id,
                    project_id=project_id,
                )
            root, target, stored_filename = self._upload_target(
                frame_id=workspace_frame_id,
                filename=filename,
                exact=False,
            )
        try:
            live_parent = self._open_upload_parent(root, target, create=True)
        except (OSError, RuntimeError) as error:
            record_diagnostic(error, surface="artifacts:upload:secure_parent")
            raise ArtifactOperationError(500, "upload staging failed") from error
        with live_parent:
            return self._upload_locked_in_parent(
                payload,
                raw=raw,
                target=target,
                stored_filename=stored_filename,
                frame_id=frame_id,
                workspace_frame_id=workspace_frame_id,
                project_id=project_id,
                live_parent=live_parent,
                broadcast=broadcast,
                exact_artifact=exact_artifact,
                restore_source_version_id=restore_source_version_id,
                materialise_source_version_id=materialise_source_version_id,
                producing_cell_id=producing_cell_id,
                if_exists=if_exists,
            )

    #: What an upload whose name is taken does. ``version`` (the default, and
    #: what every caller got before UP-3) publishes a new version of the
    #: existing Artifact; ``error`` refuses with 409 ``artifact_exists`` so
    #: the client can ask the person; ``rename`` stores it under the first
    #: free ``name-2.ext``.
    UPLOAD_IF_EXISTS = ("version", "error", "rename")

    @classmethod
    def _upload_if_exists(cls, payload: dict) -> str:
        value = payload.get("if_exists")
        if value in (None, ""):
            return "version"
        if value not in cls.UPLOAD_IF_EXISTS:
            raise ArtifactOperationError(
                400,
                "if_exists must be one of " + ", ".join(cls.UPLOAD_IF_EXISTS),
            )
        return str(value)

    @staticmethod
    def _numbered_name(name: str, number: int) -> str:
        """``data.csv`` → ``data-2.csv``; a compression suffix stays last."""
        stem, suffix = os.path.splitext(name)
        if suffix.lower() in {".gz", ".bz2", ".xz", ".zst", ".zip"}:
            inner_stem, inner = os.path.splitext(stem)
            if inner and inner_stem:
                stem, suffix = inner_stem, inner + suffix
        if not stem:
            stem, suffix = name, ""
        return f"{stem}-{number}{suffix}"

    def _free_upload_name(
        self,
        filename: Any,
        *,
        frame_id: Any,
        workspace_frame_id: Any,
        project_id: Any,
    ) -> str:
        """The first name in this scope that neither an Artifact nor a file uses.

        Runs under the upload lock, so no other upload can take the name
        between this check and the publish; a scope the write would refuse is
        left for the write to report.
        """
        name = Path(str(filename)).name
        try:
            _explicit, root_frame_id, scope_project = self.store.artifact_write_scope(
                frame_id=frame_id, project_id=project_id
            )
        except ValueError:
            return name
        for number in range(1, 1000):
            candidate = name if number == 1 else self._numbered_name(name, number)
            _root, target, _stored = self._upload_target(
                frame_id=workspace_frame_id, filename=candidate, exact=False
            )
            taken = self.store.artifact_by_scope_filename(
                candidate,
                root_frame_id=root_frame_id,
                project_id=scope_project,
            ) is not None or os.path.lexists(target)
            if not taken:
                return candidate
        raise ArtifactOperationError(
            409, "no free name is left for this upload", "artifact_exists"
        )

    def _upload_locked_in_parent(
        self,
        payload: dict,
        *,
        raw: bytes,
        target: Path,
        stored_filename: str,
        frame_id: str | None,
        workspace_frame_id: str | None,
        project_id: str | None,
        live_parent: _PinnedUploadDirectory,
        broadcast: Broadcast | None,
        exact_artifact: dict[str, Any] | None,
        restore_source_version_id: str | None,
        materialise_source_version_id: str | None,
        producing_cell_id: str | None,
        if_exists: str = "version",
    ) -> dict:
        """Run one upload using only the pinned live-parent descriptor."""

        target_exists = self._upload_path_exists(target, live_parent)
        if target_exists:
            if materialise_source_version_id is not None:
                raise FileExistsError(
                    f"{stored_filename!r} already exists in this session's "
                    "workspace; materialising would overwrite it. Pass "
                    "filename= to choose another name."
                )
            if stat.S_ISDIR(live_parent.lstat(target).st_mode):
                raise ArtifactOperationError(409, "upload target is a directory")

        # Both of these can refuse, and neither touches disk.
        try:
            _explicit, root_frame_id, project_id = self.store.artifact_write_scope(
                frame_id=frame_id, project_id=project_id
            )
        except ValueError as conflict:
            # A scope disagreement is the caller's, not the daemon's. It used to
            # leave the repository as a bare `ValueError`, reach the dispatcher's
            # catch-all and be answered `500 internal_error` -- so a client that
            # named the wrong project was told the server had broken, with
            # nothing to act on. The message is the repository's own and names
            # only field names.
            raise ArtifactOperationError(409, str(conflict)) from conflict
        existing = exact_artifact
        if existing is None:
            existing = self.store.artifact_by_scope_filename(
                target.name,
                root_frame_id=root_frame_id,
                project_id=project_id,
            )
        if materialise_source_version_id is not None and existing is not None:
            raise FileExistsError(
                f"{stored_filename!r} already exists in this session; "
                "materialising would create a duplicate Artifact"
            )
        if if_exists == "error" and (
            target_exists or (existing or {}).get("latest_version_id") is not None
        ):
            # UP-3: the person decides between a new version and a second
            # file; nothing has been staged yet, so the refusal is free. A name
            # without a current version is not listed here, so nothing is asked.
            raise ArtifactOperationError(
                409,
                f"a file named {stored_filename!r} already exists in this session",
                "artifact_exists",
            )

        previous_file: _PinnedUploadFile | None = None
        previous_bytes: bytes | None = None
        if exact_artifact is not None and existing is not None:
            previous_version_id = existing.get("latest_version_id")
            previous = (
                self.store.version_meta(previous_version_id)
                if previous_version_id
                else None
            )
            if not isinstance(previous, dict):
                raise ArtifactOperationError(
                    409, "artifact head metadata is inconsistent"
                )
            expected_checksum = str(previous.get("checksum") or "")
            expected_size = previous.get("size_bytes")
            if not expected_checksum or expected_size is None:
                raise ArtifactOperationError(
                    409, "artifact head metadata is inconsistent"
                )
            try:
                previous_file = _PinnedUploadFile.open_existing(live_parent, target)
                previous_bytes = previous_file.verified_bytes(
                    size_bytes=int(expected_size),
                    checksum=expected_checksum,
                )
                live_parent.assert_current()
            except OSError as error:
                if previous_file is not None:
                    previous_file.close()
                    previous_file = None
                record_diagnostic(error, surface="artifacts:upload:previous_live")
                if restore_source_version_id is not None:
                    raise ArtifactRestoreRefused(
                        "workspace file has unversioned changes; save them before restore"
                    ) from error
                raise ArtifactOperationError(500, "upload staging failed") from error
            try:
                if not previous.get("snapshot_path"):
                    self.write_version_snapshot(
                        str(previous_version_id),
                        stored_filename,
                        data=previous_bytes,
                    )
                frozen = self.store.version_meta(previous_version_id)
                if not isinstance(frozen, dict) or frozen.get(
                    "artifact_id"
                ) != existing.get("artifact_id"):
                    raise OSError("previous Artifact snapshot was not recorded")
                _snapshot, frozen_bytes = ArtifactRestoreService(
                    store=self.store,
                    primary_snapshot_dir=self.versions_dir(),
                    trusted_snapshot_dirs=trusted_snapshot_roots(self.data_dir),
                    resolve_live_path=self.restore_live_path,
                ).verified_snapshot_bytes(frozen)
                if frozen_bytes != previous_bytes:
                    raise OSError("previous Artifact snapshot bytes changed")
            except Exception as error:
                previous_file.close()
                previous_file = None
                record_diagnostic(error, surface="artifacts:upload:previous_snapshot")
                # Crash recovery needs this immutable copy if the process dies
                # after live publication but before SQLite commits.  Verify
                # both pre-existing and newly backfilled snapshots before
                # creating any stage or journal; the legacy backfill helper is
                # best-effort and may otherwise swallow the disk error.
                raise ArtifactOperationError(500, "upload staging failed") from error

        # Both stages happen before any row exists, so everything that can fail
        # on the way in fails while nothing is visible: no version, no live
        # file, no event. The old order committed the row first and then wrote
        # the snapshot through a call that swallows `OSError`, which is how a
        # successful-looking upload produced a version no restore could read.
        staged = target.with_name(f"{target.name}.{uuid.uuid4().hex[:8]}.part")
        pending: Path | None = None
        staged_file: _PinnedUploadFile | None = None
        version_stage: _PinnedVersionStage | None = None
        try:
            staged_file = _PinnedUploadFile.create(live_parent, staged)
            staged_file.write(raw)
            staged_file.verified_bytes(
                size_bytes=len(raw),
                checksum=hashlib.sha256(raw).hexdigest(),
            )
            self._fsync_directory(staged.parent, live_parent)
            version_stage = self._stage_version_bytes_pinned(target.name, raw)
            pending = version_stage.path
            live_parent.assert_current()
        except OSError as error:
            if staged_file is not None:
                staged_file.close()
            if previous_file is not None:
                previous_file.close()
            self._remove_upload_path(staged, live_parent)
            if pending is not None:
                if version_stage is not None:
                    version_stage.directory.unlink(pending, missing_ok=True)
                    version_stage.close()
                else:
                    pending.unlink(missing_ok=True)
            record_diagnostic(error, surface="artifacts:upload:stage")
            raise ArtifactOperationError(500, "upload staging failed") from error
        journal_payload: dict[str, Any] | None = None

        def publish(version_id: str, artifact_id: str) -> str:
            nonlocal journal_payload
            safe = re.sub(r"[^A-Za-z0-9._-]+", "_", target.name or "artifact")
            if version_stage is None:
                raise OSError("upload snapshot stage descriptor is unavailable")
            final = version_stage.directory.path / f"{version_id}__{safe}"
            journal = version_stage.directory.path / f".upload-{version_id}.json"
            backup = target.with_name(f".{target.name}.upload-{version_id}.backup")
            if previous_file is not None and previous_bytes is not None:
                verified_previous = previous_file.verified_bytes(named_as=target)
                if verified_previous != previous_bytes:
                    raise OSError("exact Artifact target changed before publication")
                previous_live = {
                    "had_live": True,
                    "previous_kind": "regular",
                    "previous_size_bytes": len(previous_bytes),
                    "previous_checksum": hashlib.sha256(previous_bytes).hexdigest(),
                }
            else:
                previous_live = self._describe_upload_live(
                    target,
                    live_parent,
                    reject_aliases=exact_artifact is not None,
                )
            if staged_file is None:
                raise OSError("upload stage descriptor is unavailable")
            if version_stage is None or pending is None:
                raise OSError("upload snapshot stage descriptor is unavailable")
            staged_status = os.fstat(staged_file.fd)
            final_status = os.fstat(version_stage.file.fd)
            raw_payload: dict[str, Any] = {
                "schema_version": 4,
                "artifact_id": artifact_id,
                "version_id": version_id,
                "frame_id": frame_id,
                "workspace_frame_id": workspace_frame_id,
                "previous_version_id": (
                    existing.get("latest_version_id") if existing else None
                ),
                "previous_updated_at": existing.get("updated_at") if existing else None,
                "previous_filename": existing.get("filename") if existing else None,
                "previous_content_type": (
                    existing.get("content_type") if existing else None
                ),
                "target": str(target),
                "staged": str(staged),
                "pending": str(pending),
                "final": str(final),
                "backup": str(backup),
                "target_parent_dev": live_parent.identity[0],
                "target_parent_ino": live_parent.identity[1],
                "published_dev": int(staged_status.st_dev),
                "published_ino": int(staged_status.st_ino),
                "final_dev": int(final_status.st_dev),
                "final_ino": int(final_status.st_ino),
                **previous_live,
                "size_bytes": len(raw),
                "checksum": hashlib.sha256(raw).hexdigest(),
            }
            self._write_upload_journal(journal, raw_payload)
            try:
                journal_payload = self._validated_upload_journal(journal, raw_payload)
            except BaseException:
                # Nothing is published yet, and the daemon does not start with a
                # journal that it cannot verify.
                journal.unlink(missing_ok=True)
                raise
            if (
                journal_payload["target_parent_dev"],
                journal_payload["target_parent_ino"],
            ) != live_parent.identity:
                raise OSError("upload journal parent identity is inconsistent")
            live_parent.assert_current()
            self._promote_version_stage(
                version_stage,
                final,
                size_bytes=len(raw),
                checksum=hashlib.sha256(raw).hexdigest(),
            )
            staged_file.verified_bytes(
                named_as=staged,
                size_bytes=len(raw),
                checksum=hashlib.sha256(raw).hexdigest(),
            )
            if journal_payload["had_live"]:
                if not self._upload_path_matches_previous(
                    target, journal_payload, live_parent
                ):
                    raise OSError("upload target changed before publication")
                live_parent.replace(target, backup)
                if previous_file is not None:
                    previous_file.verified_bytes(named_as=backup)
            live_parent.replace(staged, target)
            staged_file.verified_bytes(
                named_as=target,
                size_bytes=len(raw),
                checksum=hashlib.sha256(raw).hexdigest(),
            )
            live_parent.assert_current()
            self._fsync_directory(target.parent, live_parent)
            return str(final)

        try:
            if restore_source_version_id is not None:
                if existing is None:
                    raise ArtifactRestoreRefused("artifact restore target not found")
                record = self.store.record_artifact_restore(
                    artifact_id=existing["artifact_id"],
                    source_version_id=restore_source_version_id,
                    expected_latest_version_id=str(
                        existing.get("latest_version_id") or ""
                    ),
                    version_id=f"v-{uuid.uuid4().hex[:12]}",
                    path=str(target),
                    snapshot_path=None,
                    size_bytes=len(raw),
                    checksum=hashlib.sha256(raw).hexdigest(),
                    frame_id=frame_id,
                    root_frame_id=existing.get("root_frame_id"),
                    project_id=existing.get("project_id"),
                    publish=publish,
                )
            elif materialise_source_version_id is not None:
                record = self.store.materialise_artifact_version(
                    source_version_id=materialise_source_version_id,
                    artifact_id=f"a-{uuid.uuid4().hex[:12]}",
                    version_id=f"v-{uuid.uuid4().hex[:12]}",
                    filename=stored_filename,
                    path=str(target),
                    snapshot_path=None,
                    frame_id=frame_id,
                    root_frame_id=str(root_frame_id or ""),
                    project_id=str(project_id or "default"),
                    producing_cell_id=producing_cell_id,
                    publish=publish,
                )
            else:
                record = self.store.commit_artifact_upload(
                    path=str(target),
                    filename=stored_filename,
                    content_type=_content_type_for_bytes(
                        (
                            (
                                exact_artifact.get("content_type")
                                or self.guess_content_type(stored_filename)
                            )
                            if exact_artifact is not None
                            else self.guess_content_type(target.name)
                        ),
                        raw[:2],
                    ),
                    size_bytes=len(raw),
                    checksum=hashlib.sha256(raw).hexdigest(),
                    frame_id=frame_id,
                    project_id=project_id,
                    artifact_id=(existing["artifact_id"] if existing else None),
                    expected_previous_version_id=(
                        existing.get("latest_version_id") if existing else None
                    ),
                    expected_previous_updated_at=(
                        existing.get("updated_at") if existing else None
                    ),
                    publish=publish,
                )
        except BaseException as error:
            try:
                if journal_payload is not None:
                    self._abort_upload(
                        journal_payload,
                        live_parent,
                        previous_file=previous_file,
                        previous_bytes=previous_bytes,
                        staged_file=staged_file,
                        version_stage=version_stage,
                    )
                else:
                    self._remove_upload_path(staged, live_parent)
                    if pending is not None:
                        if version_stage is not None:
                            version_stage.directory.unlink(pending, missing_ok=True)
                        else:
                            pending.unlink(missing_ok=True)
            except BaseException as recovery_error:
                record_diagnostic(
                    recovery_error, surface="artifacts:upload:abort_recovery"
                )
                if staged_file is not None:
                    staged_file.close()
                if previous_file is not None:
                    previous_file.close()
                if version_stage is not None:
                    version_stage.close()
                raise
            if staged_file is not None:
                staged_file.close()
            if previous_file is not None:
                previous_file.close()
            if version_stage is not None:
                version_stage.close()
            if not isinstance(error, Exception):
                raise
            if isinstance(error, ArtifactRestoreRefused):
                raise
            if isinstance(error, ArtifactOperationError):
                raise
            record_diagnostic(error, surface="artifacts:upload:commit")
            raise ArtifactOperationError(500, "upload commit failed") from error

        if journal_payload is not None:
            try:
                if staged_file is None:
                    raise OSError("upload stage descriptor is unavailable")
                if version_stage is None:
                    raise OSError("upload snapshot stage descriptor is unavailable")
                staged_file.verified_bytes(
                    named_as=target,
                    size_bytes=len(raw),
                    checksum=hashlib.sha256(raw).hexdigest(),
                )
                if previous_file is not None:
                    previous_file.verified_bytes(named_as=journal_payload["backup"])
                version_stage.file.verified_bytes(
                    named_as=journal_payload["final"],
                    size_bytes=len(raw),
                    checksum=hashlib.sha256(raw).hexdigest(),
                )
                version_stage.directory.assert_current()
                live_parent.assert_current()
            except OSError as error:
                try:
                    self._abort_upload(
                        journal_payload,
                        live_parent,
                        previous_file=previous_file,
                        previous_bytes=previous_bytes,
                        staged_file=staged_file,
                        version_stage=version_stage,
                    )
                finally:
                    if staged_file is not None:
                        staged_file.close()
                    if previous_file is not None:
                        previous_file.close()
                    if version_stage is not None:
                        version_stage.close()
                record_diagnostic(error, surface="artifacts:upload:post_commit_verify")
                raise ArtifactOperationError(
                    500, "upload commit could not be verified"
                ) from error
            try:
                # A cleanup failure is recoverable from the retained journal,
                # but a detached parent is not a successful publication: the
                # committed row would name a pathname that no longer reaches
                # the inode whose bytes were verified above.
                live_parent.assert_current()
                self._remove_new_upload_path(
                    journal_payload["staged"], journal_payload, live_parent
                )
                self._remove_new_upload_path(
                    journal_payload["pending"],
                    journal_payload,
                    version_stage.directory if version_stage is not None else None,
                    pinned=version_stage.file if version_stage is not None else None,
                )
                backup = journal_payload["backup"]
                if self._upload_path_exists(backup, live_parent):
                    if previous_file is not None:
                        previous_file.verified_bytes(named_as=backup)
                    elif not self._upload_path_matches_previous(
                        backup, journal_payload, live_parent
                    ):
                        raise OSError("upload backup changed before cleanup")
                    self._remove_upload_path(backup, live_parent)
                live_parent.assert_current()
                journal_payload["journal"].unlink(missing_ok=True)
                self._fsync_directory(journal_payload["journal"].parent)
            except OSError as error:
                # The committed row, final snapshot, and live bytes are already
                # coherent. Keeping the journal is intentional: startup will
                # verify both copies and finish this idempotent cleanup.
                record_diagnostic(error, surface="artifacts:upload:cleanup")
                try:
                    live_parent.assert_current()
                except OSError:
                    if staged_file is not None:
                        staged_file.close()
                    if previous_file is not None:
                        previous_file.close()
                    if version_stage is not None:
                        version_stage.close()
                    raise ArtifactOperationError(
                        500, "upload commit could not be verified"
                    ) from error
        if staged_file is not None:
            staged_file.close()
        if previous_file is not None:
            previous_file.close()
        if version_stage is not None:
            version_stage.close()
        try:
            self._notify(
                frame_id,
                {
                    "type": "artifact_created",
                    "artifact": {
                        "id": record["artifact_id"],
                        "filename": stored_filename,
                        "content_type": record.get("content_type"),
                        "root_frame_id": frame_id,
                    },
                },
                broadcast,
            )
        except Exception as error:  # projection failure cannot undo a commit
            record_diagnostic(error, surface="artifacts:upload:notification")
        return {
            "artifact_id": record["artifact_id"],
            "id": record["artifact_id"],
            "filename": stored_filename,
        }

    def delete(
        self,
        artifact_id: str,
        *,
        broadcast: Broadcast | None = None,
    ) -> dict:
        with self._upload_lock:
            return self._delete_locked(artifact_id, broadcast=broadcast)

    def _delete_locked(
        self,
        artifact_id: str,
        *,
        broadcast: Broadcast | None = None,
    ) -> dict:
        """Delete an artifact, reclaim unreferenced files, and notify its frame."""
        artifact = self.store.get_artifact(artifact_id)
        try:
            stale_paths = self.store.delete_artifact(artifact_id)
        except ArtifactDeliveryReferenceError as error:
            raise ArtifactOperationError(
                409,
                "Artifact is still referenced by a completion message; "
                "delete the owning session instead",
            ) from error
        root_frame_id = artifact.get("root_frame_id") if artifact else None
        trusted_roots = [self.versions_dir()]
        if root_frame_id:
            trusted_roots.append(self.workspace_for(root_frame_id))
        else:
            trusted_roots.append(self.data_dir / "uploads")
        self._unlink_stored(stale_paths, trusted_roots)
        self._notify(
            root_frame_id,
            {
                "type": "artifact_created",
                "root_frame_id": root_frame_id,
            },
            broadcast,
        )
        return {"ok": True}

    def _unlink_stored(self, paths: Iterable[str], trusted_roots: list[Path]) -> None:
        """Delete files that no version refers to any more, if they are in one of these."""
        versions_root = self.versions_dir().resolve()
        for path in paths:
            try:
                candidate = Path(os.path.abspath(Path(path).expanduser()))
                if lstat_is_symlink(candidate):
                    continue
                resolved = candidate.resolve(strict=False)
                allowed: Path | None = None
                for root in trusted_roots:
                    lexical_root = Path(os.path.abspath(root))
                    resolved_root = root.resolve()
                    if (
                        candidate == lexical_root or lexical_root in candidate.parents
                    ) and (
                        resolved == resolved_root or resolved_root in resolved.parents
                    ):
                        allowed = resolved_root
                        break
                if allowed is None:
                    continue
                # R1-ART-17: removed inside its folder, opened below the
                # trusted root without following a link and held, so a
                # folder swapped for a link after the checks above is
                # refused rather than followed.
                parts = resolved.relative_to(allowed).parts
                try:
                    unlink_file_nofollow(allowed, parts)
                finally:
                    # R1-ART-23: a snapshot's sidecars go with it, as they do
                    # when the whole session is deleted; only in snapshot
                    # storage, where a name with the suffix is never the user's.
                    if allowed == versions_root:
                        for suffix in SNAPSHOT_SIDECAR_SUFFIXES:
                            try:
                                unlink_file_nofollow(
                                    allowed, (*parts[:-1], parts[-1] + suffix)
                                )
                            except OSError:
                                pass
            except OSError:
                pass

    def capture_background(
        self,
        session: ArtifactSession,
        exec_id: str,
        before: WorkspaceSnapshot,
        emit: EventSink,
        kernel: Mapping[str, Any] | None = None,
    ) -> list[dict]:
        """Register what one finished background cell wrote (ART-5).

        Foreground capture diffs the workspace around each Cell, so a file an
        ``exec_background`` job wrote between Cells was never captured: its
        figures and tables existed on disk while the completion claimed them
        and the Artifact list did not. The job's lifetime snapshots at launch
        and calls this when it ends. Bytes a foreground Cell already captured
        (same name, same checksum as the head) are not versioned again.

        Unless the list is wrong about where they were computed. It says nothing
        when the job saved the file itself, or when a run that ended first found
        it. And it can name the wrong machine when two runs wrote the file, or when
        this one did while another was registering it.

        A job can take hours, and the workspace is not its own: the agent goes on,
        and people do. So a file names a machine only if it is known who wrote it.
        ``kernel`` tells which one the job ran in.
        """
        after, changed = self._look_what_changed(session, before)
        own: _Remote = []
        if isinstance(before, _Baseline) and before.wrote:
            own = before.remote
        environments: dict[str, str | None] = {}

        def environment(remote: _Remote) -> str | None:
            """What is known of the job's kernel is true of its own files only."""
            key = json.dumps([remote is own, remote], default=str)
            if key not in environments:
                environments[key] = self._background_environment(
                    kernel if remote is own else None, remote
                )
            return environments[key]

        if own:
            # Before asking whose a file is, as in ``capture``.
            environment(own)
        records: list[dict] = []
        for raw in sorted(changed):
            path = Path(raw)
            try:
                with self._only_one_registers(raw):
                    listed = self._listed_version(session, path)
                    remote = self._computed_where(session, before, raw, after[raw], own)
                    if listed is not None and (
                        remote is None
                        or remote == self._listed_where(listed)
                        or not self._is_new(before, listed)
                    ):
                        continue
                    record = self.register_file(
                        session,
                        path,
                        exec_id,
                        emit,
                        env_snapshot_id=environment(remote) if remote else None,
                        reuse_matching_head=remote is None,
                    )
            except Exception as error:  # noqa: BLE001 — one file never blocks the rest
                record_diagnostic(error, surface="artifacts:capture:background")
                continue
            if record is not None:
                records.append(record)
        return records

    def snapshot(
        self, workspace: Path, *, background: bool = False
    ) -> WorkspaceSnapshot:
        """Take stock of the workspace before a run, which others get to know of."""
        baseline = _Baseline(
            self._claim_workspace_key(workspace), background=background
        )
        with baseline.looking:
            with self._baseline_lock:
                for run in self._open_baselines.values():
                    if run.workspace == baseline.workspace and not run.over:
                        run.alone = baseline.alone = False
                # Before the walk: files can arrive in a part that it has passed.
                self._open_baselines[id(baseline)] = baseline
            baseline.update(self._file_identities(workspace))
        return baseline

    def _file_identities(self, workspace: Path) -> WorkspaceSnapshot:
        """Return kernel-owned file identities for deliverable change detection.

        An mtime alone is caller-controlled: ``os.utime`` and ``copy2`` can
        restore it after replacing bytes. Device/inode/size plus kernel-owned
        ctime detects replacement and ordinary in-place writes. WSL can defer
        that ctime update within one filesystem tick, so *there* bounded files
        also carry a content digest; on a filesystem whose ctime is
        authoritative the boundary stays proportional to directory entries
        rather than to workspace bytes. Multi-gigabyte scientific inputs retain
        the constant-I/O metadata path everywhere.
        """
        result: WorkspaceSnapshot = {}
        try:
            repo_roots = {git_dir.parent for git_dir in workspace.rglob(".git")}
        except OSError:
            repo_roots = set()
        for path in workspace.rglob("*"):
            if ignored_artifact_path(path.relative_to(workspace)):
                continue
            if repo_roots and any(root in path.parents for root in repo_roots):
                continue
            fingerprint = self._live_fingerprint(path)
            if fingerprint is not None:
                result[str(path)] = fingerprint
        return result

    def _look_what_changed(
        self,
        session: ArtifactSession,
        before: WorkspaceSnapshot,
        produced: Iterable[str] = (),
    ) -> tuple[WorkspaceSnapshot, list[str]]:
        """What the workspace is after a run, and which files that has changed."""
        with before.looking if isinstance(before, _Baseline) else nullcontext():
            after = self._file_identities(session.workspace)
            changed = self._changed_since(before, after)
            self._settle_run(session, before, after, changed, produced)
        return after, changed

    def _settle_run(
        self,
        session: ArtifactSession,
        before: WorkspaceSnapshot,
        after: WorkspaceSnapshot,
        changed: list[str],
        produced: Iterable[str] = (),
    ) -> None:
        """Note which files a run that is over surely wrote, and tell the others.

        ``produced`` are files that the caller knows to be the run's, besides its
        evidence. The others get to know the identity that a file has now: once it
        has another one, it is no longer this run's work.
        """
        if not isinstance(before, _Baseline):
            return
        names = {*produced, *(before.evidence.written if before.evidence else ())}
        wrote = {str(session.workspace / os.path.normpath(name)) for name in names}
        with self._baseline_lock:
            before.lists = set(changed)
            before.wrote = wrote.intersection(changed)
            before.over = True
            for run in self._open_baselines.values():
                if run is before or run.workspace != before.workspace:
                    continue
                for path in before.wrote:
                    left = run.left.setdefault(path, {})
                    left[after[path]] = [] if after[path] in left else before.remote

    def _computed_where(
        self,
        session: ArtifactSession,
        before: WorkspaceSnapshot,
        path: str,
        identity: WorkspaceFileState,
        own: _Remote,
    ) -> _Remote | None:
        """Where a changed file was computed, or ``None`` if nobody can tell.

        Comparing the workspace with what it was does not tell who changed it:
        whatever ran meanwhile did so, too. A file is the work of the run that
        surely wrote it, for as long as it is as that run left it. If two did,
        a sub-agent's Cell being one as well, nobody knows who came last, and it
        names no machine.

        ``identity`` is what the file was when the run was over, and ``own`` where
        that had its results computed. Another one may have written to the file
        since, so ask right before it is registered.
        """
        by_sub_agent = self._remote_of_sub_agent(session, Path(path))
        if not isinstance(before, _Baseline):
            return by_sub_agent
        now = self._live_fingerprint(Path(path))
        with self._baseline_lock:
            by_other = before.left.get(path, {}).get(now) if now is not None else None
        by_itself = own if now == identity and path in before.wrote else None
        known = [one for one in (by_itself, by_other, by_sub_agent) if one is not None]
        if len(known) > 1:
            return []
        return known[0] if known else None

    def _sub_agent_at_work(self, session: ArtifactSession, since: float) -> bool:
        """Whether a sub-agent could have written files here since that time."""
        ran_since = self._ask_sub_agents(session, "ran_since")
        return ran_since is not None and bool(ran_since(since))

    def _remote_of_sub_agent(
        self, session: ArtifactSession, path: Path
    ) -> _Remote | None:
        """What the sub-agent's Cell that wrote the file had computed elsewhere.

        ``None`` when none did, or when the file has changed since.
        """
        remote_for = self._ask_sub_agents(session, "remote_for")
        return remote_for(path) if remote_for is not None else None

    def _ask_sub_agents(self, session: ArtifactSession, question: str) -> Any:
        """A question to the session's sub-agents, if they are to be asked.

        With trusted delivery each of their Cells is a run with a baseline of its
        own, which registers its own files.
        """
        runner = getattr(session, "delegation_runner", None)
        ask = getattr(runner, question, None)
        return ask if callable(ask) and not self.trusted_delivery else None

    @contextmanager
    def _only_one_registers(self, path: str) -> Iterator[None]:
        """Look whether this file is on the list, and add it if not, in one go.

        Else a background Cell that ends while somebody lists a job's files for it can
        find that one is not on the list yet, and add it a second time.
        """
        with self._registered:
            self._registered.wait_for(lambda: path not in self._registering)
            self._registering.add(path)
        try:
            yield
        finally:
            with self._registered:
                self._registering.remove(path)
                self._registered.notify_all()

    def _current_version(
        self, session: ArtifactSession, path: Path
    ) -> dict[str, Any] | None:
        """The version of a file that is on the list.

        Versions are current for the branch that is open. If it is not the one of
        ``session``, nothing is known about that one, and None is the answer.
        """
        artifact = self.store.artifact_by_filename(
            str(path.relative_to(session.workspace)), session.root_frame_id, strict=True
        )
        version_id = artifact.get("latest_version_id") if artifact else None
        head = self.store.version_meta(version_id) if version_id else None
        # Asked last. If somebody switches meanwhile, the file gets a version too
        # many, and not one too few.
        branch_id = getattr(session, "branch_id", None)
        if branch_id and branch_id != self.store.active_session_branch(
            session.root_frame_id
        ):
            return None
        return head

    def _listed_version(
        self, session: ArtifactSession, path: Path
    ) -> dict[str, Any] | None:
        """The current version of a file, if the file still has its bytes."""
        head = self._current_version(session, path)
        return head if head and head.get("checksum") == self.checksum(path) else None

    def _listed_where(self, version: Mapping[str, Any]) -> _Remote:
        """Where a version says that it was computed."""
        snapshot_id = version.get("env_snapshot_id")
        snapshot = self.store.get_env_snapshot(snapshot_id) if snapshot_id else None
        return (snapshot or {}).get("remote") or []

    def _is_new(self, before: WorkspaceSnapshot, version: Mapping[str, Any]) -> bool:
        """Whether a version has other bytes than the file had before a run.

        A run did not compute the bytes that were there already. It only opened
        the file, or set its time.
        """
        began = before.started * 1000 if isinstance(before, _Baseline) else 0.0
        for earlier in self.store.list_versions(version["artifact_id"]):
            if earlier["created_at"] < began:
                return earlier["checksum"] != version["checksum"]
        return True

    def watch(self, workspace: Path, folder: str) -> WorkspaceSnapshot:
        """Take stock of a remote job's ``folder`` before the agent polls the job.

        A poll writes nowhere else, so it is not another run for those under way.
        But it gets to know, as they do, what somebody else brings in meanwhile.
        """
        poll = _Baseline(self._claim_workspace_key(workspace))
        poll.over = True
        with self._baseline_lock:
            self._open_baselines[id(poll)] = poll
        poll.update(self.files_in(workspace, folder))
        return poll

    def brought_in(
        self,
        workspace: Path,
        folder: str,
        before: WorkspaceSnapshot,
        outcome: Mapping[str, Any] | None,
        *,
        published: bool = True,
    ) -> dict[str, str | None]:
        """The files to register after a poll of a job, which began with ``watch``.

        Its own, with ``None``, and what somebody else brought in while it waited, with
        the checksum that the job's record has. A file without one there could not be
        read. A refresh, a cancel and the agent's own calls say what they bring in, and
        register it, so that is left out. ``None`` tells the poll that this has failed.
        Those can be files of another job. Nothing tells what that has left in them, and
        an empty checksum says so: it is not the one of any bytes.
        """
        after = self.files_in(workspace, folder)
        own = compute_tasks.collected_files(before, after, outcome, published=published)
        others = compute_tasks.files_of_another_poll(before, after, outcome)
        with self._baseline_lock:
            announced = dict(getattr(before, "collected", {}))
        failed = [path for path, identity in announced.items() if identity is None]
        return (
            dict.fromkeys(failed, "")
            | {
                path: checksum
                for path, checksum in others.items()
                if checksum is not None and announced.get(path) != after[path]
            }
            | dict.fromkeys(own)
        )

    def _a_run_lists(self, workspace: Path, path: str, *, soon: bool) -> bool:
        """Whether a run puts this file, as it is now, on the list by itself.

        The rule is that of ``_changed_since``, for a single file. ``soon``: a
        background run that is not over does not count.
        """
        key = self._claim_workspace_key(workspace)
        with self._baseline_lock:
            runs = [
                run for run in self._open_baselines.values() if run.workspace == key
            ]
        for run in runs:
            with run.looking:
                # Not any sooner: it can have changed before the run came to it.
                identity = self._live_fingerprint(Path(path))
                with self._baseline_lock:
                    if run.over:
                        lists = path in run.lists
                    elif soon and run.background:
                        lists = False
                    else:
                        known = (run.get(path), run.collected.get(path))
                        lists = identity not in known
            if lists:
                return True
        return False

    def files_in(self, workspace: Path, folder: str) -> WorkspaceSnapshot:
        """The identity of every file in one folder of the workspace.

        A folder that is reached through a link holds none: what lies behind it
        is somewhere else in the workspace, or outside.
        """
        root = workspace / folder
        found: WorkspaceSnapshot = {}
        if os.path.realpath(root) != os.path.join(os.path.realpath(workspace), folder):
            return found
        for parent, _folders, names in os.walk(root):
            for name in names:
                path = os.path.join(parent, name)
                identity = self._live_fingerprint(Path(path))
                if identity is not None:
                    found[path] = identity
        return found

    def _changed_since(
        self, before: WorkspaceSnapshot, after: WorkspaceSnapshot
    ) -> list[str]:
        """What a run changed, by the workspace before and after it.

        A remote job's files that somebody else brought in meanwhile are theirs
        to register, for as long as the run does not write to them.
        """
        with self._baseline_lock:
            collected = dict(getattr(before, "collected", {}))
        return [
            path
            for path, identity in after.items()
            if identity not in (before.get(path), collected.get(path))
        ]

    def expect_collected(self, workspace: Path, staging: Path, name: str) -> None:
        """Tell the runs under way of a job's files that are about to arrive.

        ``staging`` is the folder that ``hpc/<name>`` is about to be. Without this, a
        run that ended after they had arrived, and before anybody could register
        them, listed all of them as its own.
        """
        root = harvest_root_name(workspace)
        arriving: WorkspaceSnapshot = {}
        for parent, _folders, names in os.walk(staging):
            inside = os.path.relpath(parent, staging)
            for file in names:
                identity = self._live_fingerprint(Path(parent, file))
                if identity is not None:
                    there = os.path.normpath(os.path.join(root, name, inside, file))
                    arriving[str(workspace / there)] = identity
        self._tell_runs(workspace, arriving)

    def _tell_runs(
        self, workspace: Path, collected: Mapping[str, WorkspaceFileState | None]
    ) -> None:
        """Tell the runs under way of a job's files that somebody registers."""
        key = self._claim_workspace_key(workspace)
        with self._baseline_lock:
            for run in self._open_baselines.values():
                if run.workspace == key:
                    run.collected.update(collected)

    @contextmanager
    def _kept_from_runs(
        self, session: ArtifactSession, paths: Iterable[str]
    ) -> Iterator[None]:
        """Keep the runs under way from registering these files as their own.

        They are told first, since registering a large file takes seconds and a
        run can end in them. They are told as well when registering fails: such a
        run is then the last one that can put the files on the list. Those that are
        there by then are not left to it, but it may list one twice if it ends at once.
        """
        collected = {
            path: identity
            for path in paths
            if (identity := self._live_fingerprint(Path(path))) is not None
        }
        self._tell_runs(session.workspace, collected)
        try:
            yield
        except BaseException:
            self._tell_runs(session.workspace, dict.fromkeys(collected))
            for path in self._unlisted(session, collected):
                del collected[path]
            self._tell_runs(session.workspace, collected)
            raise

    @staticmethod
    def _content_fingerprints_required(path: Path | None = None) -> bool:
        """Whether the snapshot must read bytes rather than trust the metadata.

        The digest answers one filesystem. Everywhere else the kernel-owned
        ctime is authoritative, and hashing anyway is not free: the ceiling
        above is per *file*, so a workspace of ordinary sub-cap outputs is read
        in full on both sides of every Cell — measured at ~190-330x the
        metadata walk on a warm cache, and worse on WSL's own DrvFs, which is
        the slowest of the three. Paying that on macOS and ordinary Linux buys
        nothing, because the defect it guards against cannot happen there.

        The environment override is the escape hatch in both directions, since
        "coarse enough to defeat the ctime" is a property of the filesystem
        rather than of the platform, and this only names the one we have seen.
        FAT and exFAT are not named either: macOS reports their mtime as the
        ctime, so a snapshot there can miss a same-size rewrite whose mtime was
        put back unless the override is ``1``.
        """

        override = os.environ.get(CONTENT_FINGERPRINT_ENV, "").strip().lower()
        if override in ("1", "true", "yes", "on"):
            return True
        if override in ("0", "false", "no", "off"):
            return False
        return _metadata_ctime_can_lag() or (path is not None and _on_overlay(path))

    @staticmethod
    def _metadata_fingerprint(path: Path) -> WorkspaceFileState | None:
        """The digest-free identity, for a regular file that cannot be opened.

        ``lstat`` needs only search permission on the parent directory; opening
        needs read permission on the file itself. A deliverable the daemon may
        not read still has an identity worth tracking, and dropping it would
        remove it from both snapshots — so it could never register as changed,
        and one ``chmod 000`` in a Cell would hide a file from capture.
        """

        try:
            status = path.stat(follow_symlinks=False)
        except OSError:
            return None
        if not stat.S_ISREG(status.st_mode):
            return None
        return (
            int(status.st_dev),
            int(status.st_ino),
            int(status.st_size),
            int(status.st_mtime_ns),
            int(status.st_ctime_ns),
            None,
        )

    @staticmethod
    def _live_fingerprint(path: Path) -> WorkspaceFileState | None:
        """Identity of the exact regular live file a child already captured."""

        try:
            # O_NONBLOCK is load-bearing, not hygiene: this walks a directory
            # tree the agent controls, and `os.open` on a writer-less FIFO
            # blocks forever. The `S_ISREG` rejection that used to make every
            # non-regular entry free now runs *after* the open, so it cannot
            # save us. `lstat` never blocked; neither may this.
            descriptor = os.open(
                path,
                os.O_RDONLY
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_NONBLOCK", 0),
            )
        except OSError:
            return ArtifactManager._metadata_fingerprint(path)
        try:
            status = os.fstat(descriptor)
            if not stat.S_ISREG(status.st_mode):
                return None
            # A root daemon can read a mode-000 file that the worker identity
            # cannot. Keep the metadata-only identity an unreadable file gets
            # elsewhere, so its fingerprint does not depend on who runs the
            # daemon. This only decides the snapshot identity; it does not
            # stop the bytes from being captured.
            if not status.st_mode & (stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH):
                return ArtifactManager._metadata_fingerprint(path)
            digest = None
            if int(
                status.st_size
            ) <= _MAX_WORKSPACE_FINGERPRINT_BYTES and ArtifactManager._content_fingerprints_required(
                path
            ):
                hasher = hashlib.sha256()
                while True:
                    chunk = os.read(descriptor, 1024 * 1024)
                    if not chunk:
                        break
                    hasher.update(chunk)
                digest = hasher.hexdigest()
            return (
                int(status.st_dev),
                int(status.st_ino),
                int(status.st_size),
                int(status.st_mtime_ns),
                int(status.st_ctime_ns),
                digest,
            )
        except OSError:
            return None
        finally:
            os.close(descriptor)

    @staticmethod
    def _claim_key(path: Path | str) -> str:
        return os.path.abspath(os.fspath(path))

    @staticmethod
    def _claim_workspace_key(workspace: Path | str) -> str:
        return os.path.abspath(os.fspath(workspace))

    def _put_delegated_claim(
        self,
        path: Path,
        *,
        workspace: Path,
        failed: bool,
    ) -> None:
        fingerprint = self._live_fingerprint(path)
        if fingerprint is None:
            return
        key = self._claim_key(path)
        workspace_key = self._claim_workspace_key(workspace)
        with self._delegated_claim_lock:
            claims = self._delegated_claims.setdefault(workspace_key, {})
            if key not in claims and len(claims) >= self._DELEGATED_CLAIM_MAX:
                # Evicting the oldest claim would make a later ancestor sweep
                # assign that child's unchanged bytes to the ancestor. Once
                # exact reconciliation no longer fits, this manager remains
                # fail-closed instead of silently degrading provenance truth.
                self._delegated_claim_overflow.add(workspace_key)
                raise ArtifactOperationError(
                    500, "delegated artifact claim capacity exceeded"
                )
            claims.pop(key, None)
            claims[key] = _DelegatedCaptureClaim(
                fingerprint=fingerprint,
                failed=failed,
            )

    def claim_delegated_artifacts(
        self, artifacts: list[dict], *, workspace: Path
    ) -> None:
        """Exclude unchanged child bytes from every enclosing parent sweep."""

        for artifact in artifacts:
            path = artifact.get("storage_path")
            if path:
                self._put_delegated_claim(
                    Path(str(path)), workspace=workspace, failed=False
                )

    def claim_delegated_changes(
        self,
        workspace: Path,
        before: WorkspaceSnapshot,
        *,
        failed: bool,
    ) -> None:
        """Claim exact changed files after a child capture failure.

        A matching parent sweep must refuse rather than assign those bytes to
        the parent.  If the parent subsequently rewrites a file, its inode/
        size/mtime/ctime fingerprint changes and the stale claim is discarded.
        """

        after = self._file_identities(workspace)
        for raw_path in self._changed_since(before, after):
            self._put_delegated_claim(
                Path(raw_path), workspace=workspace, failed=failed
            )

    def _matches_delegated_claim(
        self,
        path: Path,
        *,
        workspace: Path,
        consume_success: bool,
    ) -> bool:
        key = self._claim_key(path)
        workspace_key = self._claim_workspace_key(workspace)
        current = self._live_fingerprint(path)
        with self._delegated_claim_lock:
            claims = self._delegated_claims.get(workspace_key, {})
            claim = claims.get(key)
            if claim is not None and current != claim.fingerprint:
                claims.pop(key, None)
            elif claim is not None and not claim.failed and consume_success:
                # A nested child sweep must leave the claim for higher
                # ancestors. The root Web sweep is the terminal consumer; once
                # it skipped these exact bytes the entry can be reclaimed.
                claims.pop(key, None)
            if not claims:
                self._delegated_claims.pop(workspace_key, None)
        if claim is None or current != claim.fingerprint:
            return False
        if claim.failed:
            raise ArtifactOperationError(500, "delegated artifact capture failed")
        return True

    def _without_delegated_claims(
        self, paths: list[Path], workspace: Path, *, consume_success: bool
    ) -> list[Path]:
        """The ones that no sub-agent has registered itself. Raises if one has failed."""

        workspace_key = self._claim_workspace_key(workspace)
        with self._delegated_claim_lock:
            claim_overflow = workspace_key in self._delegated_claim_overflow
        if paths and claim_overflow:
            raise ArtifactOperationError(
                500, "delegated artifact claim capacity exceeded"
            )
        return [
            path
            for path in paths
            if not self._matches_delegated_claim(
                path, workspace=workspace, consume_success=consume_success
            )
        ]

    def delegated_cell_hooks(
        self,
        session: ArtifactSession,
        producer_frame_id: str,
        emit: EventSink,
    ) -> DelegatedCellCaptureHooks:
        """Build the Web-owned capture boundary for one delegated Agent."""

        return DelegatedCellCaptureHooks(self, session, producer_frame_id, emit)

    def _prevalidate_receipt_lineage(
        self,
        session: ArtifactSession,
        receipts: Mapping[str, Mapping[str, Any]],
    ) -> dict[str, list[str]]:
        """Validate the complete receipt lineage set before any publication.

        Compute submission already resolves inputs inside the owning session,
        but a durable job row or compatibility manager can outlive that check.
        Revalidate the returned identities against the capture session here so
        a foreign/dangling input on receipt N cannot leave receipts 1..N-1
        published.  The repository repeats this check inside its savepoint to
        close the validation-to-insert race.
        """

        result: dict[str, list[str]] = {}
        for filename, receipt in receipts.items():
            source = receipt.get("source")
            if not isinstance(source, Mapping):
                raise ArtifactOperationError(
                    500, "Host Artifact receipt lineage evidence is invalid"
                )
            input_versions = _remote_receipt_input_versions(source)
            for version_id in input_versions:
                try:
                    metadata = self.store.version_meta(version_id)
                    artifact = (
                        self.store.get_artifact(str(metadata.get("artifact_id") or ""))
                        if isinstance(metadata, Mapping)
                        else None
                    )
                except Exception as error:
                    record_diagnostic(error, surface="artifacts:capture:lineage_scope")
                    raise ArtifactOperationError(
                        500, "Host Artifact receipt lineage evidence is invalid"
                    ) from error
                if (
                    not isinstance(artifact, Mapping)
                    or artifact.get("root_frame_id") != session.root_frame_id
                    or artifact.get("project_id") != session.project_id
                ):
                    raise ArtifactOperationError(
                        500, "Host Artifact receipt lineage evidence is invalid"
                    )
            result[filename] = input_versions
        return result

    def register_file(
        self,
        session: ArtifactSession,
        path: Path,
        cell_id: str | None,
        emit: EventSink,
        env_snapshot_id: str | None = None,
        *,
        producer_frame_id: str | None = None,
        source: Any = None,
        input_version_ids: list[str] | tuple[str, ...] | None = None,
        expected_checksum: str | None = None,
        frozen_snapshot: FrozenCaptureSnapshot | None = None,
        reuse_matching_head: bool = True,
    ) -> dict | None:
        """Persist one produced file as a versioned artifact and notify the UI.

        Trusted delivery reuses the current version when the bytes are the same.
        A version keeps the provenance it has, so a caller that has some to add
        turns off ``reuse_matching_head``.
        """
        relative = str(path.relative_to(session.workspace))
        frozen = frozen_snapshot
        if frozen is not None:
            size = frozen.size_bytes
            checksum = frozen.checksum
        elif self.trusted_delivery:
            try:
                frozen = self.freeze_capture_snapshot(relative, path)
            except Exception as error:
                record_diagnostic(error, surface="artifacts:capture:freeze")
                raise ArtifactOperationError(
                    500, "artifact snapshot freeze failed"
                ) from error
            size = frozen.size_bytes
            checksum = frozen.checksum
        else:
            try:
                size = path.stat().st_size
                checksum = self.checksum(path)
            except OSError:
                return None
        if expected_checksum is not None and checksum != expected_checksum:
            if frozen is not None:
                frozen.path.unlink(missing_ok=True)
            raise ArtifactOperationError(
                500, "native Artifact receipt did not match captured bytes"
            )
        record_fields: dict[str, Any] = {
            "path": str(path),
            "filename": relative,
            "content_type": _content_type_for_bytes(
                self.guess_content_type(relative),
                _file_head(frozen.path if frozen is not None else path),
            ),
            "size_bytes": size,
            "checksum": checksum,
            "producing_cell_id": cell_id,
            "frame_id": producer_frame_id or session.root_frame_id,
            "root_frame_id": session.root_frame_id,
            "project_id": session.project_id,
            "env_snapshot_id": env_snapshot_id,
            "source": source,
            "input_version_ids": input_version_ids,
            "preserve_filename": True,
            "preserve_content_type": True,
        }
        if frozen is not None:
            record_fields.update(
                snapshot_path=str(frozen.path),
                reuse_matching_head=reuse_matching_head,
            )
        # A session keeps the branch it was built for. The person may have opened
        # another one while this file was on its way.
        branch_id = getattr(session, "branch_id", None)
        if branch_id:
            record_fields["branch_id"] = str(branch_id)
        try:
            record = self.store.record_cell_artifact(**record_fields)
        except Exception:
            if frozen is not None:
                frozen.path.unlink(missing_ok=True)
            raise
        display_filename = record.get("filename") or relative
        if frozen is None:
            self.write_version_snapshot(
                record["version_id"], display_filename, src_path=path
            )
        else:
            # A checksum-equal head may already own a verified snapshot.  Its
            # immutable version wins; the new per-capture freeze is then an
            # unreferenced staging file and must not accumulate.
            try:
                persisted = self.store.version_meta(record["version_id"])
            except Exception:  # noqa: BLE001 — keep a possibly referenced file
                persisted = None
            if persisted is not None and persisted.get("snapshot_path") != str(
                frozen.path
            ):
                frozen.path.unlink(missing_ok=True)
        if record.get("listed", True):
            emit(
                {
                    "type": "artifact_created",
                    "producing_cell_id": cell_id,
                    "artifact": {
                        "id": record["artifact_id"],
                        "artifact_id": record["artifact_id"],
                        "version_id": record["version_id"],
                        "filename": display_filename,
                        # The list routes' classification (ART-4), so a scratch
                        # script is folded live exactly as it is after a reload.
                        "role": self._role(record["artifact_id"], display_filename),
                        "content_type": record.get("content_type"),
                        "size_bytes": size,
                        "project_id": session.project_id,
                        "root_frame_id": session.root_frame_id,
                        "producing_cell_id": cell_id,
                    },
                }
            )
        try:
            version_number = len(self.store.list_versions(record["artifact_id"]))
        except Exception:  # noqa: BLE001
            version_number = 1
        registered = {
            "artifact_id": record["artifact_id"],
            "version_id": record["version_id"],
            "version_number": version_number,
            "filename": display_filename,
            "content_type": record.get("content_type"),
            "size_bytes": size,
            "checksum": checksum,
            "storage_path": record.get("path"),
        }
        # P0-3: what this capture did to the version, exactly as the
        # repository classified it. Only the reuse-enabled path (trusted
        # delivery or a frozen receipt) can reuse another Cell's head, and only
        # that path returns the kind; its absence therefore means a version
        # this Cell owns. The Notebook binder reads it and every outward
        # projection drops it (`public_capture_record`).
        for key in CAPTURE_INTERNAL_KEYS:
            if key in record:
                registered[key] = record[key]
        return registered

    @staticmethod
    def public_capture_record(record: Mapping[str, Any]) -> dict:
        """One captured-file record without the binder-only capture keys.

        Capture records are persisted as Artifact step output and returned by
        the promote route; both shapes are frozen, so the internal
        classification stays inside ``CaptureResult.artifacts``.
        """

        return {
            key: value
            for key, value in record.items()
            if key not in CAPTURE_INTERNAL_KEYS
        }

    def promote_cell(
        self,
        session: ArtifactSession,
        cell: dict,
        emit: EventSink,
    ) -> dict | None:
        """Freeze one notebook cell as a self-contained Markdown artifact.

        A cell's *files* are already captured as artifacts when it runs (see
        ``capture``); promotion fixes the analysis *step* itself — its code,
        stdout, and pointers to what it produced — into a shareable, versioned
        document the Files panel manages like any other artifact. The target
        path is derived from the cell id, so re-promoting the same cell rewrites
        the same file and the store versions it in place instead of spawning a
        duplicate.
        """
        cell_id = str(cell.get("producing_cell_id") or "").strip() or None
        index = cell.get("cell_index")
        stem = f"cell-{index}" if index is not None else "cell"
        token = hashlib.sha1((cell_id or stem).encode("utf-8")).hexdigest()[:8]
        relative = Path("promoted") / f"{stem}-{token}.md"
        try:
            _write_confined_text(
                session.workspace,
                relative,
                self._render_cell_markdown(cell, session),
            )
        except (OSError, ValueError):
            return None
        # _write_confined_text returns a fully-resolved path, but register_file
        # relativizes against the unresolved session.workspace; hand it the
        # unresolved path (same on-disk file) so relative_to() cannot raise when
        # the workspace prefix contains a symlink (e.g. /tmp -> /private/tmp).
        registered = self.register_file(
            session, session.workspace / relative, cell_id, emit
        )
        return None if registered is None else self.public_capture_record(registered)

    def _render_cell_markdown(self, cell: dict, session: ArtifactSession) -> str:
        """Render a cell (code + output + produced files) as Markdown."""
        index = cell.get("cell_index")
        language = str(cell.get("language") or cell.get("kernel_id") or "python")
        heading = f"Cell {index}" if index is not None else "Notebook cell"
        source = (cell.get("source") or "").rstrip("\n")
        fence = _md_fence(source)
        lines: list[str] = [f"# {heading}", "", f"{fence}{language}", source, fence]
        stdout = (cell.get("stdout") or "").rstrip("\n")
        if stdout:
            out_fence = _md_fence(stdout)
            lines += ["", "## Output", "", out_fence, stdout, out_fence]
        error = (cell.get("error") or "").rstrip("\n")
        if error:
            err_fence = _md_fence(error)
            lines += ["", "## Error", "", err_fence, error, err_fence]
        figures = [str(fig) for fig in (cell.get("figures") or []) if fig]
        if figures:
            lines += ["", "## Figures", ""]
            remaining = _MAX_EMBEDDED_FIGURES_TOTAL_BYTES
            for figure in figures:
                line, spent = self._render_promoted_figure(
                    session, cell, figure, remaining
                )
                remaining -= spent
                lines.append(line)
        files = [str(name) for name in (cell.get("files_written") or []) if name]
        if files:
            lines += ["", "## Produced files", ""]
            lines += [f"- `{name}`" for name in files]
        lines.append("")
        return "\n".join(lines)

    def _render_promoted_figure(
        self,
        session: ArtifactSession,
        cell: dict,
        figure: str,
        remaining: int,
    ) -> tuple[str, int]:
        """Embed the version this Cell recorded for ``figure``; return the line
        and the raw bytes it spent from the document's ``remaining`` budget.

        NV-02: the bytes come from that version's verified immutable snapshot,
        never from the workspace. The live file of the same name is whatever a
        later Cell last wrote, so an old Cell's code and output were frozen
        beside a newer figure. A figure that cannot be proven to be this Cell's
        stays a pointer that says why; the rest of the document is unaffected.
        """
        label = Path(figure).name or "figure"
        try:
            media_type = mimetypes.guess_type(label)[0] or ""
            if media_type not in _EMBEDDED_IMAGE_TYPES:
                raise _FigureNotEmbedded("it is not an embeddable raster image")
            version = self._promoted_figure_version(session, cell, figure)
            limit = min(_MAX_EMBEDDED_FIGURE_BYTES, remaining)
            per_image = _FigureNotEmbedded(
                "it is larger than the "
                f"{_MAX_EMBEDDED_FIGURE_BYTES / 1048576:g} MiB limit for one image"
            )
            budget = _FigureNotEmbedded(
                "it would exceed this document's "
                f"{_MAX_EMBEDDED_FIGURES_TOTAL_BYTES / 1048576:g} MiB image budget"
            )
            # The recorded size refuses before the snapshot is even opened; the
            # read limit below holds even if the row understates it.
            recorded = version.get("size_bytes")
            if isinstance(recorded, int) and recorded > _MAX_EMBEDDED_FIGURE_BYTES:
                raise per_image
            if isinstance(recorded, int) and recorded > limit:
                raise budget
            try:
                _snapshot, data = ArtifactRestoreService(
                    store=self.store,
                    primary_snapshot_dir=self.versions_dir(),
                    trusted_snapshot_dirs=trusted_snapshot_roots(self.data_dir),
                    resolve_live_path=self.restore_live_path,
                ).verified_snapshot_bytes(version, max_bytes=limit)
            except ArtifactSnapshotTooLarge as error:
                raise (
                    per_image if limit == _MAX_EMBEDDED_FIGURE_BYTES else budget
                ) from error
            except ArtifactRestoreRefused as error:
                raise _FigureNotEmbedded(
                    "its recorded snapshot is missing or failed verification"
                ) from error
            if not data:
                raise _FigureNotEmbedded("its recorded snapshot is empty")
        except _FigureNotEmbedded as reason:
            return f"- Figure artifact: `{figure}` (not embedded: {reason})", 0
        encoded = base64.b64encode(data).decode("ascii")
        return f"![{label}](data:{media_type};base64,{encoded})", len(data)

    def _promoted_figure_version(
        self, session: ArtifactSession, cell: dict, figure: str
    ) -> dict:
        """The one version the session's execution log binds to this Cell and
        filename (``output_artifacts``), checked against the store: it exists,
        it is a version of the Artifact the binding names, and that Artifact
        belongs to the promoting session."""
        rows = [
            row
            for row in (cell.get("output_artifacts") or [])
            if isinstance(row, Mapping) and row.get("filename") == figure
        ]
        if not rows:
            raise _FigureNotEmbedded("no version of it is recorded for this Cell")
        if len(rows) != 1:
            raise _FigureNotEmbedded(
                "more than one version of it is recorded for this Cell"
            )
        artifact_id = str(rows[0].get("artifact_id") or "")
        version_id = str(rows[0].get("version_id") or "")
        version = self.store.version_meta(version_id) if version_id else None
        artifact = self.store.get_artifact(artifact_id) if artifact_id else None
        # Absent, another Artifact's, or another session's: one answer, which
        # does not say whether a version the session cannot see exists.
        if (
            version is None
            or artifact is None
            or version.get("artifact_id") != artifact_id
            or artifact.get("root_frame_id") != session.root_frame_id
        ):
            raise _FigureNotEmbedded("its recorded version is not available here")
        return version

    def capture(
        self,
        session: ArtifactSession,
        cell_index: int,
        cell_id: str | None,
        before: WorkspaceSnapshot,
        emit: EventSink,
        language: str = "python",
        run_system_cell: Callable[[str], dict] | None = None,
        drain_remote_provenance: Callable[[], Any] | None = None,
        *,
        producer_frame_id: str | None = None,
        honor_delegated_claims: bool = True,
        artifact_receipts: Mapping[str, Mapping[str, Any]] | None = None,
        cell_failed: bool = False,
        producer_for_path: Callable[[Path], str | None] | None = None,
        only: Container[str] | None = None,
    ) -> CaptureResult:
        """Register the files a Cell changed, or ``only`` the ones named, which a remote
        job left there.

        ``producer_for_path`` (H-76) names, per changed file, a delegated
        child frame whose own kernel wrote it; that file is registered under
        the child frame with the child's environment, every other file under
        ``producer_frame_id`` as before.

        What the Cell had computed on another machine is on ``before`` (see
        :func:`keep_run_evidence`), and only its own files say so.
        ``drain_remote_provenance`` gives what no run asked for.
        """
        receipt_map = (
            artifact_receipt_map(artifact_receipts.values())
            if artifact_receipts
            else {}
        )
        if artifact_receipts and set(receipt_map) != {
            str(filename) for filename in artifact_receipts
        }:
            raise ArtifactOperationError(
                500, "Host Artifact receipt filename mapping is invalid"
            )
        figures: list[str] = []
        figure_checks: list[dict] = []
        if language == "python" and run_system_cell is not None:
            try:
                response = run_system_cell(
                    _capture_snippet(cell_index, save=not cell_failed)
                )
                for line in (response.get("stdout") or "").splitlines():
                    if line.startswith("__OSFIGS__"):
                        try:
                            figures = json.loads(line[len("__OSFIGS__") :]) or []
                        except (ValueError, TypeError):
                            figures = []
                    elif line.startswith("__OSFIGCHECK__"):
                        figure_checks = parse_figure_checks(
                            line[len("__OSFIGCHECK__") :]
                        )
            except Exception:  # noqa: BLE001 — capture is best-effort
                figures = []
        after, changed_paths = self._look_what_changed(
            session, before, (*figures, *receipt_map)
        )
        changed = [Path(path) for path in changed_paths if only is None or path in only]
        if honor_delegated_claims:
            changed = self._without_delegated_claims(
                changed, session.workspace, consume_success=producer_frame_id is None
            )
        changed_by_filename = {
            str(path.relative_to(session.workspace)): path for path in changed
        }
        unmatched = set(receipt_map).difference(changed_by_filename)
        if unmatched:
            # A Host call promised exact bytes which the enclosing Cell then
            # deleted, renamed, or restored to its baseline.  Publishing a
            # successful Cell would silently drop that durable result.  Check
            # the whole set before the first Artifact row/event so a later bad
            # receipt cannot leave a partially published prefix behind.
            raise ArtifactOperationError(
                500, "Host Artifact receipt did not match a changed workspace file"
            )
        receipt_lineage = self._prevalidate_receipt_lineage(session, receipt_map)
        # A receipt is Host-owned exact evidence.  Freeze *every* promised file
        # before publishing the first row/event: otherwise a persistent kernel
        # thread could rewrite receipt N after receipt 1 was committed and turn
        # an exact-evidence failure into a partially published Cell.  This is
        # independent of Stage 1 trusted delivery; Stage 10/11 receipts must
        # never fall back to a mutable live-path snapshot when that flag is off.
        frozen_receipts: dict[str, FrozenCaptureSnapshot] = {}
        try:
            for filename, receipt in receipt_map.items():
                try:
                    frozen = self.freeze_capture_snapshot(
                        filename, changed_by_filename[filename]
                    )
                except Exception as error:
                    record_diagnostic(error, surface="artifacts:capture:freeze")
                    raise ArtifactOperationError(
                        500, "artifact snapshot freeze failed"
                    ) from error
                frozen_receipts[filename] = frozen
                if frozen.checksum.lower() != receipt["checksum"]:
                    raise ArtifactOperationError(
                        500, "native Artifact receipt did not match captured bytes"
                    )
        except BaseException:
            for frozen in frozen_receipts.values():
                frozen.path.unlink(missing_ok=True)
            raise
        figure_set = set(figures)
        checks_by_file = {
            str(check["file"]): {k: v for k, v in check.items() if k != "file"}
            for check in figure_checks
            if check.get("file")
        }
        files_written: list[str] = []
        artifacts: list[dict] = []
        # `language` and the session's frame id were already in scope here and
        # simply were not passed on, which is why every artifact was stamped
        # with the daemon's Python environment regardless of what ran.
        #
        # What a run had computed on another machine comes with that run. The
        # rest is DRAINED on every cell, also on one that wrote no file: an entry
        # left sitting there is stamped on whatever the next cell writes. A fold
        # in cell 3 became the provenance of a figure from cell 7 — provenance
        # that is wrong rather than absent, which is the failure this subsystem
        # exists to prevent.
        #
        # The environment FREEZE should not happen on such a cell: it lists
        # packages, and there is no artifact for it to describe. Skipping it
        # was the sound half of the old behaviour and is kept.
        try:
            unasked = list(
                drain_remote_provenance() or () if drain_remote_provenance else ()
            )
            own: _Remote = []
            alone = False
            if isinstance(before, _Baseline):
                own = before.remote
                alone = before.alone and not self._sub_agent_at_work(
                    session, before.started
                )
            environments: dict[str, str | None] = {}

            def environment(
                frame_id: str | None, runtime: str, remote: _Remote
            ) -> str | None:
                """One snapshot for all the files of which the same is known."""
                key = json.dumps([frame_id, runtime, remote], default=str)
                if key not in environments:
                    environments[key] = self.capture_environment(
                        lambda: remote, root_frame_id=frame_id, language=runtime
                    )
                return environments[key]

            root = producer_frame_id or getattr(session, "root_frame_id", None)
            if changed:
                # The first look at a kernel lists what it has installed. That can
                # take seconds, and another run may write to a file meanwhile. So
                # it comes before the question whose a file is.
                environment(root, language, own or unasked)
            for path in sorted(
                changed,
                key=lambda item: (
                    str(item.relative_to(session.workspace)) not in figure_set,
                    str(item),
                ),
            ):
                raw = str(path)
                relative = str(path.relative_to(session.workspace))
                receipt = receipt_map.get(relative) or {}
                # The bytes of a receipt were checked against it.
                remote = (
                    own
                    if receipt
                    else self._computed_where(session, before, raw, after[raw], own)
                )
                if remote is None and alone:
                    # Whatever changed is taken for the work of the one Cell.
                    remote = own
                elif (
                    remote
                    and remote is not own
                    and self._remote_of_sub_agent(session, path) is None
                    and self._listed_version(session, path) is not None
                ):
                    # The run that wrote it has listed it, with its own code and
                    # its own kernel.
                    continue
                # Passing the snapshot transfers cleanup/DB ownership to
                # register_file.  Pop first so an emitter failure after the DB
                # commit cannot make this outer cleanup unlink a referenced
                # immutable version.
                frozen = (
                    frozen_receipts.pop(relative)
                    if relative in frozen_receipts
                    else None
                )
                producer = producer_frame_id
                child = None
                if producer_for_path is not None and relative not in receipt_map:
                    try:
                        child = producer_for_path(path)
                    except Exception:  # noqa: BLE001 - attribution is best-effort
                        child = None
                if child:
                    # The child's own Python kernel wrote it (the write audit
                    # is Python-only).
                    producer = child
                    env_snapshot_id = environment(child, "python", remote or [])
                else:
                    env_snapshot_id = environment(root, language, remote or unasked)
                metadata = self.register_file(
                    session,
                    path,
                    cell_id,
                    emit,
                    env_snapshot_id=env_snapshot_id,
                    producer_frame_id=producer,
                    source=receipt.get("source"),
                    input_version_ids=receipt_lineage.get(relative),
                    expected_checksum=(
                        str(receipt["checksum"]) if receipt.get("checksum") else None
                    ),
                    frozen_snapshot=frozen,
                )
                if metadata is not None:
                    check = checks_by_file.get(relative)
                    if check is not None:
                        # G-99: shown on the figure's thumbnail in the card.
                        metadata["figure_check"] = check
                    if only is None:
                        self._attach_drawn(
                            session, relative, metadata, figure=relative in figure_set
                        )
                    artifacts.append(metadata)
                if relative not in figure_set:
                    files_written.append(relative)
        except BaseException:
            for frozen in frozen_receipts.values():
                frozen.path.unlink(missing_ok=True)
            raise
        # H-23: the file list is reconciled with the working directory at the
        # end of each Cell. A Cell that deleted one of the session's files
        # sends the bare refresh signal, so the list re-reads which still exist.
        if self._removed_session_file(session, before, after):
            emit({"type": "artifact_created", "root_frame_id": session.root_frame_id})
        return CaptureResult(
            figures, files_written, artifacts, figure_checks=figure_checks
        )

    def capture_collected(
        self,
        session: ArtifactSession,
        paths: Iterable[str] | Mapping[str, str | None],
        emit: EventSink,
        *,
        artifact_receipts: Mapping[str, Mapping[str, Any]] | None = None,
    ) -> CaptureResult:
        """Register ``paths``, which a remote job left in the workspace, and no others.

        :meth:`capture` takes whatever changed since a snapshot. A refresh, a
        cancel or the agent's own poll cannot go by that, because a Cell may have
        been writing other files all the while, and may still be. That Cell in turn
        will find these files when it ends, and must not register them again as its
        own.

        Nor can it drain the remote provenance that the session holds, which is
        never about a job. Where a job's files came from is in
        ``artifact_receipts``.

        If that cannot be proven, because somebody has written to one of them since
        they arrived, they are registered without it before this raises. The runs
        that have ended meanwhile did not list them, so nobody else would.

        A file that the list has already, with the bytes that it has now, gets no other
        version. Only a receipt has something to add to it.

        What somebody else brought in comes with a checksum in ``paths``, and is dealt
        with one file at a time (see :meth:`_list_for_others`).

        Nothing is registered for a session that was deleted while they were on their
        way. They would be on its project's list without a session to belong to. They
        are deleted as well, because nothing else would ever do it. If it is deleted
        while they are being registered, what comes after its own rows had gone is taken
        off the list again.
        """
        if self.store.get_frame(session.root_frame_id) is None:
            for path in paths:
                self._delete_arrived(path, session.workspace)
            return CaptureResult([], [], [])
        home = os.path.realpath(session.workspace)
        came = paths if isinstance(paths, Mapping) else dict.fromkeys(paths)
        collected = {
            str(session.workspace / os.path.relpath(os.path.realpath(path), home)): was
            for path, was in came.items()
        }
        own = [path for path, was in collected.items() if was is None]
        others = {path: was for path, was in collected.items() if was is not None}

        def register(receipts: Mapping[str, Mapping[str, Any]]) -> CaptureResult:
            return self.capture(
                session,
                session.cell_index,
                None,
                {},
                emit,
                language="native",
                only=self._unlisted(session, own, receipts),
                artifact_receipts=receipts,
            )

        listed = CaptureResult([], [], [])
        unproven: ArtifactOperationError | None = None
        try:
            # Most polls find that the job is still running. Finding nothing in a
            # large workspace takes as long as finding something.
            if own or artifact_receipts:
                with self._kept_from_runs(session, own):
                    try:
                        listed = register(artifact_receipts or {})
                    except ArtifactOperationError as error:
                        if not artifact_receipts:
                            raise
                        unproven = error
                        register({})
            if others:
                self._list_for_others(session, others, emit, listed)
        finally:
            if self.store.get_frame(session.root_frame_id) is None:
                self._unregister_deleted(session.root_frame_id)
        if unproven is not None:
            raise unproven
        return listed

    def _list_for_others(
        self,
        session: ArtifactSession,
        came: Mapping[str, str],
        emit: EventSink,
        listed: CaptureResult,
    ) -> None:
        """Register what others brought in for a remote job, unless a run does it soon.

        ``came`` has the checksum that each file came with. A foreground Cell lists what
        has arrived while it ran, as its own work, so that is left to it. But one in the
        background can go on for hours, and nobody lists what a sub-agent leaves that
        goes on by itself. Whoever waited for the job is told that it is over, so these
        files are listed now.

        The runs under way are not told. One that ends later finds that the list has the
        file. If it were told beforehand, and this failed, nobody would list the file.
        """
        environments: dict[str, str | None] = {}

        def environment(remote: _Remote) -> str | None:
            key = json.dumps(remote, default=str)
            if key not in environments:
                environments[key] = self.capture_environment(
                    lambda: remote,
                    root_frame_id=session.root_frame_id,
                    language="native",
                )
            return environments[key]

        there = self._file_identities(session.workspace).keys() & came.keys()
        for path in self._without_delegated_claims(
            [Path(raw) for raw in sorted(self._unlisted(session, there))],
            session.workspace,
            consume_success=False,
        ):
            with self._only_one_registers(str(path)):
                version = self._list_for_another(
                    session, path, came[str(path)], emit, environment
                )
            if version is not None:
                listed.artifacts.append(version)
                listed.files_written.append(str(path.relative_to(session.workspace)))

    def _list_for_another(
        self,
        session: ArtifactSession,
        path: Path,
        came_as: str,
        emit: EventSink,
        environment: Callable[[_Remote], str | None],
    ) -> dict | None:
        """Register one file that somebody else brought in, unless a run lists it.

        A Cell may be writing to it at the same time. So a copy is made, and compared
        with the checksum that the file came with. If it has the bytes that the job left,
        these are registered, whatever is written to the file after that. If not, the
        file is left to the run that will list it. It is registered as it is when there
        is none, or when that is surely how a sub-agent has left it.
        """
        raw, relative = str(path), str(path.relative_to(session.workspace))
        before = self._current_version(session, path)
        frozen: FrozenCaptureSnapshot | None = None
        for _attempt in range(3):
            if self._a_run_lists(session.workspace, raw, soon=True):
                return None
            identity = self._live_fingerprint(path)
            if identity is None:
                return None
            try:
                frozen = self.freeze_capture_snapshot(relative, path)
                break
            except OSError:
                if identity == self._live_fingerprint(path):
                    # Nobody writes to it. It cannot be read, or there is no room for a
                    # copy, which is dealt with where any file is registered.
                    break
        else:
            # It changed in the middle of each copy, so there is nothing to register.
            return None
        try:
            try:
                checksum = frozen.checksum if frozen else self.checksum(path)
            except OSError:
                checksum = None
            remote: _Remote | None = None
            if checksum != came_as:
                remote = self._remote_of_sub_agent(session, path)
                now = self._live_fingerprint(path)
                if now != identity:
                    remote = None  # it is not said of the bytes that were copied
                if now is None or (
                    remote is None
                    and self._a_run_lists(session.workspace, raw, soon=False)
                ):
                    return None
            env_snapshot_id = environment(remote or [])
            # Asked last: somebody may have listed the file meanwhile, or saved a newer
            # one, and the older bytes do not belong on top of that.
            head = self._current_version(session, path)
            if head is not None and (
                head["checksum"] == checksum
                or head["version_id"] != (before or {}).get("version_id")
            ):
                return None
            # register_file cleans the copy up from here on.
            taken, frozen = frozen, None
            version = self.register_file(
                session,
                path,
                None,
                emit,
                env_snapshot_id=env_snapshot_id,
                frozen_snapshot=taken,
            )
        finally:
            if frozen is not None:
                frozen.path.unlink(missing_ok=True)
        if version is not None and checksum != came_as:
            self._attach_drawn(session, relative, version)
        return version

    def _unlisted(
        self,
        session: ArtifactSession,
        paths: Iterable[str],
        receipts: Container[str] = (),
    ) -> set[str]:
        """The ones that the list does not have, or that a receipt says more about."""
        unlisted = set(paths)
        for path in sorted(unlisted):
            if os.path.relpath(path, session.workspace) in receipts:
                continue
            try:
                if self._listed_version(session, Path(path)) is not None:
                    unlisted.remove(path)
            except OSError:  # it is gone, or it cannot be read
                continue
            except Exception:  # noqa: BLE001 — the list cannot be read, says one file
                break
        return unlisted

    def _unregister_deleted(self, root_frame_id: str) -> None:
        """Take what was registered for a session that is gone off the list, with the
        stored copies. Its workspace went with it."""
        for artifact in self.store.list_artifacts({"root_frame_id": root_frame_id}):
            stale_paths = self.store.delete_artifact(artifact["artifact_id"])
            self._unlink_stored(stale_paths, [self.versions_dir()])

    @staticmethod
    def _delete_arrived(path: str, workspace: Path) -> None:
        """Delete a file that has arrived in the workspace, and each folder up to that
        one which has nothing else in it."""
        home = Path(os.path.realpath(workspace))
        folder = Path(os.path.realpath(os.path.dirname(path)))
        if not folder.is_relative_to(home):
            return
        with suppress(OSError):  # the first folder that is not empty ends it
            (folder / os.path.basename(path)).unlink(missing_ok=True)
            while folder.is_relative_to(home):
                folder.rmdir()
                folder = folder.parent

    #: How many deleted paths one Cell's reconciliation looks up at most.
    _REMOVED_LOOKUP_MAX = 64

    def _removed_session_file(
        self,
        session: ArtifactSession,
        before: WorkspaceSnapshot,
        after: WorkspaceSnapshot,
    ) -> bool:
        """Whether a file of this session's Artifacts was deleted in the Cell."""

        removed = [path for path in before if path not in after]
        for raw in removed[: self._REMOVED_LOOKUP_MAX]:
            try:
                relative = str(Path(raw).relative_to(session.workspace))
                if self.store.artifact_by_filename(
                    relative, session.root_frame_id, strict=True
                ):
                    return True
            except Exception as error:  # noqa: BLE001 - a refresh is optional
                record_diagnostic(error, surface="artifacts:capture:removed")
        return False

    def capture_environment(
        self,
        drain_remote_provenance: Callable[[], Any] | None = None,
        *,
        root_frame_id: str | None = None,
        language: str = "python",
    ) -> str | None:
        """Record the environment of the kernel that produced these files.

        It used to record the *daemon's* — a zero-argument freeze of this
        process, stamped ``kind: "python"`` whatever had actually run. An R
        cell's artifact therefore carried a Python package list, and so did a
        Python cell running in a selected conda environment. Both are the same
        failure: provenance that is wrong rather than absent, presented by the
        UI as the kernel's own.

        The kernel generation is the authority. It knows the runtime, the
        interpreter, and the environment name, and its id ties the artifact to
        one exact kernel lifetime.
        """
        try:
            generation = self._generation_for(root_frame_id, language)
            snapshot = self._snapshot_for(generation, language)
            if drain_remote_provenance is not None:
                remote = drain_remote_provenance()
                if remote:
                    snapshot["remote"] = remote
            return self.store.upsert_env_snapshot(snapshot)
        except Exception:  # noqa: BLE001 — provenance cannot break artifact saving
            return None

    def _background_environment(
        self, kernel: Mapping[str, Any] | None, remote: _Remote
    ) -> str | None:
        """Record where a file that a background Cell registers was computed.

        ``kernel`` is the one that was started for this Cell and ended with it. No
        generation of the session's describes it. ``None``: another run wrote the
        file, and which kernel that had is not known here.
        """
        try:
            described = {"environment": {"runtime": "python", **(kernel or {})}}
            snapshot = self._snapshot_for(described, "python")
            snapshot["provenance"] = (
                "read when the background Cell's own kernel ended"
                if kernel is not None
                else "not known: another run wrote the file, in a kernel of its own"
            )
            snapshot["remote"] = remote
            return self.store.upsert_env_snapshot(snapshot)
        except Exception:  # noqa: BLE001 — provenance cannot break artifact saving
            return None

    def _generation_for(
        self, root_frame_id: str | None, language: str
    ) -> dict[str, Any] | None:
        """The generation that actually produced these files, on this branch.

        Generations are registered per ``branch_id``, and the repository
        defaults an omitted one to ``root_frame_id`` — the root branch. Omitting
        it here meant a file written by a cell on a *forked* branch was
        attributed to the root branch's most recent kernel, or, if the root had
        none, degraded to the assumed snapshot. Either way the artifact's
        interpreter and package provenance described a kernel that did not
        produce it, which is the failure this whole path exists to prevent.
        """
        if not root_frame_id:
            return None
        latest = getattr(self.store, "latest_kernel_generation", None)
        if latest is None:
            return None
        try:
            active = getattr(self.store, "active_session_branch", None)
            branch_id = active(root_frame_id) if callable(active) else None
            return latest(root_frame_id, language, branch_id=branch_id or None)
        except Exception:  # noqa: BLE001
            return None

    def _snapshot_for(
        self, generation: dict[str, Any] | None, language: str
    ) -> dict[str, Any]:
        """Build the snapshot from what the generation actually says.

        With no generation on record -- a cell that wrote files before any
        kernel was registered, or a store that predates them -- fall back to
        describing this process, but say so, so a reader can tell a measured
        environment from an assumed one.
        """
        from openai4s.kernel import preinstall

        environment = (generation or {}).get("environment")
        environment = environment if isinstance(environment, dict) else {}
        runtime = str(environment.get("runtime") or language or "python").lower()
        generation_language = str(
            (generation or {}).get("language") or language or ""
        ).lower()
        if runtime in _LEGACY_PYTHON_KERNEL_MODES and generation_language in {
            "",
            "python",
        }:
            # Supervisors up to 0.2.0 stored the kernel's protocol mode as
            # the runtime, so every Web Python generation reads "repl". It is
            # still a Python kernel; reading it as a foreign runtime recorded
            # no packages and a false "does not apply".
            runtime = "python"
        interpreter = environment.get("interpreter")
        remote = _remote_generation(environment)
        if remote:
            # A remote worker's generation cannot name an interpreter this
            # daemon may read: legacy rows stored the daemon's own
            # sys.executable there (the Kernel default), and freezing it would
            # attribute this process's packages to another machine.
            interpreter = None

        snapshot: dict[str, Any] = {
            "kind": runtime,
            "interpreter": interpreter,
            "environment_name": environment.get("environment_name"),
            "platform": _pf.platform(),
        }
        if generation:
            snapshot["generation_id"] = generation.get("generation_id")
            snapshot["environment_manifest_id"] = generation.get(
                "environment_manifest_id"
            )
        else:
            snapshot["provenance"] = "assumed: no kernel generation on record"

        if runtime == "python":
            if interpreter:
                packages = self._frozen_packages(interpreter, generation)
            elif generation:
                # A generation *is* on record — legacy, imported, or written
                # before the environment carried an interpreter path. Freezing
                # the daemon here attributed this process's packages to that
                # generation id, which is confidently wrong provenance rather
                # than absent provenance. The daemon may only describe the case
                # where no generation exists at all.
                packages = None
            else:
                packages = preinstall.full_freeze()
            if packages is None:
                # Naming what we could not read beats implying the daemon's
                # packages were this kernel's.
                snapshot["packages"] = []
                snapshot["package_count"] = 0
                snapshot["packages_unavailable"] = (
                    f"could not read distributions from {interpreter!r}"
                    if interpreter
                    else (
                        (
                            "remote worker: its interpreter runs on another "
                            "machine, and the daemon's packages are not this "
                            "kernel's"
                        )
                        if remote
                        else (
                            "this kernel generation records no interpreter, and "
                            "the daemon's packages are not this kernel's"
                        )
                    )
                )
            else:
                snapshot["packages"] = packages
                snapshot["package_count"] = len(packages)
            snapshot["python_version"] = (
                _pf.python_version()
                if _same_interpreter(interpreter, bool(generation))
                else None
            )
            snapshot["implementation"] = (
                _pf.python_implementation()
                if _same_interpreter(interpreter, bool(generation))
                else None
            )
        else:
            # A non-Python kernel has no Python package set, and claiming an
            # empty one would read as "nothing installed" rather than "not
            # applicable".
            snapshot["packages"] = []
            snapshot["package_count"] = 0
            snapshot["packages_unavailable"] = (
                f"{runtime} kernel: Python distribution metadata does not apply"
            )
        return snapshot

    def invalidate_freeze_cache(self) -> None:
        """Forget every cached package list.

        The cache is keyed by kernel generation on the premise that an
        environment cannot change within one — which `/kernel/install` breaks:
        installing with ``restart: false`` (or installing successfully and then
        failing to restart) mutates the *same* generation's interpreter. A stale
        entry would then attribute the pre-install package list to artifacts the
        new packages actually produced, which is provenance that is wrong rather
        than absent. The installer calls this so the next capture re-probes.
        """
        with self._freeze_lock:
            self._freeze_cache.clear()

    def _frozen_packages(
        self, interpreter: Any, generation: dict[str, Any] | None
    ) -> list[dict[str, Any]] | None:
        """Freeze a foreign interpreter once per kernel generation.

        ``freeze_for`` launches the target interpreter and enumerates its
        distributions — up to a 20-second wait. Its docstring says callers
        cache per generation because an environment cannot change within one;
        no caller did, so every cell that produced a file paid the full probe
        again. A persistent kernel writing a figure per cell paid it per
        figure.

        A failed probe is cached too: an interpreter that could not be read
        will not become readable within the same generation, and re-paying the
        timeout to rediscover that is the worst version of this.

        Keyed by generation because that is the exact lifetime over which the
        answer is constant. Without one there is nothing bounding the
        environment's stability, so the probe runs.
        """
        from openai4s.kernel import preinstall

        generation_id = str((generation or {}).get("generation_id") or "")
        if not generation_id:
            return preinstall.freeze_for(interpreter)
        key = (generation_id, str(interpreter))
        with self._freeze_lock:
            if key in self._freeze_cache:
                return self._freeze_cache[key]
        packages = preinstall.freeze_for(interpreter)
        with self._freeze_lock:
            # Bounded: one entry per (generation, interpreter), and a
            # generation ends when its kernel does.
            if len(self._freeze_cache) >= self._FREEZE_CACHE_MAX:
                self._freeze_cache.clear()
            self._freeze_cache[key] = packages
        return packages


class BackgroundCaptureLifetime:
    """A background job's writer lease that also captures what the job wrote.

    ``BackgroundExecutor`` holds its lifetime from spawn to the worker
    thread's final shutdown, which is exactly the job's write window. This
    wraps the session's background admission lease: snapshot on enter,
    ``capture_background`` on exit, then release the lease. Capture is best
    effort -- a failure is recorded and never changes the job's outcome.
    """

    def __init__(
        self,
        manager: "ArtifactManager",
        session: ArtifactSession,
        lease: Any,
        emit: EventSink,
    ) -> None:
        self._manager = manager
        self._session = session
        self._lease = lease
        self._emit = emit
        self._before: WorkspaceSnapshot | None = None
        self._exec_id = "background"
        self._outcome: Mapping[str, Any] | None = None

    def bind_background_exec(self, exec_id: str) -> None:
        self._exec_id = str(exec_id or "background")

    def record_background_outcome(self, outcome: Mapping[str, Any]) -> None:
        """The finished job, written as a Notebook cell when the lease ends."""

        self._outcome = outcome

    def __enter__(self) -> Any:
        entered = self._lease.__enter__()
        try:
            self._before = self._manager.snapshot(
                self._session.workspace, background=True
            )
        except Exception as error:  # noqa: BLE001 — no baseline, no capture
            record_diagnostic(error, surface="artifacts:capture:background")
            self._before = None
        return entered

    def __exit__(self, *exc_info: Any) -> Any:
        records: list[dict] = []
        try:
            if self._before is not None:
                take_run_evidence(self._before, self._outcome)
                records = self._manager.capture_background(
                    self._session,
                    self._exec_id,
                    self._before,
                    self._emit,
                    kernel=(self._outcome or {}).get("kernel"),
                )
        except Exception as error:  # noqa: BLE001 — the job's outcome stands
            record_diagnostic(error, surface="artifacts:capture:background")
        try:
            if self._outcome is not None and self._exec_id != "background":
                record_background_cell(
                    self._manager.store,
                    self._session,
                    self._exec_id,
                    self._outcome,
                    records,
                    self._emit,
                )
        except Exception as error:  # noqa: BLE001 — the job's outcome stands
            record_diagnostic(error, surface="artifacts:record:background")
        finally:
            # R6-LEAD-1: released here, answered below. `return` in this
            # block discarded a KeyboardInterrupt or SystemExit that arrived
            # while the cell was written, and from 3.14 it is a SyntaxWarning
            # (PEP 765) that `-W error` turns into a daemon that cannot start.
            released = self._lease.__exit__(*exc_info)
        return released


def record_background_cell(
    store: Any,
    session: ArtifactSession,
    exec_id: str,
    outcome: Mapping[str, Any],
    records: list[dict],
    emit: EventSink | None = None,
) -> None:
    """Write one finished ``host.exec_background`` job into the Notebook (TEAM-11).

    The cell's id is the job id, which is also the producer its captured
    Artifact versions name, so "produced by" resolves and a session package
    carries the code that made its files. Source and output are the job's;
    it is never replayed. This runs on the job's own thread, at any moment of
    another cell, so the store numbers the cell where it writes it. A number
    read here first could be taken by a cell that starts before the write.

    The cell has no execution attempt, so it says itself on which branch it ran.
    ``session`` is the state the job started in, and a session gets a new one when
    it changes its branch.
    """

    root = session.root_frame_id
    written = [
        str(record.get("filename"))
        for record in records or ()
        if isinstance(record, Mapping) and record.get("filename")
    ]
    result = {
        "id": exec_id,
        "stdout": str(outcome.get("stdout") or ""),
        "error": outcome.get("error") or None,
        "interrupted": bool(outcome.get("interrupted")),
        "usage": dict(outcome.get("usage") or {}),
    }
    origin = "user" if outcome.get("origin") == "user" else "agent"
    code = str(outcome.get("code") or "")
    store.log_cell(
        frame_id=root,
        root_frame_id=root,
        project_id=session.project_id,
        code=code,
        result=result,
        origin=origin,
        next_revision=True,
        kernel_id=BACKGROUND_KERNEL_ID,
        language="python",
        replay_policy="never",
        files_written=written,
        branch_id=getattr(session, "branch_id", None),
    )
    if emit is None:
        return
    revision = (store.cell_detail(exec_id) or {}).get("state_revision")
    status = (
        "interrupted"
        if result["interrupted"]
        else ("error" if result["error"] else "ok")
    )
    emit(
        {
            "type": "notebook_cell_finished",
            "frame_id": root,
            "root_frame_id": root,
            "producing_cell_id": exec_id,
            "cell_index": revision,
            "state_revision": revision,
            "generation_id": None,
            "kernel_id": BACKGROUND_KERNEL_ID,
            "language": "python",
            "origin": origin,
            "source": code,
            "stdout": result["stdout"][:65536],
            "stderr": "",
            "error": str(result["error"] or "")[:65536],
            "status": status,
            "figures": [],
            "files_written": written,
            "files_read": [],
        }
    )


def _capture_snippet(index: int, *, save: bool = True) -> str:
    # pyplot is read from sys.modules, never imported, as in
    # kernel/guards.py: importing it builds matplotlib's font list, and an
    # enforced sandbox gives each kernel an empty private MPLCONFIGDIR. The
    # old `'matplotlib' in sys.modules` test imported pyplot after a Cell that
    # only imported `matplotlib`, or whose first pyplot import was stopped,
    # so a font scan (8-48s on macOS) ran after the Cell and the Stop or the
    # daemon shutdown waited it out. A process that has not imported pyplot
    # has no pyplot figures to capture.
    #
    # ART-7 / ART-1: a figure the Cell already saved was saved a second time
    # as figure_cellN_k.png, and a failed Cell's half-drawn figure became a
    # deliverable. Each open figure is still closed, but it is saved only when
    # the Cell did not fail, the figure has something on it (`plt.gcf()` in a
    # Cell with no open figure makes an empty one), and what it shows is not
    # already in a file the Cell wrote. That last fact is `_openai4s_saved`,
    # kept by the kernel (`kernel/provenance.py`, `_mark_figure_saves`): set
    # by a savefig to a path, cleared by any later change. It used to be read
    # from `Figure.stale`, which matplotlib 3.11 leaves True after every
    # `fig.savefig`, so the test never held. A figure with no mark (a kernel
    # whose hook did not install) is saved, as an unsaved one is.
    #
    # SCI-28: "figure_cell3_1.png" said nothing about the figure, and a
    # report citing it could not be matched to it. The figure's own title
    # (its suptitle, else its first axes title) names the file.
    #
    # H-16: the name carried the Cell number too, so re-running the same code
    # in a revision round left a second full set (`figure_cell6_*` and
    # `figure_cell28_*`). The name is now the title alone, at most 40
    # characters (`auto_figures/<title>.png`, `_2`, `_3` for a repeat within
    # one Cell), or for an untitled figure a hash of its PNG
    # (`auto_figures/figure_<10 hex>.png`). The PNG is rendered into memory
    # first: bytes equal to the file already at that name are not written
    # again, so the same figure joins the Artifact it already has without a
    # new version (after a kernel restart too); a changed figure with the
    # same title rewrites the file and becomes that Artifact's next version.
    #
    # G-99: before a figure is saved and closed, the figure-style Skill's
    # geometry check runs on it (`capture_check`: overlapping labels, labels
    # outside the saved image, a legend over data), whether or not the Skill
    # was loaded. Its module is loaded once per kernel from the bundled Skill
    # next to the `openai4s` package and cached under a private name; without
    # it or without matplotlib the check is skipped and nothing else changes.
    # A failed Cell's figures are not checked, as they are not saved.
    #
    # H-24: "what it shows is not already in a file" is also answered by
    # content. The kernel remembers the digest of every figure a Cell saved to
    # a file (`provenance.figure_digest`, its RGBA rendering at a fixed dpi);
    # an unmarked figure whose digest names a file that still exists is kept,
    # not saved again -- the same drawing made by re-run code, or marked
    # changed by a call that changed nothing, was stored as a second file of
    # identical content. A figure that is saved goes into the top-level
    # `auto_figures/` folder, which `artifact_role` classes as an intermediate
    # (process) file: the deliverables are the files the Cell wrote itself.
    # The capture's own save goes through the unwrapped `savefig` and records
    # its digest, so the same drawing in a later Cell is not saved again
    # either; that earlier file is still reported as the Cell's figure.
    #
    # G-101: an auto-saved figure is written at 200 dpi, and also as a PDF
    # staged under the workspace's hidden `.openai4s/figure-vectors/`, which
    # `capture` freezes beside the PNG version's snapshot as its vector twin.
    # R1-ART-19: staged by the kernel's own `stage_vector_twin`, so one rule
    # decides which figures are too dense for one (they keep only the PNG and
    # a note says why) for a figure the Cell saved and one saved here.
    return (
        "import json as __oj\n"
        "import re as __ore\n"
        "__osfigs=[]\n"
        "__oschecks=[]\n"
        "def __osfigcheck():\n"
        " import sys as __s\n"
        " __m=__s.modules.get('_openai4s_figure_check')\n"
        " if __m is None:\n"
        "  import importlib.util as __u, os as __o\n"
        "  __p=__o.path.join(__o.path.dirname(__o.path.dirname(__o.path.abspath("
        "__s.modules['openai4s'].__file__))),'skills','figure-style','kernel.py')\n"
        "  __sp=__u.spec_from_file_location('_openai4s_figure_check',__p)\n"
        "  __m=__u.module_from_spec(__sp)\n"
        "  __sp.loader.exec_module(__m)\n"
        "  __s.modules['_openai4s_figure_check']=__m\n"
        " return __m\n"
        "try:\n"
        " import sys as __sys\n"
        " import os as __oos\n"
        " import inspect as __ins\n"
        " __plt=__sys.modules.get('matplotlib.pyplot')\n"
        " __pv=__sys.modules.get('openai4s.kernel.provenance')\n"
        " import hashlib as __ohl\n"
        " import io as __oio\n"
        " __used=set()\n"
        " if __plt is not None:\n"
        "  for __n in list(__plt.get_fignums()):\n"
        "   __nm=None\n"
        "   __t=''\n"
        "   try:\n"
        "    __f=__plt.figure(__n)\n"
        "    try:\n"
        "     __st=getattr(__f,'_suptitle',None)\n"
        "     __t=(__st.get_text() if __st is not None else '') or next("
        "(__x for __a in __f.axes for __x in (__a.get_title(),__a.get_title('left'),"
        "__a.get_title('right')) if __x),'')\n"
        "     __t=__ore.sub(r'\\W+','_',str(__t)).strip('_')[:40].strip('_')\n"
        "    except Exception: pass\n"
        "    __kept=getattr(__f,'_openai4s_saved',False) is True\n"
        "    __drawn=any(getattr(__f,__a,None) for __a in ('axes','texts',"
        "'lines','patches','images','legends','artists','subfigs'))\n"
        "    __d=None\n"
        "    __auto=False\n"
        f"    if {bool(save)} and __drawn and not __kept and __pv is not None:\n"
        "     try:\n"
        "      __d=__pv.figure_digest(__f)\n"
        "      __hit=__pv.saved_figure_path(__d)\n"
        "      if __hit:\n"
        "       __kept=True\n"
        "       __f._openai4s_saved_path=__hit\n"
        "       __hr=__oos.path.relpath(__hit)\n"
        f"       __auto=__hr.startswith({AUTO_FIGURE_DIR!r}+__oos.sep)\n"
        "       if __auto: __osfigs.append(__hr)\n"
        "     except Exception: pass\n"
        "    __sv=__ins.unwrap(type(__f).savefig)\n"
        f"    if {bool(save)} and __drawn and not __kept:\n"
        "     __buf=__oio.BytesIO()\n"
        "     __sv(__f,__buf,format='png',dpi=200,bbox_inches='tight')\n"
        "     __png=__buf.getvalue()\n"
        "     __base=__t or 'figure_'+__ohl.sha256(__png).hexdigest()[:10]\n"
        f"     __nm={AUTO_FIGURE_DIR!r}+'/'+__base+'.png'\n"
        "     __k=2\n"
        "     while __nm in __used:\n"
        f"      __nm={AUTO_FIGURE_DIR!r}+'/'+__base+'_'+str(__k)+'.png'\n"
        "      __k+=1\n"
        "     __used.add(__nm)\n"
        f"    if {bool(save)} and __drawn:\n"
        "     try:\n"
        "      __chk=__osfigcheck().capture_check(__f,__t or 'figure '+str(__n),"
        "bbox_inches=(None if __kept and not __auto else 'tight'))\n"
        "      __src=getattr(__f,'_openai4s_saved_path',None) if __kept else __nm\n"
        "      if __src:\n"
        "       __src=__oos.path.relpath(__oos.path.abspath(__src))\n"
        "       if __src.startswith('..'): __src=None\n"
        "      __chk['file']=__src\n"
        "      __chk['figure']=__t or 'figure '+str(__n)\n"
        "      __oschecks.append(__chk)\n"
        "     except Exception: pass\n"
        f"    if {bool(save)} and __drawn and not __kept:\n"
        "     __same=False\n"
        "     if __oos.path.isfile(__nm):\n"
        "      try:\n"
        "       with open(__nm,'rb') as __fh: __same=__fh.read()==__png\n"
        "      except OSError: pass\n"
        "     __osfigs.append(__nm)\n"
        "     if __d: __pv.remember_saved_figure(__d,__nm)\n"
        "     if not __same:\n"
        f"      __oos.makedirs({AUTO_FIGURE_DIR!r},exist_ok=True)\n"
        "      with open(__nm,'wb') as __fh: __fh.write(__png)\n"
        "      try:\n"
        "       if __pv is not None:\n"
        "        __pv.stage_vector_twin(__f,__nm,{'bbox_inches':'tight'})\n"
        "      except Exception: pass\n"
        "    __plt.close(__n)\n"
        "   except Exception: pass\n"
        "except Exception: pass\n"
        "print('__OSFIGS__'+__oj.dumps(__osfigs))\n"
        "print('__OSFIGCHECK__'+__oj.dumps(__oschecks))\n"
    )


#: G-101: an auto-captured figure's vector twin is a secondary file of the
#: PNG's own version, frozen beside its snapshot (``<snapshot>.vector.pdf``)
#: rather than a second top-level Artifact. The capture snippet stages it in
#: the workspace's hidden ``.openai4s/figure-vectors/`` (outside capture).
VECTOR_TWIN_SUFFIX = ".vector.pdf"
VECTOR_TWIN_STAGING = (".openai4s", "figure-vectors")
_VECTOR_TWIN_MAX_BYTES = 32 * 1024 * 1024
#: R1-ART-19: a figure too dense for a vector copy (the kernel's
#: `provenance.vector_twin_omission`) stages a note in place of the PDF,
#: ``<staged pdf name>`` + this; capture freezes what it says beside the
#: snapshot (``<snapshot>`` + `VECTOR_TWIN_OMITTED_SIDECAR`), so the version
#: can say why it has no PDF.
VECTOR_TWIN_OMITTED_SUFFIX = ".omitted.json"
VECTOR_TWIN_OMITTED_SIDECAR = ".vector.omitted.json"
#: R1-ART-23: the files that live beside a version's snapshot
#: (``<snapshot>`` + suffix) and die with it: the PDF twin, H-90's page
#: preview and the omission note. Deleting one Artifact and deleting a whole
#: session both remove exactly these, so a new kind is named here once.
SNAPSHOT_SIDECAR_SUFFIXES = (
    VECTOR_TWIN_SUFFIX,
    PAGE_PREVIEW_SUFFIX,
    VECTOR_TWIN_OMITTED_SIDECAR,
)
_VECTOR_TWIN_NOTE_MAX_BYTES = 1024
_VECTOR_TWIN_OMISSION_REASONS = frozenset({"marks", "points"})


def _vector_twin_omission(raw: bytes) -> dict | None:
    """The ``{"reason", "count", "limit"}`` a note says, or None if malformed."""

    try:
        note = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(note, dict) or note.get("reason") not in (
        _VECTOR_TWIN_OMISSION_REASONS
    ):
        return None
    numbers = [note.get("count"), note.get("limit")]
    if not all(type(n) is int and 0 <= n < 2**53 for n in numbers):
        return None
    return {"reason": note["reason"], "count": numbers[0], "limit": numbers[1]}


def _staging_folder(workspace: Path, parts: tuple[str, ...]) -> int | None:
    """A descriptor for the staging folder ``workspace/<parts>``, or None.

    R1-ART-1: the kernel owns the workspace and can replace ``.openai4s`` or a
    staging folder with a link to anywhere. The daemon is not sandboxed, so
    every step below the workspace is opened without following a link, and
    the staged file is then read and removed relative to that descriptor:
    a link only ever names something inside the folder actually opened.
    The walk itself is ``fsprobe.open_folder_nofollow`` (R1-ART-16).
    """

    return open_folder_nofollow(workspace, parts)


def write_workspace_file(workspace: Path, relative: str, data: bytes) -> Path:
    """Write ``workspace/<relative>`` without following a link a Cell left.

    R1-ART-13: the daemon writes into a workspace the kernel owns. The
    folder is opened as R1-ART-1 opens a staging folder (no link below the
    workspace is followed), the bytes go to a new file in it (O_EXCL and
    O_NOFOLLOW), and a rename within that folder then replaces whatever held
    the name -- a link included -- instead of writing through it.
    """

    parts = PurePosixPath(str(relative).replace("\\", "/")).parts
    if not parts or any(part in ("", ".", "..", "/") for part in parts):
        raise OSError(f"not a workspace file name: {relative!r}")
    write_file_nofollow(workspace, parts, data)
    return Path(workspace, *parts)


def open_workspace_file(workspace: Path, parts: tuple[str, ...], flags: int) -> int:
    """Open ``workspace/<parts>`` with ``flags`` without following a link below it.

    R1-ART-14: the reading side of ``write_workspace_file``. The folders are
    opened and held as R1-ART-1 opens a staging folder, and the file is opened
    in the last one with O_NOFOLLOW added, so the descriptor is of the file
    that was inside the workspace when it was opened, whatever a Cell renames
    afterwards. Raises ``OSError`` when a component is a link, is missing or
    is not a folder.
    """

    return open_file_nofollow(workspace, parts, flags)


def _consume_staged(folder: int, name: str) -> None:
    """Remove the staged entry ``name`` of ``folder`` and close ``folder``."""

    try:
        os.unlink(name, dir_fd=folder)
    except OSError:
        pass
    finally:
        os.close(folder)


def vector_twin_staged_name(relative: str) -> str:
    """The flat name ``relative``'s twin is staged under (H-21: a Cell's own
    image can sit in a sub-folder; the staging folder has none, so a link
    there cannot lead the daemon elsewhere). Mirrors the kernel's
    ``provenance.vector_twin_staged_name``."""

    stem = str(PurePosixPath(str(relative).replace("\\", "/")).with_suffix(""))
    return stem.replace("/", "__") + ".pdf"


#: H-21: the extensions of a raster image that can have a vector twin.
_RASTER_TWIN_SUFFIXES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp", ".bmp")

#: H-90: where the kernel's savefig hook stages a PDF figure's first page as
#: a PNG (`provenance.stage_page_preview`; same folder and name rule, pinned
#: equal by a test). Frozen beside the PDF version's snapshot.
PAGE_PREVIEW_STAGING = (".openai4s", "figure-previews")
_PAGE_PREVIEW_MAX_BYTES = 2 * 1024 * 1024


def page_preview_staged_name(relative: str) -> str:
    """The flat name ``relative``'s page preview is staged under. Mirrors the
    kernel's ``provenance.page_preview_staged_name``."""

    stem = str(PurePosixPath(str(relative).replace("\\", "/")).with_suffix(""))
    return stem.replace("/", "__") + ".png"


def vector_twin_path(meta: Mapping[str, Any] | None) -> Path | None:
    """Where a version's vector twin lives: beside its snapshot, or nowhere."""

    snapshot = (meta or {}).get("snapshot_path")
    return Path(str(snapshot) + VECTOR_TWIN_SUFFIX) if snapshot else None


_FIGURE_CHECK_MAX_FIGURES = 20
_FIGURE_CHECK_MAX_ITEMS = 8


def _check_text(value: Any, limit: int = 60) -> str:
    text = " ".join(("" if value is None else str(value)).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def parse_figure_checks(raw: str) -> list[dict]:
    """G-99: the capture snippet's ``__OSFIGCHECK__`` payload, bounded.

    The line comes from the kernel, so every field is re-typed and cut here;
    anything unreadable is dropped rather than trusted.
    """

    try:
        items = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    checks: list[dict] = []
    for item in items[:_FIGURE_CHECK_MAX_FIGURES]:
        if not isinstance(item, dict):
            continue

        def texts(key: str) -> list[str]:
            values = item.get(key)
            if not isinstance(values, list):
                return []
            return [_check_text(v) for v in values[:_FIGURE_CHECK_MAX_ITEMS]]

        overlaps = [
            [_check_text(pair[0]), _check_text(pair[1])]
            for pair in (item.get("overlaps") or [])[:_FIGURE_CHECK_MAX_ITEMS]
            if isinstance(pair, (list, tuple)) and len(pair) == 2
        ]
        count = item.get("overlap_count")
        file = item.get("file")
        check = {
            "figure": _check_text(item.get("figure")) or "figure",
            "file": _check_text(file, 260) if isinstance(file, str) and file else None,
            "overlaps": overlaps,
            "overlap_count": (
                count
                if isinstance(count, int) and count >= len(overlaps)
                else len(overlaps)
            ),
            "out_of_bounds": texts("out_of_bounds"),
            "legend_over_data": texts("legend_over_data"),
            "missing_cjk_font": item.get("missing_cjk_font") is True,
            "round": max(0, min(int(item.get("round") or 0), 99)),
            "rerender": item.get("rerender") is True,
        }
        check["clean"] = not (
            check["overlap_count"]
            or check["out_of_bounds"]
            or check["legend_over_data"]
            or check["missing_cjk_font"]
        )
        checks.append(check)
    return checks


def figure_check_observation(checks: list[dict] | None) -> str:
    """G-99: the after-cell figure check as one observation line for the model.

    Empty when no figure was checked. A figure with issues says what they are
    and whether a re-render is still in budget (at most two per figure, the
    figure-style rule); after that, what is left belongs in ``limitations``.
    """

    if not checks:
        return ""
    clean = [c for c in checks if c.get("clean")]
    parts: list[str] = []
    for check in checks:
        if check.get("clean"):
            continue
        name = check.get("file") or check.get("figure") or "figure"
        found: list[str] = []
        count = int(check.get("overlap_count") or 0)
        if count:
            pairs = "; ".join(
                f"{a!r} / {b!r}" for a, b in (check.get("overlaps") or [])[:3]
            )
            found.append(
                f"{count} overlapping label pair{'s' if count != 1 else ''} ({pairs})"
            )
        if check.get("out_of_bounds"):
            found.append(
                "outside the saved image: "
                + ", ".join(repr(t) for t in check["out_of_bounds"][:3])
            )
        if check.get("legend_over_data"):
            found.append(
                "legend covers data in "
                + ", ".join(repr(t) for t in check["legend_over_data"][:3])
            )
        if check.get("missing_cjk_font"):
            found.append("CJK text but no CJK font is installed (renders as boxes)")
        if check.get("rerender"):
            left = max(0, 2 - int(check.get("round") or 0))
            advice = (
                f"fix and re-render ({left} re-render{'s' if left != 1 else ''} "
                "left), or keep it and list these under limitations"
            )
        else:
            advice = "re-render budget spent: keep it and list these under limitations"
        parts.append(f"{name}: " + ", ".join(found) + f" -- {advice}")
    if clean:
        parts.append(
            f"{len(clean)} figure{'s' if len(clean) != 1 else ''} clean "
            "(no overlapping or clipped labels, no legend over data)"
        )
    return "\n[figure check] " + " | ".join(parts)


def is_text_editable(filename: str | None, content_type: str | None) -> bool:
    name = (filename or "").lower()
    content = (content_type or "").lower()
    # A gzip stream or an Office Open XML zip (``…openxmlformats…`` contains
    # "xml") is a binary container; saving text over it destroys the file.
    if (
        content.startswith("image/")
        or "gzip" in content
        or "openxmlformats" in content
        or name.endswith(_BINARY_EXT)
    ):
        return False
    return (
        name.endswith(_TEXT_EDIT_EXT)
        or content.startswith("text/")
        or any(kind in content for kind in ("json", "csv", "xml", "javascript"))
    )


__all__ = [
    "ArtifactManager",
    "ArtifactOperationError",
    "figure_check_observation",
    "is_text_editable",
    "parse_figure_checks",
]
