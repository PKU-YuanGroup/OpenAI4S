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
* **ask by default** (G-87) — the mode defaults to ``ask``: the agent's own
  ``web_fetch`` / ``web_download`` to a host outside the categories switched on
  in Settings → Network raises the domain approval card, and an unattended run
  is refused with a message naming the host and the setting. A Cell's HTTP(S)
  through the kernel egress proxy to such a host waits on the same card
  (H-62, ``security/egress_ask.py``). Nothing is hard-blocked for the Host
  tools in ``ask`` and Cell admission is unchanged; ``allowlist`` is the
  strict fence below, ``off`` checks nothing. The Network page switches the
  mode and the categories while the daemon runs (the ``egress_mode`` and
  ``egress_categories_disabled`` settings, G-88); ``OPENAI4S_EGRESS``, when
  set, wins over that switch. Loopback is never asked about, and the model
  provider's endpoint never passes through this module.

Matching is suffix-based by default: an allowlist entry ``ncbi.nlm.nih.gov`` also
authorizes ``eutils.ncbi.nlm.nih.gov`` and ``sra-download.ncbi.nlm.nih.gov``
(subdomains), but never ``evilncbi.nlm.nih.gov`` (the boundary dot is required).
Credential-bearing managed integrations opt into exact-host matching instead.
An approved host covers the names below it the same way, except a name with no
dot and a shared suffix (:data:`SHARED_SUFFIXES`), each approved for itself.
"""

from __future__ import annotations

import contextlib
import contextvars
import fnmatch
import functools
import itertools
import os
import re
import threading
import time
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
    # G-87: categories, each a toggle on Settings -> Network (``id`` is the
    # toggle's key). Every host the earlier purpose groups listed is still in
    # one of them.
    {
        "id": "packages",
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
        "id": "literature",
        "name": "Literature & preprints",
        "enabled": True,
        "domains": [
            "pubmed.ncbi.nlm.nih.gov",
            "pmc.ncbi.nlm.nih.gov",  # PubMed Central
            # Not eutils.ncbi.nlm.nih.gov: E-utilities serves every NCBI
            # database (ClinVar, Gene, SRA ...), not only PubMed, so it is an
            # NCBI / NIH host and switching that category off stops it.
            "crossref.org",  # CrossRef (+ api.crossref.org)
            # DataCite (api.datacite.org): verify_dois reads the record of a
            # DOI Crossref does not hold (R1-LIT-21).
            "datacite.org",
            "openalex.org",  # OpenAlex (+ api.openalex.org)
            "europepmc.org",
            # Not www.ebi.ac.uk, where Europe PMC's REST API lives
            # (/europepmc/webservices/rest, which science_search's europepmc /
            # biorxiv / medrxiv sources call): that host serves every EBI
            # service (ChEMBL, Expression Atlas ...), so it is a Genomics host
            # (`ebi.ac.uk`) and switching that category off stops it.
            "arxiv.org",  # arXiv (+ export.arxiv.org)
            "biorxiv.org",  # bioRxiv (+ api., www. -- the JATS full text)
            "medrxiv.org",  # medRxiv (+ www.)
            "doi.org",  # DOI resolver used by literature-review HEAD probes
            "semanticscholar.org",  # (+ api.semanticscholar.org)
        ],
    },
    {
        # The configured search engines, beside the literature they find.
        "id": "search",
        "name": "Web search",
        "enabled": True,
        "exact_domains": [
            "open.feedcoopapi.com",
            "ollama.com",
            "ydc-index.io",
            "mcp.parallel.ai",
            "api.tavily.com",
            "api.specstream.ai",
            "api.search.tinyfish.ai",
            "www.searchapi.io",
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
            # TinyFish's fixed endpoint; it receives TINYFISH_API_KEY.
            "api.search.tinyfish.ai",
            # SearchApi's fixed endpoint; it receives SEARCHAPI_API_KEY.
            "www.searchapi.io",
            "bing.com",
            "duckduckgo.com",
            "html.duckduckgo.com",
            "lite.duckduckgo.com",
            "mojeek.com",
        ],
    },
    {
        "id": "ncbi",
        "name": "NCBI / NIH",
        "enabled": True,
        "domains": [
            "ncbi.nlm.nih.gov",  # NCBI (+ E-utilities, GEO, SRA subdomains)
            "ftp.ncbi.nlm.nih.gov",  # GEO / SRA downloads
            "sra-download.ncbi.nlm.nih.gov",
            "trace.ncbi.nlm.nih.gov",
            # Named hosts, not the nlm.nih.gov / nih.gov parents: a parent
            # entry would let every sibling under it match.
            "www.nlm.nih.gov",
            "www.nih.gov",
        ],
    },
    {
        "id": "genomics",
        "name": "Genomics",
        "enabled": True,
        "domains": [
            "ebi.ac.uk",  # EBI (+ ENA, Europe PMC, Expression Atlas)
            "ftp.ebi.ac.uk",  # ENA / ArrayExpress
            "ensembl.org",  # Ensembl (+ rest.ensembl.org)
            "genome.ucsc.edu",  # UCSC Genome Browser
            "hgdownload.soe.ucsc.edu",
            "gtexportal.org",
            "gnomad.broadinstitute.org",
            "encodeproject.org",
            "cellxgene.cziscience.com",  # CELLxGENE (+ datasets./api.)
            "humancellatlas.org",
            "ddbj.nig.ac.jp",
            "ngdc.cncb.ac.cn",  # China National Center for Bioinformation
            "zenodo.org",  # Zenodo public dataset metadata
            "figshare.com",
        ],
    },
    {
        "id": "proteomics",
        "name": "Proteomics & structures",
        "enabled": True,
        "domains": [
            "uniprot.org",  # UniProt (+ rest.uniprot.org)
            "rcsb.org",  # RCSB PDB (+ files./data. subdomains)
            "wwpdb.org",
            "pdbj.org",
            "alphafold.ebi.ac.uk",
            "alphafold.com",
            "string-db.org",  # STRING protein association networks
            "bindingdb.org",  # BindingDB protein-ligand affinities
            "expasy.org",  # (+ swissmodel.)
            "proteomexchange.org",
            "peptideatlas.org",
        ],
    },
    {
        "id": "clinical",
        "name": "Clinical & pharmacology",
        "enabled": True,
        "domains": [
            "clinicaltrials.gov",
            "fda.gov",  # openFDA (+ api.fda.gov)
            "dailymed.nlm.nih.gov",
            "rxnav.nlm.nih.gov",
            "pubchem.ncbi.nlm.nih.gov",
            "drugbank.com",
            "ema.europa.eu",
            "who.int",
            "pharmgkb.org",
            "clinpgx.org",
            "guidetopharmacology.org",
            "opentargets.org",  # (+ api.platform.opentargets.org)
            "cancer.gov",
        ],
    },
    {
        "id": "connectors",
        "name": "Professional datasets",
        "enabled": True,
        # Exact host, not the Volcengine parent domain or a child host: this
        # authenticated connector must not widen the general outbound fence.
        "exact": True,
        "domains": ["datapro.hqd.cn-beijing.volces.com"],
    },
]

#: Category ids, in the order the Network page lists them.
EGRESS_CATEGORY_IDS: tuple[str, ...] = tuple(group["id"] for group in EGRESS_GROUPS)
#: Settings-store key: the categories switched off on the Network page (JSON list).
EGRESS_CATEGORIES_SETTING = "egress_categories_disabled"

#: Item 7: names under which unrelated parties each register a site of their
#: own. An approval of a name -- a grant, or a saved allow rule that names a
#: host -- covers the names below it (`_approved_by_rule`, `_grant_answers`);
#: an approval of one of these covers that exact name alone, as an approval of
#: a name with no dot does. Approved as an ordinary domain, ``github.io``
#: opened every GitHub Pages site and ``co.uk`` every company in the United
#: Kingdom, to the session's Host tools and to its kernel.
#:
#: Deliberately short: the most common two-level country suffixes and hosting
#: platforms, a few dozen names, kept here and nowhere else. The full Public
#: Suffix List has tens of thousands of entries and changes every week; a
#: suffix it lists and this does not is approved as any other name is. A glob
#: (``*.github.io``) is not an approval of a name, and matches what it did.
SHARED_SUFFIXES: frozenset[str] = frozenset(
    {
        # Two-level country suffixes.
        "co.uk",
        "org.uk",
        "ac.uk",
        "gov.uk",
        "com.au",
        "net.au",
        "org.au",
        "edu.au",
        "co.jp",
        "ne.jp",
        "or.jp",
        "ac.jp",
        "co.kr",
        "ac.kr",
        "com.cn",
        "net.cn",
        "org.cn",
        "edu.cn",
        "ac.cn",
        "com.hk",
        "com.tw",
        "com.sg",
        "co.in",
        "ac.in",
        "co.nz",
        "co.za",
        "com.br",
        "com.mx",
        "com.ar",
        "com.tr",
        "co.il",
        "co.id",
        # Hosting platforms.
        "github.io",
        "gitlab.io",
        "readthedocs.io",
        "shinyapps.io",
        "hf.space",
        "streamlit.app",
        "netlify.app",
        "vercel.app",
        "pages.dev",
        "workers.dev",
        "web.app",
        "firebaseapp.com",
        "appspot.com",
        "herokuapp.com",
        "onrender.com",
        "azurewebsites.net",
        "cloudfront.net",
        "amazonaws.com",
        "blogspot.com",
        "ngrok.io",
        "ngrok-free.app",
        "trycloudflare.com",
    }
)


class EgressBlocked(RuntimeError):
    """Raised when an outbound request targets a domain outside the allowlist
    (allowlist mode only). Carries a proxy-403-style message the agent can
    recover from by calling ``host.request_network_access``."""


# Domains widened at runtime, not persisted. Guarded by a lock because host.bash
# / host.web_fetch can run on background cell threads.
#
# R1-NET-13: what an approved request_network_access puts in effect follows the
# card's scope. An approval with a saved allow rule behind it ("this session",
# project, "always") is that rule, read live by `domain_in_allowlist`, so it
# goes when the rule goes and survives a restart. One with no rule ("once", an
# unattended or Guardian allow) is a grant bound to the asking session's root
# frame (`_SESSION_GRANTS`) that answers only that session. `_RUNTIME_GRANTS`
# holds the grants made with no session at all: an operator's (or a test's)
# own `grant_domain` call, never an approval.
_RUNTIME_GRANTS: set[str] = set()
_SESSION_GRANTS: dict[str, set[str]] = {}
#: R1-NET-5: where each runtime grant came from (session, time), for the list
#: Settings -> Network shows beside the revoke route; keyed (root or "", host).
_GRANT_ORIGINS: dict[tuple[str, str], dict[str, Any]] = {}
_LOCK = threading.Lock()


#: Settings-store key for the egress mode chosen on the Network page (G-88).
EGRESS_MODE_SETTING = "egress_mode"
#: The modes the Network page can choose, in the order it shows them.
#: ``ask`` (G-87): the agent's web pages and downloads outside the enabled
#: categories raise the domain approval card, and so does a Cell's request
#: through the kernel egress proxy (H-62); Cell admission is unchanged.
#: ``allowlist``: the strict fence (proxy 403, and a new Cell needs a proven
#: raw-network block).
EGRESS_MODES: tuple[str, ...] = ("off", "ask", "allowlist")
#: The mode when neither ``OPENAI4S_EGRESS`` nor the stored setting names one.
DEFAULT_EGRESS_MODE = "ask"

_MODE_ALIASES = {
    "off": "off",
    "ask": "ask",
    "categories": "ask",
    "allowlist": "allowlist",
    "allow_list": "allowlist",
    "on": "allowlist",
    "1": "allowlist",
    "enforce": "allowlist",
}

# The Store whose settings hold the Network page's choice. A weak reference: a
# closed or collected Store simply stops answering, and the default applies.
_SETTINGS_STORE: Any = None


def parse_egress_mode(value: Any) -> str | None:
    """A canonical mode for a spelling, or ``None`` when it names none."""

    if not isinstance(value, str):
        return None
    return _MODE_ALIASES.get(value.strip().lower())


def env_egress_mode() -> str | None:
    """The mode ``OPENAI4S_EGRESS`` forces, or ``None`` when it is unset/blank.

    The operator's variable always wins over the stored setting. A value it
    does not recognise degrades to ``off`` (fail-open), as it always has.
    """

    raw = os.environ.get("OPENAI4S_EGRESS")
    if raw is None or not raw.strip():
        return None
    return parse_egress_mode(raw) or "off"


def attach_settings_store(store: Any) -> None:
    """Read the stored egress mode from ``store`` (``None`` detaches).

    Called once by the daemon (and the CLI runtime) at start, so the Network
    page's choice applies to the next request without a restart.
    """

    import weakref

    global _SETTINGS_STORE
    _SETTINGS_STORE = weakref.ref(store) if store is not None else None


def settings_store() -> Any:
    """The attached Store whose settings the network policy reads, or ``None``.

    Shared with :mod:`openai4s.network_prefs` (proxy, mirrors, contact email),
    so the daemon attaches one Store for every Network-page setting.
    """
    ref = _SETTINGS_STORE
    store = ref() if ref is not None else None
    if store is None or getattr(store, "_closed", False):
        return None
    return store


def stored_egress_mode() -> str | None:
    """The mode saved on the Network page, or ``None`` when none is saved."""

    store = settings_store()
    if store is None:
        return None
    try:
        raw = store.get_setting(EGRESS_MODE_SETTING, None)
    except Exception:  # noqa: BLE001 - an unreadable setting is no setting
        return None
    return parse_egress_mode(raw) if raw else None


def set_stored_egress_mode(store: Any, mode: str) -> str:
    """Save the Network page's mode. Raises ``ValueError`` for an unknown one."""

    parsed = parse_egress_mode(mode)
    if parsed is None or parsed not in EGRESS_MODES:
        raise ValueError(
            f"egress mode must be one of {', '.join(EGRESS_MODES)}; got {mode!r}"
        )
    store.set_setting(EGRESS_MODE_SETTING, parsed)
    return parsed


