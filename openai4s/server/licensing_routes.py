"""G-97: Settings -> Licensing.

``GET /licensing`` -> ``{use_intent, restricted_skills:[{name, digest, note,
license, confirmed}], third_party:[{name, kind, license, version, source?,
used_for}]}``. ``PUT /licensing`` takes ``{"use_intent":
"non_commercial"|"commercial"|""}`` or ``{"confirm": {"name": <skill>,
"digest": <row's digest>, "confirmed": bool}}`` (an instance setting: ``403
admin_only`` for a team member) and answers like the GET.

``restricted_skills`` has one row for a document: a confirmation is recorded
for a name and the digest of its SKILL.md. It covers the bundled Skills, the
members of a collection, the personal ones, and those of each project the
reader may read (R6-LEAD-8).
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from openai4s import licensing
from openai4s.server import contract, team_policy
from openai4s.server.errors import GatewayError
from openai4s.skills_loader.loader import _read_collection
from openai4s.skills_loader.versions import project_skills_root

_GET = contract.RouteSpec("licensing.get", "GET", r"/licensing", mutates=False)
_PUT = contract.RouteSpec("licensing.put", "PUT", r"/licensing", mutates=True)
ROUTES = contract.validate_routes((_GET, _PUT))


def _is_file(path: Path) -> bool:
    """``path.is_file()``, and False where that cannot be told.

    R6-LEAD-5: for an entry of a directory this process may not enter,
    ``is_file`` raises up to Python 3.13 and answers False from 3.14. Raised
    out of here, one such Skill directory made ``GET /licensing`` a 500.
    """
    try:
        return path.is_file()
    except OSError:
        return False


def _skill_roots(cfg: Any, project_ids: Iterable[str] = ()) -> list[Path]:
    """Every directory the loader reads a Skill from, in the loader's order.

    R6-LEAD-2: the bundled directory, each collection in it (a directory
    holding ``COLLECTION.json``, with its members one level lower), and the
    user's. The members were left out, so a restricted one was refused by
    the gate and had no row here to confirm.

    R6-LEAD-8: and the directory of each project in ``project_ids``, for the
    same reason. A Skill installed for a project is gated in that project's
    sessions, and the refusal sends the user to this page.

    A collection is what the loader takes for one (R6-LEAD-5): its marker
    read by the loader's own reader, which answers for a directory that
    cannot be entered and for a marker that is not JSON.
    """
    bases: list[Path] = []
    bundled = getattr(cfg, "skills_dir", None)
    if bundled and Path(bundled).is_dir():
        bases.append(Path(bundled))
        bases.extend(
            child
            for child in sorted(Path(bundled).iterdir())
            if child.is_dir() and _read_collection(child) is not None
        )
    for project_id in project_ids:
        project = project_skills_root(cfg, project_id)
        if project.is_dir():
            bases.append(project)
    user = Path(cfg.data_dir) / "user-skills"
    if user.is_dir():
        bases.append(user)
    roots: list[Path] = []
    for base in bases:
        # R6-LEAD-6: not a hidden directory, as in discovery. The copies a
        # save stages beside a Skill each gave that Skill another row.
        roots.extend(
            p
            for p in base.iterdir()
            if not p.name.startswith(".") and _is_file(p / "SKILL.md")
        )
    return roots


def payload(
    store: Any, cfg: Any, *, visible_to_user_id: str | None = None
) -> dict[str, Any]:
    """The page, for a reader who may read the projects ``GET /projects`` lists.

    ``visible_to_user_id`` is the team member the answer is for; None is an
    administrator, or a daemon outside team mode, and reads every project.
    The projects are the Store's, not the directories under
    ``project-skills``: a deleted project's Skills load in no session, and a
    row for one would confirm nothing.
    """
    confirmed = licensing.confirmed_documents(store)
    projects = [
        str(row["project_id"])
        for row in store.list_projects(visible_to_user_id=visible_to_user_id)
    ]
    return {
        "use_intent": licensing.use_intent(store),
        "restricted_skills": [
            {**row, "confirmed": (row["name"], row["digest"]) in confirmed}
            for row in licensing.restricted_skills(_skill_roots(cfg, projects))
        ],
        "third_party": licensing.third_party(getattr(cfg, "skills_dir", None)),
    }


def handle(self: Any, method: str, sub: str, *, store: Any, cfg: Any) -> bool:
    path = sub.split("?")[0]
    if _PUT.match(method, path):
        if not team_policy.may_change_instance_config(self):
            self._json({"error": "admin only", "code": "admin_only"}, 403)
            return True
        body = self._body() or {}
        try:
            if "use_intent" in body:
                licensing.set_use_intent(store, body.get("use_intent"))
            if "confirm" in body:
                confirm = body.get("confirm") or {}
                if not isinstance(confirm, dict):
                    raise ValueError("confirm must be an object")
                licensing.set_confirmed(
                    store,
                    confirm.get("name"),
                    confirm.get("digest"),
                    confirm.get("confirmed"),
                )
        except ValueError as error:
            raise GatewayError(400, str(error), "bad_request") from error
    elif not _GET.match(method, path):
        return False
    # A team member is shown their own projects' rows, as in `GET /projects`.
    visibility = getattr(self, "_team_visibility_filter", None)
    visible_to = visibility() if callable(visibility) else None
    self._json(payload(store, cfg, visible_to_user_id=visible_to))
    return True


__all__ = ["ROUTES", "handle", "payload"]
