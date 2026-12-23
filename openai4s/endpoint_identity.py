"""One spelling for an LLM endpoint, and one place that strips its secrets.

Two questions were being answered by three private helpers, none of which the
profile writer could reach:

* *Is this the same endpoint?* `capabilities._normalize_endpoint` trims a
  trailing slash so a capability lookup is stable. Profiles compared the raw
  strings, so `https://h/v1` and `https://h/v1/` were two revisions of one
  configuration.
* *May this string be shown?* `doctor._sanitize_endpoint` drops userinfo and
  query -- its docstring says so in as many words -- and it had exactly one call
  site, in the diagnostics report (it now asks `display_endpoint`, below).
  A profile's `base_url` was stored verbatim,
  published verbatim by `GET /model-profiles`, and frozen verbatim into an
  immutable revision. Measured: `https://user:s3cr3t@api.internal.corp/v1?key=abc`
  came back from the public projection with the password in it, and the sealed
  revision kept it forever.

That is plan section 7.2's "secrets do not enter the snapshot" being violated
through the endpoint field rather than the key field. The API key goes through
the secret broker; the credentials someone puts in a URL went nowhere near it.

So the stored form is the normalised, credential-free one. Nothing is redacted
at display time, because a value that was never stored cannot leak from a
surface nobody remembered to redact.
"""

from __future__ import annotations

import hashlib
import urllib.parse

__all__ = [
    "UNPARSEABLE_ENDPOINT",
    "display_endpoint",
    "endpoint_sha256",
    "host_is_plain",
    "normalize_endpoint",
]

#: What is shown in place of an endpoint that is not an absolute http(s) URL
#: this module can take apart. Fixed text on purpose: anything derived from
#: such an input can still hold the credential the parser did not find.
UNPARSEABLE_ENDPOINT = "<unparseable endpoint>"

#: RFC 3986 lets these into a host, but no DNS name or IP address holds one. A
#: path parameter typed with no path before it (`https://host;key=...`) parses
#: as part of the host, so a host with one of these can carry a credential.
_HOST_SUB_DELIMS = frozenset("!$&'()*+,;=")


def host_is_plain(host: str | None) -> bool:
    """True for a host that is only a host, with no parameters stuck to it."""
    return bool(host) and _HOST_SUB_DELIMS.isdisjoint(host or "")


def normalize_endpoint(url: str | None) -> str:
    """The canonical, credential-free spelling of an endpoint.

    Scheme, host, port and path are the routing detail; userinfo, query and
    path parameters (`;key=...`) are not, and all three are places a
    credential is put. A trailing slash is dropped so two spellings of one
    endpoint compare equal -- which is what makes an immutable revision mean
    "the same configuration" rather than "the same string".

    Returns `""` for an empty input and leaves an unparseable one alone rather
    than inventing a value: a caller storing it will fail its own validation,
    which is a better failure than a silently rewritten endpoint.
    """
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return text
    if not parts.scheme or not parts.hostname:
        # Not a URL this can reason about -- a bare host, say. Left as typed.
        return text
    host = parts.hostname
    if ":" in host:
        host = f"[{host}]"
    # A default port is the same TCP destination; an explicit port 0 is not
    # the implicit default and must never disappear from a credential scope.
    if parts.port is not None and parts.port != {"http": 80, "https": 443}.get(
        parts.scheme.lower()
    ):
        host = f"{host}:{parts.port}"
    path = parts.path.split(";", 1)[0].rstrip("/")
    return urllib.parse.urlunsplit((parts.scheme.lower(), host, path, "", ""))


def display_endpoint(url: str | None) -> str:
    """The spelling of an endpoint that may be printed or sent to a page.

    The normalised form of an absolute http(s) URL with a host and a valid
    port, and fixed text for anything else. A text the parser cannot take
    apart is exactly one whose userinfo it may not have found
    (`https:/user:pass@host`, `user:pass@host`), and a port that is not a
    number makes it raise, so nothing derived from such a text is shown. The
    same goes for a host with a parameter in it (`https://host;key=...`).
    """
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
        parts.port  # noqa: B018 - raises ValueError for a port that is not one
    except ValueError:
        return UNPARSEABLE_ENDPOINT
    if parts.scheme.lower() not in {"http", "https"}:
        return UNPARSEABLE_ENDPOINT
    if not host_is_plain(parts.hostname):
        return UNPARSEABLE_ENDPOINT
    return normalize_endpoint(text)


def endpoint_sha256(url: str | None) -> str:
    """Stable digest of the credential-free endpoint spelling.

    Receipts bind to this rather than the raw URL so two spellings of one
    host compare equal and userinfo never enters the identity.
    """
    canonical = normalize_endpoint(url)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
