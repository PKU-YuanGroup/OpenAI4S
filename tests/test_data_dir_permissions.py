"""The credential store must not be readable by other local accounts.

The SQLite database holds plaintext credentials (model-profile API keys,
connector env, managed-endpoint tokens) and was created at the process umask —
0644 on most systems, i.e. any local login could read it. Encrypting those
secrets is the real fix; this closes the trivial read in the meantime, and
stops a backup or rsync of ~/.openai4s from carrying world-readable secrets to
wherever it lands.

Asserted against the filesystem rather than against the chmod call, and phrased
as "no group/other bits" rather than "== 0600" so the tests describe exposure
rather than an exact number.
"""

import errno
import os
import stat

import pytest

from openai4s.config import Config
from openai4s.security.permissions import (
    harden_dir,
    harden_file,
    is_owner_only,
    posture,
    verify,
)
from openai4s.store import get_store

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="POSIX modes are not enforced on this platform"
)


def _mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_new_database_is_not_world_readable(tmp_path):
    """The headline regression: the credential DB was born -rw-r--r--."""
    store = get_store(Config(data_dir=tmp_path).db_path)
    assert is_owner_only(store.db_path), oct(_mode(store.db_path))
    assert _mode(store.db_path) == 0o600


def test_database_parent_dir_is_owner_only(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    assert is_owner_only(store.db_path.parent), oct(_mode(store.db_path.parent))


def test_hardening_survives_a_permissive_umask(tmp_path):
    """A permissive umask is exactly the case that produced the exposure, so
    the mode has to be set explicitly rather than inherited from mkdir(mode=)."""
    old = os.umask(0o000)
    try:
        store = get_store(Config(data_dir=tmp_path / "wide").db_path)
        assert _mode(store.db_path) == 0o600
        assert _mode(store.db_path.parent) == 0o700
    finally:
        os.umask(old)


def test_wal_sidecars_are_hardened_too(tmp_path):
    """-wal/-shm carry the same committed rows as the database. Hardening only
    the main file would leave the contents readable through them."""
    from openai4s.security.permissions import harden_db

    db = tmp_path / "x.db"
    db.write_bytes(b"")
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        sidecar.write_bytes(b"")
        os.chmod(sidecar, 0o644)

    assert harden_db(db)
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        assert is_owner_only(sidecar), f"{suffix}: {oct(_mode(sidecar))}"


@pytest.mark.parametrize("euid", [0, 1000])
def test_a_journal_the_store_creates_as_root_goes_to_the_databases_owner(
    tmp_path, monkeypatch, euid
):
    """The Store creates ``openai4s.db-journal`` when an open writes nothing.
    Every write fails for an owner who cannot open the journal, so one made
    while running as root is handed to the database's owner, and only then.
    Run with ``os.geteuid`` and ``os.fchown`` replaced: the suite is not root."""
    from openai4s.store import Store

    db = Config(data_dir=tmp_path).db_path
    Store(db).close()
    journal = db.with_name(db.name + "-journal")
    journal.unlink()  # what a write in SQLite's DELETE default leaves
    handed: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "geteuid", lambda: euid)
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: handed.append((uid, gid)))

    Store(db).close()

    owner = os.stat(db)
    assert journal.is_file()
    assert handed == ([(owner.st_uid, owner.st_gid)] if euid == 0 else [])


def test_a_journal_root_cannot_hand_over_is_not_left_behind(tmp_path, monkeypatch):
    """Running as root, the Store hands the journal it creates to the
    database's owner. When that fails the open fails, and leaves no journal: a
    root-owned one would fail every later write of the owner's. Run with
    ``os.geteuid`` and ``os.fchown`` replaced: the suite is not root."""
    from openai4s.store import Store

    db = Config(data_dir=tmp_path).db_path
    Store(db).close()
    journal = db.with_name(db.name + "-journal")
    journal.unlink()  # what a write in SQLite's DELETE default leaves
    monkeypatch.setattr(os, "geteuid", lambda: 0)

    def refuse(fd, uid, gid):
        raise PermissionError(errno.EPERM, os.strerror(errno.EPERM))

    monkeypatch.setattr(os, "fchown", refuse)

    with pytest.raises(PermissionError):
        Store(db)
    assert not journal.exists()