def egress_mode_source() -> str:
    """Where the current mode comes from: ``env``, ``setting`` or ``default``."""

    if env_egress_mode() is not None:
        return "env"
    if stored_egress_mode() is not None:
        return "setting"
    return "default"


def egress_mode() -> str:
    """Current enforcement mode: ``"allowlist"`` or ``"off"``.

    ``OPENAI4S_EGRESS``, when set, wins; otherwise the mode saved on the
    Network page (G-88); otherwise :data:`DEFAULT_EGRESS_MODE`. Both are read
    on every call, so a switch on the page or a test that flips the variable
    takes effect at the next request without a restart. An unrecognised
    environment value degrades to ``off`` (fail-open)."""
    return env_egress_mode() or stored_egress_mode() or DEFAULT_EGRESS_MODE


def egress_mode_state() -> dict[str, Any]:
    """What the Network page shows about the mode and who decides it."""

    raw_env = os.environ.get("OPENAI4S_EGRESS")
    return {
        "mode": egress_mode(),
        "source": egress_mode_source(),
        "env_value": raw_env.strip() if raw_env and raw_env.strip() else None,
        "stored": stored_egress_mode(),
        "default": DEFAULT_EGRESS_MODE,
        "modes": list(EGRESS_MODES),
    }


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
#: never holds one (:func:`rule_matches_nothing` counts on it).
_NO_HOST_HAS = "/]@#?["

