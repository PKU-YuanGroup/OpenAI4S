"""Network settings the Settings -> Network page changes while the daemon runs.

``GET /network/settings`` reports them; ``PUT /network/settings`` changes the
fields its body names and answers with the same object as the GET.

* ``egress_mode`` (G-88): the outbound policy for the agent's host-side
  network tools. It used to be read once from ``OPENAI4S_EGRESS`` at start, so
  the page could only hand over a restart command. It is now a stored setting
  read at every request. ``OPENAI4S_EGRESS``, when set, still wins: a PUT that
  would change the mode is refused with ``409 egress_mode_env_locked`` rather
  than saved and silently overridden, and the GET says where the mode comes
  from (``source``: ``env`` / ``setting`` / ``default``).
* ``categories`` (G-87): the allowlist categories, each switched on or off by
  id (``{"categories": {"literature": false}}``), reported with their host
  lists; an unknown id or a non-boolean is ``400 invalid_egress_categories``.
  Under the default mode ``ask`` a page or download outside the enabled
  categories raises the domain approval card.
* ``proxy_url`` / ``conda_channel_alias`` / ``pypi_index_url`` (G-26): what
  package installs and environment builds use (``openai4s.network_prefs``),
  reported under ``install`` with ``env_overrides`` naming a server variable
  that wins over a stored value. A URL with credentials is
  ``400 credentials_in_url``; any other bad URL ``400 invalid_network_url``.
* ``contact_email`` (G-96): sent only to the scholarly APIs that ask for one
  (``network_prefs.CONTACT_RECIPIENTS``), reported under ``contact`` with that
  host list; an address that is not one is ``400 invalid_contact_email``.

A PUT validates every field it names before it writes any. Writes are
instance-wide, so in team mode they are an administrator's
(``team_policy.INSTANCE_CONFIG_PATHS``); members keep the read.
"""

from __future__ import annotations

from typing import Any

from openai4s import egress, network_prefs
from openai4s.server import contract
from openai4s.server.errors import GatewayError

_GET = contract.RouteSpec(
    "network.settings.get", "GET", r"/network/settings", mutates=False
)
_PUT = contract.RouteSpec(
    "network.settings.put", "PUT", r"/network/settings", mutates=True
)

ROUTES = contract.validate_routes((_GET, _PUT))

_PATH = "/network/settings"


def settings_body(store: Any) -> dict[str, Any]:
    """The GET body: every network setting the page shows."""

    return {
        "egress": egress.egress_mode_state(),
        "categories": egress.category_state(),
        "install": network_prefs.state(store),
        "contact": network_prefs.contact_state(store),
    }


def _categories(body: dict[str, Any]) -> dict[str, bool]:
    """The validated category switches a PUT asks for (``{}`` when none)."""

    if "categories" not in body:
        return {}
    requested = body.get("categories")
    if not isinstance(requested, dict) or not all(
        isinstance(key, str)
        and key in egress.EGRESS_CATEGORY_IDS
        and isinstance(value, bool)
        for key, value in requested.items()
    ):
        raise GatewayError(
            400,
            "categories must map category ids ("
            + ", ".join(egress.EGRESS_CATEGORY_IDS)
            + ") to true or false",
            "invalid_egress_categories",
        )
    return dict(requested)


def _egress_mode(body: dict[str, Any]) -> str | None:
    """The validated mode a PUT asks for, or ``None`` when it names none."""

    if "egress_mode" not in body:
        return None
    requested = body.get("egress_mode")
    parsed = egress.parse_egress_mode(requested) if isinstance(requested, str) else None
    if parsed is None or parsed not in egress.EGRESS_MODES:
        raise GatewayError(
            400,
            "egress_mode must be one of " + ", ".join(egress.EGRESS_MODES),
            "invalid_egress_mode",
        )
    forced = egress.env_egress_mode()
    if forced is not None and forced != parsed:
        raise GatewayError(
            409,
            f"OPENAI4S_EGRESS={forced} is set for this server and wins over "
            "the Network page; unset it and restart to choose here",
            "egress_mode_env_locked",
        )
    return parsed


def _apply(store: Any, body: dict[str, Any]) -> None:
    """Validate every field the body names, then write them all (or none)."""

    mode = _egress_mode(body)
    switches = _categories(body)
    try:
        staged = network_prefs.validate(body)
    except network_prefs.NetworkPrefError as exc:
        raise GatewayError(400, str(exc), exc.code) from exc
    if mode is not None:
        egress.set_stored_egress_mode(store, mode)
    for category, enabled in switches.items():
        egress.set_category_enabled(store, category, enabled)
    network_prefs.save(store, staged)


def handle(self: Any, method: str, sub: str, store: Any) -> bool:
    """Answer a network-settings route, or report that this group does not own it."""

    path = sub.split("?")[0]
    if path != _PATH:
        return False
    if _GET.match(method, path):
        self._json(settings_body(store))
        return True
    if _PUT.match(method, path):
        body = self._body()
        if not isinstance(body, dict):
            raise GatewayError(400, "body must be a JSON object", "bad_request")
        _apply(store, body)
        self._json(settings_body(store))
        return True
    return False


__all__ = ["ROUTES", "handle", "settings_body"]
