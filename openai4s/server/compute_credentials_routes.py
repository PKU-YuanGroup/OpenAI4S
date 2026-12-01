"""Settings -> Compute: a BYOC provider's credentials and a connection test (G-82).

``GET /compute/providers/{id}/credentials`` -> ``{provider, secrets:[{name,
configured, source}], test_available}``: which declared secrets are set and
whether from the daemon's environment or a saved value. Never a value.

``PUT /compute/providers/{id}/credentials`` ``{name, value}`` saves one
declared secret through the credentials broker (an empty value clears it) and
answers like the GET. ``POST /compute/providers/{id}/test`` makes one
authenticated read against the provider's API, through the egress check, and
answers ``{ok, code, status?, source?}``.

All three are an operator's in team mode (``403 admin_only``): the saved key
is the instance's, and every member's jobs would run with it.
"""

from __future__ import annotations

import re
from typing import Any

from openai4s.compute import credentials

from . import contract, team_policy
from .errors import GatewayError

_GET = contract.RouteSpec(
    "compute.credentials.get",
    "GET",
    r"/compute/providers/([^/]+)/credentials",
    mutates=False,
)
_PUT = contract.RouteSpec(
    "compute.credentials.put",
    "PUT",
    r"/compute/providers/([^/]+)/credentials",
    mutates=True,
)
_TEST = contract.RouteSpec(
    "compute.credentials.test",
    "POST",
    r"/compute/providers/([^/]+)/test",
    mutates=True,
)

ROUTES = contract.validate_routes((_GET, _PUT, _TEST))


def _require_operator(self: Any) -> None:
    if team_policy.enabled(self) and not team_policy.is_admin(self):
        raise GatewayError(
            403, "only an admin may manage compute credentials", "admin_only"
        )


_PROVIDER_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")


def _names(cfg: Any, provider: str) -> list[str]:
    names = (
        credentials.declared_secrets(cfg.skills_dir, provider)
        if _PROVIDER_ID.match(provider)
        else []
    )
    if not names:
        raise GatewayError(
            404,
            f"no compute provider {provider!r} declares a secret",
            "unknown_provider",
        )
    return names


def _view(store: Any, provider: str, names: list[str]) -> dict[str, Any]:
    return {
        "provider": provider,
        "secrets": credentials.describe(store, names),
        "test_available": provider in credentials.CONNECTIVITY_TESTS,
    }


def handle(self: Any, method: str, sub: str, store: Any, cfg: Any) -> bool:
    if not sub.startswith("/compute/providers/"):
        return False
    m = _GET.match(method, sub)
    if m:
        _require_operator(self)
        provider = m.group(1)
        self._json(_view(store, provider, _names(cfg, provider)))
        return True
    m = _PUT.match(method, sub)
    if m:
        _require_operator(self)
        provider = m.group(1)
        names = _names(cfg, provider)
        body = self._body() or {}
        try:
            credentials.save(store, names, body.get("name"), body.get("value"))
        except credentials.CredentialError as exc:
            raise GatewayError(exc.status, str(exc), exc.code) from exc
        self._json(_view(store, provider, names))
        return True
    m = _TEST.match(method, sub)
    if m:
        _require_operator(self)
        provider = m.group(1)
        _names(cfg, provider)
        self._json(credentials.connectivity_test(provider, store))
        return True
    return False


__all__ = ["ROUTES", "handle"]
