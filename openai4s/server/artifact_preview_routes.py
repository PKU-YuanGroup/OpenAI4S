"""HTTP routes for bounded server-side previews (ART-11 tables, H-104 Word).

Deliberately outside the Stage 9 workbench group: that group answers 403 while
its flag is off, and these routes are what the default (flag-off) viewer uses
for a table too large to read in the browser, an ``.xlsx`` workbook, a gzip
file, or a Word ``.docx`` document. Team scope is enforced before dispatch by
the gateway's path-based artifact guard, and the version is resolved inside the
Artifact it names.

The Word document route answers HTML, not JSON: the viewer frames it in an
empty-sandbox iframe, and it carries the inert Artifact policy (no script, no
fetch, nothing loaded from anywhere but the document itself).
"""

from __future__ import annotations

from typing import Any

from openai4s.server.artifact_workbench import WorkbenchError
from openai4s.server.security_headers import artifact_security_headers

from . import contract

_PREVIEW_TABLE = contract.RouteSpec(
    "artifact.preview_table",
    "GET",
    r"/artifacts/([^/]+)/preview-table",
    mutates=False,
)
_WORD_PREVIEW = contract.RouteSpec(
    "artifact.word_preview",
    "GET",
    r"/artifacts/([^/]+)/word-preview",
    mutates=False,
)
_WORD_DOCUMENT = contract.RouteSpec(
    "artifact.word_preview_document",
    "GET",
    r"/artifacts/([^/]+)/word-preview/document",
    mutates=False,
)

ROUTES = contract.validate_routes((_PREVIEW_TABLE, _WORD_PREVIEW, _WORD_DOCUMENT))


def _one(q: dict, name: str) -> str | None:
    values = q.get(name) or [None]
    value = values[0]
    return str(value) if value else None


def _service(self: Any, runner: Any) -> Any:
    service = getattr(runner, "workbench_artifacts", None)
    if service is None:
        self._json(
            {"error": "artifact preview is unavailable", "code": "preview_unavailable"},
            503,
        )
    return service


def handle(self: Any, method: str, sub: str, q: dict, runner: Any) -> bool:
    """Answer a preview route, or report that this group does not own it."""

    matched = _PREVIEW_TABLE.match(method, sub)
    if matched:
        service = _service(self, runner)
        if service is None:
            return True
        try:
            self._json(
                service.preview_table(
                    matched.group(1),
                    version_id=_one(q, "version_id"),
                    sheet=_one(q, "sheet"),
                )
            )
        except WorkbenchError as error:
            self._json({"error": error.message, "code": error.code}, error.status)
        return True
    summary = _WORD_PREVIEW.match(method, sub)
    document = None if summary else _WORD_DOCUMENT.match(method, sub)
    if not (summary or document):
        return False
    service = _service(self, runner)
    if service is None:
        return True
    artifact_id = (summary or document).group(1)  # type: ignore[union-attr]
    try:
        result = service.word_preview(
            artifact_id,
            version_id=_one(q, "version_id"),
            include_html=document is not None,
        )
    except WorkbenchError as error:
        self._json({"error": error.message, "code": error.code}, error.status)
        return True
    if summary:
        self._json(result)
        return True
    self._send(
        200,
        str(result.get("html") or "").encode("utf-8"),
        "text/html; charset=utf-8",
        {"Cache-Control": "no-store"},
        security=artifact_security_headers(),
    )
    return True
