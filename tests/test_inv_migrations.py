"""Invariants of the schema migration runner, settled by enumeration.

Every check drives the real ``Store`` and the real ``run_migrations``; the
test only wraps the call to observe it (a SQLite trace callback, a copy of the
files on disk, a progress handler that interrupts one statement). ``N`` is
``SCHEMA_VERSION`` (52 when this was written). A "stamped copy at k" is a
database built by the current code, with seeded rows, whose ``user_version``
is set back to ``k`` and whose ``schema_migrations`` rows above ``k`` are
deleted: the database shape every reopening of an existing install meets.

| id | class | domain (size) |
|---|---|---|
| MIG-CONTIGUOUS | P | the steps dict ``Store`` passes, and the order each step runs in from every start version k in 0..N-1 (52 upgrades) |
| MIG-SUFFIX-REENTRANT | P | every k in 0..N-1 (52 reopenings of a stamped copy); schema, data and records compared |
| MIG-ATOMIC | P | (a) every statement of every upgrade from every k in 0..N-1 runs inside the one transaction (~6,500 statements); (b) a kill before each of the ~260 statements of the fresh-database upgrade 0 -> N, replayed from the files on disk; (c) an error raised before the first statement of each step and before the stamp (54 failed upgrades). ``OPENAI4S_INV_DEPTH>=1`` widens (b) to every k and (c) to every statement |
| MIG-NUMBER-UNIQUE-ACROSS-BRANCHES | P within one build / C across builds | P: the 52 (number, name) pairs and their recorded rows. C: a version recorded under another build's name |
| MIG-SCRUB-NO-COPY | P / C | P: every k in 0..N-1 x an earlier kept copy {absent, present} (104 upgrades). C: an unlink of the copy that fails |
| MIG-FUTURE-REFUSED | P | ``user_version`` in {N+1, N+2, N+100, 2**31-1} x journal mode {delete, truncate, wal} (12 databases) |
| CFG-DATA-DIR-ISOLATION | P | 7 listed entry points (CLI ``status``, ``url``, ``logs``, ``user list``, ``service status``, ``env list``; ``Store(get_config().db_path)``) in one child interpreter, every open and SQLite connect observed by an audit hook |
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import pytest

import openai4s.store as store_mod
from openai4s.storage.migrations import (
    PRE_UPGRADE_SUFFIX,
    SCHEMA_VERSION,
    FutureSchemaError,
    MigrationError,
    checksum,
    run_migrations,
)

N = SCHEMA_VERSION
_DEPTH = int(os.environ.get("OPENAI4S_INV_DEPTH") or 0)

# A raw judge state a v33 upgrade must scrub. The preview is not one the
# current projection stores, so the step has to rewrite it.
_JUDGE_MARKER = "inv-mig-raw-judge-state-7f3a9c"
_RAW_JUDGE_PREVIEW = json.dumps(
    [{"template": "not a registered template", "state": {"note": _JUDGE_MARKER}}]
)


# --------------------------------------------------------------------------
# harness
# --------------------------------------------------------------------------


@dataclass
class _Call:
    steps: dict[int, tuple[str, Callable[[sqlite3.Connection], None]]]
    report: dict | None = None
    error: BaseException | None = None


@dataclass
class _Observer:
    """Wraps the ``run_migrations`` that ``Store._migrate`` calls.

    ``before(conn, db_path, steps)`` runs first (seed rows, wrap steps);
    ``trace(conn, db_path, sql)`` is installed as the connection's SQLite trace
    callback for the duration of the real call.
    """

    before: Callable[..., None] | None = None
    trace: Callable[..., None] | None = None
    calls: list[_Call] = field(default_factory=list)
    conns: list[sqlite3.Connection] = field(default_factory=list)

    def __call__(self, conn, db_path, steps, **kwargs):
        call = _Call(steps=steps)
        self.calls.append(call)
        self.conns.append(conn)
        path = Path(db_path)
        if self.before is not None:
            self.before(conn, path, steps)
        if self.trace is not None:
            trace = self.trace
            conn.set_trace_callback(lambda sql: trace(conn, path, sql))
        try:
            call.report = run_migrations(conn, db_path, steps, **kwargs)
        except BaseException as error:
            call.error = error
            raise
        finally:
            conn.set_trace_callback(None)
            conn.set_progress_handler(None, 0)
        return call.report


@pytest.fixture
def observer(monkeypatch):
    spy = _Observer()
    monkeypatch.setattr(store_mod, "run_migrations", spy)
    yield spy
    for conn in spy.conns:
        try:
            conn.close()
        except sqlite3.Error:
            pass


def _seed(conn: sqlite3.Connection, db_path: Path, steps) -> None:
    """Rows that the legacy baseline (1) and the scrub (33) both rewrite."""

    del db_path, steps
    conn.execute(
        "INSERT OR IGNORE INTO messages(message_id,root_frame_id,branch_id,seq,"
        "role,content,created_at) VALUES('inv-m1','inv-root',NULL,1,'user','hi',1)"
    )
    conn.execute(
        "INSERT OR IGNORE INTO host_call_log(call_id,method,args_preview,created_at)"
        " VALUES('inv-judge-1','judge',?,1)",
        (_RAW_JUDGE_PREVIEW,),
    )
    conn.commit()


def _open(path: Path) -> None:
    store_mod.Store(path).close()


def _fresh(observer: _Observer, directory: Path) -> Path:
    """A database created by the current code, seeded before its first upgrade."""

    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "openai4s.db"
    observer.before = _seed
    try:
        _open(path)
    finally:
        observer.before = None
    return path


def _stamped_copy(source: Path, directory: Path, k: int, *, raw_judge=False) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / source.name
    shutil.copyfile(source, path)
    conn = sqlite3.connect(path)
    try:
        conn.execute(f"PRAGMA user_version = {int(k)}")
        conn.execute("DELETE FROM schema_migrations WHERE version > ?", (k,))
        if raw_judge:
            conn.execute(
                "UPDATE host_call_log SET args_preview=? WHERE call_id='inv-judge-1'",
                (_RAW_JUDGE_PREVIEW,),
            )
        conn.commit()
    finally:
        conn.close()
    return path


def _state(path: Path, *, applied_at: bool = True) -> tuple[Any, ...]:
    """Everything a reader of the database can observe, as one value."""

    conn = sqlite3.connect(path)
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        master = tuple(
            sorted(
                conn.execute(
                    "SELECT type,name,tbl_name,COALESCE(sql,'') FROM sqlite_master"
                ).fetchall()
            )
        )
        digest = hashlib.sha256()
        records: tuple = ()
        for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        ).fetchall():
            rows = conn.execute(f'SELECT * FROM "{table}"').fetchall()
            if table == "schema_migrations":
                records = tuple(sorted(row if applied_at else row[:3] for row in rows))
                continue
            digest.update(table.encode() + b"\x00")
            digest.update(repr(sorted(map(repr, rows))).encode())
        return version, master, records, digest.hexdigest()
    finally:
        conn.close()


def _snapshot_files(db_path: Path, target: Path) -> Path:
    """Copy the database and its rollback journal, as a kill would leave them."""

    target.mkdir(parents=True)
    shutil.copyfile(db_path, target / db_path.name)
    journal = Path(str(db_path) + "-journal")
    if journal.exists():
        shutil.copyfile(journal, target / journal.name)
    return target / db_path.name


# --------------------------------------------------------------------------
# MIG-CONTIGUOUS
# --------------------------------------------------------------------------


def test_mig_contiguous_steps_are_1_to_n_and_run_once_in_order(tmp_path, observer):
    """P: the dict is exactly {1..N}; from every k each step k+1..N runs once.

    Domain: the steps dict of this build, and the 52 start versions k in
    0..N-1 on a stamped copy. The order is observed by wrapping each step the
    Store passes; the step bodies still run.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    steps = observer.calls[0].steps
    assert sorted(steps) == list(range(1, N + 1))
    assert all(callable(fn) for _name, fn in steps.values())

    for k in range(N):
        ran: list[int] = []

        def record(conn, db_path, steps, ran=ran):
            del conn, db_path
            for number, (name, fn) in list(steps.items()):

                def wrapped(c, number=number, fn=fn):
                    ran.append(number)
                    fn(c)

                steps[number] = (name, wrapped)

        observer.before = record
        path = _stamped_copy(fresh, tmp_path / f"k{k}", k)
        _open(path)
        expected = list(range(k + 1, N + 1))
        assert ran == expected, f"from version {k}"
        assert observer.calls[-1].report["applied"] == expected
        conn = sqlite3.connect(path)
        try:
            assert conn.execute("PRAGMA user_version").fetchone()[0] == N
            versions = [
                row[0]
                for row in conn.execute(
                    "SELECT version FROM schema_migrations ORDER BY version"
                )
            ]
        finally:
            conn.close()
        assert versions == list(range(1, N + 1)), f"from version {k}"


