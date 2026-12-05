"""One command that says whether this installation can do the work.

Every probe already existed behind a separate route or import, so the person
best placed to need them — someone whose daemon will not start — had nothing
single to run and nothing coherent to paste into a report.

The properties that make it worth having, each pinned below: it works without
the daemon, it separates "degraded" from "cannot proceed", and it never reports
a secret value.
"""

from __future__ import annotations

import importlib
import json
import re
import types
from dataclasses import replace as dataclasses_replace

import pytest

from openai4s import doctor
from openai4s.config import Config, LLMConfig, RoadmapFeatureFlags


def _hosts(text: str) -> set[str]:
    """The host names a text names, each an exact token (not a substring)."""
    return set(re.findall(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", text))


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "skills").mkdir()
    return Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="chatgpt", api_key="test-key", model="test-model"),
    )


def _by_name(result):
    return {c["name"]: c for c in result["checks"]}


def _no_ambient_key(monkeypatch):
    """Clear the suite's fake keys so a no-credential case is really one.

    conftest exports OPENAI4S_LLM_API_KEY for every test, and LLMConfig
    re-resolves from the environment on every `dataclasses.replace` — so
    without this the "no key configured" tests silently have one.
    """
    for var in (
        "OPENAI4S_LLM_API_KEY",
        "OPENAI4S_DEEPSEEK_API_KEY",
        "OPENAI4S_CLAUDE_API_KEY",
        "OPENAI4S_CHATGPT_API_KEY",
    ):
        monkeypatch.delenv(var, raising=False)


# --------------------------------------------------------------------------
# it runs at all, without a daemon
# --------------------------------------------------------------------------


def test_every_probe_reports_without_a_running_daemon(cfg):
    """The situation that motivates running it is usually one where the daemon
    will not start, so a check that needs the server is unavailable exactly
    when it is wanted."""
    result = doctor.report(cfg)
    assert set(_by_name(result)) == {
        "data",
        "model",
        "runtime",
        "isolation",
        "disk",
        "skills",
        "connectors",
        "remote",
        "judgment",
    }
    for check in result["checks"]:
        assert check["status"] in (doctor.OK, doctor.WARN, doctor.FAIL)
        assert check["detail"], f"{check['name']} said nothing"


def test_a_probe_that_raises_becomes_a_finding_not_a_traceback(cfg, monkeypatch):
    """A crash here would deny the report to whoever most needs it."""

    def boom(_cfg):
        raise RuntimeError("probe exploded")

    monkeypatch.setattr(doctor, "_CHECKS", (("disk", boom),))
    result = doctor.report(cfg)

    assert result["status"] == doctor.FAIL
    assert "probe exploded" in result["checks"][0]["detail"]


# --------------------------------------------------------------------------
# degraded is not the same as broken
# --------------------------------------------------------------------------


def test_a_missing_credential_fails_rather_than_warns(cfg):
    """No key means no work can happen at all — that is not a degradation."""
    cfg.llm.api_key = ""
    assert _by_name(doctor.report(cfg))["model"]["status"] == doctor.FAIL


def test_a_configured_model_passes(cfg):
    check = _by_name(doctor.report(cfg))["model"]
    assert check["status"] == doctor.OK
    assert check["facts"]["api_key_configured"] is True


def test_low_disk_fails_because_a_run_would_die_partway(cfg, monkeypatch):
    """Refusing up front beats failing after the expensive part."""
    monkeypatch.setattr(
        doctor.shutil,
        "disk_usage",
        lambda _p: types.SimpleNamespace(total=10**9, used=10**9, free=10**8),
    )
    assert _by_name(doctor.report(cfg))["disk"]["status"] == doctor.FAIL


def test_a_disabled_sandbox_warns_rather_than_fails(cfg, monkeypatch):
    """Usable, and deliberately chosen — but never silent."""
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "off")
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.WARN
    assert "off" in check["detail"]


def test_enforce_without_a_backend_fails(cfg, monkeypatch):
    """`enforce` means refuse, so the doctor must not call it a degradation."""
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")
    monkeypatch.setattr(
        "openai4s.security.sandbox._detect_backend",
        lambda **_kw: (None, None, "no backend here"),
    )
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.FAIL
    assert "no backend here" in check["detail"]


def test_the_overall_status_is_the_worst_check(cfg, monkeypatch):
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "off")  # one warn
    assert doctor.report(cfg)["status"] in (doctor.WARN, doctor.FAIL)

    cfg.llm.api_key = ""  # now also a fail
    assert doctor.report(cfg)["status"] == doctor.FAIL


# --------------------------------------------------------------------------
# it must not leak what it is checking
# --------------------------------------------------------------------------


def test_no_credential_value_appears_anywhere_in_the_report(cfg):
    """Whether a credential is configured is a diagnostic; the credential is
    not. This output is written to be pasted into bug reports."""
    # Assembled at runtime rather than written as a literal: the source
    # credential scan matches on shape, and a realistic-looking key checked
    # into the tree is a finding whether or not it is real. The sentinel still
    # has to be distinctive enough that finding it in the output means the
    # value leaked and nothing else.
    sentinel = "sk-" + "PLEASE-DO-NOT-LEAK" + "-" + ("9" * 24)
    cfg.llm.api_key = sentinel
    result = doctor.report(cfg)

    blob = json.dumps(result) + doctor.render(result)
    assert sentinel not in blob
    assert "PLEASE-DO-NOT-LEAK" not in blob


def test_the_rendered_report_shows_a_remedy_only_where_there_is_a_problem(cfg):
    cfg.llm.api_key = ""
    text = doctor.render(doctor.report(cfg))
    assert "->" in text, "a failing check must say what to do"
    ok_lines = [ln for ln in text.splitlines() if ln.startswith("[ok  ]")]
    assert ok_lines, "this fixture should pass something"
    for line in ok_lines:
        assert "->" not in line


# --------------------------------------------------------------------------
# the CLI contract
# --------------------------------------------------------------------------


def test_the_exit_code_is_the_verdict(monkeypatch, capsys):
    """So a setup script can branch on it instead of grepping prose."""
    cli = importlib.import_module("openai4s.cli.main")

    for status, expected in (
        (doctor.OK, 0),
        (doctor.WARN, 1),
        (doctor.FAIL, 2),
    ):
        monkeypatch.setattr(
            doctor,
            "report",
            lambda _cfg, s=status, **_kw: {"status": s, "checks": []},
        )
        assert cli.main(["doctor"]) == expected
    capsys.readouterr()


