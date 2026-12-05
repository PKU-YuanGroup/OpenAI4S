"""R4-LEAD-1: a host typed with an ideographic full stop is the host it names.

A Chinese or Japanese input method types "。" (U+3002) where a Latin keyboard
types ".". The IDNA codec reads it, and the fullwidth "．" (U+FF0E) and
halfwidth "｡" (U+FF61), as label separators -- so a name ending in one came
back from ``egress._norm`` with a trailing dot ("blocked.example."), a name
that equals no host. A deny rule typed that way was saved, listed, and denied
nothing; the host it named stayed open on both sides of the session.

Both sides are the ones a session really uses: the Host tools
(``egress.ask_host`` under the session's frame) and the kernel egress proxy
(``egress_proxy.policy_decision``). Offline: nothing here dials out.
"""

from __future__ import annotations

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once, _deny
from tests.test_r3_net_top_label_grant import _host_side, _proxy_side, _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

HOST = "blocked.example"
#: What an input method types for a full stop: ideographic, fullwidth, halfwidth.
STOPS = ["。", "．", "｡"]


@pytest.mark.parametrize("stop", STOPS)
def test_a_trailing_ideographic_stop_is_not_part_of_the_name(stop):
    assert egress._norm(HOST + stop) == HOST
    assert egress.domain_of("https://" + HOST + stop + "/data.csv") == HOST
    # Between two labels it was already read as the separator it is.
    assert egress._norm("blocked" + stop + "example") == HOST


def test_an_ascii_name_keeps_its_one_trailing_dot_rule():
    # The control: the fully qualified ASCII form was always the same host.
    assert egress._norm(HOST + ".") == HOST
    assert egress._norm("xn--bcher-kva.example.") == "xn--bcher-kva.example"
    assert egress._norm("bücher.example") == "xn--bcher-kva.example"


@pytest.mark.parametrize("stop", STOPS)
def test_a_deny_typed_with_an_ideographic_stop_closes_the_host(daemon, stop):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    assert _reach(frame_a, HOST) == (True, True)

    _deny(store, HOST + stop)

    assert _reach(frame_a, HOST) == (False, False)
    # And the page says so on the grant's row, by the name the rule closes.
    (row,) = [g for g in _rows(handler) if g["host"] == HOST]
    assert row["closed_by_deny"] is True


@pytest.mark.parametrize("stop", STOPS)
def test_an_allow_typed_with_an_ideographic_stop_opens_the_host_it_names(daemon, stop):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    assert _reach(frame_a, HOST) == (False, False)

    store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="request_network_access",
        pattern=HOST + stop,
        decision="allow",
    )

    assert _reach(frame_a, HOST) == (True, True)
    # Listed under the name it opens, not under a name with a dot at its end.
    hosts = [g["host"] for g in _rows(handler)]
    assert HOST in hosts and HOST + "." not in hosts


@pytest.mark.parametrize("stop", STOPS)
def test_a_host_is_the_same_host_however_its_last_dot_was_typed(daemon, stop):
    # A control, not the regression: asking about a host already read this
    # spelling as the host (that path normalises twice). It holds the rule fix
    # to the same answer.
    config, store, _handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a, HOST)
    typed = HOST + stop
    # What a client dials for "blocked.example。" is the IDNA form of it; the
    # proxy is only ever asked about that one (a raw "。" is not a host name).
    dialled = typed.encode("idna").decode("ascii")
    assert dialled == HOST + "."
    assert (_host_side(frame_a, typed), _proxy_side(frame_a, dialled)) == (True, True)

    _deny(store, HOST)

    # The deny for that name closes this spelling of it too.
    assert (_host_side(frame_a, typed), _proxy_side(frame_a, dialled)) == (
        False,
        False,
    )
