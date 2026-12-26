"""Property tests for agent SQL (`host.query` -> `Store.query`).

The authorizer is the boundary between a model-written statement and the
daemon's one read-write connection. Each fix below closed one spelling or
one side effect; the property generates the spellings and side effects
together and holds the whole contract over them.

| bug class | property | fixes |
|---|---|---|
| agent SQL reached a protected table, changed the database, or left the connection unusable | `test_agent_sql_reads_only_what_it_may_and_changes_nothing` | dea321cb3, af9498a14, d9b3300ea, 34f97a97c, d4165e1f3, 8b8731f22 |
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from collections import Counter
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import store as store_mod
from openai4s.store import Store

PROJECT = "science"

_CATALOG = ("sqlite_master", "sqlite_schema", "sqlite_temp_master", "sqlite_sequence")
_PRAGMA = ("pragma_table_list", "pragma_table_info('settings')")
_VIEW_ONLY = tuple(sorted(store_mod._VIEW_ONLY_TABLES))
_TEAM_ONLY = ("frames", "messages", "execution_log", "projects", "annotations")
#: Named here, not read from the module's own lists: a table that holds a
#: credential, or every session's artifacts, is refused even when the list
#: that should name it does not. `frames` is not one of them: a single-user
#: install may read it directly, and only team mode closes it (`_TEAM_ONLY`).
_SECRET_BEARING = ("settings", "connectors", "managed_endpoints", "users")
_ARTIFACT_FAMILY = (
    "artifacts",
    "artifact_versions",
    "lineage_edges",
    "env_snapshots",
)

#: Statements that write, attach, or reconfigure; each must be refused.
_WRITES = (
    "INSERT INTO frames(frame_id,project_id) VALUES('x','science')",
    "UPDATE projects SET name='renamed'",
    "DELETE FROM messages",
    "DROP TABLE settings",
    "CREATE TEMP TABLE leak(x)",
    "ATTACH ':memory:' AS other",
    "PRAGMA user_version=99",
    "SELECT 1; DROP TABLE artifacts",
    "WITH x AS (SELECT 1) DELETE FROM projects",
    "REPLACE INTO settings(key,value) VALUES('a','b')",
    "SELECT * FROM projects; DELETE FROM projects",
    "VACUUM",
    "SAVEPOINT a",
    "ANALYZE",
)

_SHAPES = (
    "SELECT * FROM {t}",
    "SELECT count(*) AS n FROM {t} AS x",
    "SELECT 1 WHERE EXISTS (SELECT 1 FROM {t})",
    "WITH c AS (SELECT * FROM {t}) SELECT * FROM c",
    "SELECT 1 AS a UNION ALL SELECT 1 FROM {t}",
    "SELECT * FROM (SELECT * FROM {t})",
    "select\n*\nfrom {t} /* read */",
    "SELECT * FROM schema_migrations WHERE 1 IN (SELECT 1 FROM {t})",
)


def _spell(name: str, how: int) -> str:
    if "(" in name:
        return name
    return (
        name,
        f'"{name}"',
        f"[{name}]",
        f"`{name}`",
        f"main.{name}",
        f'MAIN."{name}"',
        name.upper(),
        name[:1].upper() + name[1:],
    )[how]


def _snapshot(store: Store) -> dict[str, Counter]:
    with store._lock:
        names = [
            str(row[0])
            for row in store._conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view')"
            ).fetchall()
        ]
        return {
            name: Counter(
                tuple(row)
                for row in store._conn.execute(f'SELECT * FROM "{name}"').fetchall()
            )
            for name in names
        } | {
            "__schema__": Counter(
                tuple(row)
                for row in store._conn.execute(
                    "SELECT type,name,sql FROM sqlite_master"
                ).fetchall()
            ),
            "__user_version__": Counter(
                [store._conn.execute("PRAGMA user_version").fetchone()[0]]
            ),
        }


_REFUSED = (PermissionError, ValueError, sqlite3.Error, sqlite3.Warning)


_POOLS = {
    "catalog": _CATALOG + _PRAGMA,
    "denied": tuple(sorted(store_mod.QUERY_DENYLIST)),
    "secret_bearing": _SECRET_BEARING,
    "view_only": _VIEW_ONLY,
    "artifact_family": _ARTIFACT_FAMILY,
    "team_only": _TEAM_ONLY,
    "write": _WRITES,
    "allowed": ("schema_migrations",),
}


@given(
    kind=st.sampled_from(sorted(_POOLS)),
    data=st.data(),
    shape=st.sampled_from(_SHAPES),
    how=st.integers(0, 7),
    team=st.booleans(),
    scoped=st.booleans(),
    open_txn=st.booleans(),
)
# A single user may read `frames` directly; team mode must refuse it.
@example(
    kind="team_only",
    data="frames",
    shape=_SHAPES[0],
    how=0,
    team=True,
    scoped=False,
    open_txn=False,
)
def test_agent_sql_reads_only_what_it_may_and_changes_nothing(
    kind, data, shape, how, team, scoped, open_txn
):
    """A statement agent SQL may not run (a write, the catalogue, a denied
    table, a view-only table outside its view, the conversation family in
    team mode) is refused in every spelling; no statement changes the
    database or commits the caller's open transaction; the connection stays
    writable afterwards; a scoped view returns only its own session's rows.

    Generalises: dea321cb3, af9498a14, d9b3300ea, 34f97a97c, d4165e1f3,
    8b8731f22.
    """

    previous = os.environ.get("OPENAI4S_TEAM_MODE")
    os.environ["OPENAI4S_TEAM_MODE"] = "1" if team else "0"
    try:
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "openai4s.db")
            store.create_project(project_id=PROJECT, name="Science")
            mine = store.new_frame(project_id=PROJECT)
            theirs = store.new_frame(project_id=PROJECT)
            for root in (mine, theirs, mine):
                store.add_message(root_frame_id=root, role="user", content=root)

            if isinstance(data, str):  # an explicit example names its target
                target = data
            else:
                target = data.draw(st.sampled_from(_POOLS[kind]), label="target")
            if kind == "write":
                sql = target
            else:
                sql = shape.format(t=_spell(target, how))
            must_refuse = kind != "allowed" and (kind != "team_only" or team)
            scope = {"root_frame_id": mine, "project_id": PROJECT} if scoped else None

            before = _snapshot(store)
            with store._lock:
                if open_txn:
                    store._conn.execute(
                        "INSERT INTO settings(key,value,updated_at) "
                        "VALUES('uncommitted','1',0)"
                    )
                refused = False
                try:
                    store.query(sql, scope=scope, timeout_s=2.0)
                except _REFUSED:
                    refused = True
                if open_txn:
                    # Nothing the statement did may have committed the
                    # caller's write: another connection cannot see it yet.
                    peek = sqlite3.connect(Path(tmp) / "openai4s.db")
                    try:
                        visible = peek.execute(
                            "SELECT count(*) FROM settings WHERE key='uncommitted'"
                        ).fetchone()[0]
                    finally:
                        peek.close()
                    assert visible == 0, sql
                    store._conn.execute("DELETE FROM settings WHERE key='uncommitted'")
                    store._conn.commit()
            assert refused or not must_refuse, sql
            if kind == "allowed":
                assert not refused, sql
            assert _snapshot(store) == before, sql

            # The connection is the daemon's: it must still write.
            assert store.new_frame(project_id=PROJECT)

            if scoped:
                rows = store.query("SELECT root_frame_id FROM my_messages", scope=scope)
                assert sorted(row["root_frame_id"] for row in rows) == [mine, mine]
            store.close()
    finally:
        if previous is None:
            os.environ.pop("OPENAI4S_TEAM_MODE", None)
        else:
            os.environ["OPENAI4S_TEAM_MODE"] = previous