def test_an_unusable_data_path_is_reported_rather_than_raised(
    monkeypatch, capsys, tmp_path
):
    """Codex P2: the bootstrap failure doctor exists to diagnose.

    `get_config()` calls `ensure_dirs()`, so an OPENAI4S_DATA_DIR naming a file
    raised on the way in — a traceback instead of the verdict and the documented
    exit code 2, in exactly the situation the command is for.
    """
    cli = importlib.import_module("openai4s.cli.main")
    import openai4s.config as config_mod

    as_file = tmp_path / "data-dir-is-a-file"
    as_file.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(as_file))
    monkeypatch.setattr(config_mod, "_CONFIG", None, raising=False)

    assert cli.main(["doctor", "--json"]) == 2
    parsed = json.loads(capsys.readouterr().out)
    data = {c["name"]: c for c in parsed["checks"]}["data"]
    assert data["status"] == doctor.FAIL
    assert str(as_file) in data["detail"]
    assert data["remedy"], "a failed bootstrap check must say what to do"
    # ...and nothing was created where the file is.
    assert as_file.read_text() == "not a directory"


def test_a_database_from_a_newer_release_fails_the_data_check(
    monkeypatch, capsys, tmp_path
):
    """UPG3-06. `serve` and `run` refuse a data directory whose database schema
    is newer than this release (`future_schema`, exit 2). `doctor` only checked
    that the directory was writable, so the command a user runs after that
    refusal printed "[ok] data usable" and exited 0 -- naming nothing. The
    check must fail the same way, and like the refusal it must not touch the
    database it is diagnosing."""
    import sqlite3

    import openai4s.config as config_mod
    from openai4s.storage.migrations import SCHEMA_VERSION

    cli = importlib.import_module("openai4s.cli.main")
    data_dir = tmp_path / "from-a-newer-release"
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data_dir))
    monkeypatch.setattr(config_mod, "_CONFIG", None, raising=False)
    cfg = Config(data_dir=data_dir)
    cfg.ensure_dirs()
    with sqlite3.connect(cfg.db_path) as db:
        db.execute("CREATE TABLE sentinel(value TEXT)")
        db.execute(f"PRAGMA user_version={SCHEMA_VERSION + 1}")
    before = cfg.db_path.read_bytes()

    assert cli.main(["doctor", "--json"]) == 2
    data = _by_name(json.loads(capsys.readouterr().out))["data"]
    assert data["status"] == doctor.FAIL
    assert "future_schema" in data["detail"]
    assert str(SCHEMA_VERSION + 1) in data["detail"]
    assert data["remedy"], "a failed check must say what to do"
    assert cfg.db_path.read_bytes() == before


# 31 is the version before the last step that can be forced to fail: migration
# 32 creates ``ix_artifacts_project_created``, and a table of that name makes
# the upgrade fail. Later data migrations re-run together with that step, so
# the conflict still fails and a dropped index is still rebuilt.
_OLDER_SCHEMA = 31


def _older_database(db_path, *, conflicting: bool = False) -> None:
    """A real database pinned at ``_OLDER_SCHEMA``.

    With ``conflicting`` the upgrade fails in any process: the name migration
    32's index needs is taken by a table, so the Store rolls back and keeps
    its backup.
    """
    import sqlite3

    from openai4s.store import Store

    Store(db_path).close()
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute("DROP INDEX IF EXISTS ix_artifacts_project_created")
        if conflicting:
            conn.execute("CREATE TABLE ix_artifacts_project_created(x)")
        conn.execute(f"DELETE FROM schema_migrations WHERE version > {_OLDER_SCHEMA}")
        conn.execute(f"PRAGMA user_version = {_OLDER_SCHEMA}")


def _user_version(db_path) -> int:
    import sqlite3

    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        return conn.execute("PRAGMA user_version").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("conflicting", [False, True])
def test_doctor_does_not_upgrade_a_database_from_an_older_release(
    monkeypatch, capsys, tmp_path, conflicting
):
    """UPG5-01 / RB-1. doctor opened the Store read-write, which *is* the
    upgrade: a healthy older database was migrated in place by a command
    documented as a diagnosis, and one whose upgrade fails was migrated,
    rolled back and reported `[ok] data` and "All checks passed" -- the error
    only in `connectors` facts -- while `serve` and `run` refused it with exit
    2. doctor now reads the schema the read-only way and says the upgrade is
    pending; it never performs it."""
    import openai4s.config as config_mod
    from openai4s.storage.migrations import SCHEMA_VERSION

    cli = importlib.import_module("openai4s.cli.main")
    data_dir = tmp_path / "from-an-older-release"
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data_dir))
    monkeypatch.setattr(config_mod, "_CONFIG", None, raising=False)
    cfg = Config(data_dir=data_dir)
    cfg.ensure_dirs()
    _older_database(cfg.db_path, conflicting=conflicting)
    before = cfg.db_path.read_bytes()
    backup = cfg.db_path.with_name(f"openai4s.db.v{_OLDER_SCHEMA}.bak")

    assert cli.main(["doctor", "--json"]) != 0
    result = json.loads(capsys.readouterr().out)
    checks = _by_name(result)
    data = checks["data"]
    assert data["status"] == doctor.WARN
    assert f"schema {_OLDER_SCHEMA}" in data["detail"]
    assert f"schema {SCHEMA_VERSION}" in data["detail"]
    assert "migrat" in data["detail"]
    assert data["remedy"]
    assert data["facts"]["upgrade_pending"] is True
    assert data["facts"]["schema_version"] == _OLDER_SCHEMA
    # No probe opened it and hid what opening it did.
    assert all("connector_store_error" not in c["facts"] for c in result["checks"])

    assert cli.main(["doctor"]) != 0
    assert "All checks passed" not in capsys.readouterr().out

    assert cfg.db_path.read_bytes() == before
    assert _user_version(cfg.db_path) == _OLDER_SCHEMA
    assert not backup.exists()


def test_doctor_fails_the_data_check_after_an_upgrade_that_did_not_complete(
    monkeypatch, capsys, tmp_path
):
    """The operator who runs doctor right after `serve` refused a failed
    upgrade: the kept pre-upgrade backup is the evidence that the attempt did
    not complete, and doctor reports it rather than a usable directory."""
    import os

    import openai4s.config as config_mod
    from openai4s.storage.migrations import MigrationError
    from openai4s.store import Store

    cli = importlib.import_module("openai4s.cli.main")
    data_dir = tmp_path / "failed-upgrade"
    monkeypatch.setenv("OPENAI4S_DATA_DIR", str(data_dir))
    monkeypatch.setattr(config_mod, "_CONFIG", None, raising=False)
    cfg = Config(data_dir=data_dir)
    cfg.ensure_dirs()
    _older_database(cfg.db_path, conflicting=True)
    with pytest.raises(MigrationError):
        Store(cfg.db_path)  # what `serve` / `run` did before exiting 2
    backup = cfg.db_path.with_name(f"openai4s.db.v{_OLDER_SCHEMA}.bak")
    assert backup.exists()
    os.utime(backup, (1_000_000_000, 1_000_000_000))
    before = cfg.db_path.read_bytes()

    assert cli.main(["doctor", "--json"]) == 2
    data = _by_name(json.loads(capsys.readouterr().out))["data"]
    assert data["status"] == doctor.FAIL
    assert str(backup) in data["detail"]
    assert "did not complete" in data["detail"]
    assert data["remedy"]
    assert data["facts"]["kept_backup"] == str(backup)
    assert cfg.db_path.read_bytes() == before
    assert _user_version(cfg.db_path) == _OLDER_SCHEMA
    # Not re-attempted: the kept backup was not rewritten.
    assert backup.stat().st_mtime == 1_000_000_000


