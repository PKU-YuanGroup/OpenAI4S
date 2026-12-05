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

A directory that can sync (G-117)
---------------------------------
The directory was six entries fixed in the gateway. An administrator may now
name a directory URL (the ``connector_directory_url`` setting; there is no
default, so nothing is fetched until one is set). The document is fetched
through ``webtools.fetch_json`` -- the network switch, the egress allowlist and
the SSRF guard on every redirect hop -- capped at 256 KiB, validated entry by
entry, cached for an hour, and merged after the built-in list: a built-in id
wins a collision, an invalid entry is dropped and counted, and an entry's
``env`` is never taken from the remote document (a directory names what to
run, never a credential). Adding an entry is still a person's click on Add,
which shows the command first. A failed fetch keeps the last good copy and
says why.
"""

from __future__ import annotations

import os
import re
import threading
import time
import urllib.parse
from typing import Any, Callable, Iterable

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


# ---- G-117: an optional directory URL --------------------------------------

#: The settings key naming the directory document; empty means none.
DIRECTORY_URL_SETTING = "connector_directory_url"

#: The largest directory document read, in bytes.
MAX_DIRECTORY_BYTES = 256 * 1024

#: The most entries taken from one document.
MAX_DIRECTORY_ENTRIES = 200

#: How long a fetched document is reused before the next read fetches again.
CACHE_TTL_S = 3600.0

_FETCH_TIMEOUT_S = 10.0
_MAX_URL_CHARS = 2048
_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")


class DirectoryURLError(ValueError):
    """A directory URL the settings route refuses, with a stable ``code``."""

    def __init__(self, message: str, code: str) -> None:
        super().__init__(message)
        self.code = code


def validate_directory_url(raw: Any) -> str:
    """The URL to store ("" clears it), or ``DirectoryURLError``."""

    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise DirectoryURLError("url must be a string", "invalid_directory_url")
    url = raw.strip()
    if not url:
        return ""
    if len(url) > _MAX_URL_CHARS:
        raise DirectoryURLError("url is too long", "invalid_directory_url")
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise DirectoryURLError(
            "the directory URL must be an https:// address with a host",
            "invalid_directory_url",
        )
    if parts.username or parts.password:
        # Never repeat the credential back.
        raise DirectoryURLError(
            "the directory URL must not carry a user name or password",
            "credentials_in_url",
        )
    return url


def directory_url(store: Any) -> str:
    """The stored directory URL, or "" when none is set."""

    try:
        value = store.get_setting(DIRECTORY_URL_SETTING, "") or ""
    except Exception:  # noqa: BLE001 - a closed Store has no remote directory
        return ""
    try:
        return validate_directory_url(value)
    except DirectoryURLError:
        return ""


def set_directory_url(store: Any, raw: Any) -> str:
    url = validate_directory_url(raw)
    store.set_setting(DIRECTORY_URL_SETTING, url)
    with _CACHE_LOCK:
        _CACHE.clear()
    return url


def _text(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text if text and len(text) <= limit else None


def _argv(value: Any) -> list[str] | None:
    if not isinstance(value, list) or not 1 <= len(value) <= 32:
        return None
    if not all(isinstance(part, str) and 0 < len(part) <= 512 for part in value):
        return None
    if any("\x00" in part for part in value):
        return None
    return list(value)


def validate_entry(raw: Any) -> dict[str, Any] | None:
    """One remote directory entry in the built-in shape, or ``None``."""

    if not isinstance(raw, dict):
        return None
    entry_id = raw.get("id")
    if not isinstance(entry_id, str) or not _ID.fullmatch(entry_id):
        return None
    name = _text(raw.get("name"), 80)
    description = _text(raw.get("description") or "", 500)
    command = _argv(raw.get("command"))
    if name is None or command is None:
        return None
    entry: dict[str, Any] = {
        "id": entry_id,
        "name": name,
        "description": description or "",
        "command": command,
        "source": "remote",
    }
    if "args" in raw:
        args = _argv(raw.get("args")) if raw.get("args") else []
        if args is None:
            return None
        if args:
            entry["args"] = args
    return entry


def parse_directory(document: Any) -> tuple[list[dict[str, Any]], int]:
    """Valid entries of a directory document and how many were dropped.

    Accepts ``{"directory": [...]}`` (the shape the built-in route answers
    with) or ``{"connectors": [...]}``.
    """

    if not isinstance(document, dict):
        raise ValueError("the directory document must be a JSON object")
    items = document.get("directory", document.get("connectors"))
    if not isinstance(items, list):
        raise ValueError("the directory document has no 'directory' list")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    dropped = 0
    for raw in items[:MAX_DIRECTORY_ENTRIES]:
        entry = validate_entry(raw)
        if entry is None or entry["id"] in seen:
            dropped += 1
            continue
        seen.add(entry["id"])
        entries.append(entry)
    dropped += max(0, len(items) - MAX_DIRECTORY_ENTRIES)
    return entries, dropped


def _default_fetch(url: str) -> Any:
    from openai4s import webtools

    return webtools.fetch_json(
        url, timeout=_FETCH_TIMEOUT_S, max_bytes=MAX_DIRECTORY_BYTES
    )


_CACHE_LOCK = threading.Lock()
#: url -> (fetched_at, entries, dropped)
_CACHE: dict[str, tuple[float, list[dict[str, Any]], int]] = {}


def remote_directory(
    store: Any,
    *,
    fetch: Callable[[str], Any] | None = None,
    now: Callable[[], float] = time.time,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """The remote entries and a status block for the page.

    ``status`` is ``off`` (no URL), ``ok``, ``cached`` (a fresh copy reused)
    or ``error`` (with the last good entries, when there are any).
    """

    url = directory_url(store)
    if not url:
        return [], {"status": "off", "url": ""}
    with _CACHE_LOCK:
        cached = _CACHE.get(url)
    if cached is not None and now() - cached[0] < CACHE_TTL_S:
        return list(cached[1]), {
            "status": "cached",
            "url": url,
            "fetched_at": int(cached[0] * 1000),
            "count": len(cached[1]),
            "dropped": cached[2],
        }
    try:
        document = (fetch or _default_fetch)(url)
        entries, dropped = parse_directory(document)
    except (
        Exception
    ) as error:  # noqa: BLE001 - a remote failure is reported, not raised
        reason = str(error) or type(error).__name__
        status: dict[str, Any] = {
            "status": "error",
            "url": url,
            "error": f"{type(error).__name__}: {reason}"[:300],
        }
        if cached is not None:
            status["fetched_at"] = int(cached[0] * 1000)
            return list(cached[1]), status
        return [], status
    stamp = now()
    with _CACHE_LOCK:
        _CACHE[url] = (stamp, entries, dropped)
    return list(entries), {
        "status": "ok",
        "url": url,
        "fetched_at": int(stamp * 1000),
        "count": len(entries),
        "dropped": dropped,
    }


def directory_body(
    store: Any,
    builtin: Iterable[dict[str, Any]],
    *,
    fetch: Callable[[str], Any] | None = None,
) -> dict[str, Any]:
    """``GET /connectors/directory``: built-in entries, then the remote ones."""

    entries = visible_directory(builtin)
    remote, status = remote_directory(store, fetch=fetch)
    taken = {entry.get("id") for entry in entries} | {DEMO_CONNECTOR_ID}
    entries.extend(entry for entry in remote if entry["id"] not in taken)
    return {"directory": entries, "remote": status}


def clear_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


__all__ = [
    "CACHE_TTL_S",
    "DEMO_CONNECTOR_ENV",
    "DEMO_CONNECTOR_ID",
    "DIRECTORY_URL_SETTING",
    "DirectoryURLError",
    "MAX_DIRECTORY_BYTES",
    "SEEDED_DESCRIPTION",
    "clear_cache",
    "demo_connector_enabled",
    "directory_body",
    "directory_url",
    "parse_directory",
    "remote_directory",
    "retire_untouched_demo",
    "set_directory_url",
    "validate_directory_url",
    "validate_entry",
    "visible_directory",
]
