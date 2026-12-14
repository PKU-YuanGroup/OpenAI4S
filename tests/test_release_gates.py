"""Offline unit contracts for release and source-security gates."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"openai4s_test_{name}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_source_secret_scan_detects_without_echoing_values(tmp_path):
    scanner = _load_script("source_secret_scan")
    secret = "sk-" + "z" * 32
    (tmp_path / "module.py").write_text(f'API_TOKEN = "{secret}"\n', encoding="utf-8")

    findings = scanner.scan(tmp_path)

    assert [(item.path, item.line, item.detector) for item in findings] == [
        ("module.py", 1, "openai-api-key")
    ]
    assert secret not in repr(findings)


def test_source_secret_scan_allows_explicit_synthetic_fixtures(tmp_path):
    scanner = _load_script("source_secret_scan")
    (tmp_path / "fixture.py").write_text(
        'TOKEN = "sk-SYNTHETIC-DO-NOT-LEAK-123456789"\n',
        encoding="utf-8",
    )
    (tmp_path / "binary.bin").write_bytes(b"\0" + b"sk-" + b"z" * 40)

    assert scanner.scan(tmp_path) == []


def test_source_secret_scan_rejects_credential_files(tmp_path):
    scanner = _load_script("source_secret_scan")
    (tmp_path / ".env").write_text("SAFE_PLACEHOLDER=1\n", encoding="utf-8")
    (tmp_path / ".env.production").write_text("SAFE_PLACEHOLDER=1\n", encoding="utf-8")
    (tmp_path / ".env.example").write_text(
        "OPENAI4S_LLM_API_KEY=your-key-here\n", encoding="utf-8"
    )

    findings = scanner.scan(tmp_path)

    assert [(item.path, item.detector) for item in findings] == [
        (".env", "credential-file"),
        (".env.production", "credential-file"),
    ]


def test_source_secret_scan_judges_npmrc_on_content_not_on_its_name(tmp_path):
    """A committed `.npmrc` may carry npm settings, never an auth directive.

    `frontend/.npmrc` exists to make `engines` enforced rather than advisory,
    which a name-only rule would have blocked outright -- and a name-only
    exemption for it would then have let a registry token be added to that same
    file with nothing failing. The policy allowlist must keep rejecting these
    existing auth cases, including credentials supplied through environment variables.
    """
    scanner = _load_script("source_secret_scan")
    (tmp_path / "ok").mkdir()
    (tmp_path / "ok" / ".npmrc").write_text(
        "# a comment\nengine-strict=true\naudit-level=high\n", encoding="utf-8"
    )
    for index, line in enumerate(
        (
            "//registry.npmjs.org/:_authToken=${NPM_TOKEN}",
            "_auth=Zm9vOmJhcg==",
            "//npm.pkg.github.com/:_authToken=abc",
            "_password=hunter2",
            "email=release@example.com",
            # No `_auth`, no `token`, and `username` is not at the start of the
            # line: only the registry-scoped branch catches this one.
            "//registry.npmjs.org/:username=deploy-bot",
        )
    ):
        bad = tmp_path / f"bad{index}"
        bad.mkdir()
        (bad / ".npmrc").write_text(f"engine-strict=true\n{line}\n", encoding="utf-8")

    flagged = {
        item.path
        for item in scanner.scan(tmp_path)
        if item.detector == "credential-file"
    }

    assert flagged == {f"bad{index}/.npmrc" for index in range(6)}


@pytest.mark.parametrize(
    "directive",
    [
        "https-proxy=http://deploy:synthetic-password@proxy.example.invalid",
        "proxy=http://deploy:synthetic-password@proxy.example.invalid",
        "registry=https://deploy:synthetic-password@registry.example.invalid",
        "@scope:registry=https://deploy:synthetic-password@registry.example.invalid",
        "otp=123456",
        "_otp=123456",
        '"otp"=123456',
        "key=synthetic-private-key",
        "cert=synthetic-certificate",
        "key[]=synthetic-private-key",
        "[credentials]\notp=123456",
        "engine-strict=${NPM_TOKEN}",
        "audit-level=npm_" + "z" * 36,
        "unknown-setting=synthetic-secret",
    ],
)
def test_source_secret_scan_rejects_npmrc_outside_policy_allowlist(
    tmp_path, capsys, directive
):
    scanner = _load_script("source_secret_scan")
    (tmp_path / ".npmrc").write_text(
        f"engine-strict=true\n{directive}\n", encoding="utf-8"
    )

    assert scanner.main(["--root", str(tmp_path)]) == 1
    captured = capsys.readouterr()
    assert ".npmrc: credential-file" in captured.err
    assert directive not in captured.err + captured.out


@pytest.mark.parametrize(
    "content",
    [
        "# policy only\n; npm comment\n\nengine-strict=true\n",
        "  engine-strict = false \r\naudit-level = none\r\n",
        "engine-strict=true\naudit-level=high\n",
    ],
)
def test_source_secret_scan_allows_npmrc_policy_settings(tmp_path, content):
    scanner = _load_script("source_secret_scan")
    (tmp_path / ".npmrc").write_text(content, encoding="utf-8")

    assert scanner.scan(tmp_path) == []


@pytest.mark.parametrize("invalid_byte", [b"\xff", b"\0"])
def test_source_secret_scan_rejects_invalid_text_npmrc(tmp_path, invalid_byte):
    scanner = _load_script("source_secret_scan")
    (tmp_path / ".npmrc").write_bytes(
        b"# invalid text: " + invalid_byte + b"\nengine-strict=true\n"
    )

    assert any(item.detector == "credential-file" for item in scanner.scan(tmp_path))


def _metadata(*, dependency: str | None = None, summary: str = "OpenAI4S") -> bytes:
    requires = f"Requires-Dist: {dependency}\n" if dependency else ""
    return (
        "Metadata-Version: 2.4\n"
        "Name: openai4s\n"
        "Version: 0.1.0\n"
        f"Summary: {summary}\n"
        "License-Expression: MIT\n"
        "Project-URL: Homepage, https://github.com/PKU-YuanGroup/OpenAI4S\n"
        "Project-URL: Documentation, https://github.com/PKU-YuanGroup/OpenAI4S/tree/main/docs\n"
        "Project-URL: Issues, https://github.com/PKU-YuanGroup/OpenAI4S/issues\n"
        "Project-URL: Source, https://github.com/PKU-YuanGroup/OpenAI4S\n"
        "Requires-Python: >=3.11\n"
        "Description-Content-Type: text/markdown\n"
        f"{requires}\n"
    ).encode()


def _release_payloads(
    verifier, *, collection_directories: list[str] | None = None
) -> dict[str, bytes]:
    payloads = {name: b"resource" for name in verifier._WHEEL_REQUIRED}
    root = "skills/bioskills"
    contract = verifier.REQUIRED_COLLECTIONS[root]
    if collection_directories is None:
        collection_directories = [
            "bio-structural-biology-structure-validation",
            *[
                f"bio-fixture-{index:03d}"
                for index in range(int(contract["skill_count"]) - 1)
            ],
        ]
    skills = [
        {
            "directory": directory,
            "name": f"fixture skill {index:03d}",
        }
        for index, directory in enumerate(collection_directories)
    ]
    skill_paths = [f"{row['directory']}/SKILL.md" for row in skills]
    for row, skill_path in zip(skills, skill_paths, strict=True):
        payloads[f"{root}/{skill_path}"] = f"---\nname: {row['name']}\n---\n".encode()
    manifested = ["LICENSE", *skill_paths]
    manifest = {
        "upstream": {"commit": contract["upstream_commit"]},
        "skill_count": len(collection_directories),
        "skills": skills,
        "files": [
            {
                "path": name,
                "sha256": hashlib.sha256(payloads[f"{root}/{name}"]).hexdigest(),
                "size": len(payloads[f"{root}/{name}"]),
            }
            for name in manifested
        ],
    }
    payloads[f"{root}/COLLECTION.json"] = json.dumps(
        {"id": contract["id"], "prompt_line": "bioSkills: {count} recipes"}
    ).encode()
    manifest_payload = json.dumps(manifest).encode()
    payloads[f"{root}/MANIFEST.json"] = manifest_payload
    # Synthetic archives exercise the verifier's structure without copying
    # the 10.8MB production payload into every unit test. Bind this freshly
    # loaded verifier instance to the synthetic pin; mutation tests below keep
    # this digest unchanged and therefore still exercise the trust boundary.
    contract["manifest_sha256"] = hashlib.sha256(manifest_payload).hexdigest()
    return payloads


def _extra_collection_payloads(
    root: str, collection_id: str, skills: list[tuple[str, str]]
) -> dict[str, bytes]:
    payloads = {f"{root}/LICENSE": b"MIT License\n"}
    entries = [{"directory": directory, "name": name} for directory, name in skills]
    for entry in entries:
        payloads[f"{root}/{entry['directory']}/SKILL.md"] = (
            f"---\nname: {entry['name']}\n---\n".encode()
        )
    manifested = [
        name.removeprefix(f"{root}/") for name in payloads if name != f"{root}/LICENSE"
    ]
    manifested.insert(0, "LICENSE")
    manifest = {
        "skill_count": len(entries),
        "skills": entries,
        "files": [
            {
                "path": relative,
                "sha256": hashlib.sha256(payloads[f"{root}/{relative}"]).hexdigest(),
                "size": len(payloads[f"{root}/{relative}"]),
            }
            for relative in manifested
        ],
    }
    payloads[f"{root}/COLLECTION.json"] = json.dumps(
        {"id": collection_id, "prompt_line": "fixtures: {count}"}
    ).encode()
    payloads[f"{root}/MANIFEST.json"] = json.dumps(manifest).encode()
    return payloads


def _write_wheel(
    path: Path,
    verifier,
    *,
    omit: str | None = None,
    replacements: dict[str, bytes] | None = None,
    extras: dict[str, bytes] | None = None,
    collection_directories: list[str] | None = None,
) -> None:
    payloads = _release_payloads(
        verifier, collection_directories=collection_directories
    )
    payloads.update(replacements or {})
    payloads.update(extras or {})
    with zipfile.ZipFile(path, "w") as archive:
        for name, payload in payloads.items():
            if name != omit:
                archive.writestr(name, payload)
        dist_info = "openai4s-0.1.0.dist-info"
        archive.writestr(f"{dist_info}/METADATA", _metadata())
        archive.writestr(
            f"{dist_info}/WHEEL", b"Wheel-Version: 1.0\nTag: py3-none-any\n"
        )
        archive.writestr(
            f"{dist_info}/entry_points.txt",
            b"[console_scripts]\nopenai4s = openai4s.cli:main\n",
        )


def _write_sdist(
    path: Path,
    verifier,
    *,
    omit: str | None = None,
    replacements: dict[str, bytes] | None = None,
    extras: dict[str, bytes] | None = None,
    collection_directories: list[str] | None = None,
) -> None:
    root = "openai4s-0.1.0"
    payloads = {
        name: b"resource"
        for name in verifier._SDIST_REQUIRED - verifier._WHEEL_REQUIRED
    }
    payloads.update(
        _release_payloads(verifier, collection_directories=collection_directories)
    )
    payloads.update(replacements or {})
    payloads.update(extras or {})
    with tarfile.open(path, "w:gz") as archive:
        for name, payload in payloads.items():
            if name == omit:
                continue
            info = tarfile.TarInfo(f"{root}/{name}")
            info.size = len(payload)
            archive.addfile(info, io.BytesIO(payload))


def test_release_artifact_verifier_accepts_complete_archives(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    sdist = tmp_path / "openai4s-0.1.0.tar.gz"
    _write_wheel(wheel, verifier)
    _write_sdist(sdist, verifier)

    assert verifier.verify(tmp_path) == (wheel, sdist)


def test_release_artifact_verifier_rejects_missing_runtime_resource(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    missing = "openai4s/kernel/r_worker.R"
    _write_wheel(wheel, verifier, omit=missing)

    with pytest.raises(verifier.ReleaseCheckError, match="r_worker.R"):
        verifier.verify_wheel(wheel)


def test_release_artifact_verifier_requires_collection_marker(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    marker = "skills/bioskills/COLLECTION.json"
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    _write_wheel(wheel, verifier, omit=marker)

    with pytest.raises(verifier.ReleaseCheckError, match="COLLECTION.json"):
        verifier.verify_wheel(wheel)


def test_release_artifact_verifier_locks_collection_identity(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    marker = "skills/bioskills/COLLECTION.json"
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    _write_wheel(
        wheel,
        verifier,
        replacements={marker: json.dumps({"id": "lookalike"}).encode()},
    )

    with pytest.raises(
        verifier.ReleaseCheckError, match="marker id must be 'bioskills'"
    ):
        verifier.verify_wheel(wheel)


def test_release_artifact_verifier_locks_collection_upstream_commit(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    manifest_path = "skills/bioskills/MANIFEST.json"
    manifest = json.loads(_release_payloads(verifier)[manifest_path])
    manifest["upstream"]["commit"] = "0" * 40
    sdist = tmp_path / "openai4s-0.1.0.tar.gz"
    _write_sdist(
        sdist,
        verifier,
        replacements={manifest_path: json.dumps(manifest).encode()},
    )

    with pytest.raises(verifier.ReleaseCheckError, match="must pin upstream commit"):
        verifier.verify_sdist(sdist)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rehashes_collection_payloads(tmp_path, kind):
    verifier = _load_script("verify_release_artifacts")
    victim = "skills/bioskills/bio-structural-biology-structure-validation/SKILL.md"
    if kind == "wheel":
        artifact = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
        _write_wheel(artifact, verifier, replacements={victim: b"corrupted\n"})
        verify = verifier.verify_wheel
    else:
        artifact = tmp_path / "openai4s-0.1.0.tar.gz"
        _write_sdist(artifact, verifier, replacements={victim: b"corrupted\n"})
        verify = verifier.verify_sdist

    with pytest.raises(verifier.ReleaseCheckError, match="(size|hash) mismatch"):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rejects_coordinated_manifest_tampering(
    tmp_path, kind
):
    verifier = _load_script("verify_release_artifacts")
    payloads = _release_payloads(verifier)
    victim = "skills/bioskills/bio-structural-biology-structure-validation/SKILL.md"
    manifest_path = "skills/bioskills/MANIFEST.json"
    corrupted = b"---\nname: fixture skill 000\n---\ncorrupted\n"
    manifest = json.loads(payloads[manifest_path])
    relative = victim.removeprefix("skills/bioskills/")
    row = next(item for item in manifest["files"] if item["path"] == relative)
    row["sha256"] = hashlib.sha256(corrupted).hexdigest()
    row["size"] = len(corrupted)
    replacements = {
        victim: corrupted,
        manifest_path: json.dumps(manifest).encode(),
    }
    if kind == "wheel":
        artifact = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
        _write_wheel(artifact, verifier, replacements=replacements)
        verify = verifier.verify_wheel
    else:
        artifact = tmp_path / "openai4s-0.1.0.tar.gz"
        _write_sdist(artifact, verifier, replacements=replacements)
        verify = verifier.verify_sdist

    with pytest.raises(verifier.ReleaseCheckError, match="manifest digest"):
        verify(artifact)


def test_release_artifact_verifier_rejects_duplicate_declared_identities(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    manifest_path = "skills/bioskills/MANIFEST.json"
    payloads = _release_payloads(verifier)
    manifest = json.loads(payloads[manifest_path])
    manifest["skills"][1]["name"] = "  FIXTURE SKILL 000  "
    manifest_payload = json.dumps(manifest).encode()
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    _write_wheel(
        wheel,
        verifier,
        replacements={manifest_path: manifest_payload},
    )
    verifier.REQUIRED_COLLECTIONS["skills/bioskills"]["manifest_sha256"] = (
        hashlib.sha256(manifest_payload).hexdigest()
    )

    with pytest.raises(
        verifier.ReleaseCheckError, match="duplicate declared skill name identity"
    ):
        verifier.verify_wheel(wheel)


def test_release_artifact_verifier_rejects_name_directory_cross_identity(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    manifest_path = "skills/bioskills/MANIFEST.json"
    payloads = _release_payloads(verifier)
    manifest = json.loads(payloads[manifest_path])
    manifest["skills"][1]["name"] = manifest["skills"][0]["directory"]
    manifest_payload = json.dumps(manifest).encode()
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    _write_wheel(wheel, verifier, replacements={manifest_path: manifest_payload})
    verifier.REQUIRED_COLLECTIONS["skills/bioskills"]["manifest_sha256"] = (
        hashlib.sha256(manifest_payload).hexdigest()
    )

    with pytest.raises(verifier.ReleaseCheckError, match="catalog identity"):
        verifier.verify_wheel(wheel)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
@pytest.mark.parametrize(
    ("case", "root", "directory", "declared_name", "replacements"),
    [
        (
            "collection member vs curated directory",
            "skills/second-collection",
            "example_stats",
            "second unique name",
            {},
        ),
        (
            "collection member vs curated declared name",
            "skills/second-collection",
            "second-member",
            "CURATED ALIAS",
            {"skills/example_stats/SKILL.md": b"---\nname: curated alias\n---\n"},
        ),
        (
            "declared names across collections",
            "skills/second-collection",
            "second-member",
            "  FIXTURE SKILL 000  ",
            {},
        ),
        (
            "collection root vs member in another collection",
            "skills/bio-fixture-000",
            "second-member",
            "second unique name",
            {},
        ),
        (
            "collection root vs catalog namespace",
            "skills/skills",
            "second-member",
            "second unique name",
            {},
        ),
    ],
)
def test_release_artifact_verifier_rejects_catalog_wide_skill_identity_collisions(
    tmp_path, kind, case, root, directory, declared_name, replacements
):
    verifier = _load_script("verify_release_artifacts")
    artifact = tmp_path / (
        "openai4s-0.1.0-py3-none-any.whl"
        if kind == "wheel"
        else "openai4s-0.1.0.tar.gz"
    )
    extras = _extra_collection_payloads(
        root, f"fixture-{case.replace(' ', '-')}", [(directory, declared_name)]
    )
    writer = _write_wheel if kind == "wheel" else _write_sdist
    writer(
        artifact,
        verifier,
        replacements=replacements,
        extras=extras,
    )
    verify = verifier.verify_wheel if kind == "wheel" else verifier.verify_sdist

    with pytest.raises(
        verifier.ReleaseCheckError, match="bundled Skill catalog identity"
    ):
        verify(artifact)


def test_release_artifact_verifier_matches_manifest_names_to_documents(tmp_path):
    verifier = _load_script("verify_release_artifacts")
    payloads = _release_payloads(verifier)
    root = "skills/bioskills"
    manifest_path = f"{root}/MANIFEST.json"
    victim = f"{root}/bio-structural-biology-structure-validation/SKILL.md"
    replacement = b"---\nname: another identity\n---\n"
    manifest = json.loads(payloads[manifest_path])
    relative = victim.removeprefix(f"{root}/")
    row = next(item for item in manifest["files"] if item["path"] == relative)
    row["sha256"] = hashlib.sha256(replacement).hexdigest()
    row["size"] = len(replacement)
    manifest_payload = json.dumps(manifest).encode()
    wheel = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
    _write_wheel(
        wheel,
        verifier,
        replacements={victim: replacement, manifest_path: manifest_payload},
    )
    verifier.REQUIRED_COLLECTIONS[root]["manifest_sha256"] = hashlib.sha256(
        manifest_payload
    ).hexdigest()

    with pytest.raises(verifier.ReleaseCheckError, match="name mismatch"):
        verifier.verify_wheel(wheel)


def test_release_artifact_verifier_reads_folded_skill_names():
    verifier = _load_script("verify_release_artifacts")
    payload = b"---\nname: >-\n  Folded\n  Skill\n---\nbody\n"

    assert verifier._skill_document_name(payload, path="fixture/SKILL.md") == (
        "Folded Skill"
    )


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
@pytest.mark.parametrize(
    "alias",
    [
        "skills/bioskills/bio-fixture-000/./SKILL.md",
        "skills/bioskills/license",
        "skills/EXAMPLE_STATS/evil.py",
    ],
)
def test_release_artifact_verifier_rejects_cross_platform_path_aliases(
    tmp_path, kind, alias
):
    verifier = _load_script("verify_release_artifacts")
    if kind == "wheel":
        artifact = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
        _write_wheel(artifact, verifier, extras={alias: b"alias\n"})
        verify = verifier.verify_wheel
    else:
        artifact = tmp_path / "openai4s-0.1.0.tar.gz"
        _write_sdist(artifact, verifier, extras={alias: b"alias\n"})
        verify = verifier.verify_sdist

    with pytest.raises(
        verifier.ReleaseCheckError, match="(non-canonical|colliding) path"
    ):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
@pytest.mark.parametrize(
    "sentinel",
    [
        "skills/hidden/skill.md",
        "skills/hidden/KERNEL.PY",
        "skills/hidden/collection.json",
    ],
)
def test_release_artifact_verifier_rejects_mis_cased_runtime_sentinels(
    tmp_path, kind, sentinel
):
    verifier = _load_script("verify_release_artifacts")
    artifact = tmp_path / (
        "openai4s-0.1.0-py3-none-any.whl"
        if kind == "wheel"
        else "openai4s-0.1.0.tar.gz"
    )
    writer = _write_wheel if kind == "wheel" else _write_sdist
    writer(artifact, verifier, extras={sentinel: b"runtime sentinel\n"})
    verify = verifier.verify_wheel if kind == "wheel" else verifier.verify_sdist

    with pytest.raises(verifier.ReleaseCheckError, match="mis-cased runtime sentinel"):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rejects_regular_file_directory_prefix(
    tmp_path, kind
):
    verifier = _load_script("verify_release_artifacts")
    artifact = tmp_path / (
        "openai4s-0.1.0-py3-none-any.whl"
        if kind == "wheel"
        else "openai4s-0.1.0.tar.gz"
    )
    writer = _write_wheel if kind == "wheel" else _write_sdist
    writer(artifact, verifier, extras={"skills/example_stats": b"not a directory\n"})
    verify = verifier.verify_wheel if kind == "wheel" else verifier.verify_sdist

    with pytest.raises(
        verifier.ReleaseCheckError, match="regular file used as a directory prefix"
    ):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rejects_dot_archive_member(tmp_path, kind):
    verifier = _load_script("verify_release_artifacts")
    artifact = tmp_path / (
        "openai4s-0.1.0-py3-none-any.whl"
        if kind == "wheel"
        else "openai4s-0.1.0.tar.gz"
    )
    writer = _write_wheel if kind == "wheel" else _write_sdist
    writer(artifact, verifier, extras={".": b"not extractable\n"})
    verify = verifier.verify_wheel if kind == "wheel" else verifier.verify_sdist

    with pytest.raises(
        verifier.ReleaseCheckError, match="(empty|unsafe|non-canonical) path"
    ):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_strips_collection_ids_before_deduplication(
    tmp_path, kind
):
    verifier = _load_script("verify_release_artifacts")
    extras = _extra_collection_payloads(
        "skills/extra-one", "duplicate-id", [("one", "unique one")]
    )
    extras.update(
        _extra_collection_payloads(
            "skills/extra-two", "  duplicate-id  ", [("two", "unique two")]
        )
    )
    artifact = tmp_path / (
        "openai4s-0.1.0-py3-none-any.whl"
        if kind == "wheel"
        else "openai4s-0.1.0.tar.gz"
    )
    writer = _write_wheel if kind == "wheel" else _write_sdist
    writer(artifact, verifier, extras=extras)
    verify = verifier.verify_wheel if kind == "wheel" else verifier.verify_sdist

    with pytest.raises(
        verifier.ReleaseCheckError, match="duplicate skill collection id"
    ):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rejects_unlisted_collection_recipe(tmp_path, kind):
    verifier = _load_script("verify_release_artifacts")
    root = "skills/extra-collection"
    extras = _extra_collection_payloads(
        root, "extra-collection", [("declared", "declared fixture")]
    )
    hidden_path = f"{root}/hidden/SKILL.md"
    hidden_payload = b"---\nname: hidden fixture\n---\n"
    extras[hidden_path] = hidden_payload
    manifest_path = f"{root}/MANIFEST.json"
    manifest = json.loads(extras[manifest_path])
    manifest["files"].append(
        {
            "path": "hidden/SKILL.md",
            "sha256": hashlib.sha256(hidden_payload).hexdigest(),
            "size": len(hidden_payload),
        }
    )
    extras[manifest_path] = json.dumps(manifest).encode()
    artifact = tmp_path / (
        "openai4s-0.1.0-py3-none-any.whl"
        if kind == "wheel"
        else "openai4s-0.1.0.tar.gz"
    )
    writer = _write_wheel if kind == "wheel" else _write_sdist
    writer(artifact, verifier, extras=extras)
    verify = verifier.verify_wheel if kind == "wheel" else verifier.verify_sdist

    with pytest.raises(verifier.ReleaseCheckError, match="recipe inventory mismatch"):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rejects_unmanifested_collection_files(
    tmp_path, kind
):
    verifier = _load_script("verify_release_artifacts")
    extra = {"skills/bioskills/stowaway.txt": b"not in the pin\n"}
    if kind == "wheel":
        artifact = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
        _write_wheel(artifact, verifier, extras=extra)
        verify = verifier.verify_wheel
    else:
        artifact = tmp_path / "openai4s-0.1.0.tar.gz"
        _write_sdist(artifact, verifier, extras=extra)
        verify = verifier.verify_sdist

    with pytest.raises(verifier.ReleaseCheckError, match="unmanifested payload"):
        verify(artifact)


@pytest.mark.parametrize("kind", ["wheel", "sdist"])
def test_release_artifact_verifier_rejects_self_consistent_shrunken_collection(
    tmp_path, kind
):
    verifier = _load_script("verify_release_artifacts")
    directories = ["bio-structural-biology-structure-validation"]
    if kind == "wheel":
        artifact = tmp_path / "openai4s-0.1.0-py3-none-any.whl"
        _write_wheel(artifact, verifier, collection_directories=directories)
        verify = verifier.verify_wheel
    else:
        artifact = tmp_path / "openai4s-0.1.0.tar.gz"
        _write_sdist(artifact, verifier, collection_directories=directories)
        verify = verifier.verify_sdist

    with pytest.raises(verifier.ReleaseCheckError, match="must contain 561 skills"):
        verify(artifact)


def test_release_artifact_verifier_rejects_core_dependency():
    verifier = _load_script("verify_release_artifacts")

    with pytest.raises(verifier.ReleaseCheckError, match="non-extra dependencies"):
        verifier._verify_metadata(_metadata(dependency="requests>=2"))

    verifier._verify_metadata(_metadata(dependency='numpy>=1.24; extra == "science"'))


def test_release_artifact_verifier_requires_publishable_metadata():
    verifier = _load_script("verify_release_artifacts")

    with pytest.raises(verifier.ReleaseCheckError, match="no Summary"):
        verifier._verify_metadata(_metadata(summary=""))


def test_installed_release_smoke_requires_the_bioskills_collection(tmp_path):
    smoke = _load_script("release_import_smoke")
    smoke.MIN_CURATED_SKILLS = 1
    smoke.MIN_COLLECTION_SKILLS = 1
    skill = tmp_path / "curated" / "SKILL.md"
    skill.parent.mkdir()
    skill.write_text("recipe\n", encoding="utf-8")

    with pytest.raises(RuntimeError, match="bioSkills marker"):
        smoke._check_skill_catalog(tmp_path)

    boundary = tmp_path / "bioskills"
    boundary.mkdir()
    for name in ("COLLECTION.json", "LICENSE", "MANIFEST.json"):
        (boundary / name).write_text("resource\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="bioSkills collection is incomplete"):
        smoke._check_skill_catalog(tmp_path)


def test_installed_release_smoke_exercises_real_skill_discovery(tmp_path):
    from openai4s.config import Config

    smoke = _load_script("release_import_smoke")
    skills = tmp_path / "skills"
    collection = skills / "bioskills"
    (collection / "first").mkdir(parents=True)
    (collection / "second").mkdir()
    (collection / "COLLECTION.json").write_text(
        '{"id":"bioskills","prompt_line":"bioSkills: {count}"}\n', "utf-8"
    )
    for directory, declared_name in (
        ("first", "Duplicate"),
        ("second", " duplicate "),
    ):
        (collection / directory / "SKILL.md").write_text(
            f"---\nname: {declared_name}\ndescription: fixture\n---\nbody\n",
            "utf-8",
        )
    cfg = Config(data_dir=tmp_path / "data", skills_dir=skills)

    with pytest.raises(RuntimeError, match="not discoverable"):
        smoke._check_discoverable_catalog(cfg, 2)


def test_installed_release_smoke_requires_the_frozen_workflow_count():
    smoke = _load_script("release_import_smoke")
    workflows = [SimpleNamespace(id="tool-bringup")]
    workflows.extend(
        SimpleNamespace(id=f"workflow-{index}")
        for index in range(smoke.MIN_BENCHMARK_WORKFLOWS - 2)
    )

    with pytest.raises(
        RuntimeError, match=f"at least {smoke.MIN_BENCHMARK_WORKFLOWS} required"
    ):
        smoke._check_workflow_catalog(workflows)


def test_installed_release_smoke_floor_follows_the_frozen_catalog():
    """The floor is a commitment about the tree, not a number of its own.

    `MIN_BENCHMARK_WORKFLOWS` was set when the suite had eleven workflows and
    stayed there when `codebase-mode` and `delegation` took it to thirteen, so
    a wheel that lost both would still clear the only check that runs against
    an installed package. Deriving the expectation from `load_workflows()`
    makes the next workflow addition move the floor too.
    """
    from openai4s.benchmark import load_workflows

    smoke = _load_script("release_import_smoke")
    assert smoke.MIN_BENCHMARK_WORKFLOWS == len(load_workflows())


def test_installed_release_smoke_requires_tool_bringup_workflow():
    smoke = _load_script("release_import_smoke")
    workflows = [
        SimpleNamespace(id=f"workflow-{index}")
        for index in range(smoke.MIN_BENCHMARK_WORKFLOWS)
    ]

    with pytest.raises(RuntimeError, match="tool-bringup"):
        smoke._check_workflow_catalog(workflows)

    workflows[-1] = SimpleNamespace(id="tool-bringup")
    smoke._check_workflow_catalog(workflows)


def _write_versions(root: Path, project: str, package: str) -> None:
    (root / "openai4s").mkdir()
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "openai4s"\nversion = "{project}"\n',
        encoding="utf-8",
    )
    (root / "openai4s" / "__init__.py").write_text(
        f'__version__ = "{package}"\n',
        encoding="utf-8",
    )


def test_release_tag_verifier_requires_exact_semver_and_matching_sources(tmp_path):
    verifier = _load_script("verify_release_tag")
    _write_versions(tmp_path, "1.2.3", "1.2.3")

    assert verifier.verify(tmp_path, "v1.2.3") == "1.2.3"
    with pytest.raises(verifier.ReleaseTagError, match="vMAJOR.MINOR.PATCH"):
        verifier.verify(tmp_path, "release-1.2.3")


def test_release_tag_verifier_rejects_version_drift(tmp_path):
    verifier = _load_script("verify_release_tag")
    _write_versions(tmp_path, "1.2.3", "1.2.4")

    with pytest.raises(verifier.ReleaseTagError, match="openai4s/__init__.py=1.2.4"):
        verifier.verify(tmp_path, "v1.2.3")


def test_release_workflow_keeps_source_build_and_offline_install_gates():
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text("utf-8")

    for contract in (
        "python scripts/source_secret_scan.py",
        "uv build --no-sources --out-dir dist --clear",
        "python scripts/verify_release_artifacts.py dist",
        "PIP_NO_INDEX",
        "--no-deps",
        "scripts/release_import_smoke.py",
    ):
        assert contract in workflow


def test_release_quality_installs_every_collection_dependency():
    """The release-SHA gates must collect the same suite as the 3.12 matrix.

    ``tests/test_admet_genetic.py`` imports pandas at module scope.  Installing
    only the dev group therefore makes the quality job fail during collection,
    before it can produce the receipt that staging requires.
    """
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    quality = workflow[
        workflow.index("  quality:") : workflow.index("  platform-checks:")
    ]
    install = "uv sync --locked --extra science --extra chemistry"

    assert install in quality
    assert quality.index(install) < quality.index("scripts/run_quality_gates.py")


def test_publish_workflow_uses_verified_artifact_and_job_scoped_oidc():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")

    for contract in (
        # The entry point is an explicit dispatch against an existing draft.
        "workflow_dispatch:",
        "inputs.publish",
        "inputs.tag",
        "scripts/release_pipeline.py",
        "scripts/verify_release_tag.py",
        "git cat-file -t",
        # The ancestor check moved into the `freeze` job and now names the peeled
        # SHA rather than `HEAD`. It lived in `build`, whose `HEAD` was that job's
        # own independent checkout of a mutable tag -- so it asserted something
        # about whatever the tag pointed at when that one job ran.
        'git merge-base --is-ancestor "$SHA" origin/main',
        "scripts/source_secret_scan.py",
        "scripts/verify_release_artifacts.py",
        "python-package-distributions",
        "environment:",
        "name: pypi",
        "id-token: write",
        "pypa/gh-action-pypi-publish@7245906fb61fa33a13554f9d5fb856fe61758086",
    ):
        assert contract in workflow

    assert workflow.index("id-token: write") > workflow.index("pypi:")


def test_the_workflow_has_no_trigger_that_cannot_fire_for_a_draft():
    """The hole review found: `release: [created]` is not emitted for a draft.

    The whole draft-first design hung off that trigger, so the intended entry
    point could never run; a *non-draft* creation does emit it, and the draft
    conditions on the jobs then skipped attachment and publication. A pipeline
    that cannot be reached is not a pipeline.
    """
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    trigger = workflow[workflow.index("\non:") : workflow.index("permissions:")]
    assert "release:" not in trigger, (
        "GitHub does not emit release events for draft releases; a draft-first "
        "pipeline cannot be triggered by one"
    )
    assert "workflow_dispatch:" in trigger


def test_publishing_requires_an_existing_draft_before_anything_runs():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    guard = workflow[workflow.index("  guard:") : workflow.index("  build:")]
    assert "gh release view" in guard
    assert "isDraft" in guard
    assert "already public" in guard
    # ...and every outward-facing job waits for that proof.
    for job in ("  attach:", "  pypi:"):
        block = workflow[workflow.index(job) : workflow.index(job) + 900]
        assert "guard" in block, f"{job.strip()} may run without the draft check"


def test_every_job_that_reads_the_draft_can_see_it():
    """A draft release is visible only to a caller with push access.

    The workflow-level token is `contents: read`, and under it `gh release view`
    answers "release not found" for an existing draft. The guard inherited that
    token, so the first real publish dispatch (v0.3.0, run 35087359578)
    refused a correct draft. The draft-first design was never reachable. Every
    job that looks the draft up needs `contents: write`. The guard gets it
    only because it runs no repository code, which is held here too.
    """
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    )
    assert workflow["permissions"] == {"contents": "read"}
    readers = {
        name: job
        for name, job in workflow["jobs"].items()
        if any(
            "gh release" in str(step.get("run") or "")
            or "release_pipeline.py" in str(step.get("run") or "")
            for step in job.get("steps") or []
        )
    }
    assert {"guard", "attach", "finalize"} <= set(readers), sorted(readers)
    for name, job in readers.items():
        assert (job.get("permissions") or {}).get(
            "contents"
        ) == "write", f"{name} reads the draft with a token that cannot see it"
    guard_steps = workflow["jobs"]["guard"]["steps"]
    assert all("uses" not in step for step in guard_steps), (
        "the guard holds contents: write, so it must not check out or run "
        "repository code"
    )


def _run_guard(tmp_path, *, publish, pypi, draft=True):
    """Execute the guard's own shell step against a fake `gh` and `curl`."""
    yaml = pytest.importorskip("yaml")
    if shutil.which("jq") is None or shutil.which("bash") is None:
        pytest.skip("the guard step needs bash and jq")
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    )
    (step,) = workflow["jobs"]["guard"]["steps"]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True)
    release = json.dumps({"isDraft": draft, "isPrerelease": False})
    (bin_dir / "gh").write_text(f"#!/bin/sh\necho '{release}'\n", encoding="utf-8")
    curl = "exit 7" if pypi == "unreachable" else f"printf '%s' '{pypi}'"
    (bin_dir / "curl").write_text(
        f'#!/bin/sh\necho "$@" >> "{tmp_path}/curl.args"\n{curl}\n', encoding="utf-8"
    )
    for tool in ("gh", "curl"):
        (bin_dir / tool).chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "TAG": "v9.8.7",
        "PUBLISH": "true" if publish else "false",
        "PYPI_ONLY": "false" if publish else "true",
        "GH_TOKEN": "unused",
        "GH_REPO": "owner/repo",
    }
    return subprocess.run(
        ["bash", "-e", "-c", step["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_the_guard_refuses_to_stage_a_version_pypi_already_has(tmp_path):
    """A second dispatch would clobber the draft with bytes PyPI lacks.

    The build is not byte-reproducible and `attach` uploads with `--clobber`.
    Once PyPI has the version, the pypi job then fails on the reused filename
    and `--only publish` refuses the mismatch, leaving a release no retry can
    finish. Only a definite 404 may let staging start.
    """
    fresh = _run_guard(tmp_path / "fresh", publish=True, pypi="404")
    assert fresh.returncode == 0, fresh.stdout + fresh.stderr
    assert "pypi.org/pypi/openai4s/9.8.7/json" in (
        tmp_path / "fresh" / "curl.args"
    ).read_text("utf-8")

    for case, answer in (
        ("taken", "200"),
        ("broken", "503"),
        ("offline", "unreachable"),
    ):
        refused = _run_guard(tmp_path / case, publish=True, pypi=answer)
        assert refused.returncode != 0, (case, refused.stdout)
    taken = _run_guard(tmp_path / "taken2", publish=True, pypi="200")
    assert "already on PyPI" in taken.stdout
    assert "Re-run the failed finalize job" in taken.stdout

    # `pypi_only` exists for a public release whose PyPI upload never
    # happened; it is not asked, and PyPI answers for it at upload time.
    recovery = _run_guard(tmp_path / "recovery", publish=False, pypi="200", draft=False)
    assert recovery.returncode == 0, recovery.stdout + recovery.stderr
    assert not (tmp_path / "recovery" / "curl.args").exists()


def test_publishing_refuses_a_prerelease_draft():
    """A stable tag must not publish a GitHub Release still marked prerelease.

    The version/tag gate accepts only ``vMAJOR.MINOR.PATCH``, so leaving the
    draft's prerelease flag unchecked could publish stable files to PyPI while
    presenting the matching GitHub Release as a prerelease.
    """
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    guard = workflow[workflow.index("  guard:") : workflow.index("  quality:")]

    assert "--json isDraft,isPrerelease" in guard
    assert "jq -r .isPrerelease" in guard
    assert "stable publication requires a non-prerelease draft" in guard


def test_the_staging_job_consumes_artifacts_and_never_publishes():
    """Running the whole pipeline in the attach job re-ran `build` and
    `pytest` — which the job installs neither of — and, if they happened to
    exist, rebuilt into the very directory holding the verified downloads."""
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    attach = workflow[workflow.index("  attach:") : workflow.index("  pypi:")]
    assert "--from-artifacts" in attach
    assert "--stop-after reverify" in attach
    assert "--draft=false" not in attach
    assert "--only publish" not in attach


def test_the_github_flip_is_the_last_cross_channel_step():
    """It used to happen inside `attach`, with PyPI running afterwards — so an
    OIDC failure, a denied environment approval or a rejected upload left a
    public release with no matching package version."""
    import re

    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    finalize = workflow[workflow.index("  finalize:") :]
    assert "--only publish" in finalize
    needs = re.search(r"^    needs: (.+)$", finalize, re.MULTILINE)
    assert needs, "finalize must declare what it waits for"
    for required in ("attach", "pypi"):
        assert required in needs.group(
            1
        ), f"the GitHub flip must not run before {required!r}"
    assert workflow.index("  finalize:") > workflow.index("  pypi:")


def test_the_irreversible_pypi_upload_waits_for_every_other_required_job():
    """A PyPI version number, once taken, is taken forever.

    With `needs: build` alone, a macOS image that failed to build or failed
    `verify_macos_bundle.py` only skipped the staging job — the upload went
    ahead, and the result was a version live on PyPI whose GitHub Release
    carried no assets. Yanking is not the same as never having published.
    """
    import re

    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    publish = workflow[workflow.index("  pypi:") : workflow.index("  finalize:")]
    needs = re.search(r"^    needs: (.+)$", publish, re.MULTILINE)
    assert needs, "the PyPI job must declare what it waits for"
    for required in ("guard", "build", "macos-app", "attach"):
        assert required in needs.group(1), (
            f"the PyPI upload must not run before {required!r}; it is the "
            f"irreversible step on that channel"
        )


def test_the_pypi_upload_accepts_only_named_results_from_its_needs():
    """`cancelled()` is true only when the whole run is cancelled.

    A job GitHub cancelled passes `!failure() && !cancelled()`, while finalize
    keeps the implicit success(). In publish run 49301479964 GitHub cancelled
    macos-app (no runner), attach staged anyway and the PyPI job waited for
    approval. Refusing one result by name lets every other one through, so
    the condition is a conjunction that names the result accepted from each
    need, and nothing else.
    """
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    )
    pypi = workflow["jobs"]["pypi"]
    condition = " ".join(str(pypi["if"]).split())
    terms, depth, start = [], 0, 0
    for i, char in enumerate(condition):
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth == 0 and condition.startswith(" && ", i):
            terms.append(condition[start:i])
            start = i + len(" && ")
    terms.append(condition[start:])
    assert "macos-app" in pypi["needs"]
    expected = [
        "!failure()",
        "!cancelled()",
        "(inputs.publish || inputs.pypi_only)",
        *(f"needs.{need}.result == 'success'" for need in pypi["needs"][:-1]),
        "(needs.attach.result == 'success' || (inputs.pypi_only"
        " && needs.attach.result == 'skipped'))",
    ]
    assert pypi["needs"][-1] == "attach"
    assert sorted(terms) == sorted(expected)


def test_the_recovery_path_for_a_failed_flip_is_written_down():
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    pipeline = (ROOT / "scripts" / "release_pipeline.py").read_text("utf-8")
    for text in (workflow, pipeline):
        assert "--only publish" in text
        assert "do not rebuild" in text.lower()


def test_release_workflow_macos_asset_defaults_to_omit_and_never_uploads_preview():
    """`macos_asset=omit` is the default; a preview DMG must not be uploaded.

    `macos_asset=notarized` without credentials is a hard failure, not a
    silent omission — that mutation is `缺凭据未省略`.
    """
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    )
    # PyYAML 1.1 treats the key `on` as boolean True.
    macos_input = workflow[True]["workflow_dispatch"]["inputs"]["macos_asset"]
    assert macos_input["default"] == "omit"
    assert macos_input["type"] == "choice"
    assert macos_input["options"] == ["omit", "notarized"]

    jobs = workflow["jobs"]
    macos = jobs["macos-app"]
    assert macos.get("continue-on-error") is not True
    steps = macos["steps"]
    for step in steps:
        assert step.get("continue-on-error") is not True, step.get("name")

    # Only a notarized build needs an Apple Silicon runner. Omitted, the job
    # builds nothing, so it must not wait for one: in publish run 49301479964
    # GitHub found no macOS runner for it within 15 minutes and cancelled it.
    assert macos["runs-on"] == (
        "${{ inputs.macos_asset == 'notarized' && 'macos-15' || 'ubuntu-latest' }}"
    )
    runs_when_omitted = {
        "Reject an unknown macos_asset value",
        "Omit the macOS asset rather than upload a preview DMG",
    }
    for step in steps:
        if step.get("name") not in runs_when_omitted:
            assert "inputs.macos_asset == 'notarized'" in str(
                step.get("if") or ""
            ), step.get("name")

    omit = next(
        step
        for step in steps
        if step.get("name") == "Omit the macOS asset rather than upload a preview DMG"
    )
    assert omit["if"] == "${{ inputs.macos_asset != 'notarized' }}"

    precheck = next(
        step
        for step in steps
        if step.get("name")
        == "Fail fast when notarization was requested without credentials"
    )
    assert precheck["if"] == "${{ inputs.macos_asset == 'notarized' }}"
    assert "describe_macos_image.py --check-notary-credentials" in str(
        precheck.get("run") or ""
    )
    assert precheck.get("continue-on-error") is not True

    notarize = next(
        step
        for step in steps
        if step.get("name") == "Notarize and staple the disk image"
    )
    assert notarize["if"] == "${{ inputs.macos_asset == 'notarized' }}"
    assert "scripts/notarize_macos_dmg.sh" in str(notarize.get("run") or "")
    assert notarize.get("continue-on-error") is not True

    upload = next(
        step for step in steps if "upload-artifact" in str(step.get("uses") or "")
    )
    assert upload["if"] == "${{ inputs.macos_asset == 'notarized' }}"

    attach = jobs["attach"]
    downloads = [
        step
        for step in attach["steps"]
        if (step.get("with") or {}).get("name") == "macos-app-image"
    ]
    assert len(downloads) == 1
    assert downloads[0]["if"] == "${{ inputs.macos_asset == 'notarized' }}"


def test_notarize_script_is_sign_submit_staple_validate_spctl_and_fail_fast():
    script = (ROOT / "scripts" / "notarize_macos_dmg.sh").read_text("utf-8")
    assert "set -euo pipefail" in script
    assert not any(
        line.strip()
        and not line.lstrip().startswith("#")
        and "continue-on-error" in line
        for line in script.splitlines()
    )
    for needle in (
        "codesign --force --sign",
        "notarytool submit",
        "--wait",
        "stapler staple",
        "stapler validate",
        "spctl --assess",
        "post_staple_sha256=",
        "--check-notary-credentials",
        "--precheck",
    ):
        assert needle in script, needle
    # Order: sign, submit, staple, validate, assess — on executable lines,
    # not the header comment that names the same sequence.
    body = "\n".join(
        line
        for line in script.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )
    assert body.index("codesign --force --sign") < body.index("notarytool submit")
    assert body.index("notarytool submit") < body.index("stapler staple")
    assert body.index("stapler staple") < body.index("stapler validate")
    assert body.index("stapler validate") < body.index("spctl --assess")


def test_notary_credentials_fail_fast_and_do_not_contact_apple(monkeypatch):
    """Default unit tests never reach the notary. Missing secrets refuse
    notarized-without-omit rather than uploading a preview."""
    describe = _load_script("describe_macos_image")

    with pytest.raises(RuntimeError, match="macos_asset=omit"):
        describe.require_notary_credentials({})
    with pytest.raises(RuntimeError, match="OPENAI4S_MACOS_SIGNING_IDENTITY"):
        describe.require_notary_credentials(
            {
                "APPLE_ID": "dev@example.invalid",
                "APPLE_TEAM_ID": "TEAMID",
                "APPLE_NOTARY_PASSWORD": "app-specific",
            }
        )
    # Identity without a complete notary set is still not ready.
    with pytest.raises(RuntimeError, match="APPLE_ID"):
        describe.require_notary_credentials(
            {"OPENAI4S_MACOS_SIGNING_IDENTITY": "Developer ID Application: Example"}
        )
    apple_id = describe.require_notary_credentials(
        {
            "OPENAI4S_MACOS_SIGNING_IDENTITY": "Developer ID Application: Example",
            "APPLE_ID": "dev@example.invalid",
            "APPLE_TEAM_ID": "TEAMID",
            "APPLE_NOTARY_PASSWORD": "app-specific",
        }
    )
    assert apple_id["ready"] is True
    assert apple_id["apple_id_set"] is True
    api_key = describe.require_notary_credentials(
        {
            "OPENAI4S_MACOS_SIGNING_IDENTITY": "Developer ID Application: Example",
            "APPLE_API_KEY_ID": "KEYID",
            "APPLE_API_ISSUER": "issuer-uuid",
            "APPLE_API_KEY": "notary-api-key-material",
        }
    )
    assert api_key["api_key_set"] is True


def test_notarize_precheck_exits_nonzero_without_credentials(tmp_path, monkeypatch):
    """The shell entry point is what the workflow runs. Missing secrets must
    fail before `notarytool` / `xcrun` would be invoked."""
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "REPO_ROOT": str(ROOT),
    }
    completed = subprocess.run(
        ["bash", str(ROOT / "scripts" / "notarize_macos_dmg.sh"), "--precheck"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    assert completed.returncode != 0
    combined = (completed.stdout or "") + (completed.stderr or "")
    assert "omit" in combined.lower() or "missing" in combined.lower()
    assert "notarytool" not in combined.lower() or "notarytool submit" not in combined


def test_notarize_precheck_is_quiet_when_credentials_are_present(tmp_path):
    env = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": str(tmp_path),
        "REPO_ROOT": str(ROOT),
        "OPENAI4S_MACOS_SIGNING_IDENTITY": "Developer ID Application: Example",
        "APPLE_ID": "dev@example.invalid",
        "APPLE_TEAM_ID": "TEAMID",
        "APPLE_NOTARY_PASSWORD": "app-specific",
    }
    completed = subprocess.run(
        ["bash", str(ROOT / "scripts" / "notarize_macos_dmg.sh"), "--precheck"],
        capture_output=True,
        text=True,
        env=env,
        cwd=str(ROOT),
    )
    assert completed.returncode == 0, completed.stderr
    assert "ready" in completed.stdout
    assert "notarytool submit" not in (completed.stdout + completed.stderr)


def test_ci_and_release_platform_jobs_never_continue_on_error():
    yaml = pytest.importorskip("yaml")
    for name, job_ids in (
        ("ci.yml", ("linux-sandbox-full", "linux-bwrap-kernel-interrupt")),
        ("release.yml", ("macos-app", "platform-checks", "attach", "finalize")),
    ):
        workflow = yaml.safe_load(
            (ROOT / ".github" / "workflows" / name).read_text("utf-8")
        )
        for job_id in job_ids:
            job = workflow["jobs"][job_id]
            assert job.get("continue-on-error") is not True, f"{name}:{job_id}"
            for step in job.get("steps") or []:
                assert (
                    step.get("continue-on-error") is not True
                ), f"{name}:{job_id}:{step.get('name')}"


def test_the_signing_identity_reaches_the_build_that_can_use_it():
    """Passing it only to the staging job meant configuring the secret changed
    nothing about the image and everything about what the gate believed."""
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    macos = workflow[workflow.index("  macos-app:") : workflow.index("  attach:")]
    assert "OPENAI4S_MACOS_SIGNING_IDENTITY" in macos
    assert "scripts/build_macos_dmg.sh" in macos
    assert "scripts/notarize_macos_dmg.sh" in macos
    assert "describe_macos_image.py" in macos

    build = (ROOT / "scripts" / "build_macos_dmg.sh").read_text("utf-8")
    assert '--sign "$SIGNING_IDENTITY"' in build
    assert "scripts/sign_macos_bundle.py" in build

    # A signing *identity name* is not a signing *identity*: codesign looks it
    # up in a keychain a fresh runner does not have, so release mode could
    # never succeed without importing the certificate first.
    assert "security create-keychain" in macos
    assert "security import" in macos
    assert "MACOS_SIGNING_CERTIFICATE" in macos
    # `secrets` is not available in a step-level `if`; the certificate's
    # presence is surfaced at job level and the import conditions on that env
    # value, or the step is silently unreachable in a real signed run.
    assert "HAS_SIGNING_CERT" in macos
    assert (
        "if: ${{ inputs.macos_asset == 'notarized' && env.HAS_SIGNING_CERT == 'true' }}"
        in macos
    )

    attach = workflow[workflow.index("  attach:") : workflow.index("  pypi:")]
    assert "OPENAI4S_MACOS_SIGNING_IDENTITY" not in attach, (
        "the staging job cannot sign anything, so an identity there can only "
        "be used to infer a signature it never inspected"
    )


def test_distribution_manifest_keeps_release_and_runtime_resources():
    manifest = (ROOT / "MANIFEST.in").read_text("utf-8")

    for contract in (
        "include scripts/*.py",
        "recursive-include docs *.md",
        "recursive-include skills",
        "recursive-include openai4s/compute/templates",
        "recursive-include openai4s/kernel *.R",
        "recursive-include openai4s/server/webui",
        "global-exclude *.py[cod]",
    ):
        assert contract in manifest


# ---------------------------------------------------------------------------
# Linux and Windows desktop packaging
# ---------------------------------------------------------------------------


def test_every_desktop_bundle_pre_bakes_the_same_science_stack():
    """One manifest, or the two platforms quietly ship different stacks.

    The macOS image used to own this list. The moment a second platform grew a
    bundle, "what we install" and "what we check" became four things instead of
    two, and the one that stopped matching would be the one nobody ran.
    """
    contract = _load_script("bundle_contract")
    packages = contract.manifest_packages()
    assert len(packages) >= 30
    assert ("rdkit", "rdkit") in packages
    assert ("scikit-learn", "sklearn") in packages

    # A `skip_arch=` annotation excludes the package for that architecture
    # only: the builder drops it and the verifier must not demand it there.
    assert ("scikit-misc==0.5.2", "skmisc") in packages
    aarch64 = contract.manifest_packages("aarch64")
    assert ("scikit-misc==0.5.2", "skmisc") not in aarch64
    assert ("rdkit", "rdkit") in aarch64
    assert "skmisc" not in contract.bundled_imports("aarch64")
    assert "skmisc" in contract.bundled_imports()

    for builder in ("build_macos_dmg.sh", "build_linux_bundle.sh"):
        text = (ROOT / "scripts" / builder).read_text("utf-8")
        assert "scripts/bundled_packages.txt" in text, f"{builder} bundles its own list"
    linux = (ROOT / "scripts" / "build_linux_bundle.sh").read_text("utf-8")
    assert "skip_arch=" in linux, "the linux builder must honor skip_arch"

    for verifier in ("verify_macos_bundle", "verify_linux_bundle"):
        source = (ROOT / "scripts" / f"{verifier}.py").read_text("utf-8")
        assert "from bundle_contract import bundled_imports" in source, (
            f"{verifier} does not read the shared manifest, so the set it "
            "enforces can drift from the set that was installed"
        )


def test_desktop_bundle_contract_requires_the_pinned_collection(tmp_path):
    contract = _load_script("bundle_contract")
    for relative in contract.REQUIRED_SOURCES:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("resource\n", encoding="utf-8")
    for index in range(contract.MIN_SKILLS):
        skill = tmp_path / "skills" / f"curated-{index}" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text("recipe\n", encoding="utf-8")

    with pytest.raises(contract.BundleCheckError, match="0 bioSkills recipes"):
        contract.check_sources(tmp_path)


def test_desktop_bundle_contract_rehashes_all_collection_resources(tmp_path):
    contract = _load_script("bundle_contract")
    contract.MIN_SKILLS = 1
    contract.MIN_COLLECTION_SKILLS = 1
    for relative in contract.REQUIRED_SOURCES:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("resource\n", encoding="utf-8")
    curated = tmp_path / "skills" / "curated" / "SKILL.md"
    curated.parent.mkdir(parents=True)
    curated.write_text("recipe\n", encoding="utf-8")
    collection = tmp_path / "skills" / "bioskills"
    recipe = collection / "bio-fixture" / "SKILL.md"
    helper = collection / "bio-fixture" / "scripts" / "helper.py"
    recipe.parent.mkdir(parents=True)
    helper.parent.mkdir(parents=True)
    recipe.write_text("---\nname: fixture\n---\nbody\n", encoding="utf-8")
    helper.write_text("VALUE = 1\n", encoding="utf-8")
    manifested = [collection / "LICENSE", recipe, helper]
    manifest = {
        "upstream": {"commit": contract.BIOSKILLS_COMMIT},
        "skill_count": 1,
        "files": [
            {
                "path": path.relative_to(collection).as_posix(),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "size": path.stat().st_size,
            }
            for path in manifested
        ],
    }
    manifest_payload = json.dumps(manifest).encode()
    (collection / "MANIFEST.json").write_bytes(manifest_payload)
    contract.BIOSKILLS_MANIFEST_SHA256 = hashlib.sha256(manifest_payload).hexdigest()

    assert contract.check_sources(tmp_path) == 2

    curated.rename(curated.with_name("skill.md"))
    with pytest.raises(contract.BundleCheckError, match="mis-cased runtime sentinel"):
        contract.check_sources(tmp_path)
    curated.with_name("skill.md").rename(curated)

    external_curated = tmp_path / "external-curated"
    external_curated.mkdir()
    (external_curated / "SKILL.md").write_text("recipe\n", encoding="utf-8")
    curated_link = tmp_path / "skills" / "curated-link"
    try:
        curated_link.symlink_to(external_curated, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")
    with pytest.raises(contract.BundleCheckError, match="must not contain symlinks"):
        contract.check_sources(tmp_path)
    curated_link.unlink()

    external = tmp_path / "external-helper.py"
    external.write_text("VALUE = 1\n", encoding="utf-8")
    helper.unlink()
    try:
        helper.symlink_to(external)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")
    with pytest.raises(contract.BundleCheckError, match="must not contain symlinks"):
        contract.check_sources(tmp_path)

    helper.unlink()
    with pytest.raises(contract.BundleCheckError, match="inventory mismatch"):
        contract.check_sources(tmp_path)


def test_desktop_bundle_contract_rejects_a_symlinked_skills_ancestor(tmp_path):
    contract = _load_script("bundle_contract")
    source = tmp_path / "bundle-src"
    source.mkdir()
    for relative in contract.REQUIRED_SOURCES:
        if relative.startswith("skills/"):
            continue
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("resource\n", encoding="utf-8")
    try:
        (source / "skills").symlink_to(ROOT / "skills", target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")

    with pytest.raises(
        contract.BundleCheckError, match="must not contain symlinks: skills"
    ):
        contract.check_sources(source)


def test_desktop_bundle_contract_rejects_a_symlinked_source_root(tmp_path):
    contract = _load_script("bundle_contract")
    source = tmp_path / "bundle-src"
    try:
        source.symlink_to(ROOT, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")

    with pytest.raises(
        contract.BundleCheckError, match="source tree root must not be a symlink"
    ):
        contract.check_sources(source)


def test_macos_bundle_layout_rejects_symlinked_resources_ancestor(tmp_path):
    verifier = _load_script("verify_macos_bundle")
    app = tmp_path / "OpenAI4S.app"
    contents = app / "Contents"
    contents.mkdir(parents=True)
    external = tmp_path / "build-machine-resources"
    (external / "src").mkdir(parents=True)
    try:
        (contents / "Resources").symlink_to(external, target_is_directory=True)
    except OSError as error:
        pytest.skip(f"symlinks unavailable: {error}")

    with pytest.raises(
        verifier.BundleCheckError, match="source path must not contain symlinks"
    ):
        verifier._check_layout(app)


def test_desktop_bundle_contract_accepts_the_reviewed_repository_pin():
    contract = _load_script("bundle_contract")

    assert contract.check_sources(ROOT) >= 602


def test_pinned_collection_root_stays_in_the_directory_docs_gate():
    checker = _load_script("check_directory_readmes")
    root = PurePosixPath("skills/bioskills")

    assert not checker._excluded(root)
    assert not checker._excluded(root / "README.md")
    assert not checker._excluded(root / "MANIFEST.json")
    assert checker._excluded(root / "bio-example" / "SKILL.md")


def test_the_linux_bundle_ships_the_resources_only_a_runtime_check_would_miss():
    build = (ROOT / "scripts" / "build_linux_bundle.sh").read_text("utf-8")
    # Same omissions that have bitten the DMG: the benchmark manifests, the
    # Skill catalog, and the environment specs are all resolved by path at
    # runtime, so leaving one out fails long after the build looked green.
    for tree in ("/workflows", "/skills", "/envs", "/openai4s_worker_runtime"):
        assert tree in build, f"the Linux bundle does not copy {tree}"
    # Hash-based bytecode, or the app rewrites its own tree on first import and
    # recompiles the whole stack on every launch from a read-only unpack.
    assert "--invalidation-mode unchecked-hash" in build
    # A cross-build produces a real image but an unexecuted one. It has to say
    # so: a skipped smoke that reads like a passed one is how an untested image
    # gets released.
    assert "cross-build" in build.lower()


def _desktop_string_value(value: str) -> str:
    """Decode the desktop-file string layer (Desktop Entry spec section 4)."""
    escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    decoded = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\":
            index += 1
            assert index < len(value), "incomplete desktop string escape"
            char = escapes[value[index]]
        decoded.append(char)
        index += 1
    return "".join(decoded)


def _desktop_launcher_argv(value: str) -> list[str]:
    """Parse executable arguments using section 7, not shell quoting rules.

    Quoting is undone after the string layer, and field codes are expanded
    last. This launcher takes no file/URL arguments, so only literal %% is
    permitted; treating %F in an unpack path as files is a broken launch.

    This is the specification's reading order, not a desktop's. GLib (since
    2.36) and KIO both check that the Exec program exists *before* they expand
    %%, so a path containing a percent sign decodes correctly here and is still
    dropped by GNOME and KDE -- which is why install.sh warns about one and the
    test below asserts that it does.
    """
    command = _desktop_string_value(value)
    reserved = "\t\n\r\"'\\><~|&;$*?#()`"
    arguments = []
    index = 0
    while index < len(command):
        if command[index] == " ":
            index += 1
            continue
        argument = []
        if command[index] == '"':
            index += 1
            while index < len(command) and command[index] != '"':
                char = command[index]
                if char == "\\":
                    index += 1
                    assert index < len(command), "incomplete Exec argument escape"
                    char = command[index]
                    assert char in '\\"`$', "invalid Exec argument escape"
                else:
                    assert char not in "`$", "unescaped character in quoted argument"
                argument.append(char)
                index += 1
            assert index < len(command), "unterminated Exec argument quote"
            index += 1
            assert index == len(command) or command[index] == " "
        else:
            while index < len(command) and command[index] != " ":
                assert command[index] not in reserved, "unquoted reserved character"
                argument.append(command[index])
                index += 1
        arguments.append("".join(argument))
    argv = []
    for decoded in arguments:
        expanded = []
        index = 0
        while index < len(decoded):
            char = decoded[index]
            if char == "%":
                index += 1
                assert (
                    index < len(decoded) and decoded[index] == "%"
                ), "the executable path contains an unescaped desktop field code"
            expanded.append(char)
            index += 1
        argv.append("".join(expanded))
    return argv


def test_a_bundle_missing_a_shipped_web_ui_asset_fails_the_verifier(tmp_path):
    """Deleting a required interface resource is a release failure, not a warning.

    The verifier's whole job is to judge what ships. The default shell names its
    entrypoint through a content-hashed Vite path, so a bundle can keep a
    plausible `dist/index.html` while the module it loads is gone; the daemon
    then serves a blank workbench to every user of that release. The contract
    reads the shell and resolves each same-origin asset it names.
    """
    contract = _load_script("bundle_contract")
    src = tmp_path / "src"
    web = src / "openai4s" / "server" / "webui"
    (web / "dist" / "assets").mkdir(parents=True)
    (web / "dist" / "index.html").write_text(
        "<!doctype html><html><head>"
        '<link rel="stylesheet" href="/static/dist/assets/app.css">'
        "</head><body>"
        '<script type="module" src="/static/dist/assets/app.js"></script>'
        "</body></html>",
        encoding="utf-8",
    )
    (web / "dist" / "assets" / "app.css").write_text("body{}", encoding="utf-8")
    (web / "dist" / "assets" / "app.js").write_text("console.log(1)", encoding="utf-8")
    contract.check_web_assets(src)

    (web / "dist" / "assets" / "app.js").unlink()
    with pytest.raises(
        contract.BundleCheckError, match="default Web UI resource is missing"
    ):
        contract.check_web_assets(src)


def _generated_linux_bundle(tmp_path, directory, themed_icon):
    """A bundle directory written by the shipped step-6 generator, not installed."""
    bash = shutil.which("bash")
    if bash is None or os.name != "posix":
        pytest.skip("Linux installer requires a POSIX host with Bash")
    app = tmp_path / directory
    (app / "bin").mkdir(parents=True)
    (app / "runtime" / "bin").mkdir(parents=True)
    (app / "runtime" / "bin" / "python3").symlink_to(sys.executable)
    for relative, output in (("OpenAI4S", "desktop"), ("bin/openai4s", "cli")):
        script = app / relative
        script.write_text(f"#!/bin/sh\nprintf '%s\\n' '{output}'\n", encoding="utf-8")
        script.chmod(0o755)
    icon = app / "share/icons/hicolor/512x512/apps/openai4s.png"
    if themed_icon:
        icon.parent.mkdir(parents=True)
        icon.write_bytes(b"test icon")

    home = tmp_path / "home $user & quoted"
    data = home / "share\\name %F"
    bins = home / "bin overrides"
    user_data = home / ".openai4s" / "keep.txt"
    user_data.parent.mkdir(parents=True)
    user_data.write_text("saved session", encoding="utf-8")
    env = {
        **os.environ,
        "APPDIR": str(app),
        "APP_NAME": "OpenAI4S",
        "APP_NAME_LOWER": "openai4s",
        "HOME": str(home),
        "XDG_BIN_HOME": str(bins),
        "XDG_DATA_HOME": str(data),
    }
    build = (ROOT / "scripts" / "build_linux_bundle.sh").read_text("utf-8")
    start = build.index('echo "-- [6/10]')
    end = build.index("# 7) icons.", start)
    subprocess.run(
        [bash, "-c", build[start:end]], env=env, check=True, capture_output=True
    )
    return app, env, data, bins, user_data


@pytest.mark.parametrize(
    "directory",
    [
        "ordinary-bundle",
        "bundle with spaces",
        "bundle $HOME 'single' \"double\" \\backslash %F %% & | `tick` ;<>~*?#()",
        "bundle @APPDIR@ @ICON@",
    ],
)
@pytest.mark.parametrize("themed_icon", [True, False])
def test_linux_installer_launches_from_relocated_paths(
    tmp_path, directory, themed_icon
):
    """Run the shipped generator and installer, then launch the rendered Exec."""
    app, env, data, bins, user_data = _generated_linux_bundle(
        tmp_path, directory, themed_icon
    )
    icon = app / "share/icons/hicolor/512x512/apps/openai4s.png"
    installed = subprocess.run(
        [str(app / "install.sh")], env=env, check=True, capture_output=True
    )
    # Escaping cannot make a percent sign launch from a GLib or KIO menu (see
    # `_desktop_launcher_argv`), so the installer has to say so -- and only then.
    assert (b"path contains '%'" in installed.stderr) == ("%" in directory)

    desktop = data / "applications/openai4s.desktop"
    fields = dict(
        line.split("=", 1)
        for line in desktop.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    argv = _desktop_launcher_argv(fields["Exec"])
    assert argv == [str(app.resolve() / "OpenAI4S")]
    assert subprocess.check_output(argv, env=env, text=True).strip() == "desktop"
    assert _desktop_string_value(fields["Icon"]) == (
        "openai4s" if themed_icon else str(icon.resolve())
    )
    cli = bins / "openai4s"
    assert cli.resolve() == (app / "bin/openai4s").resolve()
    assert subprocess.check_output([str(cli)], env=env, text=True).strip() == "cli"
    if themed_icon:
        assert (data / "icons/hicolor/512x512/apps/openai4s.png").read_bytes() == (
            b"test icon"
        )

    subprocess.run(
        [str(app / "uninstall.sh")], env=env, check=True, capture_output=True
    )
    assert not desktop.exists()
    assert not cli.is_symlink()
    assert not (data / "icons/hicolor/512x512/apps/openai4s.png").exists()
    assert user_data.read_text(encoding="utf-8") == "saved session"


def test_linux_installer_refuses_a_template_it_cannot_fill(tmp_path):
    """Whole-line replacement that matches nothing has to fail, not pass through.

    The renderer looks each template line up by exact text. A line that drifted
    from its key -- an argument appended to Exec, a renamed launcher -- was
    written out unchanged with exit 0, installing a menu entry that launches the
    literal string `@APPDIR@`; the bundle verifier's substring checks still pass
    such a template.
    """
    app, env, data, _bins, _user_data = _generated_linux_bundle(
        tmp_path, "drifted bundle", True
    )
    template = app / "share/applications/openai4s.desktop.in"
    template.write_text(
        template.read_text("utf-8").replace(
            "Exec=@APPDIR@/OpenAI4S", "Exec=@APPDIR@/OpenAI4S %U"
        ),
        encoding="utf-8",
    )
    installed = subprocess.run([str(app / "install.sh")], env=env, capture_output=True)
    assert installed.returncode != 0
    assert b"Exec=@APPDIR@/OpenAI4S" in installed.stderr
    assert not (data / "applications/openai4s.desktop").exists()


def test_linux_installer_carries_a_legacy_encoded_path_through(tmp_path):
    """`sed` was byte-transparent; the renderer that replaced it has to be too.

    argv reaches Python surrogate-escaped. Writing that back as strict UTF-8
    raised -- after `write_text` had already opened the destination, so a
    re-install under a legacy-encoded directory left the working menu entry at
    zero bytes and aborted with the CLI link and icons half installed. Only the
    rendering program is run here: APFS will not create such a directory, and
    argv carries the bytes on every POSIX host.
    """
    app, _env, _data, _bins, _user_data = _generated_linux_bundle(
        tmp_path, "legacy bundle", True
    )
    installer = (app / "install.sh").read_text("utf-8")
    program = installer.split("<<'DESKTOP_ENTRY'\n", 1)[1].split(
        "\nDESKTOP_ENTRY\n", 1
    )[0]
    destination = tmp_path / "rendered.desktop"
    destination.write_text("the previous, working entry\n", encoding="utf-8")
    icon = b"/home/j\xfcrgen/icons/openai4s.png"

    subprocess.run(
        [sys.executable, "-I", "-", str(app), icon, str(destination)],
        input=program.encode("utf-8"),
        check=True,
        capture_output=True,
    )
    assert b"Icon=" + icon + b"\n" in destination.read_bytes()


def test_the_linux_verifier_runs_the_installer_it_ships(tmp_path):
    """The bundle gate executes install.sh; a static read cannot see it fail.

    install.sh renders the menu entry with the *bundled* interpreter. The
    verifier already ran that interpreter and never ran the installer, so an
    installer that could not start it, or a template it could no longer fill,
    shipped with every gate green. The generated bundle here stands in for the
    unpacked archive; on the release runner the same check meets the real one.
    """
    verifier = _load_script("verify_linux_bundle")
    app, _env, _data, _bins, _user_data = _generated_linux_bundle(
        tmp_path, "bundle with spaces", True
    )
    verifier._check_installer_runs(app)

    # A template line the renderer has no key for: substring checks still pass.
    template = app / "share/applications/openai4s.desktop.in"
    shipped = template.read_text("utf-8")
    template.write_text(
        shipped.replace("Exec=@APPDIR@/OpenAI4S", "Exec=@APPDIR@/OpenAI4S %U"),
        encoding="utf-8",
    )
    verifier._check_desktop_entry(app)
    with pytest.raises(verifier.BundleCheckError, match="did not run against"):
        verifier._check_installer_runs(app)
    template.write_text(shipped, encoding="utf-8")

    # An embedded interpreter that will not start for the installer.
    runtime = app / "runtime" / "bin" / "python3"
    runtime.unlink()
    runtime.write_text("#!/bin/sh\necho 'no isolated mode here' >&2\nexit 1\n", "utf-8")
    runtime.chmod(0o755)
    with pytest.raises(verifier.BundleCheckError, match="no isolated mode here"):
        verifier._check_installer_runs(app)


def test_a_linux_receipt_without_runtime_smoke_is_refused(tmp_path):
    """The release receipt gate treats executed evidence as part of the receipt.

    A build receipt binds bytes to a commit; schema 3 additionally requires the
    Linux artifact to carry the appendix-B.4 runtime-smoke report. A receipt
    written without it is a claim about bytes nothing ran, so the builder must
    refuse before such a document can reach staging.
    """
    receipts = _load_script("release_receipts")
    linux = tmp_path / "OpenAI4S-0.2.0-linux-x86_64.tar.gz"
    linux.write_bytes(b"linux-bundle")
    with pytest.raises(receipts.ReceiptError, match="never executed"):
        receipts.build_build_receipt(
            "linux",
            "a" * 40,
            [linux],
            workflow_run_id="7100",
            workflow_inputs={
                "tag": "v0.2.0",
                "publish": False,
                "pypi_only": False,
                "macos_asset": "omit",
            },
            runtime_smoke=None,
        )


def test_the_windows_package_has_no_native_windows_execution_path():
    """Both halves, because either alone is satisfiable by a broken package."""
    launcher = (ROOT / "scripts" / "windows" / "openai4s.ps1").read_text("utf-8")
    assert "wsl.exe" in launcher
    assert "platform_support.py" in launcher, (
        "the launcher must say why it goes through WSL2, at the place someone "
        "would otherwise 'simplify' it into starting Python directly"
    )
    # WSL 1 has no user namespaces, so bubblewrap cannot start and cells would
    # run unisolated — the silent degradation the platform tiers exist to rule
    # out. Refusing it is not optional.
    assert "wsl --set-version" in launcher
    assert "wsl --install" in launcher

    verifier = (ROOT / "scripts" / "verify_windows_zip.py").read_text("utf-8")
    for suffix in ('".exe"', '".dll"', '".pyd"'):
        assert suffix in verifier


def test_the_windows_launcher_opens_the_authenticated_url_and_requires_sandbox():
    launcher = (ROOT / "scripts" / "windows" / "openai4s.ps1").read_text("utf-8")
    bootstrap = (ROOT / "scripts" / "windows" / "bootstrap.sh").read_text("utf-8")

    assert "Get-AppUrl" in launcher
    assert "Start-Process $appUrl" in launcher
    assert "Start-Process $Url" not in launcher
    assert "OPENAI4S_WSL_PYPI_INDEX" in launcher
    assert "Test-LocalhostForwardingDisabled" in launcher
    assert "Get-WslIpv4" in launcher
    # A distro that already holds ~/.openai4s data must keep winning selection,
    # and the default mirrors must be disablable without deleting the env var.
    assert "Test-DistroHasInstall" in launcher
    assert "if ($PypiIndex -eq 'off') { $PypiIndex = '' }" in launcher
    assert "if ($CondaMirror -eq 'off') { $CondaMirror = '' }" in launcher
    assert "$PypiIndexOff = $PypiIndex -eq 'off'" in launcher
    assert "$CondaMirrorOff = $CondaMirror -eq 'off'" in launcher
    assert "'OPENAI4S_PYPI_INDEX_URL=off'" in launcher
    assert "'OPENAI4S_CONDA_MIRROR=off'" in launcher
    # Padded-column split: a name with a space and a localized multi-word
    # STATE are indistinguishable under a bare `\s+`, and `wsl -l -v` produces
    # both.
    assert "$fields = $text -split '\\s{2,}'" in launcher
    assert "@($fields[0..($fields.Count - 3)]) -join ' '" in launcher
    assert "Get-WslLogCommand" in launcher
    # The guidance command is printed for a user to paste, and `OpenAI4S.cmd`
    # is a cmd.exe wrapper: no inner `sh -lc`, so no single quotes cmd would
    # not honour, and no whitespace in the data dir to need any.
    assert 'return "wsl -d `"$Distro`" -- tail -40 $WslLogPath"' in launcher
    assert "$Value -match '\\s'" in launcher
    # `url`/`status` render the BIND host, which for a wildcard is `localhost`
    # -- unreachable from Windows with forwarding off. The passthrough
    # re-authorities what they print, not just the auto-open URL.
    assert '$loopback = "http://(localhost|127\\.0\\.0\\.1):$AppPort"' in launcher
    assert "[regex]::Replace($line, $loopback" in launcher
    assert 'wsl --set-version `"$($named.Name)`" 2' in launcher
    assert "$BindHost" in launcher
    assert "$ClientHost" in launcher
    assert "Get-AppBaseUrl" in launcher
    assert "BeginConnect($ClientHost" in launcher
    assert "$BindHost -eq '0.0.0.0'" in launcher
    assert "if ($BindHost -ne '0.0.0.0')" in launcher
    assert "must be an IPv4 address or IPv4-capable hostname" in launcher
    assert "'dev', 'eth0', 'scope', 'global'" in launcher
    assert "'route', 'get', '192.0.2.1'" in launcher
    assert '$proxyBypass = "127.0.0.1,localhost,$AppHost"' in launcher
    assert '"NO_PROXY=$proxyBypass"' in launcher
    assert '"no_proxy=$proxyBypass"' in launcher
    assert "$FakeIpDnsMode" in launcher
    assert '"OPENAI4S_FAKE_IP_DNS_MODE=$FakeIpDnsMode"' in launcher
    assert "if (-not (Test-SandboxIndependentCli $Arguments))" in launcher
    for command in ("status", "url", "stop", "doctor", "verify-package"):
        assert f"'{command}'" in launcher
    assert 'MIN_BWRAP_VERSION="0.8.0"' in bootstrap
    for flag in (
        "--die-with-parent",
        "--new-session",
        "--unshare-ipc",
        "--unshare-uts",
        "--unshare-net",
    ):
        assert flag in bootstrap
    assert "--unshare-user" not in bootstrap
    assert "--uid 0" not in bootstrap
    assert "--gid 0" not in bootstrap
    assert "OPENAI4S_KERNEL_SANDBOX" in bootstrap
    assert "configure_fake_ip_dns" in bootstrap
    assert "OPENAI4S_ALLOW_FAKE_IP_DNS" in bootstrap
    assert "198.18.*|198.19.*" in bootstrap
    # No third-party DNS lookup in front of a command that cannot egress --
    # `stop` most of all, which has to work when DNS is what is wedged.
    assert "status|url|stop|--help|-h|help) ;;" in bootstrap
    assert "--no-browser" in bootstrap
    assert 'exec "$APP/bin/openai4s" serve' in bootstrap
    assert "--detached" not in bootstrap
    # User-edited mirror files survive relaunch, and explicit `off` has a real
    # state transition instead of leaving the old managed mirror in place.
    assert 'MANAGED_MARK="managed-by-openai4s-windows-launcher"' in bootstrap
    assert 'FRESH_INSTALL="${2:-0}"' in bootstrap
    assert 'if [ "$PYPI_INDEX" = "off" ]' in bootstrap
    assert 'if [ "$CONDA_MIRROR" = "off" ]' in bootstrap
    assert 'rm -f -- "$CONDARC_FILE"' in bootstrap


def test_the_windows_launcher_does_not_leak_native_stdout_into_its_return_value():
    """A native command's stdout IS the function's return value in PowerShell.

    `& wsl.exe ...` writes to the success stream, so a bare call followed by
    `return $LASTEXITCODE` returns @('installed /home/.../OpenAI4S-...', 0),
    not 0. bootstrap.sh prints on stdout in every *success* path
    ("already-installed", "installed", "serving http://...") and sends
    failures to stderr, so the defect fires precisely when the install
    worked: `$code -ne 0` filters the array to its one non-zero element,
    `if` reads a non-empty array as true, and the launcher reports "the
    Linux bundle could not be installed" after installing it. `exit $code`
    then cannot convert Object[] to Int32.

    Pinned statically because nothing executes this: no CI runner has WSL,
    so `Invoke-Bootstrap` is unreachable even on the windows-latest job,
    which parses the file and stops.
    """
    launcher = (ROOT / "scripts" / "windows" / "openai4s.ps1").read_text("utf-8")
    calls = [
        line.strip()
        for line in launcher.splitlines()
        if line.lstrip().startswith("& wsl.exe")
    ]

    assert calls, "the launcher must still go through wsl.exe"
    for call in calls:
        consumes_output = call.endswith("| Out-Host") or (
            "| ForEach-Object" in call and "Write-Host" in call
        )
        assert consumes_output, (
            "a wsl.exe invocation whose value is not captured must pipe to "
            f"a host-only sink, or its stdout becomes part of the return value: {call}"
        )


def test_the_windows_launcher_tolerates_successful_wsl_stderr_diagnostics():
    """PowerShell 5.1 turns native stderr into errors under the global Stop.

    Current WSL emits a localized NAT/proxy warning on stderr before successful
    ``--exec`` commands. The launcher must judge native calls by LASTEXITCODE,
    or an unrelated Windows proxy setting makes first launch fail before the
    package path is translated.
    """

    launcher = (ROOT / "scripts" / "windows" / "openai4s.ps1").read_text("utf-8")

    assert "function Invoke-WslCaptureNative" in launcher
    assert "$ErrorActionPreference = 'Continue'" in launcher
    assert "$code = $LASTEXITCODE" in launcher
    assert "$previousPreference" in launcher
    assert "$paths = @(" in launcher
    assert "$selectedPath = $paths[0]" in launcher
    assert "return [string]$selectedPath" in launcher


def test_the_windows_launcher_sources_stay_pure_ascii():
    """Windows PowerShell 5.1 reads a BOM-less .ps1 as ANSI, not UTF-8.

    A UTF-8 em dash decodes under cp1252 to three characters ending in 0x94 =
    U+201D, which PowerShell accepts as a *closing double quote* -- so a dash
    inside a string literal ends the string and the parse collapses far below
    it. Found on a real windows-latest runner: pwsh 7 parsed the file happily
    while `powershell.exe`, the one `OpenAI4S.cmd` actually invokes, failed 200
    lines away from the cause. Asserted here as well as in the packaged
    verifier so it is caught before anything is built.
    """
    for name in ("openai4s.ps1", "OpenAI4S.cmd", "bootstrap.sh"):
        body = (ROOT / "scripts" / "windows" / name).read_bytes()
        try:
            body.decode("ascii")
        except UnicodeDecodeError as error:
            line = body[: error.start].count(b"\n") + 1
            pytest.fail(
                f"scripts/windows/{name} line {line} is not ASCII: "
                f"{body[error.start:error.start + 1]!r}"
            )


def test_the_wsl_bootstrap_never_acquires_carriage_returns():
    """A Windows checkout must not corrupt shell entry points before build."""
    attributes = (ROOT / ".gitattributes").read_text("utf-8")
    shell_rule = "*.sh text eol=lf"
    pinned_rule = "skills/bioskills/** -text -whitespace"
    assert shell_rule in attributes
    assert pinned_rule in attributes
    assert attributes.index(shell_rule) < attributes.index(pinned_rule)

    assert b"\r" not in (ROOT / "scripts" / "windows" / "bootstrap.sh").read_bytes()
    build = (ROOT / "scripts" / "build_windows_zip.sh").read_text("utf-8")
    assert 'to_lf "$SOURCES/bootstrap.sh"' in build
    for windows_side in ("OpenAI4S.cmd", "openai4s.ps1"):
        assert windows_side in build


def _write_fake_linux_payload(
    path: Path, version: str, arch: str, marker: str = "placeholder"
) -> str:
    """A tarball with the shape the Windows launcher depends on, and nothing else.

    ``marker`` changes the payload bytes, and so its digest, without changing
    the bundle directory name -- which is what an update of the same version
    looks like to `install`.
    """
    top = f"OpenAI4S-{version}-linux-{arch}"
    executable = (
        "OpenAI4S",
        "bin/openai4s",
        "install.sh",
        "uninstall.sh",
        "runtime/bin/python3",
    )
    plain = (
        "VERSION",
        "LICENSE",
        "runtime/pip.conf",
        "share/applications/openai4s.desktop.in",
        "src/openai4s/__init__.py",
    )
    with tarfile.open(path, "w:gz") as archive:
        for relative in executable + plain:
            payload = marker.encode("utf-8") + b"\n"
            info = tarfile.TarInfo(f"{top}/{relative}")
            info.size = len(payload)
            info.mode = 0o755 if relative in executable else 0o644
            archive.addfile(info, io.BytesIO(payload))
    return top


def _run_windows_bootstrap_install(
    tmp_path: Path,
    tarball: Path,
    digest: str,
    bundle_dir: str,
    **overrides: str,
) -> subprocess.CompletedProcess[str]:
    shell = shutil.which("sh")
    if shell is None or not sys.platform.startswith("linux"):
        pytest.skip("the Windows bootstrap integration contract needs Linux/WSL tools")
    data_dir = tmp_path / "data"
    env = os.environ.copy()
    for name in (
        "OPENAI4S_PYPI_INDEX_URL",
        "OPENAI4S_CONDA_MIRROR",
        "OPENAI4S_DATA_DIR",
        "XDG_BIN_HOME",
    ):
        env.pop(name, None)
    env.update(
        {
            "HOME": str(tmp_path / "home"),
            "XDG_BIN_HOME": str(tmp_path / "bin"),
            "OPENAI4S_DATA_DIR": str(data_dir),
            **overrides,
        }
    )
    return subprocess.run(
        [
            shell,
            str(ROOT / "scripts" / "windows" / "bootstrap.sh"),
            "install",
            str(tarball),
            digest,
            bundle_dir,
        ],
        check=False,
        capture_output=True,
        text=True,
        env=env,
    )


def test_windows_launcher_off_restores_official_indexes(tmp_path):
    tarball = tmp_path / "OpenAI4S-9.9.9-linux-x86_64.tar.gz"
    bundle_dir = _write_fake_linux_payload(tarball, "9.9.9", "x86_64")
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    mirror = "https://mirror.example.invalid"

    installed = _run_windows_bootstrap_install(
        tmp_path,
        tarball,
        digest,
        bundle_dir,
        OPENAI4S_PYPI_INDEX_URL=f"{mirror}/simple",
        OPENAI4S_CONDA_MIRROR=f"{mirror}/anaconda",
    )
    assert installed.returncode == 0, installed.stderr

    data_dir = tmp_path / "data"
    pip_conf = data_dir / "app" / "current" / "runtime" / "pip.conf"
    condarc = data_dir / "network" / "condarc"
    assert mirror in pip_conf.read_text("utf-8")
    assert mirror in condarc.read_text("utf-8")

    disabled = _run_windows_bootstrap_install(
        tmp_path,
        tarball,
        digest,
        bundle_dir,
        OPENAI4S_PYPI_INDEX_URL="off",
        OPENAI4S_CONDA_MIRROR="off",
    )
    assert disabled.returncode == 0, disabled.stderr
    restored = pip_conf.read_text("utf-8")
    assert "managed-by-openai4s-windows-launcher" in restored
    assert "index-url" not in restored
    assert "user = true" in restored
    assert "break-system-packages = true" in restored
    assert not condarc.exists()


def test_windows_launcher_claims_the_pristine_bundle_pip_conf_on_install(tmp_path):
    """A first launch with no mirror selected must not strand the file forever.

    The bundle ships an unmarked `pip.conf`. Ownership is decided by the
    managed marker, so if the install leaves that pristine file unmarked, every
    later launch reads "no marker, not a fresh install" and reports it
    user-managed -- and setting OPENAI4S_WSL_PYPI_INDEX afterwards silently
    never takes effect, with no way back short of deleting the file by hand.
    """

    tarball = tmp_path / "OpenAI4S-9.9.9-linux-x86_64.tar.gz"
    bundle_dir = _write_fake_linux_payload(tarball, "9.9.9", "x86_64")
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()

    first = _run_windows_bootstrap_install(tmp_path, tarball, digest, bundle_dir)
    assert first.returncode == 0, first.stderr

    pip_conf = tmp_path / "data" / "app" / "current" / "runtime" / "pip.conf"
    claimed = pip_conf.read_text("utf-8")
    assert "managed-by-openai4s-windows-launcher" in claimed
    assert "index-url" not in claimed
    assert "user = true" in claimed

    mirror = "https://mirror.example.invalid/simple"
    later = _run_windows_bootstrap_install(
        tmp_path, tarball, digest, bundle_dir, OPENAI4S_PYPI_INDEX_URL=mirror
    )
    assert later.returncode == 0, later.stderr
    assert "is user-managed" not in later.stderr
    assert f"index-url = {mirror}" in pip_conf.read_text("utf-8")


def test_windows_launcher_never_rewrites_user_owned_network_files(tmp_path):
    tarball = tmp_path / "OpenAI4S-9.9.9-linux-x86_64.tar.gz"
    bundle_dir = _write_fake_linux_payload(tarball, "9.9.9", "x86_64")
    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    initial = _run_windows_bootstrap_install(
        tmp_path,
        tarball,
        digest,
        bundle_dir,
        OPENAI4S_PYPI_INDEX_URL="https://first.example.invalid/simple",
        OPENAI4S_CONDA_MIRROR="https://first.example.invalid/anaconda",
    )
    assert initial.returncode == 0, initial.stderr

    data_dir = tmp_path / "data"
    pip_conf = data_dir / "app" / "current" / "runtime" / "pip.conf"
    condarc = data_dir / "network" / "condarc"
    user_pip = b"[global]\ntimeout = 19\n"
    user_conda = b"channels:\n  - private\n"
    pip_conf.write_bytes(user_pip)
    condarc.write_bytes(user_conda)

    for overrides in (
        {
            "OPENAI4S_PYPI_INDEX_URL": "off",
            "OPENAI4S_CONDA_MIRROR": "off",
        },
        {
            "OPENAI4S_PYPI_INDEX_URL": "https://second.example.invalid/simple",
            "OPENAI4S_CONDA_MIRROR": "https://second.example.invalid/anaconda",
        },
    ):
        result = _run_windows_bootstrap_install(
            tmp_path, tarball, digest, bundle_dir, **overrides
        )
        assert result.returncode == 0, result.stderr
        assert pip_conf.read_bytes() == user_pip
        assert condarc.read_bytes() == user_conda


def test_windows_bootstrap_fake_ip_dns_auto_detection_is_narrow(tmp_path):
    shell = shutil.which("sh")
    if shell is None:
        pytest.skip("the Windows bootstrap integration contract needs a POSIX sh")

    data_dir = tmp_path / "data"
    bundle_dir = "OpenAI4S-test-linux-x86_64"
    executable = data_dir / "app" / bundle_dir / "bin" / "openai4s"
    executable.parent.mkdir(parents=True)
    executable.write_text(
        "#!/bin/sh\nprintf 'fake-ip=%s\\n' \"${OPENAI4S_ALLOW_FAKE_IP_DNS:-missing}\"\n",
        encoding="ascii",
    )
    executable.chmod(0o755)

    resolv_conf = tmp_path / "resolv.conf"
    resolv_conf.write_text("nameserver 198.18.0.2\n", encoding="ascii")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    getent = fake_bin / "getent"

    def run(mode: str, answer: str) -> subprocess.CompletedProcess[str]:
        getent.write_text(
            f"#!/bin/sh\nprintf '%s\\n' '{answer} STREAM api.openalex.org'\n",
            encoding="ascii",
        )
        getent.chmod(0o755)
        env = os.environ.copy()
        env.update(
            {
                "OPENAI4S_DATA_DIR": str(data_dir),
                "OPENAI4S_FAKE_IP_DNS_MODE": mode,
                "OPENAI4S_WSL_RESOLV_CONF": str(resolv_conf),
                "PATH": str(fake_bin) + os.pathsep + env.get("PATH", ""),
            }
        )
        return subprocess.run(
            [
                shell,
                str(ROOT / "scripts" / "windows" / "bootstrap.sh"),
                "cli",
                bundle_dir,
                "print-env",
            ],
            check=False,
            capture_output=True,
            text=True,
            env=env,
        )

    detected = run("auto", "198.18.0.112")
    assert detected.returncode == 0, detected.stderr
    assert detected.stdout.strip() == "fake-ip=1"
    assert "restricted public-domain compatibility" in detected.stderr

    ordinary_dns = run("auto", "93.184.216.34")
    assert ordinary_dns.returncode == 0, ordinary_dns.stderr
    assert ordinary_dns.stdout.strip() == "fake-ip=0"

    disabled = run("off", "198.18.0.112")
    assert disabled.returncode == 0, disabled.stderr
    assert disabled.stdout.strip() == "fake-ip=0"


def _stage_windows_package(root: Path, version: str = "9.9.9") -> Path:
    """Stage a package from the real launcher sources.

    Using the committed launcher rather than a stub is the point: this doubles
    as proof that what we ship still satisfies what we check.
    """
    package = root / f"OpenAI4S-{version}-windows-x86_64"
    (package / "wsl").mkdir(parents=True)
    (package / "payload").mkdir()

    def crlf(text: str) -> bytes:
        return "\r\n".join(text.splitlines()).encode("utf-8") + b"\r\n"

    sources = ROOT / "scripts" / "windows"
    for name in ("OpenAI4S.cmd", "openai4s.ps1"):
        (package / name).write_bytes(crlf((sources / name).read_text("utf-8")))
    (package / "wsl" / "bootstrap.sh").write_bytes(
        (sources / "bootstrap.sh").read_text("utf-8").encode("utf-8")
    )
    (package / "VERSION").write_bytes(crlf(version))
    (package / "LICENSE").write_text("MIT\n", encoding="utf-8")
    (package / "READ ME FIRST.txt").write_bytes(crlf("Double-click OpenAI4S.cmd."))

    tarball = package / "payload" / f"OpenAI4S-{version}-linux-x86_64.tar.gz"
    _write_fake_linux_payload(tarball, version, "x86_64")
    import hashlib

    digest = hashlib.sha256(tarball.read_bytes()).hexdigest()
    (package / "payload" / f"{tarball.name}.sha256").write_text(
        f"{digest}  {tarball.name}\n", encoding="utf-8"
    )
    return package


def test_the_windows_verifier_accepts_a_correctly_staged_package(tmp_path):
    verifier = _load_script("verify_windows_zip")
    verifier.verify(_stage_windows_package(tmp_path))


def test_the_windows_verifier_refuses_a_bare_unauthenticated_browser_url(tmp_path):
    verifier = _load_script("verify_windows_zip")
    package = _stage_windows_package(tmp_path)
    launcher = package / "openai4s.ps1"
    body = launcher.read_bytes()
    assert b"Start-Process $appUrl" in body
    launcher.write_bytes(body.replace(b"Start-Process $appUrl", b"Start-Process $Url"))

    with pytest.raises(verifier.BundleCheckError, match="unauthenticated bare URL"):
        verifier.verify(package)


def test_the_windows_verifier_refuses_a_weakened_bubblewrap_baseline(tmp_path):
    verifier = _load_script("verify_windows_zip")
    package = _stage_windows_package(tmp_path)
    bootstrap = package / "wsl" / "bootstrap.sh"
    body = bootstrap.read_bytes()
    assert b'MIN_BWRAP_VERSION="0.8.0"' in body
    bootstrap.write_bytes(
        body.replace(b'MIN_BWRAP_VERSION="0.8.0"', b'MIN_BWRAP_VERSION="0.7.0"')
    )

    with pytest.raises(verifier.BundleCheckError, match="sandbox contract"):
        verifier.verify(package)


def test_the_windows_verifier_refuses_preflight_only_namespace_flags(tmp_path):
    verifier = _load_script("verify_windows_zip")
    package = _stage_windows_package(tmp_path)
    bootstrap = package / "wsl" / "bootstrap.sh"
    body = bootstrap.read_bytes()
    marker = b"--unshare-ipc --unshare-uts --unshare-net"
    assert marker in body
    bootstrap.write_bytes(body.replace(marker, b"--unshare-user " + marker))

    with pytest.raises(verifier.BundleCheckError, match="absent from the runtime"):
        verifier.verify(package)


def test_the_windows_verifier_refuses_a_crlf_wsl_bootstrap(tmp_path):
    verifier = _load_script("verify_windows_zip")
    package = _stage_windows_package(tmp_path)
    bootstrap = package / "wsl" / "bootstrap.sh"
    bootstrap.write_bytes(bootstrap.read_bytes().replace(b"\n", b"\r\n"))

    with pytest.raises(verifier.BundleCheckError, match="carriage return"):
        verifier.verify(package)


def test_the_windows_verifier_refuses_a_payload_its_sidecar_does_not_match(tmp_path):
    verifier = _load_script("verify_windows_zip")
    package = _stage_windows_package(tmp_path)
    sidecar = next((package / "payload").glob("*.sha256"))
    sidecar.write_text("0" * 64 + "  payload.tar.gz\n", encoding="utf-8")

    with pytest.raises(verifier.BundleCheckError, match="checksum sidecar"):
        verifier.verify(package)


def test_the_windows_verifier_refuses_a_shipped_windows_binary(tmp_path):
    """The package has no supported way to run one, so its presence means the
    launcher grew a second, native start that platform_support.py refuses."""
    verifier = _load_script("verify_windows_zip")
    package = _stage_windows_package(tmp_path)
    (package / "python.exe").write_bytes(b"MZ")

    with pytest.raises(verifier.BundleCheckError, match="native Windows binaries"):
        verifier.verify(package)


def test_the_linux_verifier_refuses_a_launcher_that_lost_its_executable_bit(tmp_path):
    """An archive can carry every file and still unpack into a bundle nobody
    can start, which no content check would notice."""
    verifier = _load_script("verify_linux_bundle")
    tarball = tmp_path / "bundle.tar.gz"
    top = _write_fake_linux_payload(tarball, "9.9.9", "x86_64")
    with tarfile.open(tarball) as archive:
        members = {member.name: member for member in archive.getmembers()}

    assert verifier.check_tar_members(dict(members)) == top

    members[f"{top}/OpenAI4S"].mode = 0o644
    with pytest.raises(verifier.BundleCheckError, match="not executable"):
        verifier.check_tar_members(members)


def test_the_desktop_packages_are_built_and_verified_before_anything_publishes():
    import re

    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")

    linux = workflow[
        workflow.index("  linux-app:") : workflow.index("  windows-package:")
    ]
    assert "scripts/build_linux_bundle.sh" in linux
    assert "verify_linux_bundle.py" in linux
    assert "runs-on: ubuntu-latest" in linux, (
        "only a Linux runner can execute the bundle, and the import probe is "
        "the check that proves the science stack imports rather than merely "
        "being present on disk"
    )

    windows = workflow[
        workflow.index("  windows-package:") : workflow.index("  windows-launcher:")
    ]
    assert "scripts/build_windows_zip.sh" in windows
    assert "verify_windows_zip.py" in windows
    assert "name: linux-app-bundle" in windows
    assert "build_linux_bundle.sh" not in windows, (
        "the Windows package must wrap the artifact this release publishes, "
        "not a second build that merely ought to match it"
    )

    launcher = workflow[
        workflow.index("  windows-launcher:") : workflow.index("  attach:")
    ]
    assert (
        "runs-on: windows-latest" in launcher
    ), "a syntax error in the .ps1 is invisible to every other job here"
    assert "Parser]::ParseFile" in launcher

    for job, following in (("attach", "pypi"), ("pypi", "finalize")):
        section = workflow[
            workflow.index(f"  {job}:") : workflow.index(f"  {following}:")
        ]
        needs = re.search(r"^    needs: (.+)$", section, re.MULTILINE)
        assert needs, f"{job} must declare what it waits for"
        for required in (
            "linux-app",
            "linux-runtime-smoke",
            "windows-package",
            "windows-launcher",
        ):
            assert required in needs.group(1), (
                f"{job} must not run before {required!r}: a package that failed "
                "to build or failed verification would only skip its own job"
            )


def _macos_signing_fixture(tmp_path):
    app = tmp_path / "OpenAI4S.app"
    runtime = app / "Contents/Resources/runtime"
    python = runtime / "bin/python3.13"
    library = runtime / "lib/python3.13/site-packages/numpy/native.so"
    for path in (python, library):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\xcf\xfa\xed\xfe" + b"synthetic-macho")
    (python.parent / "python3").symlink_to(python.name)
    (runtime / "lib/not-code.py").write_text("print('not native code')\n")
    return app, python, library


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("identity", ["Developer ID Application: Test (TEST)", "-"])
def test_macos_signer_covers_resource_code_before_outer_seal(
    tmp_path, monkeypatch, identity
):
    """An outer --deep verification alone does not prove Resources was signed."""
    import plistlib

    signer = _load_script("sign_macos_bundle")
    app, python, library = _macos_signing_fixture(tmp_path)
    calls = []
    entitlements = {}

    def codesign(*args):
        calls.append(args)
        if "--entitlements" in args:
            entitlements[args[-1]] = plistlib.loads(
                Path(args[args.index("--entitlements") + 1]).read_bytes()
            )
        return SimpleNamespace(
            stderr="Authority=Developer ID Application: Test (TEST)\nTimestamp=test\n"
        )

    monkeypatch.setattr(signer, "_codesign", codesign)
    assert signer.sign(app, identity) == 2
    signing = [call for call in calls if "--sign" in call]
    assert {call[-1] for call in signing[:-1]} == {str(python), str(library)}
    assert signing[-1][-1] == str(app)
    assert all("--deep" not in call for call in signing)
    assert all("runtime" in call for call in signing)
    stamp = "--timestamp=none" if identity == "-" else "--timestamp"
    assert all(stamp in call for call in signing)
    assert set(entitlements) == {str(python)}
    assert entitlements[str(python)] == {
        "com.apple.security.cs.allow-jit": True,
        "com.apple.security.cs.allow-unsigned-executable-memory": True,
        "com.apple.security.cs.disable-library-validation": True,
    }
    assert calls[-1] == ("--verify", "--deep", "--strict", str(app))


@pytest.mark.stubbed_backend
@pytest.mark.parametrize(
    "details",
    [
        "Signature=adhoc\n",
        "Authority=Apple Development: Test\nTimestamp=test\n",
        "Authority=Developer ID Application: Test (TEST)\n",
    ],
)
def test_macos_distribution_signing_refuses_wrong_authority_or_no_timestamp(
    tmp_path, monkeypatch, details
):
    signer = _load_script("sign_macos_bundle")
    app, _, _ = _macos_signing_fixture(tmp_path)
    calls = []

    def codesign(*args):
        calls.append(args)
        return SimpleNamespace(stderr=details)

    monkeypatch.setattr(signer, "_codesign", codesign)
    with pytest.raises(ValueError, match="Developer ID or timestamp"):
        signer.sign(app, "not-necessarily-a-distribution-identity")
    assert not any(call[-1] == str(app) for call in calls)


@pytest.mark.stubbed_backend
def test_macos_signing_stops_before_sealing_when_nested_verification_fails(
    tmp_path, monkeypatch
):
    signer = _load_script("sign_macos_bundle")
    app, _, _ = _macos_signing_fixture(tmp_path)
    calls = []

    def codesign(*args):
        calls.append(args)
        if "--verify" in args:
            raise subprocess.CalledProcessError(
                1, ["codesign", *args], stderr="bad signature"
            )
        return SimpleNamespace(stderr="")

    monkeypatch.setattr(signer, "_codesign", codesign)
    with pytest.raises(subprocess.CalledProcessError):
        signer.sign(app, "-")
    assert not any(call[-1] == str(app) for call in calls)


def test_macos_signing_rejects_external_symlinks(tmp_path):
    signer = _load_script("sign_macos_bundle")
    app, _, library = _macos_signing_fixture(tmp_path)
    (library.parent / "external").symlink_to(tmp_path)
    with pytest.raises(ValueError, match="escapes the application"):
        signer.native_code(app)
