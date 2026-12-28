"""A session follows the switches of Settings, on each of its branches.

A Skill or a specialist is on or off in Settings, for a project, or for one session in
the session's own options. A checkpoint records all of these. Opening a branch brings
none of them back, because they do not belong to the branch. A revert brings back what
was set for the session itself, and Settings stay in force.

An older release copied every recorded value into the session. Migration 54 removes the
copies. A revert to a checkpoint that has some leaves them out, and so does an import.
"""

from __future__ import annotations

import sqlite3

import pytest

from openai4s.store import Store
from tests import test_branch_switch_keeps_session as branch_switch

PROJECT = branch_switch.PROJECT
SKILL = "plate-notes"
daemon = branch_switch.daemon


#: Who has set a switch, as every release has noted it.
SKILLS_PAGE = {
    "directory": "x",
    "origin": "user",
    "sidecar_sha256": None,
    "version": None,
}
SPECIALISTS_PAGE = {"source": "web"}
MENU = {"source": "session_menu"}


def _put(store, session_id, kind, name, on, metadata):
    store.set_capability_enabled(
        kind, name, on, scope="session", scope_id=session_id, metadata=metadata
    )


@pytest.fixture
def session(daemon):
    """A session, and a Skill whose switch in Settings has been used."""

    daemon.ok(
        "POST",
        "/skills",
        {"name": SKILL, "description": "How a plate is read", "body": "At 450 nm."},
    )
    _settings(daemon, True)
    return daemon


def _settings(session, on):
    session.ok("PUT", f"/skills/catalog/{SKILL}/enabled", {"enabled": on})


def _options(session, **specialists):
    """What the menu with the options of the session does."""

    url = f"/frames/{session.frame_id}/review-settings"
    answer = session.ok("PATCH", url, {"specialists": specialists})
    shown = {row["name"]: row["enabled"] for row in answer["specialists"]}
    assert {name: shown[name] for name in specialists} == specialists


def _own(store, session_id, scope="session"):
    """What is set for the session, whatever Settings say."""

    rows = store.list_explicit_capability_states(scope=scope, scope_id=session_id)
    return {row["name"]: row["enabled"] for row in rows}


def _follows_settings(session):
    """Whether the agent of the session has the Skill when Settings say so."""

    seen = []
    for on in (False, True):
        _settings(session, on)
        state = session.store.capability_state(
            project_id=PROJECT, session_id=session.frame_id
        )
        seen.append(state.is_enabled("skill", SKILL))
    return seen == [False, True]


def test_opening_a_branch_leaves_every_switch_alone(session):
    branch = session.fork()
    _options(session, PLAN=False)
    for opened in (branch, session.frame_id):
        code, body = session.open(opened)
        assert code == 200, body
        assert body["dimensions"]["capabilities"] == {
            "applied": False,
            "session_override_count": 1,
        }
        assert _own(session.store, session.frame_id) == {"PLAN": False}
        assert _follows_settings(session)


def test_a_switch_in_settings_is_no_change_of_a_branch(session):
    """The list of checkpoints has an end. These would push out the person's own."""

    def checkpoints():
        rows = session.store.list_session_checkpoints(session.frame_id, limit=1000)
        return {row["checkpoint_id"]: row["reason"] for row in rows}

    branch = session.fork()
    branch_switch._there_and_back(session, branch)
    before = checkpoints()
    _settings(session, False)
    branch_switch._there_and_back(session, branch)
    assert checkpoints() == before


def _changes(preview):
    """The switches that the preview of a revert names, before and after it."""

    states = preview["capabilities"]["changed"].get("states") or {}
    assert preview["capabilities"]["has_changes"] is bool(states)
    return {
        when: {row["name"]: row["enabled"] for row in rows}
        for when, rows in states.items()
    }


def _would_change(session, target):
    answer = session.ok(
        "POST",
        f"/frames/{session.frame_id}/branches/revert-preview",
        {"branch_id": session.frame_id, "target_checkpoint_id": target},
    )
    return _changes(answer["preview"])


def test_a_revert_brings_back_what_was_set_for_the_session(session):
    def others():
        return [
            _own(session.store, "another session"),
            _own(session.store, PROJECT, "project"),
        ]

    _put(session.store, "another session", "specialist", "PLAN", True, MENU)
    session.store.set_capability_enabled(
        "specialist", "EXPLORE", False, scope="project", scope_id=PROJECT
    )
    not_this_session = others()
    _options(session, PLAN=False, GENERAL=False)
    target = session.checkpoint()
    _settings(session, False)
    # Used since, and as it was: no change either.
    _options(session, PLAN=True, GENERAL=False)
    _options(session, PLAN=False)
    session.checkpoint()
    assert _would_change(session, target) == {}
    _options(session, PLAN=True, SCIENTIST=False)
    session.checkpoint()
    assert _would_change(session, target) == {
        "from": {"PLAN": True, "SCIENTIST": False},
        "to": {"PLAN": False},
    }

    reverted = branch_switch._revert(session, target)
    assert reverted["ok"] is True, reverted
    assert reverted["projection"]["capabilities"] == {
        "applied": True,
        "session_override_count": 2,
    }
    assert _own(session.store, session.frame_id) == {"PLAN": False, "GENERAL": False}
    assert others() == not_this_session == [{"PLAN": True}, {"EXPLORE": False}]
    assert _follows_settings(session)

    undone = branch_switch._undo(session, reverted["checkpoint"]["checkpoint_id"])
    assert undone["ok"] is True, undone
    assert _own(session.store, session.frame_id) == {
        "PLAN": True,
        "SCIENTIST": False,
        "GENERAL": False,
    }
    assert others() == not_this_session
    assert _follows_settings(session)


