"""R3-NET-4: a grant reaches the names below it the way a rule does.

R2-13 reads a saved allow rule naming a host for the host and "like a grant,
each parent name below the top label" (``egress._approved_by_rule``): a rule
naming ``example`` opens ``example`` and nothing under it, and an IP address
is matched whole. A grant -- what an approval given "once", unattended or by
the Guardian leaves -- was matched by plain suffix, so:

* an approval of a top label alone (``request_network_access("com")``; the
  card shows just that word) opened every name under it to the session's
  Host tools and its kernel -- answered "once" it reached further than the
  same card answered "always", whose rule opens the word alone;
* a grant of ``8.8.8`` let the Host tools reach the address ``1.8.8.8``,
  which the kernel egress proxy refuses ("an address matches only an exact
  grant"), so the two sides of one session disagreed.

Now a grant answers a host only from a name below the top label, and an
address only from an exact grant, as a rule does.

Offline: nothing here dials out.
"""

from __future__ import annotations

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once

daemon = _scope.daemon
_sessions = _scope._sessions

HOST = _scope.HOST
TOP = HOST.rsplit(".", 1)[1]


def _host_side(frame: str, host: str) -> bool:
    from openai4s.server.skill_network_admission import frame_scope

    with frame_scope(frame):
        return egress.ask_host(f"https://{host}/") is None


def _proxy_side(frame: str, host: str) -> bool:
    from openai4s.security import egress_proxy

    return egress_proxy.policy_decision(host, 443, frame_id=frame).allowed


def _reach(frame: str, host: str) -> tuple[bool, bool]:
    return _host_side(frame, host), _proxy_side(frame, host)


def test_a_top_label_approved_once_opens_that_name_alone(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, TOP)
    assert TOP in egress.granted_domains(frame_id=frame_a)
    # Every name under the top label stays closed to both sides ...
    assert _reach(frame_a, HOST) == (False, False)
    assert _reach(frame_a, "attacker." + TOP) == (False, False)


def test_a_top_label_reaches_no_further_once_than_always(daemon):
    config, store, _handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    # What the same card answered "always" saves: a rule naming the word.
    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern=TOP,
        decision="allow",
    )
    assert _reach(frame_a, "attacker." + TOP) == (False, False)


def test_a_grant_below_the_top_label_still_opens_its_children(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    assert _reach(frame_a, HOST) == (True, True)
    assert _reach(frame_a, "data." + HOST) == (True, True)
    assert _reach(frame_a, "a.b." + HOST) == (True, True)


def test_an_address_needs_an_exact_grant_on_both_sides(daemon):
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, "8.8.8")
    assert _reach(frame_a, "1.8.8.8") == (False, False)
    _approve_once(a, "1.8.8.8")
    assert _reach(frame_a, "1.8.8.8") == (True, True)