# --------------------------------------------------------------------------
# MIG-SUFFIX-REENTRANT
# --------------------------------------------------------------------------


def test_mig_suffix_rerun_leaves_schema_data_and_records_unchanged(tmp_path, observer):
    """P: re-running steps k+1..N on a current database changes nothing.

    Domain: the 52 start versions k in 0..N-1, each a stamped copy of one
    seeded, fully upgraded database. Compared: ``sqlite_master``, every row of
    every other table, ``user_version``, and the (version, name, checksum) of
    each ``schema_migrations`` row.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    reference = _state(fresh, applied_at=False)
    assert reference[0] == N
    for k in range(N):
        path = _stamped_copy(fresh, tmp_path / f"k{k}", k)
        _open(path)
        assert observer.calls[-1].report["applied"] == list(range(k + 1, N + 1))
        assert _state(path, applied_at=False) == reference, f"from version {k}"


# --------------------------------------------------------------------------
# MIG-ATOMIC
# --------------------------------------------------------------------------

_TRANSACTION_CONTROL = ("BEGIN", "COMMIT", "END", "ROLLBACK", "SAVEPOINT", "RELEASE")


def test_mig_atomic_every_statement_runs_inside_the_one_transaction(tmp_path, observer):
    """P: only the two read-only checks precede BEGIN; nothing ends it early.

    Domain: every statement SQLite executes during the upgrade from every k in
    0..N-1 (52 upgrades, about 6,500 statements), observed by a trace callback
    on the Store's own connection. The runner must read the version and the
    integrity check, then BEGIN, and from there to its single COMMIT every
    statement must run inside that transaction. A step that committed
    (``conn.commit()``, ``executescript``), opened its own transaction, or a
    write before the BEGIN would show up here.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    for k in range(N):
        seen: list[tuple[str, bool]] = []
        observer.trace = lambda conn, path, sql, seen=seen: seen.append(
            (" ".join(sql.split()).upper(), conn.in_transaction)
        )
        _open(_stamped_copy(fresh, tmp_path / f"k{k}", k))
        observer.trace = None
        texts = [text for text, _active in seen]
        assert texts[:3] == [
            "PRAGMA USER_VERSION",
            "PRAGMA INTEGRITY_CHECK",
            "BEGIN",
        ], f"from version {k}"
        assert texts[-2:] == [f"PRAGMA USER_VERSION = {N}", "COMMIT"], k
        inside = seen[3:]
        control = [
            text
            for text, _active in inside[:-1]
            if text.split(" ", 1)[0] in _TRANSACTION_CONTROL
        ]
        assert control == [], f"from version {k}: {control}"
        outside = [text for text, active in inside if not active]
        assert outside == [], f"from version {k}: statements outside the transaction"


