"""Property tests for a revert's effect on project memory, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
memories are real rows in a real Store, changed through the agent's
``memory_remember``/``memory_forget`` (``host.memory``) and the Memory page's
own calls, and the revert is ``SessionDomainService.revert_apply``.

| bug class | property | fixes |
|-----------|----------|-------|
| a session's revert rewrites memory it did not change, brings back what is forgotten, or fails on a memory moved elsewhere | `test_a_revert_undoes_only_its_own_sessions_memory_changes` | c2c6314d8, e5d7b4d66, 490be9ee6 |
"""

from __future__ import annotations

import uuid

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host import memory as memory_service
from openai4s.server.session_domain import SessionDomainService
from openai4s.storage.memories import MemoryLimitError
from openai4s.store import Store

_ACTORS = ("a", "b", "person")
_STEP = st.tuples(
    st.sampled_from(_ACTORS),
    st.sampled_from(["remember", "forget", "correct", "move"]),
    st.integers(0, 5),
)


@pytest.fixture(scope="module")
def lab(tmp_path_factory):
    base = tmp_path_factory.mktemp("memory-revert")
    workspace = base / "workspace"
    workspace.mkdir()
    store = Store(base / "openai4s.db")
    service = SessionDomainService(
        store, data_dir=base, workspace=lambda _root, _branch: workspace
    )
    yield store, service
    store.close()


def _sink(store, root):
    def sink(event):
        if event.get("phase") == "begin":
            store.add_step(
                step_id=event["step_id"],
                frame_id=root,
                kind=event["kind"],
                title=event.get("title"),
                input=event.get("input"),
            )
        else:
            store.update_step(
                event["step_id"],
                status=event.get("status"),
                output=event.get("output"),
                summary=event.get("summary"),
            )

    return sink


def _rows(store, project):
    return {
        row["memory_id"]: (row.get("project_id"), row["status"], row["content"])
        for row in store.memories.candidates([project, "global"])
    }


@given(steps=st.lists(_STEP, max_size=6))
@example(steps=[("b", "remember", 0), ("person", "correct", 0)])
@example(steps=[("a", "forget", 0)])
@example(steps=[("person", "move", 1)])
def test_a_revert_undoes_only_its_own_sessions_memory_changes(lab, steps):
    """A session's revert to its checkpoint succeeds and changes no memory
    that only another session or a person changed since, nor any memory that
    is forgotten now; untouched memories stay as they are.

    Generalises: c2c6314d8, e5d7b4d66, 490be9ee6.
    """
    store, service = lab
    tag = uuid.uuid4().hex[:8]
    project = f"lab-{tag}"
    store.create_project(name=f"Lab {tag}", project_id=project)
    roots = {
        actor: store.new_frame(project_id=project, kind="turn", status="ready")
        for actor in ("a", "b")
    }
    ids = [
        store.add_memory(project_id=project, content=f"Fact {n} of {tag}.")["memory_id"]
        for n in range(3)
    ]
    checkpoint = service.create_checkpoint(roots["a"], reason="before")
    by_a: set[str] = set()
    by_others: set[str] = set()

    for number, (actor, action, pick) in enumerate(steps):
        target = ids[pick % len(ids)]
        touched = by_a if actor == "a" else by_others
        if action == "remember" and actor != "person":
            text = f"Finding {number} by {actor} in {tag}: {pick}."
            root = roots[actor]
            made = memory_service.remember(
                store,
                root,
                text,
                "facts",
                root_frame_id=root,
                on_step=_sink(store, root),
            )
            if made.get("memory_id"):
                ids.append(made["memory_id"])
                touched.add(made["memory_id"])
        elif action == "remember":
            ids.append(
                store.add_memory(project_id=project, content=f"Typed {number} {tag}.")[
                    "memory_id"
                ]
            )
            touched.add(ids[-1])
        elif action == "forget" and actor != "person":
            root = roots[actor]
            memory_service.forget(
                store, root, {"memory_id": target}, on_step=_sink(store, root)
            )
            touched.add(target)
        else:
            # The Memory page's calls; only a person corrects or moves one.
            # A call the page refuses (the memory is forgotten, or no longer
            # in this scope) changes nothing.
            page = {
                "forget": lambda: store.memories.forget(target, project),
                "correct": lambda: store.memories.update(
                    target, content=f"Corrected {number} {tag}.", project_id=project
                ),
                "move": lambda: store.memories.move(
                    target, project, to_project_id="global"
                ),
            }[action]
            try:
                page()
            except MemoryLimitError:
                pass
            by_others.add(target)

    before = _rows(store, project)
    reverted = service.revert_apply(
        roots["a"], target_checkpoint_id=checkpoint["checkpoint_id"]
    )
    after = _rows(store, project)

    assert reverted.get("ok") is True, reverted
    for memory_id, row in before.items():
        theirs = memory_id not in by_a
        if theirs or row[1] == "forgotten":
            assert after.get(memory_id) == row, (memory_id, row, after.get(memory_id))