def test_a_pending_upgrade_leaves_the_saved_model_settings_unread_not_failed(
    cfg, monkeypatch
):
    """The Settings -> Models key lives in the database doctor no longer
    opens, so "no key configured" would be a guess stated as a failure."""
    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    _older_database(cfg.db_path)

    checks = _by_name(doctor.report(cfg))
    assert checks["model"]["status"] == doctor.WARN
    assert "did not open" in checks["model"]["detail"]
    assert checks["model"]["facts"]["database_settings_read"] is False
    connectors = checks["connectors"]
    assert connectors["facts"]["connector_store_not_read"] == "upgrade_pending"
    assert "configured_connectors" not in connectors["facts"]


def test_a_store_that_cannot_be_opened_is_not_reported_ok_by_connectors(
    cfg, monkeypatch
):
    """RB-1's other half: an open failure was kept in facts under an `ok`."""
    from openai4s.storage.migrations import MigrationError
    from openai4s.store import get_store

    get_store(cfg.db_path)  # a current database: doctor may open it

    def refuse(_path):
        raise MigrationError("the store refused to open")

    monkeypatch.setattr("openai4s.store.get_store", refuse)
    check = _by_name(doctor.report(cfg))["connectors"]
    assert check["status"] == doctor.WARN
    assert "the store refused to open" in check["detail"]


def test_a_database_that_needs_recovery_is_not_opened_by_doctor(cfg, monkeypatch):
    """A hot journal hides the schema version from a read-only handle, and the
    read-write open that recovers it would also upgrade an older database."""
    import openai4s.storage.migrations as migrations
    from openai4s.store import Store

    Store(cfg.db_path).close()
    monkeypatch.setattr(migrations, "preflight_schema", lambda *_a, **_k: None)
    opened = []
    monkeypatch.setattr(
        "openai4s.store.get_store", lambda path: opened.append(path) or None
    )

    checks = _by_name(doctor.report(cfg))
    assert checks["data"]["status"] == doctor.WARN
    assert "interrupted write" in checks["data"]["detail"]
    assert opened == []


def test_the_journal_the_store_keeps_is_not_an_interrupted_write(cfg):
    """The Store keeps ``openai4s.db-journal`` at 0 bytes between writes. A
    journal SQLite took for hot would hide the version from the read-only
    probe, and doctor would report an interrupted write on every run."""
    from openai4s.store import Store

    Store(cfg.db_path).close()
    journal = cfg.db_path.with_name(cfg.db_path.name + "-journal")
    assert journal.stat().st_size == 0

    assert doctor.unopened_database(cfg) is None
    data = _by_name(doctor.report(cfg))["data"]
    assert data["status"] == doctor.OK, data["detail"]
    assert journal.is_file() and journal.stat().st_size == 0


