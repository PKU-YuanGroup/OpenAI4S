"""Web Settings service for user-authored skill documents.

This service intentionally stays separate from ``openai4s.host.skills``.  The
Web Settings API writes whole user ``SKILL.md`` documents and uses soft
dictionaries for domain errors, while the in-kernel host service has a richer
file editor, origin transitions, and permission behavior.
"""

from __future__ import annotations

import os
import re
import shutil
import stat
from pathlib import Path
from typing import Any

from openai4s import execution_principal
from openai4s.skills_loader import (
    SkillLoader,
    SkillVersionService,
    display_names,
    frontmatter_edit,
)
from openai4s.skills_loader.capabilities import (
    NETWORK_MODES,
    InvalidSkillCapability,
    compose_readiness,
    unknown_capability,
    validate_network_frontmatter_strict,
)
from openai4s.skills_loader.loader import (
    _requirements,
    document_text,
    skill_readiness,
)
from openai4s.skills_loader.versions import removal_blocker

#: Every domain failure this service can report, as a stable machine-readable
#: code and the HTTP status the gateway turns it into.
#:
#: The soft-dictionary return shape is kept on purpose -- it is what the three
#: service-level test modules drive, and a service that raises HTTP exceptions
#: is a service that cannot be called from anywhere but a request. What was
#: missing is that the *gateway* then answered 200, so these never reached
#: `errors.public_failure` and carried neither a stable `code` nor the
#: `request_id` that ties a user's report to a log line. Worse, `api()` in the
#: web client only throws on a non-2xx, so the Settings skill editor reported
#: "saved" and closed the modal on a save that had not happened.
#:
#: The code is the contract; the status is a projection of it. Callers branch
#: on the code -- the messages are prose and will be reworded.
SKILL_FAILURE_STATUS: dict[str, int] = {
    "skill_name_required": 400,
    # A name that resolves outside the user skills directory. 400 rather than
    # 403: nothing was denied by policy, the name is unusable.
    "skill_name_unsafe": 400,
    "skill_name_conflict": 409,
    "skill_not_found": 404,
    "skill_read_only": 403,
    "skill_admin_required": 403,
    "skill_no_version_history": 404,
    # The version store is a dependency that is absent, not a bad request.
    "skill_version_storage_unavailable": 503,
    "skill_write_failed": 500,
    # R5-LEAD-1: the Skill is there and its SKILL.md cannot be read (not a
    # regular file, not to be opened, not UTF-8; R6-REV-5: in a directory
    # that cannot be entered). 409, not 500: the file on disk is in a state
    # that refuses the request, and the message says which. A request that
    # answers this wrote nothing over it; deleting the Skill still works
    # where its directory can be removed, and answers `skill_write_failed`
    # where it cannot. R5-REV-6: an import of a whole document does not read
    # the one on disk, and does not answer this.
    "skill_document_unreadable": 409,
    # Closed-set capability on the import path. 400: the document is
    # well-formed enough to parse, but the declared mode is not in
    # NETWORK_MODES. The tolerant reader still degrades this to "unknown"
    # for already-stored third-party Skills.
    "skill_capability_invalid": 400,
}


def _fail(code: str, message: str) -> dict:
    """A domain failure carrying the code a client branches on.

    `code` first, `error` unchanged: the enrichment in `errors.public_failure`
    is additive and defers to a `code` the payload already set, so a route that
    returns one of these keeps its specific code instead of the generic one
    derived from the status.
    """
    return {"error": message, "code": code}


def _why_still_there(root: Path) -> str:
    """Why a Skill directory that was to be removed is still there, or ``""``.

    R6-REV-5: ``rmtree(ignore_errors=True)`` removes what it can and says
    nothing of the rest, so a delete answered ``ok`` with every file of the
    Skill in place. What is left is tried once more, for its reason.
    """
    if not os.path.lexists(root):
        return ""
    try:
        shutil.rmtree(root)
    except OSError as error:
        return error.strerror or str(error)
    return "it is still there" if os.path.lexists(root) else ""


