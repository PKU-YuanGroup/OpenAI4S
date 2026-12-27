"""Stage 8 host-side Notebook reads and cross-language lineage.

File reads are mapped to Artifact versions on the host after a Cell returns.
A read becomes an input→output edge to the Cell's own outputs only when the
bytes it read are provably one version's: the file is unchanged across the
Cell and a bounded digest of it equals that version's checksum (P0-3). Every
other observed read stays in ``files_read`` unlinked -- absence of evidence,
not absence of a dependency.  This is deliberately independent of in-kernel
provenance so Python and R share one rule.  The official live REPL is the
Stage 8 flag; the older developer ``notebook_repl`` switch remains an
independent override.
"""

from __future__ import annotations

import hashlib
import os
import posixpath
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from openai4s.storage.artifact_observations import CAPTURE_KIND_HEAD_CHECKSUM_REUSED

#: P0-3: bytes hashed to prove one observed read (the capture snapshot's own
#: digest ceiling) and in total for one Cell, so binding stays bounded.
MAX_VERIFIED_READ_FILE_BYTES = 8 * 1024 * 1024
MAX_VERIFIED_READ_CELL_BYTES = 32 * 1024 * 1024
_HASH_CHUNK = 1024 * 1024
_SKIP_PREFIXES = ("http://", "https://", "s3://", "ftp://")
#: The Settings switch for manual Notebook cells, persisted in the store.
#: Off unless someone turns it on; `OPENAI4S_NOTEBOOK_REPL` still forces it on.
NOTEBOOK_REPL_SETTING = "notebook_repl_enabled"


def notebook_repl_setting(store: Any) -> bool | None:
    """The stored switch, or None when it was never set (or cannot be read)."""

    reader = getattr(store, "get_setting", None)
    if not callable(reader):
        return None
    try:
        value = reader(NOTEBOOK_REPL_SETTING)
    except Exception:  # noqa: BLE001 - an unreadable switch is an unset one
        return None
    if value is None:
        return None
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _forced_on(config: Any) -> bool:
    flags = getattr(config, "roadmap_features", None)
    if flags is not None and bool(
        getattr(flags, "stage8_live_notebook_lineage", False)
    ):
        return True
    return bool(getattr(config, "notebook_repl", False))


def official_notebook_enabled(config: Any, store: Any = None) -> bool:
    """Whether the live Notebook is a first-class execution path.

    The environment (or the Stage 8 flag) forces it on; otherwise it follows
    the Settings switch in ``store``, which defaults to off.
    """

    return _forced_on(config) or bool(notebook_repl_setting(store))


def notebook_settings(config: Any, store: Any, *, can_change: bool) -> dict:
    """``GET /notebook/settings``: the switch, and whether this caller may flip it."""

    forced = _forced_on(config)
    return {
        "repl_enabled": official_notebook_enabled(config, store),
        # On by environment/flag: the switch cannot turn it off.
        "env_forced": forced,
        "can_change": bool(can_change) and not forced,
    }


def set_notebook_repl(store: Any, enabled: bool) -> None:
    store.set_setting(NOTEBOOK_REPL_SETTING, "1" if enabled else "0")


def _output_version_ids(artifacts: Sequence[Mapping[str, Any]]) -> list[str]:
    """The captured versions this Cell owns: the only ones that get edges.

    ``version_created`` and ``same_cell_merge`` are this Cell's outputs. A
    ``head_checksum_reused`` version belongs to the Cell that first produced
    those bytes. A record without a kind comes from the default capture path,
    which never reuses another Cell's head, so it is this Cell's own.
    """

    owned: list[str] = []
    for item in artifacts:
        if (
            not isinstance(item, Mapping)
            or item.get("capture_kind") == CAPTURE_KIND_HEAD_CHECKSUM_REUSED
        ):
            continue
        version_id = str(item.get("version_id") or item.get("latest_version_id") or "")
        if version_id and version_id not in owned:
            owned.append(version_id)
    return owned


def _file_identity(status: os.stat_result) -> tuple[int, int, int, int, int]:
    """The capture snapshot's change-detection identity, minus its digest."""

    return (
        int(status.st_dev),
        int(status.st_ino),
        int(status.st_size),
        int(status.st_mtime_ns),
        int(status.st_ctime_ns),
    )


def _hash_descriptor(descriptor: int, size: int) -> tuple[str, int]:
    """SHA-256 of an open file, reading at most ``size + 1`` bytes.

    One byte past the recorded size is enough to notice a file that grew while
    it was hashed; the caller compares the count with the size.
    """

    hasher = hashlib.sha256()
    total = 0
    limit = size + 1
    while total < limit:
        chunk = os.read(descriptor, min(_HASH_CHUNK, limit - total))
        if not chunk:
            break
        hasher.update(chunk)
        total += len(chunk)
    return hasher.hexdigest(), total