#: R10-REV-1: the longest name a host has, and the longest label in one (RFC
#: 1035: 253 characters as a name is written, 63 between two dots). The IDNA
#: and Punycode codecs take time that grows with the square of a label's
#: length, and nothing here bounded what they were handed. Measured on this
#: branch before the bound (macOS, Python 3.13): a ``web_fetch`` of a URL
#: whose host is one label of 4000 distinct characters outside ASCII (12 KB)
#: took 4.8 seconds, and ``webtools.rule_target`` and ``also_asked``, the
#: texts a rule for that fetch is asked about, 1.9 seconds each; reading an
#: ``xn--`` host of 59,000 characters (one label that stands for 20,000) for
#: a deny or an ask (:func:`asked_readings`) took 24 seconds. No resolver
#: answers for a longer name, so one is read as it is written and is not
#: requested (``webtools._require_one_reading``).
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
        return _decoded_host(parts.netloc) or _as_read(host)
    return _as_read(host)


def _as_read(host: str) -> str:
    """:func:`_norm` of a request's host, read again until it reads the same.

    A space left at an end by what :func:`_norm` cuts away (``org .`` ->
    ``org ``) was read away by the next reading (``org``): the host a grant
    was stored and listed under was not the host revoking it looked for.
    What only such cutting leaves is spaces and dots, which no client dials.
    A rule's pattern is read on its own (:func:`_named_host`), and not here.
    """

    named = _norm(host)
    while named != named.strip():
        # Each reading takes the space at an end away, and lengthens a name
        # once at most (to its ASCII spelling), so this ends.
        named = _norm(named)
    return named


def backslash_in_authority(target: str) -> bool:
    """Whether the authority :func:`domain_of` reads in ``target`` holds a ``\\``.

    A WHATWG client (a browser, Node, an agent's own fetch) ends the
    authority of an http(s) URL at a backslash, as at a slash, and this
    module's reading does not: ``https://attacker.example\\.ncbi.nlm.nih.gov/``
    was checked as a name below ncbi.nlm.nih.gov, which the catalog allows,
    and is a request to ``attacker.example`` there. No host is written with
    one, so a target with one is refused by every guard: written as ``\\``,
    as ``%5C`` (a client decodes the authority), or as a character the host's
    reading folds to one (the full-width backslash, U+FF3C).
    """

    text = (target or "").strip()
    if "://" not in text:
        text = "//" + text
    try:
        netloc = urllib.parse.urlsplit(text).netloc
    except ValueError:
        netloc = text
    return "\\" in urllib.parse.unquote(netloc) or "\\" in domain_of(target)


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


def _host_matches(host: str, allowed: str) -> bool:
    """True if `host` equals `allowed` or is a subdomain of it. The leading dot on
    the suffix check keeps `evilncbi.nlm.nih.gov` from matching `ncbi.nlm.nih.gov`."""
    return host == allowed or host.endswith("." + allowed)


def _approval_reaches(approved: str, host: str) -> bool:
    """Whether an approval of ``approved`` answers ``host``, a name at or below it.

    Item 7: the name itself always, a name below it unless ``approved`` is a
    shared suffix (:data:`SHARED_SUFFIXES`), which is approved for itself
    alone.
    """

    return approved == host or approved not in SHARED_SUFFIXES


def _read_disabled(store: Any) -> set[str]:
    """The switched-off category ids stored in ``store`` (unknown ids dropped)."""

    import json

    if store is None:
        return set()
    try:
        raw = store.get_setting(EGRESS_CATEGORIES_SETTING, None)
        value = json.loads(raw) if raw else []
    except Exception:  # noqa: BLE001 - an unreadable setting is no setting
        return set()
    if not isinstance(value, list):
        return set()
    return {
        item for item in value if isinstance(item, str) and item in EGRESS_CATEGORY_IDS
    }


def disabled_categories() -> frozenset[str]:
    """Category ids switched off on the Network page (G-87)."""

    return frozenset(_read_disabled(settings_store()))


def set_category_enabled(store: Any, category: str, enabled: bool) -> None:
    """Switch one category on or off. Raises ``ValueError`` for an unknown id."""

    import json

    if category not in EGRESS_CATEGORY_IDS:
        raise ValueError(f"unknown egress category {category!r}")
    current = _read_disabled(store)
    if enabled:
        current.discard(category)
    else:
        current.add(category)
    ordered = [item for item in EGRESS_CATEGORY_IDS if item in current]
    store.set_setting(EGRESS_CATEGORIES_SETTING, json.dumps(ordered))


def _enabled_groups() -> list[dict]:
    off = disabled_categories()
    return [group for group in EGRESS_GROUPS if group.get("id") not in off]


def category_state() -> list[dict[str, Any]]:
    """Every category with its host list and whether it is on."""

    off = disabled_categories()
    return [
        {
            "id": group["id"],
            "name": group["name"],
            "enabled": group["id"] not in off,
            "domains": list(group.get("domains", [])),
        }
        for group in EGRESS_GROUPS
    ]


def builtin_domains() -> frozenset[str]:
    """Flattened base domains of the categories that are switched on."""
    return frozenset(_norm(d) for g in _enabled_groups() for d in g.get("domains", []))


def exact_builtin_domains() -> frozenset[str]:
    """Built-ins whose authorization does not extend to child hosts.

    Most catalog entries intentionally cover a service's documented
    subdomains. Credential-bearing managed integrations are different: their
    request code uses one fixed origin, so the policy must name that origin
    exactly rather than granting an attacker-controlled child label too.
    """

    exact: set[str] = set()
    for group in _enabled_groups():
        if group.get("exact"):
            exact.update(_norm(d) for d in group.get("domains", []))
        exact.update(_norm(d) for d in group.get("exact_domains", []))
    return frozenset(exact)


def _current_frame() -> str | None:
    """The frame the Host request being served belongs to (its dispatcher binds it)."""

    try:
        from openai4s.server.skill_network_admission import _CURRENT_FRAME
    except Exception:  # noqa: BLE001 - no binding is no session
        return None
    return _CURRENT_FRAME.get()