def _kill_points(observer: _Observer, root: Path, path: Path) -> list[tuple[str, Path]]:
    snaps: list[tuple[str, Path]] = []

    def trace(conn, db_path, sql):
        del conn
        snaps.append((sql, _snapshot_files(db_path, root / f"s{len(snaps)}")))

    observer.trace = trace
    try:
        _open(path)
    finally:
        observer.trace = None
    snaps.append(("<after>", _snapshot_files(path, root / "after")))
    return snaps


def test_mig_atomic_a_kill_at_any_statement_recovers_old_or_new(tmp_path, observer):
    """P: a process killed before any statement reopens at version 0 or N.

    Domain: the fresh-database upgrade 0 -> N with seeded rows: before each
    of its ~260 statements the database file and its rollback journal are
    copied exactly as a kill would leave them, and each copy is opened by a
    new connection (which replays a hot journal). Every copy must equal the
    state before the upgrade or the state after it, in schema, data,
    ``user_version`` and ``schema_migrations``. With ``OPENAI4S_INV_DEPTH>=1``
    the same is done for every stamped copy k in 1..N-1 (~6,300 kill points).
    """

    directory = tmp_path / "fresh"
    directory.mkdir()
    fresh_path = directory / "openai4s.db"
    observer.before = _seed
    snaps = _kill_points(observer, tmp_path / "snaps-fresh", fresh_path)
    observer.before = None
    runs = [(0, snaps)]
    if _DEPTH >= 1:
        for k in range(1, N):
            path = _stamped_copy(fresh_path, tmp_path / f"k{k}", k)
            runs.append((k, _kill_points(observer, tmp_path / f"snaps-{k}", path)))

    for k, run in runs:
        states = [_state(snapshot) for _sql, snapshot in run]
        old, new = states[0], states[-1]
        assert old[0] == k and new[0] == N
        assert old != new
        between = [
            (index, run[index][0][:60])
            for index, state in enumerate(states)
            if state not in (old, new)
        ]
        assert between == [], f"from version {k}: a kill there leaves a mixed state"
        if k == 0:
            assert len(run) > 200


