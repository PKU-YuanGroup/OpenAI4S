"""Host-side filtering HTTP/CONNECT proxy for sandboxed kernel workers (G-76).

Under the default kernel sandbox a Cell has no raw network at all, so
``requests``, ``Bio.Entrez``, ``pip`` and ``download.file()`` from a Cell
fail. This module is the one new path through that boundary: a small forward
proxy the daemon runs on loopback, which a sandboxed worker may reach (and
nothing else), and which decides every destination with the same policy the
Host's own web tools use (:mod:`openai4s.egress`).

What it allows, per connection:

* only an authenticated client: every kernel gets its own random token
  (``Proxy-Authorization: Basic``), so another local process cannot use the
  port as an open proxy, and a closed kernel's token stops working at once;
* only ``CONNECT host:port`` (HTTPS, end-to-end TLS, never intercepted) or an
  absolute-form ``http://`` request, to port 80 or 443;
* only a host on the egress allowlist -- the categories switched on in
  Settings -> Network plus the domains approved through
  ``request_network_access`` -- in ``ask`` and ``allowlist`` modes. In
  ``allowlist`` mode anything else gets a 403 whose reason and body say to
  call ``request_network_access``. In ``ask`` mode (H-62) a request to
  another host from a running Cell is held while the same domain approval card the
  Host's ``web_fetch`` raises is answered (:mod:`egress_ask`), and continues
  or gets a 403 saying why; an unattended run is refused at once. Loopback
  and private destinations are refused without asking. In ``off`` mode it is
  never handed to a kernel, and a kernel that still holds a token from
  before the switch is refused;
* only a public address: the host is resolved **once**, every answer is
  checked (loopback, private, link-local, metadata, CGNAT, multicast and
  reserved ranges, including IPv4 embedded in IPv6, are refused), and the
  connection goes to an address from that same answer -- no second lookup a
  rebinding resolver could change.

It forwards what the client sent. It never follows a redirect (the client's
next request is decided on its own), never rewrites a URL or body, and never
terminates TLS. For a plain-HTTP request it removes only the proxy credential
and the hop-by-hop connection headers and asks the server to close after one
response, so one connection carries exactly one decided request.

It logs the host and the decision, never a path, header, body or token.

The proxy is process-wide and started lazily, the first time a kernel asks
for a lease. Pure stdlib.
"""

from __future__ import annotations

import base64
import binascii
import errno
import hmac
import ipaddress
import logging
import os
import re
import secrets
import selectors
import socket
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from openai4s.security.egress_ask import (
    AskOutcome,
    EgressAsks,
    EgressContext,
    root_frame,
)

_LOG = logging.getLogger("openai4s.egress_proxy")

#: The only destination ports a Cell may reach through the proxy.
ALLOWED_PORTS = frozenset({80, 443})
#: The user name in the proxy URL; only the token after it is checked.
PROXY_USER = "openai4s"
#: Response header naming the proxy's own answers (never an upstream's).
MARKER_HEADER = "X-OpenAI4S-Egress-Proxy"

_MAX_HEAD_BYTES = 16 * 1024
_HEAD_TIMEOUT_S = 15.0
_CONNECT_TIMEOUT_S = 15.0
_IDLE_TIMEOUT_S = 300.0
_MAX_CONNECTIONS = 64
_RELAY_CHUNK = 64 * 1024
#: H-63: how many Cells' refusals a lease keeps, and distinct refusals per Cell.
_REFUSAL_CELLS = 8
_REFUSALS_PER_CELL = 16

_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
#: Matched whole (``fullmatch``): ``$`` also matches before a final newline,
#: so ``pypi.org\n`` was a host and ``443\n`` a port.
_HOSTNAME_RE = re.compile(rf"(?=.{{1,253}}\Z)(?:{_LABEL}\.)*{_LABEL}")
_PORT_RE = re.compile(r"[0-9]{1,5}")
#: A control character (C0, DEL, C1) other than the tab a header value may
#: hold; the request line and an authority hold no tab either.
_CONTROL = re.compile(r"[\x00-\x08\x0a-\x1f\x7f-\x9f]")
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
#: IPv4-compatible (deprecated, RFC 4291) and IPv4-translated (RFC 2765).
_V4_COMPATIBLE = ipaddress.ip_network("::/96")
_V4_TRANSLATED = ipaddress.ip_network("::ffff:0:0:0/96")
_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authorization",
        "proxy-authenticate",
        "proxy-connection",
        "te",
        "trailer",
        "upgrade",
    }
)

Resolver = Callable[[str, int], Sequence[str]]
Connector = Callable[[tuple[str, int], float], socket.socket]


class ProxyRequestError(ValueError):
    """A request the proxy cannot parse; answered with 400."""


# --------------------------------------------------------------------------- #
#  Policy
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Decision:
    """One destination's verdict. ``code`` is stable and safe to log."""

    allowed: bool
    code: str
    host: str
    addresses: tuple[str, ...] = ()
    #: For ``not_approved``: the :data:`egress_ask.DETAILS` entry saying why.
    detail: str = ""

    def reason_phrase(self) -> str:
        """A one-line reason that survives into the client's error message.

        ``requests``, ``urllib``, ``pip`` and ``curl`` surface a failed
        CONNECT as ``Tunnel connection failed: 403 <reason>`` and drop the
        body, so the instruction has to live here as well.
        """

        host = self.host or "the target host"
        if self.code == "not_allowlisted":
            return (
                f"Forbidden: {host} is not on the OpenAI4S egress allowlist; "
                f"call request_network_access(domain={host})"
            )
        if self.code == "not_approved":
            return _not_approved_phrase(host, self.detail)
        if self.code == "ask_busy":
            return (
                "Forbidden: too many requests are waiting for approval; "
                f"retry {host} once they are answered"
            )
        label = "Bad Gateway" if self.status == 502 else "Forbidden"
        return f"{label}: {_CODE_TEXT.get(self.code, self.code)}"

    @property
    def status(self) -> int:
        """403 for a policy refusal, 502 when an allowed host could not be reached."""

        return 502 if self.code in {"unresolvable", "connect_failed"} else 403

    def body(self) -> str:
        host = self.host or "the target host"
        if self.code == "not_allowlisted":
            return (
                f"OpenAI4S egress proxy: outbound access to {host!r} is not "
                "allowed. A Cell reaches only the hosts in the categories "
                "switched on in Settings -> Network and the domains the user "
                "approved. Ask for this one with the request_network_access "
                f"tool (domain={host!r}, plus a reason), or "
                f"host.request_network_access(domain={host!r}) in a python "
                "cell, then retry. Do not look for another route.\n"
            )
        if self.code == "not_approved":
            return (
                "OpenAI4S egress proxy: "
                + _not_approved_phrase(host, self.detail).removeprefix("Forbidden: ")
                + ".\n"
            )
        return (
            f"OpenAI4S egress proxy: request to {host!r} refused: "
            f"{_CODE_TEXT.get(self.code, self.code)}.\n"
        )