def test_a_database_whose_version_could_not_be_read_is_not_opened_by_doctor(
    cfg, monkeypatch
):
    """The guard failed open on everything but a newer schema or a read-only
    refusal. SQLITE_BUSY past the timeout -- an older daemon mid-commit -- is
    an OperationalError, and the model and connectors checks then opened the
    database read-write, which upgrades an older one once it gets the lock."""
    import sqlite3

    import openai4s.storage.migrations as migrations
    from openai4s.store import Store

    Store(cfg.db_path).close()

    def busy(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(migrations, "preflight_schema", busy)
    opened = []
    monkeypatch.setattr(
        "openai4s.store.get_store", lambda path: opened.append(path) or None
    )

    result = doctor.report(cfg)
    checks = _by_name(result)
    assert opened == []
    assert checks["data"]["status"] == doctor.FAIL
    assert "database is locked" in checks["data"]["detail"]
    connectors = checks["connectors"]
    assert connectors["facts"]["connector_store_not_read"] == "unreadable"
    assert connectors["status"] == doctor.WARN
    assert "database is locked" in connectors["detail"]
    assert result["status"] == doctor.FAIL


def test_the_upgrade_guide_says_doctor_does_not_migrate_and_fails_after_a_failed_one():
    """The guide says which commands upgrade the database. Both halves must
    keep doctor out of that list and say what it reports instead."""
    from pathlib import Path

    docs = Path(__file__).resolve().parent.parent / "docs"
    english = " ".join((docs / "upgrading.md").read_text("utf-8").split())
    chinese = " ".join((docs / "upgrading_zh.md").read_text("utf-8").split())
    assert "`openai4s doctor` does not: it reads the schema version" in english
    assert "`openai4s doctor` fails its data check (exit 2)" in english
    assert "`openai4s doctor` 不会" in chinese
    assert "`openai4s doctor` 的 data 检查会失败（退出码 2）" in chinese
    # The support bundle is the other diagnosis command, and it does not
    # migrate either.
    assert "`openai4s diagnostics` does not either" in english
    assert "`openai4s diagnostics` 也不会" in chinese


def test_an_unwritable_data_directory_is_reported_as_fail(cfg, tmp_path):
    """The other half: the path is a directory, and nothing may write to it."""
    locked = tmp_path / "locked"
    locked.mkdir(mode=0o500)
    try:
        result = doctor.report(dataclasses_replace(cfg, data_dir=locked))
        check = _by_name(result)["data"]
        assert check["status"] == doctor.FAIL
        assert "writable" in check["detail"]
    finally:
        locked.chmod(0o700)


def test_a_usable_data_directory_passes(cfg):
    assert _by_name(doctor.report(cfg))["data"]["status"] == doctor.OK


def test_the_json_form_is_machine_readable(monkeypatch, capsys):
    cli = importlib.import_module("openai4s.cli.main")

    monkeypatch.setattr(
        doctor,
        "report",
        lambda _cfg, **_kw: {
            "status": doctor.OK,
            "checks": [
                {
                    "name": "model",
                    "status": doctor.OK,
                    "detail": "d",
                    "remedy": "",
                    "facts": {},
                }
            ],
        },
    )
    assert cli.main(["doctor", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed["status"] == doctor.OK
    assert parsed["checks"][0]["name"] == "model"


# --------------------------------------------------------------------------
# a diagnostic that disagrees with the runtime is worse than none
# --------------------------------------------------------------------------


def test_a_model_configured_only_in_the_ui_is_not_reported_as_missing(cfg, monkeypatch):
    """The regression.

    The daemon boots with no key — that is the documented path — and the model
    is configured from Settings → Models, which writes to the store. Reading
    `cfg.llm` alone therefore diagnosed `model FAIL` on an installation that
    worked, sending the user to fix something that was not broken.
    """
    from openai4s.store import get_store

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    store = get_store(cfg.db_path)
    store.set_setting("llm_provider", "claude")
    store.set_setting("llm_model", "claude-sonnet-5")
    store.set_secret_setting("llm_api_key", "sk-configured-in-the-ui", scope="llm")

    check = _by_name(doctor.report(cfg))["model"]
    assert check["status"] == doctor.OK
    assert check["facts"]["provider"] == "claude"
    assert check["facts"]["model"] == "claude-sonnet-5"
    assert "sk-configured-in-the-ui" not in json.dumps(check)


def test_a_local_endpoint_needs_no_credential(cfg, monkeypatch):
    """Ollama, LM Studio, vLLM and llama.cpp authenticate by being unreachable
    from anywhere else. Demanding a key from them demands a credential that
    does not exist."""
    from openai4s.store import get_store

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    store = get_store(cfg.db_path)
    store.set_setting("llm_base_url", "http://127.0.0.1:11434/v1")

    check = _by_name(doctor.report(cfg))["model"]
    assert check["status"] == doctor.OK
    assert check["facts"]["endpoint_is_local"] is True
    assert check["facts"]["api_key_configured"] is False


def test_a_dot_local_endpoint_needs_no_credential(cfg, monkeypatch):
    """The runtime allows keyless for `.local`/private/docker hosts too, so
    doctor must not report a working keyless setup as a model failure."""
    from openai4s.store import get_store

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    store = get_store(cfg.db_path)
    store.set_setting("llm_base_url", "http://ollama.local:11434/v1")

    check = _by_name(doctor.report(cfg))["model"]
    assert check["status"] in (doctor.OK, doctor.WARN)
    assert check["facts"]["endpoint_is_local"] is True


def test_a_local_endpoint_with_embedded_credentials_is_redacted(cfg, monkeypatch):
    """doctor output is meant to be pasted into a bug report. A local endpoint
    can carry credentials in its userinfo or query; the diagnostic must not print
    them."""
    from openai4s.store import get_store

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    store = get_store(cfg.db_path)
    store.set_setting(
        "llm_base_url", "http://user:sup3r-secret@127.0.0.1:11434/v1?token=abc123"
    )

    check = _by_name(doctor.report(cfg))["model"]
    blob = json.dumps(check)
    assert "sup3r-secret" not in blob, "an embedded password leaked into the report"
    assert "abc123" not in blob, "a query-string token leaked into the report"
    assert "user:" not in check["detail"]
    # The routable part is still there so the endpoint remains identifiable.
    assert "127.0.0.1:11434" in check["detail"]


def test_a_fresh_install_with_only_the_base_env_recommends_setup(cfg, monkeypatch):
    """`discover_environments()` always seeds a synthetic `base`, so a check for
    "no prebuilt environment" that tested emptiness never fired — a fresh install
    with a system Rscript reported OK and never told the user to run setup."""
    import types

    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [types.SimpleNamespace(name="base", rscript=None)],
    )
    monkeypatch.setattr(
        "openai4s.kernel.r_kernel.resolve_r_interpreter",
        lambda *a, **k: "/usr/local/bin/Rscript",
    )

    check = _by_name(doctor.report(cfg))["runtime"]
    assert check["status"] == doctor.WARN
    assert "no managed environment built" in check["detail"]
    assert check["remedy"], "a fresh install must be told to run setup"
    assert check["facts"]["prebuilt_environments"] == 0


@pytest.mark.parametrize(
    ("state", "expected_status"),
    [("ready", doctor.OK), ("needs_repair", doctor.FAIL)],
)
def test_stage1_doctor_runtime_uses_the_same_readiness_gate(
    cfg, monkeypatch, state, expected_status
):
    enabled = dataclasses_replace(
        cfg,
        roadmap_features=RoadmapFeatureFlags(stage1_trusted_delivery=True),
    )
    ready = state == "ready"
    plan = ["openai4s", "env", "plan", "python", "r", "--repair"]
    apply = ["openai4s", "env", "apply", "python", "r", "--repair"]
    projection = {
        "schema_version": 1,
        "enabled": True,
        "profile": "standard",
        "state": state,
        "ready": ready,
        "reason": None if ready else "environment_incomplete",
        "checked_locally": True,
        "network_contacted": False,
        "mutation_performed": False,
        "requirements_digest": "sha256:" + "c" * 64,
        "required_environments": ["python", "r"],
        "missing_environments": [],
        "missing_packages": {} if ready else {"python": ["numpy"]},
        "environments": [],
        "remediation": (
            None
            if ready
            else {
                "kind": "managed_generation_repair",
                "plan_argv": plan,
                "apply_argv": apply,
                "commands": [
                    {"label": "plan", "argv": plan, "command": " ".join(plan)},
                    {"label": "apply", "argv": apply, "command": " ".join(apply)},
                ],
                "requires_explicit_action": True,
            }
        ),
    }
    monkeypatch.setattr(
        "openai4s.kernel.readiness.standard_profile_readiness",
        lambda **_kwargs: projection,
    )

    check = doctor._runtime(enabled)

    assert check.status == expected_status
    assert check.facts["standard_profile_readiness"] is projection
    if ready:
        assert "standard profile ready" in check.detail
    else:
        assert "python: numpy" in check.detail
        assert "openai4s env plan python r --repair" in check.detail
        assert "openai4s env apply python r --repair" in check.detail


def test_flag_off_doctor_preserves_legacy_runtime_probe(cfg, monkeypatch):
    def forbidden_readiness(**_kwargs):
        raise AssertionError("flag-off doctor performed the Stage 1 readiness probe")

    monkeypatch.setattr(
        "openai4s.kernel.readiness.standard_profile_readiness",
        forbidden_readiness,
    )
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *args, **kwargs: [types.SimpleNamespace(name="base", rscript=None)],
    )
    monkeypatch.setattr(
        "openai4s.kernel.r_kernel.resolve_r_interpreter",
        lambda *args, **kwargs: None,
    )

    check = doctor._runtime(cfg)

    assert check.status == doctor.WARN
    assert "standard_profile_readiness" not in check.facts
    assert check.facts["prebuilt_environments"] == 0


def test_a_remote_endpoint_without_a_key_still_fails(cfg, monkeypatch):
    """The loopback exemption must not become a blanket one."""
    from openai4s.store import get_store

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    store = get_store(cfg.db_path)
    store.set_setting("llm_base_url", "https://api.example.com/v1")

    check = _by_name(doctor.report(cfg))["model"]
    assert check["status"] == doctor.FAIL


def test_the_doctor_and_the_runtime_resolve_the_same_model(cfg):
    """The whole point: two implementations of one question is how they came
    to disagree. There is now one, and both call it."""
    from openai4s.llm.resolve import resolve_llm_config
    from openai4s.store import get_store

    store = get_store(cfg.db_path)
    store.set_setting("llm_provider", "claude")
    store.set_setting("llm_model", "claude-opus-4-8")

    resolved = resolve_llm_config(cfg.llm, store)
    check = _by_name(doctor.report(cfg))["model"]
    assert check["facts"]["provider"] == resolved.provider
    assert check["facts"]["model"] == resolved.model


def test_a_saved_model_that_overrides_the_environment_is_named_as_such(
    tmp_path, monkeypatch
):
    """CLI-8. `openai4s init` (or Settings -> Models) saves the model, and a
    saved model is read before `OPENAI4S_LLM_MODEL`. doctor printed the model
    without its origin, so editing `.env` changed nothing and nothing said why.
    """
    from openai4s.store import get_store

    monkeypatch.setenv("OPENAI4S_LLM_MODEL", "model-from-env")
    (tmp_path / "skills").mkdir()
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="chatgpt", api_key="test-key")
    )
    assert cfg.llm.model == "model-from-env"

    from_env = _by_name(doctor.report(cfg))["model"]
    assert from_env["facts"]["model_source"] == "environment"
    assert "from OPENAI4S_LLM_MODEL" in from_env["detail"]
    assert "model_overrides_env" not in from_env["facts"]

    get_store(cfg.db_path).set_setting("llm_model", "model-saved-by-init")

    saved = _by_name(doctor.report(cfg))["model"]
    assert saved["status"] == doctor.OK
    assert saved["facts"]["model"] == "model-saved-by-init"
    assert saved["facts"]["model_source"] == "settings"
    assert saved["facts"]["model_overrides_env"] == "OPENAI4S_LLM_MODEL"
    assert "model-saved-by-init" in saved["detail"]
    assert "overrides OPENAI4S_LLM_MODEL='model-from-env'" in saved["detail"]