def test_mig_atomic_an_error_at_any_step_leaves_the_old_database(tmp_path, observer):
    """P: an error before any step (or the stamp) leaves version 0 exactly.

    Domain: the fresh-database upgrade 0 -> N with seeded rows. A dry run
    finds the statement each of the 52 steps begins with, plus the version
    stamp and the COMMIT (54 points); each point is then interrupted (SQLite
    progress handler) in a new upgrade, and the database left behind must
    equal the state before the upgrade. With ``OPENAI4S_INV_DEPTH>=1`` every
    statement from the runner's BEGIN to its COMMIT is a point.
    """

    starts: list[int] = []
    commits: list[int] = []
    count = [0]
    begin = [0]

    def mark(conn, db_path, steps):
        _seed(conn, db_path, steps)
        for number, (name, fn) in list(steps.items()):

            def wrapped(c, fn=fn):
                starts.append(count[0] + 1)
                fn(c)

            steps[number] = (name, wrapped)

    def count_and_mark(conn, db_path, sql):
        del conn, db_path
        count[0] += 1
        if sql.lstrip().upper().startswith("BEGIN") and not begin[0]:
            begin[0] = count[0]
        if sql.lstrip().upper().startswith("PRAGMA USER_VERSION ="):
            starts.append(count[0])
        if sql.lstrip().upper().startswith("COMMIT"):
            commits.append(count[0])

    dry = tmp_path / "dry" / "openai4s.db"
    dry.parent.mkdir()
    observer.before = mark
    observer.trace = count_and_mark
    _open(dry)
    observer.before = observer.trace = None
    starts.append(commits[-1])
    assert len(starts) == N + 2
    # The statements before BEGIN only read (the version and integrity
    # checks); a failure there is a refusal to start, not a partial upgrade.
    points = range(begin[0], count[0] + 1) if _DEPTH >= 1 else sorted(set(starts))
    for index in points:
        directory = tmp_path / f"p{index}"
        directory.mkdir()
        path = directory / "openai4s.db"
        before: list[tuple] = []
        seen = [0]
        armed = [False]
        fired = [0]

        def interrupt_once(armed=armed, fired=fired) -> int:
            if armed[0]:
                armed[0] = False
                fired[0] += 1
                return 1
            return 0

        def seed_then_read(conn, db_path, steps, before=before, handler=interrupt_once):
            _seed(conn, db_path, steps)
            before.append(_state(db_path))
            # Installed before the upgrade starts: SQLite reads the handler
            # when a statement starts, so one set from the trace callback
            # would only take effect on the following statement.
            conn.set_progress_handler(handler, 1)

        def arm_at(conn, db_path, sql, seen=seen, armed=armed, index=index):
            del conn, db_path, sql
            seen[0] += 1
            if seen[0] == index:
                armed[0] = True

        observer.before = seed_then_read
        observer.trace = arm_at
        try:
            with pytest.raises(MigrationError) as raised:
                _open(path)
        finally:
            observer.before = observer.trace = None
            for conn in observer.conns:
                conn.close()
            observer.conns.clear()
        # SQLite reports the interrupt itself, or, when it lands while a
        # statement is being re-prepared, "database schema has changed".
        assert fired[0] == 1, f"statement {index}"
        assert isinstance(raised.value.__cause__, (sqlite3.Error, MigrationError))
        assert "remains at version 0" in str(raised.value)
        assert _state(path) == before[0], f"statement {index} left a partial upgrade"