def test_the_answer_to_an_undo_names_the_switches_too(daemon):
    # Not with `session`: its Skill would put text where the recorded contract of this
    # route has only seen null.
    _options(daemon, PLAN=False)
    target = daemon.checkpoint()
    _options(daemon, PLAN=True)
    daemon.checkpoint()
    reverted = branch_switch._revert(daemon, target)
    undone = daemon.ok(
        "POST",
        f"/frames/{daemon.frame_id}/revert/undo",
        {
            "branch_id": daemon.frame_id,
            "revert_checkpoint_id": reverted["checkpoint"]["checkpoint_id"],
        },
    )
    assert _changes(undone["operation"]["preview"]) == {
        "from": {"PLAN": False},
        "to": {"PLAN": True},
    }


# What an older release left behind ----------------------------------------------


def _leave_copies(session):
    """What opening a checkpoint did with the values it had recorded."""

    _put(session.store, session.frame_id, "skill", SKILL, True, SKILLS_PAGE)
    _put(session.store, session.frame_id, "specialist", "SCOUT", 0, SPECIALISTS_PAGE)


def test_a_revert_leaves_out_the_copies_in_an_older_checkpoint(session):
    _options(session, PLAN=False)
    _leave_copies(session)
    target = session.checkpoint()
    _options(session, PLAN=True)
    session.checkpoint()
    assert _would_change(session, target)["to"] == {"PLAN": False}

    assert branch_switch._revert(session, target)["ok"] is True
    assert _own(session.store, session.frame_id) == {"PLAN": False}
    assert _follows_settings(session)


def test_an_upgrade_removes_the_copies_and_nothing_else(tmp_path):
    path = tmp_path / "openai4s.db"
    store = Store(path)
    store.set_capability_enabled("skill", SKILL, False, metadata=SKILLS_PAGE)
    store.set_capability_enabled("specialist", "PLAN", False, metadata=SPECIALISTS_PAGE)
    imported = {"imported": True, "imported_requested_enabled": True}
    for row in [
        ("one", "skill", SKILL, True, SKILLS_PAGE),
        ("one", "specialist", "PLAN", True, SPECIALISTS_PAGE),
        ("one", "specialist", "SCOUT", False, MENU),
        # The package of an older release had copies as well.
        ("two", "skill", SKILL, False, {**SKILLS_PAGE, **imported}),
        ("two", "specialist", "PLAN", False, {**SPECIALISTS_PAGE, **imported}),
        ("two", "specialist", "SCOUT", False, {**MENU, **imported}),
        ("three", "skill", "says nothing", False, None),
        ("three", "skill", "is damaged", False, None),
    ]:
        _put(store, *row)

    def switches(store):
        rows = store.list_explicit_capability_states()
        return {(row["scope_id"], row["name"]): row["enabled"] for row in rows}

    before = switches(store)
    store.close()
    with sqlite3.connect(path) as conn:
        conn.execute(
            "UPDATE capability_states SET metadata='null' WHERE name='is damaged'"
        )
        conn.execute("DELETE FROM schema_migrations WHERE version>53")
        conn.execute("PRAGMA user_version=53")

    store = Store(path)
    try:
        copies = {(one, name) for one in ("one", "two") for name in (SKILL, "PLAN")}
        assert copies < before.keys()
        assert switches(store) == {
            key: on for key, on in before.items() if key not in copies
        }
    finally:
        store.close()


# A session from a package -------------------------------------------------------
def _import(session):
    """Export the session, and go on with what an import makes of it."""

    domain = session.runner.session_domain
    imported = domain.session_import(domain.session_export(session.frame_id)["data"])
    session.frame_id = imported["root_frame_id"]
    return imported


def test_an_imported_session_has_the_settings_of_the_package(session):
    """As they were at the export, but what was on is off until a person allows it."""

    session.open(session.fork())
    _options(session, PLAN=True, SCOUT=False)
    session.store.set_capability_enabled(
        "skill", SKILL, True, scope="project", scope_id=PROJECT, metadata=SKILLS_PAGE
    )
    session.store.set_permission_rule(
        scope="conversation", scope_id=session.frame_id, tool="bash", decision="deny"
    )
    imported = _import(session)

    assert imported["active_branch_id"] != session.frame_id
    own = _own(session.store, session.frame_id)
    assert own == {"PLAN": False, "SCOUT": False, "EXPLORE": False}
    assert _own(session.store, imported["project_id"], "project") == {SKILL: False}
    assert session.rules() == [("bash", "*", "deny")]


def test_an_imported_session_gets_no_copies_and_stays_off_after_a_revert(session):
    _options(session, PLAN=True)
    _leave_copies(session)
    session.checkpoint()
    _import(session)
    assert _own(session.store, session.frame_id) == {"PLAN": False}

    session.runner.execute_recovery_action(
        session.frame_id,
        session.store.get_frame(session.frame_id)["project_id"],
        "restart_fresh",
        confirmed=True,
    )
    [target] = [
        row["checkpoint_id"]
        for row in session.store.list_session_checkpoints(session.frame_id)
        if row["reason"] == "manual"
    ]
    _options(session, PLAN=True)
    assert branch_switch._revert(session, target)["ok"] is True
    assert _own(session.store, session.frame_id) == {"PLAN": False}
