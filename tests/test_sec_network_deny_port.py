"""A deny typed as a URL with a wildcard port, or as a glob with the root's
dot, denies the hosts it names, whichever tool name it is saved under.

``https://blocked.example:*`` typed as a deny: for ``request_network_access``
it was refused at save as matching nothing (a URL's host is read with
``urlsplit``, whose ``port`` raises on ``*``), and saved for ``request_*`` or
``*`` -- where the text is kept as typed, since for another tool it may be a
command or a path -- it was read the same way at match time and denied
nothing, with a global allow answering instead. ``*.example.*.`` (a glob
with the dot of a fully qualified name at its end) the same: every reading
asked for a dot at the end, which no host a request names has.

Now a star after a URL's host is read as any port, as it is after a name
(``blocked.example:*``), so the URL names its host for an allow and a deny
alike; and a deny or an ask is also read without the dots at its end, so it
is never narrower than the name it was typed for. A rule changed on the page
still changes its one row, or is refused with nothing written.
"""

from __future__ import annotations

import itertools
import sqlite3
import threading

import pytest

from openai4s.storage.permissions import (
    NetworkRuleRefused,
    PermissionRuleRepository,
    RuleChangeRefused,
)

SCHEMA = """CREATE TABLE permission_rules (rule_id TEXT PRIMARY KEY, scope TEXT NOT NULL,
 scope_id TEXT NOT NULL DEFAULT '', tool TEXT NOT NULL, pattern TEXT NOT NULL DEFAULT '*',
 decision TEXT NOT NULL, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE UNIQUE INDEX ux_perm ON permission_rules(scope, scope_id, tool, pattern);"""

NETWORK = "request_network_access"
TOOL_NAMES = (NETWORK, "request_*", "*", "")


def _repo():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    tick = itertools.count(1)
    return PermissionRuleRepository(
        conn,
        threading.RLock(),
        clock_ms=lambda: next(tick),
        get_setting=lambda key, default=None: default,
        set_setting=lambda key, value: None,
    )


def _denied(tool: str, text: str, hosts) -> set[str] | None:
    """The hosts a deny of ``text`` saved for ``tool`` denies, under a global
    allow for every tool; None where the save is refused."""

    repo = _repo()
    repo.set_rule(scope="global", tool="*", pattern="*", decision="allow")
    try:
        repo.set_rule(scope="global", tool=tool, pattern=text, decision="deny")
    except NetworkRuleRefused:
        return None
    return {
        host
        for host in hosts
        if repo.resolve(tool=NETWORK, pattern_input=host) == "deny"
    }


@pytest.mark.parametrize("tool", TOOL_NAMES)
@pytest.mark.parametrize(
    ("text", "host"),
    [
        ("https://blocked.example:*", "blocked.example"),
        ("HTTPS://Blocked.Example:*/data", "blocked.example"),
        ("http://blocked.example:*/", "blocked.example"),
        ("https://[2001:db8::1]:*", "2001:db8::1"),
        ("blocked.example:*", "blocked.example"),
        ("*.example.*.", "a.example.org"),
        ("*.blocked.example.", "a.blocked.example"),
        # Each reading loses its dots: here only the one with the text
        # around the class in lower case matches.
        ("[!A-Z]*.Example.*.", "x.example.org"),
    ],
)
def test_the_deny_denies_the_host_it_names(tool, text, host):
    assert _denied(tool, text, [host]) == {host}


def test_the_deny_denies_no_other_host():
    others = ["example.org", "blockedXexample", "other.test", "a.example"]
    for tool in TOOL_NAMES:
        assert _denied(tool, "https://blocked.example:*", others) == set()


def test_an_allow_with_a_wildcard_port_opens_its_host_alone():
    repo = _repo()
    repo.set_rule(
        scope="global", tool=NETWORK, pattern="https://open.example:*", decision="allow"
    )
    assert repo.resolve(tool=NETWORK, pattern_input="open.example") == "allow"
    assert repo.resolve(tool=NETWORK, pattern_input="other.example") != "allow"


@pytest.mark.parametrize(
    "text", ["https://a:b:*", "https://a::*", "https://a:*:*", "https://[::1]::*"]
)
@pytest.mark.parametrize("decision", ["allow", "deny"])
def test_a_star_after_more_than_a_port_names_no_host(text, decision):
    with pytest.raises(NetworkRuleRefused):
        _repo().set_rule(scope="global", tool=NETWORK, pattern=text, decision=decision)


