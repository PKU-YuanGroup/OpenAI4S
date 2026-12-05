"""The daemon removes the copies a save or a delete of a Skill left behind.

A save moves a Skill's directory aside as ``.<name>.backup-<id>`` and then
removes it; a delete moves it aside as ``.<name>.delete-<id>`` first. When
the daemon stopped in between, or the removal failed (a save removes its
copy with ``ignore_errors``), the copy stayed in the Skill directory for
good: it is no longer read as a Skill (R6-LEAD-6), and nothing removed it.

Now a daemon start removes each such copy that is over a day old, in the
personal Skill directory and in each project's. A copy is removed whole or
not at all; one that cannot be removed stays as it was, and ``openai4s
doctor`` lists it under its ``skills`` check, whose verdict the
``openai4s diagnostics`` bundle carries and which Settings -> Diagnostics
runs. Nothing else in a Skill directory is touched: a copy younger than a
day, any other name, a file, and a symlink are left alone.

Offline: nothing here starts a kernel or dials out.
"""

from __future__ import annotations

import json
import os
import time
import zipfile
from pathlib import Path

import pytest

from openai4s import doctor
from openai4s.config import Config, LLMConfig
from openai4s.diagnostics import build_bundle
from openai4s.server import gateway as gateway_mod
from openai4s.skills_loader import versions
from openai4s.skills_loader.versions import (
    leftover_copies,
    project_skills_root,
    remove_leftover_copies,
)

DAY = 24 * 60 * 60
ID = "0123456789abcdef0123456789abcdef"

_NOT_ROOT = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a directory mode that refuses its owner",
)


@pytest.fixture
def cfg(tmp_path):
    (tmp_path / "skills").mkdir()
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        port=0,
    )
    config.ensure_dirs()
    return config


def _copy(root, name: str):
    """A Skill directory as a save or a delete leaves it, with a subdirectory."""

    copy = root / name
    (copy / "references").mkdir(parents=True)
    (copy / "SKILL.md").write_text(
        "---\nname: lab-fold\ndescription: d\n---\nOLD body.\n", encoding="utf-8"
    )
    (copy / "references" / "notes.md").write_text("notes\n", encoding="utf-8")
    return copy


@pytest.fixture
def world(cfg, tmp_path):
    personal = cfg.data_dir / "user-skills"
    project = project_skills_root(cfg, "project-one")
    copies = [
        _copy(personal, f".lab-fold.backup-{ID}"),
        _copy(personal, f".lab-fold.delete-{'f' * 32}"),
        _copy(project, f".lab-fold.backup-{'a' * 32}"),
    ]
    # Everything else in a Skill directory, each named close to a copy.
    others = [
        _copy(personal, "lab-fold"),  # the Skill itself
        _copy(personal, f".lab-fold.stage-{ID[:8]}"),  # a save's stage
        _copy(personal, ".lab-fold.backup-1234"),  # not a save's id
        # Ids of their own: a filesystem may not tell the cases apart.
        _copy(personal, f".lab-fold.backup-{'D' * 32}"),
        _copy(personal, f".Lab-Fold.backup-{'e' * 32}"),
        _copy(personal, f"lab-fold.backup-{ID}"),  # no leading dot
        _copy(personal, f".lab-fold.backup-{ID}.old"),
        _copy(personal, ".notes"),
        _copy(project, "lab-fold"),
    ]
    a_file = personal / f".plain.delete-{ID}"
    a_file.write_text("a file, not a copy\n", encoding="utf-8")
    # A symlink named like a copy, to a directory outside the Skill tree.
    outside = _copy(tmp_path / "outside", "kept")
    link = personal / f".linked.backup-{ID}"
    link.symlink_to(outside, target_is_directory=True)
    # A project directory that is a symlink: a save stages in no such place.
    elsewhere = tmp_path / "elsewhere"
    hidden = _copy(elsewhere, f".lab-fold.delete-{ID}")
    (cfg.data_dir / "project-skills" / ("b" * 64)).symlink_to(
        elsewhere, target_is_directory=True
    )
    untouched = others + [a_file, outside, hidden]
    return copies, untouched, link


