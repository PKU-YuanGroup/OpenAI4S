"""Outbound domain allowlist — the host-stamped network egress fence.

The policy is an **outbound domain allowlist**: science APIs (NCBI, UniProt,
RCSB, EBI, OpenAlex, CrossRef, arXiv), package indexes (PyPI, conda, CRAN,
Bioconductor, npm) and data repositories (GEO, SRA, ENA, CELLxGENE) are reachable;
everything else returns a proxy 403 and the agent must call
``request_network_access(domain=...)`` to widen the fence.

This module is the **host-stamped outbound allowlist** enforced at the Host
tool boundary (``host.web_fetch`` / ``host.web_search`` and, at capability
issuance, ``host.bash``). The OS kernel sandbox (Seatbelt/bubblewrap in
``openai4s.security.sandbox``) is a separate layer: it denies raw sockets from
the scientific worker so these Host tools remain the intended network path.
A Skill ``capabilities.network`` manifest describes intended destinations; it
never calls ``grant_domain`` and never widens this allowlist. It is:

* **host-stamped** — the allowlist is owned by the host process; the agent can only
  *request* a widening through the gated ``request_network_access`` tool, which the
  permission broker routes to the user. The agent cannot widen it unilaterally.
* **fail-open when unconfigured** — the mode defaults to ``off``
  (``OPENAI4S_EGRESS``), so nothing changes for an install that relies on
  "networking is ON". Set ``OPENAI4S_EGRESS=allowlist`` to enforce.

Matching is suffix-based by default: an allowlist entry ``ncbi.nlm.nih.gov`` also
authorizes ``eutils.ncbi.nlm.nih.gov`` and ``sra-download.ncbi.nlm.nih.gov``
(subdomains), but never ``evilncbi.nlm.nih.gov`` (the boundary dot is required).
Credential-bearing managed integrations opt into exact-host matching instead.
"""

from __future__ import annotations

import contextlib
import contextvars
import fnmatch
import functools
import os
import re
import threading
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from typing import Any

# --------------------------------------------------------------------------- #
#  Canonical allowlist — the single source of truth for both enforcement and
#  the Settings → Network display in the gateway. Entries are BASE domains by
#  default; subdomains match by suffix (see `_host_matches`), so eutils./
#  sra-download./rest. hosts are covered without listing every one. Managed
#  authenticated origins opt into exact matching below.
# --------------------------------------------------------------------------- #
EGRESS_GROUPS: list[dict] = [
    {
        "name": "Scientific databases",
        "enabled": True,
        "domains": [
            "ncbi.nlm.nih.gov",  # NCBI (+ E-utilities, GEO, SRA subdomains)
            "ebi.ac.uk",  # EBI (+ ENA, Europe PMC subdomains)
            "uniprot.org",  # UniProt (+ rest.uniprot.org)
            "rcsb.org",  # RCSB PDB (+ files./data. subdomains)
            "ensembl.org",  # Ensembl (+ rest.ensembl.org)
            "openalex.org",  # OpenAlex (+ api.openalex.org)
            "string-db.org",  # STRING protein association networks
            "bindingdb.org",  # BindingDB protein-ligand affinities
            "crossref.org",  # CrossRef (+ api.crossref.org)
        ],
    },
    {
        "name": "Literature & preprints",
        "enabled": True,
        "domains": [
            "arxiv.org",  # arXiv (+ export.arxiv.org)
            "biorxiv.org",  # bioRxiv / medRxiv (+ api.biorxiv.org)
            "doi.org",  # DOI resolver used by literature-review HEAD probes
            "pubmed.ncbi.nlm.nih.gov",
            "europepmc.org",
            "semanticscholar.org",  # (+ api.semanticscholar.org)
        ],
    },
    {
        "name": "Package indexes",
        "enabled": True,
        "domains": [
            "pypi.org",
            "files.pythonhosted.org",  # PyPI
            "anaconda.org",
            "repo.anaconda.com",  # conda
            "conda.anaconda.org",
            "conda-forge.org",
            "r-project.org",  # CRAN (cran./cloud.)
            "bioconductor.org",  # Bioconductor
            "npmjs.org",
            "npmjs.com",
            "registry.npmjs.org",  # npm
            "github.com",
            "raw.githubusercontent.com",  # source installs
            "codeload.github.com",
            "objects.githubusercontent.com",
        ],
    },
    {
        "name": "Data repositories",
        "enabled": True,
        "domains": [
            "ftp.ncbi.nlm.nih.gov",  # GEO / SRA downloads
            "sra-download.ncbi.nlm.nih.gov",
            "trace.ncbi.nlm.nih.gov",
            "cellxgene.cziscience.com",  # CELLxGENE (+ datasets./api.)
            "ftp.ebi.ac.uk",  # ENA / ArrayExpress
            "zenodo.org",  # Zenodo public dataset metadata
        ],
    },
    {
        "name": "Professional datasets",
        "enabled": True,
        # Exact host, not the Volcengine parent domain or a child host: this
        # authenticated connector must not widen the general outbound fence.
        "exact": True,
        "domains": ["datapro.hqd.cn-beijing.volces.com"],
    },
    {
        "name": "Web search",
        "enabled": True,
        "exact_domains": [
            "open.feedcoopapi.com",
            "ollama.com",
            "ydc-index.io",
            "mcp.parallel.ai",
            "api.tavily.com",
            "api.specstream.ai",
        ],
        "domains": [
            # Exact authenticated Doubao Search upstream.  Keep this narrower
            # than feedcoopapi.com so the Agent Plan credential cannot be sent
            # to sibling services through an allowlist match.
            "open.feedcoopapi.com",
            "ollama.com",
            # You.com: keyless tier, and the exact host that receives YDC_API_KEY.
            "api.you.com",
            "ydc-index.io",
            "mcp.parallel.ai",
            # Tavily's fixed endpoint; it receives the Tavily key.
            "api.tavily.com",
            # SpecStream's fixed endpoint; it receives SPECSTREAM_API_KEY.
            "api.specstream.ai",
            "bing.com",
            "duckduckgo.com",
            "html.duckduckgo.com",
            "lite.duckduckgo.com",
            "mojeek.com",
        ],
    },
]


class EgressBlocked(RuntimeError):
    """Raised when an outbound request targets a domain outside the allowlist
    (allowlist mode only). Carries a proxy-403-style message the agent can
    recover from by calling ``host.request_network_access``."""


# Domains widened at runtime via an approved request_network_access call. Process
# -scoped (not persisted); the permission broker persists the *approval rule*, so
# a re-request after a daemon restart re-grants without re-prompting. Guarded by a
# lock because host.bash / host.web_fetch can run on background cell threads.
_RUNTIME_GRANTS: set[str] = set()
_LOCK = threading.Lock()


def egress_mode() -> str:
    """Current enforcement mode: ``"allowlist"`` or ``"off"`` (the default).

    Read fresh from the environment on every call (mirroring
    ``webtools.network_allowed``) so a UI/toggle or a test that flips
    ``OPENAI4S_EGRESS`` takes effect without rebuilding the config singleton.
    Any unrecognized value degrades to ``off`` (fail-open)."""
    val = (os.environ.get("OPENAI4S_EGRESS", "off") or "off").strip().lower()
    return (
        "allowlist"
        if val in ("allowlist", "allow_list", "on", "1", "enforce")
        else "off"
    )


