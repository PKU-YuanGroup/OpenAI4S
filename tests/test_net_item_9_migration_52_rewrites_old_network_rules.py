"""Item 9: migration 52 rewrites the network rules an earlier release saved.

Since R3-NET-6 a rule typed for ``request_network_access`` is stored as the
host a request goes to. A row saved before that kept the text as it was
typed, and an upgrade left it so: an allow written ``Example.ORG:443`` or as
a URL matched no request, while Settings -> Permissions listed it as an
allow, and a deny written so was read two ways by the gate.

Migration 52 rewrites each such row in place, with the code the save path
runs (``storage.permissions.network_rule_text``), keeping its id, scope and
times. A row it cannot rewrite is kept unchanged and reported, never
dropped: one that would match no request (``10.0.0.0/8``), an allow that
would be stored as a glob with no text of a name in it (``*``, ``*.*``), a
deny or an ask whose reading as typed matches a host its stored form does
not, an ask that would rank below an allow it ranks above now, a decision
that is none of the three. Rows of one scope that would hold one text
become one rule with the strictest of their decisions, never the looser.
What was done with each row is kept in the setting ``network_rules_v52``
and summed up on stderr once the migration commits, and it runs with the
usual pre-migration copy.

Owner decision 9, after review: a row held at its own text (the text it
would get is held by a row of a decision that is none of the three) is the
rule a row given its own text becomes, where it used to be counted as moved
and the migration stopped on ``ux_perm``; an ask is kept where the
resolver's own ranking (``*`` below every other pattern, then length, scope
and time) could put an allow before it once rewritten; and the report names
a project's or a conversation's rule by its id, scope and decision alone.

Owner decision 9, after a second review: the rule that rows become keeps
the id and times of one of them, so an ask is ranked with that row's time
as well. Merged into an older row it ranked below an allow saved between
the two; it is kept as typed there, and in seeded sets of rows at times of
their own no host is answered more loosely, except by an allow that matched
nothing as kept.

Owner decision 9, after a third review: that allow is never one for every
host. Kept as a full-width star, as ``* `` or as ``*.*:*``, an allow matched
no host, and the rewrite stored it as ``*`` or ``*.*``, which answered
every request, or every request for a dotted name, without a card. Such an
allow is kept as typed (``any_name``). The line on stderr counts each rule
once, and the report keeps of a global rule's texts the host and port they
name: a rule pasted as a URL kept its user name and password, its path and
its query there, where no page shows or deletes them. And activating a
checkpoint stores the network rules of its conversation as the migration
stores them: one taken before the upgrade holds them as they were typed,
and they came back so.

Owner decision 9, after a fourth review: the report reads a rule's text in
the spelling the save path reads it in. A URL typed with an input method's
full-width ``？``, ``＠`` or ``／`` kept its query, its user name and
password or its path there, while the rule itself was stored as its host.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import itertools
import json
import random
import sqlite3

import pytest

from openai4s.config import Config
from openai4s.storage import permissions as rules
from openai4s.storage.migrations import SCHEMA_VERSION, MigrationError
from openai4s.store import get_store
from tests import test_r7_rev_deny_keeps_its_class as r7
from tests import test_r9_look_changing_a_network_rule_changes_that_rule as look

TOOL = "request_network_access"
STRICT = {"allow": 0, "ask": 1, "deny": 2}


def _insert(store, rows) -> None:
    """Rows as an earlier release saved them: the text as it was typed."""

    with store._lock:
        for number, row in enumerate(rows):
            rule_id, scope, scope_id, tool, pattern, decision = row
            store._conn.execute(
                "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
                "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (rule_id, scope, scope_id, tool, pattern, decision, 10 + number, 20),
            )
        store._conn.commit()


def _insert_at(store, rows) -> None:
    """``_insert`` with each row's own time: the resolver ranks by it last."""

    with store._lock:
        for rule_id, scope, scope_id, tool, pattern, decision, at in rows:
            store._conn.execute(
                "INSERT INTO permission_rules(rule_id,scope,scope_id,tool,pattern,"
                "decision,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",
                (rule_id, scope, scope_id, tool, pattern, decision, at, at),
            )
        store._conn.commit()


