"""Keyset pagination for the session list.

`/frames` took a `limit` and no cursor, so there was no way to see past the
first page. Worse, it read `limit * 2` rows once, filtered out abandoned empty
sessions, then truncated to `limit` — a project whose sessions are mostly hidden
returned a *short page*, and nothing distinguished that from the last page. The
client stopped early and lost the rest silently.

Two properties are asserted here:

  * **completeness** — walking the cursor visits every row exactly once, and
  * **honesty** — `has_more` is an observation (one extra row was actually
    available) rather than an inference from the page being full.

The cursor is keyset, not an offset: an offset skips or repeats rows whenever a
session is created or deleted between pages, which for this list is routine.
The `frame_id` tiebreaker matters for the same reason — `created_at` is a
millisecond timestamp, and two sessions created in the same millisecond are
ordinary, so ordering by it alone leaves ties undefined and lets a cursor land
inside one.
"""

import re

import pytest

from openai4s.config import Config
from openai4s.storage import frames as frames_mod
from openai4s.store import get_store


@pytest.fixture
def store(tmp_path):
    return get_store(Config(data_dir=tmp_path).db_path)


def _make(store, n, *, project="p", base_ms=1_000_000):
    """n root frames, newest last, with distinct timestamps."""
    ids = []
    for i in range(n):
        fid = store.new_frame(kind="turn", project_id=project, name=f"s{i:02d}")
        store._conn.execute(
            "UPDATE frames SET created_at=? WHERE frame_id=?", (base_ms + i, fid)
        )
        ids.append(fid)
    store._conn.commit()
    return ids


def _walk(store, project, page_size):
    """Page through browse_frames the way the route does."""
    seen, cursor, pages = [], None, 0
    while True:
        batch = store.browse_frames(
            project_id=project, roots_only=True, limit=page_size, before=cursor
        )
        if not batch:
            break
        pages += 1
        seen.extend(f["frame_id"] for f in batch)
        last = batch[-1]
        cursor = (int(last["created_at"]), last["frame_id"])
        if len(batch) < page_size or pages > 50:
            break
    return seen, pages


# --------------------------------------------------------------------------
# completeness
# --------------------------------------------------------------------------


def test_the_cursor_visits_every_row_exactly_once(store):
    made = _make(store, 25)
    seen, pages = _walk(store, "p", 10)
    assert pages == 3
    assert len(seen) == len(set(seen)) == 25
    assert set(seen) == set(made)


def test_paging_returns_newest_first(store):
    made = _make(store, 5)
    seen, _ = _walk(store, "p", 2)
    assert seen == list(reversed(made))


def test_a_page_size_larger_than_the_data_terminates(store):
    _make(store, 3)
    seen, pages = _walk(store, "p", 100)
    assert pages == 1 and len(seen) == 3


def test_an_empty_project_pages_cleanly(store):
    seen, pages = _walk(store, "empty", 10)
    assert seen == [] and pages == 0


# --------------------------------------------------------------------------
# the tiebreaker
# --------------------------------------------------------------------------


def test_rows_sharing_a_timestamp_are_not_skipped(store):
    """The reason the cursor carries frame_id. With ordering by created_at
    alone, a tie has undefined order and a cursor landing mid-tie drops the
    rest of it — silently, and only under load, which is the worst way to find
    out."""
    ids = []
    for i in range(6):
        fid = store.new_frame(kind="turn", project_id="tie", name=f"t{i}")
        ids.append(fid)
    store._conn.execute("UPDATE frames SET created_at=5000 WHERE project_id='tie'")
    store._conn.commit()

    seen, _ = _walk(store, "tie", 2)
    assert len(seen) == len(set(seen)) == 6, seen


def test_ordering_is_deterministic_across_calls(store):
    for i in range(8):
        store.new_frame(kind="turn", project_id="tie2", name=f"t{i}")
    store._conn.execute("UPDATE frames SET created_at=7000 WHERE project_id='tie2'")
    store._conn.commit()
    first = [f["frame_id"] for f in store.browse_frames(project_id="tie2", limit=8)]
    second = [f["frame_id"] for f in store.browse_frames(project_id="tie2", limit=8)]
    assert first == second


# --------------------------------------------------------------------------
# the cursor itself
# --------------------------------------------------------------------------


