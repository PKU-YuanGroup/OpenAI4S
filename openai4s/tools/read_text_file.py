"""UTF-8 workspace file-reading control tool."""

from __future__ import annotations

from typing import Any, Mapping

from openai4s.tools.base import Tool
from openai4s.tools.contexts import WorkspaceToolContext

#: How much decoded text one window may return. `limit` bounds how many lines
#: come back and says nothing about how long they are, so a thousand-line
#: window over megabyte-long lines was a gigabyte of "bounded" reply.
_MAX_CONTENT_CHARS = 400_000


class ReadTextFileTool(Tool):
    """Read a bounded line window, preserving the binary-file response shape."""

    name = "read_text_file"
    host_method = "read_file"
    description = "Read a UTF-8 text file from the workspace, optionally a line window."
    parameters = {
        "properties": {
            "path": {
                "type": "string",
                "minLength": 1,
                "description": "File to read.",
            },
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": "0-based first line to return.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 10000,
                "description": "Maximum number of lines to return.",
            },
        },
        "required": ["path"],
    }
    permission_target_key = "path"
    secret_path_key = "path"
    resource_key_prefix = "workspace"
    resource_target_key = "path"

    def render_observation(self, result: Any) -> str | None:
        """G-70: a read of a directory reads as its hint and its entries."""
        if not isinstance(result, dict) or not result.get("is_directory"):
            return None
        lines = [str(result.get("hint") or "")]
        for entry in result.get("entries") or ():
            if not isinstance(entry, dict):
                continue
            name = str(entry.get("path") or entry.get("name") or "")
            if entry.get("is_dir"):
                lines.append(f"  {name}/")
            elif isinstance(entry.get("size_bytes"), int):
                lines.append(f"  {name}  ({entry['size_bytes']:,} bytes)")
            else:
                lines.append(f"  {name}")
        shown = len(result.get("entries") or ())
        total = result.get("entry_count")
        if isinstance(total, int) and total > shown:
            lines.append(f"  … {total - shown} more (list_dir shows them all)")
        return "\n".join(lines)

    def execute(self, workspace: WorkspaceToolContext, arguments: dict) -> dict:
        # Deferred: `openai4s.host` is a ~40 ms package import and
        # `openai4s.tools` sits on the CLI's startup path, while by the time a
        # tool executes the dispatcher has already imported it. `host.files`
        # reaches into `tools.registry` the same way, from the other side.
        from openai4s.host.files import BoundedTextReader

        offset = max(0, int(arguments.get("offset") or 0))
        limit = max(1, int(arguments.get("limit") or 2000))
        window_end = offset + limit
        try:
            opened = workspace.open_verified_read(arguments.get("path", ""))
        except ValueError:
            listing = _directory_answer(workspace, arguments.get("path", ""))
            if listing is None:
                raise
            return listing
        # Streamed under a byte budget instead of `read_bytes()` -> `decode()`
        # -> `splitlines()` -> slice. Measured before this: returning two lines
        # of a 256 MB output peaked at 768 MB in the daemon -- the bytes, the
        # decoded string and the line list -- for a ten-character reply.
        reader = BoundedTextReader(opened.handle)
        window: list[str] = []
        retained_chars = 0
        content_truncated = False
        with opened:
            try:
                for index, line in enumerate(reader.lines()):
                    # Lines past the window are still counted, never kept: that is
                    # what keeps `total_lines` meaningful inside the budget.
                    if index < offset or index >= window_end or content_truncated:
                        continue
                    room = _MAX_CONTENT_CHARS - retained_chars
                    if len(line) <= room:
                        window.append(line)
                        retained_chars += len(line)
                        continue
                    # One line larger than the whole budget must still be cut, or
                    # the bound is defeated by a single no-newline blob.
                    if room > 0:
                        window.append(line[:room])
                        retained_chars += room
                    content_truncated = True
            except UnicodeDecodeError:
                return {
                    "path": opened.relative,
                    "binary": True,
                    "size_bytes": opened.size_bytes,
                    "content": "",
                }
            except OSError as error:
                return {"error": f"read_file: {error}"}
        result = {
            "path": opened.relative,
            "total_lines": reader.lines_read,
            "offset": offset,
            "content": "\n".join(window),
            "truncated": (
                content_truncated
                or reader.budget_exhausted
                or window_end < reader.lines_read
            ),
        }
        if content_truncated or reader.budget_exhausted:
            # Only when a budget actually bit, so an ordinary read keeps the
            # shape callers already parse. The counters are `jobs.py`'s:
            # `truncated` alone says something was dropped but not how much,
            # and here it also cannot say that `total_lines` stopped being a
            # total -- `scanned_bytes` under `size_bytes` is what says that.
            result["budget_truncated"] = True
            result["seen_chars"] = reader.chars_read
            result["retained_chars"] = retained_chars
            result["dropped_chars"] = max(0, reader.chars_read - retained_chars)
            result["scanned_bytes"] = reader.bytes_read
            result["size_bytes"] = opened.size_bytes
            if reader.long_line_split:
                result["long_line_split"] = True
        return result


