"""R7-LEAD-6: a host written as numbers is an address in dotted form, or is not asked.

A resolver reads more than ``a.b.c.d`` as an IPv4 address. ``16843009``,
``0x01010101``, ``1.1.257``, ``1.65793`` and ``01.01.01.01`` are all
``1.1.1.1`` to it (``inet_aton``: one to four parts, each decimal, octal or
hex), and ``2130706433`` and ``127.1`` are loopback. The client dials the
address. The network rules read the text: ``egress.domain_of`` gave the
number back as a name. So a rule denying ``1.1.1.1`` said nothing about
``http://16843009/``, an approval card for it named a host nobody dials, and
a kernel's proxy asked the allowlist about a name and connected to an
address.

Which numbers a resolver takes is the platform's own: macOS reads a number
past 2**32 modulo 2**32 and ``08`` as eight, and glibc refuses both. So no
number is read here as its address. A host whose every part is a number and
that is not an address written ``a.b.c.d`` is refused by the web tools'
address check, before the private-fetch switch is read, and is no host to
the kernel's proxy.

Offline: the fetched site is a stub on loopback, and the one question put to
the platform's resolver is a numeric one, which no name server is asked.
"""

from __future__ import annotations

import socket

import pytest

from openai4s import egress, webtools
from openai4s.security import egress_proxy
from tests import test_r1_net_grant_lifecycle as _lifecycle

# The daemon, the dispatcher and the stub site are that test's own fixtures.
daemon = _lifecycle.daemon
site = _lifecycle.site

#: The stub site's address, the way a resolver also reads it.
ONE_ADDRESS = [
    "16843009",
    "0x01010101",
    "0X1010101",
    "1.1.257",
    "1.65793",
    "01.01.01.01",
    "0x1.0x1.0x1.0x1",
    "00000001.1.1.1",
]


def _port(url: str) -> str:
    return url.rsplit(":", 1)[1].split("/")[0]


@pytest.mark.parametrize("number", ONE_ADDRESS)
def test_the_resolver_reads_these_numbers_as_that_address(number):
    """The premise, asked of this platform. Numeric only: no name server."""

    try:
        answers = socket.getaddrinfo(
            number, 80, socket.AF_INET, socket.SOCK_STREAM, 0, socket.AI_NUMERICHOST
        )
    except socket.gaierror:
        pytest.skip("this platform's resolver takes no such number for an address")
    assert {answer[4][0] for answer in answers} == {_lifecycle._PUBLIC}


@pytest.mark.parametrize("number", ONE_ADDRESS)
def test_a_denied_address_is_not_fetched_under_a_number(daemon, site, number):
    config, store, _handler = daemon
    url, hits = site
    for pattern, decision in (("*", "allow"), (_lifecycle._PUBLIC, "deny")):
        store.set_permission_rule(
            scope="global",
            scope_id="",
            tool="request_network_access",
            pattern=pattern,
            decision=decision,
        )
    disp = _lifecycle._dispatcher(config, "root-numbers")
    port = _port(url)

    plain = disp("web_fetch", [{"url": f"http://{_lifecycle._PUBLIC}:{port}/data"}])
    assert "deny" in plain.get("error", ""), plain

    answer = disp("web_fetch", [{"url": f"http://{number}:{port}/data"}])

    assert hits == [], (number, answer)
    assert "a.b.c.d" in answer.get("error", ""), (number, answer)


@pytest.mark.parametrize(
    "host",
    ONE_ADDRESS
    + [
        "127.1",
        "2130706433",
        "0x7f.1",
        "0X7F.1",
        "017700000001",
        "1.1.1",
        "192.168.1",
        "0",
        "00",
        "0x0",
        "10",
        # What one platform's resolver takes and another refuses.
        "0x",
        "0x.1",
        "08.1.1.1",
        "999999999999",
        "4294967296",
        "0x100000000",
        # Numbers no resolver here takes: still no name anyone registered.
        "256.1.1.1",
        "1.1.1.256",
        "1.1.1.1.1",
        "16843009.",
    ],
)
def test_numbers_that_are_no_dotted_address(host):
    assert egress.numbers_for_an_address(host) is True


