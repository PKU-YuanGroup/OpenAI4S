"""Property tests: what the web tools send, to whom, and through what.

Each property states a rule that a run of fixes established for one input
and that holds for every input of its kind. The fixes it generalises are
named in its docstring.

| Bug class | Property | Fixes |
|---|---|---|
| the rules are asked about one host and the client dials another | `test_the_rules_are_asked_about_the_host_the_client_dials` | a760aadf1, a3863bfb0, 89032e262, daaa52001, a04c04f2b, 51bdfa11c, 1eae987a8, 934e4529f, c43523881, 5bcda0270, f53880ccf |
| a URL is sent with characters a request line cannot carry | `test_a_url_is_sent_in_ascii_the_client_accepts` | e2d1020c3, 58f31457b |
| a contact address is asked for a request whose headers the client refuses | `test_a_request_goes_out_only_with_headers_the_client_sends` | dbe85fb46 |
| an opener built here answers a URL that is not http(s) | `test_an_opener_opens_http_and_nothing_else` | 0098616fe |
| `ALL_PROXY` is ignored, or a SOCKS proxy is used or named with its password | `test_a_proxy_is_the_one_the_environment_names_or_refused_by_name` | 477795a73 |
| a rate-limited host is asked too often, or a 429 is waited on without bound | `test_a_rate_limited_host_is_asked_within_its_limit` | ce8cb21ce |
| an address of a retired or private range is taken for public | `test_an_address_the_proxy_dials_is_a_global_one` | 58f31457b |

Offline and hermetic: no name is resolved and no socket is opened; the
client is asked only how it would write and address a request.
"""

from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s import egress, webtools
from openai4s.security import egress_proxy


def _no_dns(*_args: object, **_kwargs: object) -> object:
    raise AssertionError("a property resolved a name")


# --------------------------------------------------------------------------- #
# URLs, written every way a page, a person or a model writes one
# --------------------------------------------------------------------------- #

_NAMES = [
    "example.org",
    "Example.ORG",
    "b\u00fccher.example",
    "xn--bcher-kva.example",
    "a.b.example",
]
_ADDRESSES = [
    "127.0.0.1", "8.8.8.8", "0177.0.0.1", "0x7f.1", "2130706433", "1.2.3", "8.8.8.8.",
    "[::1]", "[2001:db8::1]", "[::ffff:8.8.8.8]", "[fe80::1%25eth0]", "[2001:DB8:0:0:0:0:0:1]",
]  # fmt: skip
_NOISE = [
    "", "", "%41", "%2e", "%2E", ".", "\u3002", "\uff0e", "\u200b", "\u00ad", "%E2%80%8B", "%00",
    "%25", "@", ":", " ", "\t", "\n", "%0a", "#", "?", "/", "%2f", "\uff20", "\u00fc", "*",
]  # fmt: skip
_PORTS = [
    "",
    ":80",
    ":443",
    ":8443",
    ":0080",
    ":",
    ":65535",
    ":65536",
    ": 80",
    ":+80",
    ":\uff18\uff10",
    ":8_0",
]
_TAILS = [
    "",
    "/",
    "/a b",
    "/\u86cb?q=\u767d",
    "?x",
    "#f",
    "/p?q=<a>&r={b}",
    "/%zz",
    "/x#@evil.example",
]


@st.composite
def urls(draw) -> str:
    scheme = draw(st.sampled_from(["http", "https", "HTTPS", "Http"]))
    user = draw(st.sampled_from(["", "", "u@", "u:p@", "a@b@", "evil.example@"]))
    host = draw(st.sampled_from(_NAMES + _ADDRESSES))
    if not host.startswith("["):
        at = draw(st.integers(0, len(host)))
        host = host[:at] + draw(st.sampled_from(_NOISE)) + host[at:]
    if draw(st.booleans()):
        host = "".join(
            (
                "%%%02X" % ord(ch)
                if ch.isascii() and ch.isalnum() and draw(st.integers(0, 4)) == 0
                else ch
            )
            for ch in host
        )
    return f"{scheme}://{user}{host}{draw(st.sampled_from(_PORTS))}{draw(st.sampled_from(_TAILS))}"


def _written(url: str) -> bool:
    """Whether the tools go on to ask the rules about ``url``."""
    try:
        webtools.refuse_as_written(url)
    except Exception:  # noqa: BLE001 - every refusal: no request is made
        return False
    return True


def _client_dials(url: str) -> str:
    """The host urllib's client would connect to for ``url``, as an address
    or a name in lower case without its root dot -- asked of the client."""
    request = urllib.request.Request(url)
    connection = http.client.HTTPConnection(request.host)
    host = connection.host
    try:
        address = ipaddress.ip_address(host)  # with its zone, as it is dialled
    except ValueError:
        try:  # numbers the resolver adds up to an address: 2130706433, 0x7f.1
            return str(ipaddress.IPv4Address(socket.inet_aton(host)))
        except (OSError, ValueError):
            return host.lower().rstrip(".")
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(address)


