"""Networking tools for the agent — web_search + web_fetch.

These give the Code-as-Action agent the same online reach opencode's `websearch`
and `webfetch` tools provide, implemented over the stdlib + (optionally) requests
and BeautifulSoup, which the kernel ships preinstalled. No API key is required:
search walks an ordered list of engines — Tavily (keyed), the You.com Search
API (keyless free tier), opt-in Parallel (keyless), SpecStream, TinyFish and SearchApi (keyed), and a chain of keyless scrapers (DuckDuckGo → Bing →
DuckDuckGo lite → Mojeek) — with scholarly fast paths (a DOI resolves via
Crossref, an arXiv id via the arXiv API); fetch downloads a URL and converts
HTML to readable markdown/text.

Networking can be globally gated by ``OPENAI4S_ALLOW_NETWORK`` (default on);
the daemon's Settings → Network panel flips this.
"""

from __future__ import annotations

import base64
import collections
import contextlib
import contextvars
import errno
import functools
import hashlib
import html as _html
import http.client
import ipaddress
import json
import os
import pathlib
import re
import socket
import stat
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, BinaryIO, Callable, Iterator, Sequence

from openai4s import tls_trust

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
_HARDLINK_UNSUPPORTED = frozenset(
    {
        errno.EPERM,
        errno.EXDEV,
        errno.ENOSYS,
        getattr(errno, "ENOTSUP", errno.EPERM),
        getattr(errno, "EOPNOTSUPP", errno.EPERM),
    }
)
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def network_allowed() -> bool:
    return os.environ.get("OPENAI4S_ALLOW_NETWORK", "1") not in ("0", "false", "no")


class NetworkDisabled(RuntimeError):
    pass


class SSRFBlocked(RuntimeError):
    pass


class UnsupportedURL(ValueError):
    """A URL these tools do not request: it is not ``http(s)://`` (R7-LEAD-2)."""


#: R7-LEAD-2: how every hop of a request made here is written.
_HTTP_URL = re.compile(r"https?://", re.I)


def _require_http(url: str) -> None:
    """Refuse a URL that is not written as ``http://`` or ``https://``.

    R7-LEAD-2: a redirect's ``Location`` is whatever the server wrote, and a
    hop followed by hand is opened like a first URL. ``file:///...`` was
    read from this machine's disk and handed back as the page, ``data:``
    came back as one, and ``ftp://`` was dialled by a client the guard does
    not pin. The egress check reads no host in ``file:///...``, so that one
    went through under every egress mode; the allowlist refused ``data:``,
    which it reads as the host ``data``, and asked about an ``ftp://`` hop's
    host as about any other.

    Read as text, from its first character: ``urllib.request.Request`` strips
    a ``<...>`` or ``URL:`` wrapper before it reads the scheme, and
    ``urlsplit`` reads no host in a wrapped URL, so one written that way was
    checked as nothing and dialled as what stood inside.
    """
    if not _HTTP_URL.match(url):
        scheme = url.split(":", 1)[0][:24] if ":" in url[:25] else url[:24]
        raise UnsupportedURL(
            "web requests are made to http:// and https:// URLs only; this "
            f"one begins {scheme!r} (a redirect to another scheme is not followed)"
        )


def _require_network() -> None:
    if not network_allowed():
        raise NetworkDisabled(
            "networking is disabled (enable it in Settings → Network / set "
            "OPENAI4S_ALLOW_NETWORK=1)"
        )


def _fake_ip_host_allowed(host: str) -> bool:
    """Accept a proxy-synthetic address only across a narrow trust boundary.

    Clash-style Fake-IP DNS maps public names into RFC 2544's
    ``198.18.0.0/15`` benchmarking range and a TUN adapter translates the
    subsequent connection back to the original hostname.  Treating that range
    as generally public would create an SSRF hole, so compatibility requires
    all three conditions: an explicit process opt-in, a hostname rather than
    an IP literal, and a built-in or user-approved egress domain.

    Only the last two are per-*host*, which is why they live here rather than
    beside the address test: ``getaddrinfo`` returns one entry per socktype,
    so a per-address form re-read the environment, re-parsed the host and
    rebuilt the whole egress catalog two or three times for one lookup.
    """

    enabled = (
        os.environ.get("OPENAI4S_ALLOW_FAKE_IP_DNS", "").strip().lower() in _TRUE_VALUES
    )
    if not enabled:
        return False
    try:
        ipaddress.ip_address(host.rstrip("."))
    except ValueError:
        pass
    else:
        return False
    from openai4s import egress

    return egress.domain_in_allowlist(host)


def _public_addresses(host: str, infos: Sequence[Any]) -> tuple[str, ...] | None:
    """The addresses in ``infos`` (a ``getaddrinfo`` answer for ``host``), or
    ``None`` when any of them is one an agent-controlled URL must not reach.

    R8-REV-5: that is the six flags below and whatever the kernel's proxy
    refuses (``address_is_public``). The flags alone are not the public
    internet: ``ipaddress`` sets none of them for 100.64.0.0/10, the shared
    address space where a carrier-grade NAT, one cloud's metadata service
    (100.100.100.200) and the peers of a mesh VPN live, so the Host fetched
    there what the proxy refused a cell. The proxy is asked with no host
    name, so its own Fake-IP exception never opens here; the one below does.
    """
    from openai4s.security.egress_proxy import address_is_public

    fake_ip_host: bool | None = None
    addresses: list[str] = []
    for info in infos:
        raw = str(info[4][0])
        try:
            addr = ipaddress.ip_address(raw)
        except ValueError:
            continue
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
            or addr.is_unspecified
            or not address_is_public(raw)
        ):
            if addr.version == 4 and addr in _FAKE_IP_NETWORK:
                if fake_ip_host is None:
                    fake_ip_host = _fake_ip_host_allowed(host)
                if fake_ip_host:
                    addresses.append(raw)
                    continue
            return None
        addresses.append(raw)
    return tuple(dict.fromkeys(addresses))


def _resolve_checked(host: str) -> tuple[bool, tuple[str, ...]]:
    """``(private, addresses)`` for one lookup of ``host``.

    ``addresses`` are the answers that were checked (R1-NET-4: the ones a
    guarded request then dials); empty when the name did not resolve.
    """
    if not host:
        return False, ()
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False, ()  # let the request itself fail normally
    addresses = _public_addresses(host, infos)
    return addresses is None, addresses or ()


def _ssrf_refusal(host: str) -> SSRFBlocked:
    return SSRFBlocked(
        f"refusing to fetch a private/loopback/metadata address: {host!r} "
        "(the Windows launcher auto-detects trusted Fake-IP DNS; set "
        "OPENAI4S_ALLOW_PRIVATE_FETCH=1 only for a trusted local target)"
    )


def guard_url(url: str) -> _Pin | None:
    """Refuse a URL that resolves to a private, loopback or metadata address.

    Public because more than one module needs it: `_http_get` applies it per
    redirect hop, and `host/endpoints.py` applies it to an agent-supplied
    endpoint URL before probing. Reaching for `_guard_url` across a package
    boundary is what `test_backend_import_contract` refuses, and rightly — a
    guard two subsystems depend on is surface, not an internal.

    R9-REV-1: returns what was checked, for a caller that opens the URL with
    a client of its own. A client that resolves the name again dials whatever
    the second answer is, and whoever answers for a name answers both times:
    nothing the first time (which passes here, see `_resolve_checked`) and an
    inner address the second, or a public address and then an inner one. So
    the caller's client dials the pin: `pinned_handlers` for a urllib opener,
    `pinned_records` for a connection that asks for address rows. ``None``
    when no check was made (the guard is opted out), and the client dials as
    it always did.
    """
    return _pin_for(url, _guard_url(url))


def _guard_url(url: str) -> tuple[str, ...] | None:
    """Refuse a private target; return the addresses that were checked.

    R1-NET-4: the answer is what a guarded request then dials (`_pin_for`),
    so a second lookup cannot hand the client a different address. ``None``
    when the guard is opted out; ``()`` when the name did not resolve, in
    which case the connection checks it again when it dials.
    """
    _require_http(url)
    # The host the client dials (`_dialled_host`). Guarding any other reading
    # guards a host nobody dials -- `http://169%2e254%2e169%2e254/` read
    # without its escapes decoded, or `http://127.0.0.1%3A8760/` read with
    # the port cut off first, yields a `gaierror` here (fail-open) and the
    # metadata or loopback address in the client.
    host = _dialled_host(url)
    _require_one_reading(url, host)
    if os.environ.get("OPENAI4S_ALLOW_PRIVATE_FETCH", "") in ("1", "true", "yes"):
        return None  # explicit opt-in (e.g. fetching a local model endpoint)
    private, addresses = _resolve_checked(host)
    if private:
        raise _ssrf_refusal(host)
    return addresses


#: R9-PORT-1: what may follow the host in an authority.
_PORT_AS_WRITTEN = re.compile(r"(?::[0-9]*)?")


def _dialled_host(url: str) -> str:
    """The host urllib's client connects to for ``url``; "" when it dials none.

    R7-LEAD-3: asked of the client, not worked out beside it. ``Request``
    percent-decodes the whole authority, and ``HTTPConnection`` then takes
    what follows the last colon for the port; neither knows a ``user@``.
    ``urlparse(url).hostname`` cuts the port and the user off first. For
    ``http://127.0.0.1%3A8760/`` it gave ``127.0.0.1%3a8760``, decoded to a
    "host" no resolver knows, so the guard found nothing to refuse and the
    client dialled 127.0.0.1. For ``http://a@inner.example/`` the guard
    checked ``inner.example`` and the client resolved ``a@inner.example``,
    whose address is whatever the owner of that zone answers. ``""`` is a
    URL the client refuses to dial (a port that is no number, a control
    character or a space in the host) or one with no host.

    R9-PORT-1: and one whose port is not written as a port. The client reads
    it with ``int``, which takes white space around the digits, a sign and an
    underscore between them, and the text that was typed is what goes in
    ``Host``: ``plain.example:%0D%0A%098080`` was dialled on 8080 and named
    to the server in a header folded over two lines, and ``:+8080``,
    ``:8_080`` and a space or a tab beside the digits went out as typed. A
    port above 65535 is the resolver's to read: glibc's takes it modulo
    65536, so a URL that named a port 65536 above the one a server listens
    on reached that server and named it by the number written, and macOS's
    answers nothing for it. So what follows the host the client took is
    nothing, or a colon and a port in ASCII digits that a socket has.
    """
    try:
        authority = urllib.request.Request(url).host or ""
        connection = http.client.HTTPConnection(authority)
    except (ValueError, http.client.InvalidURL):
        return ""
    host = str(connection.host or "")
    # The client takes the brackets off an address.
    shown = host if authority.startswith(host) else f"[{host}]"
    if not _PORT_AS_WRITTEN.fullmatch(authority, len(shown)):
        return ""
    if connection.port > 65535:
        return ""
    return host


def _port_as_written(url: str) -> int | None:
    """The port ``url`` names to the client that dials it, or ``None`` for none.

    For a URL `_dialled_host` has a host for: what follows that host in the
    authority the client took is nothing, or a colon and digits. Asked of the
    client as the host is: it reads the port with the authority's escapes
    decoded, so ``plain.example:%38080`` is port 8080.
    """
    authority = urllib.request.Request(url).host or ""
    host = str(http.client.HTTPConnection(authority).host or "")
    shown = host if authority.startswith(host) else f"[{host}]"
    digits = authority[len(shown) + 1 :]
    return int(digits) if digits else None


def _require_one_reading(url: str, host: str) -> None:
    """Refuse ``url`` unless the network rules checked it as ``host``.

    R7-REV-1: ``host`` is what the client dials (`_dialled_host`). The egress
    check, the approval card and a saved rule read the URL with
    ``egress.domain_of``, and where the two differ the rules were asked about
    a host the request does not go to. Such a URL is not requested: one with
    a ``user@`` (urllib takes it for part of the name), an escape that
    decodes to a character no host has, or a form one parser reads and the
    other refuses. Nor is one the client has no host for, or the rules read
    no host in: the egress check asks nothing about a URL it reads no host in.

    R7-LEAD-6: nor is a host written as numbers that is not an address in
    dotted form (``16843009``, ``0x7f.1``, ``127.1``). The resolver dials the
    address the numbers add up to, and the rules were asked about the text.

    No message repeats the text before an ``@``: it may be a password.
    """
    if not host:
        raise UnsupportedURL(
            "this URL names no host and port a request can be sent to (a user "
            "name and password before '@' are not supported: send them in a "
            "header)"
        )
    from openai4s import egress

    if egress.backslash_in_authority(url):
        # A WHATWG client ends the authority at a backslash, and urllib and
        # the rules do not: ``https://a.example\.ncbi.nlm.nih.gov/`` is a
        # name below ncbi.nlm.nih.gov here and a request to a.example there.
        raise UnsupportedURL(
            "this URL's host or user part holds a backslash, which some "
            "clients read as the end of the host. Nothing was asked or sent"
        )
    if len(host) > egress.LONGEST_HOST_NAME:
        # R10-REV-1: before the rules read it. No resolver answers for it,
        # and the codecs that spell a name take time that grows with the
        # square of its length.
        raise UnsupportedURL(
            "this URL's host is longer than a host's name can be "
            f"({egress.LONGEST_HOST_NAME} characters). Nothing was asked or sent"
        )
    if not egress.reads_as(url, host):
        raise SSRFBlocked(
            "refusing a URL whose host reads two ways: the network rules read "
            f"{egress.domain_of(url)!r}, and the client that sends the request "
            "reads another host (a user name before '@', or an escaped "
            "character, is part of the name to it)"
        )
    # The rules' reading, which is the client's by now: full-width digits
    # are those digits to the resolver, as they are to ``domain_of``.
    read = egress.domain_of(url)
    if egress.numbers_for_an_address(read):
        raise SSRFBlocked(
            f"refusing the host {read!r}: it is written as "
            "numbers and is not an address in a.b.c.d form. A resolver dials "
            "such a number as the address it adds up to, which the network "
            "rules were not asked about; write the address as a.b.c.d"
        )