def test_a_provider_default_model_is_reported_as_the_default(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI4S_LLM_MODEL", raising=False)
    (tmp_path / "skills").mkdir()
    cfg = Config(
        data_dir=tmp_path, llm=LLMConfig(provider="chatgpt", api_key="test-key")
    )

    check = _by_name(doctor.report(cfg))["model"]
    assert check["facts"]["model_source"] == "default"
    assert "(provider default)" in check["detail"]


# --------------------------------------------------------------------------
# CLI-1: a configured key is not a working key
# --------------------------------------------------------------------------


def _transport_error(status=None):
    from openai4s.llm.models import TransportError

    # The message deliberately looks like a provider echoing the credential:
    # nothing of it may reach the report.
    return TransportError(
        "LLM HTTP error: invalid key test-key", provider="chatgpt", status=status
    )


def _refusing(status=None):
    def send(_llm):
        raise _transport_error(status)

    return send


def test_without_a_request_the_model_line_says_the_key_is_not_verified(cfg):
    """The configuration-only form (the web Diagnostics route, and the CLI
    without `--network`)."""
    check = _by_name(doctor.report(cfg))["model"]
    assert check["status"] == doctor.OK
    assert "not verified" in check["detail"]
    assert "doctor --network" in check["detail"]
    assert "live_check" not in check["facts"]


def test_a_key_the_provider_accepts_is_reported_as_verified(cfg):
    seen = []
    result = doctor.report(cfg, live_model=seen.append)

    check = _by_name(result)["model"]
    assert check["status"] == doctor.OK
    assert "credential verified" in check["detail"]
    assert "not verified" not in check["detail"]
    assert check["facts"]["live_check"] == "ok"
    # Exactly one request, for the model the report names.
    assert [llm.model for llm in seen] == ["test-model"]


@pytest.mark.parametrize("status", [401, 403])
def test_a_key_the_provider_rejects_fails_in_words(cfg, status):
    """The finding: a wrong key printed `credential configured` and `All
    checks passed.`, and the 401 only arrived with the first `run`."""
    result = doctor.report(cfg, live_model=_refusing(status))

    check = _by_name(result)["model"]
    assert result["status"] == doctor.FAIL
    assert check["status"] == doctor.FAIL
    assert "rejected the configured API key" in check["detail"]
    assert f"HTTP {status}" in check["detail"]
    assert "openai4s init" in check["remedy"]
    assert check["facts"]["live_check"] == "auth_failed"
    assert "All checks passed" not in doctor.render(result)


def test_a_model_the_endpoint_does_not_serve_fails_in_words(cfg):
    result = doctor.report(cfg, live_model=_refusing(404))

    check = _by_name(result)["model"]
    assert check["status"] == doctor.FAIL
    assert "has no model 'test-model'" in check["detail"]
    assert "--model" in check["remedy"]
    assert check["facts"]["live_check"] == "model_not_found"


@pytest.mark.parametrize(
    ("status", "outcome"), [(429, "inconclusive"), (503, "inconclusive")]
)
def test_an_answer_that_settles_nothing_warns_rather_than_fails(cfg, status, outcome):
    check = _by_name(doctor.report(cfg, live_model=_refusing(status)))["model"]
    assert check["status"] == doctor.WARN
    assert f"HTTP {status}" in check["detail"]
    assert check["facts"]["live_check"] == outcome


def test_an_unreachable_provider_warns_and_says_how_to_skip_it(cfg):
    """doctor stays usable without a network: a dead connection is a warning
    that says nothing was verified, never a traceback and never `ok`."""
    check = _by_name(doctor.report(cfg, live_model=_refusing(None)))["model"]
    assert check["status"] == doctor.WARN
    assert "could not reach" in check["detail"]
    assert "without `--network`" in check["remedy"]
    assert check["facts"]["live_check"] == "unreachable"


def test_a_failed_request_never_repeats_what_the_provider_said(cfg):
    for status in (401, 404, 500, None):
        result = doctor.report(cfg, live_model=_refusing(status))
        blob = json.dumps(result) + doctor.render(result)
        assert "test-key" not in blob
        assert "invalid key" not in blob


def _must_not_send(_llm):
    raise AssertionError("no request may be sent here")


def test_disabled_networking_skips_the_request_and_says_so(cfg, monkeypatch):
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "0")
    check = _by_name(doctor.report(cfg, live_model=_must_not_send))["model"]
    assert check["status"] == doctor.OK
    assert "not verified: networking is disabled" in check["detail"]
    assert check["facts"]["live_check"] == "skipped"


def test_no_request_is_sent_without_a_key_or_to_a_keyless_endpoint(cfg, monkeypatch):
    from openai4s.store import get_store

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    missing = _by_name(doctor.report(cfg, live_model=_must_not_send))["model"]
    assert missing["status"] == doctor.FAIL

    get_store(cfg.db_path).set_setting("llm_base_url", "http://127.0.0.1:11434/v1")
    local = _by_name(doctor.report(cfg, live_model=_must_not_send))["model"]
    assert local["status"] == doctor.OK
    assert local["facts"]["endpoint_is_local"] is True