#: H-62: why a held request was not approved, as the 403 says it.
_ASK_DETAIL_TEXT = {
    "refused": "the approval policy refused it",
    "timed_out": "no answer came in time",
    "cancelled": "the turn was stopped",
    "withdrawn": "the request stopped waiting before an answer",
}


def _not_approved_phrase(host: str, detail: str) -> str:
    if detail == "declined":
        return (
            f"Forbidden: the user declined access to {host}; do not retry it "
            "or look for another route"
        )
    if detail == "unattended":
        return (
            f"Forbidden: {host} is not on the OpenAI4S egress allowlist and no "
            "one is attending to approve it"
        )
    why = _ASK_DETAIL_TEXT.get(detail, "it was not approved")
    return (
        f"Forbidden: access to {host} was not approved ({why}); "
        f"call request_network_access(domain={host}) to ask for it"
    )


_CODE_TEXT = {
    "allowed": "allowed",
    "bad_host": "the destination is not a valid host name or address",
    "port": "only ports 80 and 443 are reachable through the egress proxy",
    "egress_off": (
        "the egress mode is off, so Cells have no network through the proxy; "
        "use the Host tools (host.web_fetch / host.web_download)"
    ),
    "network_disabled": "networking is disabled on this OpenAI4S daemon",
    "skill_host_only": (
        "a Skill that declares host-only network is loaded in this session, so "
        "Cell network through the proxy is paused; use the Host tools"
    ),
    "skill_check_unavailable": (
        "the loaded Skills' network requirements could not be checked"
    ),
    "private_address": (
        "the host resolves to a loopback, private, link-local or metadata " "address"
    ),
    "unresolvable": "the host name did not resolve",
    "connect_failed": "no resolved address accepted the connection",
    "not_approved": "the request was not approved",
    "ask_busy": "too many requests are waiting for approval",
}

#: H-63: the reason a refusal gives in a Cell's observation line.
_NOTE_WHY = {
    "not_allowlisted": "not on the network allowlist",
    "port": "only ports 80 and 443 are reachable",
    "private_address": "a loopback, private, link-local or metadata address",
    "skill_host_only": "a loaded host-only Skill pauses cell network",
    "ask_busy": "too many requests were already waiting for approval",
}
_NOTE_NOT_APPROVED = {
    "declined": "the user declined it",
    "unattended": "not on the allowlist, and no one was attending to approve it",
    "refused": "the approval policy refused it",
    "timed_out": "the approval card got no answer in time",
    "cancelled": "the turn was stopped",
    "withdrawn": "the request stopped waiting before an answer",
}
#: Refusals that ``request_network_access`` could turn into an approval.
_NOTE_ASKABLE = frozenset(
    {
        ("not_allowlisted", ""),
        ("not_approved", "timed_out"),
        ("not_approved", "withdrawn"),
    }
)
#: How many hosts the observation line names before "and N more".
_NOTE_HOSTS = 4


def egress_refusal_count(refusals: Any) -> int:
    """How many requests ``egress_refusals`` says the proxy refused (H-64)."""

    total = 0
    for item in refusals if isinstance(refusals, (list, tuple)) else ():
        if not isinstance(item, Mapping):
            continue
        try:
            total += max(1, int(item.get("count") or 1))
        except (TypeError, ValueError):
            total += 1
    return total


def egress_refusal_note(refusals: Iterable[Mapping[str, Any]] | None) -> str:
    """H-63: one plain observation line for what the proxy refused in a Cell.

    A client library hides the proxy's 403 reason (``requests`` reports a
    ``ProxyError``), so the model never read which host was refused or why
    and retried for minutes. ``refusals`` is what the kernel result carries
    as ``egress_refusals``; empty or absent gives ``""``.
    """

    items = [dict(item) for item in refusals or () if isinstance(item, Mapping)]
    total = egress_refusal_count(items)
    if not total:
        return ""
    named: list[str] = []
    askable = declined = False
    for item in items:
        host = str(item.get("host") or "")
        code = str(item.get("code") or "")
        detail = str(item.get("detail") or "")
        if not host:
            continue
        askable = askable or (code, detail) in _NOTE_ASKABLE
        declined = declined or (code, detail) == ("not_approved", "declined")
        why = (
            _NOTE_NOT_APPROVED.get(detail, "it was not approved")
            if code == "not_approved"
            else _NOTE_WHY.get(code) or _CODE_TEXT.get(code, code)
        )
        named.append(f"{host} ({why})")
    hosts = "; ".join(named[:_NOTE_HOSTS])
    if len(named) > _NOTE_HOSTS:
        hosts += f"; and {len(named) - _NOTE_HOSTS} more"
    if askable:
        advice = (
            "to reach a host outside the allowlist, call request_network_access "
            "with the domain and a reason, then retry once the user approves"
        )
    else:
        advice = (
            "request_network_access asks the user for a host outside the "
            "allowlist, but it cannot change these refusals"
        )
    if declined:
        advice += "; do not retry a host the user declined"
    plural = "s" if total != 1 else ""
    return (
        f"[Network] The kernel egress proxy refused {total} request{plural} "
        f"from this cell: {hosts}. Your HTTP client shows this as a proxy error "
        "(for example ProxyError or 'Tunnel connection failed: 403'); it is "
        f"policy, not an outage, so do not retry blindly: {advice}."
    )


def normalize_host(raw: str) -> str:
    """Lowercase a host, strip one trailing dot and IPv6 brackets.

    R8-REV-1: an IPv6 address is returned in the one spelling the network
    rules read it in (``egress.domain_of``): compressed, and the IPv4
    address for a mapped one. The card, the rules, a grant and the dial all
    take the host from here, so a Cell that writes a denied address another
    way (``[2606:4700:4700:0::1111]``, ``[::ffff:1.1.1.1]``) asks about the
    address the deny names.
    """

    host = str(raw or "").strip().lower()
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    if host.endswith(".") and not host.endswith(".."):
        host = host[:-1]
    if ":" in host and _ip_literal(host) is not None:
        from openai4s import egress

        host = egress.domain_of(host)
    return host


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None