def verified_file_digest(
    path: Path | str,
    *,
    max_bytes: int,
    expected: Sequence[Any] | None = None,
) -> tuple[str | None, str, int]:
    """Hash one regular live file without following or blocking on it.

    Returns ``(digest, reason, bytes_read)``. ``digest`` is None unless
    ``reason`` is ``"verified"``; otherwise ``reason`` is ``missing``,
    ``unreadable``, ``not_regular``, ``changed`` or ``over_budget``.

    ``expected`` is a capture-snapshot state ``(dev, ino, size, mtime_ns,
    ctime_ns, digest | None)``. When given, the file must still have exactly
    that identity, and that digest where the snapshot took one, or it is
    ``changed``. The descriptor is opened ``O_NOFOLLOW | O_NONBLOCK`` (a
    symlink is refused and a FIFO cannot block), must be a readable regular
    file, and is checked again after hashing, through the descriptor and the
    name: a write, truncation or rename racing the hash makes the bytes
    ``changed``, never evidence.
    """

    try:
        descriptor = os.open(
            path,
            os.O_RDONLY
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_NONBLOCK", 0),
        )
    except FileNotFoundError:
        return None, "missing", 0
    except OSError:
        return None, "unreadable", 0
    bytes_read = 0
    try:
        first = os.fstat(descriptor)
        if not stat.S_ISREG(first.st_mode):
            return None, "not_regular", 0
        # The capture snapshot gives a file nobody may read a metadata-only
        # identity; the worker could not have read it either.
        if not first.st_mode & (stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH):
            return None, "unreadable", 0
        identity = _file_identity(first)
        if expected is not None and tuple(expected[:5]) != identity:
            return None, "changed", 0
        if identity[2] > max_bytes:
            return None, "over_budget", 0
        digest, bytes_read = _hash_descriptor(descriptor, identity[2])
        after = os.fstat(descriptor)
        named = os.stat(path, follow_symlinks=False)
        if (
            bytes_read != identity[2]
            or _file_identity(after) != identity
            or not os.path.samestat(after, named)
            or _file_identity(named) != identity
        ):
            return None, "changed", bytes_read
        if (
            expected is not None
            and len(expected) > 5
            and expected[5] is not None
            and expected[5] != digest
        ):
            return None, "changed", bytes_read
        return digest, "verified", bytes_read
    except OSError:
        return None, "unreadable", bytes_read
    finally:
        os.close(descriptor)


class _BeforeIndex:
    """A read's capture-snapshot state under any spelling of the workspace.

    Snapshot keys are ``str(workspace / relative)`` in whatever spelling the
    capture was handed, while reads are normalised against the resolved root.
    The same spelling is the fast path. On a miss each snapshot directory is
    resolved once, so ``/var`` against ``/private/var`` (macOS) or any other
    symlinked prefix still finds the entry instead of making every read
    silently unlinked on one platform.
    """

    def __init__(
        self, before: Mapping[str, Any], root: Path, resolved_root: Path
    ) -> None:
        self._before = before
        self._prefixes = tuple(
            dict.fromkeys((Path(str(root)), Path(os.path.abspath(root)), resolved_root))
        )
        self._resolved_root = str(resolved_root)
        self._resolved: dict[str, Any] | None = None

    def get(self, relative: str) -> Any:
        for prefix in self._prefixes:
            state = self._before.get(str(prefix / relative))
            if state is not None:
                return state
        if self._resolved is None:
            self._resolved = (
                {} if self._spelled_like_a_prefix() else self._resolve_keys()
            )
        return self._resolved.get(relative)

    def _spelled_like_a_prefix(self) -> bool:
        """Whether the snapshot already uses a spelling ``get`` tried.

        One snapshot is one ``rglob`` of one root, so every key shares its
        prefix. When that prefix is one of ours, a miss is a real miss (a file
        created during the Cell, say) and resolving every snapshot directory
        would be wasted work on each such Cell.
        """

        first = next(iter(self._before), None)
        if first is None:
            return True
        text = str(first)
        return any(text.startswith(str(prefix) + os.sep) for prefix in self._prefixes)

    def _resolve_keys(self) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        parents: dict[str, str] = {}
        for key, state in self._before.items():
            parent, name = os.path.split(str(key))
            real_parent = parents.get(parent)
            if real_parent is None:
                real_parent = os.path.realpath(parent)
                parents[parent] = real_parent
            try:
                relative = os.path.relpath(
                    os.path.join(real_parent, name), self._resolved_root
                )
            except ValueError:
                continue
            if relative == os.pardir or relative.startswith(os.pardir + os.sep):
                continue
            resolved.setdefault(relative.replace(os.sep, "/"), state)
        return resolved


def _version_with_checksum(
    store: Any,
    *,
    filename: str,
    checksum: str,
    root_frame_id: str,
    project_id: str,
    exclude: Sequence[str],
) -> str | None:
    """This session's version of the Artifact at ``filename`` with these bytes.

    Head first, then newest. Only the one Artifact this session keeps at that
    path is a candidate: a checksum search across Artifacts or sessions would
    answer whether some other session holds the same bytes.
    """

    artifact = store.artifact_by_scope_filename(
        filename, root_frame_id=root_frame_id, project_id=project_id
    )
    if not isinstance(artifact, Mapping) or not artifact.get("artifact_id"):
        return None
    versions = [
        row
        for row in store.list_versions(str(artifact["artifact_id"])) or []
        if isinstance(row, Mapping)
    ]
    # ``list_versions`` is newest-first; a stable sort moves the head in front.
    versions.sort(key=lambda row: not row.get("is_latest"))
    for row in versions:
        version_id = str(row.get("version_id") or "")
        if version_id and version_id not in exclude and row.get("checksum") == checksum:
            return version_id
    return None