# --------------------------------------------------------------------------
# MIG-NUMBER-UNIQUE-ACROSS-BRANCHES
# --------------------------------------------------------------------------


def test_mig_number_names_one_step_within_this_build(tmp_path, observer):
    """P (one build): numbers and names are a bijection, and the records say so.

    Domain: the 52 (number, name) pairs of this build, and the
    ``schema_migrations`` rows a fresh upgrade records for them.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    steps = observer.calls[0].steps
    names = {number: name for number, (name, _fn) in steps.items()}
    assert len(set(names.values())) == len(names) == N
    assert len({fn for _name, fn in steps.values()}) == N
    conn = sqlite3.connect(fresh)
    try:
        rows = conn.execute(
            "SELECT version,name,checksum FROM schema_migrations ORDER BY version"
        ).fetchall()
    finally:
        conn.close()
    assert [(v, n) for v, n, _c in rows] == sorted(names.items())
    assert len({c for _v, _n, c in rows}) == N
    assert all(c == checksum(n, str(v)) for v, n, c in rows)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "MIG-NUMBER-UNIQUE-ACROSS-BRANCHES: a version is recorded by name and "
        "number only, and an already-stamped version is skipped without "
        "comparing them, so a database whose version 35 another build "
        "applied under another name opens as current"
    ),
)
def test_mig_a_version_recorded_by_another_build_is_not_taken_as_this_one(
    tmp_path, observer
):
    """C: version 35 recorded under another build's step name is accepted.

    Minimal counterexample: a database upgraded by this build, whose
    ``schema_migrations`` row 35 carries the name (and the checksum that name
    gives) another branch's version 35 would have recorded. Reopening it must
    either refuse or leave the row naming this build's step 35; it does
    neither.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    ours = observer.calls[0].steps[35][0]
    other = "another_branchs_version_35"
    conn = sqlite3.connect(fresh)
    conn.execute(
        "UPDATE schema_migrations SET name=?, checksum=? WHERE version=35",
        (other, checksum(other, "35")),
    )
    conn.commit()
    conn.close()
    try:
        _open(fresh)
    except MigrationError:
        return
    conn = sqlite3.connect(fresh)
    try:
        recorded = conn.execute(
            "SELECT name FROM schema_migrations WHERE version=35"
        ).fetchone()[0]
    finally:
        conn.close()
    assert recorded == ours


# --------------------------------------------------------------------------
# MIG-SCRUB-NO-COPY
# --------------------------------------------------------------------------


def _files_holding(directory: Path, needle: bytes) -> list[str]:
    return sorted(
        path.name
        for path in directory.iterdir()
        if path.is_file() and needle in path.read_bytes()
    )


def _bak_files(directory: Path) -> list[str]:
    return sorted(
        path.name for path in directory.iterdir() if path.name.endswith(".bak")
    )


def _upgrade_with_kept_copy(fresh: Path, directory: Path, k: int, kept: bool) -> Path:
    path = _stamped_copy(fresh, directory, k, raw_judge=True)
    if kept:
        # The copy an earlier upgrade kept: it holds the raw judge state too.
        source = sqlite3.connect(path)
        dest = sqlite3.connect(directory / (path.name + PRE_UPGRADE_SUFFIX))
        source.backup(dest)
        dest.close()
        source.close()
    return path


