"""Property tests for ``openai4s share import``'s SSRF guard (``share/fetch.py``).

The daemon downloads a share bundle from a link a person pasted, so every
hop of that download is untrusted input. Name resolution is replaced by a
table the test controls; nothing is dialled.

| Bug class | Property | Fixes |
| --- | --- | --- |
| a hop was dialled at a port, scheme or address the guard should refuse | ``test_a_hop_is_dialled_only_at_https_and_public_addresses_it_checked`` | bf6a7f4a3, c6fb82390 |
| a redirect hop was dialled without being checked, or at another address | ``test_every_redirect_hop_is_checked_before_it_is_dialled`` | 2c968a7b1 |
"""

from __future__ import annotations

import io
import ipaddress
import socket
import urllib.error
import urllib.parse
from email.message import Message
from unittest import mock

from hypothesis import given
from hypothesis import strategies as st

from openai4s.share import fetch

#: (network, public?) -- one network per class the guard must tell apart.
_NETWORKS = (
    ("8.8.8.0/24", True),
    ("1.1.1.0/24", True),
    ("93.184.216.0/24", True),
    ("2606:4700::/48", True),
    ("10.0.0.0/8", False),
    ("172.16.0.0/12", False),
    ("192.168.0.0/16", False),
    ("127.0.0.0/8", False),
    ("169.254.0.0/16", False),
    ("100.64.0.0/10", False),  # shared address space (RFC 6598)
    ("224.0.0.0/4", False),
    ("240.0.0.0/4", False),
    ("0.0.0.0/8", False),
    ("192.0.2.0/24", False),
    ("198.18.0.0/15", False),
    ("::1/128", False),
    ("fc00::/7", False),
    ("fe80::/10", False),
    ("fec0::/10", False),
    ("::ffff:10.0.0.0/104", False),
    ("::ffff:100.64.0.0/106", False),
    ("64:ff9b::a00:0/104", False),  # NAT64 of 10.0.0.0/8
    ("2002:a00::/24", False),  # 6to4 of 10.0.0.0/8
    ("2001::/32", False),  # Teredo
)


@st.composite
def _address(draw):
    # Half public, half not: a hop is mostly otherwise acceptable, so the one
    # defect a case carries is what decides it.
    network_text, public = draw(
        st.one_of(
            st.sampled_from([n for n in _NETWORKS if n[1]]),
            st.sampled_from([n for n in _NETWORKS if not n[1]]),
        )
    )
    network = ipaddress.ip_network(network_text)
    offset = draw(
        st.integers(min_value=0, max_value=min(network.num_addresses - 1, 2**20))
    )
    return str(network[offset]), public


def _resolver(table: dict[str, list[str]]):
    def getaddrinfo(host, port, *args, **kwargs):
        host = str(host).strip("[]")
        try:
            ipaddress.ip_address(host)
            answers = [host]
        except ValueError:
            answers = table.get(host.lower(), [])
        if not answers:
            raise socket.gaierror("no such name")
        out = []
        for answer in answers:
            family = socket.AF_INET6 if ":" in answer else socket.AF_INET
            out.append((family, socket.SOCK_STREAM, 6, "", (answer, 443)))
        return out

    return getaddrinfo


def _host_text(address: str) -> str:
    return f"[{address}]" if ":" in address else address


@st.composite
def _hop(draw):
    """A hop URL, the resolver answers for its name, and what the answers are."""

    scheme = draw(
        st.one_of(
            st.just("https"), st.sampled_from(("http", "HTTPS", "ftp", "file", ""))
        )
    )
    userinfo = draw(
        st.one_of(st.just(""), st.sampled_from(("user@", "user:pw@", ":@")))
    )
    literal = draw(st.booleans())
    answers = draw(st.lists(_address(), min_size=1, max_size=3))
    if literal:
        host = _host_text(answers[0][0])
        answers = answers[:1]
    else:
        host = draw(
            st.sampled_from(("share.example", "relay.example.org", "localhost"))
        )
        if host == "localhost":
            answers = [("127.0.0.1", False)]
    port = draw(
        st.one_of(
            st.none(),
            st.integers(min_value=0, max_value=65535),
            st.integers(min_value=65536, max_value=10**6),
        )
    )
    path = draw(st.sampled_from(("/bundle", "/s/abc", "", "/x?y=1")))
    netloc = userinfo + host + ("" if port is None else f":{port}")
    prefix = f"{scheme}://" if scheme else "//"
    return (
        prefix + netloc + path,
        host,
        [a for a, _ in answers],
        all(public for _, public in answers),
        port,
    )


