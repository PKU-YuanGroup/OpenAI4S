"""Project-scoped Artifact index: keyset pages, opaque filter-bound cursors.

The Files dock needs to search and page hundreds of artifacts without
loading the whole project array the legacy ``GET /projects/{pid}/artifacts``
route still returns. This module owns the new page: query parsing, the
cursor that is invalid the moment the filter set changes, and the
``{artifacts, next_cursor, has_more, total}`` envelope (``total``, R1-UIB-12:
every row the filter matches, across all pages; R1-UIB-22: on the first page
only, the one without a cursor).

The sort key is ``(created_at, artifact_id)`` descending. ``created_at`` is
a millisecond clock; two captures in the same millisecond are ordinary,
so the id tiebreaker is what makes a walk cover a tie instead of dropping
the rest of it. The cursor carries a fingerprint of
``project_id + q + content_type + origin + team scope``: a client that
changes any of those and reuses the previous cursor is refused with
``400 invalid_cursor`` rather than silently restarting at page one of a
different listing.

Filename search is an escaped substring ``LIKE`` issued by the repository,
never a glob and never a scan of path or content type. ``origin`` is
derived from the existing ``is_user_upload`` flag.
"""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping
from urllib.parse import unquote

from openai4s.artifact_paths import artifact_role
from openai4s.server.artifact_notes import with_descriptions
from openai4s.server.errors import GatewayError
from openai4s.storage.artifacts import (
    ARTIFACT_KIND_NAMES,
    file_kind,
    has_page_preview,
    row_kind,
)

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
ALLOWED_ORIGINS = frozenset({"uploaded", "generated"})


def _iso(ms: int | float | None) -> str | None:
    if ms is None:
        return None
    try:
        return (
            datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.%f"
            )[:-3]
            + "Z"
        )
    except (ValueError, OSError, TypeError):
        return None


def artifact_row_json(row: dict, marks: Mapping[str, str] | None = None) -> dict:
    """The same Artifact DTO the legacy array route already publishes.

    ``marks`` is `Store.artifact_role_marks` for the page: a role the server
    recorded for an artifact wins over its filename (a plan's JSON is process).
    """
    return {
        "id": row["artifact_id"],
        "artifact_id": row["artifact_id"],
        "filename": row.get("filename"),
        "content_type": row.get("content_type"),
        "size_bytes": row.get("size_bytes"),
        "version_id": row.get("latest_version_id"),
        "checksum": row.get("checksum"),
        "project_id": row.get("project_id"),
        "root_frame_id": row.get("root_frame_id"),
        "priority": row.get("priority", 0),
        "created_at": _iso(row.get("created_at")),
        "is_user_upload": bool(row.get("is_user_upload", 0)),
        "role": artifact_role(
            row.get("filename"), (marks or {}).get(str(row["artifact_id"]))
        ),
    }


def offered_artifacts(rows: list[dict]) -> list[dict]:
    """Rows a listing offers: the platform's own spill files are not Artifacts
    to anyone browsing (ART-4). They stay stored and readable by id."""
    return [row for row in rows if artifact_role(row.get("filename")) != "internal"]


