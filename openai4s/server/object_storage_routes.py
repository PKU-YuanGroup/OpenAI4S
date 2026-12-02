"""Object-storage export routes (G-84).

``GET``/``PUT /object-storage/settings``: endpoint, region, bucket, prefix and
addressing style, plus whether the access key id and secret are set (never
their values). Writes are an operator's (``403 admin_only`` for a team
member): every export uses the instance's bucket and keys.

``POST /object-storage/exports`` ``{version_id}`` starts exporting one exact,
verified Artifact version a caller may read and answers ``202`` with the job;
``GET /object-storage/exports/{id}`` reports ``bytes_sent`` of ``total`` and,
when done, the ``s3://`` URI and a presigned link.
"""

from __future__ import annotations

import re
from typing import Any

from . import contract, object_storage, team_policy
from .errors import GatewayError

_SETTINGS_GET = contract.RouteSpec(
    "object_storage.settings.get", "GET", r"/object-storage/settings", mutates=False
)
_SETTINGS_PUT = contract.RouteSpec(
    "object_storage.settings.put", "PUT", r"/object-storage/settings", mutates=True
)
_EXPORT = contract.RouteSpec(
    "object_storage.export", "POST", r"/object-storage/exports", mutates=True
)
_STATUS = contract.RouteSpec(
    "object_storage.export.status",
    "GET",
    r"/object-storage/exports/([^/]+)",
    mutates=False,
)

ROUTES = contract.validate_routes((_SETTINGS_GET, _SETTINGS_PUT, _EXPORT, _STATUS))

#: A small version is verified in memory; a larger one is staged to disk.
_MEMORY_LIMIT = 8 * 1024 * 1024


def _refuse(exc: object_storage.ObjectStorageError) -> GatewayError:
    return GatewayError(exc.status, str(exc), exc.code)


def handle(self: Any, method: str, sub: str, store: Any, delivery: Any) -> bool:
    if not sub.startswith("/object-storage/"):
        return False
    if _SETTINGS_GET.match(method, sub):
        self._json(object_storage.settings_view(store))
        return True
    if _SETTINGS_PUT.match(method, sub):
        if team_policy.enabled(self) and not team_policy.is_admin(self):
            raise GatewayError(
                403, "only an admin may change object storage", "admin_only"
            )
        try:
            self._json(object_storage.save_settings(store, self._body()))
        except object_storage.ObjectStorageError as exc:
            raise _refuse(exc) from exc
        return True
    if _EXPORT.match(method, sub):
        version_id = (self._body() or {}).get("version_id")
        if not isinstance(version_id, str) or not version_id:
            raise GatewayError(400, "version_id is required", "invalid_version_id")
        meta = store.version_meta(version_id)
        if not isinstance(meta, dict):
            raise GatewayError(
                404, "artifact version not found", "artifact_version_not_found"
            )
        # The byte chokepoint every exact-version read goes through: a team
        # member cannot export what they could not download.
        guard = getattr(self, "_team_guard_served_artifact", None)
        if callable(guard):
            guard(meta)
        try:
            job = object_storage.start(
                store,
                meta,
                lambda m: delivery.open_verified_snapshot(
                    m, memory_limit=_MEMORY_LIMIT
                ),
            )
        except object_storage.ObjectStorageError as exc:
            raise _refuse(exc) from exc
        except Exception as exc:  # noqa: BLE001 - an unreadable snapshot
            raise GatewayError(
                404,
                "artifact version snapshot is unavailable",
                "artifact_version_unavailable",
            ) from exc
        self._json(job.view(), 202)
        return True
    m = _STATUS.match(method, sub)
    if m:
        view = (
            object_storage.status(m.group(1))
            if re.fullmatch(r"exp-[0-9a-f]{16}", m.group(1))
            else None
        )
        if view is None:
            raise GatewayError(404, "no such export", "export_not_found")
        self._json(view)
        return True
    return False


__all__ = ["ROUTES", "handle"]