def _link_inputs(
    store: Any,
    *,
    inputs: Sequence[str],
    outputs: Sequence[str],
    producing_cell_id: str | None,
    frame_id: str,
) -> None:
    """One edge per (input, output, Cell), however many times binding runs."""

    for output_id in outputs:
        present = {
            str(row.get("version_id") or "")
            for row in store.lineage_inputs(
                output_id, producing_cell_id=producing_cell_id
            )
            or []
            if isinstance(row, Mapping)
        }
        for input_id in inputs:
            if input_id == output_id or input_id in present:
                continue
            store.add_lineage_edge(
                input_version_id=input_id,
                output_version_id=output_id,
                producing_cell_id=producing_cell_id,
                frame_id=frame_id,
            )


def workspace_reads(
    workspace: Path | str, observed_reads: Sequence[str]
) -> tuple[list[str], set[str]]:
    """The files of the workspace that a Cell was seen to read, each by its own name.

    The second value is those observed under their resolved spelling. A Python read
    reports the name it opened; if that name is a symlink, the target may have changed
    since, so only a read that named the file itself can be pinned to it.
    """

    reads: list[str] = []
    named_directly: set[str] = set()
    resolved_root = Path(workspace).resolve()
    for raw in observed_reads:
        text = str(raw or "").replace("\\", "/").strip()
        if (
            not text
            or text.startswith(_SKIP_PREFIXES)
            or text.startswith("/")
            or ".." in Path(text).parts
        ):
            continue
        try:
            relative = str((resolved_root / text).resolve().relative_to(resolved_root))
        except (OSError, ValueError):
            continue
        if not relative:
            continue
        if relative not in reads:
            reads.append(relative)
        if posixpath.normpath(text) == relative.replace(os.sep, "/"):
            named_directly.add(relative)
    return reads, named_directly


def bind_cell_lineage(
    store: Any,
    *,
    workspace: Path | str,
    artifacts: Sequence[Mapping[str, Any]],
    root_frame_id: str,
    project_id: str,
    producing_cell_id: str | None,
    observed_reads: Sequence[str],
    frame_id: str | None = None,
    before: Mapping[str, Any] | None = None,
    max_file_bytes: int = MAX_VERIFIED_READ_FILE_BYTES,
    max_cell_bytes: int = MAX_VERIFIED_READ_CELL_BYTES,
) -> list[str]:
    """Keep every observed read; link only the reads whose bytes are proven.

    Returns the normalised workspace-relative read set, the Cell's
    ``files_read``, linked or not. ``before`` is the capture snapshot taken
    before the Cell ran. A read links to this Cell's outputs only when its file
    is unchanged since then (the snapshot's own identity), is read under the
    name it was observed by, hashes within ``max_file_bytes`` (and, over the
    whole Cell, ``max_cell_bytes``), and that digest equals a version of the
    session's Artifact at that path: head first, then newest. Anything short
    of that -- a path the Cell wrote or created, an alias, a file over budget,
    an unreadable or concurrently changed file, a path no version in this
    session holds -- stays observed and unlinked. Without ``before`` nothing
    can be proven, so nothing is linked: fail closed rather than guess.
    """

    root = Path(workspace)
    resolved_root = root.resolve()
    reads, named_directly = workspace_reads(root, observed_reads)
    output_ids = _output_version_ids(artifacts)
    if not output_ids or before is None or not reads:
        # Nothing this Cell owns can receive an edge (a capture that reused
        # another Cell's checksum-equal head is history: its observation row
        # records this Cell's facts and the version keeps its own edges), or
        # there is no Cell-start evidence to prove a read with.
        return reads
    index = _BeforeIndex(before, root, resolved_root)
    remaining = max(0, int(max_cell_bytes))
    input_ids: list[str] = []
    for relative in reads:
        if relative not in named_directly:
            continue
        state = index.get(relative)
        if state is None:
            # Created during the Cell, or not a regular file it could capture.
            continue
        digest, _reason, spent = verified_file_digest(
            resolved_root / relative,
            max_bytes=min(int(max_file_bytes), remaining),
            expected=state,
        )
        remaining = max(0, remaining - spent)
        if digest is None:
            continue
        version_id = _version_with_checksum(
            store,
            filename=relative.replace(os.sep, "/"),
            checksum=digest,
            root_frame_id=root_frame_id,
            project_id=project_id,
            exclude=output_ids,
        )
        if version_id and version_id not in input_ids:
            input_ids.append(version_id)
    if input_ids:
        _link_inputs(
            store,
            inputs=input_ids,
            outputs=output_ids,
            producing_cell_id=producing_cell_id,
            frame_id=frame_id or root_frame_id,
        )
    return reads
