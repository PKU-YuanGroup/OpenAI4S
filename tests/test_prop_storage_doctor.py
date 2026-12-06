"""Property tests for what a diagnosis may do to the database, one per bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
databases are real files at a real older, newer or current schema (the older
one pinned the way ``tests/test_doctor.py`` pins it); the version reader is
replaced only to stand for the states a test cannot hold open -- a writer
holding the lock past the timeout, a corrupt header, a hot journal.

| bug class | property | fixes |
|-----------|----------|-------|
| a diagnosis opened the Store read-write -- the upgrade -- or called a database serve refuses ok | `test_a_diagnosis_never_opens_a_database_it_could_upgrade` | ba7580628, 8a4d62b64, 77333bc7f, 58461c49c |
"""

from __future__ import annotations

import shutil
import sqlite3
import uuid
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

import openai4s.store as store_module
from openai4s import diagnostics, doctor
from openai4s.config import Config, LLMConfig
from openai4s.storage import migrations
from openai4s.storage.migrations import SCHEMA_VERSION, MigrationError

#: 31 is the version before the last step that can be forced to fail: migration
#: 32 creates ``ix_artifacts_project_created``, and a table of that name makes
#: the upgrade fail (see ``tests/test_doctor.py``).
_OLDER = 31
_BASES = ("absent", "current", "older", "failed_upgrade", "newer")


def _locked(*_args, **_kwargs):
    raise sqlite3.OperationalError("database is locked")


def _corrupt(*_args, **_kwargs):
    raise sqlite3.DatabaseError("file is not a database")


def _hot_journal(*_args, **_kwargs):
    return None  # the read-only handle cannot see past a hot journal


_READERS = {
    "real": None,
    "locked": _locked,
    "corrupt": _corrupt,
    "journal": _hot_journal,
}


def _older(db_path: Path, *, conflicting: bool) -> None:
    store_module.Store(db_path).close()
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("DROP INDEX IF EXISTS ix_artifacts_project_created")
        if conflicting:
            conn.execute("CREATE TABLE ix_artifacts_project_created(x)")
        conn.execute(f"DELETE FROM schema_migrations WHERE version > {_OLDER}")
        conn.execute(f"PRAGMA user_version = {_OLDER}")


@pytest.fixture(scope="module")
def templates(tmp_path_factory):
    """One data directory per base state, copied for every example."""
    root = tmp_path_factory.mktemp("doctor_templates")
    made = {}
    for base in _BASES:
        directory = root / base
        directory.mkdir()
        db = directory / "openai4s.db"
        if base == "current":
            store_module.Store(db).close()
        elif base == "older":
            _older(db, conflicting=False)
        elif base == "failed_upgrade":
            _older(db, conflicting=True)
            with pytest.raises(MigrationError):
                store_module.Store(db)  # what `serve` did before exiting 2
            assert db.with_name(f"openai4s.db.v{_OLDER}.bak").exists()
        elif base == "newer":
            with sqlite3.connect(str(db)) as conn:
                conn.execute("CREATE TABLE sentinel(value TEXT)")
                conn.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
        made[base] = directory
    return made


def _db_files(directory: Path) -> dict[str, bytes]:
    return {
        path.name: path.read_bytes()
        for path in sorted(directory.glob("openai4s.db*"))
        if not path.name.endswith("-journal")
    }


@given(base=st.sampled_from(_BASES), reader=st.sampled_from(tuple(_READERS)))
@example(base="older", reader="real")
@example(base="failed_upgrade", reader="real")
@example(base="newer", reader="real")
@example(base="older", reader="locked")
def test_a_diagnosis_never_opens_a_database_it_could_upgrade(
    templates, tmp_path_factory, base, reader
):
    """``openai4s doctor`` and the diagnostics bundle open the Store only when
    the database is absent or already at this release's schema and its version
    reads cleanly. Any other database -- older, left by a failed upgrade,
    newer, locked, unreadable, behind a hot journal -- keeps its bytes, gets no
    backup, and is never reported as usable or current.

    Generalises: ba7580628, 8a4d62b64, 77333bc7f, 58461c49c.
    """
    data_dir = tmp_path_factory.mktemp("doctor") / uuid.uuid4().hex[:8]
    shutil.copytree(templates[base], data_dir)
    cfg = Config(
        data_dir=data_dir,
        llm=LLMConfig(provider="chatgpt", api_key="test-key", model="test-model"),
    )
    before = _db_files(data_dir)
    opened: list[Path] = []
    real_get_store = store_module.get_store

    def recording_get_store(path, *args, **kwargs):
        opened.append(Path(path))
        return real_get_store(path, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(store_module, "get_store", recording_get_store)
        if _READERS[reader] is not None:
            patch.setattr(migrations, "preflight_schema", _READERS[reader])
        checks = {c["name"]: c for c in doctor.report(cfg)["checks"]}
        posture = diagnostics.security_posture(cfg)

    if base == "absent" or (base == "current" and reader == "real"):
        return  # opening creates or merely reads; nothing to upgrade
    assert opened == [], (base, reader, opened)
    assert _db_files(data_dir) == before, (base, reader, sorted(_db_files(data_dir)))
    assert checks["data"]["status"] != doctor.OK, (base, reader, checks["data"])
    assert posture["schema"].get("current") is not True, (base, reader, posture)