#: R9-IDN-3: where urllib's client ends an authority (`_splithost`).
_TYPED_AUTHORITY = re.compile(r"https?://([^/?#]*)", re.I)


def _require_ascii_host(url: str) -> None:
    """Refuse a hop the client would name in characters that are not ASCII.

    R9-IDN-3: `_ascii_url` writes a host that is not ASCII as the network
    rules read it, where the host is a plain name and a port. Any other such
    authority was handed on as it was typed, and what became of it was
    decided further down, after the rules and the resolver had been asked
    about it. Most were refused by the guard for reading two ways, or failed
    where the ``Host`` header is put together (``http.client`` writes it in
    Latin-1). The rest, all within Latin-1, were dialled and named to the
    server in raw bytes no server is called by: a name with an escape, a
    no-break space or a character like ``!`` in it, and a name in ASCII with
    a no-break space beside its port, which ``int`` reads past.

    So such a hop is refused here, before anything is asked or resolved.
    What is judged is the authority the client puts in ``Host``: the host it
    dials, with a user name before it and the port after it, its escapes
    decoded (`urllib.request.Request.host`). ``Request`` refuses some of
    these URLs outright (a bracket around a name, a full-width solidus), so
    the authority is read off the URL as well, where the client would cut
    it, and those are refused here like the rest.

    The message repeats nothing of the URL: the text before an ``@`` may be
    a password.
    """
    typed = _TYPED_AUTHORITY.match(url)
    named = urllib.parse.unquote(typed.group(1)) if typed else ""
    try:
        named += urllib.request.Request(url).host or ""
    except ValueError:
        pass  # the client reads no host out of it; what was typed is judged
    if named.isascii():
        return
    raise UnsupportedURL(
        "this URL's host and port are not written in ASCII, and are not a "
        "plain name and port that could be written as the ASCII name the "
        "network rules read. Nothing was asked or sent. Write the host in "
        "ASCII (an international name in its xn-- form) and the port in "
        "ASCII digits, and send a user name or password in a header, not "
        "before '@'"
    )


def _require_a_hop_as_written(url: str) -> None:
    """Refuse a hop for the way it is written, before anyone is asked.

    R9-CARD-3: the two checks of a hop that look at nothing but its text,
    run before the network rules are asked about it. The guard's reading
    (`_require_one_reading`) ran after them, inside `_guard_url`: a redirect
    to ``http://a@second.example/`` raised the approval card for the host
    the rules read in it and was refused once that was approved, and under
    the allowlist such a URL was answered with the list's refusal for that
    host, which says to ask for it to be approved.

    Item 22: and a third, a host with a ``*`` in it (`_require_one_host`).
    """
    _require_ascii_host(url)  # R9-IDN-3
    host = _dialled_host(url)
    _require_one_reading(url, host)
    _require_one_host(host)  # item 22


def _require_one_host(host: str) -> None:
    """Refuse a hop whose host, as the client dials it, has a ``*`` in it.

    Item 22: a rule for ``web_fetch`` or ``web_download`` is a glob, and the
    approval card offers the host of a call (``rule_target``) as the rule to
    remember. A URL was not refused for a ``*`` in its host:
    ``http://*.example/x`` was a call for the host ``*.example`` and
    ``https://*/x`` one for ``*``, and the domain card and the tool's card
    named that text, so "always allow" saved a rule for every host it
    matches. A request is sent to one host, and such a name stands for many.
    So it is refused here, before anything is asked or resolved, written
    in escapes too (``%2A``: the client reads the host decoded). The
    message repeats nothing of the URL.
    """
    if "*" in host:
        raise UnsupportedURL(
            "this URL's host has a '*' in it, and a request is sent to one "
            "host. Nothing was asked or sent. Name the host itself; a rule "
            "for several hosts is written by a person in Settings -> "
            "Permissions"
        )


#: R7-LEAD-5: an authority every client splits the same way: a name or a
#: bracketed address in ASCII, with a port in digits or none.
_PLAIN_AUTHORITY = re.compile(
    r"https?://(?:[A-Za-z0-9._-]+|\[[0-9A-Fa-f:.]+\])(?::[0-9]*)?(?=[/?#]|\Z)", re.I
)

#: R1-NET-4: (host name, checked addresses) for one guarded hop.
_Pin = tuple[str, tuple[str, ...]]


def _pin_for(url: str, checked: tuple[str, ...] | None) -> _Pin | None:
    """The pin a guarded hop to ``url`` connects with (``None``: no guard ran)."""
    if checked is None:
        return None
    return (_dialled_host(url).lower(), tuple(checked))


def _dial_pinned(
    pin: _Pin, proxied: Any, address: tuple, *args: Any, **kwargs: Any
) -> socket.socket:
    """Dial ``address`` at the addresses the guard checked for its host.

    Through a proxy (``proxied``: urllib sends the request to another host,
    or opens a CONNECT tunnel) the proxy resolves the name, so nothing is
    pinned. A name that did not resolve when it was checked is resolved and
    checked here, once, and that answer is dialled.

    R7-LEAD-3: with no proxy in between, the checked host is the only one
    this connection dials. Any other host used to be taken for a proxy and
    dialled as it was, so wherever the guard and the client read different
    hosts in one URL, the client's went out unchecked.
    """
    host, port = str(address[0]), address[1]
    if proxied:
        return socket.create_connection(address, *args, **kwargs)
    error: OSError | None = None
    for ip in _checked_addresses(pin, host, port):
        try:
            return socket.create_connection((ip, port), *args, **kwargs)
        except OSError as exc:
            error = exc
    raise error or OSError(f"no address to connect to for {host!r}")


def _checked_addresses(pin: _Pin, host: str, port: Any) -> tuple[str, ...]:
    """The addresses a connection to ``host`` itself may dial under ``pin``."""
    if host.lower() != pin[0]:
        raise SSRFBlocked(
            f"refusing to connect to {host!r}: the address check for this "
            f"request was made for {pin[0]!r}"
        )
    if pin[1]:
        return pin[1]
    found = _public_addresses(
        host, socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
    )
    if found is None:
        raise _ssrf_refusal(host)
    return found