#: What an input method types for a full stop: ideographic, fullwidth, halfwidth.
_IDEOGRAPHIC_STOPS = {0x3002: ".", 0xFF0E: ".", 0xFF61: "."}
#: The full-width forms of the printable ASCII characters and of the space
#: (U+FF01..U+FF5E, U+3000): what an input method left in full-width mode
#: types for them.
_FULLWIDTH_ASCII = {
    0x3000: " ",
    **{code: chr(code - 0xFEE0) for code in range(0xFF01, 0xFF5F)},
}
#: Characters a screen shows nothing for, which a paste brings along: the soft
#: hyphen, the zero-width space and joiners, direction marks and overrides,
#: the word joiner and the invisible operators, the byte-order mark, the
#: variation selectors, the tag characters. Unicode's default-ignorable code
#: points, without the letters that only print blank (the Hangul fillers).
#: Written out so that a rule reads the same on every interpreter:
#: ``unicodedata`` knows only the Unicode version its Python was built with.
#: R7-REV-5: the Khmer inherent vowels and the reserved U+FFF0..U+FFF8 are
#: among them and were left out of the table.
_UNSEEN = dict.fromkeys(
    code
    for first, last in (
        (0x00AD, 0x00AD),
        (0x034F, 0x034F),
        (0x061C, 0x061C),
        (0x17B4, 0x17B5),
        (0x180B, 0x180F),
        (0x200B, 0x200F),
        (0x202A, 0x202E),
        (0x2060, 0x206F),
        (0xFE00, 0xFE0F),
        (0xFEFF, 0xFEFF),
        (0xFFF0, 0xFFF8),
        (0x1BCA0, 0x1BCA3),
        (0x1D173, 0x1D17A),
        (0xE0000, 0xE0FFF),
    )
    for code in range(first, last + 1)
)


#: What a zone id holds (RFC 6874's ``unreserved``): an interface's name or index.
_ZONE_ID = re.compile(r"[0-9A-Za-z._~-]+")
#: A URL's scheme (RFC 3986): a letter, then letters, digits, ``+`` ``-`` ``.``.
_SCHEME = re.compile(r"[A-Za-z][0-9A-Za-z+.-]*")


def _ipv6(text: str) -> bool:
    """Whether ``ipaddress`` reads ``text`` as an IPv6 address, whatever its zone id."""

    if text.count(":") < 2:
        return False
    import ipaddress

    try:
        return ipaddress.ip_address(text).version == 6
    except ValueError:
        return False


def _bare_ipv6(text: str) -> bool:
    """Whether ``text`` is an IPv6 address written without brackets.

    R6-REV-8: with a zone id, one made of the characters an interface's name
    or index is written in. ``ipaddress`` takes any text after the ``%``, so
    an "address" could end in a bracket, a space or an input method's stop,
    and a request could name a host no reader of a rule expects.
    """

    _address_part, zoned, zone = text.partition("%")
    if zoned and not _ZONE_ID.fullmatch(zone):
        return False
    return _ipv6(text)


def _one_spelling(text: str) -> str:
    """The one spelling of the IPv6 address ``text`` is (R8-REV-1).

    ``text`` is what :func:`_ipv6` takes for an address, with a zone id or
    none. An address has many spellings -- leading zeros, ``::`` for any run
    of zero groups, the last 32 bits in dotted form -- and a resolver hands
    the client one address for all of them. Read as typed, each was a host
    of its own: a deny for ``2606:4700:4700::1111`` said nothing about
    ``[2606:4700:4700:0::1111]``, and a grant of one did not answer the
    other.

    An IPv4-mapped address is the IPv4 address the system dials for it, so
    a rule for ``1.1.1.1`` is the rule for ``::ffff:1.1.1.1``. Any other is
    its compressed form (RFC 5952). A zone id stays where it names a link,
    on a link-local or multicast address; elsewhere it is not part of the
    host. NAT64 and 6to4 addresses are IPv6 destinations and stay so.
    """
    import ipaddress

    bare, _zoned, zone = text.partition("%")
    address = ipaddress.IPv6Address(bare)
    mapped = address.ipv4_mapped
    if mapped is not None:
        # The IPv4 address, not what ``compressed`` writes for a mapped one
        # (``::ffff:1.1.1.1``): the rule for it is the rule for ``1.1.1.1``.
        return str(mapped)
    spelled = address.compressed
    if zone and (address.is_link_local or address.is_multicast):
        return f"{spelled}%{zone}"
    return spelled


def _address(text: str) -> str:
    """The IPv6 address ``text`` is, without the dots after it, or "" (R6-REV-8).

    A dot or an input method's stop after an address is the end of a
    sentence, as it is after a name. With one, ``2001:db8::1.`` was no
    address, and a request for it was read as the host ``2001``; after a
    zone id it was part of the zone, so ``fe80::1%eth0.`` was a host with a
    dot at its end, which a rule is never stored with.
    """

    address = text.translate(_IDEOGRAPHIC_STOPS).rstrip(".")
    return _one_spelling(address) if _bare_ipv6(address) else ""


def _asked_address(text: str) -> str:
    """The IPv6 address a request for ``text`` is checked as, or "" (R6-REV-8).

    :func:`_address`, and an address whose zone id is no interface's name
    without that zone. A request is read the way a client is about to dial
    it, and a client may dial whatever ``ipaddress`` takes for an address.
    Read as a name, it would be checked as the text before its first colon
    (``fe80``); read as the address, it needs the address's own grant, and
    it is a host a rule can name.
    """

    address = _address(text)
    if address:
        return address
    bare, zoned, _zone = text.partition("%")
    return _one_spelling(bare) if zoned and _ipv6(text) else ""


#: Characters no host a client dials is written with. A request's host
#: never holds one.
_NO_HOST_HAS = "/]@#?["

#: R10-REV-1: the longest name a host has, and the longest label in one (RFC
#: 1035: 253 characters as a name is written, 63 between two dots). The IDNA
#: and Punycode codecs take time that grows with the square of a label's
#: length, and nothing here bounded what they were handed: a host of one
#: label of four thousand CJK characters (12 KB) cost a fetch twelve
#: seconds, and a redirect to one of nearly sixty thousand characters under
#: ``xn--`` cost thirty-four seconds where a deny rule for the tool existed.
#: No resolver answers for a longer name, so one is read as it is written
#: and is not requested (``webtools._require_one_reading``).
LONGEST_HOST_NAME = 253
_LONGEST_LABEL = 63


def _norm(host: str) -> str:
    """Lowercase a bare hostname and strip a trailing dot / :port.

    R1-NET-12: an international name becomes its ASCII (IDNA) form, the name
    a client dials and the kernel egress proxy is asked about, so
    ``bücher.example`` and ``xn--bcher-kva.example`` are one grant. A name
    the codec cannot encode is kept as written (it cannot be dialled either).

    R7-REV-4: so is a name whose ASCII form is no host. The codec folds
    compatibility forms first, and a full-width bracket is a bracket to it:
    ``https://［x/`` was checked as the host ``[x``, which a rule the Network
    page leaves out as matching nothing (``[*``) answered.
    """
    h = (host or "").strip().lower()
    if h.startswith("[") and "]" in h:  # IPv6 literal [::1]:8080
        inner = h[1 : h.index("]")]
        return _asked_address(inner) or inner
    address = _asked_address(h)
    if address:
        # R3-NET-5: ``urlsplit(...).hostname`` drops the brackets; cutting at
        # the first ":" made every address in 2001::/16 the one host "2001".
        return address
    h = h.split(":", 1)[0]
    if not h.isascii():
        # R4-LEAD-1, R5-REV-2: the IDNA codec reads "。" "．" "｡" as the dot
        # between two labels, and at the end of a name they are an input
        # method's full stop. Read here, before the trailing dots go: left to
        # the codec, one came back as a trailing dot, and two (or one after a
        # dot) as an empty label it refuses -- the name was kept as typed,
        # equalled no host, and a deny rule typed that way denied nothing.
        h = h.translate(_IDEOGRAPHIC_STOPS)
    h = h.rstrip(".")
    if not h.isascii():
        try:
            if len(h) > LONGEST_HOST_NAME:
                # R10-REV-1: not handed to the codec. Kept as written, like
                # a name the codec refuses.
                raise UnicodeError("longer than a host's name")
            # Stripped again: the codec drops a soft hyphen or a zero-width
            # space, and what stood behind one may be a space.
            spelled = h.encode("idna").decode("ascii").strip().rstrip(".")
            if not any(ch in spelled for ch in _NO_HOST_HAS):
                h = spelled
        except UnicodeError:
            if not h.translate(_UNSEEN).replace(".", "").strip():
                # R6-REV-7: nothing a screen shows and nothing a client can
                # dial is no host. Kept as written, a zero-width space was a
                # host a request could name and a rule could be stored as.
                return ""
    return h


