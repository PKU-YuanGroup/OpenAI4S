"""Model-only context a Web user turn carries beside the user's own words.

Everything here is appended to the model's copy of a user message (the text
the Action Ledger records and the provider receives), never to the stored
message row the transcript shows.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from openai4s.execution.dependencies import ran_in_own_kernel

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


# --- G-75: the user changed the shared kernel ---------------------------------
# With the Notebook's REPL on, the user can run code in the kernel the agent
# works in. The agent's next turn heard nothing of it and went on from the
# state it remembered. The next user turn now says that the user ran code
# since then and, where the execution log knows, which variables it changed.

#: Origin the execution log records for a cell the user ran in the Notebook.
USER_CELL_ORIGIN = "user"
#: Variable names listed per note; the rest are counted.
MAX_NOTED_VARIABLES = 20

USER_KERNEL_NOTE_PREFIX = "[System note: since your last action the user ran "


def _names(cells: list[Mapping[str, Any]], key: str) -> list[str]:
    seen: dict[str, None] = {}
    for cell in cells:
        values = cell.get(key)
        if isinstance(values, (list, tuple)):
            for value in values:
                if isinstance(value, str) and value:
                    seen.setdefault(value, None)
    return list(seen)


def _listed(names: list[str]) -> str:
    shown = ", ".join(names[:MAX_NOTED_VARIABLES])
    extra = len(names) - MAX_NOTED_VARIABLES
    return shown + (f" and {extra} more" if extra > 0 else "")


def user_kernel_note(
    store: Any,
    root_frame_id: str,
    *,
    branch_id: str | None,
    since_ms: int | None,
) -> str:
    """The note for Notebook cells the user ran after ``since_ms``, or ``""``.

    ``since_ms`` is the previous user message's time. An agent turn and a
    Notebook cell never run at once (one FIFO execution queue per session),
    so a cell recorded after the previous turn began ran after that turn's
    last action, and one recorded before it was reported to that turn. A
    background job the user started is not one of them: it ran in a kernel of
    its own and changed nothing in the shared one.
    """

    try:
        try:
            cells = store.list_cells(root_frame_id, branch_id=branch_id)
        except TypeError:
            cells = store.list_cells(root_frame_id)
    except Exception:  # noqa: BLE001 - a note never fails a turn
        return ""
    ran = [
        cell
        for cell in cells or ()
        if isinstance(cell, Mapping)
        and cell.get("origin") == USER_CELL_ORIGIN
        and not ran_in_own_kernel(cell)
        and (since_ms is None or int(cell.get("created_at") or 0) > int(since_ms))
    ]
    if not ran:
        return ""
    languages = sorted({str(cell.get("language") or "python").lower() for cell in ran})
    count = len(ran)
    parts = [
        f"{count} cell{'s' if count != 1 else ''} of their own in the shared "
        f"kernel ({', '.join(languages)}), so its state may differ from what "
        "you last saw."
    ]
    writes = _names(ran, "variable_writes")
    deletes = _names(ran, "variable_deletes")
    if writes:
        parts.append(f"They assigned: {_listed(writes)}.")
    if deletes:
        parts.append(f"They deleted: {_listed(deletes)}.")
    if any(cell.get("mutation_uncertain") for cell in ran) or not (writes or deletes):
        parts.append("Which variables changed is not fully known.")
    failed = sum(1 for cell in ran if cell.get("error") or cell.get("interrupted"))
    if failed:
        parts.append(f"{failed} of them ended with an error or an interrupt.")
    parts.append(
        "Re-check the variables, files and models you rely on before using "
        "them, and rebuild what changed."
    )
    return USER_KERNEL_NOTE_PREFIX + " ".join(parts) + "]"


def previous_user_message_ms(
    store: Any, root_frame_id: str, *, branch_id: str | None, before_seq: Any
) -> int | None:
    """When the user message before ``before_seq`` was stored, or ``None``."""

    try:
        rows = store.list_messages(
            root_frame_id,
            branch_id=branch_id,
            before_seq=before_seq,
            newest_first=True,
            limit=200,
        )
    except Exception:  # noqa: BLE001
        return None
    for row in rows or ():
        if isinstance(row, Mapping) and row.get("role") == "user":
            try:
                return int(row.get("created_at") or 0)
            except (TypeError, ValueError):
                return None
    return None


__all__ = [
    "MANIFEST_HEADING",
    "MANIFEST_LOAD_NOTE",
    "MAX_MANIFEST_FILES",
    "MAX_PREVIEW_BYTES",
    "MAX_PREVIEW_LINES",
    "USER_KERNEL_NOTE_PREFIX",
    "attachment_manifest",
    "previous_user_message_ms",
    "user_kernel_note",
]