@given(
    hop=_hop(),
    allow_insecure=st.booleans(),
    # One network per example as well, so each class is decided on its own.
    network=st.sampled_from(_NETWORKS),
)
def test_a_hop_is_dialled_only_at_https_and_public_addresses_it_checked(
    hop, allow_insecure, network
):
    """A share hop is let through only as ``https`` with no credentials, a port
    a socket can have, and a name whose every address is public -- the
    shared address space, private, loopback, link-local, reserved and
    IPv4-in-IPv6 forms included -- and is pinned to exactly the addresses
    checked; the one exemption is a loopback hop under ``allow_insecure``.
    Anything else is a ``BundleFetchError``, never another exception.

    Generalises: bf6a7f4a3, c6fb82390
    """

    url, host, answers, public, port = hop
    table = {"share.example": answers, "relay.example.org": answers}
    with mock.patch.object(socket, "getaddrinfo", _resolver(table)):
        # Liveness: an ordinary share link to a public address is let through.
        assert fetch._validate_url(
            "https://8.8.8.8/bundle", allow_insecure=allow_insecure
        ) == (False, ("8.8.8.8", ("8.8.8.8",)))
        # The network's first host address, by name: refused unless public.
        first = str(next(iter(ipaddress.ip_network(network[0]).hosts()), ""))
        first = first or str(ipaddress.ip_network(network[0])[0])
        table["share.example"] = [first]
        try:
            fetch._validate_url("https://share.example/b", allow_insecure=False)
            let_through = True
        except fetch.BundleFetchError:
            let_through = False
        assert let_through == network[1], network
        table["share.example"] = answers
        try:
            exempt, pin = fetch._validate_url(url, allow_insecure=allow_insecure)
        except fetch.BundleFetchError:
            return
    assert port is None or 0 <= port <= 65535, url
    # No credential rides along (an empty `:@` carries none).
    parsed = urllib.parse.urlparse(url)
    assert not parsed.username and not parsed.password, url
    if exempt:
        assert allow_insecure and host in ("localhost", "127.0.0.1", "[::1]"), url
        assert pin is None
        return
    assert url.lower().startswith("https://"), url
    assert public, (url, answers)
    assert pin is not None
    pinned_host, pinned = pin
    assert pinned_host == host.strip("[]").lower()
    assert set(pinned) == set(answers)


class _Redirect(urllib.error.HTTPError):
    def __init__(self, url: str, location: str | None) -> None:
        headers = Message()
        if location is not None:
            headers["Location"] = location
        super().__init__(url, 302, "Found", headers, io.BytesIO(b""))


class _Body(io.BytesIO):
    headers: dict = {}


_LOCATIONS = (
    "https://share.example/bundle",
    "https://relay.example.org/next",
    "/relative/hop",
    "http://share.example/plain",
    "https://127.0.0.1/inside",
    "https://10.0.0.5/lan",
    "https://100.64.1.1/cgnat",
    "https://share.example:70000/port",
    "https://user:pw@share.example/creds",
    "https://[::1/bad",
    "//relay.example.org/scheme-relative",
)


@given(
    chain=st.lists(st.sampled_from(_LOCATIONS), max_size=5),
    relay_answers=st.lists(_address(), min_size=1, max_size=2),
)
def test_every_redirect_hop_is_checked_before_it_is_dialled(chain, relay_answers):
    """However a share server redirects, each hop is validated before it is
    dialled, is dialled pinned to the addresses validated for it, and a hop
    the guard refuses ends the import with ``BundleFetchError``.

    Generalises: 2c968a7b1
    """

    table = {
        "share.example": ["93.184.216.34"],
        "relay.example.org": [a for a, _ in relay_answers],
    }
    validated: list[tuple[str, object]] = []
    dialled: list[tuple[str, object]] = []
    real_validate = fetch._validate_url

    def validate(url, *, allow_insecure):
        result = real_validate(url, allow_insecure=allow_insecure)
        validated.append((url, result[1]))
        return result

    def fake_open(request, *, timeout, pin):
        dialled.append((request.full_url, pin))
        hop = len(dialled) - 1
        if hop < len(chain):
            raise _Redirect(request.full_url, chain[hop])
        return _Body(b"bundle")

    with (
        mock.patch.object(socket, "getaddrinfo", _resolver(table)),
        mock.patch.object(fetch, "_validate_url", validate),
        mock.patch.object(fetch, "_open", fake_open),
    ):
        try:
            body = fetch.fetch_bundle("https://share.example/bundle")
        except fetch.BundleFetchError:
            body = None
    # Every dialled hop is the validated hop just before it, with its pin.
    assert dialled == validated[: len(dialled)]
    assert len(validated) - len(dialled) in (0, 1)
    for url, pin in dialled:
        assert url.startswith("https://")
        parsed = urllib.parse.urlparse(url)
        assert not parsed.username and not parsed.password
        assert pin is not None and set(pin[1]) == set(table[pin[0]])
        for address in pin[1]:
            assert ipaddress.ip_address(address).is_global
    if body is not None:
        assert len(dialled) == len(chain) + 1 <= fetch._MAX_REDIRECTS + 1
