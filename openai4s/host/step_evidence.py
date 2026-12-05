"""What a recorded step says first, so a bounded copy of it still says it.

The Reviewer reads each step of a turn through ``review._bounded_packet``,
which keeps the first 1,600 characters of the step's stored output as JSON.
A real-model Reviewer raised false alarms because the fact that decided a
step (a cut, a count, which item failed) sat after a long list, or was never
stored at all (R1-RUN-5, R2-6). The projections here put that fact first, in
the stored output itself, rather than raising the Reviewer's budgets: the
step card, the reopened Timeline and the Reviewer then read the same thing.

Stdlib only; ``host_dispatch._step_end_view`` calls these per step kind.
"""

from __future__ import annotations

from typing import Any, Mapping

#: How many items a note names before it says "and N more".
NAMED = 8


def _count(n: int, unit: str) -> dict[str, Any]:
    """One structured summary part (``host_dispatch._count_part``'s shape)."""
    return {"key": "count", "unit": unit, "n": int(n)}


def _named(items: list[str]) -> str:
    shown = ", ".join(items[:NAMED])
    return shown + (f" and {len(items) - NAMED} more" if len(items) > NAMED else "")


def fetch_many_view(result: Mapping[str, Any]) -> tuple[dict, str, list[dict]]:
    """R1-REV-9: a ``web_fetch_many`` batch: how far each document got.

    The batch returns rows, not a page, so the generic fetch projection
    stored ``{"content": "", "url": null}`` and "0 chars" for twenty papers.
    """
    rows = [row for row in result.get("results") or [] if isinstance(row, Mapping)]
    levels = {
        level: sum(1 for row in rows if row.get("text_level") == level)
        for level in ("full_text", "abstract", "page", "none")
    }
    cut = sum(1 for row in rows if row.get("truncated"))
    note = (
        f"{len(rows)} documents: {levels['full_text']} full text, "
        f"{levels['abstract']} abstract only, {levels['page']} web pages, "
        f"{levels['none']} with no text" + (f"; {cut} cut" if cut else "")
    )
    nothing = [
        str(row.get("doi") or row.get("url") or "?")
        for row in rows
        if row.get("text_level") == "none"
    ]
    if nothing:
        note += "; no text: " + _named(nothing)
    documents = []
    for row in rows[:40]:
        item: dict[str, Any] = {
            "document": row.get("doi") or row.get("url"),
            "text_level": row.get("text_level"),
        }
        for key in ("chars", "truncated", "total_chars", "returned_chars"):
            if row.get(key) not in (None, False, ""):
                item[key] = row[key]
        reason = row.get("error") or "; ".join(str(t) for t in row.get("tried") or [])
        if reason:
            item["why"] = str(reason)[:200]
        item["title"] = str(row.get("title") or "")[:120]
        documents.append(item)
    summary = f"{len(rows)} result" + ("" if len(rows) == 1 else "s")
    return (
        {"note": note, "documents": documents},
        summary,
        [_count(len(rows), "result")],
    )


def dataset_import_view(result: Mapping[str, Any]) -> tuple[dict, str, list[dict]]:
    """R1-REV-9: a ``science_import_dataset`` file: which, how large, checked how.

    It returns no text either, and was stored as "0 chars".
    """
    source = result.get("source") if isinstance(result.get("source"), Mapping) else {}
    dataset = (
        source.get("dataset") if isinstance(source.get("dataset"), Mapping) else {}
    )
    size = int(result.get("bytes") or 0)
    return (
        {
            "path": result.get("path"),
            "bytes": result.get("bytes"),
            "file_verification": dataset.get("file_verification"),
            "sha256": result.get("sha256"),
            "url": result.get("url"),
        },
        f"{size:,} bytes",
        [_count(size, "byte")],
    )


def read_note(result: Mapping[str, Any]) -> str | None:
    """R1-REV-11: what a ``read_file`` answer is that its lines do not say.

    A binary file came back as empty content and "0 lines", the way an empty
    file does; a read stopped by its size budget kept a ``total_lines`` that
    counts only what was scanned, and the counters saying so were dropped.
    """
    if result.get("binary"):
        size = int(result.get("size_bytes") or 0)
        return f"binary file, {size:,} bytes; no text shown"
    if result.get("budget_truncated"):
        scanned = int(result.get("scanned_bytes") or 0)
        size = int(result.get("size_bytes") or 0)
        return (
            f"read stopped at its size budget: scanned {scanned:,} of {size:,} "
            "bytes, so total_lines counts only the part scanned"
        )
    return None


