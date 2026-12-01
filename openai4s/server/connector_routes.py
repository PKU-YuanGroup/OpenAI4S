"""Settings -> Connectors routes beside the stored MCP connector rows.

* ``GET /connectors/science-sources`` (G-115): every built-in science source
  behind ``science_search`` with its status -- the person's switch
  (``enabled``), whether the agent is offered it now (``offered``) and
  ``status`` ``on`` / ``off`` / ``server_off`` (the three sources
  ``OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS=0`` turned off for this server).
* ``PUT /connectors/science-sources/{id}`` with ``{"enabled": bool}``: switch
  one source; stored as the ``science_sources_disabled`` setting. An unknown
  id is ``404 science_source_not_found``, a non-boolean ``400``. Answers with
  the same body as the GET.
* ``GET`` / ``PUT /connectors/directory/settings`` (G-117): the optional
  directory URL ``{"url": "https://..."}`` (``""`` clears it). Only an
  ``https://`` URL with a host and no credentials is stored
  (``400 invalid_directory_url`` / ``400 credentials_in_url``). What it
  fetches is merged into ``GET /connectors/directory``
  (``connector_catalog.directory_body``).

Every non-GET under ``/connectors/`` is instance configuration, so in team
mode these writes are an administrator's (``team_policy``); members keep the
read. The gateway calls this module ahead of its ``/connectors/{id}``
handlers, so these paths never reach a connector-row lookup.
"""

from __future__ import annotations

from typing import Any

from openai4s.host import science_sources
from openai4s.server import connector_catalog, contract
from openai4s.server.errors import GatewayError

_SOURCES_GET = contract.RouteSpec(
    "connectors.science_sources.get",
    "GET",
    r"/connectors/science-sources",
    mutates=False,
)
_SOURCE_PUT = contract.RouteSpec(
    "connectors.science_sources.put",
    "PUT",
    r"/connectors/science-sources/([a-z0-9_-]+)",
    mutates=True,
)

_DIRECTORY_SETTINGS_GET = contract.RouteSpec(
    "connectors.directory_settings.get",
    "GET",
    r"/connectors/directory/settings",
    mutates=False,
)
_DIRECTORY_SETTINGS_PUT = contract.RouteSpec(
    "connectors.directory_settings.put",
    "PUT",
    r"/connectors/directory/settings",
    mutates=True,
)

ROUTES = contract.validate_routes(
    (_SOURCES_GET, _SOURCE_PUT, _DIRECTORY_SETTINGS_GET, _DIRECTORY_SETTINGS_PUT)
)


def sources_body(store: Any) -> dict[str, Any]:
    """The GET body: each source's status and the server-side switch."""

    try:
        server_on = science_sources.extra_sources_enabled()
    except ValueError:
        server_on = False
    return {
        "sources": science_sources.sources_state(store),
        "server_switch": {
            "env": science_sources.SOURCES_ENV,
            "extra_sources": server_on,
            "governs": list(science_sources.EXTRA_SOURCE_IDS),
        },
    }


def handle(self: Any, method: str, sub: str, store: Any) -> bool:
    """Answer a Connectors-page route, or report that this group does not own it."""

    path = sub.split("?")[0]
    if path == "/connectors/directory/settings":
        return _directory_settings(self, method, path, store)
    if not path.startswith("/connectors/science-sources"):
        return False
    if _SOURCES_GET.match(method, path):
        self._json(sources_body(store))
        return True
    matched = _SOURCE_PUT.match(method, path)
    if matched:
        body = self._body()
        enabled = body.get("enabled") if isinstance(body, dict) else None
        if not isinstance(enabled, bool):
            raise GatewayError(400, "enabled must be true or false", "bad_request")
        try:
            science_sources.set_source_enabled(store, matched.group(1), enabled)
        except KeyError:
            raise GatewayError(
                404, "no such science source", "science_source_not_found"
            ) from None
        self._json(sources_body(store))
        return True
    return False


def _directory_settings(self: Any, method: str, path: str, store: Any) -> bool:
    """G-117: the optional directory URL the directory syncs from."""

    if _DIRECTORY_SETTINGS_GET.match(method, path):
        self._json({"url": connector_catalog.directory_url(store)})
        return True
    if _DIRECTORY_SETTINGS_PUT.match(method, path):
        body = self._body()
        if not isinstance(body, dict) or "url" not in body:
            raise GatewayError(400, 'body must be {"url": ...}', "bad_request")
        try:
            url = connector_catalog.set_directory_url(store, body.get("url"))
        except connector_catalog.DirectoryURLError as error:
            raise GatewayError(400, str(error), error.code) from None
        self._json({"url": url})
        return True
    return False


__all__ = ["ROUTES", "handle", "sources_body"]
