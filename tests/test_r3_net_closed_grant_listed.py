"""R3-NET-8: a listed grant a deny rule closes says so.

``GET /network/settings`` lists what is in effect, and a row whose
``effect`` is ``grant`` reads "this host is reachable" on Settings ->
Network. Since R3-NET-1 a saved deny rule wins over a host the session was
granted, and it always won over an allow rule naming the host, so the list
could say a host is reachable when every request to it is refused:

* a host approved once and then denied stayed listed as a grant, with
  nothing on its row to say the deny had closed it;
* an allow rule naming ``data.example.org`` beside a deny for
  ``*.example.org`` was listed as a grant of a host no one could reach.

Now such a row carries ``closed_by_deny: true``. The key is absent from a
row whose host is reachable, from a rule that only answers the card
(``auto_approve``), and from a Cell's own approval, which a deny written
mid-Cell does not take back.

Offline: nothing here dials out.
"""

from __future__ import annotations

from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once, _deny
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"
HOST = _scope.HOST


def _row(handler, host: str = HOST) -> dict:
    (row,) = [g for g in _rows(handler) if g["host"] == host]
    return row


def test_a_grant_a_deny_closes_is_listed_as_closed(daemon):
    config, store, handler = daemon
    a, _b, frame_a, _frame_b = _sessions(config, store)
    _approve_once(a)
    assert "closed_by_deny" not in _row(handler)
    assert _reach(frame_a, HOST) == (True, True)

    rule = _deny(store, HOST)
    assert _reach(frame_a, HOST) == (False, False)
    row = _row(handler)
    assert row["effect"] == "grant" and row["closed_by_deny"] is True
    # The row keeps its revoke: taking the deny away opens the host again.
    assert row["revoke"]["path"] == f"/frames/{frame_a}/network-grants/{HOST}"

    store.delete_permission_rule(rule)
    assert "closed_by_deny" not in _row(handler)
    assert _reach(frame_a, HOST) == (True, True)


def test_a_deny_in_another_session_closes_nothing_here(daemon):
    config, store, handler = daemon
    a, _b, frame_a, frame_b = _sessions(config, store)
    _approve_once(a)
    _deny(store, HOST, scope="conversation", scope_id=frame_b)
    assert "closed_by_deny" not in _row(handler)
    assert _reach(frame_a, HOST) == (True, True)


def test_an_operator_grant_reads_the_global_rules_alone(daemon):
    from openai4s import egress

    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    egress.grant_domain("operator.example")
    _deny(store, "operator.example", scope="conversation", scope_id=frame_a)
    assert "closed_by_deny" not in _row(handler, "operator.example")
    _deny(store, "operator.example")
    assert _row(handler, "operator.example")["closed_by_deny"] is True


def test_a_named_allow_rule_a_glob_deny_covers_is_listed_as_closed(daemon):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    named = "data.example.org"
    store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern=named, decision="allow"
    )
    assert "closed_by_deny" not in _row(handler, named)
    assert _reach(frame_a, named) == (True, True)

    _deny(store, "*.example.org")
    assert _reach(frame_a, named) == (False, False)
    assert _row(handler, named)["closed_by_deny"] is True


def test_a_project_rule_reads_its_project_and_the_global_rules(daemon):
    _config, store, handler = daemon
    store.set_permission_rule(
        scope="project", scope_id="default", tool=TOOL, pattern=HOST, decision="allow"
    )
    _deny(store, HOST, scope="project", scope_id="another-project")
    assert "closed_by_deny" not in _row(handler)
    # A deny in the rule's own project closes it ...
    own = _deny(store, "granted.exampl?", scope="project", scope_id="default")
    assert _row(handler)["closed_by_deny"] is True
    store.delete_permission_rule(own)
    assert "closed_by_deny" not in _row(handler)
    # ... and so does a global one.
    _deny(store, "granted.*")
    assert _row(handler)["closed_by_deny"] is True


def test_a_rule_that_only_answers_the_card_is_never_marked(daemon):
    _config, store, handler = daemon
    store.set_permission_rule(
        scope="global", scope_id="", tool=TOOL, pattern="*.example", decision="allow"
    )
    _deny(store, HOST)
    (row,) = [g for g in _rows(handler) if g.get("effect") == "auto_approve"]
    assert "closed_by_deny" not in row