def _as_an_address(host: str) -> str:
    try:
        return str(ipaddress.ip_address(host))
    except ValueError:
        return host


# --------------------------------------------------------------------------- #
# properties
# --------------------------------------------------------------------------- #


@given(urls())
def test_the_rules_are_asked_about_the_host_the_client_dials(url: str) -> None:
    """A URL the tools go on to request is asked about under the host the
    HTTP client then connects to, whatever escapes, user names, ports,
    stops or international letters it is written with.

    Generalises: a760aadf1, a3863bfb0, 89032e262, daaa52001, a04c04f2b,
    51bdfa11c, 1eae987a8, 934e4529f, c43523881, 5bcda0270, f53880ccf.
    """
    with mock.patch.object(socket, "getaddrinfo", _no_dns):
        if not _written(url):
            return
        first = webtools.first_request(url)
        asked = _as_an_address(egress.domain_of(first))
    assert asked, url
    assert _client_dials(first) == asked, (url, first)


_CONTROLS = re.compile(r"[\x00-\x1f\x7f]")


@given(
    urls()
    | st.text(st.characters(blacklist_categories=("Cs",)), max_size=12).map(
        lambda text: "https://example.org/" + text
    )
)
def test_a_url_is_sent_in_ascii_the_client_accepts(url: str) -> None:
    """A URL the tools request is sent in ASCII, with no space and no
    character a URL has no use for, in a request line the HTTP client
    accepts -- or, holding a control character, one the client refuses
    before anything is sent.

    Generalises: e2d1020c3, 58f31457b.
    """
    with mock.patch.object(socket, "getaddrinfo", _no_dns):
        if not _written(url):
            return
        sent = webtools.first_request(url)
    assert sent.isascii(), (url, sent)
    assert not any(ch in sent for ch in ' "<>\\^`{|}'), (url, sent)
    parts = urllib.parse.urlsplit(sent)
    target = (parts.path or "/") + ("?" + parts.query if parts.query else "")
    connection = http.client.HTTPConnection("example.org")
    if _CONTROLS.search(target):
        with pytest.raises(http.client.InvalidURL):
            connection.putrequest("GET", target)
    else:
        connection.putrequest("GET", target)


_BREAKS = ["\r\n ", "\r\n\t", "\n", "\r", "\r\n", "\n ", ""]


@given(
    st.dictionaries(
        st.sampled_from(["User-Agent", "Accept", "X-Api-Key", "From"]),
        st.tuples(
            st.sampled_from(["a", "b c", "tool/1.0"]),
            st.sampled_from(_BREAKS),
            st.sampled_from(["", "x", "Host: evil"]),
        ).map("".join),
        max_size=3,
    )
)
def test_a_request_goes_out_only_with_headers_the_client_sends(
    headers: dict[str, str],
) -> None:
    """A request is taken to go out -- and a contact address asked for it --
    only where the HTTP client sends each of its headers on one line.

    Generalises: dbe85fb46.
    """
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=pubmed"
    with (
        mock.patch.object(webtools, "network_allowed", lambda: True),
        mock.patch.object(socket, "getaddrinfo", _no_dns),
    ):
        goes_out = webtools._would_go_out(url, headers)
    if goes_out:
        connection = http.client.HTTPConnection("eutils.ncbi.nlm.nih.gov")
        connection.putrequest("GET", "/")
        for name, value in headers.items():
            connection.putheader(name, value)


@given(
    st.sampled_from(["file", "FILE", "data", "Data", "jar", "gopher", "about"]),
    st.sampled_from(
        [
            ":///etc/hosts",
            ":,secret",
            ":text/plain;base64,c2VjcmV0",
            "://localhost/etc/passwd",
        ]
    ),
)
def test_an_opener_opens_http_and_nothing_else(scheme: str, rest: str) -> None:
    """An opener the web tools build refuses every URL that is not
    ``http(s)://``: no file of this machine, no ``data:`` URL, nothing else
    is answered.

    Generalises: 0098616fe.
    """
    opener = webtools._no_redirect_opener()
    with pytest.raises(
        (webtools.UnsupportedURL, urllib.error.URLError, ValueError, OSError)
    ) as raised:
        opener.open(scheme + rest, timeout=1)
    assert not isinstance(raised.value, urllib.error.HTTPError)


_PROXIES = [
    "http://proxy.example:3128",
    "https://u:pw-s3cret@proxy.example:443",
    "socks5://u:pw-s3cret@socks.example:1080",
    "socks5h://socks.example:1080",
    "socks4://socks.example",
]


