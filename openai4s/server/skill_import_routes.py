"""Import Skills from GitHub (G-121): the two Settings -> Skills routes.

* ``POST /skills/import/github/scan`` with ``{"spec": "owner/repo[@ref][/path]"}``
  fetches the repository archive (guarded download, extraction rules applied
  in memory) and answers ``{"scan_id", "repo", "ref", "commit", "path",
  "skills": [{dir, name, description, files, has_kernel}]}``. A bad spec is
  ``400 bad_spec``; an unsafe archive ``400 archive_link`` /
  ``archive_unsafe_path`` / ``archive_too_large`` / ``bad_archive``; a failed
  fetch ``502 fetch_failed``.
* ``POST /skills/import/github/install`` with ``{"scan_id", "skills":
  [dir, ...]}`` installs the picked Skills as personal Skills recording
  ``imported_from: github:owner/repo@<commit>/<dir>`` and answers
  ``{"results": [{dir, ok, name?, version_id?, imported_from?, error?}],
  "commit"}``. An expired scan is ``409 scan_expired``.

Both write instance-wide Skills, so in team mode they are an administrator's
(``/skills/`` is an instance mutation in ``team_policy``).
"""

from __future__ import annotations

from typing import Any

from openai4s.server import contract, skill_github_import
from openai4s.server.errors import GatewayError

_SCAN = contract.RouteSpec(
    "skills.import.github.scan", "POST", r"/skills/import/github/scan", mutates=True
)
_INSTALL = contract.RouteSpec(
    "skills.import.github.install",
    "POST",
    r"/skills/import/github/install",
    mutates=True,
)

ROUTES = contract.validate_routes((_SCAN, _INSTALL))

_STATUS = {
    "fetch_failed": 502,
    "scan_expired": 409,
}


def handle(self: Any, method: str, sub: str, service: Any) -> bool:
    """Answer a GitHub-import route, or report that this group does not own it."""

    path = sub.split("?")[0]
    if not path.startswith("/skills/import/github/"):
        return False
    body = self._body() if method == "POST" else {}
    body = body if isinstance(body, dict) else {}
    try:
        if _SCAN.match(method, path):
            self._json(skill_github_import.scan(body.get("spec")))
            return True
        if _INSTALL.match(method, path):
            self._json(
                skill_github_import.install(
                    service, str(body.get("scan_id") or ""), body.get("skills")
                )
            )
            return True
    except skill_github_import.ImportError_ as error:
        raise GatewayError(
            _STATUS.get(error.code, 400), str(error), error.code
        ) from None
    return False


__all__ = ["ROUTES", "handle"]
