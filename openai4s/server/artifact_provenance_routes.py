"""HTTP adapter for the Provenance tabs this module's services feed.

``GET /artifacts/{id}/review?version=<vid>`` (G-109): the review findings that
concern one Artifact version (``artifact_review_link.version_review``). The
version defaults to the latest; a version of another artifact is a 404.

The ``/artifacts/{id}/...`` prefix is already guarded per artifact in team
mode (``_TEAM_SCOPE_ARTIFACT``): a member reaches only artifacts of sessions
they may see, and a mutating verb needs control of that session.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import unquote

from . import artifact_review_link, contract
from .errors import GatewayError

_REVIEW = contract.RouteSpec(
    "artifacts.review", "GET", r"/artifacts/([^/]+)/review", mutates=False
)

ROUTES = contract.validate_routes((_REVIEW,))


def _version(q: dict) -> str | None:
    raw = (q.get("version") or [None])[0]
    return str(raw) if raw else None


def handle(self: Any, method: str, sub: str, q: dict, runner: Any, store: Any) -> bool:
    if not sub.startswith("/artifacts/"):
        return False
    m = _REVIEW.match(method, sub)
    if m:
        try:
            view = artifact_review_link.version_review(
                store, unquote(m.group(1)), _version(q)
            )
        except KeyError as exc:
            raise GatewayError(
                404, "artifact version not found", "artifact_version_not_found"
            ) from exc
        self._json(view)
        return True
    return False


__all__ = ["ROUTES", "handle"]
