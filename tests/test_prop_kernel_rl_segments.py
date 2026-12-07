"""Property tests for the RL segment Host calls, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
calls are the Host's own (``host.rl_segment_start``, ``_observe`` and
``_close`` as a Cell makes them) against a real Store.

| bug class | property | fixes |
|-----------|----------|-------|
| a sequence of segment calls leaves a trajectory that names what is not there, a second segment of an episode refused, a refused call that wrote, or the shared connection left in a transaction | `test_segment_calls_keep_one_well_formed_trajectory` | 5be00e00b, 43d32bca5 |
| a start refused for its parent leaves its episode behind | `test_a_refused_segment_start_writes_no_episode` (strict xfail, open) | rule of 43d32bca5 |
"""

from __future__ import annotations

import uuid

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.host_dispatch import build_dispatcher
from openai4s.store import get_store

_EPISODES = (None, "ep-a", "ep-b")
_REFS = (0, 1, 2, "bogus")
_STEP = st.one_of(
    st.tuples(
        st.just("start"),
        st.sampled_from(_EPISODES),
        st.sampled_from((None, *_REFS)),
        st.just(None),
    ),
    st.tuples(
        st.just("observe"),
        st.sampled_from(_EPISODES),
        st.sampled_from(_REFS),
        st.just(None),
    ),
    st.tuples(
        st.just("close"),
        st.sampled_from(_EPISODES),
        st.sampled_from(_REFS),
        st.sampled_from([None, "completed", "failed", "open"]),
    ),
)


@pytest.fixture(scope="module")
def cfg(tmp_path_factory):
    base = tmp_path_factory.mktemp("rl-segments")
    (base / "skills").mkdir()
    return Config(data_dir=base / "data", skills_dir=base / "skills")


def _rows(store) -> dict[str, list[tuple]]:
    connection = store.rl._connection
    with store.rl._lock:
        return {
            table: [
                tuple(row)
                for row in connection.execute(f"SELECT * FROM {table} ORDER BY 1")
            ]
            for table in ("rl_episodes", "rl_segments", "rl_execution_events")
        }


def _well_formed(store) -> None:
    with store.rl._lock:
        episodes = [
            row[0]
            for row in store.rl._connection.execute(
                "SELECT episode_id FROM rl_episodes"
            )
        ]
        orphans = store.rl._connection.execute(
            "SELECT segment_id FROM rl_segments WHERE episode_id NOT IN "
            "(SELECT episode_id FROM rl_episodes)"
        ).fetchall()
    assert not orphans, f"segments of no stored episode: {orphans}"
    for episode_id in episodes:
        trajectory = store.rl.load_trajectory(episode_id)
        segments = {s.segment_id: s for s in trajectory.segments}
        for segment in segments.values():
            assert segment.parent_segment_id in (None, *segments), segment
            assert segment.parent_segment_id != segment.segment_id, segment
        for event in trajectory.execution_events:
            if event.segment_id is not None:
                assert event.segment_id in segments, event


