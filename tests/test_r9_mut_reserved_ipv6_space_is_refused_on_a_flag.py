"""R9-MUT-1: the Host's fetch guards refuse reserved IPv6 space, on a flag of their own.

The Host's two fetch guards, the web tools and ``openai4s share import``,
refuse an address when one of six ``ipaddress`` flags is set for it, or when
the kernel's proxy would refuse it (R8-REV-5). Nothing tried an address that
only a flag refuses: with the six flags taken out of a guard, every test
still passed. The fifth independent review made that change by hand and
nothing caught it.

Over a sweep of both families one flag decides alone: ``is_reserved``, for
the IPv6 space the IETF holds back -- all that lies outside ``2000::/3``
but for the unique-local, link-local, site-local and multicast blocks.
``ipaddress`` calls such an address global, since no registry entry makes it
private, so the proxy's question lets it through. No route leads there
today, and a network that numbers its hosts out of that space is an inside
one. The other five flags never decide alone: whatever they flag, over the
sweep, the proxy refuses as well.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import ipaddress
import socket

import pytest

from openai4s import webtools
from openai4s.security import egress_proxy
from openai4s.share import fetch as share_fetch

FLAGS = (
    "is_private",
    "is_loopback",
    "is_link_local",
    "is_reserved",
    "is_multicast",
    "is_unspecified",
)

#: One address in each block ``ipaddress`` holds as reserved, and the last
#: before the link-local block. The same in the five interpreters from 3.10
#: to 3.14: each has ``is_reserved`` alone of the six, and the proxy's
#: ``address_is_public`` answers yes for each. The first stands for ``::/8``
#: outside its lowest ``/96``: an address there (``::2``) holds an IPv4
#: address, which the proxy now reads and refuses itself.
RESERVED = [
    "0:1::1",
    "1::1",
    "200::1",
    "400::1",
    "800::1",
    "1000::1",
    "4000::1",
    "6000::1",
    "8000::1",
    "a000::1",
    "c000::1",
    "e000::1",
    "f000::1",
    "f800::1",
    "fe00::1",
    "fe7f::1",
]

PUBLIC = "2606:4700:4700::1111"


def _info(address: str, port: int = 0) -> tuple:
    """One ``getaddrinfo`` row for ``address``."""

    if ":" in address:
        return (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0))
    return (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))


def _flags(address: str) -> list[str]:
    addr = ipaddress.ip_address(address)
    return [name for name in FLAGS if getattr(addr, name)]


@pytest.mark.parametrize("address", RESERVED)
def test_only_the_reserved_flag_refuses_these(address):
    """The premise. When the proxy refuses them too, the flag is belt and braces."""

    assert _flags(address) == ["is_reserved"]
    assert egress_proxy.address_is_public(address) is True


def test_the_ipv4_compatible_corner_is_refused_by_the_proxy_as_well():
    """``::2`` has ``is_reserved`` alone too, and is ``0.0.0.2`` inside."""

    assert _flags("::2") == ["is_reserved"]
    assert egress_proxy.address_is_public("::2") is False
    assert webtools._public_addresses("name.example", [_info("::2")]) is None


@pytest.mark.parametrize("address", RESERVED)
def test_the_web_tools_refuse_reserved_space(address):
    assert webtools._public_addresses("name.example", [_info(address)]) is None


def test_the_web_tools_keep_the_address_beside_it():
    assert webtools._public_addresses("name.example", [_info(PUBLIC)]) == (PUBLIC,)


@pytest.mark.parametrize("address", ["4000::1", "::2", "fe7f::1"])
def test_one_reserved_answer_refuses_the_whole_lookup(address):
    answers = [_info(PUBLIC), _info(address)]

    assert webtools._public_addresses("name.example", answers) is None
    assert webtools._public_addresses("name.example", answers[::-1]) is None


@pytest.mark.parametrize("address", RESERVED)
def test_share_import_refuses_reserved_space(monkeypatch, address):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [_info(address)])

    with pytest.raises(share_fetch.BundleFetchError, match="private address"):
        share_fetch._reject_private("name.example")


def test_share_import_keeps_the_address_beside_it(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: [_info(PUBLIC)])

    assert share_fetch._reject_private("name.example") == (PUBLIC,)


# -- sweeps --------------------------------------------------------------------

#: The first host of every /16 of IPv6 and of every /8 of IPv4.
SWEEP = [f"{prefix:x}::1" for prefix in range(0x10000)] + [
    f"{first}.0.0.1" for first in range(256)
]


#: A host of each block the IANA registries set apart for a purpose, where
#: the other five flags are set. One of them the proxy alone refuses:
#: ``100.64.0.1``, in the shared address space (R8-REV-5).
SPECIAL = [
    "0.0.0.1",
    "10.0.0.1",
    "100.64.0.1",
    "127.0.0.1",
    "169.254.0.1",
    "172.16.0.1",
    "192.0.0.1",
    "192.0.0.9",
    "192.0.0.170",
    "192.0.2.1",
    "192.31.196.1",
    "192.52.193.1",
    "192.88.99.1",
    "192.168.0.1",
    "192.175.48.1",
    "198.18.0.1",
    "198.51.100.1",
    "203.0.113.1",
    "224.0.0.1",
    "239.255.255.255",
    "240.0.0.1",
    "255.255.255.255",
    "::",
    "::1",
    "64:ff9b:1::1",
    "100::1",
    "2001::1",
    "2001:1::1",
    "2001:2::1",
    "2001:3::1",
    "2001:4:112::1",
    "2001:10::1",
    "2001:20::1",
    "2001:30::1",
    "2001:db8::1",
    "2002::1",
    "2620:4f:8000::1",
    "3fff::1",
    "5f00::1",
    "fc00::1",
    "fd00::1",
    "fe80::1",
    "fec0::1",
    "ff02::1",
]


def test_the_reserved_flag_is_the_one_that_decides_alone():
    alone: dict[str, int] = {}
    flagged: dict[str, int] = {}
    for address in SWEEP + SPECIAL:
        flags = _flags(address)
        for name in flags:
            flagged[name] = flagged.get(name, 0) + 1
        if flags and egress_proxy.address_is_public(address):
            for name in flags:
                alone[name] = alone.get(name, 0) + 1

    # Each of the six is set somewhere in what was tried.
    assert set(flagged) == set(FLAGS)
    assert set(alone) == {"is_reserved"}
    # Seven eighths of the space is held back, less the blocks set apart
    # in it for a purpose: 56,446 of the 65,536 first hosts.
    assert alone["is_reserved"] > 50_000


def test_the_web_tools_refuse_what_a_flag_or_the_proxy_refuses():
    """Neither narrower than the two together, nor wider."""

    for address in SWEEP + SPECIAL:
        refused = bool(_flags(address)) or not egress_proxy.address_is_public(address)
        kept = webtools._public_addresses("name.example", [_info(address)])
        assert (kept is None) == refused, address
        if not refused:
            assert kept == (address,)


def test_share_import_refuses_what_a_flag_or_the_proxy_refuses(monkeypatch):
    answer: list[tuple] = []
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: list(answer))
    kept = refused = 0
    for address in SWEEP[::16] + RESERVED + SPECIAL:
        expected = bool(_flags(address)) or not egress_proxy.address_is_public(address)
        answer[:] = [_info(address)]
        try:
            share_fetch._reject_private("name.example")
        except share_fetch.BundleFetchError:
            assert expected, address
            refused += 1
        else:
            assert not expected, address
            kept += 1

    assert kept > 400 and refused > 3000, (kept, refused)