@pytest.mark.parametrize("case", ["kept", "dangling-link"])
def test_as_root_the_store_hands_over_no_journal_it_did_not_create(
    tmp_path, monkeypatch, case
):
    """Running as root, the Store hands over only a journal it has just
    created. ``O_EXCL`` leaves a name that is taken as it is: the journal the
    Store left, or a symbolic link to a path that does not exist. Without it
    the open would hand the database's owner the journal already there, and
    would follow the link, create the file it names and hand that over. Run
    with ``os.geteuid`` and ``os.fchown`` replaced: the suite is not root."""
    from openai4s.store import Store

    db = Config(data_dir=tmp_path).db_path
    Store(db).close()
    journal = db.with_name(db.name + "-journal")
    assert journal.is_file()  # the journal the Store left
    if case == "dangling-link":
        journal.unlink()
        journal.symlink_to(tmp_path / "elsewhere")
    handed: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(os, "fchown", lambda fd, uid, gid: handed.append((uid, gid)))

    Store(db).close()

    assert handed == []
    assert not (tmp_path / "elsewhere").exists()


@pytest.mark.parametrize(
    "error",
    [errno.EROFS, errno.EACCES, errno.EPERM, errno.ENOSPC],
    ids=errno.errorcode.get,
)
def test_a_refused_journal_fails_the_open_unless_its_directory_is_read_only(
    tmp_path, monkeypatch, error
):
    """A read-only mount (EROFS) or a directory the user may not write to
    (EACCES, or EPERM where it is immutable) refuses the journal the Store
    would create. No SQLite write can create one there either, so there is
    nothing to mask: the Store opens and reads as it did before it kept the
    journal, and creates nothing. Any other error fails the open, as ENOSPC
    does here. Run with ``os.open`` refusing the journal with the error."""
    from openai4s.store import Store

    db = Config(data_dir=tmp_path).db_path
    store = Store(db)
    store.set_setting("journal-probe", "kept")
    store.close()
    journal = db.with_name(db.name + "-journal")
    journal.unlink()  # what a write in SQLite's DELETE default leaves
    real_open = os.open

    def refuse_the_journal(path, flags, *args, **kwargs):
        if os.fspath(path).endswith("-journal"):
            raise OSError(error, os.strerror(error), os.fspath(path))
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", refuse_the_journal)

    if error == errno.ENOSPC:
        with pytest.raises(OSError) as refused:
            Store(db)
        assert refused.value.errno == errno.ENOSPC
    else:
        store = Store(db)
        try:
            assert store.get_setting("journal-probe") == "kept"
        finally:
            store.close()
    assert not journal.exists()


def test_ensure_dirs_hardens_every_subdirectory(tmp_path):
    """artifacts/ and logs/ carry research data and prompts, not just the DB."""
    cfg = Config(data_dir=tmp_path / "data")
    cfg.ensure_dirs()
    assert is_owner_only(cfg.data_dir)
    for sub in ("logs", "artifacts", "tool-results", "compaction-history"):
        assert is_owner_only(cfg.data_dir / sub), sub


def test_harden_dir_and_file_report_the_result(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o777)
    f = tmp_path / "f"
    f.write_text("x")
    os.chmod(f, 0o666)

    assert harden_dir(d) is True
    assert harden_file(f) is True
    assert verify(d, 0o700)
    assert verify(f, 0o600)


def test_harden_reports_false_rather_than_raising_on_a_missing_path(tmp_path):
    """Best-effort by contract: a filesystem that cannot represent the mode
    must not stop the daemon from starting."""
    assert harden_file(tmp_path / "nope") is False


def test_posture_reports_the_truth(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    p = posture(store.db_path.parent, store.db_path)
    assert p["supported"] is True
    assert p["data_dir_owner_only"] is True
    assert p["db_owner_only"] is True


def test_posture_does_not_claim_a_boundary_it_lacks(tmp_path):
    """A path with no hardening applied must report exposed, not assume."""
    wide = tmp_path / "wide"
    wide.mkdir(mode=0o755)
    os.chmod(wide, 0o755)
    p = posture(wide, wide / "absent.db")
    assert p["data_dir_owner_only"] is False
    assert p["db_owner_only"] is False