def _checked_as(host: str) -> str:
    """The name a host already cut out of its URL is checked as (R7-REV-1).

    :func:`_norm` without its reading of a port or of brackets. A client
    has taken those, so a colon left in the text is part of an address or
    of a name nothing resolves, never the start of a port.
    """

    h = (host or "").strip().lower()
    address = _asked_address(h)
    if address:
        return address
    if ":" in h or h.startswith("["):
        return h
    return _norm(h)


def _decoded_text(authority: str) -> str:
    """The text a client takes for the host in a URL's authority, or "".

    R7-REV-1: a client decodes the authority's percent-escapes and only
    then looks for the port, after the last colon outside a bracket
    (``urllib.request`` and ``http.client``; ``requests`` and curl decode a
    host's letters and digits too). ``""`` where what follows that colon is
    no number, or the host holds a space or a control character.
    """

    text = urllib.parse.unquote(authority.rpartition("@")[2])
    colon = text.rfind(":")
    if colon > text.rfind("]"):
        port = text[colon + 1 :]
        if port and not (port.isascii() and port.isdigit()):
            return ""
        text = text[:colon]
    if text[:1] == "[" and text[-1:] == "]":
        text = text[1:-1]
    if any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in text):
        return ""
    return text


def _decoded_host(authority: str) -> str:
    """The host a request to a URL with this authority is checked as, or "".

    :func:`_decoded_text`, read as a request's host is. ``""`` where that is
    no host: it holds a character none is written with, or a colon that is
    not an address's.
    """

    host = _checked_as(_decoded_text(authority))
    if any(ch in host for ch in _NO_HOST_HAS + "\\"):
        return ""
    if ":" in host and not _asked_address(host):
        return ""
    return host


def domain_of(target: str) -> str:
    """Extract the hostname from a URL, bare domain, or ``host:port`` string.

    R7-REV-1: a URL's host is read with its percent-escapes decoded, as the
    client that dials it reads it. Left in, ``http://gr%61nted.example/``
    was checked as ``gr%61nted.example`` and fetched from
    ``granted.example``: a deny rule for that host did not apply to it, and
    an approval card named a host nobody dials. Text with no scheme is a
    host's name, where a ``%`` is a character of the name or the start of
    an address's zone id.
    """
    t = (target or "").strip()
    if not t:
        return ""
    if _asked_address(t):
        # R3-NET-5: ``urlsplit`` reads a bare address's first group as the
        # host and the rest as a port.
        return _norm(t)
    is_url = "://" in t
    if not is_url:
        t = "//" + t  # let urlsplit read it as a netloc rather than a path
    try:
        parts = urllib.parse.urlsplit(t)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if is_url and "%" in parts.netloc:
        # Where the decoded text is no host, the reading is the one with
        # the escapes in it: no rule for a host matches that, and the
        # address check refuses a URL read two ways (:func:`reads_as`).
        return _decoded_host(parts.netloc) or _norm(host)
    return _norm(host)


def reads_as(url: str, host: str) -> bool:
    """Whether a request to ``url`` is checked as ``host``, the host it dials.

    ``host`` is a client's own answer for ``url`` (``webtools._dialled_host``).
    False is a URL the rules read as one host and the client would send to
    another: one with a ``user@`` urllib takes for part of the name, an
    escape that decodes to a character no host has, or a form one of the two
    parsers reads and the other refuses. False too where the rules read no
    host at all: :func:`check_url` asks nothing about such a URL, so it is
    not one to send.
    """

    read = domain_of(url)
    return bool(read) and read == _checked_as(host)


#: One part of an IPv4 address the way a resolver's ``inet_aton`` reads one:
#: decimal, octal, or hex after ``0x``.
_NUMBER = re.compile(r"0x[0-9a-f]*|[0-9]+")


def numbers_for_an_address(host: str) -> bool:
    """Whether ``host`` is numbers that are not an address in dotted form (R7-LEAD-6).

    A resolver reads ``16843009``, ``0x01010101``, ``1.1.257`` and
    ``01.01.01.01`` as the IPv4 address 1.1.1.1, and ``2130706433`` and
    ``127.1`` as loopback: one to four parts, each decimal, octal or hex.
    The client dials that address, and the rules read the text. A rule
    denying ``1.1.1.1`` said nothing about ``http://16843009/``, and an
    approval for the number opened an address nobody was asked about.

    Which numbers a resolver takes is the platform's own (macOS reads one
    past 2**32 modulo 2**32, and ``08`` as eight; glibc refuses both), so
    none is read here as its address. True is a host to refuse: no name
    anyone can register is numbers in every part, and an address is written
    ``a.b.c.d``.
    """

    labels = (host or "").lower().rstrip(".").split(".")
    if not all(_NUMBER.fullmatch(label) for label in labels):
        return False
    import ipaddress

    try:
        ipaddress.IPv4Address(".".join(labels))
    except ValueError:
        return True
    return False


# --- How a rule's text is read (R9-RULE-1) -----------------------------------
# What follows, to `_typed_before_its_port`, is the branch's reading of the
# text typed for a rule, as it stands there. 1.0.x stores no network rule and
# stores a tool's rule as it was typed; of these functions it asks one thing,
# `deny_readings`: the texts a deny or an ask for `web_fetch` / `web_download`
# is matched as (`storage.permissions._names_the_host_of`). Their docstrings
# speak of a rule being *stored* that way because that is what the branch
# does with them as well.


def rule_names_host(pattern: str) -> bool:
    """Whether a saved rule's pattern is a host rather than a glob (R2-16).

    A rule that names a host is a grant of it (:func:`_approved_by_rule`). A
    glob opens no host by itself: it answers a request without a card, and
    what that request puts in effect is a grant bound to the asking session.
    """

    named = str(pattern or "")
    return bool(named) and not any(ch in named for ch in "*?[")


def _glob_tokens(pattern: str) -> list[tuple[str, str]]:
    """``pattern`` in the pieces the matcher's ``fnmatch`` reads it in.

    ``("wild", "*")`` or ``("wild", "?")``, ``("class", body)``, or
    ``("literal", ch)``. A class of one character is that character written
    so that it is no wildcard -- ``[*]``, ``[[]`` -- and is given as the
    literal it is. A ``[`` that no ``]`` closes is a literal to ``fnmatch``
    and is one here.
    """

    return [(kind, value) for kind, value, _written in _glob_pieces(pattern)]


def _glob_pieces(pattern: str) -> list[tuple[str, str, str]]:
    """:func:`_glob_tokens`, each with the text it is written as (R9-REV-5).

    That text is one character, or a bracket group: ``[`` to its ``]``,
    whether the group is a class or one character.
    """

    pieces: list[tuple[str, str, str]] = []
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        i += 1
        if ch in "*?":
            pieces.append(("wild", ch, ch))
            continue
        if ch == "[":
            j = i
            if j < n and pattern[j] == "!":
                j += 1
            if j < n and pattern[j] == "]":
                j += 1
            while j < n and pattern[j] != "]":
                j += 1
            if j < n:
                body = pattern[i:j]
                i = j + 1
                kind = "literal" if len(body) == 1 else "class"
                pieces.append((kind, body, "[" + body + "]"))
                continue
        pieces.append(("literal", ch, ch))
    return pieces