@pytest.mark.stubbed_backend
@given(
    st.dictionaries(
        st.sampled_from(["http", "https", "all"]), st.sampled_from(_PROXIES), max_size=3
    ),
    st.sampled_from(["http", "https"]),
)
def test_a_proxy_is_the_one_the_environment_names_or_refused_by_name(
    proxies: dict[str, str], scheme: str
) -> None:
    """A request goes through the proxy its scheme's variable names, else the
    one ``ALL_PROXY`` names; one that is no HTTP proxy is refused, naming
    the variable and never the proxy's text, which may hold a password.

    Generalises: 477795a73.
    """
    with (
        mock.patch.object(urllib.request, "getproxies", lambda: dict(proxies)),
        mock.patch.object(urllib.request, "proxy_bypass", lambda _host: False),
        mock.patch.dict("os.environ", {}, clear=False),
    ):
        handler = webtools._ProxyHandler()
        # Where urllib hands a request on to the opener again, nothing opens it.
        handler.parent = mock.Mock()
        chosen = proxies.get(scheme) or proxies.get("all")
        request = urllib.request.Request(f"{scheme}://target.example/x")
        request.timeout = 1.0  # set by the opener that hands it on
        if chosen is None:
            assert not hasattr(handler, f"{scheme}_open"), proxies
            return
        if chosen.split("://", 1)[0] in ("http", "https"):
            getattr(handler, f"{scheme}_open")(request)
            assert (
                request.host == urllib.parse.urlsplit(chosen).netloc.rpartition("@")[2]
            ), (
                proxies,
                request.host,
            )
            return
        with pytest.raises(webtools.ProxyUnsupported) as raised:
            getattr(handler, f"{scheme}_open")(request)
    said = str(raised.value)
    assert "s3cret" not in said and chosen not in said, said
    variable = "ALL_PROXY" if scheme not in proxies else f"{scheme.upper()}_PROXY"
    assert variable in said, (proxies, said)


@given(
    st.lists(st.floats(0, 3, allow_nan=False), min_size=1, max_size=12),
    st.sampled_from(sorted(webtools.HOST_RATE_LIMITS)),
    st.one_of(
        st.none(),
        st.sampled_from(
            [
                "0",
                "1",
                "-5",
                "9",
                "10",
                "11",
                "86400",
                "1e9",
                "x",
                "",
                "Wed, 21 Oct 2015 07:28:00 GMT",
            ]
        ),
    ),
    st.sampled_from([200, 429, 503]),
    st.booleans(),
)
def test_a_rate_limited_host_is_asked_within_its_limit(
    gaps: list[float], host: str, retry_after: str | None, status: int, retried: bool
) -> None:
    """Requests to a host that publishes a rate limit start no more often
    than it allows in any window, however they arrive; and a 429 is retried
    once, after a wait no longer than the cap and never negative.

    Generalises: ce8cb21ce.
    """
    count, window = webtools.HOST_RATE_LIMITS[host]
    now = [0.0]

    def sleep(seconds: float) -> None:
        assert seconds >= 0
        now[0] += seconds

    throttle = webtools.HostThrottle(clock=lambda: now[0], sleep=sleep)
    starts = []
    for gap in gaps:
        now[0] += gap
        throttle.wait(f"https://{host}/x")
        starts.append(now[0])
    for at, start in enumerate(starts):
        assert (
            sum(1 for other in starts[at:] if other < start + window - 1e-9) <= count
        ), starts
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    wait = webtools._retry_after_429(status, headers, retried)
    if status != 429 or retried:
        assert wait is None
    elif wait is not None:
        assert 0 <= wait <= webtools.RETRY_AFTER_MAX_S, (retry_after, wait)


_RANGES = [
    "fec0::/10", "fc00::/7", "fe80::/10", "::ffff:0:0/96", "2001:db8::/32", "::/128", "::1/128",
    "10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10",
    "2001::/32", "2002::/16", "64:ff9b::/96", "8.8.8.0/24", "2606:4700::/32",
]  # fmt: skip


@st.composite
def addresses(draw) -> str:
    network = ipaddress.ip_network(draw(st.sampled_from(_RANGES)))
    return str(network[draw(st.integers(0, min(network.num_addresses - 1, 2**64)))])


@given(addresses())
def test_an_address_the_proxy_dials_is_a_global_one(address: str) -> None:
    """An address the egress proxy takes for public is global as
    ``ipaddress`` reads it, and in no range retired for private use
    (site-local ``fec0::/10``) -- an IPv4 address mapped into IPv6 read as
    the IPv4 address it is.

    Generalises: 58f31457b.
    """
    if not egress_proxy.address_is_public(address):
        return
    ip = ipaddress.ip_address(address)
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    assert ip.is_global, address
    assert not (isinstance(ip, ipaddress.IPv6Address) and ip.is_site_local), address
