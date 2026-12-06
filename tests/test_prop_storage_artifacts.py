"""Property tests for artifact lookups in the Store.

| bug class | property | fixes |
|---|---|---|
| a lookup by a name or path answered for another session or project | `test_a_path_resolves_only_to_a_version_in_the_callers_scope` | 499f0c0b8 |
| a name two artifacts carry resolved to one of them | `test_a_filename_resolves_only_when_exactly_one_artifact_carries_it` | a70c50f83 |
| "written since" read the artifact row's creation, not its versions | `test_versioned_since_names_every_artifact_with_a_version_since` | 79e80a370 |
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from openai4s.store import Store

_NAMES = ("a.csv", "A.csv", "report.pdf", "résumé.png")


def _world(tmp: str) -> tuple[Store, list[tuple[str, str]]]:
    """A Store with two projects and three sessions: (project, root) each."""

    store = Store(Path(tmp) / "openai4s.db")
    store.create_project(project_id="p1", name="One")
    store.create_project(project_id="p2", name="Two")
    scopes = []
    for project in ("p1", "p1", "p2"):
        scopes.append((project, store.new_frame(project_id=project)))
    return store, scopes


def _save(store, tmp, scope, name, *, path=None, artifact_id=None):
    project, root = scope
    if path is None:
        path = str(Path(tmp) / f"{root}-{len(name)}-{name}")
        Path(path).write_text("x", "utf-8")
    return store.save_artifact(
        path=path,
        filename=name,
        content_type="text/plain",
        size_bytes=1,
        checksum="c",
        frame_id=root,
        root_frame_id=root,
        project_id=project,
        artifact_id=artifact_id,
    )


@given(
    made=st.lists(
        st.tuples(st.integers(0, 2), st.sampled_from(_NAMES)), max_size=6
    )
)
def test_a_filename_resolves_only_when_exactly_one_artifact_carries_it(made):
    """Asked by name, with or without a session, the resolver answers the one
    artifact of that exact name, and nothing when none or several carry it.

    Generalises: a70c50f83.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store, scopes = _world(tmp)
        owners: list[tuple[str, str, str]] = []
        for index, name in made:
            saved = _save(store, tmp, scopes[index], name)
            owners.append((saved["artifact_id"], scopes[index][1], name))
        for name in _NAMES:
            for root in (None, *(root for _, root in scopes)):
                carriers = [
                    aid
                    for aid, owner_root, carried in owners
                    if carried == name and (root is None or owner_root == root)
                ]
                found = store._artifacts.artifact_by_unique_filename(name, root)
                if len(carriers) == 1:
                    assert found is not None and found["artifact_id"] == carriers[0]
                else:
                    assert found is None, (name, root, carriers)
        store.close()


@given(
    saves=st.lists(
        st.tuples(
            st.integers(0, 2),  # session
            st.integers(-1, 3),  # -1: a new artifact, else a new version of one
            st.integers(0, 5),  # the clock, in ms; ties on purpose
        ),
        max_size=8,
    ),
    since=st.integers(0, 6),
)
def test_versioned_since_names_every_artifact_with_a_version_since(saves, since):
    """The artifacts a session wrote at or after a time are exactly those with
    a version at or after it, a file only rewritten then included.

    Generalises: 79e80a370.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store, scopes = _world(tmp)
        made: list[tuple[str, int]] = []  # (artifact_id, session)
        versions: list[tuple[str, int, int]] = []  # (artifact_id, session, ms)
        for session, target, ms in saves:
            store._artifacts._clock_ms = lambda ms=ms: ms
            own = [aid for aid, owner in made if owner == session]
            artifact_id = own[target % len(own)] if own and target >= 0 else None
            saved = _save(
                store, tmp, scopes[session], "f.csv", artifact_id=artifact_id
            )
            if artifact_id is None:
                made.append((saved["artifact_id"], session))
            versions.append((saved["artifact_id"], session, ms))
        for session, (_project, root) in enumerate(scopes):
            expected = {aid for aid, owner, ms in versions if owner == session and ms >= since}
            assert store.artifact_ids_versioned_since(root, since) == expected
        store.close()


@given(
    saves=st.lists(
        st.tuples(st.integers(0, 2), st.integers(0, 2)),
        max_size=6,
    ),
    asked=st.tuples(st.integers(0, 2), st.integers(0, 2)),
)
def test_a_path_resolves_only_to_a_version_in_the_callers_scope(saves, asked):
    """A path resolves to a version of the caller's own session and project,
    or to nothing -- never to another session's version of the same path or
    the same file -- and an in-scope version saved at that path is found.

    Generalises: 499f0c0b8.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store, scopes = _world(tmp)
        paths = []
        for i in range(3):
            path = Path(tmp) / f"shared-{i}.csv"
            path.write_text(f"{i}", "utf-8")
            paths.append(str(path))
        owner_of: dict[str, tuple[str, str]] = {}
        exact: set[tuple[int, int]] = set()
        for session, path_index in saves:
            saved = _save(
                store,
                tmp,
                scopes[session],
                "data.csv",
                path=paths[path_index],
            )
            owner_of[saved["version_id"]] = scopes[session]
            exact.add((session, path_index))
        session, path_index = asked
        project, root = scopes[session]
        found = store.version_for_path(
            paths[path_index], root_frame_id=root, project_id=project
        )
        if found is not None:
            assert owner_of.get(found) == (project, root)
        if (session, path_index) in exact:
            assert found is not None
        store.close()