def rule_pattern(pattern: str) -> str:
    """How a saved ``request_network_access`` rule's pattern is stored (R3-NET-6).

    The card and the Host tools ask about a host as a client dials it
    (R1-NET-12) and a rule is matched against that ask as written, so a
    pattern typed in the card's box or on Settings -> Permissions
    (``Example.ORG``, ``example.org:443``, a URL, a raw international name)
    matched nothing: listed as a grant, it opened nothing; as a deny, it
    denied nothing. A pattern naming a host is stored as that host (a
    leading dot, "this name and below", is the name, which covers the names
    below it already); a bracketed IPv6 address as the address; a glob in
    lower case. A pattern with a path and no scheme (``10.0.0.0/8``) names
    no host and is kept as written. So is a pattern of only spaces
    (R3-NET-7): it named nothing, and stripped to the empty pattern it was
    read as ``*``, a rule for every request.

    R5-REV-1, R5-REV-2: an input method's stops are read as the ASCII one
    wherever they are typed, and a URL is stored as its host whatever
    follows it. What is stored is never wider than the ASCII spelling of
    what was typed: only the empty pattern and a star alone are stored as
    ``*``, and only a pattern typed with a wildcard is stored as a glob.

    R6-REV-7: a pattern is read in its ASCII spelling
    (:func:`_ascii_spelling`). Typed with the input method in full-width
    mode, or pasted with a character that has no visible form, a glob was
    kept with those characters in it and matched nothing
    (``*.ｂlocked.example``, or ``*.blocked.example`` with a soft hyphen in
    it), and so was a name with a full-width colon before its port.

    R6-REV-3: what follows a host's colon is a port, or the text names no
    host and is kept as typed (:func:`_named_host`). ``2001:db8::1`` with
    one character too many was stored as the host ``2001``: an allow opened
    that name, and a deny closed that name and not the address.

    R6-REV-4: a pattern that begins with a bracket group holding a colon is
    read as a bracketed address. When it is not one, or other text follows
    it, its bracket is stored as a literal (``[[]``, the matcher's spelling
    for one): no host begins with a bracket, so the rule matches none. Kept
    as typed it was a character class: ``[::1]*``, an easy slip for
    ``[::1]:*``, answered every host that begins with ``1`` or ``:``.

    R7-LEAD-8: what is stored is the text it would be stored as again. Three
    kinds of text were not, and were stored first as a host no request
    names: a dot before an international name in a URL or after an ``@``
    (the IDNA codec refused the name, which was kept raw), a space and a dot
    between a name and its colon, and a character a screen shows nothing
    for written as an escape in a URL's host. A fourth, a URL with an input
    method's stop in its scheme and a wildcard in its path, was kept whole
    as a glob.

    R8-REV-2: a glob typed with a port is stored as the glob, as a name
    typed with one is stored as the name (:func:`_glob_before_its_port`).
    ``*.blocked.example:443`` and ``blocked.example:*`` were kept whole and
    asked for a colon after a name, which no request's host has.

    R8-REV-3: an international label in a glob is stored in its ASCII form
    where it holds no wildcard (:func:`_ascii_labels`), as it is in a name.

    R9-REV-2: a URL is read without the stop of the sentence it was pasted
    from, whatever its authority holds. With an IPv6 host in its brackets,
    or a wildcard before an ``@``, the text was taken for a glob before
    that stop was looked for: ``https://[::1]:443.`` was kept, as a deny
    denied nothing, and as an allow was stored a second time as the address.

    R9-REV-5: a character class is stored in lower case only where that
    matches no more than the class as typed does in either case
    (:func:`_class_in_lower_case`). ``[0-Z]`` in lower case has ``_`` in
    it, ``[_-A]`` matches nothing and ``[_-a]`` three characters, and the
    lower case of a capital I with a dot is ``i`` and a combining dot: an
    allow typed with such a class opened hosts it did not name.
    """

    typed = str(pattern or "").strip()
    if not typed:
        return str(pattern or "") or "*"
    text = _ascii_spelling(typed).strip()
    if not text:
        # Only characters with no visible form: it names nothing, and the
        # empty pattern is the matcher's ``*``. Kept as typed, like spaces.
        return typed
    if text == "*":
        return text
    if text.startswith("["):
        address, closed, after = text[1:].partition("]")
        if closed and ":" in address:
            # R5-REV-1: read here, not by ``urlsplit``, which refuses anything
            # after the bracket that is not a port. ``[::1]。`` (an input
            # method's full stop) then named no host and this returned the
            # empty pattern, the matcher's ``*``: an allow typed that way
            # answered every host, and a deny refused every one.
            address = address.translate(_IDEOGRAPHIC_STOPS).rstrip(".")
            after = after.translate(_IDEOGRAPHIC_STOPS).rstrip(".")
            if _bare_ipv6(address) and (not after or _is_port(after)):
                return _one_spelling(address).lower()
            return _glob_pattern("[[]" + text[1:])
    if "://" in text:
        # R5-REV-2: a URL names its host whatever its path or query holds;
        # "?" and "[" there made it a glob, kept whole, that matched nothing.
        # R7-LEAD-8: with a stop in its scheme too, where a dot may stand.
        url = text.translate(_IDEOGRAPHIC_STOPS)
        # R9-REV-2: and without the stop of the sentence it was pasted
        # from. That stop went only from a text with no wildcard or bracket
        # (the last line below), and a URL has one in its authority around
        # an IPv6 host or before an ``@``. ``https://[::1]:443.`` named no
        # host -- ``443.`` is no port -- and went on as a glob: typed as a
        # deny it denied nothing.
        host = _named_host(url) or _named_host(url.strip("."))
        if host:
            return host
    if not rule_names_host(text):
        named = _typed_before_its_port(text)
        if named:
            # R8-REV-2: the glob, as ``example.org:443`` is the name. What
            # stood before the port is stored as it would be typed alone
            # (R9-REV-5: as it was typed, for a class is judged in the case
            # it was typed in).
            return rule_pattern(named)
        return _glob_pattern(text)
    if "/" in text and "://" not in text:
        return text
    # A name is stored as a host or kept as typed, never as a glob: the IDNA
    # codec spells other compatibility forms ("﹡") as wildcards too. The
    # dots go from both ends here: ``_norm`` drops them from the end of a
    # name, but "::1。" with its stop is no address to it.
    return _named_host(text.translate(_IDEOGRAPHIC_STOPS).strip(".")) or text


def deny_rule_pattern(pattern: str) -> str:
    """How a deny or an ask typed for ``request_network_access`` is stored (R7-REV-6).

    As :func:`rule_pattern` stores it, unless it is typed with a character
    class and stored as a glob: then it is kept in its ASCII spelling, as
    typed. What :func:`rule_pattern` does with a class is right for an
    allow, which is never wider than what was typed, and made a deny
    narrower: ``[!:]*`` denied every host name, and stored as ``[[]!:]*``
    (R6-REV-4) it denied none, with nothing to say so. So did ``[!A-Z]*``
    in lower case. The gate reads a pattern both as it is stored and as a
    network rule is stored (R7-REV-3), so kept this way the rule denies
    what either reading matches.

    R9-REV-6: kept without its port, as a glob is stored (R8-REV-2). The
    second reading dropped the port of a text kept with one, except where
    the class stands first and holds a colon: that text is read as a
    bracketed address that is none (R6-REV-4) and its port stays on it. So
    ``[!:]*.evil.example:443`` matched nothing in either reading, and
    denied nothing where the same text without the port denied.
    """

    stored = rule_pattern(pattern)
    text = _ascii_spelling(str(pattern or "")).strip()
    if rule_names_host(stored):
        return stored
    if any(kind == "class" for kind, _body in _glob_tokens(text)):
        named = _typed_before_its_port(text)
        # What stood before the port is stored as it would be typed alone,
        # so that what is stored is stored the same again.
        return deny_rule_pattern(named) if named else text
    return stored


@functools.lru_cache(maxsize=1024)
def deny_readings(pattern: str) -> tuple[str, ...]:
    """What a deny or an ask for the card matches besides its own text (R9-REV-5).

    An allow answers where its readings agree, and a deny or an ask where
    any of them matches (R7-REV-3): it is never narrower than the text
    typed for it, and never narrower than it was. So it is read

    * as a network rule is stored (:func:`rule_pattern`, R7-REV-3);
    * as a deny typed with its text is stored today
      (:func:`deny_rule_pattern`, R9-REV-6);
    * with every character class in lower case, which is how a glob was
      stored before a class was judged (R9-REV-5) and what a host, asked
      about in lower case, is matched by for a class typed in capitals;
    * and with its classes as typed and the text around them in lower
      case: ``[!A-Z]*.Example.ORG`` denies ``x.example.org``.
    """

    kept = deny_rule_pattern(pattern)
    read = [rule_pattern(pattern), kept]
    if not rule_names_host(kept):
        read += [_glob_pattern(kept, str.lower), _glob_pattern(kept, str)]
    return tuple(read)


