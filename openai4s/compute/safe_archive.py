"""Hostile-input-safe tar extraction for remote-compute harvests.

An ``out.tar.gz`` arrives from a remote machine we do not control, so it is
attacker-shaped input even on the happy path: a compromised or merely buggy job
can hand back absolute paths, ``..`` traversal, symlinks that redirect a later
member's write outside the harvest dir, device/FIFO nodes, or a gzip bomb.

``tarfile.extractall`` defends against none of that on Python 3.10-3.13, where
the default extraction filter is still ``fully_trusted``.

The contract here is enumerate-then-extract:

  1. read the member list and reject the whole archive if *any* member is
     unsafe — a partial extraction of a hostile archive is still a compromise;
  2. stream each member into a private temp dir under a hard byte cap, so a
     bomb trips the cap instead of the disk;
  3. only once every member has landed and verified, move the tree into place.

Rejection is all-or-nothing and raises ``UnsafeArchiveError``. Callers map that
to a failed harvest — never to a partial success.
"""

from __future__ import annotations

import errno
import os
import shutil
import tarfile
from pathlib import Path

# Caps sized for a scientific harvest (model outputs, logs, structures) while
# still bounding a bomb. Callers may tighten but should not loosen silently.
DEFAULT_MAX_FILES = 20_000
DEFAULT_MAX_FILE_BYTES = 2 * 1024**3  # 2 GiB per member
DEFAULT_MAX_TOTAL_BYTES = 8 * 1024**3  # 8 GiB decompressed
DEFAULT_MAX_RATIO = 200  # decompressed:compressed


class UnsafeArchiveError(Exception):
    """The archive was rejected before anything was written to ``dest``."""


#: What reading or laying out an archive raises when the *archive* is at
#: fault: corrupt or truncated (TarError, into which tarfile turns zlib.error;
#: EOFError; gzip's BadGzipFile, an OSError), or members that cannot form one
#: tree -- a file where a directory goes, a duplicated name, a name the file
#: system refuses (too long, not UTF-8 on APFS). The compute manager catches
#: only UnsafeArchiveError, so each of these escaped it.
_ARCHIVE_FAULTS = (tarfile.TarError, EOFError, OSError)

#: The errors among these that are about this computer, and only for now: a full disk, a
#: quota, a failing device, too many open files. The caller gets them as they are, and may
#: extract the same archive later.
_NOT_ITS_FAULT = frozenset(
    {errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.EMFILE, errno.ENFILE}
)


def _is_ours(error: BaseException) -> bool:
    return isinstance(error, OSError) and error.errno in _NOT_ITS_FAULT


def _reject(name: str, reason: str) -> "UnsafeArchiveError":
    return UnsafeArchiveError(f"unsafe archive member {name!r}: {reason}")


def _validate_name(member: tarfile.TarInfo, dest: Path) -> Path:
    """Return the resolved destination path, or raise if the name escapes."""
    name = member.name
    if not name or name in (".", "./"):
        raise _reject(name, "empty member name")
    # Defense in depth: tar's name field is NUL-terminated, so tarfile already
    # truncates at the first NUL and this cannot fire for a real archive. It
    # guards the function's own contract for any non-tarfile caller.
    if "\x00" in name:
        raise _reject(name, "NUL byte in name")
    # PureWindowsPath-style drive/UNC prefixes are absolute on Windows even
    # though posixpath calls them relative.
    if name.startswith(("/", "\\")) or (len(name) > 1 and name[1] == ":"):
        raise _reject(name, "absolute path")
    parts = Path(name).parts
    if ".." in parts:
        raise _reject(name, "'..' traversal")
    # Resolve without following links (dest itself is a fresh dir we own).
    target = (dest / name).resolve()
    dest_resolved = dest.resolve()
    if target != dest_resolved and dest_resolved not in target.parents:
        raise _reject(name, f"resolves outside destination ({target})")
    return target


def _validate_type(member: tarfile.TarInfo) -> None:
    if member.issym() or member.islnk():
        raise _reject(member.name, "symlink/hardlink members are not allowed")
    if member.ischr() or member.isblk() or member.isfifo() or member.isdev():
        raise _reject(member.name, "device/FIFO members are not allowed")
    if not (member.isfile() or member.isdir()):
        raise _reject(member.name, f"unsupported member type {member.type!r}")


def _open_tar(archive: Path | int) -> tarfile.TarFile:
    """``tarfile.open`` on a path, or on an already-open descriptor."""
    if isinstance(archive, int):
        return tarfile.open(
            fileobj=os.fdopen(archive, "rb", closefd=False), mode="r:gz"
        )
    return tarfile.open(archive, "r:gz")