def pinned_records(pin: _Pin, host: str, port: int) -> list[tuple[Any, ...]]:
    """``getaddrinfo`` rows for what a connection to ``host`` may dial.

    R9-REV-1: for a client that makes its own sockets (the deadline
    connection the HTTP MCP connector uses). The rows are the addresses
    `guard_url` checked, or, for a name it got no answer for, the answer
    looked up and checked here. Refuses a host the check was not made for.
    """
    rows: list[tuple[Any, ...]] = []
    for ip in _checked_addresses(pin, host, port):
        if ":" in ip:
            family, sockaddr = socket.AF_INET6, (ip, port, 0, 0)
        else:
            family, sockaddr = socket.AF_INET, (ip, port)
        rows.append((family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", sockaddr))
    return rows


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """An HTTP connection that dials the addresses the SSRF guard checked.

    ``proxied``: urllib addressed this connection to a proxy, not to the
    URL's own host (``Request.has_proxy()``).
    """

    def __init__(
        self, *args: Any, pin: _Pin, proxied: bool = False, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._pin = pin
        self._proxied = proxied
        self._create_connection = self._dial  # type: ignore[assignment]

    def _dial(self, address: tuple, *args: Any, **kwargs: Any) -> socket.socket:
        proxied = self._proxied or self._tunnel_host
        return _dial_pinned(self._pin, proxied, address, *args, **kwargs)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """The HTTPS form: the pinned address is dialled, and TLS still gets the
    original host name for SNI and certificate verification."""

    def __init__(
        self, *args: Any, pin: _Pin, proxied: bool = False, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        self._pin = pin
        self._proxied = proxied
        self._create_connection = self._dial  # type: ignore[assignment]

    def _dial(self, address: tuple, *args: Any, **kwargs: Any) -> socket.socket:
        proxied = self._proxied or self._tunnel_host
        return _dial_pinned(self._pin, proxied, address, *args, **kwargs)


class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, pin: _Pin) -> None:
        super().__init__()
        self._pin = pin

    def http_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(
            functools.partial(
                _PinnedHTTPConnection, pin=self._pin, proxied=req.has_proxy()
            ),
            req,
        )


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, pin: _Pin) -> None:
        super().__init__(context=tls_trust.https_context())
        self._pin = pin

    def https_open(self, req: urllib.request.Request) -> Any:
        return self.do_open(
            functools.partial(
                _PinnedHTTPSConnection, pin=self._pin, proxied=req.has_proxy()
            ),
            req,
            context=self._context,
        )


def pinned_handlers(pin: _Pin) -> tuple[Any, Any]:
    """The HTTP and HTTPS handlers with which a urllib opener dials ``pin``.

    R9-REV-1: for a caller that builds its own opener (the endpoint probe).
    """
    return (_PinnedHTTPHandler(pin), _PinnedHTTPSHandler(pin))


class _HTTPOnly(
    urllib.request.FileHandler, urllib.request.FTPHandler, urllib.request.DataHandler
):
    """Stands where urllib's file, FTP and ``data:`` handlers would (R7-LEAD-2).

    ``build_opener`` puts those three into every opener it builds unless it
    is handed a subclass of each. With them, whatever URL reached the opener
    was served: a file of this machine, an FTP server dialled without the
    pin. This refuses all three, so no request built anywhere in this module
    can be answered from anything but HTTP.
    """

    def _refuse(self, req: urllib.request.Request) -> Any:
        raise UnsupportedURL(
            "web requests are made to http:// and https:// URLs only; this "
            f"one is {str(req.type)[:24]!r}"
        )

    file_open = ftp_open = data_open = _refuse


# --------------------------------------------------------------------------- #
#  low-level fetch
# --------------------------------------------------------------------------- #
#: Ceiling on a single response body held in memory. Enforced while reading,
#: not after: a cap applied to an already-allocated body is a description of
#: how big the allocation was, not a bound on it.
MAX_FETCH_BYTES = 32 * 1024 * 1024


class ResponseTooLarge(RuntimeError):
    """A body exceeded the byte ceiling and was abandoned mid-read."""


class ResponseCutShort(RuntimeError):
    """A body ended before the length its response declared."""


def _require_a_whole_body(reader: Any, received: int) -> None:
    """Refuse a body that ended before its ``Content-Length`` (R10-REV-2).

    ``http.client`` hands back what arrived and says nothing when the
    connection closes early ("it might break compatibility", its source
    says), where ``requests`` raised. Every checked request is sent by the
    standard library now (R1-NET-4), so beside ``requests`` a download cut
    in half came back as a success and replaced the file that was there.
    ``length`` is what the response still expected when it ended: ``None``
    where it declared none, or the body is chunked, which the client checks.
    """
    left = getattr(reader, "length", None)
    if isinstance(left, int) and not isinstance(left, bool) and left > 0:
        raise ResponseCutShort(
            f"response ended after {received} bytes; its Content-Length "
            f"declared {received + left}"
        )


class DownloadIntegrityError(ValueError):
    """Downloaded bytes do not match an explicitly selected input declaration."""


class DownloadCancelled(RuntimeError):
    """The owning operation cancelled a download before publication."""


def validate_download_expectation(
    expected_size: int | None, expected_checksum: str | None, limit: int
) -> tuple[str, str] | None:
    """Validate a source declaration before any network or filesystem write."""
    if expected_size is not None:
        if (
            isinstance(expected_size, bool)
            or not isinstance(expected_size, int)
            or expected_size < 0
        ):
            raise DownloadIntegrityError("expected_size must be a nonnegative integer")
        if expected_size > limit:
            raise ResponseTooLarge("declared file size exceeds the download budget")
    if expected_checksum is None:
        return None
    if (
        not isinstance(expected_checksum, str)
        or re.fullmatch(
            r"(?:md5:[0-9a-fA-F]{32}|sha256:[0-9a-fA-F]{64})", expected_checksum
        )
        is None
    ):
        raise DownloadIntegrityError(
            "expected_checksum must be md5:<32 hex> or sha256:<64 hex>"
        )
    algorithm, digest = expected_checksum.split(":", 1)
    return algorithm, digest.lower()


def check_download_cancelled(cancelled: Callable[[], bool] | None) -> None:
    if cancelled is not None and cancelled():
        raise DownloadCancelled("download cancelled before publication")


def _read_capped(reader: Any, limit: int) -> bytes:
    """Read at most ``limit`` bytes, then stop and say so.

    `resp.read()` with no argument is what this replaces. It allocates whatever
    the server chooses to send, which for a capability an agent can point at an
    arbitrary URL is the server deciding how much memory this process uses.
    """
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = reader.read(64 * 1024)
        if not chunk:
            _require_a_whole_body(reader, total)
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            raise ResponseTooLarge(
                f"response exceeds {limit} bytes; aborted after {total}"
            )
        chunks.append(chunk)


def _copy_capped(
    reader: Any,
    writer: BinaryIO,
    limit: int,
    *,
    expected_size: int | None = None,
    expected_checksum: str | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> tuple[int, str]:
    """Stream at most ``limit`` bytes to ``writer`` while hashing them."""

    expectation = validate_download_expectation(expected_size, expected_checksum, limit)
    source_digest = (
        hashlib.new(expectation[0], usedforsecurity=False) if expectation else None
    )
    total = 0
    digest = hashlib.sha256()
    while True:
        check_download_cancelled(cancelled)
        chunk = reader.read(64 * 1024)
        check_download_cancelled(cancelled)
        if not chunk:
            if expected_size is not None and total != expected_size:
                raise DownloadIntegrityError(
                    "download size does not match expected_size"
                )
            if expectation and source_digest is not None:
                if source_digest.hexdigest() != expectation[1]:
                    raise DownloadIntegrityError(
                        "download checksum does not match source declaration"
                    )
            _require_a_whole_body(reader, total)
            return total, digest.hexdigest()
        total += len(chunk)
        if total > limit:
            raise ResponseTooLarge(
                f"response exceeds {limit} bytes; aborted after {total}"
            )
        if expected_size is not None and total > expected_size:
            raise DownloadIntegrityError("download exceeds expected_size")
        writer.write(chunk)
        digest.update(chunk)
        if source_digest is not None:
            source_digest.update(chunk)


def _hash_capped(reader: Any, limit: int) -> tuple[int, str]:
    """Hash at most ``limit`` bytes without accumulating them in memory."""

    total = 0
    digest = hashlib.sha256()
    while True:
        chunk = reader.read(64 * 1024)
        if not chunk:
            return total, digest.hexdigest()
        total += len(chunk)
        if total > limit:
            raise ResponseTooLarge(
                f"response exceeds {limit} bytes; aborted after {total}"
            )
        digest.update(chunk)


def _path_matches_regular_inode(path: pathlib.Path, expected: os.stat_result) -> bool:
    try:
        current = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(current.st_mode) and os.path.samestat(expected, current)


#: Hosts that publish a request rate, as (requests, per seconds). NCBI
#: E-utilities allow three a second without an API key; a fourth in the same
#: second is answered 429, which is what four parallel `web_fetch` calls got.
HOST_RATE_LIMITS: dict[str, tuple[int, float]] = {
    "eutils.ncbi.nlm.nih.gov": (3, 1.0),
}

#: One automatic retry after a 429, waiting what the server asked for. A
#: `Retry-After` longer than this is not waited out: the caller gets the 429.
RETRY_AFTER_DEFAULT_S = 1.0
RETRY_AFTER_MAX_S = 10.0


class HostThrottle:
    """Space out request starts to the hosts in `HOST_RATE_LIMITS`.

    Each caller reserves the next free start time under the lock and sleeps
    outside it, so parallel fetches queue behind one another instead of all
    waking at once. The clock and the sleep are injectable; nothing here
    touches a host that publishes no limit.
    """

    def __init__(
        self,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.clock = clock
        self.sleep = sleep
        self._lock = threading.Lock()
        self._starts: dict[str, collections.deque[float]] = {}

    def wait(self, url: str) -> float:
        """Block until ``url``'s host may be asked again; returns the wait."""
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        limit = HOST_RATE_LIMITS.get(host)
        if limit is None:
            return 0.0
        count, window = limit
        with self._lock:
            starts = self._starts.setdefault(host, collections.deque(maxlen=count))
            now = self.clock()
            # Full window: the oldest of the last `count` starts frees a slot
            # one window after it began.
            start = now if len(starts) < count else max(now, starts[0] + window)
            starts.append(start)
        delay = start - now
        if delay > 0:
            self.sleep(delay)
        return max(delay, 0.0)


_throttle = HostThrottle()


def _retry_after_429(status: int, headers: Any, retried: bool) -> float | None:
    """Seconds to wait before the one retry a 429 gets, or ``None`` for none."""
    if status != 429 or retried:
        return None
    from openai4s.llm.models import parse_retry_after

    try:
        asked = parse_retry_after((headers or {}).get("Retry-After"))
    except Exception:  # noqa: BLE001 - an unreadable header is an absent one
        asked = None
    wait = RETRY_AFTER_DEFAULT_S if asked is None else asked
    return wait if wait <= RETRY_AFTER_MAX_S else None


def _require_headers_of_one_line(headers: dict) -> None:
    """Refuse a request header written over more than one line (R10-REV-5).

    ``user_agent`` is the caller's text. ``http.client`` sends a line break
    that a space or a tab follows as it stands, the old way of folding a
    header, and what stood after it went out as a line of its own:
    ``agent\\r\\n\\tX-Injected: 1``. ``requests`` refused any line break, and
    carried these requests until every checked one went to the standard
    library (R1-NET-4). The same fold in ``Host`` is refused where the port
    is read (R9-PORT-1).
    """
    for name, value in headers.items():
        if any(ch in f"{name}{value}" for ch in "\r\n"):
            raise ValueError(
                f"the request header {str(name)[:40]!r} holds a line break; "
                "a header is one line"
            )


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Surface a 3xx as an HTTPError instead of quietly following it.

    `urllib.request.urlopen` follows redirects inside the stdlib, so a caller
    that means to inspect every hop never sees the intermediate ones. That is
    exactly what `_http_get` and `web_probe` both need to prevent, so the
    handler lives here rather than being defined twice.
    """

    def redirect_request(self, *_args, **_kwargs):  # noqa: ANN002, ANN003
        return None


class ProxyUnsupported(RuntimeError):
    """The proxy configured for a request is one this client cannot speak."""


def _proxy_variable(kind: str, value: str) -> str:
    """The environment variable that set ``kind``'s proxy (lowercase wins, as
    in urllib)."""
    for name in (f"{kind}_proxy", f"{kind.upper()}_PROXY"):
        if os.environ.get(name) == value:
            return name
    return f"{kind.upper()}_PROXY"


class _ProxyHandler(urllib.request.ProxyHandler):
    """urllib's proxy selection, with what it silently got wrong put right.

    R1-NET-10: urllib reads ``HTTP_PROXY`` / ``HTTPS_PROXY`` and ignores
    ``ALL_PROXY``, so a fetch the user meant to send through a proxy went
    out directly. ``ALL_PROXY`` now carries a scheme with no proxy of its
    own, as it does for curl and ``requests``. urllib cannot speak SOCKS: a
    ``socks5://`` proxy got an HTTP ``CONNECT`` (answered by nothing) or
    "unknown url type". A request a SOCKS proxy would carry is refused
    instead, naming the variable. The proxy URL is not repeated: it may
    hold a password.
    """

    def __init__(self) -> None:
        proxies = urllib.request.getproxies()
        self._sources = {kind: kind for kind in proxies}
        fallback = proxies.get("all")
        for scheme in ("http", "https"):
            if fallback and scheme not in proxies:
                proxies[scheme] = fallback
                self._sources[scheme] = "all"
        super().__init__(proxies)

    def proxy_open(self, req: urllib.request.Request, proxy: str, type: str) -> Any:
        scheme = proxy.split("://", 1)[0].lower() if "://" in proxy else "http"
        if scheme not in ("http", "https") and not (
            req.host and urllib.request.proxy_bypass(req.host)
        ):
            kind = self._sources.get(type, type)
            variable = _proxy_variable(kind, proxy)
            raise ProxyUnsupported(
                f"{variable} names a {scheme}:// proxy, which web_fetch, "
                "web_download and web_search cannot use (they speak HTTP "
                f"proxies only): set {variable} to an http:// proxy, or add "
                f"{req.host} to NO_PROXY to reach it directly."
            )
        return super().proxy_open(req, proxy, type)


#: R1-NET-4: the pin of the guarded request being opened (see `_pinned`).
_PIN: contextvars.ContextVar[_Pin | None] = contextvars.ContextVar(
    "openai4s_fetch_pin", default=None
)


@contextlib.contextmanager
def _pinned(pin: _Pin | None) -> Iterator[None]:
    """Open requests in this block at ``pin``'s checked addresses."""
    token = _PIN.set(pin)
    try:
        yield
    finally:
        _PIN.reset(token)


def _no_redirect_opener() -> urllib.request.OpenerDirector:
    """Build the opener per call rather than once at import.

    Reusing a module-level opener looks like the obvious optimisation and it is
    the wrong trade twice over: assembling a handler chain is nothing next to
    an HTTP request, and an opener created at import time cannot be replaced by
    a test that patches `urllib.request.build_opener` -- which is exactly how
    `web_probe`'s own test drives this code.

    R1-NET-4: inside `_pinned(pin)` (a pin from `_guard_url`) the connection
    dials the addresses that were checked instead of resolving the name again.
    """
    pin = _PIN.get()
    if pin is None:
        return urllib.request.build_opener(
            _NoRedirect, _ProxyHandler(), tls_trust.https_handler(), _HTTPOnly
        )
    return urllib.request.build_opener(
        _NoRedirect,
        _ProxyHandler(),
        _PinnedHTTPHandler(pin),
        _PinnedHTTPSHandler(pin),
        _HTTPOnly,
    )


def _would_go_out(url: str, headers: dict | None = None) -> bool:
    """Whether the network switch and the egress allowlist let ``url`` go out.

    H-60: nobody is asked for a contact address for a request that is about
    to be refused anyway. R10-REV-5: a request whose caller's ``headers``
    hold a line break is one (`_require_headers_of_one_line`).
    """
    if not network_allowed():
        return False
    try:
        _require_headers_of_one_line(headers or {})
    except ValueError:  # refused here, refused again when sent
        return False
    from openai4s import egress

    try:
        egress.check_url(url)
    except Exception:  # noqa: BLE001 - refused here, refused again when sent
        return False
    return True


#: The 3xx codes a redirect-following client would act on. 304 is deliberately
#: absent -- it is a cache answer, not a redirect, and has no Location.
_REDIRECT_CODES = frozenset({301, 302, 303, 307, 308})

#: R1-NET-8: left as written when a URL is made fit for a request line: the
#: reserved characters, and ``%`` so an existing escape is not encoded twice.
_URL_KEEP = "%/:?#[]@!$&'()*+,;=~"

#: R10-REV-6: what a URL in ASCII is rewritten for: a space, and the other
#: characters RFC 3986 gives a URL no use for. ``requests`` wrote each as its
#: escape before it sent a request, and urllib sends a URL as it is. So where
#: ``requests`` is installed these went out escaped, until every checked
#: request moved to urllib (R1-NET-4) and they went out raw: to a server that
#: answers 400 for one (Tomcat does), a URL that was fetched and then was not.
#: An old DOI is written with two of them (``...35:4<425::AID-JBM3>3.0.CO;2-G``).
_NEVER_IN_A_URL = frozenset(' "<>\\^`{|}')


#: R9-IDN-1: the port an authority ends with, in the digits every client reads.
_PORT_AT_THE_END = re.compile(r":[0-9]*\Z")
#: What a host name is written with once it is in ASCII (`_PLAIN_AUTHORITY`).
_PLAIN_NAME = re.compile(r"[a-z0-9._-]+")
#: R9-IDN-2: the escape of one byte of a character that is not ASCII.
_ESCAPED_HIGH_BYTE = re.compile(r"%[89A-Fa-f][0-9A-Fa-f]")


def _escapes_as_text(authority: str) -> str:
    """``authority`` with escapes that spell text in UTF-8 read as that text.

    R9-IDN-2: urllib decodes an authority's escapes before it dials, and the
    rules read them decoded (R7-REV-1), so ``b%C3%BCcher.example`` is the
    host ``bücher.example`` to both, and went out as that host did before
    R9-IDN-1: named in raw bytes, or not at all. A redirect arrives in this
    form: a ``Location`` in raw UTF-8 is escaped when it is read
    (`_redirect_target`), and a server may send the escapes itself.

    Only where every escape is a byte of a character outside ASCII and the
    bytes are UTF-8. An escaped colon, slash, at-sign, letter or percent
    sign is left where it stands, and so is the rest of that authority: how
    such a one reads is the guard's question (R7-LEAD-3), not answered here.
    Nor is text ``urlsplit`` refuses as an authority in characters: one
    with a compatibility form of a colon, a slash or a question mark in it,
    which the codec spells into a name and another reader may cut at. So
    an authority in escapes is rewritten where the same authority in its
    characters is, and nowhere else.
    """
    if "%" not in authority or "%" in _ESCAPED_HIGH_BYTE.sub("", authority):
        return authority
    try:
        text = urllib.parse.unquote(authority, errors="strict")
        urllib.parse.urlsplit("//" + text)
    except ValueError:  # not UTF-8 (`UnicodeDecodeError`), or refused
        return authority
    return text


def _ascii_authority(url: str, authority: str) -> str:
    """``authority`` with a host that is not ASCII written as the rules read it.

    R9-IDN-1: urllib sends a host as the URL writes it, and ``http.client``
    puts the ``Host`` header together in Latin-1 before it connects. A name
    with a character outside Latin-1 raised ``UnicodeEncodeError`` and
    nothing was dialled; one within Latin-1 was dialled and named in raw
    bytes no server is called. ``requests`` spells such a name itself, and
    carried these hops until R1-NET-4 moved every guarded hop to urllib.

    The name written here is ``egress.domain_of(url)``: what the approval
    card shows and a rule is stored with, so the resolver, ``Host`` and TLS
    are given the name that was checked. That is IDNA 2003 on the name in
    lower case; a sharp s is ``ss``, where ``requests`` dialled the 2008
    name.

    Rewritten only where nothing is left to read two ways: the name comes
    out in the characters of `_PLAIN_AUTHORITY`, and it is what the codec
    makes of the host in lower case with a dot at its end dropped, which is
    the name a resolver is asked for. A ``user@``, an escape that is not a
    byte of such a character (`_escapes_as_text`), a bracket, a port that is
    not ASCII digits, a space, or more dots at the end than one fail one of
    the two, and the authority is left as it was written. A hop whose host
    is left so is not requested (`_require_ascii_host`, R9-IDN-3).
    """
    text = _escapes_as_text(authority)
    if text.isascii():
        return authority
    port = _PORT_AT_THE_END.search(text)
    host = text[: port.start()] if port else text
    from openai4s import egress

    if len(host) > egress.LONGEST_HOST_NAME:
        # R10-REV-1: longer than a name can be. Left as written, and refused
        # for it (`_require_ascii_host`), before the codec is handed it.
        return authority
    name = egress.domain_of(url)
    try:
        asked = host.lower().encode("idna").decode("ascii")
    except UnicodeError:
        return authority
    if not _PLAIN_NAME.fullmatch(name) or asked.rstrip(".") != name:
        return authority
    return name + (port.group() if port else "")


def _ascii_url(url: str) -> str:
    """``url`` with what a request cannot carry written in ASCII.

    ``http.client`` refuses a space and any non-ASCII character in a request
    target, so ``https://zh.wikipedia.org/wiki/蛋白质`` or a query with a
    space failed (``UnicodeEncodeError`` / ``InvalidURL``) before any request
    was made (R1-NET-8). Encoded the way an address bar does it: UTF-8, with
    existing escapes and reserved characters left as written. A host that is
    not ASCII is written as the network rules read it (`_ascii_authority`,
    R9-IDN-1), whether the URL holds its characters or their escapes
    (R9-IDN-2).

    A URL that is already ASCII, with no space and none of the other
    characters a URL has no use for (`_NEVER_IN_A_URL`, R10-REV-6), is
    returned as it is where its host is not rewritten: its scheme in the case
    it was typed in, a ``?`` or a ``#`` with nothing after it, and a tab or a
    line break, with which it is then refused. A ``%`` that begins no escape
    is left as typed too. Any other URL is put together again from the
    parts ``urlsplit`` reads in it, and more than its host or the escaped
    character changes: the scheme is in lower case, a tab or a line break is
    gone wherever it stood, and a ``?`` or a ``#`` with nothing after it is
    dropped. The port is kept as written.
    """
    url = url.strip()
    as_it_is = url.isascii() and _NEVER_IN_A_URL.isdisjoint(url)
    if as_it_is and "%" not in url:
        return url
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return url  # the request fails naming the URL as it was written
    authority = _ascii_authority(url, parts.netloc)
    if as_it_is:
        if authority == parts.netloc:
            return url
        return urllib.parse.urlunsplit(parts._replace(netloc=authority))
    return urllib.parse.urlunsplit(
        (
            parts.scheme,
            authority,
            urllib.parse.quote(parts.path, safe=_URL_KEEP),
            urllib.parse.quote(parts.query, safe=_URL_KEEP),
            urllib.parse.quote(parts.fragment, safe=_URL_KEEP),
        )
    )


def _with_scheme(url: str) -> str:
    """``url`` as the web tools read it: text that does not begin ``http://``
    or ``https://`` is a host's name, asked for over https."""
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    return url


def first_request(url: str) -> str:
    """The URL a fetch, a probe or a download of ``url`` asks for first.

    R9-CARD-1: for whoever decides about a request before it is made. The
    Host's approval card worked out the host of a call with a reading of its
    own, in which text before ``://`` was a scheme: ``evil.example://pypi.org/``
    was a listed host to the card and ``https://evil.example//pypi.org/`` to
    the tools, and was requested with no card. This is the tools' reading:
    the scheme rule the three of them apply (`_with_scheme`) and the rewrite
    every first hop gets (`_ascii_url`). The guard lets a hop out only where
    the rules read the host that is dialled (`_require_one_reading`), so the
    host read in this URL is the one a request goes to.
    """
    url = _with_scheme(url)
    try:
        return _ascii_url(url)
    except ValueError:
        # A lone surrogate, which no request is made for: read as typed.
        return url


def refuse_as_written(url: str) -> None:
    """Refuse ``url`` where no request is made for it, whatever is decided.

    R9-CARD-2: for whoever asks a user about a request before it is made. A
    fetch, a probe and a download refuse some URLs for the way they are
    written, before a rule or an address is looked at: an authority that is
    not ASCII and could not be rewritten (`_require_ascii_host`), and a host
    the client and the rules read two ways, or neither reads, or that is
    written as numbers (`_require_one_reading`). The Host raised its approval
    card first, so a user was asked to let a request go to the host the rules
    read in such a URL -- ``xn--bcher-kva.example`` for that name with a
    no-break space after it -- and the request was then refused.

    This raises what the tools raise for the first URL of a request, in their
    order: a ``ValueError`` of the codec's where the URL cannot be written at
    all (a lone surrogate in its path), `UnsupportedURL`, or `SSRFBlocked`.
    It returns for every URL they go on to ask the rules about.
    """
    _require_a_hop_as_written(_ascii_url(_with_scheme(url)))


#: The port a URL names no port for.
_OWN_PORT = {"http": 80, "https": 443}


def rule_target(url: str) -> str:
    """The text a rule for a fetch or a download is asked about for ``url``.

    R9-RULE-1: the host the request goes to. The text was cut out of the URL
    as it was typed, what follows a lower-case ``http://`` or ``https://``
    (and a ``www.``) up to the first slash, and the request reads a URL
    another way. A deny of ``plain.example`` let the host through written
    with ``:443``, in capitals, with a dot after it, with ``?x`` and no
    slash, or with an escaped letter. After ``HTTPS://`` the text was
    ``HTTPS:``, which was the target on the approval card: an "always allow"
    stored it, and the rule allowed every URL written that way.

    Now it is the host of the first request (`first_request`) as the network
    rules read it (``egress.domain_of``), which the guard holds to be the
    one dialled: in lower case and in ASCII. Without a ``www.`` before it,
    as the text was: a rule for a site is one for both names. With the port
    where that is not the scheme's own, so a rule for one service of a host
    is not one for another.

    A URL no request is made for (`refuse_as_written`) names no such host,
    and is asked about under the text it was.
    """
    return _rule_texts(url)[0]


def also_asked(url: str) -> tuple[str, ...]:
    """What a deny or an ask for a fetch of ``url`` is asked about besides
    its target (`rule_target`).

    R9-RULE-3: a deny or an ask asked about the target alone was narrower
    than it had been. The target holds no ``www.``, so ``*.plain.example``
    let ``http://WWW.plain.example/`` through, which it denied before, and
    ``https://www.plain.example/``, which it never denied. And a deny an
    earlier build stored from the card of a URL holds the text that build
    asked by: ``pl%61in.example``, ``plain.example?x``, ``HTTP:``, or one
    with a pattern in its port (``plain.example:4*`` for ``:443``). None of
    those is the host's name in any spelling, and each stopped denying the
    URL it was stored for.

    So such a rule is asked about two more texts: the host with the ``www.``
    the request names, and the text the rule was asked by before. Whatever
    it matched then it matches now. An allow is asked about neither: it
    answers for the text it holds.
    """
    return tuple(text for text in _rule_texts(url)[1:] if text)


def _rule_texts(url: str) -> tuple[str, ...]:
    """The target of a rule for ``url``, then the other texts of `also_asked`."""
    typed = re.sub(r"^https?://(www\.)?", "", url or "").split("/")[0]
    try:
        refuse_as_written(url)
        first = first_request(url)
        port = _port_as_written(first)
        scheme = urllib.parse.urlsplit(first).scheme
    except (ValueError, SSRFBlocked):
        return (typed,)
    from openai4s import egress

    # A host: a URL the rules read none in is refused as written.
    host = egress.domain_of(first)
    named = [host[4:], host] if host.startswith("www.") else [host]
    if port is not None and port != _OWN_PORT.get(scheme):
        named = [
            f"[{name}]:{port}" if ":" in name else f"{name}:{port}" for name in named
        ]
    return tuple(dict.fromkeys([*named, typed]))


def _redirect_target(base: str, location: str) -> str:
    """Where a ``Location`` header points, as a URL the next hop can request.

    The HTTP clients hand header bytes back as Latin-1, so a server that puts
    raw UTF-8 in ``Location`` is read back as the bytes it sent and those are
    percent-encoded (R1-NET-8); text that is not Latin-1 is already decoded.
    An ASCII location without a space is joined as it was sent.

    R9-IDN-2: a host those escapes spell, or the server's own do, is then
    written as a first URL's is (`_ascii_url`), so the hop is checked, dialled
    and named under the one name the rules read. Left in escapes, the hop
    went out as such a host did before R9-IDN-1.
    """
    location = location.strip()
    if location.isascii() and " " not in location:
        return _ascii_url(urllib.parse.urljoin(base, location))
    try:
        raw = location.encode("latin-1")
    except UnicodeEncodeError:
        raw = location.encode("utf-8")
    return _ascii_url(
        urllib.parse.urljoin(base, urllib.parse.quote(raw, safe=_URL_KEEP))
    )


@contextlib.contextmanager
def _open_http_response(
    url: str,
    *,
    timeout: float = 30.0,
    headers: dict | None = None,
    method: str = "GET",
    _max_redirects: int = 5,
) -> Iterator[tuple[Any, str, str]]:
    """Open one guarded response and keep it live for the caller to consume.

    G-96: a scholarly API that asks for a contact address (NCBI E-utilities,
    Crossref, OpenAlex, Europe PMC) gets the one saved on Settings -> Network,
    added on the wire only. The final URL handed back and a failure's message
    never carry it, since both reach the transcript and the model provider.
    H-60: with none saved, the session's user is asked once (provide or skip)
    before the first such request that would actually go out.
    """
    from openai4s import network_prefs

    contact = network_prefs.contact_email()
    if not contact:
        # R9-IDN-4: asked about the URL as it is written for the request,
        # which is the one a saved address is added to. A host typed out of
        # ASCII (full-width letters, an input method's stop) is requested
        # under its ASCII name (R9-IDN-1), and as it was typed it named no
        # service that takes a contact address: nobody was asked.
        written = _ascii_url(url)
        if network_prefs.asks_for_contact(written) and _would_go_out(written, headers):
            contact = network_prefs.prompt_for_contact()
    try:
        with _open_guarded_response(
            url,
            timeout=timeout,
            headers=headers,
            method=method,
            _max_redirects=_max_redirects,
            _contact=contact,
        ) as opened:
            yield opened
    except Exception as exc:
        network_prefs.scrub_exception(exc, contact)
        raise


#: G-94: headers the daemon adds to a request only while it is addressed to
#: one exact HTTPS host (a saved API key for that host's API). Set around a
#: call with `bound_headers`; never part of what a fetch returns.
_BOUND_HEADERS: contextvars.ContextVar[dict[str, dict[str, str]] | None] = (
    contextvars.ContextVar("openai4s_bound_headers", default=None)
)


@contextlib.contextmanager
def bound_headers(table: dict[str, dict[str, str]] | None) -> Iterator[None]:
    """Add ``table[host]`` to every hop of a guarded request to exactly ``host``.

    A redirect to any other host (or to plain http) goes without them, so a
    key is only ever sent where it was saved for.
    """
    token = _BOUND_HEADERS.set(
        {str(h).lower(): dict(v) for h, v in (table or {}).items()} or None
    )
    try:
        yield
    finally:
        _BOUND_HEADERS.reset(token)


def _hop_headers(base: dict, url: str) -> dict:
    table = _BOUND_HEADERS.get()
    if not table:
        return base
    parts = urllib.parse.urlsplit(url)
    if parts.scheme.lower() != "https":
        return base
    extra = table.get((parts.hostname or "").lower())
    return {**base, **extra} if extra else base


@contextlib.contextmanager
def _open_guarded_response(
    url: str,
    *,
    timeout: float = 30.0,
    headers: dict | None = None,
    method: str = "GET",
    _max_redirects: int = 5,
    _contact: str = "",
) -> Iterator[tuple[Any, str, str]]:
    """Open one guarded response and keep it live for the caller to consume.

    Redirects are followed manually so the SSRF and egress guards apply to every
    hop. The response is always closed when the caller finishes or raises.
    """
    from openai4s.network_prefs import strip_contact, with_contact

    _require_network()
    method = str(method or "GET").upper()
    if method not in ("GET", "HEAD"):
        raise ValueError(f"unsupported method {method!r}; expected GET or HEAD")
    # identity: `requests` would otherwise ask for gzip and the caller reads
    # the undecoded `response.raw`. http.client already sends identity.
    hdrs = {"User-Agent": _UA, "Accept": "*/*", "Accept-Encoding": "identity"}
    if headers:
        hdrs.update(headers)
    _require_headers_of_one_line(hdrs)
    try:
        import requests  # type: ignore
    except ImportError:
        requests = None  # type: ignore

    cur = _ascii_url(url)
    from openai4s import egress

    # R1-NET-3: a redirect hop is decided by the rule the first request was
    # (under `ask`, the same card); the first host was decided by the caller.
    decided = {egress.domain_of(url)}
    redirected = False
    # The one 429 retry is not a redirect and does not spend a hop.
    retried = False
    hops = 0
    while hops <= _max_redirects:
        # R7-LEAD-2: before anything is asked, resolved or opened for the hop.
        _require_http(cur)
        # R9-IDN-3, R9-CARD-3: nor a hop refused for the way it is written.
        _require_a_hop_as_written(cur)
        if redirected:
            # Asked here, after the redirect's own response is closed.
            egress.check_redirect_hop(cur, decided)
            redirected = False
        else:
            egress.check_url(cur)
        pin = _pin_for(cur, _guard_url(cur))
        _throttle.wait(cur)
        # R1-NET-4: `requests` resolves the name again on its own, so a hop
        # the guard checked goes through the stdlib branch, which dials the
        # checked address.
        # R7-LEAD-5: and it reads a URL its own way. urllib3 ends an
        # authority at a backslash, keeps most escapes in a host, and
        # encodes an international name by IDNA 2008; the rules and the
        # check above read the host urllib dials. So `requests` carries a
        # hop only where every client reads one host in it.
        if requests is not None and pin is None and _PLAIN_AUTHORITY.match(cur):
            response = requests.request(
                method,
                with_contact(cur, _contact),
                headers=_hop_headers(hdrs, cur),
                timeout=timeout,
                allow_redirects=False,
                stream=True,
            )
            try:
                if response.is_redirect and response.headers.get("Location"):
                    cur = _redirect_target(cur, response.headers["Location"])
                    hops += 1
                    redirected = True
                    continue
                status_code = int(response.status_code)
                wait = _retry_after_429(status_code, response.headers, retried)
                if wait is not None:
                    retried = True
                    _throttle.sleep(wait)
                    continue
                if not 200 <= status_code < 300:
                    response.raise_for_status()
                    raise RuntimeError(f"HTTP request failed with status {status_code}")
                yield (
                    response.raw,
                    strip_contact(response.url, _contact),
                    response.headers.get("Content-Type", ""),
                )
                return
            finally:
                response.close()
        req = urllib.request.Request(
            with_contact(cur, _contact), headers=_hop_headers(hdrs, cur), method=method
        )
        try:
            # NOT `urlopen`. The stdlib opener follows redirects internally, so
            # every hop would not pass through the guards above.
            with _pinned(pin):
                response = _no_redirect_opener().open(
                    req, timeout=timeout
                )  # noqa: S310
        except urllib.error.HTTPError as error:
            location = (error.headers or {}).get("Location") if error.headers else None
            if error.code in _REDIRECT_CODES and location:
                error.close()
                cur = _redirect_target(cur, location)
                hops += 1
                redirected = True
                continue
            wait = _retry_after_429(error.code, error.headers, retried)
            if wait is not None:
                error.close()
                retried = True
                _throttle.sleep(wait)
                continue
            raise
        except urllib.error.URLError as error:
            # "unable to get local issuer certificate" names neither the host
            # nor a remedy; say both.
            untrusted = tls_trust.untrusted_certificate(error, cur)
            if untrusted is None:
                raise
            raise untrusted from error
        with response:
            yield (
                response,
                strip_contact(response.geturl(), _contact),
                response.headers.get("Content-Type", ""),
            )
            return
    raise RuntimeError("too many redirects")


def _http_get(
    url: str,
    *,
    timeout: float = 30.0,
    headers: dict | None = None,
    method: str = "GET",
    max_bytes: int | None = None,
    _max_redirects: int = 5,
) -> tuple[bytes, str, str]:
    """Fetch a URL, following redirects MANUALLY so the SSRF guard is applied to
    every hop (a public URL can 30x-redirect to a metadata/loopback target).

    ``method`` may be GET or HEAD. HEAD exists so a caller can ask whether a
    resource is there without downloading it -- a DOI existence probe was the
    reason three bundled skills reached for raw ``urllib`` instead of this
    function, and so bypassed the egress allowlist and this guard entirely.
    It goes through exactly the same per-hop checks; a HEAD is a request.

    Returns (body_bytes, final_url, content_type). For HEAD the body is empty.
    """
    method = str(method or "GET").upper()
    limit = MAX_FETCH_BYTES if max_bytes is None else int(max_bytes)
    with _open_http_response(
        url,
        timeout=timeout,
        headers=headers,
        method=method,
        _max_redirects=_max_redirects,
    ) as (reader, final_url, content_type):
        body = b"" if method == "HEAD" else _read_capped(reader, limit)
        return body, final_url, content_type


def fetch_json(
    url: str,
    *,
    timeout: float = 10.0,
    max_bytes: int = 4 * 1024 * 1024,
) -> dict:
    """Fetch a URL and return its body as a JSON object.

    Public because the updater needs a JSON read and must not open its own
    socket to get one: `tests/test_egress_surface.py` freezes the set of
    modules that may name an outbound primitive, and `_open_http_response` is
    the only path in the tree that follows redirects *manually* so the egress
    allowlist and the SSRF guard apply to every hop. Both of the updater's
    sources redirect, so a client that follows redirects internally checks the
    first hop and trusts the rest.

    Deliberately thin. A non-2xx answer is whatever `_open_http_response`
    raises for it (``urllib.error.HTTPError``, or ``requests``' own error when
    that path is taken) rather than a status in the return value, because a
    caller that has to remember to check a status code is a caller that will
    parse an error page as data. A body that is not a JSON *object* raises
    ``ValueError``, for the same reason: a top-level list or string reaching
    code that expects a mapping fails later and further away.
    """
    body, _final_url, _ctype = _http_get(url, timeout=timeout, max_bytes=max_bytes)
    document = json.loads(body.decode("utf-8"))
    if not isinstance(document, dict):
        raise ValueError(
            f"expected a JSON object from {url!r}, got {type(document).__name__}"
        )
    return document


# --------------------------------------------------------------------------- #
#  HTML -> text / markdown
# --------------------------------------------------------------------------- #
def _html_to_markdown(html_text: str) -> str:
    """Best-effort HTML → markdown. Uses BeautifulSoup when available; otherwise
    a compact regex stripper."""
    try:
        from bs4 import BeautifulSoup, NavigableString  # type: ignore
    except ImportError:
        return _strip_tags(html_text)

    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(
        [
            "script",
            "style",
            "noscript",
            "svg",
            "head",
            "nav",
            "footer",
            "form",
            "iframe",
        ]
    ):
        tag.decompose()

    parts: list[str] = []

    # Tags whose presence among a container's descendants means the container is
    # structural (recurse so those blocks format themselves) rather than a leaf
    # holding inline prose (emit its whole text).
    structural = [
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "p",
        "li",
        "pre",
        "blockquote",
        "ul",
        "ol",
        "table",
        "section",
        "article",
    ]

    def _walk(node) -> None:
        name = getattr(node, "name", None)
        if name is None:
            return
        if name in ("h1", "h2", "h3", "h4", "h5", "h6"):
            level = int(name[1])
            parts.append("\n" + "#" * level + " " + node.get_text(" ", strip=True))
        elif name in ("p", "blockquote"):
            txt = node.get_text(" ", strip=True)
            if txt:
                parts.append("\n" + txt)
        elif name == "li":
            txt = node.get_text(" ", strip=True)
            if txt:
                parts.append("- " + txt)
        elif name in ("pre", "code"):
            txt = node.get_text("\n", strip=True)
            if txt:
                parts.append("\n```\n" + txt + "\n```")
        elif name in ("section", "article", "div", "span", "a", "td", "th", "dd", "dt"):
            # Containers/inline wrappers. If they enclose block-level content,
            # recurse so those blocks format themselves; otherwise emit the whole
            # node as one paragraph so bare text and <a> children aren't dropped
            # (e.g. the arXiv abstract <blockquote> text and <div class=authors>
            # author links, which the old code silently discarded).
            if node.find(structural) is not None:
                for child in node.children:
                    if isinstance(child, NavigableString):
                        stray = str(child).strip()
                        if stray:
                            parts.append("\n" + stray)
                    else:
                        _walk(child)
            else:
                txt = node.get_text(" ", strip=True)
                if txt:
                    parts.append("\n" + txt)
        else:
            for child in getattr(node, "children", []):
                _walk(child)

    body = soup.body or soup
    for child in getattr(body, "children", []):
        _walk(child)
    text = "\n".join(p for p in parts if p.strip())
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:  # some pages nest oddly — fall back to a flat get_text
        text = soup.get_text("\n", strip=True)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text


def _strip_tags(html_text: str) -> str:
    text = re.sub(r"(?is)<(script|style|head|nav|footer|form).*?</\1>", " ", html_text)
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    text = _html.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n\s*\n+", "\n\n", text)
    return text.strip()


def content_window(content: str, *, offset: int = 0, max_chars: int = 20000) -> dict:
    """One part of a fetched document, and how to ask for the next one.

    CLI-3: a PMC full text came back exactly 20,000 characters with only
    ``truncated: True``; the model searched it for "Tm", found nothing, and
    changed course. A cut document now says where it was cut, of how much,
    and the ``offset`` that reads on.
    """

    total = len(content)
    start = min(max(0, int(offset or 0)), total)
    # At least one character a page: with 0 or less, `next_offset` named the
    # offset just read, and reading on from it never ended.
    end = min(total, start + max(1, int(max_chars)))
    window: dict = {
        "truncated": end < total,
        "content": content[start:end],
        "total_chars": total,
    }
    if start:
        window["offset"] = start
    if end < total:
        window["next_offset"] = end
        window["note"] = (
            f"truncated at {end} of {total} chars; "
            f"call web_fetch again with offset={end} for the rest"
        )
    return window


#: G-77: the largest JSON body ``web_fetch`` parses and returns whole under
#: ``json``. Bytes, not characters, because the parsed value crosses the
#: kernel's host_response frame, whose cap is bytes; at 6 bytes per escaped
#: character in the worst case this stays well inside it.
MAX_JSON_BYTES = 2_000_000


def _json_view(body: bytes, raw: str) -> dict:
    """``{"json": value}`` for a JSON body that parses, else ``{"json_error"}``.

    Over ``MAX_JSON_BYTES`` the body is not parsed, and the error says how to
    get it instead: the text view in pages, or a download parsed in a cell.
    """

    if len(body) > MAX_JSON_BYTES:
        return {
            "json_error": (
                f"the JSON body is {len(body):,} bytes, over the "
                f"{MAX_JSON_BYTES:,}-byte limit for a parsed `json` value. Read "
                "the text in pages with offset=<next_offset>, or save it with "
                "host.web_download(url, path) and json.load() it in a cell."
            )
        }
    try:
        return {"json": json.loads(raw)}
    except ValueError as error:
        return {
            "json_error": (
                f"the body is not valid JSON ({error}); `content` holds it as text."
            )
        }


def web_fetch(
    url: str,
    fmt: str = "markdown",
    timeout: float = 30.0,
    max_chars: int = 20000,
    *,
    method: str = "GET",
    user_agent: str | None = None,
    offset: int = 0,
) -> dict:
    """Fetch a URL and return its content. fmt ∈ {markdown, text, html, json}.

    ``method="HEAD"`` asks only whether the resource is there, and returns no
    ``content``. ``user_agent`` overrides the default one for services that
    require a contactable identity -- Crossref and OpenAlex serve their "polite
    pool" only to callers who send one, and without these two options three
    bundled skills used raw ``urllib`` instead, which meant their requests were
    subject to neither the egress allowlist nor the SSRF guard.

    ``content`` is at most ``max_chars`` characters starting at ``offset`` in
    the converted document (``content_window``); a cut one carries
    ``next_offset`` and a one-line ``note`` saying how to read on.

    A JSON response (``fmt="json"`` or a JSON content type) is also returned
    parsed, whole, under ``json`` when it is at most ``MAX_JSON_BYTES``;
    otherwise ``json_error`` says why not and how to get it. Its ``content``
    is the body as sent, never re-indented.
    """
    url = _with_scheme(url)
    if str(method or "GET").upper() == "HEAD":
        # Delegated, and deliberately does not follow redirects -- see
        # `web_probe`. Two spellings of "does this exist" that disagree about
        # redirects is one more than anybody can keep straight, and the
        # non-following answer is both the more informative one (doi.org's own
        # 302/404 rather than the publisher's) and the narrower one (a single
        # guarded request instead of a chain).
        #
        # No `content` key at all rather than an empty one: "" reads as "the
        # resource is empty", when what happened is that we did not ask.
        return {
            **web_probe(url, timeout=timeout, user_agent=user_agent),
            "method": "HEAD",
        }
    headers = {"User-Agent": user_agent} if user_agent else None
    body, final_url, ctype = _http_get(
        url, timeout=timeout, headers=headers, method=method
    )
    raw = body.decode("utf-8", errors="replace")
    is_html = ("html" in ctype.lower()) or bool(re.search(r"(?i)<html", raw[:2000]))
    parsed = _json_view(body, raw) if fmt == "json" or "json" in ctype.lower() else {}
    if fmt == "html":
        content = raw
    elif fmt == "json" or "json" in ctype.lower():
        # G-77: the body as it was sent. It used to be loaded, pretty-printed
        # with indent=2 and only then cut at max_chars, so a mid-size API
        # answer came back as the first 20,000 characters of a document that
        # no longer parsed (JSONDecodeError) and whose structure the model had
        # to guess (KeyError) -- two wasted cells. The parsed value is now
        # under `json`; this is the text view, paged with `offset`.
        content = raw
    elif is_html:
        content = _html_to_markdown(raw) if fmt == "markdown" else _strip_tags(raw)
    else:
        content = raw
    window = content_window(content, offset=offset, max_chars=max_chars)
    if "json" in parsed and window.get("truncated"):
        window["note"] = (
            f"{window['note']}; the whole body is already parsed under `json` "
            "-- use that rather than json.loads() on this text"
        )
    return {
        "url": final_url,
        "content_type": ctype,
        **window,
        **parsed,
        # The response exactly as it came off the wire, before decoding and
        # before any reformatting. `content` above has been through
        # `decode(errors="replace")` — which maps every invalid byte sequence
        # onto the same U+FFFD — and, for JSON, through a load/dump round trip
        # that discards the original whitespace entirely. Two materially
        # different responses can produce identical `content`, so a hash taken
        # over `content` cannot answer "are these the same bytes we received".
        # These describe the complete body even when `content` is truncated.
        "raw_sha256": hashlib.sha256(body).hexdigest(),
        "raw_bytes": len(body),
    }


def web_probe(
    url: str,
    *,
    timeout: float = 15.0,
    user_agent: str | None = None,
) -> dict:
    """Ask whether a URL is there, and report the *origin server's own* answer.

    A HEAD that follows redirects cannot answer the question a probe is usually
    asked. ``https://doi.org/<doi>`` returns 302 for a registered DOI and 404
    for an unregistered one; follow the 302 and you get the publisher's status
    instead, which may be a 403 paywall for a DOI that certainly exists. So
    this makes exactly one hop and returns what came back.

    Not following is also the narrower behaviour: one guarded request rather
    than a chain of them. The SSRF and egress checks still apply to that hop --
    a probe is a request, and exempting it would turn this into an existence
    oracle for the host's private network.

    Returns ``{url, status, location, exists}``. ``exists`` is the 2xx/3xx
    judgement callers actually want; ``status`` is there for the ones that need
    to tell 401 from 404.
    """
    url = _with_scheme(url)
    _require_network()
    from openai4s import egress

    # R9-IDN-1: written for the request first, so what is checked and
    # pinned is the URL that is sent.
    target = _ascii_url(url)
    _require_a_hop_as_written(target)  # R9-IDN-3, R9-CARD-3
    egress.check_url(target)
    pin = _pin_for(target, _guard_url(target))

    hdrs = {"User-Agent": user_agent or _UA, "Accept": "*/*"}
    _require_headers_of_one_line(hdrs)

    request = urllib.request.Request(target, headers=hdrs, method="HEAD")
    with _pinned(pin):
        opener = _no_redirect_opener()
    try:
        with opener.open(request, timeout=timeout) as response:  # noqa: S310
            status = int(getattr(response, "status", 0) or 200)
            location = response.headers.get("Location") or ""
    except urllib.error.HTTPError as error:
        status = int(error.code)
        location = (error.headers or {}).get("Location") or ""
    except urllib.error.URLError as error:
        # No status could be obtained at all. Reported as a status of 0 rather
        # than as an exception, because "unreachable" is an answer to the
        # question asked and a caller probing a list of DOIs should not have
        # one connection failure end the batch.
        return {
            "url": url,
            "status": 0,
            "location": "",
            "exists": False,
            "error": str(
                tls_trust.untrusted_certificate(error, target) or error.reason
            ),
        }
    return {
        "url": url,
        "status": status,
        "location": location,
        "exists": 200 <= status < 400,
    }


def web_download(
    url: str,
    destination: "os.PathLike[str] | str",
    *,
    timeout: float = 60.0,
    max_bytes: int = 64 * 1024 * 1024,
    user_agent: str | None = None,
    expected_size: int | None = None,
    expected_checksum: str | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Fetch a URL straight to a file, bounded, through the same guards.

    `web_fetch` decodes to text, so it is the wrong shape for a ZIP or a
    coordinate file -- which is why a bundled skill downloaded the RRUFF
    spectra archive with raw ``urllib`` and, in doing so, skipped the egress
    allowlist and the SSRF guard that every hop of `_http_get` applies.

    The byte ceiling is the caller's, defaulting well above a real dataset and
    well below "whatever the server feels like sending", and it is enforced
    while streaming into a temporary sibling. Only a complete response is
    atomically published, so a failed or oversized request cannot corrupt an
    existing destination. Confinement of ``destination`` is deliberately NOT
    done here: this module knows nothing about sessions or workspaces. The Host
    service that exposes this resolves the path against the session workspace
    first, because a capability that writes wherever it is told is a capability
    that writes outside the session.
    """
    url = _with_scheme(url)
    headers = {"User-Agent": user_agent} if user_agent else None
    limit = int(max_bytes)
    if limit < 0:
        raise ValueError("max_bytes must be non-negative")
    expectation = validate_download_expectation(expected_size, expected_checksum, limit)
    check_download_cancelled(cancelled)
    path = pathlib.Path(destination)
    path.parent.mkdir(parents=True, exist_ok=True)
    stage = tempfile.TemporaryDirectory(
        prefix=f".{path.name}.download-",
        dir=path.parent,
        ignore_cleanup_errors=True,
    )
    stage_path = pathlib.Path(stage.name)
    temporary = stage_path / "response.part"
    publish_link = stage_path / "publish.link"
    verified_identity: os.stat_result | None = None
    try:
        with temporary.open("x+b") as target:
            with _open_http_response(url, timeout=timeout, headers=headers) as (
                reader,
                final_url,
                ctype,
            ):
                first_digest = _copy_capped(
                    reader,
                    target,
                    limit,
                    expected_size=expected_size,
                    expected_checksum=expected_checksum,
                    cancelled=cancelled,
                )
            target.flush()
            verified_identity = os.fstat(target.fileno())
            publication_source = publish_link
            try:
                os.link(temporary, publish_link, follow_symlinks=False)
            except OSError as exc:
                if exc.errno not in _HARDLINK_UNSUPPORTED:
                    raise
                # FAT-family and some network filesystems cannot create hard
                # links. The private 0700 staging directory still lets them
                # use atomic replace, with the same held-fd checks before and
                # after publication. Writers to one destination must be
                # serialized on this compatibility path.
                publication_source = temporary
            if not _path_matches_regular_inode(publication_source, verified_identity):
                raise RuntimeError("download staging path changed before publication")

            # Re-read the held inode before replacing an existing destination.
            # A same-UID watcher can modify a named staging inode in place
            # without changing its identity; catching that here preserves the
            # previous destination instead of publishing bytes we did not
            # receive from the guarded response.
            target.seek(0)
            if _hash_capped(target, limit) != first_digest:
                raise RuntimeError("download bytes changed before publication")
            if not _path_matches_regular_inode(publication_source, verified_identity):
                raise RuntimeError("download staging path changed before publication")

            check_download_cancelled(cancelled)
            os.replace(publication_source, path)
            if not _path_matches_regular_inode(path, verified_identity):
                raise RuntimeError("download destination changed during publication")
            target.seek(0)
            if _hash_capped(target, limit) != first_digest:
                raise RuntimeError("download bytes changed during publication")
            if not _path_matches_regular_inode(path, verified_identity):
                raise RuntimeError("download destination changed during verification")
            size, sha256 = first_digest
    finally:
        stage.cleanup()
    result = {
        "url": final_url,
        "path": str(path),
        "bytes": size,
        "content_type": ctype,
        "sha256": sha256,
    }
    if expected_size is not None or expectation is not None:
        result["verified_expectation"] = {
            "size_bytes": expected_size,
            "checksum": ":".join(expectation) if expectation else None,
        }
    return result


# --------------------------------------------------------------------------- #
#  web search (keyless, multi-engine + scholarly fast paths)
# --------------------------------------------------------------------------- #
_RETRY_PAUSE = 1.5  # seconds before the one retry pass (rate-limits are bursty)

_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s\"'<>]+)", re.I)
_ARXIV_ID_RE = re.compile(r"\b(\d{4}\.\d{4,5})(v\d+)?\b")

# Redirector/ad links no engine result should surface.
_AD_URL_BITS = (
    "duckduckgo.com/y.js",
    "bing.com/aclick",
    "doubleclick.net",
    "googleadservices.com",
)
_TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "igshid"}


def _post_json(url: str, body: dict, *, headers: dict, timeout: float) -> bytes:
    """POST a JSON body to a keyed search API under the guards `_http_get`
    applies per hop: the network switch, the egress allowlist, the SSRF check,
    no followed redirect (urllib would copy the credential header onto the
    hop) and a capped read. `_open_http_response` is GET/HEAD only, so every
    keyed provider comes through here rather than opening its own socket."""
    _require_network()
    from openai4s import egress

    egress.check_url(url)
    pin = _pin_for(url, _guard_url(url))
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json", **headers},
    )
    with _pinned(pin):
        opener = _no_redirect_opener()
    with opener.open(req, timeout=timeout) as resp:  # noqa: S310
        return _read_capped(resp, MAX_FETCH_BYTES)


def _tavily_key() -> str:
    """Tavily API key from the environment. A key saved from the UI (global
    Search settings) is written to this env var — live by the Search settings
    endpoint, at daemon startup and again before each search — so a
    UI-entered key works without .env."""
    return os.environ.get("OPENAI4S_TAVILY_API_KEY", "").strip()


def _tavily_search(query: str, num_results: int, timeout: float) -> list[dict]:
    """Authenticated Tavily search (https://tavily.com). Tried FIRST when a key
    is configured (env ``OPENAI4S_TAVILY_API_KEY`` or the UI Search setting),
    because the keyless scrapers below are increasingly bot-blocked /
    rate-limited. Returns [] (silent fall-through to the keyless chain) when the
    key is unset or anything errors, so search never hard-depends on the key.
    stdlib-only POST — no extra deps."""
    key = _tavily_key()
    if not key or timeout <= 0:
        return []
    body = {
        "query": query,
        "max_results": max(1, min(int(num_results), 20)),
        "search_depth": "basic",
    }
    try:
        raw = _post_json(
            "https://api.tavily.com/search",
            body,
            headers={"Authorization": f"Bearer {key}"},
            timeout=min(timeout, 15.0),
        )
        payload = json.loads(raw.decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - any failure → fall back to keyless engines
        return []
    out: list[dict] = []
    for r in payload.get("results") or []:
        url = (r.get("url") or "").strip()
        if not url:
            continue
        out.append(
            {
                "title": (r.get("title") or "").strip() or url,
                "url": url,
                "snippet": (r.get("content") or "").strip()[:500],
            }
        )
        if len(out) >= num_results:
            break
    return out


_SPECSTREAM_URL = "https://api.specstream.ai/v1/web-search"
#: A refused call's body is read only for its ``error.message``, and the reason
#: kept for the note is short: neither may be as large as the server likes.
_SPECSTREAM_ERROR_BODY_MAX = 16 * 1024
_SPECSTREAM_REASON_MAX = 300


def _specstream_key() -> str:
    """SpecStream API key from ``SPECSTREAM_API_KEY``; a key saved in the
    Search settings is mirrored into it, as for Tavily."""
    return os.environ.get("SPECSTREAM_API_KEY", "").strip()


def _specstream_search(query: str, num_results: int, timeout: float) -> list[dict]:
    """SpecStream Search API (https://specstream.ai). Opt-in and keyed: without
    ``SPECSTREAM_API_KEY`` it is skipped like Tavily. Unlike Tavily it raises on
    failure, so when no engine answers `web_search` can name the reason (a
    refused key, spent credit) in its note. stdlib-only POST."""
    key = _specstream_key()
    if not key or timeout <= 0:
        return []
    if any(ch in key for ch in ("\r", "\n", "\x00")):
        # http.client would refuse the header and quote the whole
        # ``Authorization`` value -- the key -- in its error.
        raise ValueError("SPECSTREAM_API_KEY contains a line break or NUL")
    raw = _post_json(
        _SPECSTREAM_URL,
        {"q": query, "num": max(1, min(int(num_results), 20))},
        headers={"Authorization": f"Bearer {key}"},
        timeout=min(timeout, 15.0),
    )
    payload = json.loads(raw.decode("utf-8", "replace"))
    data = payload.get("data") if isinstance(payload, dict) else None
    sources = data.get("sources") if isinstance(data, dict) else None
    if not isinstance(sources, list):
        raise ValueError("SpecStream returned no sources list")
    out: list[dict] = []
    for r in sources:
        if not isinstance(r, dict):
            continue
        # A row off the schema is skipped, not fatal: raising here would throw
        # away every good row with it. Only http(s) URLs, as in Parallel's.
        url = r.get("url")
        url = url.strip() if isinstance(url, str) else ""
        if not url.startswith(("https://", "http://")):
            continue
        title, snippet = r.get("title"), r.get("snippet")
        title = title.strip() if isinstance(title, str) else ""
        snippet = snippet.strip() if isinstance(snippet, str) else ""
        out.append(
            {
                "title": title or url,
                "url": url,
                # Same snippet cap as the Tavily/You.com mappers.
                "snippet": snippet[:500],
            }
        )
        if len(out) >= num_results:
            break
    return out


_TINYFISH_URL = "https://api.search.tinyfish.ai"
#: TinySearch refuses a longer ``query``; the next engine gets it instead.
_TINYFISH_QUERY_MAX = 2000
#: A fixed name, no user data, so TinyFish can tell this traffic apart.
_TINYFISH_CLIENT_NAME = "OpenAI4S"
_TINYFISH_STATUS = {
    401: "API key rejected",
    402: "no credits left on the account",
    403: "request refused",
    429: "rate limited",
}


def _tinyfish_key() -> str:
    """TinyFish API key from ``TINYFISH_API_KEY``; a key saved in the
    Search settings is mirrored into it, as for Tavily."""
    return os.environ.get("TINYFISH_API_KEY", "").strip()


def _tinyfish_search(query: str, num_results: int, timeout: float) -> list[dict]:
    """TinySearch, TinyFish's web search API for agents
    (https://docs.tinyfish.ai). Opt-in and keyed like SpecStream, and like it
    raises on failure so the note can name the reason. A GET through
    `_http_get`; the key rides in `bound_headers`, so it is sent to
    ``api.search.tinyfish.ai`` only, and no redirect is followed. No
    ``location``/``language`` is sent, so results use TinySearch's US/English
    default. There is no count parameter; the list is cut here."""
    key = _tinyfish_key()
    if not key or timeout <= 0:
        return []
    if any(ch in key for ch in ("\r", "\n", "\x00")):
        raise ValueError("TINYFISH_API_KEY contains a line break or NUL")
    if len(query) > _TINYFISH_QUERY_MAX:
        raise ValueError(f"query longer than {_TINYFISH_QUERY_MAX} characters")
    url = _TINYFISH_URL + "?" + urllib.parse.urlencode({"query": query})
    host = urllib.parse.urlsplit(_TINYFISH_URL).hostname or ""
    with bound_headers({host: {"X-API-Key": key}}):
        raw, _final, _ctype = _http_get(
            url,
            timeout=timeout,
            headers={
                "Accept": "application/json",
                "X-TF-Client-Name": _TINYFISH_CLIENT_NAME,
            },
            _max_redirects=0,
        )
    payload = json.loads(raw.decode("utf-8", "replace"))
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("TinyFish returned no results list")
    out: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        url = r.get("url")
        url = url.strip() if isinstance(url, str) else ""
        if not url.startswith(("https://", "http://")):
            continue
        title, snippet = r.get("title"), r.get("snippet")
        title = title.strip() if isinstance(title, str) else ""
        snippet = snippet.strip() if isinstance(snippet, str) else ""
        out.append({"title": title or url, "url": url, "snippet": snippet[:500]})
        if len(out) >= num_results:
            break
    return out


def _status_reason(error: BaseException, key: str, meanings: dict[int, str]) -> str:
    """A short reason for the note: the HTTP status and what it means, else
    the exception text, capped and with ``key`` removed."""
    from openai4s.mcp_protocol import redact_reflected_secret

    status = getattr(error, "code", None)
    if not isinstance(status, int):
        status = getattr(getattr(error, "response", None), "status_code", None)
    if isinstance(status, int):
        meaning = meanings.get(status)
        reason = f"HTTP {status}: {meaning}" if meaning else f"HTTP {status}"
        with contextlib.suppress(Exception):
            error.close()  # type: ignore[attr-defined]
    else:
        reason = str(error) or type(error).__name__
    reason = redact_reflected_secret(reason, key)
    if len(reason) > _SPECSTREAM_REASON_MAX:
        reason = reason[: _SPECSTREAM_REASON_MAX - 1] + "…"
    return reason


_SEARCHAPI_URL = "https://www.searchapi.io/api/v1/search"
_SEARCHAPI_STATUS = {
    401: "API key rejected",
    403: "request refused",
    429: "rate limited",
}
#: The one ``error`` that means the search worked and found nothing.
_SEARCHAPI_NO_RESULTS = "didn't return any results"


def _searchapi_key() -> str:
    """SearchApi API key from ``SEARCHAPI_API_KEY``; a key saved in the
    Search settings is mirrored into it, as for Tavily."""
    return os.environ.get("SEARCHAPI_API_KEY", "").strip()


def _is_google_goto(url: str) -> bool:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    host = (parts.hostname or "").removeprefix("www.")
    return parts.path == "/goto" and host.startswith("google.")


def _searchapi_search(query: str, num_results: int, timeout: float) -> list[dict]:
    """SearchApi's Google engine (https://www.searchapi.io/docs/google). Opt-in
    and keyed like TinyFish: a GET through `_http_get` with the key in
    `bound_headers`, so it is sent to ``www.searchapi.io`` only, no redirect is
    followed, and a failure raises so the note can name the reason.

    Only the title, link and snippet are read. A row also carries its favicon
    and thumbnail as base64 ``data:`` images, which must not reach the model.
    A Google ``/goto`` link is kept as it comes, with the row's ``domain``
    added to the title because the link itself does not name the site."""
    key = _searchapi_key()
    if not key or timeout <= 0:
        return []
    if not all("!" <= ch <= "~" for ch in key):
        raise ValueError("SEARCHAPI_API_KEY contains a space or an invalid character")
    url = (
        _SEARCHAPI_URL + "?" + urllib.parse.urlencode({"engine": "google", "q": query})
    )
    host = urllib.parse.urlsplit(_SEARCHAPI_URL).hostname or ""
    with bound_headers({host: {"Authorization": f"Bearer {key}"}}):
        raw, _final, _ctype = _http_get(
            url,
            timeout=timeout,
            headers={"Accept": "application/json"},
            _max_redirects=0,
        )
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise ValueError("SearchApi returned a reply that is not JSON") from None
    metadata = payload.get("search_metadata") if isinstance(payload, dict) else None
    succeeded = isinstance(metadata, dict) and metadata.get("status") == "Success"
    error = payload.get("error") if isinstance(payload, dict) else None
    if succeeded and isinstance(error, str) and _SEARCHAPI_NO_RESULTS in error:
        return []
    if error or not succeeded:
        raise ValueError("SearchApi reported that the search failed")
    rows = payload.get("organic_results")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise ValueError("SearchApi returned no results list")
    out: list[dict] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        link = r.get("link")
        link = link.strip() if isinstance(link, str) else ""
        if not link.startswith(("https://", "http://")):
            continue
        title, snippet, site = r.get("title"), r.get("snippet"), r.get("domain")
        title = title.strip() if isinstance(title, str) else ""
        snippet = snippet.strip() if isinstance(snippet, str) else ""
        site = site.strip() if isinstance(site, str) else ""
        title = title or link
        if site and _is_google_goto(link):
            title = f"{title} ({site})"
        out.append({"title": title, "url": link, "snippet": snippet[:500]})
        if len(out) >= num_results:
            break
    if rows and not out:
        raise ValueError("SearchApi returned no usable result")
    return out


_YOU_FREE_URL = "https://api.you.com/v1/agents/search"
_YOU_KEYED_URL = "https://ydc-index.io/v1/search"
_YOU_UA = "youdotcom-integration/pku-yuangroup-openai4s"
#: You.com answers JSON in a second or two; a stalled one must not take the
#: whole 12 s per-engine slice from the engines behind it.
_YOU_TIMEOUT = 5.0
#: A spent free quota answers 429 until it resets. After one, You.com is
#: skipped for the server's Retry-After (seconds) or an hour, instead of every
#: search paying a doomed round trip first. Process-wide; a race between two
#: searches at worst asks once more.
_YOU_BACKOFF_DEFAULT = 3600.0
_you_backoff_until = 0.0


def _note_you_rate_limit(error: BaseException) -> None:
    """Start the backoff if ``error`` is a 429 (urllib or requests shape)."""
    global _you_backoff_until
    status, headers = getattr(error, "code", None), getattr(error, "headers", None)
    response = getattr(error, "response", None)
    if status is None and response is not None:
        status = getattr(response, "status_code", None)
        headers = getattr(response, "headers", None)
    if status != 429:
        return
    try:
        wait = float((headers or {}).get("Retry-After") or _YOU_BACKOFF_DEFAULT)
    except (TypeError, ValueError):  # an HTTP-date, or garbage
        wait = _YOU_BACKOFF_DEFAULT
    _you_backoff_until = time.monotonic() + min(max(wait, 0.0), 86400.0)


def _you_search(query: str, num_results: int, timeout: float) -> list[dict]:
    """You.com Search API (https://you.com). Keyless by default: the free
    endpoint allows 100 searches a day per IP with no account. With
    ``YDC_API_KEY`` set, the keyed endpoint is used instead. Returns [] on any
    error (including 429 past the free quota or an unexpected payload shape),
    so the next engine still runs. The keyless GET goes through
    ``_http_get``, the keyed POST through ``_post_json``. stdlib-only."""
    if timeout <= 0 or time.monotonic() < _you_backoff_until:
        return []
    timeout = min(timeout, _YOU_TIMEOUT)
    count = max(1, min(int(num_results), 20))
    key = os.environ.get("YDC_API_KEY", "").strip()
    try:
        if key:
            raw = _post_json(
                _YOU_KEYED_URL,
                {"query": query, "count": count},
                headers={"X-API-Key": key, "User-Agent": _YOU_UA},
                timeout=timeout,
            )
        else:
            url = (
                _YOU_FREE_URL
                + "?"
                + urllib.parse.urlencode({"query": query, "count": count})
            )
            raw, _final, _ctype = _http_get(
                url,
                timeout=timeout,
                headers={"User-Agent": _YOU_UA, "Accept": "application/json"},
            )
        payload = json.loads(raw.decode("utf-8", "replace"))
        out: list[dict] = []
        for r in (payload.get("results") or {}).get("web") or []:
            url = (r.get("url") or "").strip()
            if not url:
                continue
            snippets = r.get("snippets")
            if not isinstance(snippets, list):
                snippets = []
            snippets = [x for x in snippets if isinstance(x, str)]
            snippet = " ".join(snippets) or (r.get("description") or "")
            out.append(
                {
                    "title": (r.get("title") or "").strip() or url,
                    "url": url,
                    "snippet": snippet.strip()[:500],
                }
            )
            if len(out) >= num_results:
                break
    except Exception as error:  # noqa: BLE001 - any failure → next engine
        _note_you_rate_limit(error)
        return []
    return out


#: The backup engines behind Doubao, in their default order. ``builtin`` is
#: the keyless scraper chain (DuckDuckGo → Bing → DuckDuckGo lite → Mojeek).
#: `openai4s.search_settings` stores the user's order and on/off choices.
SEARCH_ENGINES = ("tavily", "you", "builtin")
# Available in settings, but opt-in so working keyless defaults stay unchanged.
AVAILABLE_SEARCH_ENGINES = SEARCH_ENGINES + (
    "parallel",
    "specstream",
    "tinyfish",
    "searchapi",
)
_ENGINE_LABELS = {
    "tavily": "Tavily",
    "you": "You.com",
    "parallel": "Parallel",
    "specstream": "SpecStream",
    "tinyfish": "TinyFish",
    "searchapi": "SearchApi",
    "builtin": "DuckDuckGo/Bing/Mojeek",
}
#: Engines that never answer without their own key, so they are not counted
#: as runnable until one is set.
_KEY_REQUIRED = {
    "tavily": _tavily_key,
    "specstream": _specstream_key,
    "tinyfish": _tinyfish_key,
    "searchapi": _searchapi_key,
}
#: The hosts each engine connects to. A loaded Skill's ``host_only`` manifest
#: refuses every other host, so an engine none of whose hosts it declares
#: cannot answer, and is not tried.
_BUILTIN_SEARCH_HOSTS = (
    "html.duckduckgo.com",
    "www.bing.com",
    "lite.duckduckgo.com",
    "www.mojeek.com",
)


def _engine_hosts(engine: str) -> tuple[str, ...]:
    if engine == "tavily":
        return ("api.tavily.com",)
    if engine == "you":
        keyed = bool(os.environ.get("YDC_API_KEY", "").strip())
        return (
            urllib.parse.urlsplit(_YOU_KEYED_URL if keyed else _YOU_FREE_URL).hostname
            or "",
        )
    if engine == "parallel":
        from openai4s.parallel_search import ENDPOINT

        return (urllib.parse.urlsplit(ENDPOINT).hostname or "",)
    if engine == "specstream":
        return (urllib.parse.urlsplit(_SPECSTREAM_URL).hostname or "",)
    if engine == "tinyfish":
        return (urllib.parse.urlsplit(_TINYFISH_URL).hostname or "",)
    if engine == "searchapi":
        return (urllib.parse.urlsplit(_SEARCHAPI_URL).hostname or "",)
    if engine == "builtin":
        return _BUILTIN_SEARCH_HOSTS
    return ()


def _engines_within(
    engines: Sequence[str], declared: Sequence[str]
) -> tuple[list[str], list[str]]:
    """(engines that would run, those a Skill's declared domains allow)."""

    from openai4s.server.skill_network_admission import domain_in_declared

    runnable = [
        engine
        for engine in engines
        if engine in _ENGINE_LABELS
        and (engine not in _KEY_REQUIRED or _KEY_REQUIRED[engine]())
    ]
    allowed = [
        engine
        for engine in runnable
        if any(domain_in_declared(host, declared) for host in _engine_hosts(engine))
    ]
    return runnable, allowed


def web_search(
    query: str,
    num_results: int = 8,
    timeout: float = 20.0,
    engines: Sequence[str] = SEARCH_ENGINES,
) -> dict:
    """Multi-engine web search. A DOI in the query is answered straight from
    Crossref and an arXiv id from the arXiv API (structured, reliable
    metadata); otherwise ``engines`` are tried in order until one returns hits:
    ``tavily`` (only when ``OPENAI4S_TAVILY_API_KEY`` is set — the keyless
    scrapers get bot-blocked), ``you`` (the You.com Search API: keyless free
    tier, or keyed with ``YDC_API_KEY``) and ``builtin`` (DuckDuckGo → Bing →
    DuckDuckGo lite → Mojeek, retried once, and once more with a simplified
    query, if everything comes back empty). Results are deduplicated by
    normalized URL. `timeout` is the budget for the WHOLE call (every engine,
    the retry pass, and the fallback combined), so hanging endpoints can't blow
    past it. Returns {query, count, results:[{title,url,snippet}], source}."""
    _require_network()
    query = (query or "").strip()
    if not query:
        return {"query": query, "count": 0, "results": [], "note": "empty query"}
    # One wall-clock deadline shared across the entire call so a set of stalling
    # engines can never run the caller ~10x past `timeout` (each engine and the
    # retry/simplified passes draw down the same remaining budget).
    deadline = time.monotonic() + max(timeout, 1.0)
    routed = _identifier_route(query, deadline)
    if routed:
        source, results = routed
        return {
            "query": query,
            "count": len(results),
            "results": results[:num_results],
            "source": source,
        }
    if not engines:
        return {
            "query": query,
            "count": 0,
            "results": [],
            "note": "no web search engine is enabled — turn one on in "
            "Settings → Network",
        }
    narrowed = _skill_declared_domains()
    if narrowed is not None:
        runnable, allowed = _engines_within(engines, narrowed)
        if runnable and not allowed:
            # Refused, not "0 results": every engine would be refused before a
            # connection, and an empty result read as "nothing on the web".
            from openai4s.egress import EgressBlocked
            from openai4s.server.skill_network_admission import search_engines_reason

            raise EgressBlocked(
                search_engines_reason([_ENGINE_LABELS[e] for e in runnable])
            )
        engines = [
            engine for engine in engines if engine not in runnable or engine in allowed
        ]
    tried: list[str] = []
    failures: list[str] = []
    for engine in engines:
        if _time_left(deadline) <= 0:
            break
        note = None
        if engine == "tavily":
            if not _tavily_key():
                continue
            results = _tavily_search(query, num_results, _req_timeout(deadline))
            source = "tavily"
        elif engine == "you":
            results = _dedupe(_you_search(query, num_results, _req_timeout(deadline)))
            source = "you.com"
        elif engine == "parallel":
            from openai4s.parallel_search import search

            try:
                results = _dedupe(search(query, num_results, _req_timeout(deadline)))
            except Exception as error:  # noqa: BLE001 - any failure → next engine
                # Like Tavily/You.com, a failing engine hands over to the next
                # switched-on one; unlike them the reason is kept for the note.
                failures.append(f"Parallel: {error}")
                results = []
            source = "parallel"
        elif engine == "specstream":
            key = _specstream_key()
            if not key:
                continue
            try:
                results = _dedupe(
                    _specstream_search(query, num_results, _req_timeout(deadline))
                )
            except Exception as error:  # noqa: BLE001 - any failure → next engine
                failures.append(f"SpecStream: {_specstream_reason(error, key)}")
                results = []
            source = "specstream"
        elif engine == "tinyfish":
            key = _tinyfish_key()
            if not key:
                continue
            try:
                results = _dedupe(
                    _tinyfish_search(query, num_results, _req_timeout(deadline))
                )
            except Exception as error:  # noqa: BLE001 - any failure → next engine
                reason = _status_reason(error, key, _TINYFISH_STATUS)
                failures.append(f"TinyFish: {reason}")
                results = []
            source = "tinyfish"
        elif engine == "searchapi":
            key = _searchapi_key()
            if not key:
                continue
            try:
                results = _dedupe(
                    _searchapi_search(query, num_results, _req_timeout(deadline))
                )
            except Exception as error:  # noqa: BLE001 - any failure → next engine
                reason = _status_reason(error, key, _SEARCHAPI_STATUS)
                failures.append(f"SearchApi: {reason}")
                results = []
            source = "searchapi"
        elif engine == "builtin":
            results, source, note = _builtin_search(query, num_results, deadline)
        else:
            continue
        tried.append(_ENGINE_LABELS[engine])
        results = results[:num_results]
        if results:
            out: dict = {
                "query": query,
                "count": len(results),
                "results": results,
                "source": source,
            }
            if note:
                out["note"] = note
            return out
    failed = f" Failed: {'; '.join(failures)}." if failures else ""
    reached = ", ".join(tried) or "none reached"
    # A search no engine could be sent for was refused above; this one reached
    # at least one engine the caller's network allows.
    note = (
        f"no results from any engine ({reached}) "
        "— they may be rate-limiting; retry shortly with different "
        "terms, or use host.web_fetch on a known URL / a specific "
        f"database API instead.{failed}"
    )
    return {"query": query, "count": 0, "results": [], "note": note}


def _specstream_reason(error: BaseException, key: str) -> str:
    """The API's own words for a refused call (bad key, spent credit), else the
    exception text: capped, and with ``key`` removed.

    The note reaches the model and the transcript. An API may quote the bearer
    key back, so it is scrubbed rather than trusted to be absent, and the error
    body is read only up to a small cap, as `_post_json` caps a success body.
    """
    from openai4s.mcp_protocol import redact_reflected_secret

    if isinstance(error, urllib.error.HTTPError):
        reason = f"HTTP {error.code}"
        try:
            body = error.read(_SPECSTREAM_ERROR_BODY_MAX)
            message = json.loads(body.decode("utf-8", "replace"))["error"]["message"]
            if isinstance(message, str) and message.strip():
                reason = f"{reason}: {' '.join(message.split())}"
        except Exception:  # noqa: BLE001 - fall back to the status alone
            pass
        finally:
            with contextlib.suppress(Exception):
                error.close()
    else:
        reason = str(error) or type(error).__name__
    reason = redact_reflected_secret(reason, key)
    if len(reason) > _SPECSTREAM_REASON_MAX:
        reason = reason[: _SPECSTREAM_REASON_MAX - 1] + "…"
    return reason


def _skill_declared_domains() -> tuple[str, ...] | None:
    """Domains the calling ``host_only`` Skill's helpers are held to, or None."""

    try:
        from openai4s.server.skill_network_admission import active_host_only_domains

        return active_host_only_domains()
    except Exception:  # noqa: BLE001 - this only words a note
        return None


def _builtin_search(
    query: str, num_results: int, deadline: float
) -> tuple[list[dict], str | None, str | None]:
    """The keyless scraper chain, then once more with a simplified query.
    Returns (results, source engine, note)."""
    results, source = _engine_sweep(query, num_results, deadline)
    if results or _time_left(deadline) <= 0:
        return results, source, None
    simplified = _simplify_query(query)
    if not simplified or simplified.lower() == query.lower():
        return [], None, None
    results, source = _engine_sweep(simplified, num_results, deadline)
    if not results:
        return [], None, None
    return (
        results,
        source,
        f"no hits for the full query — showing results for the simplified "
        f"query {simplified!r}",
    )


# ---- budget helpers -------------------------------------------------------- #
def _time_left(deadline: float) -> float:
    return deadline - time.monotonic()


def _req_timeout(deadline: float) -> float:
    """Per-request cap: the smaller of the remaining call budget and 12s (so one
    stalled engine can't eat the whole budget on its own)."""
    return max(0.0, min(_time_left(deadline), 12.0))


# ---- scholarly identifier routing ----------------------------------------- #
def _identifier_route(query: str, deadline: float) -> tuple[str, list[dict]] | None:
    """If the query carries a scholarly identifier, resolve it via the matching
    structured API (far more reliable than scraping an engine for it):
    DOI → Crossref, arXiv id (when 'arxiv' appears in the query) → arXiv API.
    Returns (source, results) or None to fall through to the engines."""
    m = _DOI_RE.search(query)
    if m and _req_timeout(deadline) > 0:
        results = _crossref_lookup(m.group(1).rstrip(".,;)"), _req_timeout(deadline))
        if results:
            return "crossref", results
    if "arxiv" in query.lower():
        m = _ARXIV_ID_RE.search(query)
        if m and _req_timeout(deadline) > 0:
            results = _arxiv_lookup(
                m.group(1) + (m.group(2) or ""), _req_timeout(deadline)
            )
            if results:
                return "arxiv", results
    return None


def _crossref_lookup(doi: str, timeout: float) -> list[dict]:
    url = "https://api.crossref.org/works/" + urllib.parse.quote(doi)
    try:
        body, _f, _c = _http_get(url, timeout=timeout)
        msg = json.loads(body.decode("utf-8", errors="replace")).get("message") or {}
    except Exception:  # noqa: BLE001
        return []
    title = " ".join(msg.get("title") or []).strip()
    if not title:
        return []
    authors = ", ".join(
        f"{a.get('given', '')} {a.get('family', '')}".strip()
        for a in (msg.get("author") or [])[:6]
        if isinstance(a, dict)
    )
    container = " ".join(msg.get("container-title") or []).strip()
    year = ""
    try:
        year = str((msg.get("issued") or {}).get("date-parts", [[""]])[0][0] or "")
    except Exception:  # noqa: BLE001
        pass
    abstract = _strip_tags(msg.get("abstract") or "")
    head = " — ".join(b for b in (authors, container, year) if b)
    snippet = (head + (". " if head and abstract else "") + abstract)[:500]
    return [
        {
            "title": title,
            "url": msg.get("URL") or f"https://doi.org/{doi}",
            "snippet": snippet,
        }
    ]


def _arxiv_lookup(arxiv_id: str, timeout: float) -> list[dict]:
    url = "https://export.arxiv.org/api/query?id_list=" + urllib.parse.quote(arxiv_id)
    try:
        body, _f, _c = _http_get(url, timeout=timeout)
    except Exception:  # noqa: BLE001
        return []
    raw = body.decode("utf-8", errors="replace")
    out: list[dict] = []
    for entry in re.finditer(r"<entry>(.*?)</entry>", raw, re.S):
        e = entry.group(1)

        def _tag(name: str, e: str = e) -> str:
            m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", e, re.S)
            if not m:
                return ""
            return _html.unescape(re.sub(r"\s+", " ", m.group(1)).strip())

        title = _tag("title")
        # the API reports an unknown id as an <entry> titled "Error"
        if not title or title.lower() == "error":
            continue
        link_m = re.search(r"<id>\s*(https?://\S+?)\s*</id>", e)
        out.append(
            {
                "title": title,
                "url": (
                    link_m.group(1) if link_m else f"https://arxiv.org/abs/{arxiv_id}"
                ),
                "snippet": _tag("summary")[:500],
            }
        )
    return out


# ---- engine chain ---------------------------------------------------------- #
def _engine_sweep(
    query: str, num_results: int, deadline: float
) -> tuple[list[dict], str | None]:
    """Walk the engine chain until one returns hits; one whole-chain retry after
    a short pause (the keyless endpoints rate-limit in bursts). Every engine and
    the retry pause draw from the shared `deadline`, so the sweep stops as soon
    as the caller's overall budget is spent rather than plowing on."""
    for attempt in (0, 1):
        for name, fn in _ENGINES:
            eng_timeout = _req_timeout(deadline)
            if eng_timeout <= 0:
                return [], None
            try:
                results = _dedupe(fn(query, num_results, eng_timeout))
            except Exception:  # noqa: BLE001
                results = []
            if results:
                return results[:num_results], name
        # retry pass only when the pause itself still fits in the budget
        if attempt == 0:
            if _time_left(deadline) <= _RETRY_PAUSE:
                break
            time.sleep(_RETRY_PAUSE)
    return [], None


def _simplify_query(query: str) -> str:
    """Zero-hit fallback: drop exact-phrase quotes and site: filters, keep the
    first 8 tokens — over-constrained queries are the usual cause of no hits."""
    q = re.sub(r"[\"“”]", " ", query)
    q = re.sub(r"\bsite:\S+", " ", q)
    toks = [t for t in re.split(r"\s+", q) if t]
    return " ".join(toks[:8]).strip()


def _norm_url(url: str) -> str:
    """Canonical form for dedup: lowercase scheme/host, no fragment, no
    utm_*/click-id tracking params, no trailing slash."""
    try:
        p = urllib.parse.urlsplit(url)
    except ValueError:
        return url
    keep = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    return urllib.parse.urlunsplit(
        (
            (p.scheme or "https").lower(),
            p.netloc.lower(),
            p.path.rstrip("/") or "/",
            urllib.parse.urlencode(keep),
            "",
        )
    )


def _dedupe(results: list[dict]) -> list[dict]:
    seen: set[str] = set()
    out: list[dict] = []
    for r in results or []:
        url = (r.get("url") or "").strip()
        if not url or any(bit in url for bit in _AD_URL_BITS):
            continue
        key = _norm_url(url)
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


def _ddg_unwrap(href: str) -> str:
    # DuckDuckGo wraps hits as /l/?uddg=<encoded target>
    if "uddg=" in href:
        try:
            q = urllib.parse.urlparse(href).query
            target = urllib.parse.parse_qs(q).get("uddg", [None])[0]
            if target:
                return urllib.parse.unquote(target)
        except Exception:  # noqa: BLE001
            pass
    if href.startswith("//"):
        return "https:" + href
    return href


def _bing_unwrap(href: str) -> str:
    # Bing sometimes wraps organic hits as /ck/a?...&u=a1<base64url target>
    if "bing.com/ck/" not in href:
        return href
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(href).query)
        u = (q.get("u") or [""])[0]
        if u.startswith("a1"):
            pad = "=" * (-len(u[2:]) % 4)
            return base64.urlsafe_b64decode(u[2:] + pad).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        pass
    return href


def _ddg_html(query: str, num_results: int, timeout: float) -> list[dict]:
    url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
    try:
        body, _final, _ct = _http_get(
            url, timeout=timeout, headers={"Referer": "https://duckduckgo.com/"}
        )
    except Exception:  # noqa: BLE001
        return []
    raw = body.decode("utf-8", errors="replace")
    out: list[dict] = []
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(raw, "html.parser")
        for res in soup.select(".result, .web-result"):
            a = res.select_one("a.result__a")
            if not a:
                continue
            snip_el = res.select_one(".result__snippet")
            out.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": _ddg_unwrap(a.get("href", "")),
                    "snippet": snip_el.get_text(" ", strip=True) if snip_el else "",
                }
            )
            if len(out) >= num_results:
                break
    except ImportError:
        for m in re.finditer(r'result__a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S):
            href, title = m.group(1), _strip_tags(m.group(2))
            out.append({"title": title, "url": _ddg_unwrap(href), "snippet": ""})
            if len(out) >= num_results:
                break
    return out


def _bing_html(query: str, num_results: int, timeout: float) -> list[dict]:
    url = (
        "https://www.bing.com/search?q="
        + urllib.parse.quote(query)
        + "&count="
        + str(min(max(num_results, 1), 30))
    )
    try:
        body, _f, _c = _http_get(
            url, timeout=timeout, headers={"Accept-Language": "en-US,en;q=0.8"}
        )
    except Exception:  # noqa: BLE001
        return []
    raw = body.decode("utf-8", errors="replace")
    out: list[dict] = []
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(raw, "html.parser")
        for li in soup.select("li.b_algo"):
            a = li.select_one("h2 a")
            if not a or not a.get("href"):
                continue
            snip = li.select_one(".b_caption p") or li.select_one("p")
            out.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": _bing_unwrap(a["href"]),
                    "snippet": snip.get_text(" ", strip=True) if snip else "",
                }
            )
            if len(out) >= num_results:
                break
    except ImportError:
        for m in re.finditer(
            r'<li class="b_algo".*?<h2[^>]*><a[^>]+href="([^"]+)"[^>]*>'
            r"(.*?)</a></h2>(.*?)</li>",
            raw,
            re.S,
        ):
            snip_m = re.search(r"<p[^>]*>(.*?)</p>", m.group(3), re.S)
            out.append(
                {
                    "title": _strip_tags(m.group(2)).strip(),
                    "url": _bing_unwrap(_html.unescape(m.group(1))),
                    "snippet": _strip_tags(snip_m.group(1)).strip() if snip_m else "",
                }
            )
            if len(out) >= num_results:
                break
    return out


def _ddg_lite(query: str, num_results: int, timeout: float) -> list[dict]:
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query)
    try:
        body, _f, _c = _http_get(
            url, timeout=timeout, headers={"Referer": "https://duckduckgo.com/"}
        )
    except Exception:  # noqa: BLE001
        return []
    raw = body.decode("utf-8", errors="replace")
    out: list[dict] = []
    anchors = list(
        re.finditer(
            r"<a[^>]+class=['\"]result-link['\"][^>]+href=['\"]([^'\"]+)['\"][^>]*>"
            r"(.*?)</a>",
            raw,
            re.S,
        )
    )
    for i, m in enumerate(anchors):
        # the snippet <td class="result-snippet"> sits between this link row
        # and the next result's link row
        seg_end = anchors[i + 1].start() if i + 1 < len(anchors) else len(raw)
        seg = raw[m.end() : seg_end]
        snip_m = re.search(
            r"<td[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>", seg, re.S
        )
        out.append(
            {
                "title": _strip_tags(m.group(2)).strip(),
                "url": _ddg_unwrap(_html.unescape(m.group(1))),
                "snippet": _strip_tags(snip_m.group(1)).strip() if snip_m else "",
            }
        )
        if len(out) >= num_results:
            break
    return out


def _mojeek_html(query: str, num_results: int, timeout: float) -> list[dict]:
    url = "https://www.mojeek.com/search?q=" + urllib.parse.quote(query)
    try:
        body, _f, _c = _http_get(url, timeout=timeout)
    except Exception:  # noqa: BLE001
        return []
    raw = body.decode("utf-8", errors="replace")
    out: list[dict] = []
    try:
        from bs4 import BeautifulSoup  # type: ignore

        soup = BeautifulSoup(raw, "html.parser")
        for li in soup.select("ul.results-standard li"):
            a = li.select_one("h2 a") or li.select_one("a.title")
            if not a or not a.get("href"):
                continue
            snip = li.select_one("p.s")
            out.append(
                {
                    "title": a.get_text(" ", strip=True),
                    "url": a["href"],
                    "snippet": snip.get_text(" ", strip=True) if snip else "",
                }
            )
            if len(out) >= num_results:
                break
    except ImportError:
        for m in re.finditer(
            r'<h2><a[^>]+href="([^"]+)"[^>]*>(.*?)</a></h2>\s*'
            r'(?:<p class="s">(.*?)</p>)?',
            raw,
            re.S,
        ):
            out.append(
                {
                    "title": _strip_tags(m.group(2)).strip(),
                    "url": _html.unescape(m.group(1)),
                    "snippet": _strip_tags(m.group(3) or "").strip(),
                }
            )
            if len(out) >= num_results:
                break
    return out


# Ordered by result quality (snippet richness) and rate-limit tolerance.
_ENGINES: tuple[tuple[str, object], ...] = (
    ("duckduckgo", _ddg_html),
    ("bing", _bing_html),
    ("duckduckgo-lite", _ddg_lite),
    ("mojeek", _mojeek_html),
)