def valid_host(host: str) -> bool:
    """A strict host name (letters, digits, hyphens, dots) or an IP literal.

    Strict on purpose: a percent-escape, ``@``, a space or a non-ASCII
    look-alike never reaches the allowlist comparison, so the name that is
    checked is the name that is dialled.
    """

    if not host:
        return False
    if _ip_literal(host) is not None:
        return True
    from openai4s import egress

    if egress.numbers_for_an_address(host):
        # R7-LEAD-6: ``16843009`` is a name to the allowlist and 1.1.1.1 to
        # the resolver, so the name that is checked is not what is dialled.
        return False
    return bool(_HOSTNAME_RE.fullmatch(host))


def parse_authority(text: str) -> tuple[str, int]:
    """``host:port`` (``[v6]:port``) of a CONNECT target. Raises on anything else."""

    if "\t" in str(text or "") or _CONTROL.search(str(text or "")):
        # Not stripped away first: ``pypi.org\t:443`` was read as pypi.org.
        raise ProxyRequestError("malformed authority")
    value = str(text or "").strip()
    if not value or any(ch in value for ch in "@/?#\\ \t%"):
        raise ProxyRequestError("malformed authority")
    if value.startswith("["):
        end = value.find("]")
        if end < 0 or value[end + 1 : end + 2] != ":":
            raise ProxyRequestError("malformed authority")
        host, port_text = value[1:end], value[end + 2 :]
    else:
        host, sep, port_text = value.rpartition(":")
        if not sep or ":" in host:
            raise ProxyRequestError("malformed authority")
    if not _PORT_RE.fullmatch(port_text):
        raise ProxyRequestError("malformed port")
    port = int(port_text)
    if not 0 < port < 65536:
        raise ProxyRequestError("malformed port")
    host = normalize_host(host)
    if not valid_host(host):
        raise ProxyRequestError("malformed host")
    return host, port


def parse_absolute_url(target: str) -> tuple[str, int, str]:
    """``(host, port, authority)`` of an absolute-form ``http://`` target."""

    value = str(target or "")
    if not value.lower().startswith("http://"):
        raise ProxyRequestError("only absolute http:// targets are proxied")
    rest = value[len("http://") :]
    cut = len(rest)
    for marker in "/?#":
        index = rest.find(marker)
        if index >= 0:
            cut = min(cut, index)
    authority = rest[:cut]
    if not authority or "@" in authority:
        raise ProxyRequestError("malformed authority")
    host, port = _authority_with_default(authority, 80)
    return host, port, authority


def _authority_with_default(authority: str, default_port: int) -> tuple[str, int]:
    value = str(authority or "").strip()
    if value.startswith("["):
        explicit = "]:" in value
    else:
        explicit = ":" in value
    return parse_authority(value if explicit else f"{value}:{default_port}")


def _embedded_ipv4(
    addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return addr.ipv4_mapped
        if addr in _NAT64 or addr in _V4_COMPATIBLE or addr in _V4_TRANSLATED:
            # The compatible and translated forms carry the address in the
            # last 32 bits as NAT64 does, and ``ipaddress`` calls both global:
            # ``::7f00:1`` and ``::ffff:0:7f00:1`` passed as public.
            return ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF)
        if addr.sixtofour is not None:
            return addr.sixtofour
    return addr


