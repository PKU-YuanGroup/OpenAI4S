"""R4-GATE-4: a session's grant row reads the deny rules of the session's own project.

R3-NET-8's ``closed_by_deny`` reads, for a row bound to a session, that
session's conversation, project and global rules, as the matcher does. Its
tests put every session in the ``default`` project, so reading the
``default`` project's rules for every session passed them all (checked by
mutation): a session in another project could have its row marked closed by
a deny in ``default`` while it still reaches the host, and left unmarked by
a deny in its own project that closes it.

Checked against the session's Host tools and its kernel egress proxy.
Offline: nothing here dials out.
"""

from __future__ import annotations

from openai4s.host_dispatch import build_dispatcher
from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_deny_vetoes_grant import _approve_once, _deny
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows

HOST = _scope.HOST
PROJECT = "p-genomics"


def _row(handler) -> dict:
    (row,) = [g for g in _rows(handler) if g["host"] == HOST]
    return row


def test_a_session_grant_row_reads_its_own_projects_deny(daemon):
    config, store, handler = daemon
    frame = store.new_frame(kind="turn", project_id=PROJECT)
    _approve_once(build_dispatcher(config, frame_id=frame))
    assert _reach(frame, HOST) == (True, True)

    # A deny in another project (the default one) closes nothing here.
    other = _deny(store, HOST, scope="project", scope_id="default")
    assert _reach(frame, HOST) == (True, True)
    assert "closed_by_deny" not in _row(handler)
    store.delete_permission_rule(other)

    # A deny in the session's own project closes the host, and says so.
    _deny(store, HOST, scope="project", scope_id=PROJECT)
    assert _reach(frame, HOST) == (False, False)
    assert _row(handler)["closed_by_deny"] is True


def test_a_session_rule_row_reads_its_own_projects_deny(daemon):
    _config, store, handler = daemon
    frame = store.new_frame(kind="turn", project_id=PROJECT)
    store.set_permission_rule(
        scope="conversation",
        scope_id=frame,
        tool="request_network_access",
        pattern=HOST,
        decision="allow",
    )
    assert _reach(frame, HOST) == (True, True)

    other = _deny(store, HOST, scope="project", scope_id="default")
    assert _reach(frame, HOST) == (True, True)
    assert "closed_by_deny" not in _row(handler)
    store.delete_permission_rule(other)

    _deny(store, HOST, scope="project", scope_id=PROJECT)
    assert _reach(frame, HOST) == (False, False)
    assert _row(handler)["closed_by_deny"] is True