def files_note(result: Mapping[str, Any]) -> str | None:
    """R1-REV-12: which bound stopped a ``grep`` / ``glob`` / ``list_dir``.

    The tools return the accounting (``content_search``'s files searched and
    seen, ``WorkspaceFileService.counters``' total and dropped) precisely so
    that a partial answer is not read as "not in this tree"; the step kept
    only the matches and the returned count.
    """
    if not result.get("truncated"):
        return None
    count = int(result.get("count") or 0)
    if "files_searched" in result:
        note = (
            f"truncated: {count:,} matches from {int(result['files_searched']):,} "
            f"of {int(result.get('files_seen') or 0):,} files searched"
        )
        if result.get("files_truncated"):
            note += f"; {int(result['files_truncated']):,} files too large to finish"
    else:
        note = f"truncated: {count:,} of {int(result.get('total_count') or 0):,} shown"
    if result.get("scan_truncated"):
        note += "; the walk itself stopped early, so the total is a floor"
    return note


def delegate_note(
    children: list[Any], statuses: list[str], words: list[str]
) -> str | None:
    """R1-REV-13: which delegated children did not complete, and why.

    ``children`` are the (path-scrubbed) child results in call order,
    ``statuses`` / ``words`` the dispatcher's done/warning/error and summary
    word for each. The summary said "12 children: 11 completed, 1 failed";
    which one failed, and its error, sat inside a child view the bounded
    copy had already cut.
    """
    named: list[str] = []
    for child, status, word in zip(children, statuses, words):
        if status == "done":
            continue
        item = child if isinstance(child, Mapping) else {}
        title, name = item.get("title"), item.get("name")
        who = str(title or name or item.get("child_id") or "a child")[:80]
        if name and title and name != title:
            who += f" [{name}]"
        why = item.get("error") or item.get("reason") or item.get("stop_reason")
        named.append(f"{who}: {word}" + (f" ({str(why)[:200]})" if why else ""))
    if not named:
        return None
    rest = len(named) - NAMED
    return (
        "not completed: "
        + "; ".join(named[:NAMED])
        + (f"; and {rest} more" if rest > 0 else "")
    )


def shell_note(safe: Mapping[str, Any], stderr_tail: str) -> str:
    """R1-REV-15: how a ``host.bash`` command ended, why, and what it left.

    ``safe`` is ``BashAuthorizationService._safe_result``'s record; its
    2,000-character stdout preview sits ahead of stderr, so the Reviewer's
    copy kept the exit code and lost the error that explained it, how much
    of the output was cut, and which files the command wrote.
    ``stderr_tail`` is the redacted end of stderr, used only on failure.
    """
    status = str(safe.get("status") or "")
    failed = status != "completed" or safe.get("exit_code") != 0
    ended = {"timed_out": "timed out", "launch_failed": "failed to launch"}
    bits = [ended.get(status) or f"exit {safe.get('exit_code')}"]
    if failed and stderr_tail.strip():
        bits.append("stderr ends: " + " ".join(stderr_tail.split()))
    for stream in ("stdout", "stderr"):
        counters = safe.get(stream)
        if isinstance(counters, Mapping) and counters.get("truncated"):
            seen = int(counters.get("seen_chars") or 0)
            kept = int(counters.get("retained_chars") or 0)
            bits.append(f"{stream} cut: {kept:,} of {seen:,} chars kept")
    diff = safe.get("workspace_diff")
    diff = diff if isinstance(diff, Mapping) else {}
    for key in ("created", "modified", "deleted"):
        paths = [str(path) for path in diff.get(key) or ()]
        if paths:
            bits.append(f"{key}: " + _named(paths))
    if diff.get("truncated"):
        bits.append("the file change list was cut")
    return "; ".join(bits)


__all__ = [
    "NAMED",
    "dataset_import_view",
    "delegate_note",
    "fetch_many_view",
    "files_note",
    "read_note",
    "shell_note",
]
