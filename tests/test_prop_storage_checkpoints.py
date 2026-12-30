"""Property tests for the state of a checkpoint, stored as the difference from another.

What a checkpoint holds decides which variables, files, permission rules and switches
a restore, a revert or a change of branch brings back. So it has to be read exactly as
it was given, whatever it was built on, and a change must not reach the state that it
was made from, since other checkpoints are read from the same one.
"""

from __future__ import annotations

import contextlib
import copy
import json
import sqlite3
import threading

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.storage import checkpoint_deltas
from openai4s.storage.checkpoint_deltas import STATE_COLUMNS, applied, difference
from openai4s.storage.snapshots import SessionSnapshotRepository

#: Few of them, so that two values have much in common. The words are those that the
#: stored form uses itself, and ``1``, ``1.0`` and ``true`` are equal in Python.
_words = st.sampled_from(["set", "keys", "drop", "items", "new", "a", "", "é\u2028"])
_scalars = st.one_of(
    st.sampled_from([None, True, False, 0, 1, 1.0, -1, 10**20]), _words
)
_values = st.recursive(
    _scalars,
    lambda inner: st.one_of(
        st.lists(inner, max_size=8), st.dictionaries(_words, inner, max_size=5)
    ),
    max_leaves=25,
)


def _text(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@st.composite
def _near(draw, value):
    """``value`` with a few places changed. A list stays a list, an object an object."""

    value = copy.deepcopy(value)
    for _ in range(draw(st.integers(min_value=1, max_value=3))):
        _edit(draw, value)
    return value


def _edit(draw, value) -> None:
    places = list(range(len(value))) if type(value) is list else sorted(value)
    what = draw(st.sampled_from(["add", "remove", "inside", "repeat"]))
    if places and what in ("inside", "remove"):
        place = draw(st.sampled_from(places))
        if what == "remove":
            del value[place]
        elif type(value[place]) in (list, dict):
            _edit(draw, value[place])
        else:
            value[place] = draw(_values)
    elif type(value) is dict:
        value[draw(_words)] = draw(_values)
    else:
        at, start, end = (
            draw(st.integers(min_value=0, max_value=len(value))) for _ in range(3)
        )
        value[at:at] = value[start:end] if what == "repeat" else [draw(_values)]


_containers = st.one_of(
    st.lists(_values, max_size=8), st.dictionaries(_words, _values, max_size=5)
)
_pairs = st.one_of(
    st.tuples(_values, _values),
    _containers.flatmap(lambda value: st.tuples(st.just(value), _near(value))),
)


# Python calls these equal, and JSON does not.
@example(pair=(1, True))
@example(pair=({"a": 0, "b": 1}, {"a": False, "b": 1.0}))
@example(pair=([1, 1.0, True, 0], [True, 1, False, 1.0]))
@given(pair=_pairs)
def test_a_change_leads_to_the_value_and_leaves_its_base_alone(pair):
    base, value = pair
    before = copy.deepcopy(base)
    change = difference(base, value)

    assert (change is None) == (_text(base) == _text(value))
    assert _text(applied(base, json.loads(_text(change)))) == _text(value)
    assert _text(base) == _text(before)


@st.composite
def _histories(draw):
    """The states of a session: each is the one before it, or an earlier one, changed.

    With each comes how many checkpoints a revert went back for it, if it was one.
    """

    state = {column: draw(st.dictionaries(_words, _values)) for column in STATE_COLUMNS}
    state["artifact_versions"] = draw(st.lists(_values, max_size=6))
    # What makes a whole state large, as the start-up code of the kernels does.
    state["generation_refs"]["a"] = "a hook " * 300
    history = [(state, None)]
    for _ in range(draw(st.integers(min_value=0, max_value=9))):
        back = draw(st.none() | st.integers(min_value=1, max_value=len(history)))
        column = draw(st.sampled_from(STATE_COLUMNS))
        state = dict(history[-(back or 1)][0])
        state[column] = draw(_near(state[column]))
        history.append((state, back))
    return history


@given(history=_histories(), rows_are_cheap=st.booleans())
def test_every_checkpoint_is_read_as_it_was_given(history, rows_are_cheap):
    """In the order of the keys too, whatever was read before, and after a restart."""

    with contextlib.closing(sqlite3.connect(":memory:")) as connection:
        connection.row_factory = sqlite3.Row
        repository = _repository(connection)
        if rows_are_cheap:  # else every few of these small states is stored whole
            repository._states = _Cheap(connection, threading.RLock())
        given_states: dict[str, str] = {}
        for state, back in history:
            target = list(given_states)[-back] if back else None
            made = repository.create_checkpoint(
                root_frame_id="root",
                reason="cell",
                workspace_tree_id=None,
                metadata={"reverted_to": target} if target else {},
                **state,
            )
            given_states[made["checkpoint_id"]] = json.dumps(json.loads(_text(state)))
            assert _state(made) == given_states[made["checkpoint_id"]]
        for reader in (repository, _repository(connection)):
            for checkpoint_id in [*reversed(given_states), *given_states]:
                read = reader.get_checkpoint(checkpoint_id)
                assert _state(read) == given_states[checkpoint_id]
            listed = reader.list_checkpoints("root")
            assert {item["checkpoint_id"]: _state(item) for item in listed} == (
                given_states
            )


def _repository(connection) -> SessionSnapshotRepository:
    return SessionSnapshotRepository(connection, threading.RLock(), clock_ms=lambda: 1)


class _Cheap(checkpoint_deltas.CheckpointStates):
    _ROW_COST = 1


def _state(checkpoint) -> str:
    return json.dumps({column: checkpoint[column] for column in sorted(STATE_COLUMNS)})