def address_is_public(
    address: str, host: str = "", *, frame_id: str | None = None
) -> bool:
    """Whether a resolved address may be dialled for ``host``.

    Refuses everything that is not globally routable: loopback, RFC 1918,
    link-local (the 169.254.169.254 metadata service included), CGNAT
    (another cloud's metadata), multicast, reserved and documentation
    ranges, the retired site-local space, and an IPv4 address smuggled
    inside IPv6 (mapped, compatible, translated, NAT64, 6to4). Teredo is
    refused outright. The one
    exception is the Fake-IP DNS bridge (``OPENAI4S_ALLOW_FAKE_IP_DNS``), on
    the same terms as the Host's web tools: a 198.18.0.0/15 answer for an
    allowlisted host *name*.
    """

    try:
        addr = ipaddress.ip_address(str(address).split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.teredo is not None:
        return False
    inner = _embedded_ipv4(addr)
    for candidate in {addr, inner}:
        if candidate.is_multicast or candidate.is_unspecified:
            return False
        if not candidate.is_global:
            if (
                isinstance(candidate, ipaddress.IPv4Address)
                and candidate in _FAKE_IP_NETWORK
                and _fake_ip_allowed(host, frame_id)
            ):
                continue
            return False
        if getattr(candidate, "is_site_local", False):
            # R10-REV-3: fec0::/10, the site-local space RFC 3879 retired.
            # ``ipaddress`` still calls it global, and a network that kept
            # it routes it inward. The Host's web tools and `share import`
            # ask this question too (R8-REV-5), so all three refuse it.
            return False
    return True


def _fake_ip_allowed(host: str, frame_id: str | None = None) -> bool:
    enabled = os.environ.get("OPENAI4S_ALLOW_FAKE_IP_DNS", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }
    if not enabled or not host or _ip_literal(host) is not None:
        return False
    from openai4s import egress

    # R2-13: the session being served, as `_host_on_allowlist` reads it; a
    # proxy thread binds no session of its own.
    return egress.domain_in_allowlist(host, frame_id=frame_id or "")


def _network_disabled() -> bool:
    return os.environ.get("OPENAI4S_ALLOW_NETWORK", "1") in ("0", "false", "no")


def _host_on_allowlist(host: str, frame_id: str | None = None) -> bool:
    """R1-NET-13: grants and saved rules answer only the session being served."""

    from openai4s import egress

    frame = frame_id or ""  # a proxy thread binds no session of its own
    if _ip_literal(host) is not None:
        # An address matches only an exact grant: the catalog's suffix rule
        # is for names, and "2.3.4" must not authorize "10.2.3.4".
        return egress.address_granted(host, frame_id=frame)
    return egress.domain_in_allowlist(host, frame_id=frame)


def _never_asked(host: str) -> bool:
    """A destination no approval may open: loopback names, non-public literals.

    The daemon's own routes (approvals included) live on loopback, so this is
    also what keeps a Cell from reaching them through an approved card.
    Decided without any lookup.
    """

    if host == "localhost" or host.endswith(".localhost"):
        return True
    return _ip_literal(host) is not None and not address_is_public(host)


def _host_only_skill(frame_id: str | None) -> str | None:
    """The first declared ``host_only`` Skill bound to ``frame_id``, if any.

    A ``host_only`` manifest promises that the Skill's helper code reaches
    only its declared domains, and that promise rests on the kernel having
    no network but the Host. The proxy cannot tell helper code from the
    agent's own code in the same interpreter, so while such a Skill is
    loaded the whole kernel loses the proxy -- the conservative side.
    """

    if not frame_id:
        return None
    from openai4s.server.skill_network_admission import bindings_for

    for binding in bindings_for(frame_id):
        capability = binding.capability
        if capability.mode == "host_only" and capability.declaration == "declared":
            return str(binding.skill_id)
    return None


def policy_decision(host: str, port: int, *, frame_id: str | None = None) -> Decision:
    """Everything decided before any DNS lookup, from the live policy."""

    from openai4s import egress

    host = normalize_host(host)
    if not valid_host(host):
        return Decision(False, "bad_host", "")
    if _network_disabled():
        return Decision(False, "network_disabled", host)
    if egress.egress_mode() == "off":
        return Decision(False, "egress_off", host)
    if port not in ALLOWED_PORTS:
        return Decision(False, "port", host)
    if not _host_on_allowlist(host, frame_id):
        return Decision(False, "not_allowlisted", host)
    try:
        if _host_only_skill(frame_id):
            return Decision(False, "skill_host_only", host)
    except Exception:  # noqa: BLE001 - an unknown requirement is not a pass
        return Decision(False, "skill_check_unavailable", host)
    return Decision(True, "allowed", host)


def default_resolver(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to, in the resolver's order, once."""

    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    seen: list[str] = []
    for info in infos:
        address = str(info[4][0])
        if address not in seen:
            seen.append(address)
    return seen


def default_connector(address: tuple[str, int], timeout: float) -> socket.socket:
    """Dial a numeric address (no lookup happens here)."""

    ip, port = address
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.settimeout(timeout)
        sock.connect((ip, port))
    except BaseException:
        sock.close()
        raise
    return sock


def resolve_decision(
    decision: Decision,
    port: int,
    resolver: Resolver = default_resolver,
    *,
    frame_id: str | None = None,
) -> Decision:
    """Resolve an allowed host once and vet every answer."""

    if not decision.allowed:
        return decision
    host = decision.host
    if _ip_literal(host) is not None:
        answers: Sequence[str] = [host]
    else:
        try:
            answers = list(resolver(host, port))
        except (OSError, UnicodeError):
            return Decision(False, "unresolvable", host)
    if not answers:
        return Decision(False, "unresolvable", host)
    if not all(
        address_is_public(address, host, frame_id=frame_id) for address in answers
    ):
        return Decision(False, "private_address", host)
    return Decision(True, "allowed", host, tuple(answers))


# --------------------------------------------------------------------------- #
#  Leases
# --------------------------------------------------------------------------- #


@dataclass
class ProxyLease:
    """One kernel's credential for the proxy. Closing it revokes the token."""

    proxy: "EgressProxy"
    token: str
    port: int
    scope: Callable[[], str | None] | None = None
    _closed: bool = field(default=False, repr=False)
    #: H-63: this kernel's refused requests, per Cell, until the kernel reads them.
    _refusals: OrderedDict[str, dict[tuple[str, str, str], int]] = field(
        default_factory=OrderedDict, repr=False
    )
    _refusal_lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __repr__(self) -> str:  # never print the token
        return f"ProxyLease(port={self.port}, closed={self._closed})"

    @property
    def url(self) -> str:
        """The proxy URL a worker's HTTP(S)_PROXY carries (token included)."""

        return f"http://{PROXY_USER}:{self.token}@127.0.0.1:{self.port}"

    def unix_socket(self) -> str:
        """The proxy's private unix socket (bound on first use)."""

        return self.proxy.unix_socket()

    def frame_id(self) -> str | None:
        if self.scope is None:
            return None
        try:
            value = self.scope()
        except Exception:  # noqa: BLE001 - an unreadable scope is no scope
            return None
        return str(value) if value else None

    def context(self) -> EgressContext | None:
        """The session, running Cell, generation and Store, read now (H-62).

        ``None`` when the kernel is gone. A plain-callable scope (tests, an
        embedder) gives the frame only, which is never enough to ask.
        """

        reader = getattr(self.scope, "context", None)
        if callable(reader):
            try:
                value = reader()
            except Exception:  # noqa: BLE001 - an unreadable scope is no scope
                return None
            return value if isinstance(value, EgressContext) else None
        return EgressContext(frame_id=self.frame_id())

    def record_refusal(self, cell_id: str | None, decision: Decision) -> None:
        """H-63: remember a policy refusal against the Cell that made it.

        Only a 403 that names a host counts (an unreachable allowed host is a
        502, not policy). Bounded: a few Cells, a few distinct refusals each;
        past that only the count grows.
        """

        if not cell_id or not decision.host or decision.status != 403:
            return
        key = (decision.host, decision.code, decision.detail)
        with self._refusal_lock:
            seen = self._refusals.setdefault(cell_id, {})
            self._refusals.move_to_end(cell_id)
            while len(self._refusals) > _REFUSAL_CELLS:
                self._refusals.popitem(last=False)
            if key not in seen and len(seen) >= _REFUSALS_PER_CELL:
                key = ("", "more", "")
            seen[key] = seen.get(key, 0) + 1

    def take_refusals(self, cell_id: str) -> list[dict[str, Any]]:
        """The refusals recorded for ``cell_id``, consumed once (H-63)."""

        with self._refusal_lock:
            seen = self._refusals.pop(cell_id, None) or {}
        return [
            {"host": host, "code": code, "detail": detail, "count": count}
            for (host, code, detail), count in seen.items()
        ]

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.proxy.revoke(self.token)


# --------------------------------------------------------------------------- #
#  Server
# --------------------------------------------------------------------------- #


class EgressProxy:
    """The loopback forward proxy. ``resolver``/``connector`` are injectable
    so tests can route an allowed public answer to a local listener."""

    def __init__(
        self,
        *,
        resolver: Resolver = default_resolver,
        connector: Connector = default_connector,
        max_connections: int = _MAX_CONNECTIONS,
        idle_timeout: float = _IDLE_TIMEOUT_S,
        asks: EgressAsks | None = None,
    ) -> None:
        self.resolver = resolver
        self.connector = connector
        self.idle_timeout = float(idle_timeout)
        #: H-62: the cards held connections wait on under egress mode ``ask``.
        self.asks = asks if asks is not None else EgressAsks()
        self._leases: dict[str, ProxyLease] = {}
        self._lock = threading.Lock()
        self._slots = threading.BoundedSemaphore(max(1, int(max_connections)))
        self._listeners: list[socket.socket] = []
        self._selector: selectors.BaseSelector | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self.port = 0
        self._unix_dir: str | None = None
        #: The private unix socket a bubblewrap kernel's bridge relays to.
        self.unix_path: str | None = None

    # -- lifecycle ---------------------------------------------------------- #

    def start(self) -> int:
        """Bind 127.0.0.1 (and ::1 on the same port when available) and serve."""

        with self._lock:
            if self._thread is not None:
                return self.port
            listeners = self._bind_loopback()
            selector = selectors.DefaultSelector()
            for listener in listeners:
                listener.setblocking(False)
                selector.register(listener, selectors.EVENT_READ)
            self._listeners = listeners
            self._selector = selector
            self.port = listeners[0].getsockname()[1]
            self._thread = threading.Thread(
                target=self._accept_loop,
                name="openai4s-egress-proxy",
                daemon=True,
            )
            self._thread.start()
            return self.port

    @staticmethod
    def _bind_loopback() -> list[socket.socket]:
        # A Seatbelt rule names "localhost:<port>", which matches ::1 as well
        # as 127.0.0.1. Holding the same port on both keeps that allowance
        # from reaching anything but this proxy.
        last_error: OSError | None = None
        for _attempt in range(16):
            v4 = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                v4.bind(("127.0.0.1", 0))
                v4.listen(128)
            except OSError as exc:
                v4.close()
                last_error = exc
                continue
            port = v4.getsockname()[1]
            if not socket.has_ipv6:
                return [v4]
            v6 = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            try:
                v6.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
                v6.bind(("::1", port))
                v6.listen(128)
            except OSError as exc:
                v6.close()
                if exc.errno in {errno.EADDRNOTAVAIL, errno.EAFNOSUPPORT}:
                    return [v4]  # no IPv6 loopback on this host
                v4.close()
                last_error = exc
                continue
            return [v4, v6]
        raise OSError(f"egress proxy could not bind loopback: {last_error}")

    def unix_socket(self) -> str:
        """Also serve on a private unix socket, and return its path.

        A Linux kernel lives in a private network namespace whose loopback is
        its own, so it cannot dial this proxy's TCP port. A path socket is a
        file, not a network endpoint: it is reachable from inside that
        namespace through the sandbox's read-only view of the host, and the
        namespace stays private. The directory is 0700 and the socket 0600;
        the same per-kernel token is still required on every connection.
        """

        self.start()
        with self._lock:
            if self.unix_path is not None:
                return self.unix_path
            import shutil
            import tempfile

            directory = tempfile.mkdtemp(prefix="openai4s-egress-")
            path = os.path.join(directory, "proxy.sock")
            listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                listener.bind(path)
                os.chmod(path, 0o600)
                listener.listen(128)
                listener.setblocking(False)
                if self._selector is None:
                    raise OSError("egress proxy is closed")
                self._selector.register(listener, selectors.EVENT_READ)
            except OSError:
                listener.close()
                shutil.rmtree(directory, ignore_errors=True)
                raise
            self._listeners.append(listener)
            self._unix_dir = directory
            self.unix_path = path
            return path

    def close(self) -> None:
        self._stopping.set()
        self.asks.close()
        with self._lock:
            listeners, self._listeners = self._listeners, []
            selector, self._selector = self._selector, None
            self._leases.clear()
            unix_dir, self._unix_dir = self._unix_dir, None
            self.unix_path = None
        for listener in listeners:
            try:
                listener.close()
            except OSError:
                pass
        if selector is not None:
            try:
                selector.close()
            except Exception:  # noqa: BLE001
                pass
        if unix_dir is not None:
            import shutil

            shutil.rmtree(unix_dir, ignore_errors=True)

    # -- leases ------------------------------------------------------------- #

    def issue(self, *, scope: Callable[[], str | None] | None = None) -> ProxyLease:
        port = self.start()
        token = secrets.token_urlsafe(24)
        lease = ProxyLease(proxy=self, token=token, port=port, scope=scope)
        with self._lock:
            self._leases[token] = lease
        return lease

    def revoke(self, token: str) -> None:
        with self._lock:
            self._leases.pop(token, None)

    def active_leases(self) -> int:
        with self._lock:
            return len(self._leases)

    def _authenticate(self, header: str | None) -> ProxyLease | None:
        if not header:
            return None
        scheme, _, value = header.strip().partition(" ")
        if scheme.lower() != "basic" or not value.strip():
            return None
        try:
            decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError, ValueError):
            return None
        _user, sep, token = decoded.partition(":")
        if not sep or not token:
            return None
        with self._lock:
            leases = list(self._leases.values())
        found = None
        for lease in leases:
            if hmac.compare_digest(lease.token.encode(), token.encode()):
                found = lease
        return found

    # -- serving ------------------------------------------------------------ #

    def _accept_loop(self) -> None:
        while not self._stopping.is_set():
            selector = self._selector
            if selector is None:
                return
            try:
                events = selector.select(timeout=0.5)
            except (OSError, ValueError):
                return
            for key, _mask in events:
                listener = key.fileobj
                try:
                    client, _addr = listener.accept()  # type: ignore[union-attr]
                except (BlockingIOError, InterruptedError):
                    continue
                except OSError:
                    if self._stopping.is_set():
                        return
                    continue
                if not self._slots.acquire(blocking=False):
                    self._reply_and_close(client, 503, "Service Unavailable", "busy\n")
                    continue
                worker = threading.Thread(
                    target=self._serve_client,
                    args=(client,),
                    name="openai4s-egress-proxy-conn",
                    daemon=True,
                )
                try:
                    worker.start()
                except RuntimeError:
                    self._slots.release()
                    self._reply_and_close(client, 503, "Service Unavailable", "busy\n")

    def _serve_client(self, client: socket.socket) -> None:
        upstream: socket.socket | None = None
        try:
            client.setblocking(True)
            client.settimeout(_HEAD_TIMEOUT_S)
            head, rest = _read_head(client)
            if head is None:
                return
            try:
                method, target, version, headers = _parse_head(head)
            except ProxyRequestError:
                _note("deny:bad_request")
                self._reply(client, 400, "Bad Request", "malformed proxy request\n")
                return
            lease = self._authenticate(_header(headers, "proxy-authorization"))
            if lease is None:
                _note("deny:unauthenticated")
                self._reply(
                    client,
                    407,
                    "Proxy Authentication Required",
                    "this proxy serves OpenAI4S kernel workers only\n",
                    extra=('Proxy-Authenticate: Basic realm="openai4s-egress"',),
                )
                return
            if method == "OPTIONS" and target == "*":
                # The sandbox self-test: proves the path and the token without
                # any egress. Not logged; it is not a destination.
                self._reply(client, 200, "OK", "openai4s egress proxy\n")
                return
            try:
                if method == "CONNECT":
                    host, port = parse_authority(target)
                else:
                    host, port, _authority = parse_absolute_url(target)
                    stated = _header(headers, "host")
                    if stated is not None and _authority_with_default(stated, 80) != (
                        host,
                        port,
                    ):
                        # Host-header fronting: the name checked must be the
                        # name the server is asked for.
                        raise ProxyRequestError("Host header does not match")
            except ProxyRequestError:
                _note("deny:bad_request")
                self._reply(client, 400, "Bad Request", "malformed proxy request\n")
                return

            context = lease.context()
            decision = policy_decision(
                host, port, frame_id=context.frame_id if context else None
            )
            if decision.code == "not_allowlisted":
                decision = self._ask(client, lease, context, decision, port)
            approved = decision.code == "approved"
            decision = resolve_decision(
                decision,
                port,
                self.resolver,
                frame_id=context.frame_id if context else None,
            )
            if decision.allowed:
                upstream = self._dial(decision, port)
                if upstream is None:
                    decision = Decision(False, "connect_failed", decision.host)
            if not decision.allowed:
                _note(f"deny:{decision.code}", decision.host, context)
                # Before the reply, so the Cell that waits on it finds it.
                lease.record_refusal(context.cell_id if context else None, decision)
                self._reply(
                    client,
                    decision.status,
                    decision.reason_phrase(),
                    decision.body(),
                    marker="denied",
                )
                return
            _note("allow:approved" if approved else "allow", decision.host, context)
            assert upstream is not None
            if method == "CONNECT":
                client.sendall(
                    f"{version} 200 Connection Established\r\n"
                    f"{MARKER_HEADER}: allowed\r\n\r\n".encode("ascii")
                )
                if rest:
                    upstream.sendall(rest)
            else:
                upstream.sendall(_forward_head(method, target, version, headers))
                if rest:
                    upstream.sendall(rest)
            _relay(client, upstream, self.idle_timeout)
        except (OSError, ValueError):
            return
        finally:
            for sock in (upstream, client):
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass
            self._slots.release()

    def _ask(
        self,
        client: socket.socket,
        lease: ProxyLease,
        context: EgressContext | None,
        decision: Decision,
        port: int,
    ) -> Decision:
        """H-62: under ``ask``, hold a host outside the allowlist for a card.

        Anything that cannot be asked about keeps ``decision`` (the 403
        naming ``request_network_access``): ``allowlist`` mode, a kernel with
        no session or Store, and a request made while no Cell runs. A
        refusal no approval could change is answered before anyone is asked.
        The host is never looked up here: a lookup of an arbitrary name would
        itself carry data out, so only an approved host is resolved, after.
        """

        from openai4s import egress

        host = decision.host
        if egress.egress_mode() != "ask":
            return decision
        if (
            context is None
            or not context.frame_id
            or context.store is None
            or not context.cell_id
        ):
            return decision
        if _never_asked(host):
            return Decision(False, "private_address", host)
        try:
            if _host_only_skill(context.frame_id):
                return Decision(False, "skill_host_only", host)
        except Exception:  # noqa: BLE001 - an unknown requirement is not a pass
            return Decision(False, "skill_check_unavailable", host)
        _note("hold", host, context)
        try:
            client.setblocking(False)  # so the wait can see the client leave
            outcome: AskOutcome = self.asks.hold(
                host=host,
                scheme="https" if port == 443 else "http",
                owner=str(id(lease)),
                context=context,
                still_waiting=lambda: self._withdrawn(client, lease, context),
            )
        finally:
            client.settimeout(_HEAD_TIMEOUT_S)
        if outcome.allowed:
            return Decision(True, "approved", host)
        if outcome.detail == "busy":
            return Decision(False, "ask_busy", host)
        return Decision(False, "not_approved", host, detail=outcome.detail)

    def _withdrawn(
        self, client: socket.socket, lease: ProxyLease, asked: EgressContext
    ) -> str | None:
        """Why a held connection stopped waiting, or ``None`` while it waits."""

        if self._stopping.is_set():
            return "the egress proxy stopped"
        with self._lock:
            if self._leases.get(lease.token) is not lease:
                return "the kernel closed"
        now = lease.context()
        if now is None or now.cell_id != asked.cell_id:
            return "the cell ended"
        if now.generation != asked.generation:
            return "the kernel restarted"
        if _client_gone(client):
            return "the client went away"
        return None

    def _dial(self, decision: Decision, port: int) -> socket.socket | None:
        for address in decision.addresses:
            try:
                upstream = self.connector((address, port), _CONNECT_TIMEOUT_S)
            except OSError:
                continue
            upstream.settimeout(self.idle_timeout)
            return upstream
        return None

    @staticmethod
    def _reply(
        client: socket.socket,
        status: int,
        reason: str,
        body: str,
        *,
        extra: Iterable[str] = (),
        marker: str = "answered",
    ) -> None:
        payload = body.encode("utf-8")
        safe_reason = re.sub(r"[^\x20-\x7e]", "?", reason)[:300]
        lines = [
            f"HTTP/1.1 {status} {safe_reason}",
            f"{MARKER_HEADER}: {marker}",
            "Content-Type: text/plain; charset=utf-8",
            f"Content-Length: {len(payload)}",
            "Connection: close",
            *extra,
        ]
        try:
            client.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii") + payload)
        except OSError:
            pass

    def _reply_and_close(
        self, client: socket.socket, status: int, reason: str, body: str
    ) -> None:
        try:
            client.settimeout(1.0)
            self._reply(client, status, reason, body)
        finally:
            try:
                client.close()
            except OSError:
                pass


def _note(decision: str, host: str = "", context: EgressContext | None = None) -> None:
    """Record one decision: the host, the verdict and who asked, nothing else.

    Two sinks. The module logger, for an embedder that configures logging;
    and the daemon's always-on event file as ``kernel.egress`` (G-4's
    ``kernel.`` family), so ``openai4s logs`` and a diagnostics bundle show
    what a Cell reached and what it was refused. H-64: when the kernel's
    session and running Cell are known they are named (``frame_id``,
    ``cell_id``) -- the proxy runs on its own threads, so the event's
    ``correlation_id`` cannot say. Never a path, query, header, body or
    token -- none is ever passed in.
    """

    if host:
        _LOG.info("egress proxy %s host=%s", decision, host)
    else:
        _LOG.info("egress proxy %s", decision)
    try:
        from openai4s.observability import log_event

        fields = {"decision": decision}
        if host:
            fields["host"] = host
        if context is not None and context.frame_id:
            fields["frame_id"] = context.frame_id
        if context is not None and context.cell_id:
            fields["cell_id"] = context.cell_id
        log_event("kernel.egress", **fields)
    except Exception:  # noqa: BLE001 - a log line must never fail a request
        pass


def _client_gone(client: socket.socket) -> bool:
    """Whether a non-blocking client has closed (or broken) its connection.

    Peeks, so a byte the client sent early is left for the relay.
    """

    try:
        data = client.recv(1, socket.MSG_PEEK)
    except (BlockingIOError, InterruptedError):
        return False
    except OSError:
        return True
    return not data


def _read_head(client: socket.socket) -> tuple[bytes | None, bytes]:
    buffer = bytearray()
    while b"\r\n\r\n" not in buffer:
        if len(buffer) > _MAX_HEAD_BYTES:
            return None, b""
        chunk = client.recv(4096)
        if not chunk:
            return None, b""
        buffer.extend(chunk)
    end = buffer.index(b"\r\n\r\n") + 4
    if end > _MAX_HEAD_BYTES:
        return None, b""
    return bytes(buffer[:end]), bytes(buffer[end:])


def _parse_head(
    head: bytes,
) -> tuple[str, str, str, list[tuple[str, str]]]:
    try:
        text = head.decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 decodes all
        raise ProxyRequestError("undecodable head") from exc
    lines = text.split("\r\n")
    if "\t" in lines[0] or any(_CONTROL.search(line) for line in lines):
        # A bare CR or LF, or any other control character, would reach the
        # origin in the line forwarded to it, where it may end the line: a
        # request line or a header the proxy never read.
        raise ProxyRequestError("control character in the request head")
    request_line = lines[0]
    parts = request_line.split(" ")
    if len(parts) != 3:
        raise ProxyRequestError("malformed request line")
    method, target, version = parts
    if not re.fullmatch(r"[A-Z]{1,16}", method):
        raise ProxyRequestError("malformed method")
    if version not in {"HTTP/1.0", "HTTP/1.1"}:
        raise ProxyRequestError("unsupported version")
    headers: list[tuple[str, str]] = []
    for line in lines[1:]:
        if not line:
            continue
        name, sep, value = line.partition(":")
        if not sep or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
            raise ProxyRequestError("malformed header")
        headers.append((name, value.strip()))
    return method, target, version, headers


def _header(headers: Sequence[tuple[str, str]], name: str) -> str | None:
    wanted = name.lower()
    values = [value for key, value in headers if key.lower() == wanted]
    if len(values) > 1:
        # Two Host or two credential headers: ambiguous, so neither counts.
        return "\x00ambiguous"
    return values[0] if values else None


def _forward_head(
    method: str, target: str, version: str, headers: Sequence[tuple[str, str]]
) -> bytes:
    named_by_connection = {
        token.strip().lower()
        for key, value in headers
        if key.lower() == "connection"
        for token in value.split(",")
        if token.strip()
    }
    kept = [
        f"{key}: {value}"
        for key, value in headers
        if key.lower() not in _HOP_BY_HOP and key.lower() not in named_by_connection
    ]
    lines = [f"{method} {target} {version}", *kept, "Connection: close"]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1")


def _relay(a: socket.socket, b: socket.socket, idle_timeout: float) -> None:
    """Copy bytes both ways until both sides finish or the pair idles out."""

    peer = {a: b, b: a}
    reading = {a: True, b: True}
    selector = selectors.DefaultSelector()
    try:
        for sock in (a, b):
            sock.settimeout(idle_timeout)
            selector.register(sock, selectors.EVENT_READ)
        while reading[a] or reading[b]:
            events = selector.select(timeout=idle_timeout)
            if not events:
                return
            for key, _mask in events:
                sock = key.fileobj
                assert isinstance(sock, socket.socket)
                try:
                    data = sock.recv(_RELAY_CHUNK)
                except OSError:
                    return
                if not data:
                    reading[sock] = False
                    selector.unregister(sock)
                    try:
                        peer[sock].shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                    continue
                try:
                    peer[sock].sendall(data)
                except OSError:
                    return
    finally:
        selector.close()


# --------------------------------------------------------------------------- #
#  The process-wide proxy
# --------------------------------------------------------------------------- #

_SHARED: EgressProxy | None = None
_SHARED_LOCK = threading.Lock()


def shared_proxy() -> EgressProxy:
    """The daemon's one proxy, created (not yet bound) on first use."""

    global _SHARED
    with _SHARED_LOCK:
        if _SHARED is None:
            _SHARED = EgressProxy()
        return _SHARED


def issue_lease(*, scope: Callable[[], str | None] | None = None) -> ProxyLease:
    """A new kernel's lease; binds and starts the proxy the first time."""

    return shared_proxy().issue(scope=scope)


class _OwnerScope:
    """A kernel's session (and, for H-62, its running Cell), read late.

    A weak reference, so a lease never keeps its kernel alive. The CLI sets
    ``dispatcher.frame_id`` after the kernel exists, which is why this is
    read on every call rather than captured.
    """

    __slots__ = ("_ref",)

    def __init__(self, owner: Any) -> None:
        import weakref

        self._ref = weakref.ref(owner)

    def __call__(self) -> str | None:
        kernel = self._ref()
        dispatcher = getattr(kernel, "dispatcher", None) if kernel is not None else None
        value = getattr(dispatcher, "frame_id", None)
        return str(value) if value else None

    def context(self) -> EgressContext | None:
        kernel = self._ref()
        if kernel is None:
            return None
        dispatcher = getattr(kernel, "dispatcher", None)
        frame = getattr(dispatcher, "frame_id", None)
        cell = getattr(kernel, "executing_cell_id", None)
        return EgressContext(
            frame_id=str(frame) if frame else None,
            cell_id=str(cell) if isinstance(cell, str) and cell else None,
            generation=getattr(kernel, "generation", None),
            store=getattr(dispatcher, "store", None),
        )


def owner_frame_scope(owner: Any) -> Callable[[], str | None]:
    """The session a kernel serves, read late through its dispatcher."""

    return _OwnerScope(owner)


def proxy_environment(lease: ProxyLease | None) -> dict[str, str]:
    """The variables a worker and its children need to use ``lease``.

    Both spellings, because the clients disagree: curl (and so R's
    ``download.file`` and ``git``) reads only the lowercase ``http_proxy``,
    urllib prefers lowercase, and pip, conda and ``requests`` accept either.
    Loopback is excluded so a local URL fails at the sandbox rather than
    being sent to the proxy, which would refuse it anyway.
    """

    if lease is None:
        return {}
    from openai4s.kernel.environment import egress_proxy_variables

    return egress_proxy_variables(lease.url)


def cell_approvals_in_effect() -> list[dict[str, Any]]:
    """R1-NET-5: approvals given once on a Cell's card that its Cell, still
    running, can use (``host``, ``root_frame_id``, ``cell_id``)."""

    proxy = _SHARED
    if proxy is None:
        return []
    with proxy._lock:
        leases = list(proxy._leases.values())
    running: set[tuple[str, str]] = set()
    for lease in leases:
        context = lease.context()
        if context is None or not context.cell_id:
            continue
        running.add((root_frame(context.store, context.frame_id), context.cell_id))
    return [
        {"host": host, "root_frame_id": root, "cell_id": cell}
        for root, host, cell in proxy.asks.cell_approvals()
        if (root, cell) in running
    ]


def reachable_summary() -> dict[str, Any]:
    """What a Cell may reach through the proxy right now (for the prompt/UI)."""

    from openai4s import egress

    categories = [
        str(item["name"]) for item in egress.category_state() if item.get("enabled")
    ]
    return {
        "categories": categories,
        "granted": sorted(egress.granted_domains()),
        "ports": sorted(ALLOWED_PORTS),
        "mode": egress.egress_mode(),
    }


def team_mode() -> bool:
    try:
        from openai4s.execution_principal import team_mode_active

        return bool(team_mode_active())
    except Exception:  # noqa: BLE001 - unknown is treated as team (no proxy)
        return True


#: Every ``state`` and ``reason`` :func:`expected_cell_network` can answer.
CELL_NETWORK_STATES = frozenset({"open", "proxy", "none", "no_cells"})
CELL_NETWORK_REASONS = frozenset(
    {
        "raw_network_or_no_sandbox",
        "egress_off",
        "network_disabled",
        "team_mode",
        "seatbelt_loopback_proxy",
        "bubblewrap_unix_socket_bridge",
        "wsl_no_bridge",
        "unsupported_backend",
        "sandbox_setting_invalid",
        "sandbox_unavailable",
        "allowlist_needs_sandbox",
        "platform_unsupported",
    }
)
#: How a sandbox lets a Cell reach the proxy, by the backend's name.
_PROXY_REASONS = {
    "seatbelt": "seatbelt_loopback_proxy",
    "bubblewrap": "bubblewrap_unix_socket_bridge",
}


def expected_cell_network(posture: Mapping[str, Any] | None = None) -> dict[str, str]:
    """What a new local kernel's Cells can reach here, before one has started.

    ``posture`` is :func:`openai4s.kernel.constraints.expected_posture`'s.
    Starts nothing and opens no socket: it puts that posture through the rules
    a kernel's start and a Cell's admission go through. ``state`` is one of:

    ``open``
        no enforced sandbox, or raw network allowed: Cells may dial anything;
    ``proxy``
        raw network blocked, allowlisted HTTP(S) through this proxy;
    ``none``
        raw network blocked and no proxy;
    ``no_cells``
        no Cell runs: the kernel does not start, or every Cell is refused.

    ``reason`` says why. ``if_self_test_fails`` is the ``state`` where the
    sandbox does not prove itself when the kernel starts. It is the same as
    ``state`` when nothing hangs on that, or when this process has already seen
    the self-test; where it differs, the answer is only what is configured, and
    a running kernel's sandbox status is the one that was measured.
    """

    if posture is None:
        from openai4s.kernel.constraints import expected_posture

        posture = expected_posture()
    seen = posture.get("self_test_passed")
    state, reason = _cell_network_given(posture, self_test_passed=seen is not False)
    if seen is None:
        otherwise, _reason = _cell_network_given(posture, self_test_passed=False)
    else:
        otherwise = state
    return {"state": state, "reason": reason, "if_self_test_fails": otherwise}


def _cell_network_given(
    posture: Mapping[str, Any], *, self_test_passed: bool
) -> tuple[str, str]:
    """The state and its reason, for a self-test that ends this way."""

    from openai4s import egress, platform_support
    from openai4s.security import sandbox

    label = str(posture.get("backend") or "").lower()
    backend = next((name for name in _PROXY_REASONS if name in label), label)
    isolated = posture.get("isolated")
    if isolated is None:
        isolated = team_mode()
    try:
        status = sandbox.settled_status(
            mode=sandbox._sandbox_mode(str(posture.get("mode") or "")),
            isolated=bool(isolated),
            backend=backend or None,
            self_test_passed=self_test_passed,
            allow_network=bool(posture.get("raw_network")),
        )
    except sandbox.SandboxConfigurationError:
        return "no_cells", "sandbox_setting_invalid"
    except sandbox.SandboxUnavailableError:
        return "no_cells", "sandbox_unavailable"
    if not platform_support.is_supported():
        return "no_cells", "platform_unsupported"
    if egress.cell_admission_refusal(status) is not None:
        return "no_cells", "allowlist_needs_sandbox"
    if status.network_policy != "blocked":
        return "open", "raw_network_or_no_sandbox"
    refused = sandbox.no_egress_proxy(backend=backend, isolated=bool(isolated))
    if refused is not None:
        return "none", refused[0]
    return "proxy", _PROXY_REASONS[backend]


__all__ = [
    "ALLOWED_PORTS",
    "CELL_NETWORK_REASONS",
    "CELL_NETWORK_STATES",
    "Decision",
    "EgressProxy",
    "MARKER_HEADER",
    "PROXY_USER",
    "ProxyLease",
    "ProxyRequestError",
    "address_is_public",
    "default_connector",
    "default_resolver",
    "egress_refusal_count",
    "egress_refusal_note",
    "expected_cell_network",
    "issue_lease",
    "normalize_host",
    "owner_frame_scope",
    "parse_absolute_url",
    "parse_authority",
    "policy_decision",
    "proxy_environment",
    "cell_approvals_in_effect",
    "reachable_summary",
    "resolve_decision",
    "shared_proxy",
    "team_mode",
    "valid_host",
]
