"""R4-LEAD-2: a saved rule that can match no request is not listed as in effect.

Settings -> Network lists "what is in effect now". Two kinds of saved allow
rule for ``request_network_access`` are kept as written and equal no host a
request ever names: a pattern of only spaces (R3-NET-7) and a path with no
scheme such as ``10.0.0.0/8`` (R3-NET-6). Both were listed as a grant: the
first as a row with no name beside a Revoke button, the second as a reachable
"host" ``10.0.0.0/8`` -- to someone who wrote it to open a subnet, the page
said it had, while every address in the range was still refused.

Seen in a real browser against a test daemon with 130 rules before it was
reproduced here. Offline: nothing here dials out.
"""

from __future__ import annotations

import pytest

from tests import test_r1_net_approval_scope as _scope
from tests.test_r3_net_top_label_grant import _reach

daemon = _scope.daemon
_rows = _scope._rows
_sessions = _scope._sessions

TOOL = "request_network_access"


def _allow(store, pattern: str, tool: str = TOOL, scope: str = "global") -> None:
    store.set_permission_rule(
        scope=scope,
        scope_id="" if scope == "global" else "default",
        tool=tool,
        pattern=pattern,
        decision="allow",
    )


@pytest.mark.parametrize("tool", [TOOL, "*"])
@pytest.mark.parametrize("blank", ["   ", "\t", "　", "  "])
def test_a_rule_of_only_spaces_is_not_a_row(daemon, tool, blank):
    _config, store, handler = daemon
    _allow(store, blank, tool=tool)

    assert [g for g in _rows(handler) if not str(g["host"]).strip()] == []


@pytest.mark.parametrize("pattern", ["10.0.0.0/8", "example.org/data", "/etc/hosts"])
def test_a_path_with_no_scheme_is_not_listed_as_a_reachable_host(daemon, pattern):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _allow(store, pattern)

    # It opens nothing: not an address in the range, not the host before the "/".
    assert _reach(frame_a, "10.1.2.3") == (False, False)
    assert _reach(frame_a, "example.org") == (False, False)
    # So the list of what is in effect does not name it.
    assert pattern not in [g["host"] for g in _rows(handler)]


def test_rules_that_do_something_are_still_listed(daemon):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _allow(store, "granted.example")
    _allow(store, "*.example.org")
    _allow(store, "*", tool="*")
    _allow(store, "https://files.example.net/path/to/data.csv", scope="project")

    assert _reach(frame_a, "granted.example") == (True, True)
    rows = {(g["host"], g["effect"], g["tool"]) for g in _rows(handler)}
    assert ("granted.example", "grant", TOOL) in rows
    assert ("*.example.org", "auto_approve", TOOL) in rows
    assert ("*", "auto_approve", "*") in rows
    # A URL names its host (R3-NET-6) and is listed under it.
    assert ("files.example.net", "grant", TOOL) in rows