@given(steps=st.lists(_STEP, min_size=1, max_size=8))
@example(
    steps=[
        ("start", "ep-a", None, None),
        ("close", "ep-a", 0, None),
        ("start", "ep-a", None, None),
    ]
)
@example(steps=[("start", "ep-a", None, None), ("close", "ep-a", 0, "open")])
@example(
    steps=[
        ("start", "ep-a", None, None),
        ("close", "ep-a", 0, None),
        ("start", "ep-b", 0, None),
    ]
)
def test_segment_calls_keep_one_well_formed_trajectory(cfg, steps):
    """Whatever segment calls a Cell makes, in any order: each call is either
    answered or refused with nothing written and no transaction left open;
    the stored trajectory names only segments and episodes that are stored,
    each parent in its child's episode; a close answered leaves its segment
    closed with the status asked for; and a plain start in an episode the
    call may name is answered however many segments that episode has had.

    Generalises: 5be00e00b, 43d32bca5.
    """
    store = get_store(cfg.db_path)
    frame = store.new_frame(kind="turn", project_id="science")
    dispatcher = build_dispatcher(cfg, frame_id=frame)
    tag = uuid.uuid4().hex[:8]
    opened: list[str] = []

    for kind, episode, ref, status in steps:
        spec: dict = {}
        if episode is not None:
            spec["episode_id"] = f"{tag}-{episode}"
        if ref == "bogus" or (ref is not None and not opened):
            target = "seg-bogus"
        elif ref is not None:
            target = opened[ref % len(opened)]
        else:
            target = None
        bound = dispatcher._current_rl_context().get("episode_id")
        before = _rows(store)
        if kind == "start":
            if target is not None:
                spec["parent_segment_id"] = target
            call = dispatcher._m_rl_segment_start
        elif kind == "observe":
            spec.update(segment_id=target, value=1)
            call = dispatcher._m_rl_segment_observe
        else:
            spec["segment_id"] = target
            if status is not None:
                spec["status"] = status
            call = dispatcher._m_rl_segment_close
        try:
            answer = call(spec)
        except (ValueError, KeyError, TypeError) as error:
            # Raised out of the Host call: the Cell sees a refusal.
            answer = {"error": str(error)}

        assert not store.rl._connection.in_transaction, (kind, answer)
        if "error" in answer:
            after = _rows(store)
            if kind == "start":
                # A refused start can leave its episode behind: an open
                # finding, pinned by the strict xfail below.
                after["rl_episodes"] = before["rl_episodes"]
            assert after == before, f"a refused {kind} wrote: {answer}"
        elif kind == "start":
            opened.append(answer["segment_id"])
        elif kind == "close":
            closed = store.rl.get_segment(target)
            assert closed is not None and closed.status == (status or "completed")
        _well_formed(store)
        if (
            kind == "start"
            and target is None
            and (bound is None or spec.get("episode_id") in (None, bound))
        ):
            assert "error" not in answer, f"a plain start was refused: {answer}"


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open: HostSegments.start stores the episode before it judges the "
        "parent, so a start refused for its parent leaves an episode row "
        "with no segment (43d32bca5 judged the parent first)"
    ),
)
@given(
    parent=st.sampled_from(["unknown", "closed", "other_episode"]),
    fresh=st.sampled_from(["ep-new", None]),
)
@example(parent="closed", fresh="ep-new")
def test_a_refused_segment_start_writes_no_episode(cfg, parent, fresh):
    """A segment start refused for its parent stores nothing: no segment, and
    no episode for one that was not there.

    Open on today's code; 43d32bca5 judged the parent before the episode.
    """
    store = get_store(cfg.db_path)
    frame = store.new_frame(kind="turn", project_id="science")
    dispatcher = build_dispatcher(cfg, frame_id=frame)
    tag = uuid.uuid4().hex[:8]
    first = dispatcher._m_rl_segment_start({"episode_id": f"{tag}-ep-a"})
    if parent == "closed":
        dispatcher._m_rl_segment_close(
            {"episode_id": f"{tag}-ep-a", "segment_id": first["segment_id"]}
        )
        named = first["segment_id"]
    elif parent == "unknown":
        dispatcher._m_rl_segment_close(
            {"episode_id": f"{tag}-ep-a", "segment_id": first["segment_id"]}
        )
        named = "seg-missing"
    else:
        dispatcher._m_rl_segment_close(
            {"episode_id": f"{tag}-ep-a", "segment_id": first["segment_id"]}
        )
        other = dispatcher._m_rl_segment_start({"episode_id": f"{tag}-ep-b"})
        dispatcher._m_rl_segment_close(
            {"episode_id": f"{tag}-ep-b", "segment_id": other["segment_id"]}
        )
        named = other["segment_id"]
    before = _rows(store)
    spec = {"parent_segment_id": named}
    if fresh is not None:
        spec["episode_id"] = f"{tag}-{fresh}"
    answer = dispatcher._m_rl_segment_start(spec)

    assert "error" in answer, answer
    assert _rows(store) == before, f"a refused start wrote: {answer}"