@functools.lru_cache(maxsize=1024)
def asked_readings(host: str) -> tuple[str, ...]:
    """The spellings of its name a host is asked about for a deny or an ask (R9-REV-3).

    A name typed for a rule is stored as Python's codec spells it
    (R1-NET-12), and that codec follows IDNA 2003. IDNA 2008 spells four
    characters another way: a sharp s, which is ``ss`` in 2003, a final
    sigma, which is a sigma, and the zero-width non-joiner and joiner,
    which are dropped. ``requests``, ``httpx`` and a curl built with
    libidn2 follow 2008: for the German word for a street under ``.de``
    they dial ``xn--strae-oqa.de``, and a deny typed with that word is
    stored as ``strasse.de``. The two are two names to a resolver, so with
    a rule allowing every host the name that was typed stayed open to
    those clients.

    So besides the host as the client named it, a deny or an ask is asked
    about the name its ``xn--`` labels stand for, as IDNA 2003 spells it.
    An allow is not: it opens the one name it stores.

    R9-LINUX-2: as a rule spells it, that is: in lower case first, then by
    the codec. The codec lowers a letter itself, but which letters is not
    the same in every interpreter. Python 3.12.16 follows RFC 3454 to the
    letter and leaves a capital alone whose small letter is newer than
    Unicode 3.2 (Cherokee, Georgian, Osage, Adlam, a capital sharp s:
    several hundred letters); 3.12.14 lowers those by today's tables. A
    client that sends such a capital sends a name the first reads as
    itself, and the deny stored for it, in small letters, was not asked
    about.

    The labels are read one by one, and a label that is no name is kept as
    the client wrote it: one that does not decode, one that stands for a
    name in ASCII, which neither standard writes that way (``xn--abc-`` is
    not ``abc``, and ``xn--`` alone is not a label with nothing in it), and
    one with a stop in what it stands for.

    R10-REV-1: and one longer than a label can be, which is not decoded.
    What is kept in the cache is the host that was asked about: whoever
    asks keeps to :data:`LONGEST_HOST_NAME`
    (``storage.permissions._names_the_host_of``).
    """

    if "xn--" not in host:
        return (host,)
    read = ".".join(_label_in_idna_2003(label) for label in host.split("."))
    return (host,) if read == host else (host, read)


def _label_in_idna_2003(label: str) -> str:
    """A label as IDNA 2003 spells the name it stands for, or the label (R9-REV-3)."""

    if not label.startswith("xn--") or len(label) > _LONGEST_LABEL:
        return label
    try:
        name = label[4:].encode("ascii").decode("punycode")
        spelled = name.lower().encode("idna").decode("ascii")
    except ValueError:
        # What follows ``xn--`` stands for no name: a UnicodeError, which
        # is one of these.
        return label
    return label if name.isascii() or "." in spelled else spelled


def _ascii_spelling(text: str) -> str:
    """A rule's pattern as it reads on the screen it was typed on (R6-REV-7).

    The full-width forms of the ASCII characters are those characters: an
    input method left in full-width mode types every one of them that way,
    the wildcards, the colon and the brackets included. Characters a screen
    shows nothing for (:data:`_UNSEEN`: a zero-width space or joiner, a
    direction mark, a soft hyphen, a byte-order mark) are dropped: a paste
    brings them along and nobody sees them.
    """

    return text.translate(_FULLWIDTH_ASCII).translate(_UNSEEN)


def _is_port(text: str) -> bool:
    """Whether ``text`` is a colon and a port: a number, a star for any, or none.

    A number as ``urlsplit`` takes one after a name: ASCII digits (other
    scripts' are digits to ``str.isdigit`` too) that read as 65535 at most.
    """

    port = text[1:]
    if text[:1] != ":":
        return False
    if port in ("", "*"):
        return True
    if not (port.isascii() and port.isdigit()):
        return False
    try:
        return int(port) <= 65535
    except ValueError:  # more digits than ``int`` reads
        return False


#: What may stand around a host's name and is no part of it: dots, and the
#: spaces between them. An input method's stops are dots by then.
_AROUND_A_NAME = re.compile(r"\A[\s.]+|[\s.]+\Z")


def _named_host(text: str) -> str:
    """The host a rule's text names, or "" when it names none (R6-REV-3).

    :func:`domain_of` reads a request the way a client is about to dial it,
    and takes whatever stands before the first colon for the host. A rule is
    held to more: what follows the colon is a port. A dot before the name of
    a URL's host goes the way it does from a name typed alone.

    And what stands before ``://`` is a scheme. Python 3.10's ``urlsplit``
    takes any run of scheme characters for one (``.``, ``1``) and a later
    one does not, so ``.://[::1]`` was stored as the address by the one and
    kept as typed by the other.
    """

    scheme, separator, rest = text.partition("://")
    if separator:
        # R8-REV-4: the scheme in lower case, as text that is no URL is
        # stored. A Kelvin sign is no scheme character and is a ``k`` in
        # lower case: with one before ``https://a/x?y`` the text was no URL,
        # was stored as the glob ``khttps://a/x?y``, and stored again was
        # that URL's host.
        scheme = scheme.lower()
        if not _SCHEME.fullmatch(scheme):
            return ""
        text = scheme + separator + rest
    address = _address(text)
    if address:
        return address.lower()
    if _asked_address(text):
        # An address whose zone id is no interface's name. A request for the
        # same text is checked as the address, so a rule is not read as
        # what ``urlsplit`` makes of it (``fe80::1%eth0@if5``: the host
        # ``if5``).
        return ""
    try:
        parts = urllib.parse.urlsplit(text if separator else "//" + text)
        named, _port = parts.hostname or "", parts.port
    except ValueError:
        return ""
    if separator and "%" in parts.netloc and _decoded_host(parts.netloc):
        # R7-REV-1: a URL typed for a rule is read as a request for it is,
        # its host's escapes decoded. Kept, the rule named a host no request
        # is checked as, and a deny pasted from an address bar denied nothing.
        # The text, not the request's reading of it: a rule is held to more
        # (an address whose zone id is no interface's name is no host to it).
        named = _decoded_text(parts.netloc).lower()
    if ":" in named:
        # Between a URL's brackets: an address, or no host. Cut at its first
        # colon, ``http://[fe80::1%25a+b]/`` was the name ``fe80``.
        return _address(named).lower()
    # R7-LEAD-8: what stands around a name goes before the IDNA codec reads
    # it. To the codec a dot before the name is an empty label, and it
    # refuses the whole name: ``https://.bücher.example/`` was stored raw,
    # a host no request names. So was a name with a character a screen shows
    # nothing for, written as an escape; typed, such a character is dropped.
    named = named.translate(_UNSEEN).translate(_IDEOGRAPHIC_STOPS)
    # R8-REV-4: and from around what the codec gives back. It reads a dot in
    # other forms too (a one-dot leader, an ellipsis, a small full stop),
    # and a space that stood beside one was left at the name's end: stored
    # with it, the rule named no host, and stored again it lost the space.
    host = _AROUND_A_NAME.sub("", _norm(_AROUND_A_NAME.sub("", named)))
    return host if host and rule_names_host(host) else ""