def _snapshot(paths) -> dict:
    """Every entry under each path, with its bytes, read without following links."""

    seen = {}
    for path in paths:
        if path.is_file():
            seen[str(path)] = path.read_bytes()
            continue
        for directory, _dirs, files in os.walk(path):
            seen[directory] = None
            for name in files:
                seen[os.path.join(directory, name)] = Path(directory, name).read_bytes()
    return seen


def test_a_copy_younger_than_a_day_is_left_alone(cfg, world):
    copies, _untouched, _link = world

    assert remove_leftover_copies(cfg) == []
    assert remove_leftover_copies(cfg, now=time.time() + DAY - 60) == []
    assert all(copy.is_dir() for copy in copies)


def test_a_copy_over_a_day_old_is_removed_and_nothing_else_is(cfg, world):
    copies, untouched, link = world
    before = _snapshot(untouched)
    later = time.time() + DAY + 60
    # One more copy, made a minute before the daemon starts.
    fresh = _copy(cfg.data_dir / "user-skills", f".other.backup-{'c' * 32}")
    os.utime(fresh, (later - 60, later - 60))

    assert sorted(leftover_copies(cfg, now=later)) == sorted(copies)
    assert remove_leftover_copies(cfg, now=later) == []

    assert not any(os.path.lexists(copy) for copy in copies)
    assert fresh.is_dir()
    assert link.is_symlink() and (link / "SKILL.md").is_file()
    assert _snapshot(untouched) == before
    assert leftover_copies(cfg, now=later) == []


def test_no_skill_directory_at_all_is_nothing_to_remove(tmp_path):
    config = Config(data_dir=tmp_path / "data", skills_dir=tmp_path / "skills")

    assert remove_leftover_copies(config, now=time.time() + 2 * DAY) == []


@_NOT_ROOT
def test_a_copy_that_cannot_be_removed_is_kept_whole_and_reported(
    cfg, world, monkeypatch, tmp_path
):
    copies, _untouched, _link = world
    stuck = copies[0]
    (stuck / "references").chmod(0o555)
    later = time.time() + DAY + 60
    try:
        kept = remove_leftover_copies(cfg, now=later)

        # Whole: not one file of it was removed.
        assert (stuck / "SKILL.md").is_file()
        assert (stuck / "references" / "notes.md").is_file()
        assert [row["path"] for row in kept] == [str(stuck)]
        assert "does not allow its entries to be removed" in kept[0]["error"]
        assert not any(os.path.lexists(copy) for copy in copies[1:])

        # The checks see it as over a day old, as they will a day from now.
        monkeypatch.setattr(versions, "LEFTOVER_COPY_AGE_S", -1)
        check = doctor._skills(cfg)
        assert check.status == doctor.WARN
        assert check.facts == {"leftover_copies": [str(stuck)]}
        assert str(stuck) in check.detail
        report = doctor.report(cfg)
        skills = {row["name"]: row for row in report["checks"]}["skills"]
        assert skills["status"] == doctor.WARN

        # `openai4s diagnostics`: the bundle carries doctor's verdict.
        bundle = tmp_path / "bundle.zip"
        build_bundle(cfg, bundle, doctor_report=report)
        with zipfile.ZipFile(bundle) as archive:
            written = json.loads(archive.read("report.json"))
        assert written["doctor"]["checks"]["skills"] == "warn"
        # Its path is not in the shareable bundle.
        with zipfile.ZipFile(bundle) as archive:
            assert all(
                str(stuck) not in archive.read(member).decode("utf-8", "replace")
                for member in archive.namelist()
            )
    finally:
        (stuck / "references").chmod(0o755)


def test_the_doctor_check_is_ok_with_no_old_copy(cfg, world):
    check = doctor._skills(cfg)

    assert check.status == doctor.OK
    assert check.facts == {"leftover_copies": []}


def test_starting_the_daemon_removes_them(cfg, world, monkeypatch):
    copies, untouched, link = world
    before = _snapshot(untouched)
    # Every copy counts as over a day old: the daemon reads the clock itself.
    monkeypatch.setattr(versions, "LEFTOVER_COPY_AGE_S", -1)
    monkeypatch.setattr(gateway_mod, "_seed_demo_session", lambda *a, **k: None)

    httpd = gateway_mod.build_app_server(cfg)
    httpd.server_close()
    httpd.runner.close()

    assert not any(os.path.lexists(copy) for copy in copies)
    assert link.is_symlink() and (link / "SKILL.md").is_file()
    assert _snapshot(untouched) == before