def test_mig_scrub_upgrade_keeps_no_copy_of_the_pre_scrub_data(tmp_path, observer):
    """P: an upgrade across version 33 leaves no copy, and no byte, of the old data.

    Domain: every start version k in 0..N-1 x an earlier kept copy {absent,
    present} (104 upgrades), each database holding a raw judge preview with a
    marker. For k < 33 no ``*.bak`` file may remain beside the database and
    no file there may contain the marker. For k >= 33 the upgrade does not
    scrub and keeps its copy, which shows the harness produces copies at all.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    marker = _JUDGE_MARKER.encode()
    for k in range(N):
        for kept in (False, True):
            directory = tmp_path / f"k{k}-{'kept' if kept else 'none'}"
            path = _upgrade_with_kept_copy(fresh, directory, k, kept)
            assert _files_holding(directory, marker), "the seed holds the marker"
            _open(path)
            if k < 33:
                assert 33 in observer.calls[-1].report["applied"]
                assert _bak_files(directory) == [], (k, kept)
                assert _files_holding(directory, marker) == [], (k, kept)
            else:
                assert _bak_files(directory) == [path.name + PRE_UPGRADE_SUFFIX]


@pytest.mark.xfail(
    strict=True,
    reason=(
        "MIG-SCRUB-NO-COPY: run_migrations swallows the OSError of the unlink "
        "that removes the pre-scrub copies, so a copy the filesystem refuses "
        "to delete survives an upgrade that reports success"
    ),
)
def test_mig_scrub_copy_survives_when_its_unlink_fails(tmp_path, observer, monkeypatch):
    """C: with the unlink of ``*.bak`` refused, the upgrade still succeeds.

    Minimal counterexample (fault injection): start version 32, an earlier
    kept copy holding the raw judge state, and ``Path.unlink`` raising
    ``PermissionError`` for names ending in ``.bak`` -- what an immutable
    file or a read-only directory entry gives. The invariant says no copy of
    the pre-scrub data remains.
    """

    fresh = _fresh(observer, tmp_path / "fresh")
    directory = tmp_path / "k32"
    path = _upgrade_with_kept_copy(fresh, directory, 32, kept=True)
    real_unlink = Path.unlink

    def refuse_bak(self, *args, **kwargs):
        if self.name.endswith(".bak"):
            raise PermissionError(1, "Operation not permitted", str(self))
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", refuse_bak)
    try:
        _open(path)
    except MigrationError:
        return
    finally:
        monkeypatch.setattr(Path, "unlink", real_unlink)
    assert _files_holding(directory, _JUDGE_MARKER.encode()) == []


# --------------------------------------------------------------------------
# MIG-FUTURE-REFUSED
# --------------------------------------------------------------------------


def _directory_image(directory: Path) -> dict[str, tuple[int, bytes]]:
    # The ``-shm`` wal-index is shared memory every reader writes its read
    # mark into; it holds no database content, so only its mode is compared.
    return {
        path.name: (
            path.stat().st_mode,
            b"" if path.name.endswith("-shm") else path.read_bytes(),
        )
        for path in sorted(directory.iterdir())
    }


@pytest.mark.parametrize("journal_mode", ["delete", "truncate", "wal"])
def test_mig_future_schema_is_refused_before_any_write(tmp_path, journal_mode):
    """P: a newer ``user_version`` is refused and nothing on disk changes.

    Domain: ``user_version`` in {N+1, N+2, N+100, 2**31-1} x this journal mode
    (12 databases over the three parametrisations). The directory's file
    names, modes and bytes are compared before and after ``Store(path)``,
    and ``run_migrations`` called directly with spying steps runs none.
    """

    for version in (N + 1, N + 2, N + 100, 2**31 - 1):
        directory = tmp_path / f"v{version}"
        directory.mkdir()
        os.chmod(directory, 0o755)
        path = directory / "openai4s.db"
        conn = sqlite3.connect(path)
        conn.execute(f"PRAGMA journal_mode={journal_mode}")
        conn.execute("CREATE TABLE precious(a TEXT)")
        conn.execute("INSERT INTO precious VALUES('kept')")
        conn.execute(f"PRAGMA user_version={version}")
        conn.commit()
        if journal_mode != "wal":
            conn.close()
        image = _directory_image(directory)
        dir_mode = directory.stat().st_mode

        with pytest.raises(FutureSchemaError):
            store_mod.Store(path)
        assert _directory_image(directory) == image, version
        assert directory.stat().st_mode == dir_mode

        ran: list[int] = []
        statements: list[str] = []
        probe = sqlite3.connect(path)
        probe.set_trace_callback(statements.append)
        try:
            with pytest.raises(FutureSchemaError):
                run_migrations(
                    probe,
                    path,
                    {
                        n: (f"s{n}", lambda c, n=n: ran.append(n))
                        for n in range(1, N + 1)
                    },
                )
        finally:
            probe.close()
        assert ran == []
        assert statements == ["PRAGMA user_version"]
        if journal_mode == "wal":
            conn.close()


# --------------------------------------------------------------------------
# CFG-DATA-DIR-ISOLATION
# --------------------------------------------------------------------------

# Runs in a child interpreter: an audit hook refuses, and records, any open or
# SQLite connect under ``$HOME/.openai4s`` or the account's real
# ``~/.openai4s``, and records each connect under the configured data dir.
_ISOLATION_CHILD = r"""
import json, os, sys