def test_the_cursor_is_opaque_and_round_trips():
    from openai4s.server.gateway import _decode_frame_cursor, _encode_frame_cursor

    token = _encode_frame_cursor(1784531680123, "frm-abc")
    assert ":" not in token, "an opaque cursor must not expose its sort key"
    assert _decode_frame_cursor(token) == (1784531680123, "frm-abc")


def test_an_absent_cursor_means_the_first_page():
    from openai4s.server.gateway import _decode_frame_cursor

    assert _decode_frame_cursor(None) is None
    assert _decode_frame_cursor("") is None


@pytest.mark.parametrize("bad", ["!!!", "zzzz", "bm90LWEtY3Vyc29y"])
def test_an_unreadable_cursor_is_rejected_not_ignored(bad):
    """Treating a bad cursor as "start over" would loop a client on page one
    forever, which looks like a hang rather than an error."""
    from openai4s.server.gateway import GatewayError, _decode_frame_cursor

    with pytest.raises(GatewayError) as e:
        _decode_frame_cursor(bad)
    assert e.value.code == 400


# --------------------------------------------------------------------------
# a candidate set (the home page's running sessions, P1-1)
# --------------------------------------------------------------------------


class _Recording:
    """The repository's connection, recording each statement it runs."""

    def __init__(self, connection):
        self._connection = connection
        self.calls: list[tuple[str, tuple]] = []

    def execute(self, sql, params=()):
        self.calls.append((sql, tuple(params)))
        return self._connection.execute(sql, params)

    def __getattr__(self, name):
        return getattr(self._connection, name)


@pytest.fixture
def recorded(store, monkeypatch):
    recording = _Recording(store._frames._connection)
    monkeypatch.setattr(store._frames, "_connection", recording)
    return recording


def _walk_ids(store, project, page_size, frame_ids):
    """`_walk` over a candidate set."""
    seen, cursor = [], None
    for _ in range(100):
        batch = store.browse_frames(
            project_id=project,
            roots_only=True,
            limit=page_size,
            before=cursor,
            frame_ids=frame_ids,
        )
        seen.extend(f["frame_id"] for f in batch)
        if len(batch) < page_size:
            break
        cursor = (int(batch[-1]["created_at"]), batch[-1]["frame_id"])
    return seen


def test_a_candidate_set_is_the_unfiltered_order_with_the_rest_removed(store):
    made = _make(store, 25)
    wanted = set(made[::3])
    full, _ = _walk(store, "p", 100)
    page = [
        f["frame_id"]
        for f in store.browse_frames(project_id="p", limit=100, frame_ids=wanted)
    ]
    assert page == [fid for fid in full if fid in wanted]
    assert len(page) == len(wanted)


def test_chunked_reads_merge_in_cursor_order_across_ties(store, recorded, monkeypatch):
    """Ids in several chunks, timestamps tied across those chunks, and a page
    boundary inside the tie: the merged walk is still the unfiltered walk with
    the other frames removed, each candidate exactly once."""
    monkeypatch.setattr(frames_mod, "_FRAME_ID_CHUNK", 2)
    made = _make(store, 12, project="tie3")
    store._conn.execute(
        "UPDATE frames SET created_at=9000 WHERE frame_id IN (?,?,?,?,?,?)",
        tuple(made[3:9]),
    )
    store._conn.commit()
    wanted = set(made[1:11])
    full, _ = _walk(store, "tie3", 100)
    expected = [fid for fid in full if fid in wanted]

    recorded.calls.clear()
    assert _walk_ids(store, "tie3", 3, wanted) == expected
    in_lists = [
        sql.split("frame_id IN (")[1].split(")")[0]
        for sql, _ in recorded.calls
        if "frame_id IN (" in sql
    ]
    # Chunked rather than one IN list: ten ids, at most two per statement.
    assert in_lists, "the candidate read did not run"
    assert max(ids.count("?") for ids in in_lists) == 2
    assert len(in_lists) >= 5


def test_an_empty_candidate_set_is_an_empty_page_without_sql(store, recorded):
    _make(store, 3)
    recorded.calls.clear()
    assert store.browse_frames(project_id="all", frame_ids=[]) == []
    assert store.browse_frames(project_id="all", frame_ids=set()) == []
    assert store.browse_frames(project_id="all", frame_ids=[""]) == []
    assert recorded.calls == []


