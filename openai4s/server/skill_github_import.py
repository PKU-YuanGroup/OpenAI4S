"""Import Skills from a public GitHub repository (G-121).

Settings -> Skills could only take a pasted SKILL.md. This takes
``owner/repo[@ref][/path]``, fetches the repository archive, finds the Skill
directories in it (a directory holding ``SKILL.md``, plugin-marketplace layouts
included), lets the person pick, and installs the picked ones as personal
Skills that record where they came from (``imported_from:
github:owner/repo@<commit>/<dir>``).

The archive is untrusted, so:

* it is fetched through ``webtools.web_download`` -- the network switch, the
  egress allowlist and the SSRF guard on every redirect hop -- capped at
  ``MAX_ARCHIVE_BYTES``;
* it is read in memory with the extraction rules of ``tools/skills-installer``
  before anything is written: an absolute path, a ``..`` segment, a drive
  letter or a NUL refuses the whole archive, and so do a backslash (which the
  installer reads as ``/``) and a link member (symlink or hard link); member
  count and per-file / total sizes are capped;
* nothing in it is executed. A ``kernel.py`` sidecar is compile-checked by the
  version store's install gate (``compile()``, never import) and an import
  whose sidecar does not compile is refused;
* bundled Skill names and directories win: a colliding Skill is refused, not
  overwritten.

A scan is kept in memory for ``SCAN_TTL_S`` so the install step needs no second
download; it is the person's pick from that scan that is installed.
"""

from __future__ import annotations

import io
import re
import secrets
import tarfile
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any, Callable

#: The most an archive may weigh when downloaded.
MAX_ARCHIVE_BYTES = 32 * 1024 * 1024
#: The most members read from an archive.
MAX_MEMBERS = 5000
#: The most one file and all kept files may weigh, uncompressed.
MAX_FILE_BYTES = 2_000_000
MAX_TOTAL_BYTES = 64 * 1024 * 1024
#: The most Skills one scan offers.
MAX_SKILLS = 100
#: How long a scan waits for its install step.
SCAN_TTL_S = 600.0
_MAX_SCANS = 8

_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_REF = re.compile(r"^[A-Za-z0-9_./-]{1,200}$")
_SEGMENT = re.compile(r"^[A-Za-z0-9_. -]{1,200}$")


class ImportError_(ValueError):
    """A refused import, with a stable ``code`` for the route."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def parse_spec(raw: Any) -> dict[str, str]:
    """``owner/repo[@ref][/path]`` -> its parts, or ``ImportError_``."""

    text = str(raw or "").strip()
    text = re.sub(r"^(https?://)?(www\.)?github\.com/", "", text).strip("/")
    owner, _, rest = text.partition("/")
    repo_ref, _, path = rest.partition("/")
    repo, _, ref = repo_ref.partition("@")
    if repo.endswith(".git"):
        repo = repo[:-4]
    if not _NAME.fullmatch(owner or "") or not _NAME.fullmatch(repo or ""):
        raise ImportError_("give the repository as owner/repo[@ref][/path]", "bad_spec")
    if ref and (not _REF.fullmatch(ref) or ".." in ref.split("/")):
        raise ImportError_("that ref is not a branch, tag or commit", "bad_spec")
    segments = [part for part in path.split("/") if part]
    if any(part in (".", "..") or not _SEGMENT.fullmatch(part) for part in segments):
        raise ImportError_("that path is not a directory in the repository", "bad_spec")
    return {"owner": owner, "repo": repo, "ref": ref, "path": "/".join(segments)}


def archive_url(spec: dict[str, str]) -> str:
    ref = spec.get("ref") or "HEAD"
    return f"https://codeload.github.com/{spec['owner']}/{spec['repo']}/tar.gz/{ref}"


def _download(url: str) -> bytes:
    """The archive's bytes, through the shared guarded download."""

    from openai4s import webtools

    with tempfile.TemporaryDirectory(prefix="openai4s-skill-import-") as tmp:
        target = Path(tmp) / "archive.tar.gz"
        webtools.web_download(url, target, timeout=60.0, max_bytes=MAX_ARCHIVE_BYTES)
        return target.read_bytes()