#: G-70: how many entries the answer to a read of a directory lists.
DIRECTORY_PREVIEW_ENTRIES = 20


def _directory_answer(workspace: WorkspaceToolContext, path: Any) -> dict | None:
    """A short listing for a read that named a directory, else ``None``.

    G-70: a delegated child read "." twice, got a bare ValueError each time,
    and the no-progress circuit stopped it on the repeated error after three
    turns. A directory is answered with what is in it and how to go on. The
    listing goes through ``list_dir`` itself, so the same no-follow, secret
    and workspace rules decide what it shows; anything that is not a
    directory (a secret, an escape, a link) keeps its original refusal.
    """
    from openai4s.tools.registry import get_tool

    try:
        workspace.open_verified_directory(path or ".").close()
    except (OSError, ValueError):
        return None
    lister = get_tool("list_dir")
    if lister is None:
        return None
    listed = lister.execute(workspace, {"path": path or "."})
    if not isinstance(listed, dict) or "entries" not in listed:
        return None
    entries = list(listed.get("entries") or [])
    total = int(listed.get("total_count") or len(entries))
    relative = str(path or ".")
    return {
        "path": relative,
        "is_directory": True,
        "entries": entries[:DIRECTORY_PREVIEW_ENTRIES],
        "entry_count": total,
        "truncated": total > DIRECTORY_PREVIEW_ENTRIES or bool(listed.get("truncated")),
        "hint": (
            f"{relative!r} is a directory, not a file. Read one of the files "
            "below by its path, call list_dir for the full listing, or load a "
            "data file in a ```python cell."
        ),
    }


#: Where the platform parks output too large for the model's context: the
#: externalised observations of ``agent.compaction`` and the long cell output
#: of ``agent.runtime``. Their file names are content hashes.
_SPILL_DIRS = (".openai4s/context/", ".openai4s/observations/")
SPILL_READ_TITLE = "Reading an earlier step's full output"


def read_step_title(path: Any) -> str:
    """The step card's title for one read.

    A spill file is named by a 64-character hash, the same on every page the
    model reads back, so the card names what it is instead (TURN-3).
    """

    text = str(path or "")
    normalised = text.replace("\\", "/").removeprefix("./")
    if normalised.startswith(_SPILL_DIRS):
        return SPILL_READ_TITLE
    return f"Reading {text}"


def read_step_summary(result: Mapping[str, Any]) -> str:
    """The step card's one-line summary: the lines this read returned.

    It was the file's total line count, identical on every page of a paged
    read, so five different reads looked like one read repeated (TURN-3).
    """

    if result.get("is_directory"):
        # "N entries", list_dir's own wording, which the client already
        # translates (`step-title.ts` UNIT_ZH).
        count = int(result.get("entry_count") or 0)
        return f"{count} entr" + ("y" if count == 1 else "ies")
    total = int(result.get("total_lines") or 0)
    whole = f"{total} line" + ("" if total == 1 else "s")
    offset = result.get("offset")
    if type(offset) is not int or total <= 0:
        return whole
    content = str(result.get("content") or "")
    shown = content.count("\n") + 1 if content else 0
    if shown == 0:
        return whole if offset == 0 else f"past the end ({whole})"
    if offset == 0 and shown >= total:
        return whole
    return f"lines {offset + 1}–{offset + shown} of {total}"


__all__ = [
    "SPILL_READ_TITLE",
    "ReadTextFileTool",
    "read_step_summary",
    "read_step_title",
]
