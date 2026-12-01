"""What the Settings -> Connectors page offers, beside the stored connector rows.

The demo MCP server (G-118)
---------------------------
The bundled ``example`` server (echo / now / calc / random_int) exists so a
developer can probe and call an MCP connector with zero setup. It was seeded
into every install and listed first in the directory, so a user's Connectors
page opened on "Example -- Local demo MCP server", an entry that does nothing
for research. It is now a developer affordance: offered and seeded only while
``OPENAI4S_DEMO_CONNECTOR=1`` is set for the daemon.

An install seeded before that keeps a row it never asked for. At boot, with
the flag off, the row is removed when it is still exactly what the product
seeded (its id, a product name, the seeded description and the bundled
module invocation). A row a person renamed, re-described or re-pointed is
theirs and stays.
"""

from __future__ import annotations

import os
from typing import Any, Iterable

#: The bundled demo server's connector id.
DEMO_CONNECTOR_ID = "example"

#: The developer flag that brings the demo server back.
DEMO_CONNECTOR_ENV = "OPENAI4S_DEMO_CONNECTOR"

#: The module the demo row launches.
DEMO_CONNECTOR_MODULE = "openai4s.mcp_servers.example_server"

#: Names the product itself gave the seeded row.
_SEEDED_NAMES = frozenset({"Example", "Example (bundled)"})

#: The description the product seeded the row with.
SEEDED_DESCRIPTION = "Local demo MCP server: echo / now / calc / random_int."

_TRUE = frozenset({"1", "true", "yes", "on"})


def demo_connector_enabled(environ: dict[str, str] | None = None) -> bool:
    """True while the developer flag asks for the demo MCP server."""

    env = os.environ if environ is None else environ
    return str(env.get(DEMO_CONNECTOR_ENV, "")).strip().casefold() in _TRUE


def visible_directory(
    entries: Iterable[dict[str, Any]],
    environ: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """The directory entries a user is offered: the demo only for a developer."""

    show_demo = demo_connector_enabled(environ)
    return [
        dict(entry)
        for entry in entries
        if show_demo or entry.get("id") != DEMO_CONNECTOR_ID
    ]


def _is_untouched_seed(row: dict[str, Any]) -> bool:
    command = row.get("command")
    return (
        row.get("connector_id") == DEMO_CONNECTOR_ID
        and row.get("name") in _SEEDED_NAMES
        and (row.get("description") or "") == SEEDED_DESCRIPTION
        and isinstance(command, list)
        and command[1:] == ["-m", DEMO_CONNECTOR_MODULE]
        and not row.get("args")
        and not row.get("env")
    )


def retire_untouched_demo(store: Any) -> bool:
    """Remove the product-seeded demo row; True when one was removed."""

    row = store.get_connector(DEMO_CONNECTOR_ID)
    if not row or not _is_untouched_seed(row):
        return False
    try:
        from openai4s.mcp_client import manager

        manager().disconnect(DEMO_CONNECTOR_ID)
    except Exception:  # noqa: BLE001 - a process that never started is fine
        pass
    store.delete_connector(DEMO_CONNECTOR_ID)
    return store.get_connector(DEMO_CONNECTOR_ID) is None


__all__ = [
    "DEMO_CONNECTOR_ENV",
    "DEMO_CONNECTOR_ID",
    "SEEDED_DESCRIPTION",
    "demo_connector_enabled",
    "retire_untouched_demo",
    "visible_directory",
]