def _safe_member_path(name: str) -> PurePosixPath | None:
    """The member's relative path, or None when it must be refused."""

    if not name or "\x00" in name or "\\" in name:
        return None
    if name.startswith("/") or re.match(r"^[A-Za-z]:", name):
        return None
    parts = [part for part in name.split("/") if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        return None
    return PurePosixPath(*parts)


def read_archive(data: bytes) -> tuple[dict[str, bytes], str | None]:
    """The archive's regular files (top directory stripped) and its commit.

    A link member aborts the archive; an unsafe path refuses it; the caps
    refuse an archive that is too large to read.
    """

    files: dict[str, bytes] = {}
    total = 0
    try:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")
    except (tarfile.TarError, OSError) as error:
        raise ImportError_(f"not a readable archive: {error}", "bad_archive") from None
    with archive:
        commit = str((archive.pax_headers or {}).get("comment") or "") or None
        for count, member in enumerate(archive):
            if count >= MAX_MEMBERS:
                raise ImportError_(
                    "the archive has too many files", "archive_too_large"
                )
            if member.issym() or member.islnk():
                raise ImportError_(
                    f"the archive contains a link ({member.name}); refused",
                    "archive_link",
                )
            path = _safe_member_path(member.name)
            if path is None:
                raise ImportError_(
                    f"the archive contains an unsafe path ({member.name!r}); refused",
                    "archive_unsafe_path",
                )
            if not member.isfile():
                continue
            if len(path.parts) < 2:
                continue  # the top directory itself / files beside it
            if member.size > MAX_FILE_BYTES:
                continue  # too large for a Skill package; left out, never read
            total += member.size
            if total > MAX_TOTAL_BYTES:
                raise ImportError_("the archive is too large", "archive_too_large")
            handle = archive.extractfile(member)
            if handle is None:
                continue
            files[str(PurePosixPath(*path.parts[1:]))] = handle.read(MAX_FILE_BYTES + 1)
    if commit is not None and not re.fullmatch(r"[0-9a-f]{40}", commit):
        commit = None
    return files, commit


def find_skills(files: dict[str, bytes], base: str = "") -> list[dict[str, Any]]:
    """Directories under ``base`` holding ``SKILL.md`` (exact casing)."""

    from openai4s.skills_loader.loader import _parse_frontmatter

    prefix = (base.strip("/") + "/") if base else ""
    found: list[dict[str, Any]] = []
    for path in sorted(files):
        if not path.startswith(prefix) or PurePosixPath(path).name != "SKILL.md":
            continue
        directory = str(PurePosixPath(path).parent)
        if directory == ".":
            directory = ""
        try:
            meta, _body = _parse_frontmatter(files[path].decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            continue
        inside = (directory + "/") if directory else ""
        package = {
            rel[len(inside) :]: data
            for rel, data in files.items()
            if rel.startswith(inside)
        }
        name = str(meta.get("name") or PurePosixPath(directory or "skill").name)
        found.append(
            {
                "dir": directory,
                "name": name,
                "description": " ".join(str(meta.get("description") or "").split())[
                    :300
                ],
                "files": len(package),
                "has_kernel": "kernel.py" in package,
            }
        )
        if len(found) >= MAX_SKILLS:
            break
    return found


def package_files(files: dict[str, bytes], directory: str) -> dict[str, bytes]:
    inside = (directory.strip("/") + "/") if directory else ""
    return {
        rel[len(inside) :]: data
        for rel, data in files.items()
        if rel.startswith(inside) and rel[len(inside) :]
    }


_SCANS_LOCK = threading.Lock()
#: scan_id -> (created_at, spec, commit, files)
_SCANS: dict[str, tuple[float, dict[str, str], str | None, dict[str, bytes]]] = {}


def scan(
    raw_spec: Any,
    *,
    download: Callable[[str], bytes] | None = None,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Fetch and read the repository; the Skills it offers and a scan id."""

    spec = parse_spec(raw_spec)
    try:
        data = (download or _download)(archive_url(spec))
    except ImportError_:
        raise
    except Exception as error:  # noqa: BLE001 - reported to the person, not raised
        raise ImportError_(
            f"could not fetch the repository: {type(error).__name__}: {error}"[:300],
            "fetch_failed",
        ) from None
    files, commit = read_archive(data)
    skills = find_skills(files, spec["path"])
    scan_id = secrets.token_hex(12)
    now = clock()
    with _SCANS_LOCK:
        for key in [k for k, v in _SCANS.items() if now - v[0] > SCAN_TTL_S]:
            _SCANS.pop(key, None)
        while len(_SCANS) >= _MAX_SCANS:
            _SCANS.pop(next(iter(_SCANS)))
        _SCANS[scan_id] = (now, spec, commit, files)
    return {
        "scan_id": scan_id,
        "repo": f"{spec['owner']}/{spec['repo']}",
        "ref": spec["ref"] or None,
        "commit": commit,
        "path": spec["path"],
        "skills": skills,
    }


def _source(spec: dict[str, str], commit: str | None, directory: str) -> str:
    version = commit or spec.get("ref") or "HEAD"
    where = f"/{directory}" if directory else ""
    return f"github:{spec['owner']}/{spec['repo']}@{version}{where}"


def install(
    service: Any,
    scan_id: str,
    directories: Any,
    *,
    clock: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Install the picked Skills of a scan; one result per directory."""

    with _SCANS_LOCK:
        entry = _SCANS.get(str(scan_id or ""))
    if entry is None or clock() - entry[0] > SCAN_TTL_S:
        raise ImportError_(
            "that scan has expired; look the repository up again", "scan_expired"
        )
    _created, spec, commit, files = entry
    if not isinstance(directories, list) or not directories:
        raise ImportError_("pick at least one Skill to import", "nothing_picked")
    offered = {item["dir"] for item in find_skills(files, spec["path"])}
    results = []
    for directory in directories:
        directory = str(directory)
        if directory not in offered:
            results.append({"dir": directory, "ok": False, "error": "not in this scan"})
            continue
        results.append(
            {"dir": directory, **_install_one(service, spec, commit, directory, files)}
        )
    service.loader.discover()
    return {"results": results, "commit": commit}


def _install_one(
    service: Any,
    spec: dict[str, str],
    commit: str | None,
    directory: str,
    files: dict[str, bytes],
) -> dict[str, Any]:
    from openai4s.skills_loader import frontmatter_edit
    from openai4s.skills_loader.loader import _parse_frontmatter

    package = package_files(files, directory)
    try:
        document = package["SKILL.md"].decode("utf-8")
    except (KeyError, UnicodeDecodeError):
        return {"ok": False, "error": "SKILL.md is missing or not UTF-8"}
    meta, body = _parse_frontmatter(document)
    name = str(
        meta.get("name") or PurePosixPath(directory or spec["repo"]).name
    ).strip()
    slug = service.slug(name)
    loader = service.loader
    try:
        if loader.bundled_name_collision(name) is not None or (
            loader.bundled_directory_collision(slug) is not None
        ):
            return {"ok": False, "error": f"'{name}' is a built-in Skill name"}
    except ValueError as error:
        return {"ok": False, "error": str(error)}
    content = frontmatter_edit.rewrite_import(
        document,
        name=name,
        description=" ".join(str(meta.get("description") or "").split()),
        body=body,
        imported_from=_source(spec, commit, directory),
    )
    package["SKILL.md"] = content.encode("utf-8")
    if service.versions is None:
        return {"ok": False, "error": "skill version storage is unavailable"}
    try:
        installed = service.versions.install(
            name,
            package,
            scope="personal",
            slug=slug,
            require_sidecar_gate=True,  # compile-checked, never executed
            metadata={
                "source": "github_import",
                "repository": f"{spec['owner']}/{spec['repo']}",
                "commit": commit,
                "path": directory,
            },
        )
    except (OSError, ValueError, PermissionError, RuntimeError) as error:
        return {"ok": False, "error": str(error)[:300]}
    return {
        "ok": True,
        "name": name,
        "version_id": installed.get("version_id"),
        "imported_from": _source(spec, commit, directory),
    }


def clear_scans() -> None:
    with _SCANS_LOCK:
        _SCANS.clear()


__all__ = [
    "ImportError_",
    "MAX_ARCHIVE_BYTES",
    "archive_url",
    "clear_scans",
    "find_skills",
    "install",
    "parse_spec",
    "read_archive",
    "scan",
]