@pytest.mark.parametrize("text", [".", "..", " . ", "*.", "*.*.", "?*.."])
def test_dots_and_wildcards_alone_deny_no_host(text):
    """Without its dots nothing is left, which the matcher reads as ``*``,
    or only wildcards: ``*.`` names no host (item 14) and is not read as a
    deny of every one."""

    assert _denied(NETWORK, text, _HOSTS) is None
    for tool in TOOL_NAMES[1:]:
        assert _denied(tool, text, _HOSTS) == set()


@pytest.mark.parametrize("tool", TOOL_NAMES)
def test_an_allow_keeps_its_dot_after_a_wildcard(tool):
    repo = _repo()
    try:
        repo.set_rule(
            scope="global", tool=tool, pattern="*.example.*.", decision="allow"
        )
    except NetworkRuleRefused:
        return
    assert repo.resolve(tool=NETWORK, pattern_input="a.example.org") != "allow"


_SCHEMES = ("", "https://", "HTTP://")
_NAMES = ("blocked.example", "Blocked.Example", "*.example", "*.example.*", "*")
_ENDS = ("", ".", ":*", ":443", ":*/x", ".:*", "/x")
_HOSTS = (
    "blocked.example",
    "a.blocked.example",
    "a.example",
    "a.example.org",
    "example.org",
    "other.test",
)


def test_a_deny_for_a_tool_name_glob_is_never_narrower_than_for_the_card():
    """P (exhaustive): every text made of a scheme, a name or a glob and an
    end (3 x 5 x 7 = 105 texts), against six hosts. Where a deny saved for
    the card is saved, the same deny saved for ``request_*``, ``*`` or no
    tool name denies every host it denies. (A path with no scheme, and a URL
    whose host is a glob, name no host and are refused for the card.)"""

    saved = 0
    for scheme, name, end in itertools.product(_SCHEMES, _NAMES, _ENDS):
        text = scheme + name + end
        direct = _denied(NETWORK, text, _HOSTS)
        if direct is None:
            continue
        saved += 1
        for tool in TOOL_NAMES[1:]:
            assert direct <= _denied(tool, text, _HOSTS), (text, tool)
    assert saved >= 50


def _rows(repo):
    return [
        dict(row)
        for row in repo._connection.execute(
            "SELECT rule_id, tool, pattern, decision FROM permission_rules"
        )
    ]


@pytest.mark.parametrize("kept", ["https://blocked.example:*", "*.example.*."])
@pytest.mark.parametrize("to", ["allow", "ask"])
def test_a_row_kept_as_typed_is_changed_in_its_one_row(kept, to):
    """A row an older build kept as typed, changed on the page by sending its
    text back: that row is changed, and no other is written or changed."""

    repo = _repo()
    repo._connection.execute(
        "INSERT INTO permission_rules VALUES ('perm_old','global','',?,?,'deny',1,1)",
        (NETWORK, kept),
    )
    try:
        rule_id = repo.set_rule(scope="global", tool=NETWORK, pattern=kept, decision=to)
    except (RuleChangeRefused, NetworkRuleRefused):
        assert _rows(repo) == [
            {
                "rule_id": "perm_old",
                "tool": NETWORK,
                "pattern": kept,
                "decision": "deny",
            }
        ]
        return
    rows = _rows(repo)
    assert rule_id == "perm_old"
    assert len(rows) == 1 and rows[0]["decision"] == to


def test_a_change_into_a_text_another_row_holds_is_refused():
    repo = _repo()
    repo.set_rule(
        scope="global", tool=NETWORK, pattern="blocked.example", decision="allow"
    )
    repo._connection.execute(
        "INSERT INTO permission_rules VALUES "
        "('perm_old','global','',?,'https://blocked.example:*','deny',1,1)",
        (NETWORK,),
    )
    before = _rows(repo)
    with pytest.raises(RuleChangeRefused):
        repo.set_rule(
            scope="global",
            tool=NETWORK,
            pattern="https://blocked.example:*",
            decision="allow",
        )
    assert _rows(repo) == before