def safe_extract_tar(
    archive: Path | int,
    dest: Path,
    *,
    max_files: int = DEFAULT_MAX_FILES,
    max_file_bytes: int = DEFAULT_MAX_FILE_BYTES,
    max_total_bytes: int = DEFAULT_MAX_TOTAL_BYTES,
    max_ratio: int = DEFAULT_MAX_RATIO,
) -> list[Path]:
    """Extract ``archive`` into ``dest``, rejecting hostile members outright.

    ``archive`` is a path, or an already-open read-only file descriptor. A
    caller that holds one because it opened the archive itself with
    ``O_NOFOLLOW`` -- to make sure of what it was opening, which only matters
    before this function ever sees it -- passes that descriptor instead of a
    path, so nothing here reopens the name and is fooled by whatever a race
    put there since. The descriptor is read, never closed: the caller that
    opened it is the one that closes it.

    Returns the list of extracted file paths. Raises ``UnsafeArchiveError`` if
    the archive violates any path, type, or size constraint, and the ``OSError``
    itself if this computer has no room for it, for one. In both cases ``dest`` is
    left untouched.
    """
    dest = Path(dest)
    compressed_size = (
        os.fstat(archive).st_size
        if isinstance(archive, int)
        else archive.stat().st_size
    )

    try:
        tf = _open_tar(archive)
    except _ARCHIVE_FAULTS as error:
        if _is_ours(error):
            raise
        raise UnsafeArchiveError(
            f"archive is not a readable tar.gz: {error}"
        ) from error
    with tf:
        try:
            members = tf.getmembers()
        except _ARCHIVE_FAULTS as error:
            if _is_ours(error):
                raise
            raise UnsafeArchiveError(
                f"archive is not a readable tar: {error}"
            ) from error

        if len(members) > max_files:
            raise UnsafeArchiveError(
                f"archive has {len(members)} members, over the {max_files} cap"
            )

        # Pass 1: validate every member before writing a single byte.
        declared_total = 0
        for m in members:
            _validate_type(m)
            _validate_name(m, dest)
            if m.isfile():
                if m.size > max_file_bytes:
                    raise _reject(
                        m.name, f"declared size {m.size} over the {max_file_bytes} cap"
                    )
                declared_total += m.size
        if declared_total > max_total_bytes:
            raise UnsafeArchiveError(
                f"archive declares {declared_total} bytes, over the "
                f"{max_total_bytes} cap"
            )
        if compressed_size > 0 and declared_total / compressed_size > max_ratio:
            raise UnsafeArchiveError(
                f"compression ratio {declared_total / compressed_size:.0f}:1 over "
                f"the {max_ratio}:1 cap (possible decompression bomb)"
            )

        # Pass 2: stream into a private staging dir next to dest. The declared
        # sizes above are only a header claim, so the real cap is enforced here
        # against bytes actually written. `dest` is not touched until the whole
        # archive has landed here.
        staging = Path(dest).parent / f".{dest.name}.unpack"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        # Resolved once, and compared against resolved targets below.
        # `_validate_name` returns a *resolved* path, so on a destination under
        # a symlinked ancestor — macOS puts temp dirs under /var, a symlink to
        # /private/var — the unresolved staging path is not a prefix of it and
        # the move loop dies with "is not in the subpath of". Nothing hostile
        # is required to hit that; an ordinary harvest into a temp workspace
        # does it.
        staging = staging.resolve()
        try:
            try:
                extracted = _stage(
                    tf, members, staging, max_file_bytes, max_total_bytes
                )
            except _ARCHIVE_FAULTS as error:
                if _is_ours(error):
                    raise
                raise UnsafeArchiveError(
                    f"archive cannot be extracted whole: {error}"
                ) from error

            # Verified — move into place. Merge rather than replace: an ssh
            # harvest drops logs into the same dest.
            dest.mkdir(parents=True, exist_ok=True)
            moved: list[Path] = []
            for path in extracted:
                rel = path.relative_to(staging)
                final = dest / rel
                final.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(path), str(final))
                moved.append(final)
            return moved
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def _stage(
    tf: tarfile.TarFile,
    members: list[tarfile.TarInfo],
    staging: Path,
    max_file_bytes: int,
    max_total_bytes: int,
) -> list[Path]:
    """Write every member under `staging`; each file exactly once.

    Exclusive creation is what makes the tree one tree: a second member with
    the same name -- or a name the volume folds onto an earlier one, or one
    that normalises to `staging` itself (``./.``) -- finds its target taken
    and raises, where a plain ``open(..., "wb")`` overwrote the first, or
    opened the staging directory.
    """
    written_total = 0
    extracted: list[Path] = []
    for m in members:
        target = _validate_name(m, staging)
        if m.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        src = tf.extractfile(m)
        if src is None:
            continue
        written = 0
        with open(target, "xb") as out:
            while True:
                chunk = src.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                written_total += len(chunk)
                if written > max_file_bytes:
                    raise _reject(
                        m.name, f"actual size exceeds the {max_file_bytes} cap"
                    )
                if written_total > max_total_bytes:
                    raise UnsafeArchiveError(
                        f"archive exceeds the {max_total_bytes} byte cap "
                        f"during extraction (possible decompression bomb)"
                    )
                out.write(chunk)
        extracted.append(target)
    return extracted
