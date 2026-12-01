"""Serving under a sub-path behind a reverse proxy (G-10).

``OPENAI4S_BASE_PATH=/bio`` (or ``openai4s serve --base-path /bio``) says the
browser reaches the daemon at ``https://host/bio/``. Unset (the default)
nothing here changes a byte of any request or response: every function
returns its input.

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
* The pages the daemon serves itself -- the workbench shell, the login,
  replay, sign-in and Ketcher pages -- name the base in a
  ``<meta name="openai4s-base">`` and carry it in their own path-absolute
  ``src`` / ``href`` / ``action`` URLs (:func:`page`). The client reads the
  meta (``frontend/src/base-path.ts``, and the same few lines in each classic
  satellite script) and builds every API, WebSocket and static URL from it.
  No script is injected: the pages' CSP forbids inline script.

Nothing here relaxes the Host or Origin checks: a proxy that rewrites
``Host`` still needs ``OPENAI4S_TRUSTED_PROXY_ORIGINS`` exactly as before.
"""

from __future__ import annotations

import html
import os
import re
from collections.abc import Mapping

ENV = "OPENAI4S_BASE_PATH"

#: The ``<meta name>`` the client reads the base from.
META_NAME = "openai4s-base"

#: Where the meta goes, first match wins: the page's head, else its html
#: element (a head is implied there), else after the doctype.
_OPENINGS = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (rb"<head\b[^>]*>", rb"<html\b[^>]*>", rb"<!doctype\b[^>]*>")
)
#: A ``src`` / ``href`` / ``action`` attribute (quoted or not) whose value is
#: a path-absolute URL: ``/x``, never ``//host`` or ``/\host``.
_ROOT_ATTR = re.compile(
    rb"""(\s(?:src|href|action)\s*=\s*)(["']?)/(?![/\\])""", re.IGNORECASE
)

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


def first_cookies(raw: str) -> str:
    """``raw`` (a ``Cookie`` header) with only the first pair of each name.

    A browser sends every cookie whose path covers the request, longer paths
    first (RFC 6265 section 5.4), and ``SimpleCookie`` keeps the *last* pair
    of a repeated name. So a stale ``os_token`` scoped to ``/`` -- left by an
    earlier run at the root on this host, any port -- hid the fresh one
    scoped to the base and every request under it answered 401. Keeping the
    first pair means the cookie this deployment set wins; nothing is
    accepted that was not presented, and a header without a repeated name is
    returned unchanged.
    """
    seen: set[str] = set()
    kept: list[str] = []
    for part in raw.split(";"):
        name = part.split("=", 1)[0].strip()
        if name and name in seen:
            continue
        seen.add(name)
        kept.append(part.strip())
    if len(kept) == len(raw.split(";")):
        return raw
    return "; ".join(kept)


def keep_scoped_cookies(headers: object) -> None:
    """Rewrite a request's ``Cookie`` header in place with :func:`first_cookies`.

    Called by the gateway only under a base path; at the root a browser holds
    one cookie per name and path, so there is nothing to choose between.
    """
    getter = getattr(headers, "get", None)
    raw = getter("Cookie") if callable(getter) else None
    if not raw:
        return
    kept = first_cookies(str(raw))
    if kept == raw:
        return
    replace = getattr(headers, "replace_header", None)
    if callable(replace):
        replace("Cookie", kept)
    else:
        headers["Cookie"] = kept  # type: ignore[index]


def page(body: bytes, base: str) -> bytes:
    """A page the daemon serves (shell, login, replay, sign-in, Ketcher), for ``base``.

    Unset: ``body`` itself, byte for byte. Set: a
    ``<meta name="openai4s-base" content="<base>">`` right after the opening
    ``<head>`` (or ``<html>``, or the doctype, for a page that omits the
    tags), and every path-absolute ``src`` / ``href`` / ``action`` value with
    the base in front, so ``/static/dist/assets/x.js`` becomes
    ``/bio/static/...``. Only our own pages pass through here, never Artifact
    bytes.
    """
    base = normalize(base)
    if not base:
        return body
    raw = base.encode("ascii")
    body = _ROOT_ATTR.sub(lambda m: m.group(1) + m.group(2) + raw + b"/", body)
    meta = (
        f'<meta name="{META_NAME}" content="{html.escape(base, quote=True)}">'
    ).encode("ascii")
    for opening in _OPENINGS:
        found = opening.search(body)
        if found is not None:
            return body[: found.end()] + meta + body[found.end() :]
    return meta + body


__all__ = [
    "ENV",
    "META_NAME",
    "first_cookies",
    "from_env",
    "keep_scoped_cookies",
    "normalize",
    "page",
    "prefix_location",
    "scope_cookie",
    "scope_headers",
    "strip",
]
