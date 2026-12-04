"""R9-IMP-1: a deny in an imported session is not cut down to an ask.

A session package carries the permission rules of its session and project.
An import writes them one after another through the Store, an allow as an
ask (an imported grant is not trusted). The Store keeps a network rule under
the host it names, so two rows of a package can be one rule here:
``*.example.org`` and ``*.example.org:443``, which a build that kept a rule
as it was typed held as two. The row written later gave the rule its
decision. So a package with a deny of ``*.example.org`` followed by an allow
of ``*.example.org:443`` was imported as one rule that asks: the deny was
gone, and whoever opened the session was asked about a host its owner had
closed.

Now the denies of a package are written last, so a deny is what a rule ends
as wherever one of the rows stored under its text is a deny.

Offline: nothing here is looked up or dialled.
"""

from __future__ import annotations

import json

import pytest

from tests import test_session_package as pkg

NETWORK = "request_network_access"

#: ``tool, the two rows as (pattern, decision), the text they are stored
#: under, a target the rule decides``.
ONE_RULE_HERE = {
    "a_port_beside_the_glob": (
        NETWORK,
        [("*.example.org", "deny"), ("*.example.org:443", "allow")],
        "*.example.org",
        "a.example.org",
    ),
    "a_url_beside_the_host": (
        NETWORK,
        [("example.org", "deny"), ("https://Example.ORG/x", "ask")],
        "example.org",
        "example.org",
    ),
    "capitals_beside_the_host": (
        NETWORK,
        [("example.org", "deny"), ("Example.ORG", "allow")],
        "example.org",
        "example.org",
    ),
    # Read as a deny where it is written (`_import_permission_decision`),
    # so it is one where the rows are put in order.
    "a_deny_in_capitals": (
        NETWORK,
        [("example.org", "DENY"), ("example.org:443", "allow")],
        "example.org",
        "example.org",
    ),
    "the_same_text_twice": (
        "bash",
        [("rm *", "deny"), ("rm *", "allow")],
        "rm *",
        "rm -rf x",
    ),
}


def _imported(tmp_path, scope: str, tool: str, rows: list[tuple[str, str]]):
    """Import the fixture session with ``rows`` as its rules of ``scope``;
    the Store, and the rules and the ids they were imported under."""

    store, domain, _project, root, _artifact, _checkpoint, _workspace = pkg._source(
        tmp_path
    )
    files = pkg._unpack(domain.session_export(root)["data"])
    permissions = json.loads(files["permissions.json"])
    template = dict(permissions["conversation"][0])
    written = []
    for number, (pattern, decision) in enumerate(rows):
        row = dict(template)
        row.update(
            rule_id=f"perm_imp_{number}",
            scope=scope,
            tool=tool,
            pattern=pattern,
            decision=decision,
        )
        written.append(row)
    permissions["conversation"] = written if scope == "conversation" else []
    permissions["project"] = written if scope == "project" else []
    files["permissions.json"] = pkg._canonical(permissions)

    imported = domain.session_import(pkg._repack(files))

    new_root = imported["root_frame_id"]
    new_project = store.get_frame(new_root)["project_id"]
    scope_id = new_root if scope == "conversation" else new_project
    rules = [
        (rule["pattern"], rule["decision"])
        for rule in store.get_permission_rules(scope=scope, scope_id=scope_id)
        if rule["tool"] == tool
    ]
    return store, rules, new_root, new_project


@pytest.mark.parametrize("scope", ["conversation", "project"])
@pytest.mark.parametrize("deny_first", [True, False])
@pytest.mark.parametrize("case", list(ONE_RULE_HERE))
def test_a_deny_stands_whichever_row_comes_first(tmp_path, case, deny_first, scope):
    tool, rows, stored_as, target = ONE_RULE_HERE[case]
    store, rules, new_root, new_project = _imported(
        tmp_path, scope, tool, rows if deny_first else rows[::-1]
    )
    try:
        assert rules == [(stored_as, "deny")]
        assert (
            store.resolve_permission(
                root_frame_id=new_root,
                project_id=new_project,
                tool=tool,
                pattern_input=target,
            )
            == "deny"
        )
    finally:
        store.close()


def test_rules_stored_under_texts_of_their_own_are_imported_as_before(tmp_path):
    """Each under its text: a deny as a deny, an ask as an ask, and an allow
    as an ask."""

    store, rules, _root, _project = _imported(
        tmp_path,
        "conversation",
        NETWORK,
        [
            ("closed.example", "deny"),
            ("asked.example", "ask"),
            ("opened.example", "allow"),
        ],
    )
    try:
        assert sorted(rules) == [
            ("asked.example", "ask"),
            ("closed.example", "deny"),
            ("opened.example", "ask"),
        ]
    finally:
        store.close()