def _home_of_account():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return os.environ["HOME"]

defaults = {
    os.path.realpath(os.path.join(home, ".openai4s"))
    for home in (os.environ["HOME"], _home_of_account())
}
data = os.path.realpath(os.environ["OPENAI4S_DATA_DIR"])
seen = {"default": [], "data": [], "errors": []}

def _under(path, root):
    return path == root or path.startswith(root + os.sep)

def _target(event, args):
    if event not in ("open", "sqlite3.connect") or not args:
        return None
    path = args[0]
    if path is None or isinstance(path, int):
        return None
    path = os.fsdecode(path) if isinstance(path, bytes) else str(path)
    if path.startswith("file:"):
        path = "/" + path[5:].split("?", 1)[0].lstrip("/")
    return os.path.realpath(path)

def _hook(event, args):
    path = _target(event, args)
    if path is None:
        return
    if any(_under(path, root) for root in defaults):
        seen["default"].append([event, path])
        raise PermissionError(f"isolation probe refused {path}")
    if event == "sqlite3.connect" and _under(path, data):
        seen["data"].append(path)

sys.addaudithook(_hook)

from openai4s.cli.main import main
from openai4s.config import get_config
from openai4s.store import Store

def _open_store():
    Store(get_config().db_path).close()

entries = [(argv, lambda argv=argv: main(argv)) for argv in json.loads(sys.argv[1])]
for name, call in [*entries, (["Store"], _open_store)]:
    try:
        call()
    except SystemExit:
        pass
    except Exception as exc:
        seen["errors"].append([name, repr(exc)])
with open(os.environ["INV_ISOLATION_OUT"], "w") as fh:
    json.dump(seen, fh)
"""

_ISOLATION_COMMANDS = [
    ["status"],
    ["url"],
    ["logs"],
    ["user", "list"],
    ["service", "status"],
    ["env", "list"],
]


def test_cfg_data_dir_set_means_no_database_under_the_default_dir(tmp_path):
    """P: with ``OPENAI4S_DATA_DIR`` set, no listed entry point opens a file or
    connects a database under ``~/.openai4s``.

    Domain: 7 entry points run in one child interpreter -- the CLI commands
    ``status``, ``url``, ``logs``, ``user list``, ``service status`` and
    ``env list``, then ``Store(get_config().db_path)`` -- with HOME a scratch
    folder whose ``.openai4s`` holds an older database and an access token.
    An audit hook in the child refuses any open or SQLite connect under that
    folder and under the account's real ``~/.openai4s``; it must record none,
    and must record a connect under the configured data dir (so the hook is
    seen to fire on the path the entry points do use).
    """

    home = tmp_path / "home"
    default = home / ".openai4s"
    default.mkdir(parents=True)
    old = sqlite3.connect(default / "openai4s.db")
    old.execute("CREATE TABLE precious(a TEXT)")
    old.execute("PRAGMA user_version=1")
    old.commit()
    old.close()
    (default / "access-token").write_text("default-instance-token")
    image = _directory_image(default)
    data = tmp_path / "data"
    out = tmp_path / "seen.json"
    repo = Path(__file__).resolve().parents[1]
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("OPENAI4S_")
    }
    env.update(
        HOME=str(home),
        OPENAI4S_DATA_DIR=str(data),
        OPENAI4S_SKIP_DOTENV="1",
        INV_ISOLATION_OUT=str(out),
        PYTHONPATH=os.pathsep.join(
            [str(repo), *filter(None, [os.environ.get("PYTHONPATH")])]
        ),
    )
    done = subprocess.run(
        [sys.executable, "-c", _ISOLATION_CHILD, json.dumps(_ISOLATION_COMMANDS)],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    seen = json.loads(out.read_text())
    assert seen["default"] == [], seen["default"]
    assert seen["errors"] == [], seen["errors"]
    assert str((data / "openai4s.db").resolve()) in seen["data"], seen["data"]
    assert _directory_image(default) == image