def session_file_rows(
    rows: list[dict],
    versions: Mapping[str, list[Mapping[str, Any]]],
    workspace: Path | str | None,
    *,
    cited: Iterable[str] = (),
) -> list[dict]:
    """A session's file list as it is on disk (H-23).

    H-26: ``cited`` names the Artifacts an answer cited or the user asked for
    (the ``deliverable`` marks of `Store.artifact_role_marks`); their rows
    carry ``cited: true`` so the session's file area can put them first.

    The agent deleted two intermediate figures and the list still showed
    them, ahead of the final figure. Each row gains ``exists``: False when the
    file its current version was captured from lay inside the session's
    working directory and is gone. Only a local working directory is judged;
    a file elsewhere (an upload, another machine's path) is never called
    deleted. Deleted rows keep their order among themselves and move after
    the rest. ``versions`` is `Store.list_root_artifact_versions`.

    H-38: each row also carries ``version_count`` (how many drafts the file
    has) and ``version_number`` (which of them the current version is, 1 for
    the first), so a step that saved one draft can say "draft 2 of 3" or
    "final" by comparing its own version with this row's.

    R1-UIB-11: each row also carries ``version_created_at``, when its current
    version was saved. The row's ``created_at`` is when the Artifact was first
    made, so "Newest first" put a file rewritten a minute ago below one
    created after its first draft.
    """

    root: Path | None = None
    if workspace is not None:
        try:
            candidate = Path(workspace).resolve()
            root = candidate if candidate.is_dir() else None
        except OSError:
            root = None
    named = {str(artifact_id) for artifact_id in cited}
    out: list[dict] = []
    for row in rows:
        exists = True
        head = str(row.get("version_id") or "")
        # Newest first, so the first version is the last entry.
        history = list(versions.get(str(row.get("artifact_id") or ""), ()))
        index = next(
            (
                i
                for i, v in enumerate(history)
                if str(v.get("version_id") or "") == head
            ),
            None,
        )
        path = history[index].get("path") if index is not None else None
        if root is not None and path:
            try:
                live = Path(str(path)).resolve()
                exists = not live.is_relative_to(root) or live.is_file()
            except (OSError, RuntimeError):
                # R1-ART-5: Python before 3.13 raises RuntimeError for a link
                # loop the agent left at the file's path.
                exists = True
        listed = {
            **row,
            "exists": exists,
            "version_count": len(history) or None,
            "version_number": len(history) - index if index is not None else None,
            "version_created_at": (
                _iso(history[index].get("created_at")) if index is not None else None
            ),
        }
        # H-28: where the content decides the category (an empty file, a PDF
        # figure or document), the row says so; otherwise the name decides.
        name = str(row.get("filename") or "")
        size = row.get("size_bytes")
        if size == 0 or name.lower().endswith(".pdf"):
            head_version = history[index] if index is not None else {}
            listed["kind"] = file_kind(
                name,
                row.get("content_type"),
                path=head_version.get("snapshot_path") or head_version.get("path"),
                size_bytes=size if isinstance(size, int) else None,
                # R1-ART-7: reuse the verdict for these bytes, not re-read them.
                checksum=head_version.get("checksum"),
            )
            # H-90: the card shows the PDF's first page when one was kept.
            if name.lower().endswith(".pdf") and has_page_preview(head_version):
                listed["page_preview"] = True
        if str(row.get("artifact_id") or "") in named:
            listed["cited"] = True
        out.append(listed)
    return [row for row in out if row["exists"]] + [
        row for row in out if not row["exists"]
    ]


