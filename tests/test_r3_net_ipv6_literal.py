"""R3-NET-5: an IPv6 address is one host, not its first group.

``egress._norm`` cut every host at its first ``:`` to drop a port, and
``urlsplit(...).hostname`` hands it an IPv6 address without its brackets, so
``https://[2001:4860:4860::8888]/`` was the host ``2001``:

* the approval card for that address showed ``2001``, and approving it
  granted ``2001`` -- which every address in ``2001::/16`` is read as, so
  the Host tools then reached all of them, while the kernel egress proxy
  (which keeps the address whole) refused even the one approved;
* a deny rule naming the address denied nothing to the Host tools.

Now an IPv6 literal, bracketed or bare, is kept whole, so both sides read the
host the card named.

Offline: nothing here dials out (the decisions are read, no socket opens).
"""

from __future__ import annotations

import pytest

from openai4s import egress
from openai4s.tools.network_access import RequestNetworkAccessTool
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once, _deny

daemon = _scope.daemon
_sessions = _scope._sessions

ADDR = "2001:4860:4860::8888"
SAME_GROUP = "2001:4860:4860::8844"
OTHER = "2606:4700:4700::1111"


def _reach(frame: str, addr: str) -> tuple[bool, bool]:
    """(Host tools, kernel egress proxy) for a request to ``addr``."""

    from openai4s.security import egress_proxy
    from openai4s.server.skill_network_admission import frame_scope

    with frame_scope(frame):
        host_side = egress.ask_host(f"https://[{addr}]/") is None
    proxy_side = egress_proxy.policy_decision(f"[{addr}]", 443, frame_id=frame)
    return host_side, proxy_side.allowed


@pytest.mark.parametrize(
    "spelling",
    [
        f"https://[{ADDR}]/",
        f"http://[{ADDR}]:8080/x",
        f"[{ADDR}]:443",
        f"[{ADDR}]",
        ADDR,
        ADDR.upper(),
    ],
)
def test_an_ipv6_address_is_read_whole(spelling):
    assert egress.domain_of(spelling) == ADDR


MAPPED = "::ffff:5db8:d822"  # an IPv4 address (93.184.216.34) as IPv6
LEADING = "::2:5db8:d822"


@pytest.mark.parametrize(
    "address, read",
    # R8-REV-1: a mapped address is the IPv4 address it is dialled as.
    [(MAPPED, "93.184.216.34"), (LEADING, LEADING)],
)
def test_an_address_beginning_with_two_colons_is_still_a_host(
    monkeypatch, address, read
):
    # It was cut to "", which every check reads as "no host here": the Host
    # tools asked nothing in `ask` mode and refused nothing in `allowlist`.
    url = f"https://[{address}]/"
    assert egress.domain_of(url) == read
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    assert egress.ask_host(url) == read
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    assert not egress.domain_allowed(url)
    with pytest.raises(egress.EgressBlocked):
        egress.check_url(url)


def test_the_card_names_the_whole_address():
    tool = RequestNetworkAccessTool()
    assert tool.permission_target({"domain": ADDR}) == ADDR
    assert tool.permission_target({"domain": f"[{ADDR}]"}) == ADDR


def test_an_approved_address_opens_that_address_alone(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    assert _reach(frame_a, ADDR) == (False, False)
    _approve_once(a, ADDR)
    assert ADDR in egress.granted_domains(frame_id=frame_a)
    assert _reach(frame_a, ADDR) == (True, True)
    assert _reach(frame_a, SAME_GROUP) == (False, False)
    assert _reach(frame_a, OTHER) == (False, False)


def test_a_deny_naming_the_address_wins_on_both_sides(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, ADDR)
    _deny(store, ADDR)
    assert _reach(frame_a, ADDR) == (False, False)
