"""Serving under a sub-path behind a reverse proxy (G-10), server half.

``OPENAI4S_BASE_PATH=/bio`` says the browser reaches the daemon at
``https://host/bio/``. Unset (the default) nothing here changes a byte of any
request or response: every function returns its input.

When it is set:

* A request path under the base has it stripped before anything else reads
  the path -- the Host allowlist, the Origin/CSRF guard, the token gate, the
  WebSocket upgrade and every route see the same path they see without a
  proxy. A path *without* the base is served as is, because a proxy that
  strips the prefix itself (the common configuration) forwards ``/api/v1/...``.
  The bare base (``/bio``) redirects to ``/bio/``.
* Cookies the daemon sets are scoped to the base (``Path=/bio``) instead of
  ``/``, so another application on the same host never receives them.
* A path-absolute ``Location`` the daemon sends gets the base in front.

Nothing here relaxes the Host or Origin checks: a proxy that rewrites
``Host`` still needs ``OPENAI4S_TRUSTED_PROXY_ORIGINS`` exactly as before.

Not done yet (the client half): the workbench, its satellite pages and the
links stored in messages still build root-absolute URLs (``/api/v1``,
``/static``, the WebSocket), so the UI does not work under a sub-path until
they go through one base-aware helper. See ``docs/configuration.md``.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping

ENV = "OPENAI4S_BASE_PATH"

#: One or more segments of unreserved URL characters: no dot segments, no
#: percent-encoding, no empty segment.
_SEGMENT = re.compile(r"[A-Za-z0-9_~-][A-Za-z0-9._~-]*")


def normalize(raw: str | None) -> str:
    """``""`` for unset or ``/``; otherwise ``/a/b`` with no trailing slash.

    Raises ``ValueError`` for anything that is not a plain path prefix, so a
    typo stops the daemon at start instead of serving under a surprising path.
    """
    value = (raw or "").strip()
    if value in ("", "/"):
        return ""
    if not value.startswith("/"):
        raise ValueError(f"{ENV} must start with '/': {value!r}")
    segments = value.strip("/").split("/")
    for segment in segments:
        if not _SEGMENT.fullmatch(segment) or segment in (".", ".."):
            raise ValueError(
                f"{ENV} must be plain path segments (letters, digits, '.', '_', "
                f"'~', '-'): {value!r}"
            )
    return "/" + "/".join(segments)


def from_env(environ: Mapping[str, str] | None = None) -> str:
    return normalize((environ if environ is not None else os.environ).get(ENV))


def strip(path: str, base: str) -> tuple[str, bool]:
    """``(path the routes see, redirect to base + "/")``.

    ``/bio/api/v1/x`` -> ``/api/v1/x``; ``/bio/`` -> ``/``; ``/bio`` -> a
    redirect; ``/api/v1/x`` (a proxy that already stripped) is unchanged, and
    so is ``/biology`` (a different path that merely starts with the letters).
    """
    if not base:
        return path, False
    if path == base:
        return path, True
    if path.startswith(base + "/"):
        return path[len(base) :], False
    return path, False


def scope_cookie(value: str, base: str) -> str:
    """``Path=/`` in a Set-Cookie value becomes ``Path=<base>``."""
    if not base:
        return value
    return re.sub(
        r"(?i)(^|;\s*)Path=/(?=;|$)", lambda m: f"{m.group(1)}Path={base}", value
    )


def prefix_location(value: str, base: str) -> str:
    """A path-absolute Location (``/x``, not ``//host`` or a URL) gets the base in front."""
    if not base or not value.startswith("/") or value.startswith("//"):
        return value
    if value == base or value.startswith(base + "/"):
        return value
    return base + value


def scope_headers(headers: Mapping[str, str] | None, base: str) -> dict | None:
    """The response headers with Set-Cookie and Location scoped to the base."""
    if not base or not headers:
        return dict(headers) if headers is not None else None
    out = dict(headers)
    for key, value in list(out.items()):
        name = key.lower()
        if name == "set-cookie":
            out[key] = scope_cookie(value, base)
        elif name == "location":
            out[key] = prefix_location(value, base)
    return out


__all__ = [
    "ENV",
    "from_env",
    "normalize",
    "prefix_location",
    "scope_cookie",
    "scope_headers",
    "strip",
]
