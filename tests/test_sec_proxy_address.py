"""An IPv6 address that carries an IPv4 address is judged as that IPv4 address.

``address_is_public`` unwrapped the IPv4-mapped (``::ffff:0:0/96``), NAT64
and 6to4 forms, and refused Teredo. Two more forms carry an IPv4 address in
their last 32 bits and were judged as IPv6 addresses, which ``ipaddress``
calls global: the IPv4-compatible form (``::/96``, ``::127.0.0.1`` written
``::7f00:1``) and the IPv4-translated form (``::ffff:0:0:0/96``, RFC 2765,
``::ffff:0:7f00:1``). A resolver answer (an AAAA record for an allowed name)
or a literal in a CONNECT in either form passed as public, and a stack that
routes them to IPv4 dials loopback, a private network or the cloud
metadata address. The proxy, the Host's web tools and ``share import`` all
ask ``address_is_public``.

Now both forms are judged as the IPv4 address they carry, as the mapped
form is.
"""

from __future__ import annotations

import ipaddress
import itertools

import pytest

from openai4s.security.egress_proxy import address_is_public

#: IPv4 addresses no request may reach, and two it may.
_INNER = (
    "127.0.0.1",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",
    "100.100.100.200",
    "0.0.0.1",
    "224.0.0.1",
    "255.255.255.255",
    "192.0.2.1",
    "8.8.8.8",
    "93.184.216.34",
)


def _wrapped(inner: str):
    """Every IPv6 form that carries ``inner`` in its last 32 bits."""

    low = int(ipaddress.IPv4Address(inner))
    yield "mapped", ipaddress.IPv6Address((0xFFFF << 32) | low)
    yield "compatible", ipaddress.IPv6Address(low)
    yield "translated", ipaddress.IPv6Address((0xFFFF << 48) | low)


@pytest.mark.parametrize(
    "address",
    ["::7f00:1", "::127.0.0.1", "::ffff:0:7f00:1", "::a9fe:a9fe", "::ffff:0:a9fe:a9fe"],
)
def test_a_compatible_or_translated_private_address_is_not_public(address):
    assert address_is_public(address) is False


@pytest.mark.parametrize("inner", _INNER)
def test_every_form_answers_as_the_ipv4_address_it_carries(inner):
    """P (exhaustive over ``_INNER`` and the three forms): each IPv6 form is
    public exactly when the IPv4 address it carries is."""

    expected = address_is_public(inner)
    for form, address in _wrapped(inner):
        for spelled in (str(address), address.exploded):
            assert address_is_public(spelled) is expected, (form, spelled)


def test_every_address_in_the_two_forms_follows_its_ipv4_address():
    """P (exhaustive): every IPv4 address whose four bytes are each one of
    0, 1, 10, 127, 169, 172, 192, 254, 255 (6,561 addresses), carried in the
    compatible and the translated form."""

    checked = 0
    for parts in itertools.product((0, 1, 10, 127, 169, 172, 192, 254, 255), repeat=4):
        inner = ".".join(map(str, parts))
        expected = address_is_public(inner)
        low = int(ipaddress.IPv4Address(inner))
        for address in (
            ipaddress.IPv6Address(low),
            ipaddress.IPv6Address((0xFFFF << 48) | low),
        ):
            assert address_is_public(str(address)) is expected, (inner, str(address))
            checked += 1
    assert checked == 2 * 9**4


def test_a_public_ipv6_address_is_still_public():
    for address in ("2606:4700:4700::1111", "2001:4860:4860::8888"):
        assert address_is_public(address) is True