def _glob_pattern(text: str, group: Callable[[str], str] | None = None) -> str:
    """How a glob typed for a network rule is stored (R3-NET-6, R5-REV-2).

    In lower case, with an input method's stops as the dots they stand for.
    A dot at the end is dropped where a letter or digit comes before it, as
    it is from a host name: ``*.blocked.example。`` was only lowercased and,
    as a deny, denied nothing. After a wildcard it is kept: ``*.`` matches
    no host and ``*`` matches every one, and the rule stored is never wider
    than the one typed.

    R8-REV-3: with each international label in its ASCII form
    (:func:`_ascii_labels`), and the dot at the end judged on that text,
    which is the text stored. Judged on the label as typed, ``*.é-.`` kept
    its dot as ``*.xn----9fa.`` and lost it when it was stored again.

    R9-REV-5: a bracket group is spelled by ``group``, and an allow's is
    put in lower case only where that is no wider
    (:func:`_class_in_lower_case`).
    """

    spelled = _in_lower_case(text, group or _class_in_lower_case)
    spelled = spelled.translate(_IDEOGRAPHIC_STOPS)
    glob = _ascii_labels(spelled)
    bare = glob.rstrip(".")
    return bare if bare[-1:].isalnum() else glob


def _in_lower_case(text: str, group: Callable[[str], str]) -> str:
    """``text`` in lower case, with each bracket group as ``group`` spells it.

    With ``str.lower`` for ``group`` this is ``text.lower()``: the text
    between two groups is put in lower case in one piece, wildcards and
    all, so that a letter whose lower case depends on its neighbours gets
    the neighbours it has.
    """

    out: list[str] = []
    plain: list[str] = []
    for _kind, _value, written in _glob_pieces(text):
        if len(written) > 1:
            out += ["".join(plain).lower(), group(written)]
            plain = []
        else:
            plain.append(written)
    out.append("".join(plain).lower())
    return "".join(out)


#: Visible ASCII as a request's host is written: with no capital letter.
_A_HOST_IS_WRITTEN_IN = "".join(
    chr(code) for code in range(0x21, 0x7F) if not chr(code).isupper()
)

#: The Kelvin sign: with A-Z, the only characters whose lower case is one
#: ASCII character.
_KELVIN = chr(0x212A)


def _in_group(ch: str, group: str) -> bool:
    """Whether the matcher takes ``ch`` for the bracket group ``group``."""

    try:
        return fnmatch.fnmatchcase(ch, group)
    except re.error:
        return False


@functools.lru_cache(maxsize=4096)
def _class_in_lower_case(group: str) -> str:
    """A bracket group of a glob as an allow stores it (R9-REV-5).

    A glob is stored in lower case because a request names its host in
    lower case (R3-NET-6). Lower case is not the same class, though:

    * a range that ends on a capital reaches further -- ``[0-Z]`` is the
      digits, seven signs and the capitals, and ``[0-z]`` has ``_`` and
      five more signs;
    * an empty range becomes one -- ``[_-A]`` matches nothing, and
      ``[_-a]`` matches ``_``, a backtick and ``a``;
    * a letter becomes two characters -- the lower case of a capital I
      with a dot is ``i`` and a combining dot, so that letter in brackets,
      which no host is written with, became a class that matches ``i``;
    * a negated range turns over -- ``[!Z-a]`` leaves ``a`` and ``_`` out,
      and ``[!z-a]``, with nothing in its range, matches every character.

    What the group was typed to name is judged over the ASCII characters a
    host is written in (:data:`_A_HOST_IS_WRITTEN_IN`): a character the
    group matches as typed, or matches written as a capital. Not the
    second for a negated group, which names what it leaves out. The group
    is stored in lower case where that matches none but those, as it
    always was, and as typed otherwise. An allow is never wider than what
    was typed.
    """

    group = group.translate(_IDEOGRAPHIC_STOPS)
    lowered = group.lower()
    if lowered == group:
        return group
    negated = group.startswith("[!")

    def named(ch: str) -> bool:
        if _in_group(ch, group):
            return True
        if negated or not ch.islower():
            return False
        capitals = ch.upper() + (_KELVIN if ch == "k" else "")
        return any(_in_group(capital, group) for capital in capitals)

    if all(named(ch) for ch in _A_HOST_IS_WRITTEN_IN if _in_group(ch, lowered)):
        return lowered
    return group


#: A label in its ASCII form: what the IDNA codec makes of a name's label,
#: where that is something a host is written with. An underscore is not a
#: letter, digit or hyphen, and names are written with one (``_dmarc``).
_ASCII_LABEL = re.compile(r"[a-z0-9_-]+")


def _ascii_labels(glob: str) -> str:
    """``glob`` with each international label in its ASCII form (R8-REV-3).

    A request for ``shop.bücher.example`` is asked about under the name a
    client dials, ``shop.xn--bcher-kva.example`` (R1-NET-12), and a rule
    that names a host is stored under that name. A glob was only put in
    lower case: ``*.bücher.example`` kept the raw label, which no host a
    client dials is spelled with. As a deny it denied nothing, and as an
    allow it was a rule in effect that opened nothing.

    A label is spelled by the codec that spells a request's host, where
    the codec makes a label of it (:data:`_ASCII_LABEL`). An ASCII label it
    gives back as it is. It makes none of a label with a wildcard or a
    character class in it, which is kept: the ASCII form of part of a label
    is no part of the label's ASCII form. Nor of one it reads a wildcard or
    a dot into, from a compatibility form: what is stored is never wider
    than what was typed.

    The whole glob is kept where its labels cannot be told apart, with a
    dot in a character class, and where it has a colon or a slash and so
    matches no host: with a label respelled, ``ü.https://https://*`` began
    with what reads as a URL's scheme, and stored again it was the host
    ``https``.
    """

    if ":" in glob or "/" in glob:
        return glob
    if any(kind == "class" and "." in body for kind, body in _glob_tokens(glob)):
        return glob
    labels = []
    for label in glob.split("."):
        try:
            spelled = label.encode("idna").decode("ascii")
        except UnicodeError:
            spelled = ""
        labels.append(spelled if _ASCII_LABEL.fullmatch(spelled) else label)
    return ".".join(labels)


#: What a request's host holds before its last colon, when it has a colon at
#: all. Only an IPv6 address has one (:func:`domain_of` cuts a name at its
#: first), it is read in its compressed lower-case spelling
#: (:func:`_one_spelling`), and its zone id comes after every colon.
_BEFORE_AN_ADDRESS_S_LAST_COLON = frozenset("0123456789abcdef:")


def _glob_before_its_port(text: str) -> str:
    """The glob typed before a port in ``text``, or "" (R8-REV-2).

    ``example.org:443`` typed for a rule is stored as ``example.org``
    (R3-NET-6): a rule is matched against a host, and a host has no port. A
    glob typed the same way was kept whole. ``*.blocked.example:443`` and
    ``blocked.example:*`` then asked for a colon after a name, which no
    request's host has: as a deny each denied nothing, and as an allow each
    was listed as a rule in effect and opened nothing.

    What follows the last colon is a port (:func:`_is_port`: so no bracket
    closes after that colon, and it is no part of a character class), and
    before it stands text that no address holds there -- a dot, a hyphen, a
    letter past ``f``. A glob with only hex digits before the colon, or
    none (``2001:*``, ``fe80*:1``, ``*:443``), may be an address's and is
    kept as typed: read as a port, ``*:443`` would be stored as ``*``, a
    rule for every host. So is one with a second colon, a space, or a
    character no host is written with before it: it matched nothing as
    typed and is left to say so.
    """

    glob = text.lower().translate(_IDEOGRAPHIC_STOPS)
    bare = glob.rstrip(".")
    if bare[-1:].isalnum():
        glob = bare
    name, colon, port = glob.rpartition(":")
    if not colon or not _is_port(colon + port):
        return ""
    literal = [value for kind, value in _glob_tokens(name) if kind == "literal"]
    if any(ch.isspace() or ch in _NO_HOST_HAS + ":" for ch in literal):
        return ""
    if all(ch in _BEFORE_AN_ADDRESS_S_LAST_COLON for ch in literal):
        return ""
    return name


def _typed_before_its_port(text: str) -> str:
    """``text`` without the port :func:`_glob_before_its_port` reads, or "" (R9-REV-6).

    In the spelling it was typed in, with an input method's stops as dots:
    what a deny typed with a character class keeps (R7-REV-6). Whether a
    port stands there is judged as it is for an allow, on the text in lower
    case. Where one does, the stops after it go with it.
    """

    if not _glob_before_its_port(text):
        return ""
    return text.translate(_IDEOGRAPHIC_STOPS).rpartition(":")[0]


