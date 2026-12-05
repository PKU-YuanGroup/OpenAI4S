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

Item 14: neither is saved for ``request_network_access`` any more
(``400 network_rule_refused``). The rows of that tool here are put in as a
release before that saved them, and are left out as before.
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
@pytest.mark.parametrize("blank", ["   ", "\t", "\u3000", "\xa0 "])
def test_a_rule_of_only_spaces_is_not_a_row(daemon, tool, blank):
    _config, store, handler = daemon
    if tool == TOOL:
        _legacy(store, blank)
    else:
        _allow(store, blank, tool=tool)

    assert [g for g in _rows(handler) if not str(g["host"]).strip()] == []


@pytest.mark.parametrize("pattern", ["10.0.0.0/8", "example.org/data", "/etc/hosts"])
def test_a_path_with_no_scheme_is_not_listed_as_a_reachable_host(daemon, pattern):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _legacy(store, pattern)

    # It opens nothing: not an address in the range, not the host before the "/".
    assert _reach(frame_a, "10.1.2.3") == (False, False)
    assert _reach(frame_a, "example.org") == (False, False)
    # So the list of what is in effect does not name it.
    assert pattern not in [g["host"] for g in _rows(handler)]


def _legacy(store, pattern: str, rule_id: str = "perm_legacy") -> None:
    """A row as a release before R3-NET-6 wrote it: the pattern as typed."""

    with store._lock:
        store._conn.execute(
            "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
            "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
            (rule_id, "global", "", TOOL, pattern, "allow", 1, 1),
        )
        store._conn.commit()


@pytest.mark.parametrize(
    "typed, names",
    [
        ("Example.ORG", "example.org"),
        ("https://files.example.net/path/to/data.csv", "files.example.net"),
        ("example.org:443", "example.org"),
        (".example.org", "example.org"),
    ],
)
def test_a_spelling_saved_before_rules_were_stored_by_host_is_not_listed(
    daemon, typed, names
):
    config, store, handler = daemon
    _a, _b, frame_a, _frame_b = _sessions(config, store)
    _legacy(store, typed)

    # Compared as written, it equals no host a request names ...
    assert _reach(frame_a, names) == (False, False)
    # ... so it is not a row, under either spelling.
    hosts = [g["host"] for g in _rows(handler)]
    assert typed not in hosts and names not in hosts

    # Written again it is stored under the host, opens it, and is listed.
    _allow(store, typed)
    assert _reach(frame_a, names) == (True, True)
    assert (names, "grant") in {(g["host"], g["effect"]) for g in _rows(handler)}


@pytest.mark.parametrize(
    "glob", ["*.example.org", "data-??.example.org", "[a-z]*.example.org"]
)
def test_a_glob_is_still_listed_as_a_rule_that_answers_the_card(daemon, glob):
    # A glob names no host and was never a "grant" row; it stays the
    # auto_approve row R2-16 made it. One that can match no host
    # ("*.example.org/data", "*/8") is not a row since R5-REV-7; before
    # that this test listed those two "whatever it can or cannot match".
    _config, store, handler = daemon
    _allow(store, glob)
    assert (glob, "auto_approve") in {(g["host"], g["effect"]) for g in _rows(handler)}


def test_a_rule_for_every_tool_is_listed_only_when_it_can_answer_a_host(daemon):
    # Written for every tool, it answers this tool's card too (R3-NET-2) --
    # when its text is a host. A file path or a capitalised name is not one.
    _config, store, handler = daemon
    _allow(store, "data/out.csv", tool="*")
    _allow(store, "Report.PDF", tool="*")
    _allow(store, "example.org", tool="*")

    rows = {(g["host"], g["effect"], g["tool"]) for g in _rows(handler)}
    assert ("example.org", "auto_approve", "*") in rows
    assert not {row for row in rows if row[0] in ("data/out.csv", "Report.PDF")}


def test_an_empty_pattern_is_the_wildcard_the_matcher_reads_it_as(daemon):
    from openai4s import egress
    from openai4s.storage.permissions import perm_match

    _config, store, handler = daemon
    _legacy(store, "")

    assert perm_match("any.example", "") is True
    assert egress.rule_matches_nothing("") is False
    rows = _rows(handler)
    assert ("*", "auto_approve") in {(g["host"], g["effect"]) for g in rows}
    assert [g for g in rows if not str(g["host"]).strip()] == []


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
