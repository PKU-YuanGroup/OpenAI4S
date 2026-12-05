"""Filesystem probes that keep an unreadable path on the caller's error path.

CPython 3.14 reimplemented ``Path.is_symlink()``, ``is_dir()``, ``is_file()``
and ``exists()`` on top of ``os.path`` -- which swallows *every* ``OSError``
and answers ``False``. Through 3.13 only ENOENT/ENOTDIR/EBADF/ELOOP were
swallowed; EACCES, EIO and friends raised. Every guard written as
``try: p.is_symlink() except OSError: refuse`` therefore stops refusing on
3.14 (the container's interpreter): an unreadable path becomes "not a
symlink", and the refusal branch is dead code.

These helpers go through ``os.lstat`` so the distinction survives: absence is
a plain answer, everything else the kernel would not tell us propagates for
the caller to fail closed on.
"""

from __future__ import annotations

import errno
import os
import secrets
import stat
from typing import Literal, Optional, Union

PathLike = Union[str, "os.PathLike[str]"]
Kind = Literal["symlink", "dir", "file", "other"]


def lstat_is_symlink(path: PathLike, *, missing_ok: bool = True) -> bool:
    """``S_ISLNK`` of ``os.lstat(path)``.

    A missing path is not a symlink (``missing_ok``) or raises
    ``FileNotFoundError``; any other ``OSError`` propagates unchanged.
    """
    try:
        return stat.S_ISLNK(os.lstat(path).st_mode)
    except (FileNotFoundError, NotADirectoryError):
        if missing_ok:
            return False
        raise


def lstat_kind(path: PathLike) -> Optional[Kind]:
    """What ``path`` is without following it: ``None`` when absent.

    ``"symlink"`` for any link (dangling or not), ``"dir"``/``"file"`` for a
    real directory or regular file, ``"other"`` for sockets, FIFOs and
    devices. Raises ``OSError`` for anything the caller must not guess about.
    """
    try:
        mode = os.lstat(path).st_mode
    except (FileNotFoundError, NotADirectoryError):
        return None
    if stat.S_ISLNK(mode):
        return "symlink"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    return "other"


# --- Held, no-follow walks below a trusted root -------------------------------
#
# The daemon writes into folders a kernel owns, outside the kernel's sandbox.
# A check of where a path leads, followed by a write by name, leaves a window
# in which a Cell can swap a folder for a link. These walks open the root and
# then every folder below it without following a link and keep each open, so
# whatever is created, read, renamed or removed is inside the folder actually
# opened (R1-ART-1, R1-ART-13, R1-ART-14; moved here by R1-ART-16 so the
# storage layer shares the one walker).

_FOLDER_FLAGS = (
    os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
)
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _plain_parts(parts: "tuple[str, ...] | list[str]") -> "tuple[str, ...]":
    names = tuple(str(part) for part in parts)
    if any(name in ("", ".", "..") or "/" in name or "\x00" in name for name in names):
        raise OSError(errno.EINVAL, f"not a plain relative path: {'/'.join(names)!r}")
    return names


def _walk(root: PathLike, parts: "tuple[str, ...]", *, create: bool = False) -> int:
    """A descriptor for ``root/<parts>``; every step below ``root`` no-follow.

    ``create`` makes a missing folder (``mkdir`` relative to its parent's
    descriptor) before opening it. Raises the ``OSError`` that stopped it:
    ELOOP (or ENOTDIR / EMLINK) for a link, ENOENT for a missing folder.
    """
    descriptor = os.open(root, _FOLDER_FLAGS)
    try:
        for part in parts:
            try:
                child = os.open(part, _FOLDER_FLAGS | _NOFOLLOW, dir_fd=descriptor)
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(part, 0o777, dir_fd=descriptor)
                except FileExistsError:
                    pass
                child = os.open(part, _FOLDER_FLAGS | _NOFOLLOW, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def open_folder_nofollow(
    root: PathLike, parts: "tuple[str, ...] | list[str]"
) -> Optional[int]:
    """A descriptor for the folder ``root/<parts>``, or None when it cannot be.

    ``root`` itself is opened as named (the caller trusts it); no link below
    it is followed. The caller closes the descriptor.
    """
    try:
        return _walk(root, _plain_parts(parts))
    except OSError:
        return None


def open_file_nofollow(
    root: PathLike, parts: "tuple[str, ...] | list[str]", flags: int
) -> int:
    """Open ``root/<parts>`` with ``flags`` (plus O_NOFOLLOW) through a held walk."""
    names = _plain_parts(parts)
    if not names:
        raise IsADirectoryError(errno.EISDIR, "the root itself is not a file")
    folder = _walk(root, names[:-1])
    try:
        return os.open(names[-1], flags | _NOFOLLOW, dir_fd=folder)
    finally:
        os.close(folder)


def write_file_nofollow(
    root: PathLike,
    parts: "tuple[str, ...] | list[str]",
    data: bytes,
    *,
    mode: Optional[int] = None,
    create_folders: bool = False,
    fsync: bool = False,
) -> None:
    """Replace ``root/<parts>`` with ``data`` without following a link.

    The bytes go to a new file in the held folder (O_EXCL, O_NOFOLLOW), which
    is then renamed over the name inside that folder: a rename replaces a
    link instead of following it. ``mode`` None creates the file 0o666 less
    the umask, as ``open(..., "w")`` would; a number sets exactly that mode.
    """
    names = _plain_parts(parts)
    if not names:
        raise IsADirectoryError(errno.EISDIR, "the root itself is not a file")
    folder = _walk(root, names[:-1], create=create_folders)
    temporary: Optional[str] = f".{names[-1]}.{secrets.token_hex(6)}.tmp"
    try:
        descriptor = os.open(
            temporary,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | _NOFOLLOW
            | getattr(os, "O_CLOEXEC", 0),
            0o666 if mode is None else 0o600,
            dir_fd=folder,
        )
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(descriptor, view) :]
            if mode is not None:
                os.fchmod(descriptor, mode & 0o777)
            if fsync:
                os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, names[-1], src_dir_fd=folder, dst_dir_fd=folder)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(temporary, dir_fd=folder)
            except OSError:
                pass
        os.close(folder)


def unlink_file_nofollow(root: PathLike, parts: "tuple[str, ...] | list[str]") -> None:
    """Remove the file ``root/<parts>`` through a held walk.

    Only a regular file (or a link, which is removed and not followed) is
    removed; a folder raises ``IsADirectoryError``.
    """
    names = _plain_parts(parts)
    if not names:
        raise IsADirectoryError(errno.EISDIR, "the root itself is not a file")
    folder = _walk(root, names[:-1])
    try:
        info = os.stat(names[-1], dir_fd=folder, follow_symlinks=False)
        if stat.S_ISDIR(info.st_mode):
            raise IsADirectoryError(errno.EISDIR, f"{names[-1]!r} is a folder")
        os.unlink(names[-1], dir_fd=folder)
    finally:
        os.close(folder)