def _at_51_with(tmp_path, rows, insert=_insert):
    """A database at schema 51 holding ``rows``, saved by ``insert``; its path."""

    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    insert(store, rows)
    store.close()
    with sqlite3.connect(str(db)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version=52")
        connection.execute("PRAGMA user_version = 51")
    return db


def _network_rows(store) -> dict[str, tuple]:
    with store._lock:
        found = store._conn.execute(
            "SELECT rule_id, scope, scope_id, pattern, decision, created_at, "
            "updated_at FROM permission_rules WHERE tool=? ORDER BY rule_id",
            (TOOL,),
        ).fetchall()
    return {row[0]: tuple(row[1:]) for row in found}


def _report(store) -> list[dict]:
    raw = store.get_setting(rules.NETWORK_RULES_REPORT_SETTING, None)
    return json.loads(raw) if raw else []


def _decides(store, host: str, root: str | None = None) -> str:
    return store.resolve_permission(
        root_frame_id=root, project_id="default", tool=TOOL, pattern_input=host
    )


# -- rewritten -----------------------------------------------------------------

OLD_SPELLINGS = [
    ("perm_a", "global", "", TOOL, "Example.ORG:443", "allow"),
    ("perm_b", "global", "", TOOL, "https://Blocked.Example/x?y", "deny"),
    ("perm_c", "project", "default", TOOL, "*.Asked.Example:443", "ask"),
    ("perm_d", "global", "", TOOL, "bücher.example", "allow"),
    ("perm_e", "conversation", "root-9", TOOL, "[2001:DB8::1]:443", "allow"),
    ("perm_f", "global", "", TOOL, "example.net.", "allow"),
]


def test_an_old_spelling_is_stored_as_a_rule_is_stored_today(tmp_path, capsys):
    db = _at_51_with(tmp_path, OLD_SPELLINGS)

    store = get_store(db)
    try:
        assert store.schema_state()["version"] == SCHEMA_VERSION >= 52
        assert _network_rows(store) == {
            "perm_a": ("global", "", "example.org", "allow", 10, 20),
            "perm_b": ("global", "", "blocked.example", "deny", 11, 20),
            "perm_c": ("project", "default", "*.asked.example", "ask", 12, 20),
            "perm_d": ("global", "", "xn--bcher-kva.example", "allow", 13, 20),
            "perm_e": ("conversation", "root-9", "2001:db8::1", "allow", 14, 20),
            "perm_f": ("global", "", "example.net", "allow", 15, 20),
        }
        # Each is the text the save path stores for it.
        for rule_id, _scope, _id, _tool, typed, decision in OLD_SPELLINGS:
            stored = rules.network_rule_text(typed, decision)
            assert _network_rows(store)[rule_id][2] == stored
        # So the allow that matched no request now opens the host it names,
        # and the deny denies as it did.
        assert _decides(store, "example.org") == "allow"
        assert _decides(store, "shop.xn--bcher-kva.example") == "ask"
        assert _decides(store, "xn--bcher-kva.example") == "allow"
        assert _decides(store, "blocked.example") == "deny"
        assert _decides(store, "a.asked.example") == "ask"
        report = _report(store)
        assert {(entry["rule_id"], entry["outcome"]) for entry in report} == {
            (rule_id, "rewritten") for rule_id, *_rest in OLD_SPELLINGS
        }
    finally:
        store.close()
    said = capsys.readouterr().err
    assert "schema 52 rewrote 6 saved network rule(s)" in said
    assert "network_rules_v52" in said


def test_the_report_keeps_no_text_and_no_id_of_a_project_or_a_session(tmp_path):
    """It outlives every project and session, and deleting one deletes its
    rules: a rule of either is named in it by its id, scope and decision."""

    intranet = (
        "perm_p",
        "project",
        "lab-7",
        TOOL,
        "https://Wiki.Corp.Example/x",
        "deny",
    )
    db = _at_51_with(tmp_path, [*OLD_SPELLINGS, intranet])
    store = get_store(db)
    try:
        raw = store.get_setting(rules.NETWORK_RULES_REPORT_SETTING, None)
        for named in ("root-9", "lab-7", "default", "Corp", "corp", "Asked", "asked"):
            assert named not in raw, named
        for typed in ("2001:DB8::1", "2001:db8::1"):
            assert typed not in raw, typed
        by_id = {entry["rule_id"]: entry for entry in _report(store)}
        assert by_id["perm_c"] == {
            "rule_id": "perm_c",
            "scope": "project",
            "decision": "ask",
            "outcome": "rewritten",
            "now": "ask",
        }
        assert by_id["perm_e"] == {
            "rule_id": "perm_e",
            "scope": "conversation",
            "decision": "allow",
            "outcome": "rewritten",
            "now": "allow",
        }
        assert set(by_id["perm_p"]) == {
            "rule_id",
            "scope",
            "decision",
            "outcome",
            "now",
        }
        # A global rule goes with no project or session, and keeps its texts.
        assert (by_id["perm_a"]["pattern"], by_id["perm_a"]["stored"]) == (
            "Example.ORG:443",
            "example.org",
        )
    finally:
        store.close()


#: Owner decision 9, after a third review: global rules pasted with what a
#: URL carries besides its host and port. Each: the text, the decision, what
#: the report keeps of the text.
PASTED = {
    "perm_u1": (
        "https://alice:s3cr3t-Pa55@Example.ORG:8443/data?token=t0k3n#frag",
        "allow",
        "Example.ORG:8443",
    ),
    "perm_u2": ("bob:hunter2@Blocked.Example:443", "deny", "Blocked.Example:443"),
    # Becomes one rule with the allow below, which holds its text.
    "perm_u3": (
        "HTTPS://carol:Pa55w0rd@Example.NET/?sig=s1gn4tur3",
        "deny",
        "Example.NET",
    ),
    "perm_u4": ("example.net", "allow", "example.net"),
    # Names no host: kept.
    "perm_u5": ("https://dave:d4v3-pw@/x?key=k3y", "allow", ""),
    # A query and no scheme: stored as the glob it is.
    "perm_u6": ("Example.COM?api_key=k3y-v4lu3", "allow", "Example.COM"),
    # A glob's wildcard is no query.
    "perm_u7": ("?xample.ORG", "deny", "?xample.ORG"),
    # Owner decision 9, after a fourth review: typed with an input method's
    # full-width characters, which the save path reads as ASCII ones. A
    # full-width ``？`` after the host and port:
    "perm_u8": (
        "https://Query.Example:8443？api_key=Q-S3CR3T",
        "deny",
        "Query.Example:8443",
    ),
    # A full-width ``＠`` after the user name and password:
    "perm_u9": ("https://erin:3r1n-pw＠Login.Example/x", "allow", "Login.Example"),
    # The scheme and each separator in full width, the host's dot an
    # ideographic full stop:
    "perm_u10": (
        "ｈｔｔｐｓ：／／frank：fr4nk-pw＠Wide。Example／p4th-w1d3？sig＝s1g-w1d3",
        "deny",
        "Wide.Example",
    ),
}
SECRETS = [
    "alice",
    "s3cr3t",
    "Pa55",
    "data",
    "t0k3n",
    "frag",
    "bob",
    "hunter2",
    "carol",
    "s1gn4tur3",
    "dave",
    "d4v3",
    "k3y",
    "api_key",
    "https",
    "HTTPS",
    "Q-S3CR3T",
    "erin",
    "3r1n",
    "frank",
    "fr4nk",
    "p4th",
    "s1g-w1d3",
]


def test_the_report_keeps_a_rules_host_and_port_alone(tmp_path):
    """Rewritten, merged or kept, a global rule's texts are kept in the report
    as the host and port they name: no page shows or deletes the report, and
    the rule itself no longer holds the user name, the password or the
    token it was pasted with. A text typed with an input method's full-width
    ``？``, ``＠`` or ``／`` is read as the save path reads it (owner
    decision 9, after a fourth review)."""

    rows = [
        (rule_id, "global", "", TOOL, typed, decision)
        for rule_id, (typed, decision, _kept) in PASTED.items()
    ]
    db = _at_51_with(tmp_path, rows)
    store = get_store(db)
    try:
        raw = store.get_setting(rules.NETWORK_RULES_REPORT_SETTING, None)
        for secret in SECRETS:
            assert secret not in raw, secret
        by_id: dict[str, list[dict]] = {}
        for entry in _report(store):
            by_id.setdefault(entry["rule_id"], []).append(entry)
        assert {
            rule_id: [entry["outcome"] for entry in entries]
            for rule_id, entries in by_id.items()
        } == {
            "perm_u1": ["rewritten"],
            "perm_u2": ["rewritten"],
            "perm_u3": ["merged"],
            "perm_u4": ["rewritten"],
            "perm_u5": ["kept"],
            "perm_u6": ["rewritten"],
            "perm_u7": ["rewritten"],
            "perm_u8": ["rewritten"],
            "perm_u9": ["rewritten"],
            "perm_u10": ["rewritten"],
        }
        for rule_id, (_typed, _decision, kept) in PASTED.items():
            (entry,) = by_id[rule_id]
            assert entry["pattern"] == kept, rule_id
        assert {
            rule_id: entries[0]["stored"]
            for rule_id, entries in by_id.items()
            if "stored" in entries[0]
        } == {
            "perm_u1": "example.org",
            "perm_u2": "blocked.example",
            "perm_u4": "example.net",
            "perm_u6": "example.com",
            "perm_u7": "?xample.org",
            "perm_u8": "query.example",
            "perm_u9": "login.example",
            "perm_u10": "wide.example",
        }
        # The rules themselves are rewritten as before; the page shows each.
        assert {rule_id: row[2:4] for rule_id, row in _network_rows(store).items()} == {
            "perm_u1": ("example.org", "allow"),
            "perm_u2": ("blocked.example", "deny"),
            "perm_u4": ("example.net", "deny"),
            "perm_u5": (PASTED["perm_u5"][0], "allow"),
            "perm_u6": ("example.com?api_key=k3y-v4lu3", "allow"),
            "perm_u7": ("?xample.org", "deny"),
            "perm_u8": ("query.example", "deny"),
            "perm_u9": ("login.example", "allow"),
            "perm_u10": ("wide.example", "deny"),
        }
    finally:
        store.close()


def test_before_the_migration_the_allow_opened_nothing(tmp_path):
    """The rows as they stood at 51, read by this build's gate."""

    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    try:
        _insert(store, OLD_SPELLINGS)
        assert _decides(store, "example.org") == "ask"
        assert _decides(store, "blocked.example") == "deny"
    finally:
        store.close()


def test_a_rule_already_stored_today_is_left_alone(tmp_path, capsys):
    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    saved = [
        store.set_permission_rule(
            scope="global", tool=TOOL, pattern=pattern, decision=decision
        )
        for pattern, decision in [
            ("example.org", "allow"),
            ("*.example.net", "deny"),
            ("[!:]*", "deny"),
            ("[A-C]x.example", "ask"),
        ]
    ]
    before = _network_rows(store)
    store.close()
    with sqlite3.connect(str(db)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version=52")
        connection.execute("PRAGMA user_version = 51")

    store = get_store(db)
    try:
        assert _network_rows(store) == before
        assert sorted(before) == sorted(saved)
        assert _report(store) == []
    finally:
        store.close()
    assert "schema 52" not in capsys.readouterr().err


def test_rules_of_other_tools_are_left_as_typed(tmp_path):
    db = _at_51_with(
        tmp_path,
        [
            ("perm_any", "global", "", "*", "Example.ORG", "deny"),
            ("perm_glob", "global", "", "request_*", "https://Example.ORG/", "deny"),
            ("perm_fetch", "global", "", "web_fetch", "Example.ORG:443", "deny"),
        ],
    )
    store = get_store(db)
    try:
        with store._lock:
            texts = {
                row[0]: row[1]
                for row in store._conn.execute(
                    "SELECT rule_id, pattern FROM permission_rules "
                    "WHERE rule_id LIKE 'perm_%' AND tool<>?",
                    (TOOL,),
                ).fetchall()
            }
        assert texts["perm_any"] == "Example.ORG"
        assert texts["perm_glob"] == "https://Example.ORG/"
        assert texts["perm_fetch"] == "Example.ORG:443"
    finally:
        store.close()


# -- kept and reported ---------------------------------------------------------

KEPT = [
    ("perm_k1", "global", "", TOOL, "10.0.0.0/8", "allow", "names_no_host"),
    ("perm_k2", "global", "", TOOL, "   ", "deny", "names_no_host"),
    ("perm_k3", "global", "", TOOL, "[::1]*", "allow", "names_no_host"),
    ("perm_k4", "global", "", TOOL, "example.org/data", "ask", "names_no_host"),
    # As typed, ``[::1]`` is a class that denies the hosts ``1`` and ``:``;
    # stored today it is the address ``::1`` alone.
    ("perm_k5", "global", "", TOOL, "[::1]", "deny", "reading"),
    ("perm_k6", "global", "", TOOL, "Example.ORG", "Allow", "decision"),
]


def test_a_rule_that_cannot_be_rewritten_is_kept_and_reported(tmp_path, capsys):
    db = _at_51_with(tmp_path, [row[:6] for row in KEPT])

    store = get_store(db)
    try:
        rows = _network_rows(store)
        for rule_id, _scope, _id, _tool, typed, decision, _reason in KEPT:
            assert rows[rule_id][2:4] == (typed, decision), rule_id
        assert {
            (entry["rule_id"], entry["outcome"], entry["reason"])
            for entry in _report(store)
        } == {(row[0], "kept", row[6]) for row in KEPT}
        # Kept, the class still denies what it denied.
        assert _decides(store, "1") == "deny"
    finally:
        store.close()
    assert "and kept 6 as typed" in capsys.readouterr().err


#: Owner decision 9, after a third review: allows an earlier release kept as
#: typed, each matching no host, that stored today would be a glob with no
#: text of a name in it: ``*`` (a full-width star, with a soft hyphen, a
#: space after it, a zero-width space after it), ``*.*`` (a port after it)
#: and ``[a-z]*``.
WHATEVER_THE_NAME = [
    "\uff0a",
    "\uff0a\u00ad",
    "* ",
    "*\u200b",
    "*.*:*",
    "*.*:443",
    "[A-Z]*",
]
HOSTS_OF_EVERY_SHAPE = ["example.org", "a.b", "localhost", "10.0.0.5", "2001:db8::1"]


def test_an_allow_that_matched_no_host_is_not_made_one_for_every_host(tmp_path, capsys):
    """Rewritten, each allow answered every request, or every request for a
    dotted name, without a card: it is kept as typed, and reported."""

    rows = [
        (f"perm_w{number}", "global", "", TOOL, typed, "allow")
        for number, typed in enumerate(WHATEVER_THE_NAME)
    ]
    before_store = get_store(Config(data_dir=tmp_path / "before").db_path)
    try:
        _insert(before_store, rows)
        for host in HOSTS_OF_EVERY_SHAPE:
            assert _decides(before_store, host) == "ask", host
    finally:
        before_store.close()
    db = _at_51_with(tmp_path, rows)
    store = get_store(db)
    try:
        assert store.schema_state()["version"] == SCHEMA_VERSION
        assert {rule_id: row[2:4] for rule_id, row in _network_rows(store).items()} == {
            row[0]: (row[4], "allow") for row in rows
        }
        assert [
            (entry["rule_id"], entry["outcome"], entry["reason"])
            for entry in _report(store)
        ] == [(row[0], "kept", "any_name") for row in rows]
        for host in HOSTS_OF_EVERY_SHAPE:
            assert _decides(store, host) == "ask", host
    finally:
        store.close()
    assert f"and kept {len(rows)} as typed" in capsys.readouterr().err


#: Hosts no two of which share a character but the dot: a glob with any text
#: of a name in it matches one of them at most.
UNLIKE_HOSTS = ["a.b", "c.d.e", "f", "g.hi", "jk.l", "m.n.o", "p", "q.r", "2.3"]


def test_no_allow_that_matched_no_host_answers_whatever_the_name_once_rewritten(
    tmp_path,
):
    """Each swept text, kept as typed as an allow: where it matched none of
    the hosts as kept, it matches one of them at most once rewritten. Kept
    as typed as a full-width star, ``*.?:*`` or ``*.?:443``, it would match
    every one of them, or every one with a dot."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    asked = sorted(set(ASKED) | set(UNLIKE_HOSTS))
    outcomes: dict[str, int] = {}
    try:
        for typed in SWEPT:
            case = ascii(typed)
            _insert(store, [("perm_swept", "global", "", TOOL, typed, "allow")])
            with store._lock:
                report = rules.normalise_network_rules(store._conn)
                store._conn.commit()
            now = _network_rows(store)["perm_swept"][2]
            (entry,) = [e for e in report if e["rule_id"] == "perm_swept"] or [
                {"outcome": "unchanged"}
            ]
            outcome = entry.get("reason") or entry["outcome"]
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            if not any(rules._target_matches(TOOL, "allow", h, typed) for h in asked):
                matched = [
                    host
                    for host in UNLIKE_HOSTS
                    if rules._target_matches(TOOL, "allow", host, now)
                ]
                assert len(matched) <= 1, (case, now, matched)
            store.delete_permission_rule("perm_swept")
        # Kept for this and rewritten both happen: of 462 allows, 12 and 99.
        assert outcomes.get("any_name", 0) >= 4, outcomes
        assert outcomes.get("rewritten", 0) > 50, outcomes
    finally:
        store.close()


def test_an_ask_is_kept_where_it_would_rank_below_an_allow(tmp_path):
    """The longer pattern wins: written as ``example.org`` the ask would be
    shorter than the allow beside it, which would then answer first."""

    db = _at_51_with(
        tmp_path,
        [
            ("perm_ask", "global", "", TOOL, "https://example.org/some/path", "ask"),
            ("perm_allow", "global", "", TOOL, "example.or[g]", "allow"),
            ("perm_ask2", "global", "", TOOL, "https://example.net/x", "ask"),
        ],
    )
    store = get_store(db)
    try:
        rows = _network_rows(store)
        assert rows["perm_ask"][2] == "https://example.org/some/path"
        assert rows["perm_ask2"][2] == "example.net"
        assert _decides(store, "example.org") == "ask"
        assert _decides(store, "example.net") == "ask"
        assert {
            (entry["rule_id"], entry["outcome"], entry.get("reason"))
            for entry in _report(store)
        } == {("perm_ask", "kept", "rank"), ("perm_ask2", "rewritten", None)}
    finally:
        store.close()


# -- one text, one rule --------------------------------------------------------

MERGED = {
    "an_allow_beside_a_deny": (
        [("Example.ORG", "allow"), ("example.org", "deny")],
        ("example.org", "deny"),
    ),
    "two_old_spellings_of_one_allow": (
        [("Example.ORG", "allow"), ("example.org.", "allow")],
        ("example.org", "allow"),
    ),
    "an_ask_beside_an_allow": (
        [("https://example.net/x", "ask"), ("example.net", "allow")],
        ("example.net", "ask"),
    ),
    "a_deny_beside_an_ask_both_old": (
        [("Example.NET:443", "ask"), ("HTTPS://EXAMPLE.NET/", "deny")],
        ("example.net", "deny"),
    ),
}


@pytest.mark.parametrize("case", list(MERGED))
def test_rows_that_would_hold_one_text_become_the_strictest_rule(tmp_path, case):
    typed, (text, decision) = MERGED[case]
    rows = [
        (f"perm_{number}", "global", "", TOOL, pattern, verdict)
        for number, (pattern, verdict) in enumerate(typed)
    ]
    hosts = ["example.org", "example.net", "a.example.org", "a.example.net"]
    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    # Beside an allow of every host, a deny or an ask that matches shows.
    _insert(store, [("perm_all", "global", "", TOOL, "*", "allow")])
    _insert(store, rows)
    before = {host: _decides(store, host) for host in hosts}
    store.close()
    with sqlite3.connect(str(db)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version=52")
        connection.execute("PRAGMA user_version = 51")

    store = get_store(db)
    try:
        ((rule_id, row),) = [
            item for item in _network_rows(store).items() if item[0] != "perm_all"
        ]
        assert row[2:4] == (text, decision)
        # The row that held the text keeps its id; else the first saved.
        holder = next((r[0] for r in rows if r[4] == text), rows[0][0])
        assert rule_id == holder
        report = _report(store)
        merged = [entry for entry in report if entry["outcome"] == "merged"]
        assert [entry["into"] for entry in merged] == [holder]
        # No host is decided more loosely than before.
        for host in hosts:
            after = _decides(store, host)
            assert STRICT[after] >= STRICT[before[host]], host
    finally:
        store.close()


# -- every old row, one at a time ----------------------------------------------

#: Hosts as a request names them, near every text swept below.
ASKED = sorted(set(look.HOSTS) | set(r7.ASKED) | {"10.0.0.5", "1evil.example"})
SWEPT = sorted(
    set(look.TYPED)
    | {text for text, _denied, _allow in look.CLASSES}
    | set(r7.SWEPT)
    # A star typed by an input method in full-width mode, with and without
    # a soft hyphen: stored as ``*``, which ranks below the project's ``*``.
    | {"\uff0a", "\uff0a\u00ad"}
)


def test_no_old_row_answers_more_loosely_once_rewritten(tmp_path):
    """Each swept text, kept as typed under each decision beside an allow of
    every host (in the project, so that no swept text becomes one rule with
    it): rewritten, a deny or an ask decides no host more loosely, and a row
    rewritten holds the text the save path stores."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    try:
        _insert(store, [("perm_all", "project", "default", TOOL, "*", "allow")])
        outcomes: dict[str, int] = {}
        for typed, decision in itertools.product(SWEPT, ("allow", "ask", "deny")):
            case = ascii((typed, decision))
            _insert(store, [("perm_swept", "global", "", TOOL, typed, decision)])
            before = [_decides(store, host) for host in ASKED]
            with store._lock:
                report = rules.normalise_network_rules(store._conn)
                store._conn.commit()
            after = [_decides(store, host) for host in ASKED]
            (entry,) = [e for e in report if e["rule_id"] == "perm_swept"] or [
                {"outcome": "unchanged"}
            ]
            outcomes[entry["outcome"]] = outcomes.get(entry["outcome"], 0) + 1
            for host, was, now in zip(ASKED, before, after):
                if decision != "allow":
                    assert STRICT[now] >= STRICT[was], (case, host, was, now)
            if entry["outcome"] == "rewritten":
                stored = rules.network_rule_text(typed, decision)
                assert entry["stored"] == stored, case
            store.delete_permission_rule("perm_swept")
        # Rewritten, kept and left as they were all happen: of 1386 rows,
        # 245, 603 and 538.
        assert outcomes.get("rewritten", 0) > 200, outcomes
        assert outcomes.get("kept", 0) > 500, outcomes
        assert outcomes.get("unchanged", 0) > 500, outcomes
    finally:
        store.close()


def test_a_second_run_rewrites_nothing(tmp_path):
    db = _at_51_with(tmp_path, OLD_SPELLINGS + [row[:6] for row in KEPT])
    store = get_store(db)
    try:
        before = _network_rows(store)
        with store._lock:
            again = rules.normalise_network_rules(store._conn)
            store._conn.commit()
        assert _network_rows(store) == before
        assert {entry["outcome"] for entry in again} == {"kept"}
    finally:
        store.close()


# -- a row held at its own text ------------------------------------------------

#: The allow would be ``[a-c]x.example``, which the row of no known decision
#: holds, and the deny is stored without its port as ``[A-C]x.example``,
#: the allow's own text.
HELD = [
    ("perm_m", "global", "", TOOL, "[a-c]x.example", "maybe"),
    ("perm_a", "global", "", TOOL, "[A-C]x.example", "allow"),
    ("perm_d", "global", "", TOOL, "[A-C]x.example:443", "deny"),
]
HELD_HOSTS = ["ax.example", "bx.example", "cx.example", "dx.example", "x.example"]


def test_a_row_held_at_its_text_is_the_rule_a_row_given_that_text_becomes(tmp_path):
    """Counted as moved, the held allow was no holder of its own text: the
    deny was given it as well, the migration stopped on ``ux_perm`` and the
    database stayed at 51, so the daemon could not start."""

    before_store = get_store(Config(data_dir=tmp_path / "before").db_path)
    try:
        _insert(before_store, HELD)
        before = {host: _decides(before_store, host) for host in HELD_HOSTS}
    finally:
        before_store.close()
    db = _at_51_with(tmp_path, HELD)

    store = get_store(db)
    try:
        assert store.schema_state()["version"] == SCHEMA_VERSION
        assert _network_rows(store) == {
            "perm_m": ("global", "", "[a-c]x.example", "maybe", 10, 20),
            "perm_a": ("global", "", "[A-C]x.example", "deny", 11, 20),
        }
        assert {host: _decides(store, host) for host in HELD_HOSTS} == before
        assert before["ax.example"] == "deny"
        assert [(entry["rule_id"], entry["outcome"]) for entry in _report(store)] == [
            ("perm_m", "kept"),
            ("perm_a", "kept"),
            ("perm_d", "merged"),
            ("perm_a", "rewritten"),
        ]
    finally:
        store.close()


def test_the_line_on_stderr_counts_each_rule_once(tmp_path, capsys):
    """Owner decision 9, after a third review: the report lists the held
    allow as kept and again as rewritten, once the deny's decision became
    its, and the line counted entries: three rules were one rewritten, one
    merged and two kept."""

    db = _at_51_with(tmp_path, HELD)
    store = get_store(db)
    try:
        outcomes = [entry["outcome"] for entry in _report(store)]
        assert sorted(outcomes) == ["kept", "kept", "merged", "rewritten"]
    finally:
        store.close()
    said = capsys.readouterr().err
    assert (
        "schema 52 rewrote 1 saved network rule(s) as a rule is stored today, "
        "merged 1 into a rule beside them with the strictest decision, and kept "
        "1 as typed;"
    ) in said, said


#: Texts that become one another once rewritten, family by family: a class
#: in either case with and without a port (an allow is stored with the class
#: in lower case, a deny or an ask as typed without the port, so one row may
#: be given the text another row stays at), one host in several spellings,
#: a glob, a star in two widths, and texts that are kept as typed. A host
#: and a glob have a text beside them that is no spelling of theirs and is
#: as long as their stored form (``?xample.org``, ``a.example.org``).
FAMILIES = [
    ["[a-c]x.example", "[A-C]x.example", "[A-C]x.example:443", "[a-c]x.example:443"],
    ["[!a-z]*.example.org", "[!A-Z]*.Example.ORG", "[!A-Z]*.Example.ORG:443"],
    [
        "example.org",
        "Example.ORG",
        "example.org.",
        "Example.ORG:443",
        "https://example.org/x",
        "?xample.org",
    ],
    ["*.example.org", "*.Example.ORG", "*.example.org:443", "a.example.org"],
    ["*", "＊"],
    ["10.0.0.0/8", "[::1]", "::1"],
]
#: 1.0.2 saved any decision it was sent: two that are none of the three. An
#: allow and an ask come three times as often, so that an ask often becomes
#: one rule with an allow and is ranked beside another.
ANY_DECISION = ["allow"] * 3 + ["ask"] * 3 + ["deny", "maybe", "Allow"]
#: The card reaches a rule written for these through its tool's glob
#: (R6-REV-6), and the rewrite leaves such a rule as typed.
GLOB_TOOLS = ["request_*", "*"]
SCOPES = [("global", ""), ("project", "default"), ("conversation", "root-r")]
COLLIDING_HOSTS = [
    "example.org",
    "a.example.org",
    "1.example.org",
    "ax.example",
    "bx.example",
    "::1",
]


def _colliding_rows(rng: random.Random) -> list[tuple]:
    """Both class families and up to two others, each mostly in one scope,
    with any decision."""

    rows: list[tuple] = []
    taken: set[tuple[str, str]] = set()
    for family in FAMILIES[:2] + rng.sample(FAMILIES[2:], rng.randint(0, 2)):
        together = rng.choice(SCOPES)
        for text in family:
            scope, scope_id = together if rng.random() < 0.85 else rng.choice(SCOPES)
            if (scope, text) not in taken:
                taken.add((scope, text))
                rows.append(
                    (
                        f"perm_r{len(rows)}",
                        scope,
                        scope_id,
                        TOOL,
                        text,
                        rng.choice(ANY_DECISION),
                    )
                )
    return rows


def _timed_rows(rng: random.Random) -> list[tuple]:
    """``_colliding_rows``, now and then an allow for a glob tool with a text
    of the set, and every row at a time of its own: the rule that rows
    become keeps the times of one of them, and the resolver ranks by time
    last."""

    rows = _colliding_rows(rng)
    for tool in GLOB_TOOLS:
        if rng.random() < 0.5:
            scope, scope_id = rng.choice(SCOPES)
            text = rng.choice(rows)[4]
            rows.append((f"perm_r{len(rows)}", scope, scope_id, tool, text, "allow"))
    times = rng.sample(range(10, 10 * (len(rows) + 1), 10), len(rows))
    return [(*row, at) for row, at in zip(rows, times)]


def _strictness(decision: str) -> int:
    """A decision that is none of the three asks, as the gate reads it."""

    return STRICT.get(decision, STRICT["ask"])


def _set_aside_new_allows(store, host: str, rows, report) -> str:
    """What answers ``host`` once each allow is set aside that no row it was
    made of matched as kept: an allow that matched nothing as typed and now
    matches the host it names is the one rule that may answer more loosely
    than the rows it was made of (``normalise_network_rules``)."""

    kept = {row[0]: row[4] for row in rows}
    made_of: dict[str, list[str]] = {}
    for entry in report:
        if entry["outcome"] == "merged":
            made_of.setdefault(entry["into"], []).append(entry["rule_id"])
    new = [
        (rule_id,)
        for rule_id, row in _network_rows(store).items()
        if row[3] == "allow"
        and not any(
            rules._target_matches(TOOL, "allow", host, kept[source])
            for source in (rule_id, *made_of.get(rule_id, ()))
        )
    ]
    with store._lock:
        store._conn.executemany("DELETE FROM permission_rules WHERE rule_id=?", new)
        answer = _decides(store, host, "root-r")
        store._conn.rollback()
    return answer


def test_any_set_of_colliding_rules_is_migrated(tmp_path):
    """Seeded sets of rows, each at a time of its own: the rewrite completes
    on each, every row is kept or merged into one that is, a row of no
    known decision is left as it was, no host denied before is denied no
    longer, and no host is answered more loosely except by an allow that
    matched nothing as kept (owner decision 9)."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    explained = 0
    try:
        for seed in range(1000):
            rows = _timed_rows(random.Random(seed))
            _insert_at(store, rows)
            before = {host: _decides(store, host, "root-r") for host in COLLIDING_HOSTS}
            with store._lock:
                report = rules.normalise_network_rules(store._conn)
                store._conn.commit()
            now = _network_rows(store)
            into = {e["rule_id"]: e["into"] for e in report if e["outcome"] == "merged"}
            for rule_id, _scope, _id, tool, text, decision, _at in rows:
                if tool != TOOL:
                    continue
                case = (seed, rule_id)
                assert (rule_id in now) is (rule_id not in into), case
                assert rule_id in now or into[rule_id] in now, case
                if decision not in STRICT:
                    assert now[rule_id][2:4] == (text, decision), case
            for host, was in before.items():
                after = _decides(store, host, "root-r")
                if was == "deny":
                    assert after == "deny", (seed, host)
                if _strictness(after) < _strictness(was):
                    again = _set_aside_new_allows(store, host, rows, report)
                    assert _strictness(again) >= _strictness(was), (seed, host)
                    explained += 1
            with store._lock:
                store._conn.executemany(
                    "DELETE FROM permission_rules WHERE rule_id=?",
                    [(row[0],) for row in rows],
                )
                store._conn.commit()
    finally:
        store.close()
    # The exception is asked about, not assumed: such an allow answers some.
    assert explained > 10, explained


def test_a_set_of_colliding_rules_is_migrated_on_open(tmp_path):
    """The first of the same sets through the migration itself, from 51."""

    for seed in range(24):
        rows = _timed_rows(random.Random(seed))
        db = _at_51_with(tmp_path / str(seed), rows, _insert_at)
        store = get_store(db)
        try:
            assert store.schema_state()["version"] == SCHEMA_VERSION, seed
        finally:
            store.close()


# -- an ask ranked as the resolver ranks it ------------------------------------


def test_an_ask_typed_as_a_full_width_star_still_answers_before_an_allow_of_all(
    tmp_path,
):
    """``＊`` is stored as ``*``, which the resolver ranks below every other
    pattern. Rewritten, the global ask lost to the project's allow ``*`` it
    ranked above, and every request it asked about was allowed."""

    rows = [
        ("perm_star", "global", "", TOOL, "＊", "ask", 10),
        ("perm_all", "project", "default", TOOL, "*", "allow", 11),
    ]
    hosts = ["example.org", "a.b"]
    before_store = get_store(Config(data_dir=tmp_path / "before").db_path)
    try:
        _insert_at(before_store, rows)
        assert [_decides(before_store, host) for host in hosts] == ["ask", "ask"]
    finally:
        before_store.close()
    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    _insert_at(store, rows)
    store.close()
    with sqlite3.connect(str(db)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version=52")
        connection.execute("PRAGMA user_version = 51")

    store = get_store(db)
    try:
        assert [_decides(store, host) for host in hosts] == ["ask", "ask"]
        assert _network_rows(store)["perm_star"][2] == "＊"
        assert [
            (entry["rule_id"], entry["outcome"], entry.get("reason"))
            for entry in _report(store)
        ] == [("perm_star", "kept", "rank")]
    finally:
        store.close()


#: Asks an earlier release kept as typed, each stored today in a text the
#: resolver ranks lower: shorter, or ``*``.
RANKED_ASKS = [
    "＊",
    "＊\u00ad",
    "example.org.",
    "Example.ORG:443",
    "https://example.org/some/path",
    "*.Example.ORG:443",
    "HTTPS://A.Example.NET:8443/x",
    "[A-C]x.example:443",
    # Stored as ``strasse.de``, the name in IDNA 2003, which a request for
    # its IDNA 2008 form is asked about as well (``egress.asked_readings``).
    "https://stra\u00dfe.de/x",
    # Typed with its ``ss``: stored so, it answers that request too.
    "Strasse.DE:443",
]
#: Allows as they are stored today, which the rewrite leaves as they are.
RIVALS = [
    "*",
    "example.org",
    "*.example.org",
    "*.org",
    "a.example.net",
    "*.example.net",
    "ax.example",
    "[a-c]x.example",
    "*example*",
    "xn--strae-oqa.de",
    "*.xn--strae-oqa.de",
    # Owner decision 9, after a third review: globs that match the name in
    # IDNA 2008 with no ``xn--`` label of their own to read.
    "*xn--strae-oqa.de",
    "*strae-oqa.de",
    "xn--strae-*.de",
]
RIVAL_TOOLS = [TOOL, "request_*", "*"]
RANK_HOSTS = [
    "example.org",
    "www.example.org",
    "a.example.net",
    "b.example.net",
    "ax.example",
    "bx.example",
    "x.org",
    "evil.example",
    "xn--strae-oqa.de",
    "strasse.de",
    "a.xn--strae-oqa.de",
]
WHERE = {
    "global": ("global", ""),
    "project": ("project", "default"),
    "conversation": ("conversation", "root-rank"),
}


def test_no_rewritten_ask_changes_what_answers_a_request(tmp_path):
    """Each ask beside each allow, in each pair of scopes, the allow older
    and newer: the resolver answers every request of the corpus after the
    rewrite as it did before it."""

    store = get_store(Config(data_dir=tmp_path).db_path)
    outcomes: dict[str, int] = {}
    try:
        for typed, rival, tool, asked_in, allowed_in, at in itertools.product(
            RANKED_ASKS, RIVALS, RIVAL_TOOLS, WHERE, WHERE, (10, 30)
        ):
            case = ascii((typed, rival, tool, asked_in, allowed_in, at))
            _insert_at(
                store,
                [
                    ("perm_q", *WHERE[asked_in], TOOL, typed, "ask", 20),
                    ("perm_v", *WHERE[allowed_in], tool, rival, "allow", at),
                ],
            )
            before = [_decides(store, host, "root-rank") for host in RANK_HOSTS]
            with store._lock:
                report = rules.normalise_network_rules(store._conn)
                store._conn.commit()
            after = [_decides(store, host, "root-rank") for host in RANK_HOSTS]
            assert after == before, case
            (entry,) = [e for e in report if e["rule_id"] == "perm_q"] or [
                {"outcome": "unchanged"}
            ]
            outcome = entry.get("reason") or entry["outcome"]
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
            with store._lock:
                store._conn.execute(
                    "DELETE FROM permission_rules WHERE rule_id IN ('perm_q','perm_v')"
                )
                store._conn.commit()
        # The corpus asks the guard both ways.
        assert outcomes.get("rank", 0) > 100, outcomes
        assert outcomes.get("rewritten", 0) > 1000, outcomes
    finally:
        store.close()


def test_each_spelling_in_idna_2008_is_asked_about_as_the_name():
    """The spellings the rank guard compares an allow with: each that is a
    name is one the resolver asks a deny or an ask about as the name in
    IDNA 2003 (``egress.asked_readings``), and a name with no ``ss`` and no
    international label has none but itself."""

    from openai4s import egress

    for name, count in (
        ("strasse.de", 2),
        ("a.strasse.de", 2),
        ("mississippi.gov", 4),
        ("sss.de", 3),
        ("ss.ss.ss.de", 8),
    ):
        spelled = egress.idna_spellings(name)
        assert spelled[0] == name and len(spelled) == count, (name, spelled)
        for other in spelled[1:]:
            assert other in egress.asked_readings(other), other
            assert name in egress.asked_readings(other), (name, other)
    assert "xn--strae-oqa.de" in egress.idna_spellings("strasse.de")
    for name in ("example.org", "2001:db8::1", "*", "*.example.org"):
        assert egress.idna_spellings(name) == (name,), name
    # An international label may take a final sigma or a joiner, which add
    # no ASCII letter; a label with a wildcard in it, any spelling.
    assert egress.idna_spellings("xn--bcher-kva.example") == (
        "xn--bcher-kva.example",
        "xn--bcher*.example",
    )
    assert egress.idna_spellings("stra*.de") == ("stra*.de", "*.de")


#: An ask that would become one rule with a row older than itself, and an
#: allow of the same length and scope saved between the two; the rule keeps
#: the older row's times. Each: the rows, the ask kept, the hosts it asks
#: about.
INTO_AN_OLDER_ROW = {
    # A conversation's ask typed as a URL, the allow of its host saved
    # before it, and an allow of every name under the domain between.
    "a_url_ask_and_the_allow_of_its_host": (
        [
            (
                "perm_ask",
                "conversation",
                "root-x",
                TOOL,
                "https://a.example.net:8443/x",
                "ask",
                40,
            ),
            ("perm_hold", "conversation", "root-x", TOOL, "a.example.net", "allow", 10),
            ("perm_glob", "conversation", "root-x", TOOL, "*.example.net", "allow", 30),
        ],
        "perm_ask",
        ["a.example.net"],
    ),
    # Two old spellings of one ask, the first saved older than the allow.
    "two_old_spellings_of_one_ask": (
        [
            ("perm_old", "global", "", TOOL, "Example.ORG", "ask", 10),
            ("perm_new", "global", "", TOOL, "https://example.org/x", "ask", 40),
            ("perm_glob", "global", "", TOOL, "?xample.org", "allow", 30),
        ],
        "perm_new",
        ["example.org"],
    ),
    # An ask typed as a full-width star, the allow of every host saved
    # before it, and an allow of every host for ``request_*`` between.
    "a_full_width_star_ask_and_an_allow_of_every_host": (
        [
            ("perm_ask", "global", "", TOOL, "＊", "ask", 30),
            ("perm_all", "global", "", TOOL, "*", "allow", 10),
            ("perm_req", "global", "", "request_*", "*", "allow", 20),
        ],
        "perm_ask",
        ["example.org", "evil.example", "10.0.0.5"],
    ),
}


@pytest.mark.parametrize("case", list(INTO_AN_OLDER_ROW))
def test_an_ask_that_would_become_one_rule_with_an_older_row_answers_as_it_did(
    tmp_path, case
):
    """Owner decision 9, after a second review: merged into the older row,
    the ask ranked below the allow saved between the two, and each request
    it asked about was allowed. It is kept as typed, for its rank."""

    rows, asked, hosts = INTO_AN_OLDER_ROW[case]
    db = Config(data_dir=tmp_path).db_path
    store = get_store(db)
    _insert_at(store, rows)
    before = {host: _decides(store, host, "root-x") for host in hosts}
    store.close()
    with sqlite3.connect(str(db)) as connection:
        connection.execute("DELETE FROM schema_migrations WHERE version=52")
        connection.execute("PRAGMA user_version = 51")

    store = get_store(db)
    try:
        assert store.schema_state()["version"] == SCHEMA_VERSION
        assert set(before.values()) == {"ask"}
        assert {host: _decides(store, host, "root-x") for host in hosts} == before
        typed = next(row[4] for row in rows if row[0] == asked)
        assert _network_rows(store)[asked][2:4] == (typed, "ask")
        assert [
            (entry["rule_id"], entry.get("reason"))
            for entry in _report(store)
            if entry["outcome"] == "kept"
        ] == [(asked, "rank")]
    finally:
        store.close()


def test_an_ask_that_cannot_be_ranked_with_an_older_row_is_kept(tmp_path, monkeypatch):
    """Kept, never dropped: an error while the ask is ranked with the time of
    the row it would become one rule with keeps it as typed, and the
    migration completes."""

    rows, asked, _hosts = INTO_AN_OLDER_ROW["a_url_ask_and_the_allow_of_its_host"]
    ranked = rules._ask_keeps_its_rank

    def unrankable(ask, updated_at, stored, allows, **when):
        if when.get("stored_at", updated_at) != updated_at:
            raise ValueError("no rank")
        return ranked(ask, updated_at, stored, allows, **when)

    db = _at_51_with(tmp_path, rows, _insert_at)
    monkeypatch.setattr(rules, "_ask_keeps_its_rank", unrankable)
    store = get_store(db)
    try:
        assert store.schema_state()["version"] == SCHEMA_VERSION
        assert _network_rows(store)[asked][2:4] == (rows[0][4], "ask")
        assert [
            (entry["rule_id"], entry.get("reason"))
            for entry in _report(store)
            if entry["outcome"] == "kept"
        ] == [(asked, "error: ValueError")]
    finally:
        store.close()


# -- a checkpoint's rules, activated -------------------------------------------

#: Owner decision 9, after a third review: a conversation's rules as a
#: checkpoint taken before the upgrade holds them, as an earlier release kept
#: them, with a rule for another tool and one stored as today.
CHECKPOINTED = [
    ("Example.ORG:443", "allow"),
    ("https://Blocked.Example/x", "deny"),
    ("*.Asked.Example:443", "ask"),
    # Kept as typed: it names no host; it would answer every request; as
    # typed the class denies the hosts 1 and :, which ::1 does not.
    ("10.0.0.0/8", "allow"),
    ("\uff0a", "allow"),
    ("[::1]", "deny"),
    # One rule once rewritten: the deny.
    ("Example.NET", "allow"),
    ("example.net.", "deny"),
    # Kept for its rank, beside the allow after it.
    ("https://example.com/some/path", "ask"),
    ("example.co[m]", "allow"),
    ("*.stored.example", "deny"),
]


def _conversation_rules(store, root: str) -> list[tuple[str, str, str]]:
    with store._lock:
        found = store._conn.execute(
            "SELECT tool, pattern, decision FROM permission_rules "
            "WHERE scope='conversation' AND scope_id=?",
            (root,),
        ).fetchall()
    return sorted(tuple(row) for row in found)


def test_activating_a_checkpoint_stores_its_network_rules_as_migration_52_does(
    tmp_path,
):
    """A checkpoint holds a conversation's rules as they stood when it was
    taken, and activating it put them back verbatim: a checkpoint taken
    before the upgrade brought back ``Example.ORG:443``, an allow that opens
    nothing, and the rules migration 52 rewrote. Each network rule is
    stored as the migration stores a saved one."""

    rules_held = [
        {"tool": TOOL, "pattern": typed, "decision": decision}
        for typed, decision in CHECKPOINTED
    ] + [{"tool": "bash", "pattern": "ls *", "decision": "allow"}]

    store = get_store(Config(data_dir=tmp_path / "checkpoint").db_path)
    try:
        root = store.new_frame(project_id="default", status="ready")
        checkpoint = store.create_session_checkpoint(
            root_frame_id=root,
            branch_id=root,
            reason="taken before the upgrade",
            workspace_tree_id=None,
            capability_state={"version": 1, "states": []},
            permission_state={
                "conversation": [{**rule, "scope_id": root} for rule in rules_held]
            },
        )
        store.activate_session_branch_checkpoint(
            root_frame_id=root,
            branch_id=root,
            checkpoint_id=checkpoint["checkpoint_id"],
        )
        restored = _conversation_rules(store, root)
        decided = {
            host: _decides(store, host, root)
            for host in (
                "example.org",
                "blocked.example",
                "a.asked.example",
                "1",
                "evil.example",
                "example.net",
                "example.com",
                "a.stored.example",
            )
        }
    finally:
        store.close()

    # Migration 52, on the same rows saved in one conversation at 51.
    db = _at_51_with(
        tmp_path / "migrated",
        [
            (
                f"perm_c{number}",
                "conversation",
                "root-c",
                rule["tool"],
                rule["pattern"],
                rule["decision"],
            )
            for number, rule in enumerate(rules_held)
        ],
    )
    migrated_store = get_store(db)
    try:
        migrated = _conversation_rules(migrated_store, "root-c")
    finally:
        migrated_store.close()

    assert restored == migrated
    assert restored == sorted(
        [
            (TOOL, "example.org", "allow"),
            (TOOL, "blocked.example", "deny"),
            (TOOL, "*.asked.example", "ask"),
            (TOOL, "10.0.0.0/8", "allow"),
            (TOOL, "\uff0a", "allow"),
            (TOOL, "[::1]", "deny"),
            (TOOL, "example.net", "deny"),
            (TOOL, "https://example.com/some/path", "ask"),
            (TOOL, "example.co[m]", "allow"),
            (TOOL, "*.stored.example", "deny"),
            ("bash", "ls *", "allow"),
        ]
    )
    assert decided == {
        "example.org": "allow",
        "blocked.example": "deny",
        "a.asked.example": "ask",
        "1": "deny",
        "evil.example": "ask",
        "example.net": "deny",
        "example.com": "ask",
        "a.stored.example": "deny",
    }


# -- the copy taken first ------------------------------------------------------


def test_a_failed_rewrite_leaves_the_database_at_51_with_its_copy(
    tmp_path, monkeypatch
):
    db = _at_51_with(tmp_path, OLD_SPELLINGS)

    def broken(conn):
        conn.execute(
            "UPDATE permission_rules SET pattern='half' WHERE rule_id='perm_a'"
        )
        raise RuntimeError("stopped half way")

    monkeypatch.setattr(rules, "normalise_network_rules", broken)
    with pytest.raises(MigrationError) as failed:
        get_store(db)
    assert "remains at version 51" in str(failed.value)
    backup = db.with_name(f"{db.name}.v51.bak")
    assert backup.exists()
    with sqlite3.connect(str(db)) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 51
        assert connection.execute(
            "SELECT pattern FROM permission_rules WHERE rule_id='perm_a'"
        ).fetchone() == ("Example.ORG:443",)

    monkeypatch.undo()
    store = get_store(db)
    try:
        assert store.schema_state()["version"] == SCHEMA_VERSION
        assert _network_rows(store)["perm_a"][2] == "example.org"
    finally:
        store.close()
    assert not backup.exists()