def _host_matches(host: str, allowed: str) -> bool:
    """True if `host` equals `allowed` or is a subdomain of it. The leading dot on
    the suffix check keeps `evilncbi.nlm.nih.gov` from matching `ncbi.nlm.nih.gov`."""
    return host == allowed or host.endswith("." + allowed)


def builtin_domains() -> frozenset[str]:
    """Flattened base domains from EGRESS_GROUPS."""
    return frozenset(_norm(d) for g in EGRESS_GROUPS for d in g.get("domains", []))


def exact_builtin_domains() -> frozenset[str]:
    """Built-ins whose authorization does not extend to child hosts.

    Most catalog entries intentionally cover a service's documented
    subdomains. Credential-bearing managed integrations are different: their
    request code uses one fixed origin, so the policy must name that origin
    exactly rather than granting an attacker-controlled child label too.
    """

    exact: set[str] = set()
    for group in EGRESS_GROUPS:
        if group.get("exact"):
            exact.update(_norm(d) for d in group.get("domains", []))
        exact.update(_norm(d) for d in group.get("exact_domains", []))
    return frozenset(exact)


def granted_domains() -> frozenset[str]:
    """Domains widened at runtime via approved request_network_access calls."""
    with _LOCK:
        return frozenset(_RUNTIME_GRANTS)


def domain_in_allowlist(host_or_url: str) -> bool:
    """Whether a host is in the built-in or explicitly granted catalog.

    Unlike :func:`domain_allowed`, this answer does not depend on whether
    allowlist enforcement is currently enabled.  The distinction matters for
    WSL Fake-IP DNS compatibility: accepting a synthetic 198.18.0.0/15 answer
    is safe only for a domain the host already knows or the user explicitly
    granted, even when the general egress policy is otherwise ``off``.
    """

    host = domain_of(host_or_url)
    if not host:
        return False
    exact = exact_builtin_domains()
    if host in exact:
        return True
    runtime = granted_domains()
    allowed = (builtin_domains() - exact) | (runtime - exact)
    return any(_host_matches(host, item) for item in allowed)


def grant_domain(domain: str) -> str:
    """Widen the allowlist with `domain` (called AFTER the permission broker
    approves a request_network_access). Returns the normalized domain stored."""
    d = domain_of(domain) or _norm(domain)
    if d:
        with _LOCK:
            _RUNTIME_GRANTS.add(d)
    return d


def revoke_domain(domain: str) -> None:
    d = domain_of(domain) or _norm(domain)
    with _LOCK:
        _RUNTIME_GRANTS.discard(d)


def reset_grants() -> None:
    """Clear all runtime grants (test hook / a full network-lockdown reset)."""
    with _LOCK:
        _RUNTIME_GRANTS.clear()


def domain_allowed(host_or_url: str) -> bool:
    """Whether an outbound request to this host/URL is permitted.

    Fail-open: ``off`` mode → always True; an unparseable target → True (let the
    request fail on its own rather than mis-block).

    The unparseable case is kept here rather than inherited from
    :func:`domain_in_allowlist`, which is deliberately fail-*closed*. Callers
    of this function read a False as "an existing hard policy refuses this",
    and `permissions.py` turns that into a Guardian hard deny plus a durable
    audit row. A scheme-bearing target with no host (``file:///abs/path``) is
    not an egress decision at all, so answering it with a denial names a
    policy that never issued."""
    if egress_mode() != "allowlist":
        return True
    if not domain_of(host_or_url):
        return True
    return domain_in_allowlist(host_or_url)


def blocked_message(domain: str) -> str:
    """The proxy-403-style soft error an agent sees for a blocked domain."""
    d = domain or "the target host"
    return (
        f"proxy 403: outbound network access to {d!r} is blocked by the egress "
        f"allowlist (OPENAI4S_EGRESS=allowlist). This domain is not on the "
        f"science / package-index / data-repository allowlist. Call "
        f"host.request_network_access(domain={d!r}) to ask the user to approve "
        f"widening it."
    )


def blocked_error(domain: str) -> dict:
    """Single-key soft-fail dict (openai4s host-tool contract)."""
    return {"error": blocked_message(domain)}


def _skill_refusal(host: str) -> str:
    """The refusal for a host a bound Skill manifest does not declare."""

    try:
        from openai4s.server.skill_network_admission import (
            undeclared_destination_reason_for_frame,
        )

        return undeclared_destination_reason_for_frame(host)
    except Exception:  # noqa: BLE001 - the wording must not decide the refusal
        return f"skill host_only manifest does not declare destination {host!r}"


def check_url(url: str) -> None:
    """Raise EgressBlocked if `url`'s domain is outside the allowlist. No-op in
    ``off`` mode. Called per redirect hop by webtools so a public → blocked
    redirect is still caught.

    When the request being served was made by a bound ``host_only`` Skill's
    own helper code (``skill_network_admission.frame_scope``), the destination
    must also be in that Skill's declared domain list. Every other request
    keeps the session's policy. The extra constraint only narrows; it never
    grants a host the allowlist would refuse.
    """
    try:
        from openai4s.server.skill_network_admission import constrain_check_url

        blocked_by_skill = constrain_check_url(url)
    except (
        Exception
    ):  # noqa: BLE001 - missing admission must not fail open on a bound skill
        blocked_by_skill = None
        # If a host_only Skill is bound and the extra check cannot run, refuse.
        try:
            from openai4s.server import skill_network_admission as _sna

            if _sna.active_host_only_domains() is not None:
                raise EgressBlocked(
                    "skill host_only domain constraint unavailable; request blocked"
                )
        except EgressBlocked:
            raise
        except Exception:  # noqa: BLE001
            blocked_by_skill = None
    if blocked_by_skill:
        raise EgressBlocked(_skill_refusal(blocked_by_skill))
    if egress_mode() != "allowlist":
        return
    host = domain_of(url)
    if host and not domain_allowed(host):
        raise EgressBlocked(blocked_message(host))


#: R9-RULE-2: what refuses a redirect hop of the request being served. The
#: Host dispatcher binds the deny of the tool the call is for; ``None``
#: refuses no hop.
_REDIRECT_REFUSER: contextvars.ContextVar[Callable[[str], None] | None] = (
    contextvars.ContextVar("openai4s_redirect_refuser", default=None)
)


@contextlib.contextmanager
def redirect_hops_refused_by(refuse: Callable[[str], None] | None) -> Iterator[None]:
    """Ask ``refuse(url)`` about every redirect hop followed in this block.

    R9-RULE-2: ``refuse`` raises :class:`EgressBlocked` for a hop that is not
    to be followed, and returns for any other. Binding ``None`` clears an
    outer binding: the rule belongs to the call being served, never to
    whoever called it.
    """

    token = _REDIRECT_REFUSER.set(refuse)
    try:
        yield
    finally:
        _REDIRECT_REFUSER.reset(token)


def check_redirect_hop(url: str) -> None:
    """:func:`check_url` for a hop a redirect leads to, and what the call
    being served refuses of it (:func:`redirect_hops_refused_by`)."""

    check_url(url)
    refuse = _REDIRECT_REFUSER.get()
    if refuse is not None:
        refuse(url)


# Match explicit http(s) URLs; stop at shell metacharacters/quotes/whitespace so a
# `curl https://x.org/a && rm y` only extracts the URL, not the rest of the line.
_URL_RE = re.compile(r"https?://[^\s'\"|;>)`]+", re.I)


def command_domains(command: str) -> list[str]:
    """The unique http(s) URL-domains named in a shell command, policy-free.

    Pure extraction (no mode/allowlist consultation) so the kernel-local
    `host.bash` can collect the domains in the worker and ask the HOST for the
    verdict — the runtime grants (`request_network_access`) and the live
    `OPENAI4S_EGRESS` toggle exist only in the host process."""
    out: list[str] = []
    for m in _URL_RE.finditer(command or ""):
        host = domain_of(m.group(0))
        if host and host not in out:
            out.append(host)
    return out