def test_the_test_request_is_one_small_bounded_call(cfg, monkeypatch):
    """`send_test_request` through the real client, with the transport
    injected: one POST, a handful of tokens, a deadline of seconds."""
    import openai4s.llm as llm_api

    calls = []

    def fake_post_json(url, payload, headers, timeout, **_kw):
        calls.append((url, payload, headers, timeout))
        return {
            "choices": [{"message": {"role": "assistant", "content": "ok"}}],
            "usage": {"prompt_tokens": 9, "completion_tokens": 1},
        }

    def no_stream(*_a, **_kw):
        raise AssertionError("the test request must not stream")

    monkeypatch.setattr(llm_api, "_post_json", fake_post_json)
    monkeypatch.setattr(llm_api, "_post_sse", no_stream)

    doctor.send_test_request(cfg.llm)

    assert len(calls) == 1
    url, payload, headers, timeout = calls[0]
    assert url.endswith("/chat/completions")
    assert payload["model"] == "test-model"
    assert 0 < int(payload.get("max_tokens") or payload["max_completion_tokens"]) <= 16
    assert "test-key" in json.dumps(headers)
    assert timeout <= 20


def test_the_cli_sends_the_request_only_with_network(monkeypatch, capsys):
    """`--network` is the one switch for everything that leaves the machine:
    the provider test request rides on it together with the science-host
    probes, and a plain `doctor` sends nothing."""
    cli = importlib.import_module("openai4s.cli.main")
    seen = []

    def fake_report(_cfg, *, network=False, live_model=None, language="en"):
        seen.append((network, live_model))
        return {"status": doctor.OK, "checks": []}

    monkeypatch.setattr(doctor, "report", fake_report)

    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--network"]) == 0
    capsys.readouterr()
    assert seen == [(False, None), (True, doctor.send_test_request)]


def test_doctor_help_documents_its_exit_status_and_the_request(capsys):
    cli = importlib.import_module("openai4s.cli.main")

    with pytest.raises(SystemExit):
        cli.main(["doctor", "--help"])
    text = capsys.readouterr().out
    assert "exit status:" in text
    for line in ("0  every check passed", "1  usable", "2  not ready"):
        assert line in text
    assert "--network" in text
    assert "--offline" not in text


def test_r_is_resolved_the_way_the_r_kernel_resolves_it(cfg, monkeypatch):
    """`shutil.which("Rscript")` reported "R cells will not run" on exactly the
    installations `openai4s setup` had just built an R environment for: a conda
    env's bin directory is not on the daemon's PATH."""
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [
            types.SimpleNamespace(name="py", rscript=None),
            types.SimpleNamespace(name="r", rscript="/opt/envs/r/bin/Rscript"),
        ],
    )
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)

    check = _by_name(doctor.report(cfg))["runtime"]
    assert check["status"] == doctor.OK
    assert check["facts"]["rscript"] is True
    assert check["facts"]["rscript_path"] == "/opt/envs/r/bin/Rscript"


def test_no_r_anywhere_still_warns(cfg, monkeypatch):
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [types.SimpleNamespace(name="py", rscript=None)],
    )
    monkeypatch.setattr("openai4s.kernel.r_kernel.shutil.which", lambda _n: None)

    check = _by_name(doctor.report(cfg))["runtime"]
    assert check["status"] == doctor.WARN
    assert "R cells will not run" in check["detail"]


def test_no_prebuilt_env_but_r_on_path_does_not_claim_r_is_dead(cfg, monkeypatch):
    """The R channel does not need a conda env: the resolver falls back to PATH
    and `r_worker.R` runs against a system Rscript. Reporting "R cells will not
    run" whenever no env is built named an interpreter the kernel *would* use as
    unavailable."""
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "openai4s.kernel.r_kernel.resolve_r_interpreter",
        lambda *a, **k: "/usr/local/bin/Rscript",
    )

    check = _by_name(doctor.report(cfg))["runtime"]
    assert check["status"] == doctor.WARN  # still no Python env built
    assert "R cells will not run" not in check["detail"]
    assert "/usr/local/bin/Rscript" in check["detail"]
    assert check["facts"]["rscript_path"] == "/usr/local/bin/Rscript"


def test_no_prebuilt_env_and_no_r_still_says_r_will_not_run(cfg, monkeypatch):
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [],
    )
    monkeypatch.setattr(
        "openai4s.kernel.r_kernel.resolve_r_interpreter",
        lambda *a, **k: None,
    )

    check = _by_name(doctor.report(cfg))["runtime"]
    assert check["status"] == doctor.WARN
    assert "R cells will not run" in check["detail"]


def test_a_backend_whose_self_test_fails_is_not_reported_active(cfg, monkeypatch):
    """The most important thing this command can get wrong before a release.

    `bwrap` installed but unprivileged user namespaces disabled, or a Seatbelt
    profile the OS rejects, both leave a host where the runtime degrades in
    `auto` and refuses to start in `enforce` — while this check said "active"
    and the gate that reads it saw nothing.
    """
    from openai4s.security.sandbox import KernelSandbox, SandboxStatus

    def failing_sandbox(_workspace, **_kw):
        return KernelSandbox(
            status=SandboxStatus(
                mode="auto",
                state="degraded",
                backend="bwrap",
                enforced=False,
                self_test_passed=False,
                network_policy="not_enforced",
                workspace=str(_workspace),
                temp_dir=None,
                detail="self-test could not create a user namespace",
                warning="user namespaces are disabled by this kernel",
            )
        )

    monkeypatch.setattr(
        "openai4s.security.sandbox.create_kernel_sandbox", failing_sandbox
    )
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.WARN
    assert check["facts"]["self_test_passed"] is False
    assert "self-test failed" in check["detail"]
    assert "user namespaces" in check["detail"]


def test_enforce_with_a_failing_self_test_fails(cfg, monkeypatch):
    from openai4s.security.sandbox import SandboxUnavailableError

    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")

    def refusing(_workspace, **_kw):
        raise SandboxUnavailableError("self-test failed under enforce")

    monkeypatch.setattr("openai4s.security.sandbox.create_kernel_sandbox", refusing)
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.FAIL
    assert "self-test failed under enforce" in check["detail"]


def test_the_real_network_kill_switch_is_what_decides_connector_reach(cfg, monkeypatch):
    """The global switch is OPENAI4S_ALLOW_NETWORK. OPENAI4S_EGRESS selects
    whether an *allowlist* is enforced, and its default `off` means fail-open —
    so reading `off` as "offline" inverted both answers at once."""
    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "0")
    check = _by_name(doctor.report(cfg))["connectors"]
    assert check["status"] == doctor.WARN
    assert check["facts"]["network_allowed"] is False
    assert "OPENAI4S_ALLOW_NETWORK" in check["detail"]