class SkillCustomizationService:
    """Own user-skill CRUD, import, catalog projection, and UI enablement."""

    def __init__(
        self,
        loader: SkillLoader,
        *,
        scope: str = "personal",
        project_id: str | None = None,
        versions: SkillVersionService | None = None,
    ) -> None:
        self.scope = str(scope or "personal").strip().lower()
        self.project_id = str(project_id or "").strip() or None
        if self.scope not in {"personal", "project"}:
            raise ValueError("skill scope must be 'personal' or 'project'")
        if self.scope == "project" and not self.project_id:
            raise ValueError("project skill scope requires project_id")
        self.loader = (
            loader.scoped(project_id=self.project_id)
            if self.scope == "project" and hasattr(loader, "scoped")
            else loader
        )
        cfg = getattr(self.loader, "cfg", None)
        self.versions = versions or (
            SkillVersionService(cfg) if cfg is not None else None
        )
        try:
            self.disabled_names = self.loader.capabilities.disabled_names("skill")
        except Exception:  # noqa: BLE001 - compatibility with simple test doubles
            self.disabled_names: set[str] = set()

    def _all_skills(self):
        try:
            return self.loader.skills(include_disabled=True)
        except TypeError:
            return self.loader.skills()

    def _find_skill(self, name: str):
        for skill in self._all_skills().values():
            if skill.name == name or skill.root.name == name:
                return skill
        return None

    @staticmethod
    def slug(name: str) -> str:
        value = re.sub(
            r"[^a-z0-9_-]+",
            "-",
            (name or "").strip().lower(),
        ).strip("-")
        return value[:64] or "skill"

    @staticmethod
    def parse_document(content: str) -> tuple[dict, str]:
        from openai4s.skills_loader.loader import _parse_frontmatter

        try:
            return _parse_frontmatter(content)
        except Exception:  # noqa: BLE001 - malformed imports keep their raw body
            return {}, content

    def _review_from_document(self, content: str) -> dict:
        """Safe import/rollback summary. Declaration is never authorization."""

        metadata, _body = self.parse_document(content)
        requirements = list(_requirements(metadata.get("requirements")))
        try:
            network = validate_network_frontmatter_strict(content)
        except InvalidSkillCapability:
            network = None
        if network is None:
            network = unknown_capability(source="missing")
        readiness = compose_readiness(requirements, network)
        warnings: list[str] = []
        if network.mode not in NETWORK_MODES or not network.explicit:
            warnings.append("network requirements unknown")
        for item in readiness.get("missing") or []:
            warnings.append(f"missing:{item}")
        for item in readiness.get("unverifiable") or []:
            warnings.append(f"unverifiable:{item}")
        for item in readiness.get("blocked_on") or []:
            warnings.append(f"blocked_on:{item}")
        return {
            "requirements": requirements,
            "capabilities": network.public_dict(),
            "readiness": readiness,
            "warnings": warnings,
        }

    def create_or_update(
        self,
        name: str,
        description: str,
        body: str,
        *,
        existing: bool = False,
        seed: str | None = None,
        strict_capabilities: bool = False,
        with_review: bool = False,
    ) -> dict:
        name = (name or "").strip()
        if not name:
            return _fail("skill_name_required", "skill name is required")
        slug = self.slug(name)

        existing_skill = self._find_skill(name) if existing else None
        if (
            self.scope == "project"
            and existing_skill is not None
            and getattr(existing_skill, "source", None) != "project"
        ):
            # A project edit creates/updates its overlay; it must never mutate
            # the personal fallback that happened to satisfy discovery.
            existing_skill = None

        # Discovery gives bundled skills precedence, so reject a new user skill
        # that would otherwise be written successfully and then ignored. Check
        # both its directory slug and its declared canonical identity.
        try:
            collision = self.loader.bundled_name_collision(
                existing_skill.name if existing_skill is not None else name
            )
            if collision is not None:
                return _fail(
                    "skill_name_conflict",
                    f"'{slug}' collides with a built-in skill — "
                    "pick a different name",
                )
            # Every bundled root, not just `skills/`. `bundled_name_collision`
            # only knows DECLARED names, and 143 of the imported collection's
            # directories declare a different one -- so a slug matching such a
            # directory passed both checks, was created on disk, and was then
            # dropped by `discover()` (which keys the bundled map by directory
            # name). The user got a success and a Skill they could never see,
            # list, or edit.
            directory_collision = getattr(
                self.loader, "bundled_directory_collision", None
            )
            if callable(directory_collision):
                reserved_directory = directory_collision(slug)
            else:
                bundled_roots = getattr(self.loader, "bundled_roots", None)
                roots = (
                    [root for root, _c in bundled_roots()]
                    if callable(bundled_roots)
                    else [self.loader.skills_dir]
                )
                reserved_directory = next(
                    (root / slug for root in roots if (root / slug).is_dir()), None
                )
            if reserved_directory is not None:
                return _fail(
                    "skill_name_conflict",
                    f"'{slug}' collides with a built-in skill — "
                    "pick a different name",
                )
        except ValueError as error:
            # Duplicate bundled collection ids/directories/declared identities
            # are invalid catalog state, not an absent optional collision API.
            # Fail before creating a version or writing a document; swallowing
            # this error writes a Skill and then crashes on the final refresh.
            return _fail("skill_write_failed", str(error))
        except Exception:  # noqa: BLE001 - preserve the legacy soft collision check
            pass

        user_directory = (
            self.versions.scope_root(scope=self.scope, project_id=self.project_id)
            if self.versions is not None
            else self.loader.user_skills_dir()
        )
        if user_directory.is_symlink():
            return _fail("skill_name_unsafe", "unsafe user skill path")
        user_directory.mkdir(parents=True, exist_ok=True)
        user_directory = user_directory.resolve()
        root = (
            existing_skill.root if existing_skill is not None else user_directory / slug
        )
        if root.is_symlink():
            return _fail("skill_name_unsafe", "unsafe user skill path")
        # The containment check is spelled as realpath + prefix rather than
        # pathlib's resolve()/is_relative_to(): the semantics are identical
        # (a resolved path strictly inside the resolved user directory), but
        # only this form is one static analysis recognises as a barrier, so
        # the sinks below are audited from the checked string, not the
        # untrusted name.
        base = os.path.realpath(os.fspath(user_directory))
        root_text = os.path.realpath(os.fspath(root))
        if root_text == base or not root_text.startswith(base + os.sep):
            return _fail("skill_name_unsafe", "unsafe user skill path")
        root = Path(root_text)
        document = root / "SKILL.md"
        # R6-REV-5: asked once, and "cannot be told" is not "no". For a
        # directory that cannot be entered, `is_symlink()` and `exists()`
        # raised up to Python 3.13 and answer False from 3.14, where "no
        # document" then read as "a new Skill": the save answered 200 and
        # swapped the whole directory for one holding the new SKILL.md alone.
        try:
            on_disk: os.stat_result | None = os.lstat(document)
        except (FileNotFoundError, NotADirectoryError):
            on_disk = None
        except OSError as error:
            why = error.strerror or str(error)
            if seed is not None:
                # An import of a whole document reads no document (R5-REV-6).
                # It keeps the Skill's other files, and they cannot be read.
                return _fail(
                    "skill_write_failed",
                    f"cannot read the Skill directory {root.name!r}: {why}",
                )
            return _fail("skill_document_unreadable", f"cannot read SKILL.md: {why}")
        if on_disk is not None and stat.S_ISLNK(on_disk.st_mode):
            return _fail("skill_name_unsafe", "unsafe user skill path")
        document_exists = on_disk is not None
        description = " ".join((description or "").split())
        document_name = existing_skill.name if existing_skill is not None else name
        origin = (
            existing_skill.origin
            if existing_skill is not None
            and existing_skill.origin in {"draft", "personal"}
            else "user"
        )
        # Edit the three fields this form owns; leave the author's other
        # frontmatter alone. Rebuilding it from `name`/`description`/`origin`
        # deleted `requirements`, `license`, `category` and any nested
        # `metadata` block — and `requirements` is load-bearing, so a skill
        # that lost `[gpu]` stopped reporting `needs_setup` and started
        # claiming it could run anywhere.
        #
        # Import passes the pasted document as `seed`. A new Skill has no
        # on-disk previous, so without the seed rewrite would start from
        # empty and drop every field the form does not own.
        if seed is not None:
            origin = frontmatter_edit.IMPORT_ORIGIN
            previous = seed
            content = frontmatter_edit.rewrite_import(
                previous,
                name=document_name,
                description=description,
                body=body or "",
            )
        else:
            # R5-LEAD-1: read as discovery reads it (a FIFO here held the
            # save forever). A document that cannot be read is not rewritten:
            # the rewrite keeps the frontmatter this form does not own, and
            # from an unread document it would keep none of it.
            previous, unreadable = (
                document_text(document) if document_exists else ("", "")
            )
            if unreadable:
                return _fail("skill_document_unreadable", unreadable)
            content = frontmatter_edit.rewrite(
                previous,
                name=document_name,
                description=description,
                origin=origin,
                body=body or "",
            )
        if strict_capabilities:
            try:
                validate_network_frontmatter_strict(content)
            except InvalidSkillCapability as error:
                return _fail("skill_capability_invalid", str(error))
        if self.versions is not None:
            try:
                files = (
                    self.versions.read_package(root, within=user_directory)
                    if document_exists
                    else {}
                )
                files["SKILL.md"] = content.encode("utf-8")
                self.versions.install(
                    document_name,
                    files,
                    scope=self.scope,
                    project_id=self.project_id,
                    event="upgraded" if existing_skill is not None else "installed",
                    slug=root.name,
                    require_sidecar_gate=False,
                    metadata={"source": "web_customize"},
                )
            except (OSError, ValueError, PermissionError, RuntimeError) as error:
                message = str(error)
                if "unsafe" in message.lower() or "symlink" in message.lower():
                    return _fail("skill_name_unsafe", "unsafe user skill path")
                return _fail(
                    "skill_write_failed",
                    message or "skill version update failed",
                )
        else:
            root.mkdir(parents=True, exist_ok=True)
            document.write_text(content, "utf-8")
        self.loader.discover()
        result = {
            "ok": True,
            "name": document_name,
            "slug": root.name,
            "origin": origin,
        }
        if with_review:
            result["review"] = self._review_from_document(content)
        return result

    def import_document(
        self,
        *,
        content: str = "",
        name: str = "",
        description: str = "",
        body: str = "",
    ) -> dict:
        content = content or ""
        name = name or ""
        description = description or ""
        body = body or ""
        if content and not body:
            metadata, parsed_body = self.parse_document(content)
            name = name or metadata.get("name") or ""
            description = description or metadata.get("description") or ""
            body = parsed_body
        return self.create_or_update(
            name,
            description,
            body,
            seed=content if content else None,
            strict_capabilities=True,
            with_review=True,
        )

    def get(self, name: str) -> dict:
        skill = self._find_skill(name)
        if skill is not None:
            # R5-LEAD-1: read as discovery reads it. A FIFO held this request
            # forever; a directory or bytes that are not UTF-8 raised out of
            # it. The reason is the one the Skill's gate already reports.
            text, unreadable = document_text(skill.root / "SKILL.md")
            if unreadable:
                return _fail("skill_document_unreadable", unreadable)
            metadata, body = self.parse_document(text)
            # SCI-06: `description` is the catalog line, cut at 200 characters,
            # and the cut-off half is usually the "use this skill when" part.
            # The editor keeps reading `description`; the Skills tab's detail
            # view reads the whole one.
            full_description = " ".join(str(metadata.get("description") or "").split())
            return {
                "name": skill.name,
                "description": skill.description,
                "full_description": full_description or skill.description,
                "body": body,
                "origin": skill.origin,
                "editable": not skill.read_only,
            }
        return _fail("skill_not_found", "skill not found")

    def delete(self, name: str) -> dict:
        user_directory = (
            self.versions.scope_root(scope=self.scope, project_id=self.project_id)
            if self.versions is not None
            else self.loader.user_skills_dir()
        ).resolve()
        for skill in self._all_skills().values():
            if skill.name == name or skill.root.name == name:
                if skill.root.is_symlink():
                    return _fail("skill_name_unsafe", "unsafe user skill path")
                root = skill.root.resolve()
                if root != user_directory and root.is_relative_to(user_directory):
                    # R7-REV-7: the whole directory or nothing. Removed an
                    # entry at a time, a delete stopped at a part it could
                    # not list or empty, after SKILL.md was gone.
                    blocker = removal_blocker(root)
                    if blocker:
                        return _fail(
                            "skill_write_failed",
                            f"could not delete the Skill directory {root.name!r}: "
                            f"{blocker}. Nothing was removed.",
                        )
                    if self.versions is not None:
                        installation = self.versions.repository.get_installation(
                            skill.name,
                            scope=self.scope,
                            scope_id=self.project_id or "",
                        )
                        if installation is not None and installation.get(
                            "active_version_id"
                        ):
                            self.versions.delete(
                                skill.name,
                                scope=self.scope,
                                project_id=self.project_id,
                            )
                        else:
                            shutil.rmtree(root, ignore_errors=True)
                    else:
                        shutil.rmtree(root, ignore_errors=True)
                    still_there = _why_still_there(root)
                    self.loader.discover()
                    if still_there:
                        return _fail(
                            "skill_write_failed",
                            f"could not delete the Skill directory {root.name!r}: "
                            f"{still_there}",
                        )
                    return {"ok": True}
                return _fail(
                    "skill_read_only", "only user-authored skills can be deleted"
                )
        return _fail("skill_not_found", "skill not found")

    def set_enabled(self, name: str, enabled: Any) -> dict:
        state = self.loader.set_enabled(
            name,
            bool(enabled),
            scope="project" if self.scope == "project" else "global",
            scope_id=self.project_id,
        )
        canonical = str(state.get("name") or name)
        if enabled:
            self.disabled_names.discard(canonical)
            self.disabled_names.discard(name)
        else:
            self.disabled_names.add(canonical)
        return {"ok": True}

    def catalog(self, disabled: set[str] | None = None) -> list[dict]:
        disabled_names = self.disabled_names if disabled is None else disabled
        try:
            catalog = self.loader.catalog(include_disabled=True)
        except Exception:  # noqa: BLE001 - Settings degrades to an empty catalog
            return []

        try:
            editable = {
                skill.name: not skill.read_only for skill in self._all_skills().values()
            }
        except Exception:  # noqa: BLE001 - preserve compatibility with test doubles
            editable = {}
        output = []
        for item in catalog:
            name = item.get("name") if isinstance(item, dict) else str(item)
            origin = item.get("origin") if isinstance(item, dict) else None
            distribution = (
                item.get("distribution_scope") if isinstance(item, dict) else None
            )
            item_scope = (
                "bundled"
                if distribution == "bundled"
                else "project" if distribution == "project" else "personal"
            )
            # The loader computes both of these and this projection dropped
            # them, so the Web catalogue could not tell a GPU-only Skill from
            # one that runs anywhere: only the agent-facing host surface saw
            # the difference, and the user met it mid-task. Passed through
            # rather than recomputed -- two readiness answers for one Skill is
            # worse than none, because they can disagree.
            requirements = (
                [str(entry) for entry in (item.get("requirements") or ())]
                if isinstance(item, dict)
                else []
            )
            readiness = item.get("readiness") if isinstance(item, dict) else None
            capabilities = item.get("capabilities") if isinstance(item, dict) else None
            imported_from = (
                str(item.get("imported_from") or "")
                if isinstance(item, dict) and item_scope != "bundled"
                else ""
            )
            if not isinstance(readiness, dict):
                # A loader that answers without a readiness block still gets
                # one, from the same function the loader uses -- not a
                # hardcoded "ready", which would be a promise nobody checked.
                # Local-only by construction: `skill_readiness` looks for
                # `nvidia-smi` on PATH and never runs it, so building a row
                # costs no subprocess and no socket.
                network = unknown_capability(source="projection")
                if isinstance(item, dict) and isinstance(item.get("network"), object):
                    network = getattr(item, "network", network)
                readiness = compose_readiness(requirements, network)
            if not isinstance(readiness, dict):
                readiness = skill_readiness(requirements)
            if "blocked_on" not in readiness:
                readiness = {
                    **readiness,
                    "blocked_on": list(readiness.get("blocked_on") or []),
                    "checked_locally": True,
                    "probed": False,
                    "ready": str(readiness.get("state") or "") == "ready",
                }
            if not isinstance(capabilities, dict):
                capabilities = unknown_capability(source="projection").public_dict()
            installation = None
            if self.versions is not None and item_scope == self.scope:
                try:
                    installation = self.versions.repository.get_installation(
                        name,
                        scope=self.scope,
                        scope_id=self.project_id or "",
                    )
                except (KeyError, ValueError):
                    installation = None
            output.append(
                {
                    "name": name,
                    # G-122: the declared title, else a name made from the
                    # id; the id itself stays `name`, the key and the row's
                    # secondary text.
                    "displayName": display_names.display_name(
                        str(name or ""),
                        (
                            str(item.get("displayName") or item.get("title") or "")
                            if isinstance(item, dict)
                            else ""
                        ),
                    ),
                    "description": (
                        (item.get("description") or "")
                        if isinstance(item, dict)
                        else ""
                    ),
                    "origin": origin,
                    "collection": (
                        item.get("collection") if isinstance(item, dict) else None
                    ),
                    "scope": item_scope,
                    # G-120: Featured (shipped with the product), Imported
                    # (brought in from a paste or GitHub), Mine (written here).
                    "group": (
                        "featured"
                        if item_scope == "bundled"
                        else "imported" if imported_from else "mine"
                    ),
                    "importedFrom": imported_from or None,
                    "editable": editable.get(name, origin == "user"),
                    "enabled": name not in disabled_names,
                    # Beside `enabled`, never folded into it: a disabled Skill
                    # can be perfectly ready and an enabled one can be missing
                    # its hardware, so merging them tells a user who flipped
                    # the toggle that they made the Skill work.
                    "requirements": requirements,
                    "readiness": readiness,
                    "ready": (
                        bool(readiness.get("ready"))
                        if "ready" in readiness
                        else str(readiness.get("state") or "") == "ready"
                    ),
                    "capabilities": capabilities,
                    "versioned": bool(installation),
                    "activeVersionId": (
                        installation.get("active_version_id")
                        if installation is not None
                        else None
                    ),
                }
            )
        return output

    def status(self, name: str) -> dict:
        skill = self._find_skill(name)
        if skill is not None and skill.read_only:
            return {
                "name": skill.name,
                "scope": "bundled",
                "installed": True,
                "active": True,
                "active_version_id": None,
                "read_only": True,
                "rollback_available": False,
            }
        if self.versions is None:
            return _fail(
                "skill_version_storage_unavailable",
                "skill version storage is unavailable",
            )
        return {
            **self.versions.status(
                name,
                scope=self.scope,
                project_id=self.project_id,
            ),
            "read_only": False,
        }

    def history(self, name: str, *, limit: int = 200) -> dict:
        """Return immutable install/upgrade/publish/rollback events."""

        if self.versions is None:
            return _fail(
                "skill_version_storage_unavailable",
                "skill version storage is unavailable",
            )
        try:
            return self.versions.history(
                name,
                scope=self.scope,
                project_id=self.project_id,
                limit=limit,
            )
        except KeyError:
            return _fail("skill_no_version_history", "skill has no version history")

    def rollback(self, name: str, version_id: str) -> dict:
        """Activate a prior version without deleting newer immutable history."""

        skill = self._find_skill(name)
        if skill is not None and skill.read_only:
            return _fail("skill_read_only", "built-in skills are read-only")
        if self.versions is None:
            return _fail(
                "skill_version_storage_unavailable",
                "skill version storage is unavailable",
            )
        if self.scope == "project":
            scope_id = str(self.project_id or "")
            repository = self.versions.repository
            # Resolve ownership before reading the target manifest or event
            # metadata.  Otherwise the distinct admin-only answer below becomes
            # a cross-project oracle for a guessed version id.
            if repository.version_belongs_to(
                name,
                version_id,
                scope="project",
                scope_id=scope_id,
            ):
                version = repository.get_version(version_id, include_files=False)
                provenance = repository.activation_metadata_for_version(
                    name,
                    version_id,
                    scope="project",
                    scope_id=scope_id,
                )
                manifest = version.get("manifest") or {}
                sidecar = manifest.get("sidecar") or {}
                human_recipe = any(
                    item.get("source") == "web_customize"
                    or item.get("authorized_admin") is True
                    for item in provenance
                    if isinstance(item, dict)
                )
                # A kernel.py is executable Python, even when Web-authored.  A
                # recipe-only version remains a member's deliberate project
                # mutation only when its activation provenance proves a Web
                # save (or a post-fix administrator Host edit).  Legacy/unknown
                # Host versions fail closed so the old poisoning path cannot be
                # reactivated through the human rollback route.
                needs_admin = sidecar.get("present") is True or not human_recipe
                if needs_admin:
                    try:
                        principal = execution_principal.resolve()
                    except PermissionError:
                        principal = None
                    if principal is None or not principal.is_admin:
                        return _fail(
                            "skill_admin_required",
                            "project Skill executable or untrusted-history "
                            "rollback requires a team administrator",
                        )
        try:
            result = self.versions.rollback(
                name,
                version_id,
                scope=self.scope,
                project_id=self.project_id,
            )
        except (KeyError, PermissionError, ValueError, RuntimeError) as error:
            return _fail("skill_write_failed", str(error))
        self.loader.discover()
        restored_skill = self._find_skill(name)
        if restored_skill is not None:
            # R5-REV-5: read as discovery reads it. The version is activated
            # by now; a document swapped for a FIFO since then held this
            # request forever, and bytes that are not UTF-8 raised out of it.
            restored, _unreadable = document_text(restored_skill.root / "SKILL.md")
            if restored:
                result = {**result, "review": self._review_from_document(restored)}
        return result


__all__ = ["SkillCustomizationService"]
