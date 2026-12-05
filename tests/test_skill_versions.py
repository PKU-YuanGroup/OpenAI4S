"""Offline contracts for content-addressed Skill install and rollback."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.server.skills import SkillCustomizationService
from openai4s.skills_loader import SkillLoader, SkillVersionService
from openai4s.store import Store, get_store


def _config(tmp_path: Path) -> Config:
    bundled = tmp_path / "bundled"
    bundled.mkdir()
    return Config(data_dir=tmp_path / "data", skills_dir=bundled)


def _document(name: str, body: str, *, origin: str = "draft") -> str:
    return (
        f"---\nname: {name}\ndescription: version test\n"
        f"origin: {origin}\n---\n\n{body}\n"
    )


def test_personal_install_upgrade_publish_and_rollback_preserve_exact_package(
    tmp_path,
):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        first_files = {
            "SKILL.md": _document("Analysis Helper", "first recipe"),
            "kernel.py": "VALUE = 'first'\n",
            "resources/schema.json": b'{"version":1}\n',
        }
        first = versions.install("Analysis Helper", first_files)
        first_id = first["version_id"]
        assert first["manifest"]["sidecar"] == {
            "present": True,
            "sha256": first["manifest"]["files"][1]["sha256"],
            "size": len(first_files["kernel.py"]),
            "gate": {"ok": True, "error": None},
        }

        second_files = {
            **first_files,
            "SKILL.md": _document("Analysis Helper", "second recipe"),
            "kernel.py": "VALUE = 'second'\n",
        }
        second = versions.upgrade("Analysis Helper", second_files)
        second_id = second["version_id"]
        assert second_id != first_id
        root = cfg.data_dir / "user-skills" / "analysis-helper"
        assert (root / "kernel.py").read_text("utf-8") == "VALUE = 'second'\n"

        published = versions.publish("Analysis Helper")
        assert published["version_id"] not in {first_id, second_id}
        assert "origin: personal" in (root / "SKILL.md").read_text("utf-8")

        rolled_back = versions.rollback("Analysis Helper", first_id)
        assert rolled_back["previous_version_id"] == published["version_id"]
        assert (root / "SKILL.md").read_bytes() == first_files["SKILL.md"].encode(
            "utf-8"
        )
        assert (root / "kernel.py").read_bytes() == first_files["kernel.py"].encode(
            "utf-8"
        )
        assert (root / "resources" / "schema.json").read_bytes() == first_files[
            "resources/schema.json"
        ]

        history = versions.history("Analysis Helper")
        assert history["installation"]["active_version_id"] == first_id
        assert [event["event"] for event in history["events"]] == [
            "rolled_back",
            "published",
            "upgraded",
            "installed",
        ]
        frozen = store.skill_versions().get_version(first_id, include_files=True)
        assert frozen["files"] == {
            key: value.encode("utf-8") if isinstance(value, str) else value
            for key, value in first_files.items()
        }
    finally:
        store.close()


def test_identical_package_reuses_content_address_but_keeps_events(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        files = {"SKILL.md": _document("Stable", "same bytes")}
        first = versions.install("Stable", files)
        second = versions.install("Stable", files, event="upgraded")
        assert second["version_id"] == first["version_id"]
        assert [row["event"] for row in versions.history("Stable")["events"]] == [
            "upgraded",
            "installed",
        ]
        assert (
            store._conn.execute("SELECT count(*) FROM skill_versions").fetchone()[0]
            == 1
        )
        assert (
            store._conn.execute("SELECT count(*) FROM skill_blobs").fetchone()[0] == 1
        )
        with pytest.raises(PermissionError, match="skill_blobs"):
            store.query("SELECT content FROM skill_blobs")
    finally:
        store.close()


def test_delete_keeps_immutable_history_and_old_version_can_be_reactivated(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        installed = versions.install(
            "Recoverable",
            {"SKILL.md": _document("Recoverable", "retained")},
        )
        root = cfg.data_dir / "user-skills" / "recoverable"
        assert versions.delete("Recoverable")["ok"] is True
        assert not root.exists()
        assert (
            versions.history("Recoverable")["installation"]["active_version_id"] is None
        )
        restored = versions.rollback("Recoverable", installed["version_id"])
        assert restored["ok"] is True
        assert root.joinpath("SKILL.md").read_text("utf-8") == _document(
            "Recoverable", "retained"
        )
        assert [row["event"] for row in versions.history("Recoverable")["events"]] == [
            "rolled_back",
            "deleted",
            "installed",
        ]
    finally:
        store.close()


def test_version_history_and_blob_bytes_survive_store_reopen(tmp_path):
    cfg = _config(tmp_path)
    first_store = Store(cfg.db_path)
    first_service = SkillVersionService(
        cfg,
        repository=first_store.skill_versions(),
    )
    installed = first_service.install(
        "Durable",
        {
            "SKILL.md": _document("Durable", "persisted"),
            "kernel.py": "VALUE = 7\n",
        },
    )
    first_store.close()

    reopened = Store(cfg.db_path)
    try:
        service = SkillVersionService(cfg, repository=reopened.skill_versions())
        assert (
            service.history("Durable")["installation"]["active_version_id"]
            == installed["version_id"]
        )
        frozen = reopened.skill_versions().get_version(
            installed["version_id"],
            include_files=True,
        )
        assert frozen["files"]["kernel.py"] == b"VALUE = 7\n"
        assert (
            frozen["manifest"]["sidecar"]["sha256"]
            == hashlib.sha256(b"VALUE = 7\n").hexdigest()
        )
    finally:
        reopened.close()


def test_default_version_service_rebinds_after_cached_store_generation_closes(tmp_path):
    cfg = _config(tmp_path)
    first_store = get_store(cfg.db_path)
    service = SkillVersionService(cfg)
    installed = service.install(
        "Rebound",
        {"SKILL.md": _document("Rebound", "generation one")},
    )
    first_store.close()

    assert (
        service.history("Rebound")["installation"]["active_version_id"]
        == installed["version_id"]
    )
    replacement = get_store(cfg.db_path)
    assert replacement is not first_store
    replacement.close()


def test_project_versions_are_isolated_and_override_personal_only_in_scope(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        versions.install(
            "Shared Method",
            {
                "SKILL.md": _document("Shared Method", "personal recipe"),
                "kernel.py": "SCOPE = 'personal'\n",
            },
        )
        versions.install(
            "Shared Method",
            {
                "SKILL.md": _document("Shared Method", "project recipe"),
                "kernel.py": "SCOPE = 'project'\n",
            },
            scope="project",
            project_id="project/with unsafe-looking id",
        )

        personal = SkillLoader(cfg=cfg).discover()["shared-method"]
        project = SkillLoader(
            cfg=cfg,
            project_id="project/with unsafe-looking id",
        ).discover()["shared-method"]
        assert personal.source == "user"
        assert "personal recipe" in personal.doc
        assert project.source == "project"
        assert "project recipe" in project.doc
        assert project.root.parent != personal.root.parent
        assert project.root.resolve().is_relative_to(cfg.data_dir.resolve())
        manifest = SkillLoader(
            cfg=cfg,
            capabilities=store.capability_state(
                project_id="project/with unsafe-looking id"
            ),
            project_id="project/with unsafe-looking id",
        ).bootstrap_manifest(persist=False)
        entry = next(
            item for item in manifest["entries"] if item["name"] == "Shared Method"
        )
        assert entry["distribution_scope"] == "project"
        assert entry["document_sha256"] == project.document_sha256
        assert entry["sidecar"]["sha256"] == project.sidecar_sha256
    finally:
        store.close()


def test_project_customization_service_writes_only_its_scoped_overlay(tmp_path):
    cfg = _config(tmp_path)
    personal_service = SkillCustomizationService(SkillLoader(cfg=cfg))
    personal_service.create_or_update(
        "Project Protocol",
        "personal procedure",
        "Personal fallback recipe",
    )
    service = SkillCustomizationService(
        SkillLoader(cfg=cfg),
        scope="project",
        project_id="project-a",
    )
    created = service.create_or_update(
        "Project Protocol",
        "local procedure",
        "Project-only recipe",
        existing=True,
    )
    assert created["ok"] is True
    personal = SkillLoader(cfg=cfg).get("Project Protocol")
    assert personal is not None
    assert "Personal fallback recipe" in personal.doc
    scoped = SkillLoader(cfg=cfg, project_id="project-a")
    skill = scoped.get("Project Protocol")
    assert skill is not None
    assert skill.source == "project"
    assert "Project-only recipe" in skill.doc
    history = service.history("Project Protocol")
    assert history["installation"]["scope"] == "project"
    assert history["installation"]["scope_id"] == "project-a"


def test_bundled_skill_is_never_installable_publishable_or_rollback_target(tmp_path):
    cfg = _config(tmp_path)
    builtin = cfg.skills_dir / "builtin"
    builtin.mkdir()
    (builtin / "SKILL.md").write_text(
        _document("Trusted Builtin", "trusted", origin="openai4s"),
        "utf-8",
    )
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        with pytest.raises(PermissionError, match="read-only bundled"):
            versions.install(
                "Trusted Builtin",
                {"SKILL.md": _document("Trusted Builtin", "shadow")},
            )
        with pytest.raises(KeyError, match="no installed Skill"):
            versions.rollback("Trusted Builtin", "skillv-missing")
        assert (builtin / "SKILL.md").read_text("utf-8").endswith("trusted\n")
    finally:
        store.close()


def test_public_version_install_rejects_bundled_collection_member_slug(tmp_path):
    cfg = _config(tmp_path)
    collection = cfg.skills_dir / "collection"
    member = collection / "physical-directory"
    member.mkdir(parents=True)
    (collection / "COLLECTION.json").write_text(
        '{"id":"collection","prompt_line":"collection: {count}"}\n', "utf-8"
    )
    (member / "SKILL.md").write_text(
        _document("Canonical Member", "bundled", origin="openai4s"), "utf-8"
    )
    unicode_member = collection / "ｆｏｏ"
    unicode_member.mkdir()
    (unicode_member / "SKILL.md").write_text(
        _document("Unrelated Unicode Member", "bundled", origin="openai4s"),
        "utf-8",
    )
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        with pytest.raises(PermissionError, match="bundled directory"):
            versions.install(
                "Unrelated Personal Skill",
                {"SKILL.md": _document("Unrelated Personal Skill", "personal")},
                slug="physical-directory",
            )
        assert not (
            cfg.data_dir / "user-skills" / "physical-directory" / "SKILL.md"
        ).exists()
        assert SkillLoader(cfg=cfg).bundled_directory_collision("FOO") == unicode_member
        with pytest.raises(PermissionError, match="bundled directory"):
            versions.install(
                "Another Personal Skill",
                {"SKILL.md": _document("Another Personal Skill", "personal")},
                slug="foo",
            )
        assert not (cfg.data_dir / "user-skills" / "foo").exists()
    finally:
        store.close()


def test_rollback_rechecks_directory_reserved_by_a_new_bundled_catalog(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        first = versions.install(
            "Personal History",
            {"SKILL.md": _document("Personal History", "old bytes")},
            slug="future-member",
        )
        second = versions.upgrade(
            "Personal History",
            {"SKILL.md": _document("Personal History", "current bytes")},
            slug="future-member",
        )
        active_path = cfg.data_dir / "user-skills" / "future-member" / "SKILL.md"

        # Simulate an application/catalog update after the personal history was
        # recorded. The historical display name is unrelated, but its saved
        # slug is now a read-only collection member import identity.
        collection = cfg.skills_dir / "new-collection"
        member = collection / "future-member"
        member.mkdir(parents=True)
        (collection / "COLLECTION.json").write_text(
            '{"id":"new-collection","prompt_line":"new: {count}"}\n',
            "utf-8",
        )
        (member / "SKILL.md").write_text(
            _document("Unrelated Bundled Member", "bundled", origin="openai4s"),
            "utf-8",
        )

        with pytest.raises(PermissionError, match="bundled directory"):
            versions.rollback("Personal History", first["version_id"])
        assert active_path.read_text("utf-8") == _document(
            "Personal History", "current bytes"
        )
        assert (
            versions.history("Personal History")["installation"]["active_version_id"]
            == second["version_id"]
        )
    finally:
        store.close()


def test_sidecar_gate_and_package_path_limits_fail_before_activation(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        with pytest.raises(ValueError, match="compile gate"):
            versions.install(
                "Broken",
                {
                    "SKILL.md": _document("Broken", "draft"),
                    "kernel.py": "def nope(\n",
                },
            )
        assert not (cfg.data_dir / "user-skills" / "broken").exists()
        with pytest.raises(ValueError, match="unsafe Skill package path"):
            versions.install(
                "Escape",
                {
                    "SKILL.md": _document("Escape", "draft"),
                    "../outside": b"no",
                },
            )
        with pytest.raises(ValueError, match="non-portable duplicate"):
            versions.install(
                "Portable",
                {
                    "SKILL.md": _document("Portable", "draft"),
                    "Resource.txt": b"one",
                    "resource.txt": b"two",
                },
            )
        versions.install(
            "Name With Spaces",
            {"SKILL.md": _document("Name With Spaces", "first owner")},
        )
        with pytest.raises(ValueError, match="already active"):
            versions.install(
                "name-with-spaces",
                {"SKILL.md": _document("name-with-spaces", "second owner")},
            )
        assert (
            cfg.data_dir / "user-skills" / "name-with-spaces" / "SKILL.md"
        ).read_text("utf-8") == _document("Name With Spaces", "first owner")
        draft = versions.install(
            "Broken Draft",
            {
                "SKILL.md": _document("Broken Draft", "editable draft"),
                "kernel.py": "def unfinished(\n",
            },
            require_sidecar_gate=False,
        )
        with pytest.raises(ValueError, match="compile gate"):
            versions.publish("Broken Draft")
        assert (
            versions.history("Broken Draft")["installation"]["active_version_id"]
            == draft["version_id"]
        )
        assert "origin: draft" in (
            cfg.data_dir / "user-skills" / "broken-draft" / "SKILL.md"
        ).read_text("utf-8")
    finally:
        store.close()


def test_repository_rejects_manifest_that_lies_about_sidecar_bytes(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    try:
        content = b"---\nname: Tamper\norigin: draft\n---\nBody\n"
        sidecar = b"VALUE = 1\n"
        digest = hashlib.sha256(content).hexdigest()
        sidecar_digest = hashlib.sha256(sidecar).hexdigest()
        manifest = {
            "schema_version": 1,
            "name": "Tamper",
            "slug": "tamper",
            "origin": "draft",
            "distribution_scope": "personal",
            "document_sha256": digest,
            "sidecar": {
                "present": True,
                "sha256": "0" * 64,
                "size": len(sidecar),
                "gate": {"ok": True, "error": None},
            },
            "files": [
                {"path": "SKILL.md", "sha256": digest, "size": len(content)},
                {
                    "path": "kernel.py",
                    "sha256": sidecar_digest,
                    "size": len(sidecar),
                },
            ],
        }
        with pytest.raises(ValueError, match="sidecar digest mismatch"):
            store.skill_versions().put_version(
                manifest,
                {"SKILL.md": content, "kernel.py": sidecar},
            )
    finally:
        store.close()


def test_customize_flow_versions_resources_and_exposes_safe_rollback(tmp_path):
    cfg = _config(tmp_path)
    service = SkillCustomizationService(SkillLoader(cfg=cfg))
    created = service.create_or_update("Web Versioned", "one", "First body")
    assert created["ok"] is True
    root = cfg.data_dir / "user-skills" / "web-versioned"
    (root / "kernel.py").write_text("VALUE = 2\n", "utf-8")
    (root / "resources").mkdir()
    (root / "resources" / "note.txt").write_text("kept\n", "utf-8")
    updated = service.create_or_update(
        "Web Versioned",
        "two",
        "Second body",
        existing=True,
    )
    assert updated["ok"] is True
    history = service.history("Web Versioned")
    assert [event["event"] for event in history["events"]] == [
        "upgraded",
        "installed",
    ]
    first_id = history["events"][1]["to_version_id"]
    rolled_back = service.rollback("Web Versioned", first_id)
    assert rolled_back["ok"] is True
    assert service.get("Web Versioned")["body"] == "First body\n"
    assert not (root / "kernel.py").exists()
    assert not (root / "resources").exists()


def test_failed_pointer_switch_restores_previous_runtime_directory(tmp_path):
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    base_repository = store.skill_versions()
    versions = SkillVersionService(cfg, repository=base_repository)
    try:
        first = versions.install(
            "Atomic",
            {"SKILL.md": _document("Atomic", "old")},
        )
        root = cfg.data_dir / "user-skills" / "atomic"

        class FailingActivationRepository:
            def __getattr__(self, name):
                return getattr(base_repository, name)

            def activate(self, *args, **kwargs):
                raise RuntimeError("simulated pointer failure")

        failing = SkillVersionService(
            cfg,
            repository=FailingActivationRepository(),
        )
        with pytest.raises(RuntimeError, match="simulated pointer failure"):
            failing.upgrade(
                "Atomic",
                {"SKILL.md": _document("Atomic", "new")},
            )
        assert root.joinpath("SKILL.md").read_text("utf-8") == _document(
            "Atomic", "old"
        )
        assert (
            versions.history("Atomic")["installation"]["active_version_id"]
            == first["version_id"]
        )
    finally:
        store.close()


def test_a_package_is_read_only_from_inside_its_scope(tmp_path, monkeypatch):
    """`publish` joined a caller's `slug` to the scope root as given, so
    `slug="../../outside"` read a directory outside every Skill root into a
    package before `install` refused the name. The read refuses first now,
    as it does a directory reached through a symlinked one."""
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "SKILL.md").write_text(_document("Outside", "not yours"), "utf-8")
        scope = cfg.data_dir / "user-skills"
        installed = versions.install(
            "Inside", {"SKILL.md": _document("Inside", "mine")}
        )
        assert versions.read_package(scope / installed["slug"], within=scope) == {
            "SKILL.md": _document("Inside", "mine").encode("utf-8")
        }

        read: list[Path] = []
        read_bytes = Path.read_bytes

        def recorded(path: Path) -> bytes:
            read.append(path)
            return read_bytes(path)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", recorded)
            with pytest.raises(ValueError, match="not inside its scope"):
                versions.publish("Outside", slug="../../outside")
        assert read == []
        assert versions.status("Outside")["installed"] is False
        assert [entry.name for entry in scope.iterdir()] == ["inside"]

        for escape in (scope / ".." / ".." / "outside", scope):
            with pytest.raises(ValueError, match="not inside its scope"):
                versions.read_package(escape, within=scope)

        door = scope / "door"
        door.symlink_to(tmp_path, target_is_directory=True)
        with pytest.raises(ValueError, match="not inside its scope"):
            versions.read_package(door / "outside", within=scope)
    finally:
        store.close()


def test_a_skill_directory_that_is_a_symlink_is_refused_inside_its_scope(
    tmp_path, monkeypatch
):
    """The scope is checked first now, so a root that is itself a symlink is
    told by its realpath alone: a link in the scope to another Skill there
    resolves inside the scope, but not to its own name, and is refused, as
    `is_symlink()` refused it before. Spelled relative to the working
    directory, the same holds."""
    cfg = _config(tmp_path)
    store = Store(cfg.db_path)
    versions = SkillVersionService(cfg, repository=store.skill_versions())
    try:
        scope = cfg.data_dir / "user-skills"
        installed = versions.install(
            "Inside", {"SKILL.md": _document("Inside", "mine")}
        )
        package = {"SKILL.md": _document("Inside", "mine").encode("utf-8")}
        alias = scope / "alias"
        alias.symlink_to(scope / installed["slug"], target_is_directory=True)

        read: list[Path] = []
        read_bytes = Path.read_bytes

        def recorded(path: Path) -> bytes:
            read.append(path)
            return read_bytes(path)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_bytes", recorded)
            with pytest.raises(ValueError, match="unsafe or missing Skill directory"):
                versions.read_package(alias, within=scope)
            patch.chdir(scope)
            with pytest.raises(ValueError, match="unsafe or missing Skill directory"):
                versions.read_package(Path("alias"), within=Path("."))
        assert read == []

        assert versions.read_package(scope / installed["slug"], within=scope) == package
        monkeypatch.chdir(scope)
        assert (
            versions.read_package(Path(installed["slug"]), within=Path(".")) == package
        )
    finally:
        store.close()


def test_a_path_outside_the_scope_is_refused_alike_whether_or_not_it_exists(
    tmp_path, monkeypatch
):
    """`is_symlink()` and `is_dir()` were asked of the path as given, before
    the scope check: a missing path outside the scope was "unsafe or missing
    Skill directory" and an existing one "not inside its scope", so the answer
    told which of them existed. The scope is asked first now, and nothing is
    asked of a path outside it, named directly or through a link in the
    scope."""
    cfg = _config(tmp_path)
    scope = cfg.data_dir / "user-skills"
    scope.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text(_document("Outside", "not yours"), "utf-8")
    (scope / "away").symlink_to(outside, target_is_directory=True)
    (scope / "gone").symlink_to(tmp_path / "missing", target_is_directory=True)
    asked: list[Path] = []
    for method in ("is_dir", "is_symlink", "exists", "stat", "lstat"):
        original = getattr(Path, method)

        def recorded(path: Path, *args, _original=original, **kwargs):
            asked.append(path)
            return _original(path, *args, **kwargs)

        monkeypatch.setattr(Path, method, recorded)

    answers: dict[str, str] = {}
    for label, path in (
        ("outside", outside),
        ("missing", tmp_path / "missing"),
        ("outside, from the scope", scope / ".." / ".." / "outside"),
        ("missing, from the scope", scope / ".." / ".." / "missing"),
        ("outside, through a link", scope / "away"),
        ("missing, through a link", scope / "gone"),
    ):
        with pytest.raises(ValueError) as refused:
            SkillVersionService.read_package(path, within=scope)
        answers[label] = str(refused.value)
    assert answers == dict.fromkeys(
        answers, "unsafe Skill directory: not inside its scope"
    )
    assert asked == []
