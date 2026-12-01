"""G-94: Settings -> Credentials.

``GET /credentials`` lists every credential the installation holds
(`openai4s/credentials_inventory.py`): its name, what it is for, whether it
is set and from where, and the Settings tab that manages it. Never a value.

The page saves only its own entries: ``PUT /credentials/{id}`` ``{value}``
saves or replaces a preset or custom entry, ``DELETE /credentials/{id}``
removes it, and ``POST /credentials/custom`` ``{name, value}`` adds a custom
one. Each answers with the list, which carries no value either. The rest are
managed where they always were; this page links there.

An operator's page in team mode (``403 admin_only``): these are the
instance's credentials.
"""

from __future__ import annotations

from typing import Any

from openai4s import credentials_inventory
from openai4s.server import contract, team_policy
from openai4s.server.errors import GatewayError

_GET = contract.RouteSpec("credentials.list", "GET", r"/credentials", mutates=False)
_ADD = contract.RouteSpec(
    "credentials.custom.add", "POST", r"/credentials/custom", mutates=True
)
_PUT = contract.RouteSpec(
    "credentials.save",
    "PUT",
    r"/credentials/([a-z0-9_]+|custom_[A-Z0-9_]+)",
    mutates=True,
)
_DELETE = contract.RouteSpec(
    "credentials.remove",
    "DELETE",
    r"/credentials/([a-z0-9_]+|custom_[A-Z0-9_]+)",
    mutates=True,
)
ROUTES = contract.validate_routes((_GET, _ADD, _PUT, _DELETE))


def _list(store: Any, cfg: Any) -> dict[str, Any]:
    return {
        "credentials": credentials_inventory.inventory(
            store, skills_dir=getattr(cfg, "skills_dir", None)
        ),
        "backend": _backend(store),
    }


def _backend(store: Any) -> str:
    """Where saved secrets live, in one word the page can word."""
    try:
        posture = store.secrets.posture()
    except Exception:  # noqa: BLE001 - no usable backend
        return "unavailable"
    return str(posture.get("backend") or posture.get("mode") or "unknown")


def handle(self: Any, method: str, sub: str, *, store: Any, cfg: Any) -> bool:
    """Answer a credentials route, or report that this group does not own it."""

    path = sub.split("?")[0]
    if not (path == "/credentials" or path.startswith("/credentials/")):
        return False
    if not team_policy.may_change_instance_config(self):
        self._json({"error": "admin only", "code": "admin_only"}, 403)
        return True
    try:
        if _GET.match(method, path):
            pass
        elif _ADD.match(method, path):
            body = self._body() or {}
            credentials_inventory.add_custom(store, body.get("name"), body.get("value"))
        elif match := _PUT.match(method, path):
            credentials_inventory.save(
                store, match.group(1), (self._body() or {}).get("value")
            )
        elif match := _DELETE.match(method, path):
            credentials_inventory.remove(store, match.group(1))
        else:
            return False
    except KeyError as error:
        raise GatewayError(
            404,
            "this credential is managed on another Settings page",
            "credential_not_here",
        ) from error
    except ValueError as error:
        raise GatewayError(400, str(error), "bad_request") from error
    self._json(_list(store, cfg))
    return True


__all__ = ["ROUTES", "handle"]
