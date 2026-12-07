"""Property tests for figure-review pins and their admission, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
pins are real rows in a real Store, moved by the calls the follow-up route
makes: ``reserve_with_admission``, ``finalize_annotations_sent``,
``release_annotations`` and a review's ``update_annotation``.

| bug class | property | fixes |
|-----------|----------|-------|
| a pin is quoted into two messages or one already sent re-enters a prompt, a send consumes other pins than it quoted, or a later write rewrites what a turn did | `test_a_pin_is_admitted_into_exactly_one_message` | 103a7e304, 17b6c3eef |
"""

from __future__ import annotations

import json
import uuid

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.store import get_store

_PINS = 6  # three in each of two sessions
_RESERVATIONS = ("r0", "r1", "r2")
_STEP = st.one_of(
    st.tuples(
        st.just("reserve"),
        st.sampled_from(_RESERVATIONS),
        st.sampled_from([0, 1]),
        st.lists(st.integers(0, _PINS - 1), max_size=4),
    ),
    st.tuples(
        st.just("finalize"),
        st.sampled_from(_RESERVATIONS),
        st.sampled_from([0, 1, None]),
        st.sampled_from(["quoted", "fewer", "none"]),
    ),
    st.tuples(
        st.just("release"),
        st.sampled_from(_RESERVATIONS),
        st.sampled_from([0, 1, None]),
        st.just(None),
    ),
    st.tuples(
        st.just("advance"),
        st.sampled_from(_RESERVATIONS),
        st.sampled_from([0, 1]),
        st.sampled_from(["pending", "reserved", "sent", "released"]),
    ),
    st.tuples(
        st.just("review"),
        st.integers(0, _PINS - 1),
        st.sampled_from(["open", "sent", "resolved", "dismissed"]),
        st.just(None),
    ),
)


@pytest.fixture(scope="module")
def config(tmp_path_factory):
    base = tmp_path_factory.mktemp("annotations")
    (base / "skills").mkdir()
    return Config(data_dir=base / "data", skills_dir=base / "skills")


def _pins(store, ids):
    return {pin: store.get_annotation(pin) for pin in ids}


@given(steps=st.lists(_STEP, min_size=1, max_size=10))
@example(
    steps=[
        ("reserve", "r0", 0, [0, 1]),
        ("finalize", "r0", 0, "quoted"),
        ("reserve", "r1", 0, [0, 1, 2]),
    ]
)
@example(
    steps=[
        ("reserve", "r0", 0, [0, 1]),
        ("finalize", "r0", 0, "fewer"),
    ]
)
@example(steps=[("reserve", "r0", 0, [0, 0, 3])])
@example(
    steps=[
        ("reserve", "r0", 0, [0]),
        ("finalize", "r0", 0, "quoted"),
        ("advance", "r0", 0, "pending"),
    ]
)
def test_a_pin_is_admitted_into_exactly_one_message(config, steps):
    """Whatever the follow-up route and a review do to a session's pins, in
    any order: a reservation claims exactly the named pins of its own session
    that are open, each once, and no pin another reservation holds; a send
    consumes exactly the pins it quoted or none; a pin is ``reserved`` exactly
    while a reservation holds it; a pin once sent is never claimed again; and
    an admission recorded as sent or released stays so.

    Generalises: 103a7e304, 17b6c3eef.
    """
    store = get_store(config.db_path)
    frames = [store.new_frame(kind="turn", project_id="science") for _ in range(2)]
    pins = [
        store.add_annotation(
            root_frame_id=frames[index // 3],
            artifact_id="fig-1",
            artifact_name="fig.png",
            rel_x=0.1 * index,
            rel_y=0.5,
            body=f"pin {index}",
        )["annotation_id"]
        for index in range(_PINS)
    ]
    tag = uuid.uuid4().hex[:10]
    quoted: dict[str, list[str]] = {}
    ever_sent: set[str] = set()
    final: dict[str, str] = {}

    for kind, reservation, frame, detail in steps:
        reservation_id = f"{tag}-{reservation}"
        before = _pins(store, pins)
        if kind == "reserve":
            named = [pins[i] for i in detail]
            fresh = store.get_admission(reservation_id)
            ok, claimed = store.reserve_with_admission(
                reservation_id=reservation_id,
                root_frame_id=frames[frame],
                annotation_ids=named,
            )
            got = [row["annotation_id"] for row in claimed]
            assert len(got) == len(set(got)), f"a pin claimed twice: {got}"
            if ok:
                assert fresh is None
                expected = {
                    pin
                    for pin in named
                    if before[pin]["root_frame_id"] == frames[frame]
                    and before[pin]["status"] == "open"
                }
                assert set(got) == expected, (sorted(got), sorted(expected))
                quoted[reservation] = got
        elif kind == "finalize":
            root = frames[frame] if frame is not None else None
            held = [p for p in pins if before[p]["reservation_id"] == reservation_id]
            told = quoted.get(reservation, [])
            if detail == "fewer":
                told = told[:-1]
            sent = store.finalize_annotations_sent(
                reservation_id,
                expected_ids=None if detail == "none" else told,
                root_frame_id=root,
            )
            moved = {
                p
                for p in pins
                if before[p]["status"] == "reserved"
                and (store.get_annotation(p) or {}).get("status") == "sent"
            }
            ledger = store.get_admission(reservation_id)
            if (
                detail == "quoted"
                and held
                and set(held) == set(told)
                and ledger is not None
                and root in (None, ledger["root_frame_id"])
            ):
                assert sent, "a send of exactly the held, quoted pins was refused"
            if sent:
                assert moved == set(held), (sorted(moved), sorted(held))
                if detail != "none":
                    assert moved == set(told), "a send consumed pins it did not quote"
                ever_sent |= moved
            else:
                assert _pins(store, pins) == before, "a refused send moved pins"
        elif kind == "release":
            root = frames[frame] if frame is not None else None
            store.release_annotations(reservation_id, root_frame_id=root)
        elif kind == "advance":
            store.update_admission(
                reservation_id, root_frame_id=frames[frame], state=detail
            )
        else:
            edited = store.update_annotation(pins[reservation], status=frame)
            if edited is not None and frame == "sent":
                ever_sent.add(pins[reservation])
            elif edited is not None and frame == "open":
                # The user put it back in the composer: it may go out again.
                ever_sent.discard(pins[reservation])

        after = _pins(store, pins)
        for pin, row in after.items():
            assert (row["status"] == "reserved") == bool(row["reservation_id"]), row
            if row["reservation_id"]:
                ledger = store.get_admission(
                    row["reservation_id"], root_frame_id=row["root_frame_id"]
                )
                assert ledger is not None, f"{pin} held by no admission"
                named = ledger["annotation_ids"]
                if isinstance(named, str):
                    named = json.loads(named)
                assert pin in named, (pin, ledger)
            if pin in ever_sent:
                assert row["status"] != "reserved", f"a sent pin was claimed: {pin}"
        # What a turn did is final: a sent or released admission stays so.
        for name in _RESERVATIONS:
            ledger = store.get_admission(f"{tag}-{name}")
            if ledger is None:
                continue
            if name in final:
                assert ledger["state"] == final[name], (name, ledger["state"])
            elif ledger["state"] in ("sent", "released"):
                final[name] = ledger["state"]
