"""Model-only context a Web user turn carries beside the user's own words.

Everything here is appended to the model's copy of a user message (the text
the Action Ledger records and the provider receives), never to the stored
message row the transcript shows.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

# --- G-133: what the files attached to a message are -------------------------
# The model was told only that attachments are "in the working directory". It
# listed the directory, read one CSV in three pages, globbed twice and tried a
# write before its first Cell -- eight tool calls and 136k tokens to learn the
# path, the size and the columns of one file. The manifest says those up front
# and says once that data is loaded in the kernel, not paged with read tools.

#: At most this many attachments are described; the rest are counted.
MAX_MANIFEST_FILES = 20
#: Never more than this many lines of a file are shown.
MAX_PREVIEW_LINES = 5
#: Characters kept of one preview line.
MAX_PREVIEW_LINE_CHARS = 160
#: A text file up to this size gets a preview and a line count; a larger one
#: is described by its size alone (the daemon does not read it).
MAX_PREVIEW_BYTES = 2 * 1024 * 1024

_TABLE_SUFFIXES = frozenset({".csv", ".tsv", ".tab"})
_SPREADSHEET_SUFFIXES = frozenset({".xlsx", ".xls", ".ods", ".parquet", ".feather"})
_IMAGE_SUFFIXES = frozenset(
    {".png", ".jpg", ".jpeg", ".gif", ".svg", ".tif", ".tiff", ".webp", ".bmp"}
)
_TEXT_SUFFIXES = frozenset(
    {
        ".txt",
        ".md",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".xml",
        ".fasta",
        ".fa",
        ".faa",
        ".fna",
        ".fastq",
        ".fq",
        ".vcf",
        ".gff",
        ".gff3",
        ".gtf",
        ".bed",
        ".sam",
        ".pdb",
        ".cif",
        ".mmcif",
        ".sdf",
        ".mol",
        ".mol2",
        ".smi",
        ".nwk",
        ".newick",
        ".phy",
        ".aln",
        ".log",
        ".ini",
        ".toml",
        ".py",
        ".r",
        ".sh",
        ".tex",
        ".html",
    }
)

MANIFEST_HEADING = (
    "[System note: files attached to this message, model context only. Paths "
    "are relative to the working directory.]"
)
MANIFEST_LOAD_NOTE = (
    "Load data files in the kernel -- e.g. `pd.read_csv(path)` in a ```python "
    "cell, `read.csv(path)` in an ```r cell -- rather than paging them through "
    "read_text_file; the lines above are only a preview."
)


def _kind(name: str) -> str:
    suffix = PurePosixPath(name.lower()).suffix
    if suffix in _TABLE_SUFFIXES:
        return "table"
    if suffix in _SPREADSHEET_SUFFIXES:
        return "spreadsheet"
    if suffix in _IMAGE_SUFFIXES:
        return "image"
    if suffix == ".pdf":
        return "pdf"
    if suffix in _TEXT_SUFFIXES:
        return "text"
    return "file"


def _size(size: Any) -> str:
    try:
        value = float(size)
    except (TypeError, ValueError):
        return "size unknown"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{int(value)} B" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return "size unknown"  # pragma: no cover - the loop always returns


def _relative_path(artifact: Mapping[str, Any], workspace: Path) -> str | None:
    """The artifact's workspace-relative path, lexically; never resolved."""

    stored = artifact.get("path")
    if isinstance(stored, str) and stored:
        candidate = Path(stored)
        if candidate.is_absolute():
            try:
                return candidate.relative_to(workspace).as_posix()
            except ValueError:
                try:
                    return candidate.relative_to(workspace.resolve()).as_posix()
                except (ValueError, OSError):
                    pass
    filename = artifact.get("filename")
    if isinstance(filename, str) and filename and not Path(filename).is_absolute():
        parts = PurePosixPath(filename.replace("\\", "/")).parts
        if parts and ".." not in parts:
            return PurePosixPath(*parts).as_posix()
    return None


def _preview(
    workspace: Path, relative: str, kind: str
) -> tuple[int | None, list[str], int | None]:
    """``(size, first lines, line count)`` read through the verified opener.

    The opener is the file tools' own: no symlink, no hardlink, no secret
    path, regular files only, so a workspace entry swapped for a link to a
    credential is refused here exactly as ``read_text_file`` refuses it.
    """

    from openai4s.host.files import WorkspaceFileService
    from openai4s.server.text_decoding import decode_text

    files = WorkspaceFileService(
        data_dir=workspace, frame_id=lambda: None, workspace=lambda: workspace
    )
    try:
        with files.open_verified_read(relative) as opened:
            size = opened.size_bytes
            if kind not in {"table", "text"} or size > MAX_PREVIEW_BYTES:
                return size, [], None
            raw = opened.handle.read(MAX_PREVIEW_BYTES + 1)
    except (OSError, ValueError):
        return None, [], None
    if b"\x00" in raw[:8192]:
        return size, [], None
    text, _encoding = decode_text(raw)
    lines = text.splitlines()
    shown = [
        (
            line
            if len(line) <= MAX_PREVIEW_LINE_CHARS
            else line[: MAX_PREVIEW_LINE_CHARS - 1] + "…"
        )
        for line in lines[:MAX_PREVIEW_LINES]
    ]
    return size, shown, len(lines)


def attachment_manifest(
    store: Any, workspace: Path | str, attachments: Iterable[Mapping[str, Any]]
) -> str:
    """The note describing a message's attached files, or ``""`` for none.

    ``attachments`` is the message's validated ``[{artifact_id, name}]``. For
    each file (up to ``MAX_MANIFEST_FILES``) it gives the workspace-relative
    path, size and kind; a small table or text file also gets up to
    ``MAX_PREVIEW_LINES`` lines and its line or row count.
    """

    items = [item for item in attachments or () if isinstance(item, Mapping)]
    if not items:
        return ""
    workspace = Path(workspace)
    lines = [MANIFEST_HEADING]
    for item in items[:MAX_MANIFEST_FILES]:
        artifact_id = str(item.get("artifact_id") or "")
        name = str(item.get("name") or artifact_id or "attachment")
        try:
            artifact = store.get_artifact(artifact_id) if artifact_id else None
        except Exception:  # noqa: BLE001 - a manifest line never fails a turn
            artifact = None
        relative = _relative_path(artifact, workspace) if artifact else None
        kind = _kind(relative or name)
        if relative is None:
            lines.append(f"- {name} · {kind} · not found in the working directory")
            continue
        size, shown, count = _preview(workspace, relative, kind)
        if size is None:
            lines.append(
                f"- {relative} · {kind} · not readable in the working directory"
            )
            continue
        entry = f"- {relative} · {_size(size)} · {kind}"
        if count is not None:
            if kind == "table":
                entry += f" · {max(0, count - 1)} rows + header"
            else:
                entry += f" · {count} lines"
        lines.append(entry)
        lines.extend(f"    {line}" for line in shown)
    if len(items) > MAX_MANIFEST_FILES:
        lines.append(f"- … and {len(items) - MAX_MANIFEST_FILES} more attached files")
    lines.append(MANIFEST_LOAD_NOTE)
    return "\n".join(lines)


__all__ = [
    "MANIFEST_HEADING",
    "MANIFEST_LOAD_NOTE",
    "MAX_MANIFEST_FILES",
    "MAX_PREVIEW_BYTES",
    "MAX_PREVIEW_LINES",
    "attachment_manifest",
]
