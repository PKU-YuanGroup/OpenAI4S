"""The scoped-view cache never names views the database does not hold.

`Store.query(..., scope=...)` publishes the ``my_*`` temp views with the
caller's session baked in, and remembers the scope in ``_view_scope`` so the
next query for the same scope skips the rebuild. The views were built on the
daemon's one connection, inside whatever transaction it had open. When that
transaction was rolled back the view definitions went with it -- the
connection was back to the previous caller's views -- but the cache still
named the new scope. In team mode member B's next ``host.query`` then read
member A's prompts through ``my_messages``. A rebuild that failed part way
left the same mismatch: the old scope cached over views that were partly
dropped and partly the new caller's.

Now the cache is cleared before the views are dropped and set only when the
connection has no open transaction, so a rebuild inside a transaction, a
rolled-back one or a failed one is rebuilt on the next query.

Oracle: in any sequence of scoped queries by three sessions, transactions
opened, committed and rolled back, and rebuilds that fail at any statement,
every query reads exactly its own session's messages.
"""

from __future__ import annotations

import os
import sqlite3

import pytest
from hypothesis import given
from hypothesis import strategies as st

from openai4s.store import Store

_SESSIONS = 3


@pytest.fixture()
def team_store(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_TEAM_MODE", "1")
    store = Store(tmp_path / "openai4s.db")
    store.create_project(project_id="p", name="P")
    scopes = []
    for index in range(_SESSIONS):
        root = store.new_frame(project_id="p")
        store.add_message(root_frame_id=root, role="user", content=f"prompt {index}")
        scopes.append({"root_frame_id": root, "project_id": "p"})
    try:
        yield store, scopes
    finally:
        store.close()


def _read(store: Store, scope: dict) -> list[str]:
    rows = store.query("SELECT content FROM my_messages", scope=scope)
    return sorted(row["content"] for row in rows)


def _open_transaction(store: Store) -> None:
    store._conn.execute(
        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES ('x', '1', 0)"
    )
    assert store._conn.in_transaction


class _FailingCreate:
    """The store's connection, refusing the ``fail_at``-th view it creates."""

    def __init__(self, conn: sqlite3.Connection, fail_at: int) -> None:
        self._conn = conn
        self._left = fail_at

    def __getattr__(self, name: str):
        return getattr(self._conn, name)

    def execute(self, sql: str, *args):
        if sql.lstrip().upper().startswith("CREATE"):
            if self._left == 0:
                raise sqlite3.OperationalError("injected: disk I/O error")
            self._left -= 1
        return self._conn.execute(sql, *args)


def test_repro_a_rolled_back_rebuild_is_not_reused(team_store):
    store, (a, b, _c) = team_store
    assert _read(store, a) == ["prompt 0"]

    with store._lock:
        _open_transaction(store)
        assert _read(store, b) == ["prompt 1"]
        store._conn.rollback()

    assert _read(store, b) == ["prompt 1"]


def test_a_rebuild_that_failed_part_way_is_not_reused(team_store):
    store, (a, b, _c) = team_store
    assert _read(store, a) == ["prompt 0"]

    with pytest.raises(sqlite3.OperationalError, match="injected"):
        store._refresh_scoped_views(_FailingCreate(store._conn, 7), b)

    assert _read(store, a) == ["prompt 0"]


def test_a_committed_rebuild_is_kept(team_store):
    store, (a, b, _c) = team_store
    with store._lock:
        _open_transaction(store)
        assert _read(store, b) == ["prompt 1"]
        store._conn.commit()
    assert _read(store, b) == ["prompt 1"]
    assert _read(store, a) == ["prompt 0"]
    assert store._view_scope == (a["root_frame_id"], "p")


_STEP = st.one_of(
    st.tuples(st.just("query"), st.integers(0, _SESSIONS - 1)),
    st.tuples(st.just("open"), st.just(0)),
    st.tuples(st.just("commit"), st.just(0)),
    st.tuples(st.just("rollback"), st.just(0)),
    st.tuples(
        st.just("fail"),
        st.tuples(st.integers(0, _SESSIONS - 1), st.integers(0, 7)),
    ),
)


@given(steps=st.lists(_STEP, min_size=1, max_size=12))
def test_every_query_reads_only_its_own_session(tmp_path_factory, steps):
    # Set and restored per example: `monkeypatch` is function-scoped, which
    # Hypothesis refuses for a test it runs many times.
    before = os.environ.get("OPENAI4S_TEAM_MODE")
    os.environ["OPENAI4S_TEAM_MODE"] = "1"
    store = Store(tmp_path_factory.mktemp("views") / "openai4s.db")
    try:
        store.create_project(project_id="p", name="P")
        scopes = []
        for index in range(_SESSIONS):
            root = store.new_frame(project_id="p")
            store.add_message(
                root_frame_id=root, role="user", content=f"prompt {index}"
            )
            scopes.append({"root_frame_id": root, "project_id": "p"})
        with store._lock:
            for op, arg in steps:
                if op == "query":
                    assert _read(store, scopes[arg]) == [f"prompt {arg}"], steps
                elif op == "open":
                    _open_transaction(store)
                elif op == "commit":
                    store._conn.commit()
                elif op == "rollback":
                    store._conn.rollback()
                else:
                    # No error when the cache already names this scope: then
                    # nothing is rebuilt.
                    session, fail_at = arg
                    try:
                        store._refresh_scoped_views(
                            _FailingCreate(store._conn, fail_at), scopes[session]
                        )
                    except sqlite3.OperationalError:
                        pass
            for session in range(_SESSIONS):
                assert _read(store, scopes[session]) == [f"prompt {session}"], steps
    finally:
        store.close()
        if before is None:
            os.environ.pop("OPENAI4S_TEAM_MODE", None)
        else:
            os.environ["OPENAI4S_TEAM_MODE"] = before