def test_the_default_egress_mode_is_not_reported_as_offline(cfg, monkeypatch):
    """`OPENAI4S_EGRESS=off` is the default and means the allowlist is not
    enforced — everything is reachable."""
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    check = _by_name(doctor.report(cfg))["connectors"]
    assert check["status"] == doctor.OK
    assert check["facts"]["egress_mode"] == "off"
    assert check["facts"]["network_allowed"] is True


def test_an_enforced_allowlist_is_reported_as_such(cfg, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.delenv("OPENAI4S_ALLOW_NETWORK", raising=False)
    check = _by_name(doctor.report(cfg))["connectors"]
    assert check["status"] == doctor.OK
    assert "allowlist enforced" in check["detail"]


def test_allowlist_fails_isolation_when_the_sandbox_is_off(cfg, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "off")
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.FAIL
    assert check["detail"].startswith("egress_boundary_unavailable:")
    assert "OPENAI4S_EGRESS=off" in check["remedy"]
    assert "Seatbelt" in check["remedy"] or "bubblewrap" in check["remedy"]


def test_allowlist_keeps_the_detail_of_a_check_that_already_failed(cfg, monkeypatch):
    """A failed self-test keeps its own sentence; the code is only a prefix."""

    from openai4s.security.sandbox import SandboxUnavailableError

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")

    def refusing(_workspace, **_kwargs):
        raise SandboxUnavailableError("self-test failed under enforce")

    monkeypatch.setattr("openai4s.security.sandbox.create_kernel_sandbox", refusing)
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.FAIL
    assert check["detail"].startswith("egress_boundary_unavailable:")
    assert "self-test failed under enforce" in check["detail"]
    assert "could not be established" in check["detail"]
    assert "Install bubblewrap" in check["remedy"]
    assert "OPENAI4S_EGRESS=off" not in check["remedy"]
    assert "admits a new Cell" not in check["detail"]


def test_allowlist_keeps_a_proven_sandbox_and_fails_raw_network(cfg, monkeypatch):
    from openai4s.security.sandbox import KernelSandbox, SandboxStatus

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "enforce")

    def proven(workspace, **_kwargs):
        return KernelSandbox(
            status=SandboxStatus(
                mode="enforce",
                state="enabled",
                backend="seatbelt",
                enforced=True,
                self_test_passed=True,
                network_policy="blocked",
                workspace=str(workspace),
                temp_dir=None,
                detail="proven",
            )
        )

    monkeypatch.setattr("openai4s.security.sandbox.create_kernel_sandbox", proven)
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.OK

    def raw_allowed(workspace, **_kwargs):
        return KernelSandbox(
            status=SandboxStatus(
                mode="enforce",
                state="enabled",
                backend="seatbelt",
                enforced=True,
                self_test_passed=True,
                network_policy="raw_allowed",
                workspace=str(workspace),
                temp_dir=None,
                detail="raw network escape hatch",
            )
        )

    monkeypatch.setattr("openai4s.security.sandbox.create_kernel_sandbox", raw_allowed)
    check = _by_name(doctor.report(cfg))["isolation"]
    assert check["status"] == doctor.FAIL
    assert "egress_boundary_unavailable" in check["detail"]


# --------------------------------------------------------------------------
# "all checks passed" beside an unreachable database (usability review SET-2)
# --------------------------------------------------------------------------


def _env(name, *, builtin=True, rscript=None):
    return types.SimpleNamespace(name=name, builtin=builtin, rscript=rscript)


def test_a_users_own_conda_environments_are_not_counted_as_managed(cfg, monkeypatch):
    """Discovery lists personal conda environments so a person can pick one.
    Counting them reported "3 prebuilt environment(s) available" on a machine
    where the wizard said, correctly, that the managed ones did not exist."""
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [
            _env("base"),
            _env("lab_env", builtin=False),
            _env("work", builtin=False),
            _env("stats", builtin=False, rscript="/opt/envs/stats/bin/Rscript"),
        ],
    )
    monkeypatch.setattr(
        "openai4s.kernel.r_kernel.resolve_r_interpreter",
        lambda *a, **k: "/opt/envs/stats/bin/Rscript",
    )

    check = _by_name(doctor.report(cfg))["runtime"]

    assert check["status"] == doctor.WARN
    assert "no managed environment built" in check["detail"]
    assert "3 local conda environment(s)" in check["detail"]
    assert "prebuilt environment(s) available" not in check["detail"]
    assert check["facts"]["prebuilt_environments"] == 0
    assert check["facts"]["local_environments"] == 3
    assert check["remedy"] == doctor.MISSING_ENVIRONMENTS_REMEDY
    assert "`openai4s setup`" in check["remedy"]


def test_built_in_managed_and_local_environments_are_told_apart(cfg, monkeypatch):
    monkeypatch.setattr(
        "openai4s.kernel.environments.discover_environments",
        lambda *a, **k: [
            _env("base"),
            _env("python"),
            _env("r", rscript="/opt/envs/r/bin/Rscript"),
            _env("lab_env", builtin=False),
        ],
    )
    monkeypatch.setattr(doctor.shutil, "which", lambda _name: None)

    check = _by_name(doctor.report(cfg))["runtime"]

    assert check["status"] == doctor.OK
    assert "built-in interpreter + 2 managed environment(s)" in check["detail"]
    assert "1 local conda environment(s)" in check["detail"]
    assert check["facts"]["prebuilt_environments"] == 2
    assert check["facts"]["local_environments"] == 1


def test_the_default_run_probes_nothing_and_says_so(cfg, monkeypatch):
    """Ten databases being built in is not ten databases being reachable, and
    an offline run cannot know. It must not let `ok` be read as connected."""

    def forbidden(*_a, **_k):
        raise AssertionError("the default doctor run contacted the network")

    monkeypatch.setattr(doctor, "probe_science_hosts", forbidden)
    monkeypatch.setattr("openai4s.webtools.web_probe", forbidden)

    result = doctor.report(cfg)
    check = _by_name(result)["connectors"]

    assert check["status"] == doctor.OK
    assert "reachability not probed" in check["detail"]
    assert "openai4s doctor --network" in check["detail"]
    assert check["facts"]["reachability_probed"] is False
    assert "reachability" not in check["facts"]


