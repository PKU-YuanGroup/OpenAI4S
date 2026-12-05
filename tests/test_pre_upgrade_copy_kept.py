"""A successful schema upgrade keeps the copy it made of the database first.

The migration copies the database (``<db>.v<N>.bak``) before it changes
anything. A failed upgrade kept that copy and a successful one deleted it, so
after an upgrade that went through but was wrong there was no copy of the data
from before it unless the person had made one. Now a successful upgrade keeps
it beside the database as ``<db>.pre-upgrade.bak``, and the next successful
upgrade replaces it: one such copy at most, besides any a failed upgrade
keeps. Two upgrades keep none: one whose open created the database, and one
that applied a step removing data such a copy would still hold (version 33's
judge redaction), which also removes the copy kept before it.

Where the data directory is listed or masked, the copy is not the live
database: Settings -> Storage counts it under "other", and an enforced Linux
kernel cannot read it, as it cannot read the database.
"""

from __future__ import annotations

import os
import sqlite3
import stat

import pytest

from openai4s.config import Config
from openai4s.security import sandbox
from openai4s.server import storage_usage
from openai4s.storage.migrations import (
    SCHEMA_VERSION,
    MigrationError,
    current_version,
    pre_upgrade_copy_path,
    run_migrations,
)
from openai4s.store import Store


@pytest.fixture
def plain_db(tmp_path):
    db = tmp_path / "t.db"
    conn = sqlite3.connect(str(db))
    conn.execute("CREATE TABLE t(a TEXT)")
    conn.execute("INSERT INTO t VALUES('precious-data')")
    conn.commit()
    yield conn, db
    conn.close()


def _add_b(conn):
    conn.execute("ALTER TABLE t ADD COLUMN b TEXT")


def _add_c(conn):
    conn.execute("ALTER TABLE t ADD COLUMN c TEXT")


def _read(path):
    """(user_version, columns of t, rows of t) of a copy, read-only."""
    with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as probe:
        columns = [row[1] for row in probe.execute("PRAGMA table_info(t)")]
        rows = probe.execute("SELECT a FROM t").fetchall()
        return current_version(probe), columns, rows


def _bak_names(directory):
    return sorted(path.name for path in directory.glob("*.bak"))


# --- run_migrations ------------------------------------------------------------


def test_a_successful_upgrade_keeps_its_copy_beside_the_database(plain_db):
    conn, db = plain_db

    run_migrations(conn, db, {1: ("add_b", _add_b)}, target=1)

    kept = pre_upgrade_copy_path(db)
    assert kept == db.with_name("t.db.pre-upgrade.bak")
    assert _bak_names(db.parent) == ["t.db.pre-upgrade.bak"]
    # The database as it was before the upgrade, not after it.
    assert _read(kept) == (0, ["a"], [("precious-data",)])
    assert current_version(conn) == 1
    if os.name == "posix":
        assert stat.S_IMODE(kept.stat().st_mode) == 0o600


def test_the_next_successful_upgrade_replaces_the_kept_copy(plain_db):
    conn, db = plain_db
    steps = {1: ("add_b", _add_b), 2: ("add_c", _add_c)}

    run_migrations(conn, db, steps, target=1)
    run_migrations(conn, db, steps, target=2)

    assert _bak_names(db.parent) == ["t.db.pre-upgrade.bak"]
    assert _read(pre_upgrade_copy_path(db)) == (1, ["a", "b"], [("precious-data",)])
    assert current_version(conn) == 2


def test_a_failed_upgrade_keeps_its_own_copy_and_leaves_the_kept_one(plain_db):
    conn, db = plain_db

    def boom(c):
        c.execute("ALTER TABLE t ADD COLUMN c TEXT")
        raise RuntimeError("boom")

    run_migrations(conn, db, {1: ("add_b", _add_b)}, target=1)
    kept = pre_upgrade_copy_path(db)
    before = kept.read_bytes()

    with pytest.raises(MigrationError) as raised:
        run_migrations(conn, db, {1: ("add_b", _add_b), 2: ("boom", boom)}, target=2)

    # As before this change: rolled back, the attempt's copy kept and named.
    failed = db.with_name("t.db.v1.bak")
    assert f"A pre-upgrade backup is at {failed}." in str(raised.value)
    assert current_version(conn) == 1
    assert _read(failed) == (1, ["a", "b"], [("precious-data",)])
    # And the copy the earlier upgrade kept is untouched.
    assert _bak_names(db.parent) == ["t.db.pre-upgrade.bak", "t.db.v1.bak"]
    assert kept.read_bytes() == before


def test_an_upgrade_that_scrubs_keeps_no_copy_and_removes_the_kept_one(plain_db):
    conn, db = plain_db
    steps = {1: ("add_b", _add_b), 2: ("redact", _add_c)}

    run_migrations(conn, db, steps, target=1, scrubs={2})
    assert _bak_names(db.parent) == ["t.db.pre-upgrade.bak"]

    run_migrations(conn, db, steps, target=2, scrubs={2})

    assert _bak_names(db.parent) == []
    assert current_version(conn) == 2