@pytest.mark.parametrize(
    "host",
    [
        "1.1.1.1",
        "1.1.1.1.",
        "0.0.0.0",
        "255.255.255.255",
        "93.184.216.34",
        # A name with digits in it is a name.
        "3com.example",
        "example.123",
        "example.0x7f",
        "1e3",
        "a.1",
        "1.a",
        "0xg",
        "0x1g.1",
        "1-1.1",
        "xn--80ak6aa92e.example",
        "1..1",
        ".1",
        "",
        "::1",
        "2001:db8::1",
        "::ffff:1.1.1.1",
        "fe80::1%1",
    ],
)
def test_an_address_in_dotted_form_and_a_name_are_read_as_before(host):
    assert egress.numbers_for_an_address(host) is False


@pytest.mark.parametrize(
    "url",
    [
        "http://16843009/x",
        "http://0x7f.1:8760/x",
        "http://127.1/x",
        "https://2130706433/",
        "http://01.01.01.01/x",
        "http://08.1.1.1/x",
        "http://0x/x",
        "http://4294967296/x",
        # Full-width digits are those digits to the client that dials.
        "http://" + "".join(chr(0xFF10 + int(d)) for d in "127") + ".1/x",
        # An escape in the host is decoded first.
        "http://1684%33009/x",
        "http://127%2E1/x",
    ],
)
@pytest.mark.parametrize("private_fetch", ["0", "1"])
def test_the_address_check_refuses_a_number_whatever_the_switch(
    monkeypatch, url, private_fetch
):
    """Before the switch that lets a private address through is read."""

    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", private_fetch)
    resolved: list[str] = []
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, *_a, **_k: resolved.append(host) or [],
    )

    with pytest.raises(webtools.SSRFBlocked) as refusal:
        webtools.guard_url(url)

    assert "a.b.c.d" in str(refusal.value)
    assert resolved == []


@pytest.mark.parametrize(
    "url",
    [
        "http://1.1.1.1/x",
        "http://1.1.1.1:8080/x",
        "http://3com.example/x",
        "http://example.123/x",
    ],
)
def test_the_address_check_reads_a_dotted_address_and_a_name_as_before(
    monkeypatch, url
):
    monkeypatch.setenv("OPENAI4S_ALLOW_PRIVATE_FETCH", "0")
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda _host, port, *_a, **_k: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (_lifecycle._PUBLIC, port))
        ],
    )

    # Not refused: the guard hands back the address it checked (R9-REV-1).
    assert webtools.guard_url(url)[1] == (_lifecycle._PUBLIC,)


def test_the_refusal_names_the_number_and_how_to_write_the_address():
    with pytest.raises(webtools.SSRFBlocked) as refusal:
        webtools.guard_url("http://s3cret@16843009/x")

    # What stands before an "@" is the other refusal's, and is not repeated.
    assert "s3cret" not in str(refusal.value)

    with pytest.raises(webtools.SSRFBlocked) as refusal:
        webtools.guard_url("http://16843009/x")

    assert "'16843009'" in str(refusal.value)
    assert "a.b.c.d" in str(refusal.value)


# --------------------------------------------------------------------------- #
#  The kernel's proxy
# --------------------------------------------------------------------------- #


@pytest.fixture
def ask_mode(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    egress.reset_grants()
    egress.attach_settings_store(None)
    yield
    egress.reset_grants()
    egress.attach_settings_store(None)


@pytest.mark.parametrize("number", ONE_ADDRESS + ["2130706433", "127.1", "0x7f.1"])
def test_a_number_is_no_host_to_the_kernels_proxy(ask_mode, number):
    """Approved under the number, it was dialled as the address it adds up to."""

    egress.grant_domain(number)

    decision = egress_proxy.policy_decision(number, 443)

    assert (decision.allowed, decision.code) == (False, "bad_host")
    assert egress_proxy.valid_host(number) is False
    with pytest.raises(egress_proxy.ProxyRequestError):
        egress_proxy.parse_authority(f"{number}:443")


def test_the_proxy_reads_a_dotted_address_and_a_name_as_before(ask_mode):
    egress.grant_domain(_lifecycle._PUBLIC)
    egress.grant_domain("3com.example")

    assert egress_proxy.policy_decision(_lifecycle._PUBLIC, 443).allowed
    assert egress_proxy.policy_decision("3com.example", 443).allowed
    assert egress_proxy.policy_decision("example.123", 443).code == "not_allowlisted"
    assert egress_proxy.parse_authority("1.1.1.1:443") == ("1.1.1.1", 443)