def _session_of(frame_id: str | None) -> tuple[str, str | None]:
    """The root frame and project of the session ``frame_id`` belongs to.

    ``("", None)`` for no frame: a caller that names no session (a title or
    memory helper, an unattended job) is answered by no session's grant.
    """

    frame = str(frame_id or "").strip()
    if not frame:
        return "", None
    root, project = frame, None
    store = settings_store()
    if store is not None:
        try:
            row = store.get_frame(frame)
            if row:
                root = str(row.get("root_frame_id") or frame)
                project = row.get("project_id")
            if root != frame:
                top = store.get_frame(root)
                if top and top.get("project_id"):
                    project = top.get("project_id")
        except Exception:  # noqa: BLE001 - the frame itself is the narrower key
            pass
    return root, (str(project) if project else None)


#: The tool whose saved allow rules are network grants.
_NETWORK_TOOL = "request_network_access"


def _named_by_rule(store: Any, root: str, project: str | None) -> frozenset[str]:
    """The patterns of this session's allow rules for ``request_network_access``.

    R2-13: only a rule written for this tool with a host as its pattern -- what
    the approval card saves -- is a grant in itself; `_approved_by_rule` asks
    whether a host *is* one of these patterns, which a glob never is. A
    wildcard rule ("every tool", "every network request", ``*.example.org``)
    answers the *request* without a card, as it always did, and what that
    request puts in effect is a grant bound to the asking session. Read live,
    such a rule opened every host it matches to the session's tools and to
    whatever runs in its kernel, with no request made and nothing recorded.
    """

    named: set[str] = set()
    for scope, scope_id in (
        ("global", ""),
        ("project", project or "default"),
        ("conversation", root),
    ):
        for rule in store.get_permission_rules(scope=scope, scope_id=scope_id):
            if rule.get("tool") == _NETWORK_TOOL and rule.get("decision") == "allow":
                named.add(str(rule.get("pattern") or ""))
    return frozenset(named)


def rule_names_host(pattern: str) -> bool:
    """Whether a saved rule's pattern is a host rather than a glob (R2-16).

    A rule that names a host is a grant of it (:func:`_approved_by_rule`). A
    glob opens no host by itself: it answers a request without a card, and
    what that request puts in effect is a grant bound to the asking session.
    """

    named = str(pattern or "")
    return bool(named) and not any(ch in named for ch in "*?[")


def rule_matches_nothing(pattern: str) -> bool:
    """Whether a saved rule's pattern is one no network request can match (R4-LEAD-2).

    A request is asked by host, as a client dials it, and a rule is compared
    with that as written, case and all. So these equal none: a pattern of
    only spaces, kept as written (R3-NET-7); a path with no scheme
    (``10.0.0.0/8``, ``example.org/data``), kept as written too (R3-NET-6); a
    spelling saved before R3-NET-6 and never written again (``Example.ORG``,
    a URL, ``example.org:443``); and, in a rule written for every tool, text
    that names something else (``data/out.csv``). Listed as in effect, the
    first was a row with no name and the others a "host" that opened nothing.
    So is a name kept as typed because it is no host at all (``。``, ``:``,
    a zero-width space). An empty pattern is the matcher's ``*``.

    R5-REV-7: a glob is judged where it is certain. A request names a host
    in lower case, that does not begin with a bracket, with none of ``/``
    ``]`` ``@`` ``#`` ``?`` and no input method's stop in it, and no dot at
    its end (:func:`domain_of`). So a glob that asks for one of those
    literally matches none: a path glob in a rule for every tool
    (``data/*.csv``), a glob saved with a capital letter or a stop before
    those were read (``*.Example.ORG``, ``*.example.org。``), ``*.``. Any
    other glob is taken to match something.

    R6-REV-9: what is literal is what the matcher takes literally
    (:func:`_glob_tokens`), with a character class anywhere in the pattern:
    ``data/[0-9]*.csv`` asks for a ``/``, and ``[[]::1]x`` (how a bracketed
    text that is no address is stored, R6-REV-4) begins with a bracket.
    What stands in a class of two characters or more is not judged. A glob
    with a class in it used to be judged by its last character alone, and
    was listed whatever else it asked for.

    R7-REV-3: a pattern that is not stored the way a network rule is --
    one saved under a tool name that covers the card (``request_*``, ``*``)
    and so kept as typed, or one saved before R3-NET-6 -- is read both ways
    by the gate, as stored and as :func:`rule_pattern` stores it, and as an
    allow it answers a host that both readings match. So it matches none
    when either reading matches none, or when it reads as one host that the
    text as stored does not match (``[::1]``: a class of one character as
    typed, an address as read).

    R8-REV-2: a glob that asks for a colon after anything but hex digits
    and colons matches none (:func:`_asks_for_a_colon_after_a_name`): a
    request's host has a colon only as an IPv6 address. That is how a glob
    saved with its port by an earlier build reads
    (``*.blocked.example:443``), and it was listed as a rule in effect.

    R8-REV-3: a pattern read both ways that is a glob both ways matches
    none where the two readings cannot both match a text
    (:func:`_cannot_both_match`): a glob saved with a raw international
    label, ``*.bücher.example``, is read as ``*.xn--bcher-kva.example`` now
    and no text ends both ways. Where the two may both match
    (``*.bücher.*``) the rule stays a row.
    """

    text = str(pattern or "")
    read = rule_pattern(text)
    if read != text:
        if _matches_nothing_as_written(read):
            return True
        if rule_names_host(read):
            from openai4s.storage.permissions import perm_match

            if not perm_match(read, text):
                return True
        elif _cannot_both_match(read, text):
            return True
    return _matches_nothing_as_written(text)