def test_a_copy_that_cannot_be_removed_does_not_keep_the_other(plain_db, monkeypatch):
    """The kept copy predates the scrubbing step too: it goes even when the
    attempt's own copy cannot be removed."""

    conn, db = plain_db
    steps = {1: ("add_b", _add_b), 2: ("redact", _add_c)}
    run_migrations(conn, db, steps, target=1, scrubs={2})
    stuck = db.with_name("t.db.v1.bak")
    real_unlink = type(db).unlink

    def unlink(path, missing_ok=False):
        if path == stuck:
            raise PermissionError(13, "Permission denied", str(path))
        return real_unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(type(db), "unlink", unlink)

    run_migrations(conn, db, steps, target=2, scrubs={2})

    assert _bak_names(db.parent) == ["t.db.v1.bak"]
    assert current_version(conn) == 2


def test_an_upgrade_of_a_database_this_open_created_keeps_no_copy(plain_db):
    conn, db = plain_db
    kept = pre_upgrade_copy_path(db)
    kept.write_bytes(b"the copy kept for the database that was here before")

    run_migrations(conn, db, {1: ("add_b", _add_b)}, target=1, created=True)

    assert _bak_names(db.parent) == ["t.db.pre-upgrade.bak"]
    assert kept.read_bytes() == b"the copy kept for the database that was here before"


# --- the Store, and what lists or masks the data directory ---------------------


def _rewind_one_version(db):
    with sqlite3.connect(str(db)) as conn:
        conn.execute("DELETE FROM schema_migrations WHERE version=?", (SCHEMA_VERSION,))
        conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION - 1}")


def test_a_store_upgrade_keeps_the_copy_where_the_data_directory_lists_it(
    tmp_path, monkeypatch
):
    db = Config(data_dir=tmp_path).db_path
    Store(db).close()
    assert not list(tmp_path.glob("*.bak"))  # a new database keeps no copy
    _rewind_one_version(db)

    Store(db).close()

    kept = tmp_path / "openai4s.db.pre-upgrade.bak"
    assert _bak_names(tmp_path) == ["openai4s.db.pre-upgrade.bak"]
    with sqlite3.connect(f"file:{kept}?mode=ro", uri=True) as probe:
        assert current_version(probe) == SCHEMA_VERSION - 1

    # Settings -> Storage: the database is openai4s.db and its journal files.
    usage = {row["id"]: row for row in storage_usage.scan(tmp_path)["categories"]}
    live = sum(
        (tmp_path / name).stat().st_size
        for name in ("openai4s.db", "openai4s.db-wal", "openai4s.db-shm")
        if (tmp_path / name).exists()
    )
    assert usage["database"]["bytes"] == live
    assert usage["other"]["bytes"] >= kept.stat().st_size

    # An enforced kernel reads it no more than the database: Seatbelt's
    # prefix rule covers it, and the Linux masks name it.
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(tmp_path))
    denials = sandbox._default_secret_read_denials(str(tmp_path / "ws"))
    masks = sandbox._bwrap_read_masks(denials)
    resolved = str(kept.resolve())
    assert masks[masks.index(resolved) - 2 : masks.index(resolved) + 1] == [
        "--ro-bind",
        "/dev/null",
        resolved,
    ]
    profile = sandbox.build_seatbelt_profile(
        str(tmp_path / "ws"), str(tmp_path / "tmp"), deny_read=denials
    )
    prefix = tmp_path.resolve() / "openai4s.db"
    assert f'(deny file-read* (prefix "{prefix}"))' in profile
    assert resolved.startswith(str(prefix))


def test_a_new_database_leaves_a_copy_kept_beside_it_alone(tmp_path):
    db = Config(data_dir=tmp_path).db_path
    kept = tmp_path / "openai4s.db.pre-upgrade.bak"
    kept.write_bytes(b"kept by the upgrade of a database since removed")

    Store(db).close()

    assert kept.read_bytes() == b"kept by the upgrade of a database since removed"
    assert _bak_names(tmp_path) == ["openai4s.db.pre-upgrade.bak"]


def test_the_linux_masks_cover_every_name_the_database_prefix_covers(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    for name in (
        "openai4s.db",
        "openai4s.db-journal",
        "openai4s.db.pre-upgrade.bak",
        "openai4s.db.v45.bak",
        "notes.txt",
    ):
        (data / name).write_bytes(b"x")

    masks = sandbox._bwrap_read_masks([("prefix", str(data / "openai4s.db"))])

    masked = {masks[i + 2] for i, part in enumerate(masks) if part == "--ro-bind"}
    assert masked == {
        str(data / "openai4s.db"),
        str(data / "openai4s.db-journal"),
        str(data / "openai4s.db.pre-upgrade.bak"),
        str(data / "openai4s.db.v45.bak"),
    }
    # Each name once, however many ways it is reached.
    assert len(masks) == 3 * len(masked)
