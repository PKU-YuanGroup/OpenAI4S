"""The team file-area routes: list / download / upload (plan M1-8).

Same shape as `kernel_routes` and `team_routes`: a validated `RouteSpec`
table shared with the contract inventory, and a tri-state `handle()`.

The upload is genuinely streamed: `_prepare_request_body` skips the
whole-body pre-read for exactly this path, and the handler here copies
`rfile` to a same-directory temp file in 1 MiB chunks before an atomic
`os.replace` — a 512 MiB upload never transits daemon memory, and a
truncated one never leaves a half-written file under the final name.

Role rules (team mode): guests are read-nothing here (D3 — replay only);
members and admins may list, download, and upload. With team mode off the
routes work whenever `OPENAI4S_DATA_ROOTS` is configured, behind the same
credential gate as every other route.
"""

from __future__ import annotations

import json
import os
import secrets
from typing import Any
from urllib.parse import quote

from openai4s.security.fsprobe import open_folder_nofollow

from . import contract, team_policy
from .file_area import MAX_UPLOAD_BYTES, FileAreaError

_LIST = contract.RouteSpec("files.list", "GET", r"/files", mutates=False)
_DOWNLOAD = contract.RouteSpec(
    "files.download", "GET", r"/files/download", mutates=False
)
_UPLOAD = contract.RouteSpec("files.upload", "POST", r"/files/upload", mutates=True)

ROUTES = contract.validate_routes((_LIST, _DOWNLOAD, _UPLOAD))

_PATH_PREFIX = "/files"


def _refuse(self, error: FileAreaError) -> None:
    self._json({"error": str(error), "code": error.code}, error.status)


def _reader(self) -> str | None:
    """The member a read is scoped to, or None for admin / single-user.

    Shared space stays shared; another member's personal area does not.
    An admin sees everything, matching the rest of the team surface.
    """
    identity = getattr(self, "_team_identity", None)
    if identity is None or identity.is_admin:
        return None
    return str(identity.username)


def _guest_blocked(self, team_auth: Any) -> bool:
    if team_auth is None:
        return False
    identity = getattr(self, "_team_identity", None)
    if identity is not None and identity.role == "guest":
        self._json({"error": "guests are replay-only", "code": "guest_readonly"}, 403)
        return True
    return False


def handle(
    self, method: str, sub: str, q: dict, file_area: Any, team_auth: Any
) -> bool:
    """Answer a file-area route, or report that this group does not own it."""
    if not sub.split("?")[0].startswith(_PATH_PREFIX):
        return False
    if _DOWNLOAD.match(method, sub):
        if _guest_blocked(self, team_auth):
            return True
        raw = (q.get("path") or [""])[0]
        try:
            target = file_area.resolve_download(raw, reader=_reader(self))
        except FileAreaError as error:
            _refuse(self, error)
            return True
        self._stream_file(
            target,
            "application/octet-stream",
            extra={
                "Content-Disposition": (
                    "attachment; filename*=UTF-8''" + quote(target.name)
                )
            },
        )
        return True
    if _UPLOAD.match(method, sub):
        if _guest_blocked(self, team_auth):
            return True
        directory = (q.get("dir") or [""])[0]
        name = (q.get("name") or [""])[0]
        overwrite = (q.get("overwrite") or ["0"])[0] in ("1", "true", "yes")
        try:
            identity = getattr(self, "_team_identity", None)
            owner = (
                identity.username
                if identity is not None and not identity.is_admin
                else None
            )
            target = file_area.resolve_upload_target(directory, name, owner=owner)
        except FileAreaError as error:
            _refuse(self, error)
            return True
        if target.exists() and not overwrite:
            self._json(
                {"error": "file exists; pass overwrite=1", "code": "file_exists"},
                409,
            )
            return True
        if target.exists():
            # Overwriting is the destructive verb, so it is the one that needs
            # an owner. `_scoped_upload_dir` confines a *member* to their own
            # subtree, which is containment and not ownership -- and an admin
            # is not scoped at all, so `POST /files/upload?dir=<shared>&
            # overwrite=1` replaced a member's shared-area file with nothing
            # consulted. `team_policy.may_overwrite_file` was written for
            # exactly this question and had no caller; this is the caller.
            root = file_area.root_of(target)
            existing_owner = (
                file_area.personal_area_owner(root, target)
                if root is not None
                else None
            )
            if not team_policy.may_overwrite_file(identity, existing_owner):
                self._json(
                    {"error": "path not found", "code": "path_not_found"},
                    404,
                )
                return True
        length = self._content_length()
        if length <= 0:
            self._json({"error": "empty upload", "code": "empty_upload"}, 400)
            return True
        if length > MAX_UPLOAD_BYTES:
            self.close_connection = True
            self._json(
                {
                    "error": f"upload exceeds {MAX_UPLOAD_BYTES} bytes",
                    "code": "upload_too_large",
                },
                413,
            )
            return True
        written = 0
        # R1-ART-18: a member's kernel can write under its own personal area,
        # so a folder above the target could be swapped for a link after the
        # checks above. The temporary file is created, and renamed over the
        # name, inside the upload folder opened below its root without
        # following a link and held -- never by a path a swap could redirect.
        root = file_area.root_of(target)
        folder = (
            open_folder_nofollow(root, target.relative_to(root).parts[:-1])
            if root is not None and target != root
            else None
        )
        if folder is None:
            self._json(
                {"error": "upload directory not found", "code": "path_not_found"},
                404,
            )
            return True
        tmp_name = f".{target.name}.upload-{secrets.token_hex(6)}"
        try:
            fd = os.open(
                tmp_name,
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0),
                0o600,
                dir_fd=folder,
            )
        except OSError as error:
            os.close(folder)
            self._json(
                {"error": f"upload failed: {error}", "code": "upload_failed"}, 500
            )
            return True
        try:
            with os.fdopen(fd, "wb") as sink:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    sink.write(chunk)
                    written += len(chunk)
                    remaining -= len(chunk)
            if written != length:
                # A truncated body must not surface as a shorter file.
                os.unlink(tmp_name, dir_fd=folder)
                self.close_connection = True
                self._json(
                    {"error": "incomplete upload", "code": "incomplete_upload"}, 400
                )
                return True
            os.replace(tmp_name, target.name, src_dir_fd=folder, dst_dir_fd=folder)
        except OSError as error:
            try:
                os.unlink(tmp_name, dir_fd=folder)
            except OSError:
                pass
            self._json(
                {"error": f"upload failed: {error}", "code": "upload_failed"}, 500
            )
            return True
        finally:
            os.close(folder)
        self._send(
            201,
            json.dumps(
                {"ok": True, "path": str(target), "size": written},
                ensure_ascii=False,
            ).encode("utf-8"),
            "application/json; charset=utf-8",
        )
        return True
    if _LIST.match(method, sub):
        if _guest_blocked(self, team_auth):
            return True
        raw = (q.get("path") or [""])[0]
        try:
            payload = (
                file_area.list_dir(raw, reader=_reader(self))
                if raw
                else file_area.list_roots()
            )
        except FileAreaError as error:
            _refuse(self, error)
            return True
        self._json(payload)
        return True
    return False