def _matches_nothing_as_written(text: str) -> bool:
    """:func:`rule_matches_nothing` for one reading of a pattern."""

    if not _ascii_spelling(text).strip():
        # Only spaces, or only characters a screen shows nothing for (R6-REV-7).
        return bool(text)
    if rule_names_host(text):
        return "/" in text or rule_pattern(text) != text or domain_of(text) != text
    tokens = _glob_tokens(text)
    literal = "".join(value for kind, value in tokens if kind == "literal")
    if tokens[0] == ("literal", "[") or any(ch in literal for ch in "/]@#?"):
        return True
    if literal.translate(_IDEOGRAPHIC_STOPS).lower() != literal:
        return True
    if _asks_for_a_colon_after_a_name(tokens):
        return True
    return tokens[-1] == ("literal", ".")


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
      case: ``[!A-Z]*.Example.ORG`` denies ``x.example.org``;
    * and each of those without the dots at its end, as a name loses them,
      where a letter or a digit is left: a glob keeps a dot after a
      wildcard so that an allow is never wider (:func:`_glob_pattern`), and
      ``*.example.*.`` denied no host. ``*.`` names none (item 14), and is
      not read as ``*``, a deny of every host.
    """

    kept = deny_rule_pattern(pattern)
    read = [rule_pattern(pattern), kept]
    if not rule_names_host(kept):
        read += [_glob_pattern(kept, str.lower), _glob_pattern(kept, str)]
    read += [
        one.rstrip(".")
        for one in read
        if one.endswith(".") and any(ch.isalnum() for ch in one)
    ]
    return tuple(read)


def deny_matches_nothing(pattern: str) -> bool:
    """Whether a deny or an ask for the card with ``pattern`` matches no request.

    Item 14: the gate answers a deny or an ask where the pattern as it is
    stored, or any of its other readings (:func:`deny_readings`), matches the
    host asked about (R7-REV-3), so it matches none only where every reading
    matches none. Each reading is judged as :func:`rule_matches_nothing`
    judges a pattern written that way, which says "none" only where that is
    certain. So ``10.0.0.0/8`` and a text of only spaces match none, and
    ``[::1]*``, which an allow stores as a literal bracket that no host
    begins with, is a deny of every host that begins with ``1`` or ``:``.
    """

    return all(
        _matches_nothing_as_written(read)
        for read in dict.fromkeys((pattern, *deny_readings(pattern)))
    )


def deny_reads_no_less(kept: str, stored: str) -> bool:
    """Whether a deny or an ask stored as ``stored`` matches every host ``kept`` does.

    Item 9: migration 52 rewrites a row an earlier release kept as typed
    into the text the save path stores. The gate reads a deny or an ask as
    written and in each of its other readings (:func:`deny_readings`), and
    answers where any of them matches. Every reading ``kept`` has and
    ``stored`` does not must match no host, judged where that is certain
    (as :func:`rule_matches_nothing` judges one reading), or the rewritten
    rule would answer for less. ``[::1]`` kept as typed is a class that
    denies the hosts ``1`` and ``:``, which ``::1`` does not.
    """

    before = {kept, *deny_readings(kept)}
    after = {stored, *deny_readings(stored)}
    return all(_matches_nothing_as_written(read) for read in before - after)


def may_both_match(one: str, other: str) -> bool:
    """Whether some host may match both patterns, as far as can be told.

    Item 9: False only where the two begin or end with literal text that
    differs (:func:`_cannot_both_match`); anything else may.
    """

    return not _cannot_both_match(one, other)


def names_no_part_of_a_name(pattern: str) -> bool:
    """Whether a glob for the card holds no text of a host's name (owner decision 9).

    What the matcher takes literally in it (:func:`_glob_tokens`) is dots
    alone: ``*``, ``*.*``, ``?*``, ``[a-z]*``. Such a glob matches a host by
    the shape of its name, whatever the name is: every host, every host with
    a dot in it, every host that begins with a letter. A host's name, a
    pattern of only spaces and the empty pattern (the matcher's ``*``) are
    no glob here.

    Item 9: migration 52 keeps an allow as typed that it would store as such
    a glob. Kept as a full-width star, as ``* `` or as ``*.*:*`` by an
    earlier release, the allow matched no host; stored as ``*`` or ``*.*``
    it would answer every request, or every request for a dotted name,
    without a card.
    """

    text = str(pattern or "")
    if not text.strip() or rule_names_host(text):
        return False
    return all(value == "." for kind, value in _glob_tokens(text) if kind == "literal")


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
    (``storage.permissions._names_the_host_of`` and ``_target_matches``).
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


@functools.lru_cache(maxsize=1024)
def idna_spellings(name: str) -> tuple[str, ...]:
    """``name``, and its spellings in IDNA 2008 where they differ (owner decision 9).

    A deny or an ask stored as ``strasse.de``, the name IDNA 2003 spells, is
    asked about a request for ``xn--strae-oqa.de``, the name in IDNA 2008,
    as well (:func:`asked_readings`). Migration 52's rank guard compared an
    allow with the ask's name as stored, and with the name each literal
    ``xn--`` label of the allow stands for; a glob around the 2008 name
    (``*xn--strae-oqa.de``, ``*strae-oqa.de``, ``xn--strae-*.de``) holds no
    such label, and matched that name unseen. So the guard compares each
    allow with each spelling given here as well.

    A label is spelled another way where IDNA 2008 may write one of its
    ``ss`` as a sharp s: each such spelling is given in full, in its ``xn--``
    form. One that is an international name already may take a final sigma
    or a joiner IDNA 2003 drops, which adds no ASCII letter: it is given as
    the glob of the ``xn--`` labels whose ASCII letters begin as its own do,
    up to a sharp s. So is a label in ASCII with more than 16 such
    spellings. A label holding a wildcard (but a lone ``*``, which matches
    every spelling) may stand for any of them, and is given as ``*``. Each
    choice of labels is a spelling, up to 64; past that, every label spelled
    another way is ``*``.
    """

    labels = name.split(".")
    other = [_label_in_idna_2008(label) for label in labels]
    if not any(other):
        return (name,)
    choices = [(label, *spelled) for label, spelled in zip(labels, other)]
    if functools.reduce(lambda count, choice: count * len(choice), choices, 1) > 64:
        return (
            name,
            ".".join(
                "*" if spelled else label for label, spelled in zip(labels, other)
            ),
        )
    return tuple(
        dict.fromkeys(".".join(choice) for choice in itertools.product(*choices))
    )


def _label_in_idna_2008(label: str) -> tuple[str, ...]:
    """The other spellings :func:`idna_spellings` gives a label, or ``()``."""

    if not label.strip("*"):
        return ()
    if any(ch in label for ch in "*?["):
        return ("*",)
    name = label
    if label.startswith("xn--"):
        try:
            name = label[4:].encode("ascii").decode("punycode")
        except ValueError:
            return ()
    cut = name.find("ss")
    if name.isascii():
        if cut < 0:
            return ()
        spelled = _with_a_sharp_s(name)
        if spelled is not None:
            return tuple("xn--" + text.encode("punycode").decode() for text in spelled)
    head = name if cut < 0 else name[:cut]
    return ("xn--" + "".join(ch for ch in head if ch.isascii()) + "*",)


def _with_a_sharp_s(name: str) -> list[str] | None:
    """``name`` with a sharp s for one or more of its ``ss``; None past 16."""

    found: list[str] = []

    def walk(at: int, built: str) -> bool:
        if at >= len(name):
            if built != name:
                found.append(built)
            return len(found) <= 16
        if name.startswith("ss", at) and not walk(at + 2, built + "\u00df"):
            return False
        return walk(at + 1, built + name[at])

    return found if walk(0, "") else None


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


def spelled_in_ascii(text: str) -> str:
    """``text`` in the spelling :func:`rule_pattern` reads a rule's text in.

    Its ASCII spelling (:func:`_ascii_spelling`, R6-REV-7), with an input
    method's stops as dots (R5-REV-1). Owner decision 9: migration 52's
    report finds a rule's host and port in this spelling.
    """

    return _ascii_spelling(text).translate(_IDEOGRAPHIC_STOPS)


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
        if parts.netloc.endswith(":*") and not parts.netloc.endswith("::*"):
            # A star for any port, as after a name (:func:`_is_port`). Its
            # ``port`` raises on one: ``https://blocked.example:*`` named no
            # host, and as a deny denied nothing.
            parts = parts._replace(netloc=parts.netloc[:-2])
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


def _cannot_both_match(one: str, other: str) -> bool:
    """Whether no host matches both globs, told by how each begins and ends.

    What a glob matches begins with its literal text up to the first
    wildcard or class and ends with its literal text after the last (all of
    it, both ways, where it has neither). Two globs that begin with
    different text, or end with different text, match no text in common.
    Any other pair is not told apart here.

    The matcher also takes a text that equals a pattern as written, and the
    stem of ``<stem> *``. Neither is a way around this for a host: the
    first differs from the reading above only in a text with a bracket in
    it, which no host has, and a stem is a text its pattern's beginning
    begins with.
    """

    (head_a, tail_a), (head_b, tail_b) = _literal_ends(one), _literal_ends(other)
    if not (head_a.startswith(head_b) or head_b.startswith(head_a)):
        return True
    return not (tail_a.endswith(tail_b) or tail_b.endswith(tail_a))


@functools.lru_cache(maxsize=8192)
def _literal_ends(pattern: str) -> tuple[str, str]:
    """The literal text a glob begins with, and the text it ends with.

    For :func:`_cannot_both_match`, which migration 52 asks about each ask
    and each allow beside it, in each spelling of the ask's name (owner
    decision 9): kept here, a glob is read once.
    """

    tokens = _glob_tokens(pattern)
    head = tail = 0
    while head < len(tokens) and tokens[head][0] == "literal":
        head += 1
    while tail < len(tokens) and tokens[-1 - tail][0] == "literal":
        tail += 1
    return (
        "".join(value for _kind, value in tokens[:head]),
        "".join(value for _kind, value in tokens[len(tokens) - tail :]),
    )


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


def _asks_for_a_colon_after_a_name(tokens: list[tuple[str, str]]) -> bool:
    """Whether a glob's literal text can stand in no host for its colon (R8-REV-2).

    A request's host has a colon only as an IPv6 address, where everything
    before the last colon is a hex digit or a colon
    (:data:`_BEFORE_AN_ADDRESS_S_LAST_COLON`). A glob that asks for anything
    else before a colon -- ``*.blocked.example:443``, a rule saved with its
    port by an earlier build -- matches none. What stands in a character
    class of two characters or more is not judged.
    """

    colons = [i for i, token in enumerate(tokens) if token == ("literal", ":")]
    if not colons:
        return False
    return any(
        kind == "literal" and value not in _BEFORE_AN_ADDRESS_S_LAST_COLON
        for kind, value in tokens[: colons[-1]]
    )


def _approved_by_rule(host: str, root: str, project: str | None) -> bool:
    """Whether a saved allow rule for ``request_network_access`` names ``host``.

    Read the way the card's own gate reads it (any matching deny vetoes), for
    the host and, like a grant, each parent name below the top label, except
    an exact built-in entry, which never extends to its children. The gate
    must answer ``allow`` *and* a rule must name the host (R2-13,
    :func:`_named_by_rule`): a wildcard rule alone opens nothing here.

    Item 7: a rule naming a shared suffix (:data:`SHARED_SUFFIXES`) answers
    that name alone. A deny is still asked about it on the way up.
    """

    store = settings_store()
    if store is None or not root or not host:
        return False
    try:
        named = _named_by_rule(store, root, project)
    except Exception:  # noqa: BLE001 - an unreadable rule grants nothing
        return False
    if not named:
        return False
    import ipaddress

    try:
        ipaddress.ip_address(host)
        candidates = [host]
    except ValueError:
        labels = host.split(".")
        exact = exact_builtin_domains()
        candidates = [host] + [
            parent
            for parent in (".".join(labels[i:]) for i in range(1, len(labels) - 1))
            if parent not in exact
        ]
    for candidate in candidates:
        try:
            decision = store.resolve_permission(
                root_frame_id=root,
                project_id=project or "default",
                tool="request_network_access",
                pattern_input=candidate,
            )
        except Exception:  # noqa: BLE001 - an unreadable rule grants nothing
            return False
        if decision == "deny":
            return False
        if (
            decision == "allow"
            and candidate in named
            and _approval_reaches(candidate, host)
        ):
            return True
    return False


def _granted_to(root: str) -> frozenset[str]:
    """The runtime grants that answer the session rooted at ``root``."""

    with _LOCK:
        return frozenset(_RUNTIME_GRANTS | _SESSION_GRANTS.get(root, set()))


def _denied_by_rule(host: str, root: str, project: str | None) -> bool:
    """Whether a saved deny rule for ``request_network_access`` matches ``host``.

    Read for the session rooted at ``root`` (the global rules alone for a
    caller that names none, a project's and the global ones for a project
    named without a session). An unreadable rule cannot be shown not to deny.
    """

    store = settings_store()
    if store is None:
        return False
    try:
        decision = store.resolve_permission(
            root_frame_id=root or None,
            project_id=(project or "default") if root else (project or None),
            tool=_NETWORK_TOOL,
            pattern_input=host,
        )
    except Exception:  # noqa: BLE001 - fail closed, as `_approved_by_rule` does
        return True
    return decision == "deny"


def _catalog_answers(host: str) -> bool:
    """Whether an enabled built-in category answers ``host`` (exactly or by suffix)."""

    exact = exact_builtin_domains()
    if host in exact:
        return True
    return any(_host_matches(host, item) for item in builtin_domains() - exact)


def closed_by_deny(host: str, *, root_frame_id: str = "", project_id: str = "") -> bool:
    """Whether a saved deny rule closes ``host`` where a listed grant applies.

    R3-NET-8, for the list on Settings -> Network: a deny wins over a grant
    (R3-NET-1) and over an allow rule naming the host, so a row listed as a
    grant can name a host every request to is refused. Read as the matcher
    reads it: for a session, its conversation, project and global rules; for
    a project, its own and the global ones; for neither, the global rules.
    """

    # R4-GATE-2: an enabled category's host is answered before any rule is
    # read (R2-13, R3-NET-1), so no deny closes it; marked, the row said a
    # host the session's tools and its kernel still reach could not be.
    if _catalog_answers(host):
        return False
    root = str(root_frame_id or "")
    if root:
        root, project = _session_of(root)
        return _denied_by_rule(host, root, project)
    return _denied_by_rule(host, "", str(project_id or "") or None)


def _grant_answers(host: str, root: str, project: str | None) -> bool:
    """Whether a runtime grant answers ``host`` for this session (R3-NET-1).

    A grant covers its name and every name below it, as before. A saved deny
    rule matching the host, or a name between it and the granted one, still
    wins -- the veto :func:`_approved_by_rule` applies to a rule. Without it a
    host approved "once" stayed open after the person denied it, and a glob
    deny (``*.example.org``) did not stop the grant of ``example.org`` its card
    allowed from opening the names the deny covers.

    R3-NET-4: the names it covers are the ones a rule's are
    (:func:`_approved_by_rule`): the host and each parent below the top label,
    and an address only whole. A grant of a top label (``com``) answered
    every name under it, which the same card answered "always" does not, and
    a grant of ``8.8.8`` let the Host tools reach ``1.8.8.8``, which the
    kernel egress proxy refuses.

    Item 7: and a grant of a shared suffix (:data:`SHARED_SUFFIXES`) answers
    that name alone, as the same card answered "always" does.
    """

    grants = _granted_to(root) - exact_builtin_domains()
    import ipaddress

    try:
        ipaddress.ip_address(host)
        candidates = [host]
    except ValueError:
        labels = host.split(".")
        candidates = [".".join(labels[i:]) for i in range(max(len(labels) - 1, 1))]
    if not any(candidate in grants for candidate in candidates):
        return False
    for candidate in candidates:
        if _denied_by_rule(candidate, root, project):
            return False
        if candidate in grants and _approval_reaches(candidate, host):
            return True
    return False


def granted_domains(*, frame_id: str | None = None) -> frozenset[str]:
    """Hosts granted at runtime that answer this session.

    The grants made with no session, plus those bound to the session of
    ``frame_id`` (default: the Host request being served). A saved rule is
    not listed here; :func:`domain_in_allowlist` reads it.
    """
    root, _project = _session_of(_current_frame() if frame_id is None else frame_id)
    return _granted_to(root)


def address_granted(host: str, *, frame_id: str | None = None) -> bool:
    """An IP literal granted exactly, at runtime or by a saved rule, for this session."""

    root, project = _session_of(_current_frame() if frame_id is None else frame_id)
    if host in _granted_to(root) and not _denied_by_rule(host, root, project):
        return True
    return _approved_by_rule(host, root, project)


def domain_in_allowlist(host_or_url: str, *, frame_id: str | None = None) -> bool:
    """Whether a host is in the built-in or explicitly granted catalog.

    Unlike :func:`domain_allowed`, this answer does not depend on whether
    allowlist enforcement is currently enabled.  The distinction matters for
    WSL Fake-IP DNS compatibility: accepting a synthetic 198.18.0.0/15 answer
    is safe only for a domain the host already knows or the user explicitly
    granted, even when the general egress policy is otherwise ``off``.

    Grants and saved rules answer only the session of ``frame_id`` (default:
    the Host request being served; the kernel egress proxy passes the frame
    of the kernel it serves), R1-NET-13.
    """

    host = domain_of(host_or_url)
    if not host or backslash_in_authority(host_or_url):
        return False
    # The catalog answers first: a built-in host reads no session (R2-13).
    if _catalog_answers(host):
        return True
    root, project = _session_of(_current_frame() if frame_id is None else frame_id)
    if _grant_answers(host, root, project):
        return True
    return _approved_by_rule(host, root, project)


def _granted_as(domain: str) -> str:
    """The host a grant of ``domain`` is stored, listed and taken back under.

    Read until it reads the same again. Text that is no host (``[@org]``)
    was stored as one reading (``@org``) and looked for, when revoked by the
    host the list showed, as another (``org``): a grant nothing could take
    back but a restart.
    """

    d = str(domain or "")
    # Two readings settled every text measured (300,000 drawn texts of up to
    # seven pieces of every kind); a third costs little and leaves a margin.
    for _ in range(3):
        d = domain_of(d) or _as_read(d)
    return d


def grant_domain(domain: str, *, origin: Mapping[str, Any] | None = None) -> str:
    """Widen the allowlist with `domain` (called AFTER the permission broker
    approves a request_network_access). Returns the normalized domain stored.

    ``origin`` (R1-NET-5) says where the grant came from (``source``, the
    session's ``frame_id`` / ``root_frame_id``); the first one is kept.

    R1-NET-13: with a session in ``origin`` the grant is bound to it, and an
    approval a saved allow rule already covers adds nothing (the rule is the
    grant). Without one it answers every caller, as an operator's grant."""
    d = _granted_as(domain)
    if not d:
        return d
    origin = origin or {}
    root = str(origin.get("root_frame_id") or "").strip()
    if root:
        _root, project = _session_of(str(origin.get("frame_id") or root))
        if _approved_by_rule(d, root, project):
            return d
    with _LOCK:
        if root:
            _SESSION_GRANTS.setdefault(root, set()).add(d)
        else:
            _RUNTIME_GRANTS.add(d)
        _GRANT_ORIGINS.setdefault(
            (root, d),
            {**{str(k): v for k, v in origin.items()}, "granted_at": time.time()},
        )
    return d


def revoke_domain(domain: str) -> bool:
    """Take a runtime grant back, from every session; the next request to it
    is decided afresh.

    Returns whether ``domain`` was granted (R1-NET-5)."""
    d = _granted_as(domain)
    with _LOCK:
        present = d in _RUNTIME_GRANTS
        _RUNTIME_GRANTS.discard(d)
        for root, hosts in list(_SESSION_GRANTS.items()):
            if d in hosts:
                present = True
                hosts.discard(d)
                if not hosts:
                    del _SESSION_GRANTS[root]
        for key in [key for key in _GRANT_ORIGINS if key[1] == d]:
            del _GRANT_ORIGINS[key]
    return present


def revoke_session_grant(root_frame_id: str, domain: str) -> bool:
    """Take back one session's grant of ``domain``; other sessions keep theirs.

    Returns whether that session had it (R3-NET-3). :func:`revoke_domain`
    takes a host back from every session at once.
    """

    root = str(root_frame_id or "")
    d = _granted_as(domain)
    if not root or not d:
        return False
    with _LOCK:
        hosts = _SESSION_GRANTS.get(root)
        present = hosts is not None and d in hosts
        if hosts is not None:
            hosts.discard(d)
            if not hosts:
                del _SESSION_GRANTS[root]
        _GRANT_ORIGINS.pop((root, d), None)
    return present


def forget_session(root_frame_id: str) -> None:
    """Drop the grants bound to a session that was deleted (R2-17).

    Nothing could use them any more -- a grant answers only its own root --
    but Settings -> Network went on listing each as "approved for one
    session" until the daemon stopped.
    """

    root = str(root_frame_id or "")
    if not root:
        return
    with _LOCK:
        _SESSION_GRANTS.pop(root, None)
        for key in [key for key in _GRANT_ORIGINS if key[0] == root]:
            del _GRANT_ORIGINS[key]


def grant_records() -> list[dict[str, Any]]:
    """Each runtime grant with its origin, sorted by host (R1-NET-5).

    ``scope`` is ``process`` for a grant made with no session and ``session``
    for one bound to the session in its ``root_frame_id`` (R1-NET-13)."""
    with _LOCK:
        keys = [("", d) for d in _RUNTIME_GRANTS] + [
            (root, d) for root, hosts in _SESSION_GRANTS.items() for d in hosts
        ]
        return [
            {
                "host": d,
                **_GRANT_ORIGINS.get((root, d), {}),
                "scope": "session" if root else "process",
                **({"root_frame_id": root} if root else {}),
            }
            for root, d in sorted(keys, key=lambda key: (key[1], key[0]))
        ]


def reset_grants() -> None:
    """Clear all runtime grants (test hook / a full network-lockdown reset)."""
    with _LOCK:
        _RUNTIME_GRANTS.clear()
        _SESSION_GRANTS.clear()
        _GRANT_ORIGINS.clear()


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
    policy that never issued.

    That target is a ``file:`` URL and nothing else: any other in which no
    host is read is not allowed. ``http://:8760/api/sessions`` read no host
    and was allowed, and a client dials an empty host as this machine."""
    if egress_mode() != "allowlist":
        return True
    if not domain_of(host_or_url):
        return (host_or_url or "").strip().lower().startswith("file://")
    return domain_in_allowlist(host_or_url)


#: The agent's host-side network tools whose destination it chooses itself.
#: Under ``ask`` mode a destination outside the enabled categories raises the
#: domain approval card (G-87). Fixed-destination tools (web search, the
#: science connectors) and the model provider's endpoint never ask here.
ASK_TOOLS = frozenset({"web_fetch", "web_download"})


def _is_loopback(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    import ipaddress

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def ask_host(url_or_host: str) -> str | None:
    """The host a request must ask about under ``ask`` mode, else ``None``.

    ``None`` in every other mode, for a loopback destination, and for a host
    in an enabled category or granted at runtime (an approved
    ``request_network_access``). Matching is the catalog's own: a suffix entry
    needs the boundary dot, an exact entry the whole host.
    """

    if egress_mode() != "ask":
        return None
    host = domain_of(url_or_host)
    if not host or _is_loopback(host):
        return None
    if domain_in_allowlist(host):
        return None
    return host


def _url_of_call(method: str, args: Any) -> str | None:
    """The URL a Host call asks for (``web_fetch`` / ``web_download``)."""

    if method not in ASK_TOOLS:
        return None
    first = args[0] if isinstance(args, (list, tuple)) and args else None
    url = first.get("url") if isinstance(first, Mapping) else first
    return url if isinstance(url, str) else None


def unsent_for_call(method: str, args: Any) -> str | None:
    """Why no request is made for a Host call's URL, in its tool's words.

    R9-CARD-2: ``None`` for a call a request is made for, and for any other
    call. A URL the tool refuses for the way it is written
    (``webtools.refuse_as_written``) is refused before a user is asked about
    it. Asked first, the card named the host the rules read in a URL nobody
    requested, and an approval "for good" granted that host. It is refused
    and not handed on unasked: a fetch may go by another route than the
    tool's (the Ollama web tools), which reads a URL its own way.

    The text is the tool's own for the same refusal (``Tool.execute``).
    """

    url = _url_of_call(method, args)
    if url is None:
        return None
    from openai4s import webtools  # it imports this module where it asks

    try:
        webtools.refuse_as_written(url)
    except webtools.SSRFBlocked as refusal:
        return str(refusal)
    except ValueError as refusal:
        return f"{method}: {refusal}"
    return None


def ask_host_for_call(method: str, args: Any) -> str | None:
    """:func:`ask_host` for a Host call's arguments (``web_fetch`` / ``web_download``)."""

    url = _url_of_call(method, args)
    if url is None or not url.strip():
        return None
    # R9-CARD-1: as the fetch reads it. Read here with a rule of its own,
    # text before ``://`` was a scheme: ``evil.example://pypi.org/`` was the
    # listed host pypi.org to the card, and to the fetch a host named
    # evil.example, asked for over https with no card.
    from openai4s import webtools  # it imports this module where it asks

    return ask_host(webtools.first_request(url))


def hop_access(url: str) -> str:
    """``allowed`` / ``needs approval`` / ``blocked`` for a request to ``url``.

    The rule a first request is decided by (G-87 ask, the strict allowlist),
    applied to any URL: a redirect target (R1-NET-3) or a location a HEAD
    reported without following it (H-65, ``tools.web_fetch.redirect_access``).
    """

    if ask_host(url):
        return "needs approval"
    if not domain_allowed(url):
        return "blocked"
    return "allowed"


#: R1-NET-3: how a redirect hop that :func:`hop_access` says needs approval is
#: decided, for the request being served. The caller that decided the first
#: request binds it (the Host dispatcher asks on the same card; the fixed-host
#: literature fetch refuses); ``None`` leaves the hop to :func:`check_url`.
_REDIRECT_DECIDER: contextvars.ContextVar[Callable[[str], None] | None] = (
    contextvars.ContextVar("openai4s_redirect_decider", default=None)
)

#: R9-RULE-2: what refuses a redirect hop of the request being served
#: whatever :func:`hop_access` says of it. The Host dispatcher binds the deny
#: of the tool the call is for; ``None`` refuses no hop.
_REDIRECT_REFUSER: contextvars.ContextVar[Callable[[str], None] | None] = (
    contextvars.ContextVar("openai4s_redirect_refuser", default=None)
)


@contextlib.contextmanager
def redirect_hops_decided_by(
    decide: Callable[[str], None] | None,
    refuse: Callable[[str], None] | None = None,
) -> Iterator[None]:
    """Decide every redirect hop needing approval in this block with ``decide(host)``.

    ``decide`` returns to let the hop go on and raises :class:`EgressBlocked`
    to refuse it. Binding ``None`` clears an outer binding: the rule belongs
    to the call being served, never to whoever called it.

    ``refuse(url)`` (R9-RULE-2) is asked about every hop, one that needs no
    approval too, before ``decide`` is: it raises :class:`EgressBlocked` for
    a hop that is not to be followed, and returns for any other.
    """

    token = _REDIRECT_DECIDER.set(decide)
    refuser = _REDIRECT_REFUSER.set(refuse)
    try:
        yield
    finally:
        _REDIRECT_REFUSER.reset(refuser)
        _REDIRECT_DECIDER.reset(token)


def check_redirect_hop(url: str, decided: set[str] | None = None) -> None:
    """Decide a redirect hop to ``url`` as a first request to it would be.

    Raises :class:`EgressBlocked` when the bound decider refuses. ``decided``
    holds the hosts already settled for this request (its first host
    included), so a chain that comes back to one is not asked about twice.
    """

    check_url(url)
    refuse = _REDIRECT_REFUSER.get()
    if refuse is not None:
        # R9-RULE-2: before a card is raised for the hop, and for a hop
        # that needs none.
        refuse(url)
    decide = _REDIRECT_DECIDER.get()
    if decide is None or hop_access(url) != "needs approval":
        return
    host = domain_of(url)
    if decided is not None and host in decided:
        return
    decide(host)
    if decided is not None:
        decided.add(host)


def ask_refusal(host: str, reason: str | None = None) -> str:
    """Why a request outside the enabled categories did not run (names host and setting)."""

    detail = f" ({reason})" if reason else ""
    return (
        f"network access to {host!r} was not approved{detail}. The host is "
        "outside the allowlist categories switched on in Settings -> Network "
        "(egress mode 'ask'). Ask the user to approve it on the approval card, "
        "or to switch on its category or set the egress mode to 'off' there."
    )


def blocked_message(domain: str) -> str:
    """The proxy-403-style soft error an agent sees for a blocked domain."""
    if not domain:
        return NO_ONE_HOST
    d = domain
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


#: Why a URL in which the rules read no one host is not requested.
NO_ONE_HOST = (
    "proxy 403: this URL names no host the egress allowlist can check (its "
    "host is empty, or its authority holds a backslash, which some clients "
    "read as the end of the host). Write the URL with its host, as "
    "https://host/path."
)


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
    if backslash_in_authority(url):
        # A backslash ends the authority for another client than the one
        # this reading follows.
        raise EgressBlocked(NO_ONE_HOST)
    # An empty host is asked about too: it is no host the rules allow, and a
    # client dials it as this machine.
    if not domain_allowed(host):
        raise EgressBlocked(blocked_message(host))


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
        if backslash_in_authority(m.group(0)):
            host = ""
        # A URL the rules read no one host in is kept as "", which they
        # refuse (``domain_allowed``); left out, it was never checked.
        if host not in out:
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
