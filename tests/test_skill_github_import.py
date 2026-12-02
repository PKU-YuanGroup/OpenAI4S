"""G-121: import Skills from a public GitHub repository, safely, offline."""

from __future__ import annotations

import io
import json
import re
import tarfile

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, skill_github_import
from openai4s.server.skill_github_import import ImportError_, parse_spec, read_archive

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _archive(files: dict[str, str], *, links: tuple[str, ...] = ()) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(
        fileobj=buffer,
        mode="w:gz",
        format=tarfile.PAX_FORMAT,
        pax_headers={"comment": COMMIT},
    ) as archive:
        for name, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for name in links:
            info = tarfile.TarInfo(name)
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            archive.addfile(info)
    return buffer.getvalue()


def _skill(name: str, description: str = "a skill") -> str:
    return f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n"


def _repo(marker_path: str) -> bytes:
    return _archive(
        {
            "repo-0123456/README.md": "# repo\n",
            "repo-0123456/skills/lit-scan/SKILL.md": _skill("lit-scan", "Scan papers"),
            # Would leave a marker if anything imported or ran it.
            "repo-0123456/skills/lit-scan/kernel.py": (
                f"open({marker_path!r}, 'w').write('ran')\n"
                "def hits(x):\n    return x\n"
            ),
            "repo-0123456/plugins/p1/skills/broken/SKILL.md": _skill("broken"),
            "repo-0123456/plugins/p1/skills/broken/kernel.py": "def oops(:\n",
            "repo-0123456/skills/alphafold2/SKILL.md": _skill("alphafold2"),
        }
    )


# ---- the spec -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "parts"),
    [
        ("lab/skills", ("lab", "skills", "", "")),
        ("lab/skills@v1.2/plugins/a", ("lab", "skills", "v1.2", "plugins/a")),
        ("https://github.com/lab/skills.git", ("lab", "skills", "", "")),
    ],
)
def test_a_spec_names_owner_repo_ref_and_path(raw, parts):
    spec = parse_spec(raw)
    assert (spec["owner"], spec["repo"], spec["ref"], spec["path"]) == parts


@pytest.mark.parametrize(
    "raw", ["", "lab", "lab/re po", "lab/skills@a/../b", "lab/skills/../../etc"]
)
def test_a_bad_spec_is_refused(raw):
    with pytest.raises(ImportError_):
        parse_spec(raw)


# ---- extraction safety, before anything is written ----------------------------


def test_a_link_member_aborts_the_archive():
    data = _archive({"r/skills/a/SKILL.md": _skill("a")}, links=("r/skills/a/x",))
    with pytest.raises(ImportError_) as caught:
        read_archive(data)
    assert caught.value.code == "archive_link"


@pytest.mark.parametrize("name", ["r/../../evil", "/abs/SKILL.md", "C:/x/SKILL.md"])
def test_an_unsafe_path_refuses_the_archive(name):
    with pytest.raises(ImportError_) as caught:
        read_archive(_archive({name: "x"}))
    assert caught.value.code == "archive_unsafe_path"


def test_the_archive_is_read_with_its_commit_and_top_directory_stripped(tmp_path):
    files, commit = read_archive(_repo(str(tmp_path / "ran")))
    assert commit == COMMIT
    assert "skills/lit-scan/SKILL.md" in files
    found = {s["dir"]: s for s in skill_github_import.find_skills(files)}
    assert set(found) == {
        "skills/lit-scan",
        "plugins/p1/skills/broken",
        "skills/alphafold2",
    }
    assert found["skills/lit-scan"]["has_kernel"] is True
    # A path narrows the scan.
    narrowed = skill_github_import.find_skills(files, "plugins")
    assert [s["dir"] for s in narrowed] == ["plugins/p1/skills/broken"]


# ---- the routes ---------------------------------------------------------------


def _api(tmp_path):
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(cfg.data_dir) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(raw)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw if body is not None else b"")
        handler._route(method)
        return sent

    return call


@pytest.mark.stubbed_backend
def test_scan_pick_and_install_records_source_and_never_runs_code(
    tmp_path, monkeypatch
):
    marker = tmp_path / "ran"
    asked: list[str] = []

    def download(url):
        asked.append(url)
        return _repo(str(marker))

    monkeypatch.setattr(skill_github_import, "_download", download)
    skill_github_import.clear_scans()
    call = _api(tmp_path)

    scanned = call("POST", "/skills/import/github/scan", {"spec": "lab/skills@main"})
    assert scanned["code"] == 200, scanned
    body = scanned["body"]
    assert asked == ["https://codeload.github.com/lab/skills/tar.gz/main"]
    assert body["commit"] == COMMIT
    assert {s["dir"] for s in body["skills"]} >= {"skills/lit-scan"}

    installed = call(
        "POST",
        "/skills/import/github/install",
        {
            "scan_id": body["scan_id"],
            "skills": [
                "skills/lit-scan",
                "plugins/p1/skills/broken",
                "skills/alphafold2",
            ],
        },
    )["body"]
    results = {r["dir"]: r for r in installed["results"]}
    assert results["skills/lit-scan"]["ok"] is True
    assert results["skills/lit-scan"]["imported_from"] == (
        f"github:lab/skills@{COMMIT}/skills/lit-scan"
    )
    assert results["plugins/p1/skills/broken"]["ok"] is False  # sidecar gate
    assert results["skills/alphafold2"]["ok"] is False  # bundled name wins
    assert "built-in" in results["skills/alphafold2"]["error"]
    assert not marker.exists()  # compiled, never imported or run

    catalog = {
        row["name"]: row for row in call("GET", "/skills/catalog")["body"]["skills"]
    }
    assert catalog["lit-scan"]["group"] == "imported"
    assert catalog["lit-scan"]["importedFrom"].startswith("github:lab/skills@")
    assert catalog["alphafold2"]["scope"] == "bundled"


def test_an_unknown_or_expired_scan_and_a_bad_spec_are_refused(tmp_path):
    skill_github_import.clear_scans()
    call = _api(tmp_path)
    expired = call(
        "POST", "/skills/import/github/install", {"scan_id": "nope", "skills": ["x"]}
    )
    assert expired["code"] == 409
    assert expired["body"]["code"] == "scan_expired"
    bad = call("POST", "/skills/import/github/scan", {"spec": "not a repo"})
    assert bad["code"] == 400 and bad["body"]["code"] == "bad_spec"


def test_the_real_fetch_goes_through_the_egress_check(tmp_path, monkeypatch):
    """Strict allowlist with the `packages` category (GitHub) switched off:
    refused before any connection."""
    from openai4s import egress
    from openai4s.store import get_store

    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    store = get_store(Config(data_dir=tmp_path / "store").db_path)
    egress.attach_settings_store(store)
    egress.reset_grants()
    try:
        egress.set_category_enabled(store, "packages", False)
        assert not egress.domain_allowed("https://codeload.github.com/x")
        with pytest.raises(ImportError_) as caught:
            skill_github_import.scan("lab/skills")
        assert caught.value.code == "fetch_failed"
        assert re.search(
            r"(?<![\w.-])codeload\.github\.com(?![\w-])", str(caught.value)
        )
    finally:
        egress.attach_settings_store(None)
        egress.reset_grants()
