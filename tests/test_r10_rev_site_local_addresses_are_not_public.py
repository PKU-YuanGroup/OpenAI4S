"""R10-REV-3: an address of the retired site-local space is not a public one.

``fec0::/10`` was IPv6's private space until RFC 3879 retired it in 2004, and
a network that numbered itself from it then may route it inward still.
``ipaddress`` sets none of its flags for the block but ``is_site_local``:
``is_global`` is true of it on every interpreter from 3.10 to 3.14. So the
kernel egress proxy's question, which the Host's guards ask as well
(R8-REV-5, ``egress_proxy.address_is_public``), let ``http://[fec0::1]/``
through, and a name that answers with such an address, for every client
that asks it: the kernel's egress proxy, the web tools, the endpoint probe,
the HTTP MCP connector and ``share import``.

Nothing here reaches the network: names are answered by the test, and a
connect to anything but this machine is refused by the test itself.
"""

from __future__ import annotations

import errno
import ipaddress
import socket
import sys

import pytest

from openai4s import webtools
from openai4s.host import endpoints
from openai4s.security import egress_proxy
from openai4s.share import fetch

SITE_LOCAL = ["fec0::1", "fec0:0:0:1::5", "fed0::8", "feff:ffff:ffff::1"]


@pytest.fixture(autouse=True)
def _the_guarded_standard_library_path(monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    for name in ("http_proxy", "https_proxy", "all_proxy", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)
    monkeypatch.setattr("urllib.request.getproxies", lambda: {})
    monkeypatch.setitem(sys.modules, "requests", None)


@pytest.fixture(autouse=True)
def dialled(monkeypatch):
    """Every address a connection was asked for; none but this machine's is made."""
    asked: list[str] = []

    def dial(address, *_args, **_kwargs):
        asked.append(str(address[0]))
        raise OSError(errno.ENETUNREACH, "refused by the test: not this machine")

    monkeypatch.setattr(socket, "create_connection", dial)
    return asked


@pytest.fixture
def inner_name(monkeypatch):
    """``inner.example`` answers with a site-local address."""
    real = socket.getaddrinfo

    def getaddrinfo(host, port, *args, **kwargs):
        if host == "inner.example":
            host = "fec0::1"
        return real(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


def test_the_flags_the_check_was_made_of_say_nothing_of_this_space():
    """Why it passed: on every interpreter this is run with."""
    address = ipaddress.ip_address("fec0::1")
    assert address.is_global
    assert not (address.is_private or address.is_link_local or address.is_reserved)
    assert address.is_site_local


@pytest.mark.parametrize("address", SITE_LOCAL)
def test_a_site_local_address_is_not_a_public_one(address):
    assert not egress_proxy.address_is_public(address)
    assert not egress_proxy.address_is_public(address + "%eth0")


def test_what_stands_beside_that_space_is_read_as_it_was():
    assert egress_proxy.address_is_public("2606:4700:4700::1111")
    assert egress_proxy.address_is_public("1.1.1.1")
    for inner in ("fe80::1", "febf::1", "fc00::1", "fd00::5", "ff02::1", "::1"):
        assert not egress_proxy.address_is_public(inner)


@pytest.mark.parametrize("address", SITE_LOCAL)
def test_the_kernel_egress_proxy_refuses_one_too(address):
    """The question is the proxy's, so a cell's request for a name that
    resolves there is refused, as a Host fetch of it is."""
    allowed = egress_proxy.Decision(True, "allowed", "inner.example")

    refused = egress_proxy.resolve_decision(
        allowed, 443, resolver=lambda _host, _port: [address]
    )

    assert (refused.allowed, refused.code) == (False, "private_address")
    kept = egress_proxy.resolve_decision(
        allowed, 443, resolver=lambda _host, _port: ["2606:4700:4700::1111"]
    )
    assert kept.allowed


@pytest.mark.parametrize("address", SITE_LOCAL)
def test_a_fetch_of_one_is_refused_and_not_dialled(address, dialled):
    with pytest.raises(webtools.SSRFBlocked):
        webtools.web_fetch(f"http://[{address}]:8080/x", timeout=3)
    with pytest.raises(webtools.SSRFBlocked):
        webtools.web_probe(f"http://[{address}]/x", timeout=3)

    assert dialled == []


def test_a_name_that_answers_with_one_is_refused_too(inner_name, dialled, tmp_path):
    with pytest.raises(webtools.SSRFBlocked):
        webtools.web_fetch("http://inner.example/x", timeout=3)
    with pytest.raises(webtools.SSRFBlocked):
        webtools.web_download("https://inner.example/x", tmp_path / "x", timeout=3)

    assert dialled == []


def test_an_endpoint_at_one_is_not_ready_and_not_dialled(inner_name, dialled):
    assert endpoints.probe_ready("http://[fec0::1]:8080", "/health") is False
    assert endpoints.probe_ready("http://inner.example:8080", "/health") is False
    assert dialled == []


def test_share_import_refuses_one(inner_name, dialled):
    for link in ("https://[fec0::1]/bundle", "https://inner.example/bundle"):
        with pytest.raises(fetch.BundleFetchError, match="private address"):
            fetch.fetch_bundle(link, timeout=3)

    assert dialled == []


def test_the_opt_out_is_still_the_way_to_a_trusted_one(monkeypatch, dialled):
    """``OPENAI4S_ALLOW_PRIVATE_FETCH=1`` reaches an inner address, this kind
    included; the connection is then the test's to refuse."""
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "1")

    with pytest.raises(OSError):
        webtools.web_fetch("http://[fec0::1]:8080/x", timeout=3)

    assert dialled == ["fec0::1"]
