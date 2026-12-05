"""R2-16, R2-17: Settings -> Network lists what is in effect, and only that.

R2-16. Since R2-13 a saved allow rule for ``request_network_access`` whose
pattern is a glob (``*``, ``*.example``) opens no host by itself: it answers a
request without a card. ``GET /network/settings`` still listed it among the
grants as a host, so the page read "``*`` is allowed" for a daemon where no
host was. Each row now says its ``effect``: ``grant`` for a host that is
reachable, ``auto_approve`` for such a rule.

R2-17. A grant bound to a session outlived the session: after the session was
deleted nothing could use it, and the page went on listing it as "approved
for one session" until the daemon stopped.

Offline: nothing here dials out.
"""

from __future__ import annotations

import os

import pytest

from openai4s import egress
from tests import test_r1_net_approval_scope as _scope

daemon = _scope.daemon
_call = _scope._call
_rows = _scope._rows
_sessions = _scope._sessions
_covered = _scope._covered

HOST = _scope.HOST


def _rule(store, pattern, *, scope="global", scope_id=""):
    store.set_permission_rule(
        scope=scope,
        scope_id=scope_id,
        tool="request_network_access",
        pattern=pattern,
        decision="allow",
    )


def _approve_once(disp):
    os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "allow"
    try:
        result = disp("request_network_access", [{"domain": HOST}])
    finally:
        os.environ["OPENAI4S_UNATTENDED_APPROVAL"] = "deny"
    assert result.get("ok") is True, result


@pytest.mark.parametrize("pattern", ["*", "*.example", "granted.*", "host[12].example"])
def test_a_glob_rule_is_listed_as_what_it_does(daemon, pattern):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _rule(store, pattern)
    rows = _rows(handler)
    assert [(g["host"], g["effect"]) for g in rows] == [(pattern, "auto_approve")]
    # It can still be removed from here, through its own rule.
    assert rows[0]["revoke"]["path"] == f"/permissions/{rows[0]['rule_id']}"
    # And the listing is true: no host is reachable because of it.
    assert not _covered(frame_a)


def test_every_row_that_opens_a_host_says_grant(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _rule(store, "always.example")
    _rule(store, "*")
    _approve_once(a)  # the `*` rule answers it; the grant is session A's
    egress.grant_domain("operator.example")  # no session: an operator's grant
    listed = {(g["host"], g["scope"]): g["effect"] for g in _rows(handler)}
    assert listed == {
        ("always.example", "saved_rule"): "grant",
        ("*", "saved_rule"): "auto_approve",
        (HOST, "session"): "grant",
        ("operator.example", "process"): "grant",
    }
    assert _covered(frame_a)


@pytest.mark.parametrize(
    "pattern,named",
    [
        ("example.org", True),
        ("192.0.2.7", True),
        ("xn--bcher-kva.example", True),
        ("*", False),
        ("*.example.org", False),
        ("api?.example.org", False),
        ("[ab].example.org", False),
        ("", False),
    ],
)
def test_rule_names_host(pattern, named):
    assert egress.rule_names_host(pattern) is named


def test_a_deleted_session_takes_its_grants_with_it(daemon):
    config, store, handler = daemon
    a, b, frame_a, frame_b = _sessions(config, store)
    _approve_once(a)
    _approve_once(b)
    assert sorted(g["root_frame_id"] for g in _rows(handler)) == sorted(
        [frame_a, frame_b]
    )

    code, body = _call(handler, "DELETE", f"/frames/{frame_a}")
    assert code == 200, body

    # Session A's row is gone; session B's grant is untouched.
    assert [g["root_frame_id"] for g in _rows(handler)] == [frame_b]
    assert _covered(frame_b)
    assert egress.granted_domains(frame_id=frame_a) == egress.granted_domains()


def test_a_deleted_project_takes_its_sessions_grants_with_it(daemon):
    config, store, handler = daemon
    from openai4s.host_dispatch import build_dispatcher

    project = store.create_project(name="grants")["project_id"]
    inside = store.new_frame(kind="turn", project_id=project)
    outside = store.new_frame(kind="turn")
    _approve_once(build_dispatcher(config, frame_id=inside))
    _approve_once(build_dispatcher(config, frame_id=outside))

    code, body = _call(handler, "DELETE", f"/projects/{project}")
    assert code == 200, body

    assert [g["root_frame_id"] for g in _rows(handler)] == [outside]
