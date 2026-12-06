"""Property tests for edits to existing Store rows.

| bug class | property | fixes |
|---|---|---|
| an edit answered success for a row it never matched, or a miss for a no-op | `test_an_edit_reports_a_match_exactly_when_the_row_exists` | ebd7327f5, 26bff840c |
| a partial edit rewrote fields it was not given, or decoded them loosely | `test_a_specialist_edit_changes_only_the_fields_it_names` | 33e649cf2, c8ce530a1 |
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from openai4s.store import Store

_EDIT_OPS = st.lists(
    st.tuples(
        st.sampled_from(("folder", "connector")),
        st.sampled_from(("make", "drop", "edit")),
        st.integers(0, 3),
        st.sampled_from(("one", "two")),
        st.booleans(),
    ),
    max_size=14,
)


@given(ops=_EDIT_OPS)
def test_an_edit_reports_a_match_exactly_when_the_row_exists(ops):
    """A folder rename or a connector toggle answers True exactly when a row
    with that id exists -- a same-value edit included -- and the stored row
    then carries the edit, while an unknown or deleted id answers False and
    creates nothing.

    Generalises: ebd7327f5, 26bff840c.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "openai4s.db")
        store.create_project(project_id="science", name="Science")
        folder_ids: list[str] = []
        folders: dict[str, str] = {}
        connectors: dict[str, bool] = {}
        for kind, op, index, name, flag in ops:
            if kind == "folder":
                ids = [*folder_ids, "folder_unknown"]
                folder_id = ids[index % len(ids)]
                if op == "make":
                    made = store.create_folder(project_id="science", name=name)
                    folder_ids.append(made["folder_id"])
                    folders[made["folder_id"]] = name
                elif op == "drop":
                    store.delete_folder(folder_id)
                    folders.pop(folder_id, None)
                else:
                    matched = store.rename_folder(folder_id, name)
                    assert matched is (folder_id in folders)
                    if folder_id in folders:
                        folders[folder_id] = name
                listed = {
                    row["folder_id"]: row["name"]
                    for row in store.list_folders("science")
                }
                assert listed == folders
            else:
                connector_id = f"conn{index}"
                if op == "make":
                    store.upsert_connector(
                        connector_id=connector_id,
                        name=name,
                        command="true",
                        enabled=flag,
                    )
                    connectors[connector_id] = flag
                elif op == "drop":
                    store.delete_connector(connector_id)
                    connectors.pop(connector_id, None)
                else:
                    matched = store.set_connector_enabled(connector_id, flag)
                    assert matched is (connector_id in connectors)
                    if connector_id in connectors:
                        connectors[connector_id] = flag
                listed_connectors = {
                    row["connector_id"]: row["enabled"]
                    for row in store.list_connectors()
                }
                assert listed_connectors == connectors
        store.close()


_FIELDS = ("description", "system_prompt", "skill_names", "connectors", "unrestricted")
_TEXT = st.text(
    alphabet=st.characters(exclude_categories=("Cs",)), max_size=6
)
_ALLOWLIST = st.none() | st.lists(st.sampled_from(("a", "b", "c")), max_size=3)
_VALUES = {
    "description": _TEXT,
    "system_prompt": _TEXT,
    "skill_names": _ALLOWLIST,
    "connectors": _ALLOWLIST,
    "unrestricted": st.booleans(),
}


@st.composite
def _specialist_op(draw):
    op = draw(st.sampled_from(("upsert", "update", "update", "delete")))
    name = draw(st.sampled_from(("alpha", "beta")))
    if op == "upsert":
        return op, name, {field: draw(_VALUES[field]) for field in _FIELDS}
    if op == "update":
        chosen = draw(st.lists(st.sampled_from(_FIELDS), unique=True))
        fields = {field: draw(_VALUES[field]) for field in chosen}
        for field in ("description", "system_prompt"):
            if field in fields and draw(st.booleans()):
                fields[field] = None
        return op, name, fields
    return op, name, {}


def _shown(fields: dict) -> dict:
    """What a stored specialist reads back as after these fields are written."""

    shown = dict(fields)
    for field in ("description", "system_prompt"):
        if field in shown:
            shown[field] = shown[field] or ""
    if "unrestricted" in shown:
        shown["unrestricted"] = bool(shown["unrestricted"])
    return shown


@given(ops=st.lists(_specialist_op(), max_size=10))
def test_a_specialist_edit_changes_only_the_fields_it_names(ops):
    """A partial edit writes exactly the fields it names and keeps every
    other one -- a null allowlist stays null, an empty one stays empty -- an
    edit of an unknown name creates nothing, and `unrestricted` always reads
    back as a bool.

    Generalises: 33e649cf2, c8ce530a1.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "openai4s.db")
        model: dict[str, dict] = {}
        for op, name, fields in ops:
            if op == "upsert":
                store.upsert_agent(name=name, **fields)
                model[name] = _shown(fields)
            elif op == "delete":
                store.delete_agent(name)
                model.pop(name, None)
            else:
                updated = store.update_agent(name, **fields)
                if name not in model:
                    assert updated is None
                else:
                    model[name].update(_shown(fields))
                    assert updated is not None
                    assert {f: updated[f] for f in _FIELDS} == model[name]
            for agent in store._agents.list():
                assert type(agent["unrestricted"]) is bool
            stored = {
                agent["name"]: {f: agent[f] for f in _FIELDS}
                for agent in store._agents.list()
            }
            assert stored == model
        store.close()
