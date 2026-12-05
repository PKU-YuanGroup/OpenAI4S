"""SSRF-hardened bundle download for ``openai4s share import <url>``.

The daemon — not the CLI — performs the fetch so the policy is enforced in one
place: HTTPS-only off loopback, no URL credentials, every redirect hop
re-validated, resolved IPs rejected if private/loopback/link-local, and a hard
streamed size cap independent of any advertised Content-Length. The addresses
a hop is checked at are the addresses it is dialled at.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import string
import urllib.error
from typing import Any
from urllib.parse import quote, urljoin, urlparse, urlunparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from openai4s import tls_trust

MAX_BUNDLE_BYTES = 128 << 20
_MAX_REDIRECTS = 3
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

#: The host of a hop and the addresses that were checked for its name.
_Pin = tuple[str, tuple[str, ...]]


class BundleFetchError(ValueError):
    """The share URL is unsafe or the download failed."""


def _validate_url(url: str, *, allow_insecure: bool) -> tuple[bool, _Pin | None]:
    """Refuse a hop the import must not make.

    Returns ``(exempt, pin)``. ``exempt``: a loopback hop that
    ``allow_insecure`` lets through unchecked. ``pin``: the host of any
    other hop and the addresses that were checked for it, which are the ones
    its connection dials (:func:`_open`).
    """
    try:
        parsed = urlparse(url)
        # Read for its ValueError: `http.client` hands a port above 65535 to
        # the resolver, and glibc takes it modulo 65536.
        parsed.port
    except ValueError as error:
        raise BundleFetchError(f"share URL is not valid ({error})") from error
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""
    if not host:
        raise BundleFetchError("share URL has no host")
    if parsed.username or parsed.password:
        raise BundleFetchError("credentials in the URL are not allowed")
    loopback = host in ("127.0.0.1", "localhost", "::1")
    exempt = loopback and allow_insecure
    if scheme == "http":
        if not exempt:
            raise BundleFetchError("plaintext http:// is only allowed on loopback")
    elif scheme != "https":
        raise BundleFetchError("share URL must be https://")
    if exempt:
        return True, None
    addresses = _reject_private(host)
    return False, (host, tuple(addresses)) if addresses else None


def _reject_private(host: str) -> tuple[str, ...]:
    """The addresses ``host`` resolves to; refused if any is not a public one.

    What is returned is what the connection dials (:func:`_open`). A second
    lookup by the client could be answered with another address than the
    one checked here.
    """
    from openai4s import webtools

    try:
        infos = socket.getaddrinfo(host, None)
    except (OSError, UnicodeError) as error:
        raise BundleFetchError(f"could not resolve {host!r}") from error
    addresses: list[str] = []
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])
        except ValueError:
            continue
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
            # R8-REV-5: the flags above set nothing for the shared address
            # space (100.64.0.0/10: a carrier-grade NAT, one cloud's
            # metadata service, the peers of a mesh VPN), nor for an inner
            # IPv4 address carried in an IPv6 one.
            or not webtools.address_is_public(addr)
        ):
            raise BundleFetchError(f"refusing to fetch a private address ({addr})")
        addresses.append(addr)
    if not addresses:
        raise BundleFetchError(f"could not resolve {host!r}")
    return tuple(dict.fromkeys(addresses))


def normalize_share_url(url: str) -> str:
    """A bare share link (no path) gets the ``/bundle`` download path."""

    parsed = urlparse(url if "://" in url else "https://" + url)
    path = parsed.path or ""
    if path in ("", "/"):
        parsed = parsed._replace(path="/bundle")
    return urlunparse(parsed)


class _NoRedirect(HTTPRedirectHandler):
    """Follows no redirect: :func:`fetch_bundle` validates the next hop first.

    R10-REV-4: and reads no ``Location``. urllib's handler parses the header
    before it asks whether to follow it, and for one it cannot parse
    (``https://[::1/x``) its ``ValueError`` came out of the download as it
    was: no ``BundleFetchError``, so the import answered 500. With nothing
    here handling a 3xx, each arrives as the ``HTTPError`` urllib makes of an
    answer no handler took, and :func:`fetch_bundle` reads the header itself.
    """

    def http_error_302(self, *_args: Any, **_kwargs: Any) -> None:
        return None

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def _open(request: Request, *, timeout: float, pin: _Pin | None) -> Any:
    """Open one hop. No redirect is followed, and the addresses dialled are
    the ones that were checked for the hop (``pin``); a connection to any
    other host than the one checked is refused."""
    if pin is None:
        handlers: tuple[Any, ...] = (tls_trust.https_handler(),)
    else:
        from openai4s import webtools

        handlers = webtools.pinned_handlers(pin)
    return build_opener(_NoRedirect(), *handlers).open(request, timeout=timeout)


def _next_hop(current: str, location: str) -> str:
    """The URL a ``Location`` leads to from ``current``, read as urllib read
    it when it followed redirects itself: ``http.client`` hands a header over
    as ISO-8859-1, so what is not ASCII in it is the bytes sent, escaped."""
    return urljoin(
        current, quote(location, encoding="iso-8859-1", safe=string.punctuation)
    )


def fetch_bundle(
    url: str,
    *,
    allow_insecure: bool = False,
    max_bytes: int = MAX_BUNDLE_BYTES,
    timeout: float = 120.0,
) -> bytes:
    from openai4s import webtools

    current = normalize_share_url(url)
    # ``allow_insecure`` exempts a loopback hop from the checks. That is for
    # the link as it was given and for where a loopback server sends it on:
    # a public server's redirect is not let into this machine by it.
    insecure_ok = allow_insecure
    for _hop in range(_MAX_REDIRECTS + 1):
        insecure_ok, pin = _validate_url(current, allow_insecure=insecure_ok)
        # A real User-Agent: the default ``Python-urllib`` string is blocked as a
        # bot by common CDNs/WAFs (e.g. Cloudflare), which would 403 the download
        # before it reaches the relay.
        req = Request(
            current,
            method="GET",
            headers={"Accept": "*/*", "User-Agent": "openai4s-share/0.1"},
        )
        try:
            # Redirects are handled manually so every hop is re-validated.
            # `urlopen` followed them by itself: the next hop was never
            # validated, so a share server could send the download on to
            # plain http, to this machine or to an address of the network
            # it is in. The opener follows none, and a redirect arrives as
            # the error urllib makes of an answer nothing handled.
            resp = _open(req, timeout=timeout, pin=pin)  # scheme validated above
        except urllib.error.HTTPError as error:
            redirect = error.code in _REDIRECT_CODES
            location = error.headers.get("Location") if redirect else None
            error.close()
            if not redirect:
                raise BundleFetchError(f"download failed: {error}") from error
            if not location:
                raise BundleFetchError("redirect without a Location") from None
            try:
                current = _next_hop(current, location)
            except ValueError:
                raise BundleFetchError("redirect to a URL that is not valid") from None
            continue
        except (OSError, http.client.HTTPException, webtools.SSRFBlocked) as error:
            raise BundleFetchError(f"download failed: {error}") from error
        with resp:
            declared = resp.headers.get("Content-Length")
            if declared and declared.isdigit() and int(declared) > max_bytes:
                raise BundleFetchError("bundle exceeds the size limit")
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise BundleFetchError("bundle exceeds the size limit")
                chunks.append(chunk)
            return b"".join(chunks)
    raise BundleFetchError("too many redirects")


__all__ = [
    "BundleFetchError",
    "MAX_BUNDLE_BYTES",
    "fetch_bundle",
    "normalize_share_url",
]