def test_unknown_and_deleted_candidates_are_ignored(store):
    made = _make(store, 4)
    store._conn.execute("DELETE FROM frames WHERE frame_id=?", (made[1],))
    store._conn.commit()
    page = store.browse_frames(
        project_id="all", frame_ids=[made[0], made[1], made[2], "frm-not-a-frame"]
    )
    assert [f["frame_id"] for f in page] == [made[2], made[0]]


def test_the_project_and_root_rules_still_apply_to_candidates(store):
    here = _make(store, 3, project="here")
    there = _make(store, 2, project="there", base_ms=2_000_000)
    child = store.new_frame(kind="delegate", parent_id=here[0], project_id="here")
    candidates = [*here, *there, child]

    scoped = store.browse_frames(project_id="here", frame_ids=candidates)
    assert [f["frame_id"] for f in scoped] == list(reversed(here))
    everywhere = store.browse_frames(project_id="all", frame_ids=candidates)
    assert {f["frame_id"] for f in everywhere} == set(here) | set(there)
    assert child not in {f["frame_id"] for f in everywhere}


def test_the_visibility_rule_runs_inside_the_candidate_query(store, recorded):
    """INV-13: a candidate another user owns never reaches the page, and the
    rule is the SQL's, not a filter after the read (which would let a page of
    hidden rows report a phantom end-of-list)."""
    mine = _make(store, 3, project="team")
    theirs = _make(store, 3, project="team", base_ms=2_000_000)
    for fid in mine:
        store.team.set_session_owner(
            fid, "user_a", project_id="team", visibility="private"
        )
    for fid in theirs:
        store.team.set_session_owner(
            fid, "user_b", project_id="team", visibility="private"
        )

    recorded.calls.clear()
    page = store.browse_frames(
        project_id="all",
        limit=2,
        visible_to_user_id="user_a",
        frame_ids=[*mine, *theirs],
    )
    # The newest two of *mine*, though all three of theirs are newer.
    assert [f["frame_id"] for f in page] == [mine[2], mine[1]]
    ((sql, _),) = [c for c in recorded.calls if "frame_id IN (" in c[0]]
    assert "session_owners" in sql


@pytest.mark.parametrize("project", ["all", "busy"])
@pytest.mark.parametrize("viewer", [None, "user_a"])
def test_the_candidate_query_reads_by_primary_key(store, recorded, project, viewer):
    """Bounded by the candidates, not by the history. A plain
    `project_id=? AND parent_id IS NULL AND frame_id IN (...)` makes SQLite
    pick ix_frames_project or ix_frames_parent once a few dozen ids are bound,
    and that reads every root (or every frame of the project): the
    whole-history scan the candidate set exists to avoid. Asserted on the
    statement the repository actually ran, so a reworded query is checked
    too."""
    made = _make(store, 300, project="busy")
    _make(store, 50, project="other", base_ms=5_000_000)
    recorded.calls.clear()
    store.browse_frames(
        project_id=project,
        limit=50,
        visible_to_user_id=viewer,
        frame_ids=made[::5],
    )
    ((sql, params),) = [c for c in recorded.calls if "frame_id IN (" in c[0]]
    plan = " | ".join(
        str(row[-1]) for row in store._conn.execute("EXPLAIN QUERY PLAN " + sql, params)
    )
    # SQLite before 3.36 spells it "SEARCH TABLE frames"; CI's py3.14 job uses
    # the runner's own libsqlite3.
    assert re.search(
        r"SEARCH (TABLE )?frames USING (COVERING )?INDEX sqlite_autoindex_frames_1",
        plan,
    ), plan
    assert "ix_frames_parent" not in plan, plan
    assert "ix_frames_project" not in plan, plan


def test_the_history_read_keeps_its_statement(store, recorded):
    """The new argument changes nothing for every caller that omits it."""
    _make(store, 3)
    recorded.calls.clear()
    store.browse_frames(project_id="p", roots_only=True, limit=10)
    ((sql, params),) = recorded.calls
    assert "+" not in sql
    assert "frame_id IN" not in sql
    assert sql.endswith(
        " FROM frames WHERE project_id=? AND parent_id IS NULL"
        " ORDER BY created_at DESC, frame_id DESC LIMIT ?"
    )
    assert params == ("p", 10)