@pytest.mark.stubbed_backend
def test_the_network_probe_reports_an_unreachable_database_per_host(cfg, monkeypatch):
    """The reviewed machine: RCSB failed its TLS handshake while doctor printed
    "All checks passed"."""
    asked = []
    tls_error = "TLS certificate for search.rcsb.org could not be verified"

    def web_probe(url, *, timeout=15.0, user_agent=None):
        asked.append(url)
        if "rcsb" in url:
            return {"url": url, "status": 0, "exists": False, "error": tls_error}
        return {"url": url, "status": 200, "location": "", "exists": True}

    monkeypatch.setenv("OPENAI4S_ALLOW_NETWORK", "1")
    monkeypatch.setattr("openai4s.webtools.web_probe", web_probe)

    result = doctor.report(cfg, network=True)
    check = _by_name(result)["connectors"]

    assert sorted(asked) == sorted(
        f"https://{host}/" for host in doctor.SCIENCE_HOSTS.values()
    )
    assert check["status"] == doctor.WARN
    assert "9 of 10 reachable (unreachable: pdb)" in check["detail"]
    assert check["facts"]["reachability_probed"] is True
    assert check["facts"]["reachability"]["pdb"] == {
        "host": "search.rcsb.org",
        "reachable": False,
        "error": tls_error,
    }
    assert check["facts"]["reachability"]["uniprot"] == {
        "host": "rest.uniprot.org",
        "reachable": True,
        "http_status": 200,
    }
    assert result["status"] != doctor.OK

    text = doctor.render(result)
    assert "All checks passed." not in text
    [pdb_line] = [
        line for line in text.splitlines() if {"search.rcsb.org"} <= _hosts(line)
    ]
    assert "FAIL" in pdb_line and tls_error in pdb_line
    [uniprot_line] = [
        line for line in text.splitlines() if {"rest.uniprot.org"} <= _hosts(line)
    ]
    assert "HTTP 200" in uniprot_line


def test_any_http_answer_is_reachable_and_a_refusal_is_not():
    """A 404 for `/` still proves DNS, TCP and TLS. A guard that refuses the
    request (egress allowlist, SSRF) is an answer too, not a crash."""

    def probe(url, *, timeout):
        if "zenodo" in url:
            raise RuntimeError("egress allowlist: zenodo.org is not granted")
        return {"url": url, "status": 404, "exists": False}

    answers = doctor.probe_science_hosts(probe)

    assert set(answers) == set(doctor.SCIENCE_HOSTS)
    assert answers["zenodo"]["reachable"] is False
    assert "not granted" in answers["zenodo"]["error"]
    assert answers["pubchem"] == {
        "host": "pubchem.ncbi.nlm.nih.gov",
        "reachable": True,
        "http_status": 404,
    }


@pytest.mark.stubbed_backend
def test_a_timed_out_host_gets_one_retry_before_it_is_called_unreachable():
    """A slow host is not a missing one: rest.ensembl.org answered in 7.6 s on
    one try and missed the 10 s budget on others, and doctor reported a host
    that works as unreachable."""
    import threading

    calls: dict[str, int] = {}
    lock = threading.Lock()

    def probe(url, *, timeout):
        assert timeout == doctor._PROBE_TIMEOUT_S
        with lock:
            calls[url] = calls.get(url, 0) + 1
            n = calls[url]
        if "ensembl" in url and n == 1:
            # The URLError shape web_probe returns for a connect timeout.
            return {"url": url, "status": 0, "exists": False, "error": "timed out"}
        return {"url": url, "status": 200, "exists": True}

    answers = doctor.probe_science_hosts(probe)

    assert answers["ensembl"] == {
        "host": "rest.ensembl.org",
        "reachable": True,
        "http_status": 200,
        "attempts": 2,
    }
    assert calls["https://rest.ensembl.org/"] == 2
    assert all(n == 1 for url, n in calls.items() if "ensembl" not in url)
    result = {"status": doctor.OK, "checks": [_reachability_check(answers)]}
    [line] = [l for l in doctor.render(result).splitlines() if "ensembl" in l]
    assert "HTTP 200 (after one timeout)" in line


@pytest.mark.stubbed_backend
def test_a_host_that_times_out_twice_says_timed_out_not_refused():
    """Still unreachable after the retry, the per-host line says it timed out,
    so it reads differently from a refusal or a TLS failure -- and neither of
    those is retried."""
    calls: dict[str, int] = {}

    def probe(url, *, timeout):
        calls[url] = calls.get(url, 0) + 1
        if "ensembl" in url:
            # A read timeout escapes urllib as a bare TimeoutError.
            raise TimeoutError("The read operation timed out")
        if "zenodo" in url:
            raise RuntimeError("egress allowlist: zenodo.org is not granted")
        if "rcsb" in url:
            return {"url": url, "status": 0, "error": "TLS certificate not verified"}
        return {"url": url, "status": 200, "exists": True}

    answers = doctor.probe_science_hosts(probe)

    assert calls["https://rest.ensembl.org/"] == 2
    assert calls["https://zenodo.org/"] == 1
    assert calls["https://search.rcsb.org/"] == 1
    assert answers["ensembl"]["reachable"] is False
    assert answers["ensembl"]["timed_out"] is True
    assert "timed_out" not in answers["zenodo"]
    assert "timed_out" not in answers["pdb"]
    result = {"status": doctor.WARN, "checks": [_reachability_check(answers)]}
    lines = doctor.render(result).splitlines()
    [ensembl] = [l for l in lines if {"rest.ensembl.org"} <= _hosts(l)]
    [zenodo] = [l for l in lines if {"zenodo.org"} <= _hosts(l)]
    [pdb] = [l for l in lines if {"search.rcsb.org"} <= _hosts(l)]
    assert "timed out: no answer within 10 s, on 2 tries" in ensembl
    assert "timed out" not in zenodo and "not granted" in zenodo
    assert "timed out" not in pdb and "TLS certificate" in pdb


def _reachability_check(answers):
    return {
        "name": "connectors",
        "status": doctor.WARN,
        "detail": "probed",
        "remedy": "",
        "facts": {"reachability": answers},
    }


def test_the_probed_hosts_are_the_ones_the_connectors_query():
    """The table is a second copy of ten URLs; hold it to the first."""
    import inspect

    from openai4s.host import science, zenodo

    assert set(doctor.SCIENCE_HOSTS) == {db.id for db in science.DATABASES}
    source = inspect.getsource(science) + inspect.getsource(zenodo)
    for database, host in doctor.SCIENCE_HOSTS.items():
        assert f"https://{host}/" in source, (database, host)


def test_the_cli_flag_is_what_turns_the_probe_on(monkeypatch, capsys):
    cli = importlib.import_module("openai4s.cli.main")

    seen = []

    def report(_cfg, *, network=False, live_model=None, language="en"):
        seen.append(network)
        return {"status": doctor.OK, "checks": []}

    monkeypatch.setattr(doctor, "report", report)

    assert cli.main(["doctor"]) == 0
    assert cli.main(["doctor", "--network"]) == 0
    assert seen == [False, True]
    capsys.readouterr()


def test_credential_missing_is_the_model_checks_own_answer(cfg, monkeypatch):
    """`openai4s status` printed a model name as if it were ready (FR-1)."""
    assert doctor.credential_missing(cfg) is False

    _no_ambient_key(monkeypatch)
    cfg.llm.api_key = ""
    assert _by_name(doctor.report(cfg))["model"]["status"] == doctor.FAIL
    assert doctor.credential_missing(cfg) is True

    # Nothing can be told from a config the check cannot read: no claim.
    assert doctor.credential_missing(types.SimpleNamespace()) is False