def filter_fingerprint(
    *,
    project_id: str,
    q: str,
    content_type: str,
    origin: str,
    team_scope: str,
    kind: str = "",
    hidden: bool = False,
) -> str:
    """Stable digest of the filter identity a cursor is bound to.

    ``kind`` and ``hidden`` (ART-12) join the identity only when set, so a
    cursor minted for an older filter keeps its digest.
    """
    identity: dict[str, Any] = {
        "content_type": content_type,
        "origin": origin,
        "project_id": project_id,
        "q": q,
        "team_scope": team_scope,
    }
    if kind:
        identity["kind"] = kind
    if hidden:
        identity["hidden"] = True
    canonical = json.dumps(identity, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def encode_cursor(*, created_at: int, artifact_id: str, fingerprint: str) -> str:
    """Opaque keyset cursor. Opaque on purpose: a client that parses it
    becomes coupled to the sort key."""
    raw = json.dumps(
        {"fp": fingerprint, "id": artifact_id, "t": int(created_at)},
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(value: str | None, *, fingerprint: str) -> tuple[int, str] | None:
    """Return the keyset tuple, or raise ``invalid_cursor``.

    A fingerprint mismatch is the same failure as a malformed payload: the
    caller changed ``q`` / ``content_type`` / ``origin`` / project / team
    scope, and reusing the old cursor must not walk a different listing.
    """
    if not value:
        return None
    try:
        padded = value + "=" * (-len(value) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("cursor is not an object")
        stored_fp = payload.get("fp")
        artifact_id = payload.get("id")
        created_at = payload.get("t")
        if stored_fp != fingerprint:
            raise ValueError("cursor filter mismatch")
        if not isinstance(artifact_id, str) or not artifact_id:
            raise ValueError("missing artifact id")
        return (int(created_at), artifact_id)
    except GatewayError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise GatewayError(400, f"invalid cursor: {exc}", "invalid_cursor") from exc


def _first(q: dict, name: str) -> str:
    raw = (q.get(name) or [""])[0]
    return "" if raw is None else str(raw)


def parse_limit(raw: str) -> int:
    if raw == "":
        return DEFAULT_LIMIT
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise GatewayError(400, "limit must be an integer", "invalid_limit") from exc
    if value < 1:
        raise GatewayError(400, "limit must be at least 1", "invalid_limit")
    return min(value, MAX_LIMIT)


def parse_origin(raw: str) -> str:
    origin = raw.strip()
    if not origin:
        return ""
    if origin not in ALLOWED_ORIGINS:
        raise GatewayError(
            400,
            "origin must be uploaded or generated",
            "invalid_origin",
        )
    return origin


def parse_kind(raw: str) -> str:
    """A human file category (ART-12): table, image, report, code or other."""
    kind = raw.strip()
    if kind and kind not in ARTIFACT_KIND_NAMES:
        raise GatewayError(
            400,
            "kind must be one of " + ", ".join(ARTIFACT_KIND_NAMES),
            "invalid_kind",
        )
    return kind


def browse_index(
    store: Any,
    *,
    project_id: str,
    q: dict,
    visible_to_user_id: str | None,
) -> dict:
    """Assemble one keyset page for ``GET .../artifact-index``."""
    filename_query = _first(q, "q").strip()
    content_type = _first(q, "content_type").strip()
    origin = parse_origin(_first(q, "origin"))
    kind = parse_kind(_first(q, "kind"))
    hidden = _first(q, "hidden").strip().lower() in {"1", "true"}
    limit = parse_limit(_first(q, "limit"))
    team_scope = "" if visible_to_user_id is None else str(visible_to_user_id)
    fingerprint = filter_fingerprint(
        project_id=project_id,
        q=filename_query,
        content_type=content_type,
        origin=origin,
        team_scope=team_scope,
        kind=kind,
        hidden=hidden,
    )
    before = decode_cursor(_first(q, "cursor"), fingerprint=fingerprint)
    rows = store.browse_artifacts(
        project_id=project_id,
        filename_query=filename_query or None,
        content_type=content_type or None,
        origin=origin or None,
        before=before,
        limit=limit + 1,
        visible_to_user_id=visible_to_user_id,
        kind=kind or None,
        include_hidden=hidden,
    )
    has_more = len(rows) > limit
    page = rows[:limit]
    next_cursor = None
    if has_more and page:
        tail = page[-1]
        next_cursor = encode_cursor(
            created_at=int(tail["created_at"] or 0),
            artifact_id=str(tail["artifact_id"]),
            fingerprint=fingerprint,
        )
    offered = offered_artifacts(page)
    marks = store.artifact_role_marks(row["artifact_id"] for row in offered)
    listed = []
    for row in offered:
        item = artifact_row_json(row, marks)
        # H-28: as in the session listing, a PDF or an empty file says the
        # category its content decided, which is the one `kind=` filters by.
        name = str(row.get("filename") or "").lower()
        if row.get("size_bytes") == 0 or name.endswith(".pdf"):
            item["kind"] = row_kind(row)
        # H-90: the card shows the PDF's first page when one was kept.
        if name.endswith(".pdf") and has_page_preview(row):
            item["page_preview"] = True
        listed.append(item)
    # R1-UIB-12: how many rows match this filter in all, counted as the pages
    # list them (the platform's own spill files left out), so the Files panel
    # can say "1,036" while it shows the first 50. R1-UIB-22: the count is an
    # unpaged read, so only the first page (no cursor) makes it; a later page
    # leaves `total` out and the client keeps the first page's number.
    envelope = {
        # Dropped after the cursor is cut from the full page, so `has_more`
        # and the next page stay sound; this page is merely shorter.
        # G-105: a delivered file's one-line description, when one is kept.
        "artifacts": with_descriptions(store, listed),
        "next_cursor": next_cursor,
        "has_more": has_more,
    }
    if before is None:
        envelope["total"] = sum(
            1
            for name in store.browse_artifact_filenames(
                project_id=project_id,
                filename_query=filename_query or None,
                content_type=content_type or None,
                origin=origin or None,
                visible_to_user_id=visible_to_user_id,
                kind=kind or None,
                include_hidden=hidden,
            )
            if artifact_role(name) != "internal"
        )
    return envelope


def project_id_from_path(raw: str) -> str:
    return unquote(raw)