def scan_command(command: str) -> str | None:
    """Best-effort static egress check for host.bash: return the first http(s)
    URL-domain in `command` that the allowlist would block, else None.

    This is defense-in-depth only and is not the Skill-network boundary.
    Static URL patterns in a command produce an audit-oriented hint here;
    Cell admission and shell capability issuance enforce Skill manifests
    against the measured OS sandbox (``openai4s.security.sandbox``) plus
    this allowlist. It catches the common
    `curl`/`wget`/`pip install <url>`/`git clone https://…` shapes."""
    if egress_mode() != "allowlist":
        return None
    for host in command_domains(command):
        if not domain_allowed(host):
            return host
    return None


EGRESS_BOUNDARY_UNAVAILABLE = "egress_boundary_unavailable"

_BOUNDARY_REASON = (
    "OPENAI4S_EGRESS=allowlist admits a new Cell only when this kernel's OS "
    "sandbox has proven it blocks raw network: macOS Seatbelt or Linux "
    "bubblewrap, with enforced true, self-test passed, and network_policy "
    "blocked. OPENAI4S_KERNEL_SANDBOX=auto admits the Cell when that "
    "self-test passes; OPENAI4S_KERNEL_SANDBOX=enforce refuses to start "
    "instead of degrading. Set OPENAI4S_EGRESS=off to admit Cells without "
    "that proof. Remote kernels are always refused under allowlist."
)

_BOUNDARY_REMEDY = (
    "Use macOS Seatbelt or Linux bubblewrap. OPENAI4S_KERNEL_SANDBOX=auto "
    "admits a Cell when the self-test reports enforced, self_test_passed, "
    "and network_policy blocked; set OPENAI4S_KERNEL_SANDBOX=enforce to "
    "refuse to start instead of degrading.",
    "Set OPENAI4S_EGRESS=off to admit Cells without a proven raw-network block.",
    "Remote kernels are refused for as long as OPENAI4S_EGRESS=allowlist.",
)

_SANDBOX_PROJECTION_KEYS = (
    "mode",
    "state",
    "backend",
    "enforced",
    "self_test_passed",
    "network_policy",
)


class EgressBoundaryUnavailable(RuntimeError):
    """Allowlist mode cannot prove this kernel blocks raw network."""

    stable_reason = _BOUNDARY_REASON
    stable_remedy = _BOUNDARY_REMEDY

    def __init__(self, decision: Mapping[str, Any]) -> None:
        payload = dict(decision)
        code = str(payload.get("code") or EGRESS_BOUNDARY_UNAVAILABLE)
        reason = str(payload.get("reason") or self.stable_reason)
        payload["code"] = code
        payload["reason"] = reason
        self.code = code
        self.decision = payload
        super().__init__(f"{code}: {reason}")


def cell_admission_refusal(sandbox_status: Any) -> dict[str, Any] | None:
    """Refuse a new Cell unless allowlist mode has a proven raw-network block.

    ``None`` means the Cell may proceed: egress is off, or ``boundary_holds``
    is true. Any other posture returns a decision dict and does not raise.
    """

    if egress_mode() != "allowlist":
        return None
    from openai4s.security.sandbox import boundary_holds

    if boundary_holds(sandbox_status):
        return None
    return _boundary_decision(sandbox_status)


def _project_sandbox(sandbox_status: Any) -> dict[str, Any]:
    projected = {key: None for key in _SANDBOX_PROJECTION_KEYS}
    values: Mapping[str, Any] | None
    if isinstance(sandbox_status, Mapping):
        values = sandbox_status
    elif sandbox_status is not None and hasattr(sandbox_status, "to_dict"):
        raw = sandbox_status.to_dict()
        values = raw if isinstance(raw, Mapping) else None
    else:
        values = None
    if values is None:
        return projected
    for key in _SANDBOX_PROJECTION_KEYS:
        if key in values:
            projected[key] = values[key]
    return projected


def _boundary_decision(sandbox_status: Any) -> dict[str, Any]:
    return {
        "code": EGRESS_BOUNDARY_UNAVAILABLE,
        "reason": _BOUNDARY_REASON,
        "egress_mode": egress_mode(),
        "sandbox": _project_sandbox(sandbox_status),
        "remedy": list(_BOUNDARY_REMEDY),
    }


# Host-wrapped forms. The code token alone is not enough: a Cell can write it
# into a worker's stderr, and that tail is glued onto
# ``kernel worker exited unexpectedly:``.
_KERNEL_BOOTSTRAP_REFUSAL_PREFIX = (
    "kernel bootstrap failed: " + EGRESS_BOUNDARY_UNAVAILABLE + ":"
)
_R_BOOTSTRAP_REFUSAL_PREFIX = (
    "R kernel unavailable: R kernel bootstrap failed: "
    + EGRESS_BOUNDARY_UNAVAILABLE
    + ":"
)


def _exception_chain(exc: BaseException):
    """Yield ``exc`` and each ``__cause__`` / ``__context__``, cause first.

    A context that ``raise ... from`` suppressed is not followed, the same
    rule the interpreter uses when it prints the chain.
    """

    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        marker = id(current)
        if marker in seen:
            continue
        seen.add(marker)
        yield current
        context = None if current.__suppress_context__ else current.__context__
        cause = current.__cause__
        if isinstance(context, BaseException):
            stack.append(context)
        if isinstance(cause, BaseException):
            stack.append(cause)


def _is_typed_boundary(exc: BaseException) -> bool:
    """True for the boundary class or an exception carrying its stable code.

    ``PermissionError.code`` is how the CLI admission seam types a refusal
    without changing the exception class the caller already catches. The
    message text is not consulted.
    """

    if isinstance(exc, EgressBoundaryUnavailable):
        return True
    return getattr(exc, "code", None) == EGRESS_BOUNDARY_UNAVAILABLE


def _prefix_boundary_refusal(exc: BaseException) -> bool:
    """Exact host prefixes, and only while allowlist is the current mode."""

    if egress_mode() != "allowlist":
        return False
    text = str(exc)
    return text.startswith(_KERNEL_BOOTSTRAP_REFUSAL_PREFIX) or text.startswith(
        _R_BOOTSTRAP_REFUSAL_PREFIX
    )


def is_boundary_refusal(exc: BaseException) -> bool:
    """True when ``exc`` is a kernel-boundary refusal the host can trust.

    A typed ``EgressBoundaryUnavailable`` counts anywhere on the cause or
    context chain, because the watchdog re-raises that object and a relay
    may wrap it. The two bootstrap prefixes count only as the start of the
    outermost message, and only while ``egress_mode()`` is ``allowlist``.
    A substring of the code token does not count. An interrupt or exit
    (a ``BaseException`` that is not an ``Exception``) is that interrupt,
    even when a refusal sits on its context.
    """

    if not isinstance(exc, BaseException):
        return False
    if not isinstance(exc, Exception) and not _is_typed_boundary(exc):
        return False
    if any(_is_typed_boundary(item) for item in _exception_chain(exc)):
        return True
    return _prefix_boundary_refusal(exc)


def _carried_decision(exc: BaseException) -> dict[str, Any] | None:
    for current in _exception_chain(exc):
        if not _is_typed_boundary(current):
            continue
        decision = getattr(current, "decision", None)
        if isinstance(decision, dict):
            return dict(decision)
    return None


def boundary_refusal_decision(
    exc: BaseException,
    sandbox_status: Any = None,
) -> dict[str, Any] | None:
    """Stable decision for a recognized refusal, otherwise None.

    A typed refusal keeps the decision it was raised with. A prefix refusal
    names a bootstrap candidate that was never published, so a caller passes
    ``sandbox_status`` only when it holds that exact candidate; ``None``
    projects null sandbox fields. A posture that would pass admission cannot
    be the refused worker's, so it is not projected onto the refusal.
    """

    if not is_boundary_refusal(exc):
        return None
    carried = _carried_decision(exc)
    if carried is not None:
        return carried
    fresh = cell_admission_refusal(sandbox_status)
    if fresh is not None:
        return fresh
    return _boundary_decision(None)
