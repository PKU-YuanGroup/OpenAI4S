"""Release documentation must describe the release machinery that exists.

The docs a maintainer follows when cutting a release, and the docs a user
follows when installing one, are prose. Prose is the one thing no workflow
executes, so it drifted from `.github/workflows/release.yml` without any gate
noticing:

* `docs/release-validation.md` told maintainers to "publish the GitHub Release"
  for the tag. `release.yml` is dispatch-only and draft-first. A maintainer who
  did what the doc said made the release public before the pipeline ran, so the
  guard refused to stage onto it. The only mode left was `pypi_only`, which
  attaches nothing, and that is how v0.2.0's GitHub Release ended up with no
  wheel, sdist, SBOM, provenance or evidence bundle.

Every check here reads a fact from the machinery (the workflow file, the
version declaration) and a claim from the docs, and fails when they disagree.
The phrases are matched after whitespace normalisation, so rewrapping a
paragraph cannot hide one.
"""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RELEASE_VALIDATION = ROOT / "docs" / "release-validation.md"
CONTRIBUTING = ROOT / ".github" / "CONTRIBUTING.md"


def _normalised(path: Path) -> str:
    return " ".join(path.read_text(encoding="utf-8").split())


def _section(path: Path, heading: str) -> str:
    """The body of one `## ` section, up to the next `## ` heading."""
    text = path.read_text(encoding="utf-8")
    start = text.index(f"\n{heading}\n")
    end = text.find("\n## ", start + len(heading) + 2)
    return text[start : end if end != -1 else len(text)]


def _project_version() -> str:
    # Not tomllib: written while the suite also ran on Python 3.10.
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version = "([^"]+)"$', pyproject, re.MULTILINE)
    assert match, "pyproject.toml no longer declares a project version"
    return match.group(1)


# -- trusted publication is draft-first --------------------------------------


def test_the_release_docs_never_tell_a_maintainer_to_publish_the_release_by_hand():
    """Each phrase is an instruction that makes the release public before the
    workflow runs, which `release.yml`'s guard then refuses to stage onto."""
    forbidden = (
        "publish the GitHub Release for that tag",
        "from a non-prerelease GitHub Release.",
        "GitHub Release whose tag starts with `v` builds",
        "Publication needs an approved GitHub Release",
    )
    for path in (RELEASE_VALIDATION, CONTRIBUTING):
        text = _normalised(path)
        present = [phrase for phrase in forbidden if phrase in text]
        assert not present, f"{path.relative_to(ROOT)} still says {present}"


def test_trusted_publication_spells_out_the_draft_first_dispatch():
    """The section a maintainer reads must name the commands the workflow
    actually needs: an annotated tag, a draft that is verified against that
    tag, and a `publish=true` dispatch against the tag ref."""
    section = " ".join(_section(RELEASE_VALIDATION, "## Trusted publication").split())
    for needed in (
        "git tag -a vX.Y.Z",
        "gh release create vX.Y.Z --draft --verify-tag",
        "gh workflow run release.yml --ref main -f tag=vX.Y.Z -f publish=true",
        "Never publish the GitHub Release by hand.",
        "`pypi_only` exists only to recover",
    ):
        assert needed in section, f"Trusted publication no longer says {needed!r}"


def test_the_workflow_really_is_dispatch_only_and_draft_first():
    """The two facts the doc tests above rely on. If the workflow changes,
    these fail first, and the doc has to be rewritten to match."""
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    trigger = workflow.split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert re.search(r"^  workflow_dispatch:$", trigger, re.MULTILINE)
    assert not re.search(
        r"^  (release|push):", trigger, re.MULTILINE
    ), "release.yml is triggered by an event again, not only by a dispatch"
    assert "is already public; staging assets onto it" in workflow


def test_concrete_version_examples_match_the_tree_or_are_placeholders():
    """`verify_release_tag.py v0.1.0` exits 1 against any later tree, so a
    stale example is a command that fails when copied. An example either names
    the version this tree declares or uses the `X.Y.Z` placeholder."""
    text = RELEASE_VALIDATION.read_text(encoding="utf-8")
    version = _project_version()
    patterns = (
        r"verify_release_tag\.py v(\d+\.\d+\.\d+)",
        r"release_pipeline\.py --version (\d+\.\d+\.\d+)",
        r"openai4s-(\d+\.\d+\.\d+)-evidence\.zip",
        r"OpenAI4S-(\d+\.\d+\.\d+)-windows-",
    )
    stale = [
        match.group(0)
        for pattern in patterns
        for match in re.finditer(pattern, text)
        if match.group(1) != version
    ]
    assert not stale, (
        f"docs/release-validation.md has version examples that are not "
        f"{version} and not a placeholder: {stale}"
    )


# -- the upgrade check: a fixed baseline is not the adjacent release -----------

UPGRADE_PATHS = "### Upgrade paths: fixed baseline and adjacent release"


def test_the_upgrade_docs_name_the_baseline_the_release_workflow_pins():
    """The upgrade check opens data written by the bundle `release.yml` pins.

    1.0.3 and 1.0.4 came out after that bundle while these pages still called
    it "the previous stable release". Moving the pin without the pages would
    make them wrong again, so they are held to the pin itself."""
    from scripts.release_receipts import pinned_upgrade_baseline

    pin = pinned_upgrade_baseline()
    linux = _section(RELEASE_VALIDATION, "## Linux app bundle")
    assert UPGRADE_PATHS in linux, "the two upgrade paths are no longer told apart"
    paths = linux.split(UPGRADE_PATHS, 1)[1]
    assert f"| Version | {pin['version']} |" in paths
    assert f"| Linux x86_64 bundle | `{pin['name']}` |" in paths
    pages = {
        "english": (
            _section(UPGRADING, "## How a release tests the upgrade"),
            f"| Fixed baseline | {pin['version']}, schema ",
            f"The baseline is {pin['version']} (schema ",
            "previous stable release",
        ),
        "chinese": (
            _section(UPGRADING_ZH, "## 发版前如何实测升级"),
            f"| 固定基线 | {pin['version']}，schema ",
            f"基线目前是 {pin['version']}（schema ",
            "上一个稳定版",
        ),
    }
    for language, (section, row, sentence, claim) in pages.items():
        section = " ".join(section.split())
        assert row in section, f"{language}: the table does not name the pin"
        assert sentence in section, f"{language}: the text does not name the pin"
        assert claim not in section, f"{language}: the baseline is called {claim!r}"


# -- the pre-approval Windows host acceptance (P1-4) ---------------------------

WINDOWS_ACCEPTANCE = "### Windows host acceptance before approval"


def _windows_acceptance() -> str:
    section = _section(RELEASE_VALIDATION, "## Trusted publication")
    assert (
        WINDOWS_ACCEPTANCE in section
    ), "the Windows host acceptance left Trusted publication"
    return section.split(WINDOWS_ACCEPTANCE, 1)[1]


def test_the_windows_host_acceptance_is_part_of_trusted_publication():
    """The checklist a maintainer follows during the `pypi` approval wait must
    name what binds the ZIP to the run, the launcher's isolation settings and
    every step the record verifier requires, and the publish step must send
    the maintainer there before approving."""
    import inspect

    from scripts import release_pipeline, release_receipts

    publication = " ".join(
        _section(RELEASE_VALIDATION, "## Trusted publication").split()
    )
    assert (
        "first run the [Windows host acceptance](#windows-host-acceptance-before-approval)"
        in publication
    )
    text = " ".join(_windows_acceptance().split())
    for needed in (
        "same run",
        "frozen source SHA",
        "workflow run id",
        "SHA-256",
        "Windows build receipt",
        "**Binding** row says **Yes** only on a publish run",
        "**Binding** row says **No**",
        "OpenAI4S.cmd",
        "OPENAI4S_WSL_DISTRO",
        "OPENAI4S_WSL_DATA_DIR",
        "OPENAI4S_PORT",
        "throwaway",
        "R is not bundled",
        "`pypi_only`",
        "tagless rehearsal",
        "review comment",
        "OpenAI4S-X.Y.Z-windows-x86_64-validation.json",
        "Never attach it to the draft before `finalize`",
        # Every later command runs from the extracted folder: the payload path
        # and `.\OpenAI4S.cmd` are relative to it.
        "Set-Location .\\OpenAI4S-X.Y.Z-windows-x86_64",
        '"$PWD\\payload\\OpenAI4S-X.Y.Z-linux-x86_64.tar.gz"',
        "Run `.\\OpenAI4S.cmd`.",
    ):
        assert needed in text, f"the Windows host acceptance no longer says {needed!r}"
    # Every step the verifier requires is a checklist item, by its record name.
    for step in release_receipts.WINDOWS_HOST_STEPS:
        assert f"(`{step}`)" in text, f"the checklist has no item for {step}"
    # What it tells the maintainer to run exists: the flag the staging job
    # passes, and the verifier command.
    workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text("utf-8")
    assert '--step-summary "$GITHUB_STEP_SUMMARY"' in text
    assert '--step-summary "$GITHUB_STEP_SUMMARY"' in workflow
    assert '"--step-summary"' in inspect.getsource(release_pipeline.main)
    assert "python scripts/release_receipts.py verify-windows-host record.json" in text
    assert '"verify-windows-host"' in inspect.getsource(release_receipts.main)


def test_the_documented_host_record_is_one_the_verifier_accepts():
    """The record shape is documented once, as an example. With the summary's
    candidate block put in, that example must verify: a doc whose example the
    verifier refuses teaches a maintainer to write records nothing accepts."""
    import json

    from scripts import release_receipts

    body = _windows_acceptance().split("**The host record.**", 1)[1]
    example = json.loads(body.split("```json\n", 1)[1].split("\n```", 1)[0])
    assert set(example["steps"]) == set(release_receipts.WINDOWS_HOST_STEPS)
    candidate = release_receipts.windows_candidate_document(
        version="1.2.3",
        source_sha="a" * 40,
        workflow_run_id="7100",
        zip_name="OpenAI4S-1.2.3-windows-x86_64.zip",
        zip_sha256="b" * 64,
        staged_on_draft=True,
    )
    example["candidate"] = candidate
    verified = release_receipts.verify_windows_host_record(example, candidate=candidate)
    assert verified["r_channel"] == "not_exercised"


def _checklist_item(number: int) -> str:
    """One numbered item of the checklist, up to the next one."""
    text = _windows_acceptance()
    start = text.index(f"\n{number}. **")
    end = text.find(f"\n{number + 1}. **", start)
    return text[start : end if end != -1 else len(text)]


def _powershell_single_quoted(text: str) -> tuple[str, str]:
    """The value of the single-quoted PowerShell string `text` opens with, and
    what follows it. Inside one, `''` is a quote and nothing else is special."""
    assert text.startswith("'"), text
    value, start = "", 1
    while True:
        end = text.index("'", start)
        value += text[start:end]
        if text[end + 1 : end + 2] != "'":
            return value, text[end + 1 :]
        value += "'"
        start = end + 2


def _legacy_native_argument(value: str) -> str:
    """One native-command argument as Windows PowerShell 5.1 (and 7.0-7.2,
    Legacy passing) writes it: whitespace outside a pair of double quotes
    wraps the value in quotes, and the quotes inside are not escaped."""
    quotes, wrap, after_backslash = 0, False, False
    for char in value:
        if char == '"' and not after_backslash:
            quotes += 1
        elif char.isspace() and quotes % 2 == 0:
            wrap = True
        after_backslash = char == "\\"
    return f'"{value}"' if wrap else value


def _standard_native_argument(value: str) -> str:
    """The same argument as PowerShell 7.3+ writes it (Standard and Windows
    passing): the C runtime's rules, so a quote is escaped as \\"."""
    if value and not re.search(r'[\s"]', value):
        return value
    escaped = re.sub(r'(\\*)"', lambda m: m.group(1) * 2 + '\\"', value)
    return '"' + re.sub(r"(\\+)$", lambda m: m.group(1) * 2, escaped) + '"'


@pytest.mark.skipif(shutil.which("bash") is None, reason="parses the line with bash")
@pytest.mark.parametrize(
    "passing",
    [_legacy_native_argument, _standard_native_argument],
    ids=["powershell-5.1", "powershell-7.3"],
)
def test_the_wsl_conf_line_writes_the_default_user_in_every_powershell(
    tmp_path, passing
):
    """Step 2 writes `/etc/wsl.conf` through `wsl ... -- bash -lc '<script>'`,
    and `wsl --` hands the rest of its command line to the distribution's
    shell as it is. So what that shell parses is what PowerShell built from the
    single-quoted script, and the two PowerShells build it differently. With a
    double-quoted `printf` format, Windows PowerShell 5.1's line wrote
    `[user]ndefault=oan`: the default user stayed root, which the bootstrap
    refuses in step 3. This builds both lines from the documented one and runs
    each through a real shell, with the installs stubbed and the file written
    beside the test instead."""
    lines = [line.strip() for line in _checklist_item(2).splitlines()]
    [line] = [line for line in lines if line.endswith("/etc/wsl.conf'")]
    options, dashdash, rest = line.partition(" -- ")
    assert options == "wsl -d openai4s-release-check -u root" and dashdash, line
    assert rest.startswith("bash -lc '"), rest
    script, after = _powershell_single_quoted(rest[len("bash -lc ") :])
    assert after == "", f"the script string ends before the line does: {after!r}"
    assert script.count(" > /etc/wsl.conf") == 1, script
    script = script.replace(" > /etc/wsl.conf", " > wsl.conf")

    # What the distribution's shell is handed after `--`. `bash` stands for the
    # inner shell and runs the script it is given; nothing else on PATH.
    stubs = 'apt-get() { :; }; useradd() { :; }; bash() { shift; eval "$1"; }; '
    done = subprocess.run(
        [shutil.which("bash"), "-c", stubs + "bash -lc " + passing(script)],
        cwd=tmp_path,
        env={"PATH": str(tmp_path / "no-programs")},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    written = (tmp_path / "wsl.conf").read_bytes()
    assert written == b"[user]\ndefault=oa\n", f"/etc/wsl.conf would be {written!r}"


def test_the_isolation_step_checks_the_default_user_it_wrote():
    """The 1.0.2 hosted run checked the default user after the restart; a
    checklist without that check finds a root default only in step 3, where
    the launcher's refusal points at bubblewrap instead."""
    item = _checklist_item(2)
    lines = [line.strip() for line in item.splitlines()]
    terminate = lines.index("wsl --terminate openai4s-release-check")
    check = [
        i
        for i, line in enumerate(lines)
        if line.startswith("wsl -d openai4s-release-check -- id -un")
    ]
    assert check and check[0] > terminate, "no `id -un` check after the restart"
    assert "`id -un` must print `oa`" in " ".join(item.split())


def test_the_payload_path_is_decoded_as_utf8_like_the_launchers():
    """`wslpath` answers in UTF-8, and PowerShell 5.1 and 7 both decode a
    native command's output with `[Console]::OutputEncoding`, the console's
    code page unless the system UTF-8 option is on. A folder name outside
    ASCII came back garbled -- `张三` decoded as cp936 is `寮犱笁` -- and the
    smoke could not find the payload. The launcher switches the decoder around
    this very capture; the checklist's command has to as well."""
    lines = [line.strip() for line in _checklist_item(6).splitlines()]
    [capture] = [i for i, line in enumerate(lines) if "--exec wslpath -a" in line]
    assert lines[capture].startswith("$payload = (wsl "), lines[capture]
    switched = [
        i
        for i, line in enumerate(lines[:capture])
        if re.match(
            r"\[Console\]::OutputEncoding = \[Text\.UTF8Encoding\]::new\(", line
        )
    ]
    assert switched, "the wslpath answer is decoded with the console's code page"

    # The fact the checklist mirrors: the launcher's own wslpath capture runs
    # under the same UTF-8 decoder.
    launcher = (ROOT / "scripts" / "windows" / "openai4s.ps1").read_text("utf-8")

    def function(name: str) -> str:
        return launcher.split(f"function {name}", 1)[1].split("\nfunction ", 1)[0]

    assert "'wslpath'" in function("ConvertTo-WslPath")
    assert "Invoke-WslCaptureNative" in function("ConvertTo-WslPath")
    assert "Enter-Utf8NativeOutput" in function("Invoke-WslCaptureNative")
    assert "UTF8Encoding($false)" in function("Enter-Utf8NativeOutput")


def test_the_record_writers_the_checklist_names_are_ones_the_verifier_reads(
    tmp_path, capsys
):
    """The checklist said the files may be written "as PowerShell writes them".
    Windows PowerShell 5.1's `Set-Content` writes the ANSI code page, and the
    verifier reads UTF-8 or BOM-marked UTF-16 only, so a record holding a
    localized host fact was refused as unreadable with nothing in the doc to
    say why. The doc names the writers that work and says ANSI is refused;
    this feeds the real verifier what each of them writes."""
    import codecs
    import json

    from scripts import release_receipts

    text = " ".join(_windows_acceptance().split())
    assert "as PowerShell writes them" not in text
    for writer in ("`Set-Content -Encoding utf8`", "`Out-File`"):
        assert writer in text, f"the checklist does not name {writer}"
    assert "ANSI code page is refused as unreadable" in text

    body = _windows_acceptance().split("**The host record.**", 1)[1]
    record = json.loads(body.split("```json\n", 1)[1].split("\n```", 1)[0])
    candidate = release_receipts.windows_candidate_document(
        version="1.2.3",
        source_sha="a" * 40,
        workflow_run_id="7100",
        zip_name="OpenAI4S-1.2.3-windows-x86_64.zip",
        zip_sha256="b" * 64,
        staged_on_draft=True,
    )
    record["candidate"] = candidate
    record["host"]["windows"] = "Windows 11 专业版 24H2"  # as a Chinese Windows says
    block, path = tmp_path / "candidate.json", tmp_path / "record.json"
    block.write_text(json.dumps(candidate), encoding="utf-8")
    argv = ["verify-windows-host", str(path), "--candidate", str(block)]
    document = json.dumps(record, ensure_ascii=False, indent=2)
    written = {
        # Set-Content -Encoding utf8 in 5.1: UTF-8 with a byte-order mark.
        "Set-Content -Encoding utf8": codecs.BOM_UTF8 + document.encode("utf-8"),
        # Out-File (and `>`) in 5.1: UTF-16LE with one.
        "Out-File": codecs.BOM_UTF16_LE + document.encode("utf-16-le"),
        # PowerShell 7's Set-Content and Out-File: UTF-8 without one.
        "PowerShell 7": document.encode("utf-8"),
    }
    for writer, data in written.items():
        path.write_bytes(data)
        code = release_receipts.main(argv)
        captured = capsys.readouterr()
        assert code == 0, f"{writer}: {captured.err}"
    # Set-Content or Add-Content in 5.1 with no -Encoding, on a Chinese Windows.
    path.write_bytes(document.encode("cp936"))
    code = release_receipts.main(argv)
    assert code == 2 and "cannot read the record" in capsys.readouterr().err


def test_the_windows_guide_points_at_the_pre_approval_run_in_both_halves():
    """`docs/windows-wsl.md` keeps its 1.0.2 facts and says what later releases
    do, in both languages, linking the procedure rather than restating it."""
    text = (ROOT / "docs" / "windows-wsl.md").read_text(encoding="utf-8")
    chinese, english = text.split("\n## English\n", 1)
    for half in (chinese, english):
        assert "release-validation.md#windows-host-acceptance-before-approval" in half
        assert "OpenAI4S-X.Y.Z-windows-x86_64-validation.json" in half
    assert "1.0.2 之后的版本" in chinese and "For releases after 1.0.2" in english


# -- upgrading from 0.2.x ------------------------------------------------------

UPGRADING = ROOT / "docs" / "upgrading.md"
UPGRADING_ZH = ROOT / "docs" / "upgrading_zh.md"
#: The 0.2.x guide is now the second section. Its checks read only that
#: section, so a phrase the 0.3.1 section also uses cannot keep them green.
FROM_020_EN = "## Upgrading from 0.2.x to 0.3.0"
FROM_020_ZH = "## 从 0.2.x 升级到 0.3.0"
MIGRATIONS = ROOT / "openai4s" / "storage" / "migrations.py"

#: The schema the published 0.2.0 wheel creates. A fact about a release that
#: already exists, so it is a constant rather than something read from the tree.
V020_SCHEMA = 27


def _copies_left_by_a_successful_upgrade(*, across_scrubbing_step: bool) -> list:
    """The `.bak` files a successful `run_migrations` leaves beside a database.

    Read by running the migration on a throwaway database, not by reading its
    source, so a sentence about the copy fails here as soon as the code stops
    making it true. ``across_scrubbing_step``: the upgrade applies a step the
    Store lists as scrubbing data a copy would still hold (version 33).
    """
    import sqlite3
    import tempfile

    from openai4s.storage.migrations import run_migrations
    from openai4s.store import Store

    scrubbing = sorted(Store._SCRUBBING_MIGRATIONS)
    step = scrubbing[0] if across_scrubbing_step else 1
    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "openai4s.db"
        connection = sqlite3.connect(db)
        try:
            connection.execute("CREATE TABLE t(a TEXT)")
            connection.commit()
            run_migrations(
                connection,
                db,
                {step: ("step", lambda _connection: None)},
                target=step,
                scrubs=scrubbing,
            )
        finally:
            connection.close()
        return sorted(path.name for path in Path(directory).glob("*.bak"))


def _migration_deletes_its_backup_on_success() -> bool:
    """An upgrade from 0.3.0 or 0.2.x to this release crosses schema 33, so it
    still deletes its copy once it succeeds."""
    return _copies_left_by_a_successful_upgrade(across_scrubbing_step=True) == []


def _migration_keeps_its_backup_on_success() -> bool:
    """Any other upgrade keeps it as `openai4s.db.pre-upgrade.bak`."""
    return _copies_left_by_a_successful_upgrade(across_scrubbing_step=False) == [
        "openai4s.db.pre-upgrade.bak"
    ]


def test_the_future_schema_refusal_is_not_read_as_protecting_a_downgrade():
    """The refusal paragraph read as if a newer schema were always refused.
    0.2.0 predates the guard, opens a schema-32 database silently and writes to
    it, so the paragraph has to say which versions it covers and send a user
    who may roll back to a backup."""
    text = _normalised(RELEASE_VALIDATION)
    start = text.index("schema newer than this program supports")
    window = text[start : start + 1600]
    assert "0.2.0 and earlier do not check the schema version" in window
    assert "back up `<data_dir>/openai4s.db`" in window
    assert "upgrading.md" in window


def test_the_upgrade_guide_states_the_schema_change_the_backup_and_no_downgrade():
    """Both halves must tell a 0.2.x user the three things that cannot be
    undone by reinstalling: the schema moves, the migration's own copy is gone
    after success, and 0.2.x will not refuse the upgraded database."""
    current = int(
        re.search(r"^SCHEMA_VERSION = (\d+)$", MIGRATIONS.read_text("utf-8"), re.M)[1]
    )
    assert current >= 32, "the upgrade guide names a schema this tree does not reach"
    english = " ".join(_section(UPGRADING, FROM_020_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, FROM_020_ZH).split())
    # A container keeps the database on its volume, not under ~/.openai4s, so
    # the backup instruction has to name the directory the image really uses.
    image_data_dir = re.search(
        r"OPENAI4S_DATA_DIR=(\S+)", (ROOT / "Dockerfile").read_text("utf-8")
    )[1]
    for text in (english, chinese):
        assert f"OPENAI4S_DATA_DIR={image_data_dir}" in text
        assert "PersistentVolumeClaim" in text
        assert f"schema **{V020_SCHEMA}**" in text
        assert "schema **32**" in text
        assert f"openai4s.db.v{V020_SCHEMA}.bak" in text
        assert "cp -aH ~/.openai4s ~/.openai4s-0.2-backup" in text
        assert "OPENAI4S_REQUIRE_TOKEN=0" in text
        assert "openai4s url" in text
    assert "Going back to 0.2.x is not supported" in english
    assert "不支持退回 0.2.x" in chinese
    # The claim about the backup is read from the code, not assumed: if a
    # migration starts keeping its pre-upgrade copy, this fails until both
    # halves stop telling users it is deleted. A 0.2.x database crosses
    # schema 33 on its way to any later release, and that upgrade keeps none.
    deletes = _migration_deletes_its_backup_on_success()
    assert deletes == ("deletes it once the migration succeeds" in english)
    assert deletes == ("迁移成功后会删除它" in chinese)


def test_the_upgrade_guide_says_what_old_records_and_a_failed_upgrade_look_like():
    """UPG3-07, and the two upgrade behaviours a 0.2.x user meets first.

    Each sentence is tied to the code that makes it true, so a change there
    fails here until both halves are corrected:

    * `OPENAI4S_WEBUI=legacy` was offered as a fallback, but only the workbench
      rewrites the `/api/artifacts/<id>` links 0.2.x stored in messages; the
      frozen app.js inserts them as written and the server has no alias.
    * a failed migration is one `error:` line naming the kept copy (the CLI
      catches MigrationError, whose message names the backup);
    * 0.2.x artifacts' environment reads as Python with the package list
      unknown (the Store read relabels the `repl` rows, and never fills in a
      list).
    """
    english = " ".join(_section(UPGRADING, FROM_020_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, FROM_020_ZH).split())

    render = (ROOT / "frontend" / "src" / "features" / "md" / "render.ts").read_text(
        "utf-8"
    )
    assert "/^\\/api\\/artifacts\\/([^/?#]+)$/" in render
    assert '"/api/v1/artifacts/"' in render
    # The frozen legacy UI has no rewrite of the stored form, in either spelling.
    legacy = (ROOT / "openai4s" / "server" / "webui" / "app.js").read_text("utf-8")
    assert "/api/artifacts/" not in legacy and "\\/api\\/artifacts" not in legacy
    cli = (ROOT / "openai4s" / "cli" / "main.py").read_text("utf-8")
    assert cli.count("except MigrationError as exc:") >= 2
    assert "A pre-upgrade backup is at" in MIGRATIONS.read_text("utf-8")
    storage = (ROOT / "openai4s" / "storage" / "artifacts.py").read_text("utf-8")
    assert "the package list is unknown" in storage

    for text in (english, chinese):
        assert "`OPENAI4S_WEBUI=legacy`" in text
        assert "`/api/artifacts/<id>`" in text
        assert "`error:`" in text
        assert "`repl`" in text
    assert "open only in the default workbench" in english
    assert "只在默认工作台里能打开" in chinese
    assert "exit with status 2" in english
    assert "退出码为 2" in chinese
    assert "package list is unknown" in english
    assert "包列表未知" in chinese


# -- upgrading to 0.3.1 (schema 32 → 35) --------------------------------------

#: Written as "the next release" until v0.3.1 shipped, then renamed for it.
#: Like the 0.2.x heading, it names a release that exists, so it stays put
#: when a newer section is added above it.
TO_031_EN = "## Upgrading to 0.3.1 (schema 32 → 35)"
TO_031_ZH = "## 升级到 0.3.1（schema 32 → 35）"
#: The schema the published 0.3.1 package opens: a released fact, like
#: V020_SCHEMA. The schema this tree opens is the newest section's job.
V031_SCHEMA = 35


def test_the_031_upgrade_section_names_the_migration_the_backup_and_no_downgrade():
    """The section a 0.3.0 operator reads names the schema 0.3.1 opens, says
    the migration's own schema-32 copy is removed after success,
    says downgrade is unsupported, points single-user sign-in at
    `openai4s url`, and records that delegation children omit `result` and
    `output`. Each sentence is scoped to the new section, so a phrase that
    also lives in the 0.2.x section cannot keep this green."""
    english = " ".join(_section(UPGRADING, TO_031_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_031_ZH).split())
    for text in (english, chinese):
        assert f"schema **{V031_SCHEMA}**" in text
    # Schema 32 crosses 33 on its way to any later release.
    deletes = _migration_deletes_its_backup_on_success()
    backup_en = "A successful migration deletes `openai4s.db.v32.bak`."
    backup_zh = "迁移成功后会删除 `openai4s.db.v32.bak`。"
    assert deletes == (backup_en in english)
    assert deletes == (backup_zh in chinese)
    assert "Downgrade to the previous release is not supported." in english
    assert "不支持降级到上一版本。" in chinese
    assert "In single-user mode, `openai4s url` prints the sign-in URL." in english
    assert "单人模式下，`openai4s url` 会打印登录地址。" in chinese
    assert "The child objects omit the `result` and `output` keys." in english
    assert "子代理对象不再包含 `result` 和 `output` 这两个键。" in chinese


def _string_literals(path: Path) -> set[str]:
    # The AST folds implicit concatenation, so a sentence split over several
    # source lines is still one literal here.
    tree = ast.parse(path.read_text(encoding="utf-8"))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    }


def test_the_031_section_quotes_the_strings_the_code_returns():
    """A client matches these strings, so both halves quote them exactly as
    the code returns them: the three receipt-only `exec_interrupt` reasons,
    the Cell a disagreeing claim is recorded as, and the state-only judge
    marker. They are read from the code's own literals, so rewording one
    fails here until both halves change."""
    dispatch = _string_literals(ROOT / "openai4s" / "host_dispatch.py")
    reasons = sorted(
        text
        for text in dispatch
        if "delivery cannot be confirmed" in text or "cannot deliver the stop" in text
    )
    assert len(reasons) == 3, reasons
    assert "unattributed" in _string_literals(
        ROOT / "openai4s" / "kernel" / "manager.py"
    )
    assert "<redacted judge state>" in _string_literals(
        ROOT / "openai4s" / "storage" / "metadata.py"
    )
    english = " ".join(_section(UPGRADING, TO_031_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_031_ZH).split())
    for text in (english, chinese):
        for reason in reasons:
            assert f"`{reason}`" in text, reason
        assert "`unattributed`" in text
        assert '`[{"state": "<redacted judge state>"}]`' in text


# -- upgrading to 1.0.1 (schema 36 → 43) --------------------------------------

TO_101_EN = "## Upgrading to 1.0.1 (schema 36 → 43)"
TO_101_ZH = "## 升级到 1.0.1（schema 36 → 43）"


def test_the_newest_upgrade_section_names_the_schema_this_tree_opens():
    """An operator on the latest release reads the first section, so that is
    the one that names the schema this tree opens. A schema bump fails here
    until a newer section is written above it, instead of until a section
    about an older release is edited to mention it."""
    current = int(
        re.search(r"^SCHEMA_VERSION = (\d+)$", MIGRATIONS.read_text("utf-8"), re.M)[1]
    )
    for path in (UPGRADING, UPGRADING_ZH):
        newest = next(
            line
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.startswith("## ")
        )
        # A release that adds no migration names the schema it shares with
        # the release before it: "(schema 52, no migration)".
        assert re.search(
            rf"schema (\d+ → {current}|{current}(, no migration|，无迁移))[)）]$",
            newest,
        ), newest


def test_the_101_section_matches_the_migrations_it_describes():
    """Each claim is read from the code that makes it true: the step names in
    the table are the ones the Store registers for 37 through 43, and an older
    release refuses the upgraded database with `future_schema`. Changing one of
    them fails here until both halves are corrected. That 1.0.1's migration
    deleted its copy on success is a released fact, like `V031_SCHEMA`; what
    an upgrade does with it now is the newest section's to say."""
    from openai4s.storage.migrations import FutureSchemaError

    registered = {
        int(number): name
        for number, name in re.findall(
            r'^\s*(\d+): \(\s*"([a-z0-9_]+)"',
            (ROOT / "openai4s" / "store.py").read_text("utf-8"),
            re.M,
        )
    }
    english = " ".join(_section(UPGRADING, TO_101_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_101_ZH).split())
    for text in (english, chinese):
        for number in range(37, 44):
            assert f"| {number} | `{registered[number]}`" in text, number
        assert "`openai4s.db.v36.bak`" in text
        assert f"`{FutureSchemaError.code}`" in text
        assert 'python -m pip install "openai4s[science]==1.0.0"' in text
    assert "A successful migration deletes that copy" in english
    assert "迁移成功后会删除这份副本" in chinese
    assert "exit with status 2" in english
    assert "退出码是 2" in chinese


# -- upgrading to 1.0.2 (schema 43 → 45) --------------------------------------

#: Written as "the release after 1.0.1" until that release was numbered.
TO_102_EN = "## Upgrading to 1.0.2 (schema 43 → 45)"
TO_102_ZH = "## 升级到 1.0.2（schema 43 → 45）"


def test_the_102_section_matches_the_migrations_it_describes():
    """Each claim is read from the code that makes it true: the step names in
    the table are the ones the Store registers for 44 and 45, 1.0.1 refuses
    the upgraded database with `future_schema`, and a standing install rule is
    refused with the code the permission store raises. The install pins name
    the release the section is for and the one it rolls back to. That 1.0.2's
    migration deleted its copy on success is a released fact."""
    from openai4s.storage.migrations import FutureSchemaError
    from openai4s.storage.permissions import InstallRuleRefused

    registered = {
        int(number): name
        for number, name in re.findall(
            r'^\s*(\d+): \(\s*"([a-z0-9_]+)"',
            (ROOT / "openai4s" / "store.py").read_text("utf-8"),
            re.M,
        )
    }
    english = " ".join(_section(UPGRADING, TO_102_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_102_ZH).split())
    for text in (english, chinese):
        for number in (44, 45):
            assert f"| {number} | `{registered[number]}`" in text, number
        assert "`openai4s.db.v43.bak`" in text
        assert f"`{FutureSchemaError.code}`" in text
        assert f"`{InstallRuleRefused.code}`" in text
        assert "cp -aH ~/.openai4s ~/.openai4s-before-1.0.2" in text
        assert 'python -m pip install --upgrade "openai4s[science]==1.0.2"' in text
        assert 'python -m pip install "openai4s[science]==1.0.1"' in text
    assert "deletes that copy once it succeeds" in english
    assert "迁移成功后会删除这份副本" in chinese
    assert "Downgrade is unsupported" in english
    assert "不支持降级" in chinese


# -- upgrading to 1.0.3 (schema 45 → 52) --------------------------------------

#: Written as "the release after 1.0.2" until that release was numbered.
TO_103_EN = "## Upgrading to 1.0.3 (schema 45 → 52)"
TO_103_ZH = "## 升级到 1.0.3（schema 45 → 52）"


def test_the_103_section_matches_the_migrations_it_describes():
    """Each claim is read from the code that makes it true: the step names in
    the table are the ones the Store registers, a successful upgrade keeps its
    copy as `openai4s.db.pre-upgrade.bak` (and one across schema 33 keeps
    none), and 1.0.2 refuses the upgraded database with `future_schema`. The
    receipt route the section names is a declared route. The install pins
    name the release the section is for and the one it rolls back to.

    The section owns migrations 46 to 52, the range frozen when it was
    renamed for 1.0.3; a later migration belongs to the next section."""
    from openai4s.server import kernel_routes
    from openai4s.storage.migrations import FutureSchemaError

    registered = {
        int(number): name
        for number, name in re.findall(
            r'^\s*(\d+): \(\s*"([a-z0-9_]+)"',
            (ROOT / "openai4s" / "store.py").read_text("utf-8"),
            re.M,
        )
    }
    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())
    keeps = _migration_keeps_its_backup_on_success()
    deletes_across_33 = _migration_deletes_its_backup_on_success()
    routes = {spec.pattern for spec in kernel_routes.ROUTES}
    assert r"/frames/([^/]+)/kernel/admissions/([^/]+)" in routes
    for text in (english, chinese):
        for number in range(46, 53):
            assert f"| {number} | `{registered[number]}`" in text, number
        assert "`openai4s.db.v45.bak`" in text
        assert keeps == ("`openai4s.db.pre-upgrade.bak`" in text)
        assert f"`{FutureSchemaError.code}`" in text
        assert "cp -aH ~/.openai4s ~/.openai4s-before-1.0.3" in text
        assert "cp -a ~/.openai4s-before-1.0.3 ~/.openai4s" in text
        assert 'python -m pip install --upgrade "openai4s[science]==1.0.3"' in text
        assert "git checkout v1.0.3" in text
        assert 'python -m pip install "openai4s[science]==1.0.2"' in text
        assert "`GET /frames/{fid}/kernel/admissions/{client_request_id}`" in text
    assert keeps == ("from 1.0.3 on it is kept" in english)
    assert keeps == ("从 1.0.3 起会保留它" in chinese)
    assert keeps == ("deletes that copy once it succeeds" not in english)
    assert keeps == ("迁移成功后会删除这份副本" not in chinese)
    assert deletes_across_33 == ("keeps no copy and deletes the kept one" in english)
    assert deletes_across_33 == ("不保留副本，并会删除已保留的那份" in chinese)
    assert "Downgrade is unsupported" in english
    assert "不支持降级" in chinese
    assert "refuses a schema 52 database" in english
    assert "遇到 schema 52 的数据库" in chinese


TO_104_EN = "## Upgrading to 1.0.4 (schema 52, no migration)"
TO_104_ZH = "## 升级到 1.0.4（schema 52，无迁移）"


def test_the_104_section_matches_the_code_it_describes():
    """1.0.4 adds no migration, and the section says what follows from that.
    Each claim is read from the code that makes it true: the section after it
    starts at the schema at which the 1.0.3 section ends, a database opened a
    second time gains no `schema_migrations` row and no `.bak` copy, and 1.0.3
    refuses only a newer schema with `future_schema`. The install pins name
    1.0.4 and the 1.0.3 it rolls back to. The names in its "What changes"
    list are the ones the code answers with."""
    import json
    import sqlite3
    import tempfile

    from openai4s.endpoint_identity import UNPARSEABLE_ENDPOINT
    from openai4s.security.sandbox import SandboxConfigurationError
    from openai4s.storage.migrations import FutureSchemaError
    from openai4s.store import Store
    from openai4s.tools import skills as skill_tools
    from openai4s.tools.network_access import RequestNetworkAccessTool

    assert TO_103_EN.endswith("→ 52)") and TO_103_ZH.endswith("→ 52）")
    assert "(schema 52 → " in TO_105_EN and "（schema 52 → " in TO_105_ZH

    with tempfile.TemporaryDirectory() as directory:
        db = Path(directory) / "openai4s.db"

        def open_and_count() -> int:
            store = Store(db)
            close = getattr(store, "close", None)
            if close is not None:
                close()
            connection = sqlite3.connect(db)
            try:
                return connection.execute(
                    "SELECT COUNT(*) FROM schema_migrations"
                ).fetchone()[0]
            finally:
                connection.close()

        first = open_and_count()
        assert open_and_count() == first
        assert not list(Path(directory).glob("*.bak"))

    english = " ".join(_section(UPGRADING, TO_104_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_104_ZH).split())
    contract = json.loads(
        (ROOT / "docs" / "response-contract.json").read_text(encoding="utf-8")
    )["routes"]
    assert r"/frames/([^/]+)/decision" in contract
    tool_names = {getattr(value, "name", None) for value in vars(skill_tools).values()}
    for name in ("skill_status", "skill_history", "rollback_skill_version"):
        assert name in tool_names, name
    skill_host = (ROOT / "openai4s" / "host" / "skills.py").read_text("utf-8")
    assert 'f"no such skill: {name!r}"' in skill_host
    worker = (ROOT / "openai4s" / "kernel" / "worker.py").read_text("utf-8")
    assert "f\"host.{method} error: {resp['error']}\"" in worker
    for text in (english, chinese):
        assert "cp -aH ~/.openai4s ~/.openai4s-before-1.0.4" in text
        assert "cp -a ~/.openai4s-before-1.0.4 ~/.openai4s" in text
        assert 'python -m pip install --upgrade "openai4s[science]==1.0.4"' in text
        assert "git checkout v1.0.4" in text
        assert 'python -m pip install "openai4s[science]==1.0.3"' in text
        assert "`schema_migrations`" in text and "`.bak`" in text
        assert "`openai4s.db.pre-upgrade.bak`" in text
        assert f"`{FutureSchemaError.code}`" in text
        assert f"`{RequestNetworkAccessTool.name}`" in text
        assert f"`{SandboxConfigurationError.__name__}`" in text
        assert f"`{UNPARSEABLE_ENDPOINT}`" in text
        assert "`no such skill`" in text
        assert "`POST /frames/{fid}/decision`" in text
        for name in ("skill_status", "skill_history", "rollback_skill_version"):
            assert f"`{name}`" in text, name
        assert "`host.stop_child error: 'str' object has no attribute 'get'`" in text


# -- upgrading to 1.0.5 (schema 52 → 54) ---------------------------------------

TO_105_EN = "## Upgrading to 1.0.5 (schema 52 → 54)"
TO_105_ZH = "## 升级到 1.0.5（schema 52 → 54）"


def test_the_105_section_matches_the_migration_it_describes():
    """Each claim is read from the code that makes it true: the table has the
    steps that the Store registers for 53 and 54, the copy that the migration makes is
    named for schema 52 and kept as `openai4s.db.pre-upgrade.bak`, and 1.0.4
    refuses the upgraded database with `future_schema`. The install pins name
    1.0.5 and the 1.0.4 it rolls back to. Variables do not outlive the upgrade,
    because a checkpoint asks for the version in which its Cells ran. The section
    after it starts at the schema at which this one ends."""
    from openai4s.kernel.recovery import BootstrapManifest
    from openai4s.server.recovery_recipe import build_recovery_recipe
    from openai4s.storage.migrations import FutureSchemaError

    ran_in = BootstrapManifest(
        language="python",
        interpreter="/env/bin/python",
        runtime_version="3.13",
        working_directory="/workspace",
        environment={},
        sdk_version="1.0.4",
    )
    recipe = build_recovery_recipe(
        [],
        generation_refs={"python": {"bootstrap": ran_in.record()}},
        artifact_hashes={},
    )
    assert recipe["environment_requirements"]["python"]["sdk_version"] == "1.0.4"

    registered = {
        int(number): name
        for number, name in re.findall(
            r'^\s*(\d+): \(\s*"([a-z0-9_]+)"',
            (ROOT / "openai4s" / "store.py").read_text("utf-8"),
            re.M,
        )
    }
    assert "(schema 54 → " in AFTER_105_EN and "（schema 54 → " in AFTER_105_ZH
    assert _migration_keeps_its_backup_on_success()
    english = " ".join(_section(UPGRADING, TO_105_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_105_ZH).split())
    for text in (english, chinese):
        for number in (53, 54):
            assert f"| {number} | `{registered[number]}`" in text, number
        assert "`openai4s.db.v52.bak`" in text
        assert "`openai4s.db.pre-upgrade.bak`" in text
        assert f"`{FutureSchemaError.code}`" in text
        assert "cp -aH ~/.openai4s ~/.openai4s-before-1.0.5" in text
        assert "cp -a ~/.openai4s-before-1.0.5 ~/.openai4s" in text
        assert 'python -m pip install --upgrade "openai4s[science]==1.0.5"' in text
        assert "git checkout v1.0.5" in text
        assert 'python -m pip install "openai4s[science]==1.0.4"' in text
    assert "but not its variables" in english
    assert "但变量不会保留" in chinese
    assert "Downgrade is unsupported" in english
    assert "不支持降级" in chinese
    assert "refuses a schema 54 database" in english
    assert "遇到 schema 54 的数据库" in chinese


# -- upgrading to the release after 1.0.5 (schema 54 → 55) ---------------------

AFTER_105_EN = "## Upgrading to the release after 1.0.5 (schema 54 → 55)"
AFTER_105_ZH = "## 升级到 1.0.5 之后的版本（schema 54 → 55）"


def test_the_section_after_105_matches_the_migration_it_describes():
    """Each claim is read from the code that makes it true: the table has the
    step that the Store registers for 55, the copy that the migration makes is
    named for schema 54 and kept as `openai4s.db.pre-upgrade.bak`, and 1.0.5
    refuses the upgraded database with `future_schema`. The way back installs
    1.0.5 again. What the section says of checkpoints and packages names the
    column, the code and the fields that the code has."""
    from openai4s.server.errors import CHECKPOINT_UNREADABLE_CODE
    from openai4s.server.session_package import _ONLY_OF_THE_LAST_CHECKPOINT
    from openai4s.storage.migrations import SCHEMA_VERSION, FutureSchemaError

    registered = {
        int(number): name
        for number, name in re.findall(
            r'^\s*(\d+): \(\s*"([a-z0-9_]+)"',
            (ROOT / "openai4s" / "store.py").read_text("utf-8"),
            re.M,
        )
    }
    assert SCHEMA_VERSION == max(registered)
    assert _migration_keeps_its_backup_on_success()
    english = " ".join(_section(UPGRADING, AFTER_105_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, AFTER_105_ZH).split())
    for text in (english, chinese):
        for number in range(55, SCHEMA_VERSION + 1):
            assert f"| {number} | `{registered[number]}`" in text, number
        assert "`session_checkpoints.state_base_id`" in text
        assert "`openai4s.db.v54.bak`" in text
        assert "`openai4s.db.pre-upgrade.bak`" in text
        assert f"`{FutureSchemaError.code}`" in text
        assert "cp -aH ~/.openai4s ~/.openai4s-before-upgrade-from-1.0.5" in text
        assert "cp -a ~/.openai4s-before-upgrade-from-1.0.5 ~/.openai4s" in text
        assert 'python -m pip install "openai4s[science]==1.0.5"' in text
        assert f"`409 {CHECKPOINT_UNREADABLE_CODE}`" in text
        assert "`GET /frames/{fid}/branches?outline=1`" in text
        for field in _ONLY_OF_THE_LAST_CHECKPOINT:
            assert f"`{field}`" in text, field
    assert "but not its variables" in english
    assert "但变量不会保留" in chinese
    assert "Downgrade is unsupported" in english
    assert "不支持降级" in chinese
    assert f"refuses a schema {SCHEMA_VERSION} database" in english
    assert f"遇到 schema {SCHEMA_VERSION} 的数据库" in chinese


# -- the copy a reader makes before an upgrade, and the way back ---------------


def _upgrade_copies(guide: Path) -> list[tuple[str, str, str]]:
    """``(heading, copy aside, way back)`` for each section of an upgrade guide
    that has the reader copy the data directory: the commands as printed, with
    "" where a section gives no way back."""
    text = guide.read_text(encoding="utf-8")
    found = []
    for section in re.split(r"(?m)^(?=## )", text):
        blocks = [
            textwrap.dedent(block)
            for block in re.findall(r"(?ms)^ *```bash\n(.*?)^ *```$", section)
        ]
        aside = [b for b in blocks if re.search(r"(?m)^cp \S+ ~/\.openai4s ", b)]
        back = [b for b in blocks if re.search(r"(?m)^mv ~/\.openai4s ", b)]
        if aside:
            assert len(aside) == 1 and len(back) <= 1, section[:80]
            found.append((section.splitlines()[0], aside[0], "".join(back)))
    printed = re.findall(r"(?m)^ *cp \S+ ~/\.openai4s ", text)
    assert found and len(found) == len(printed), "a copy command was not read"
    return found


def _home_with_data(root: Path, *, linked: bool) -> tuple[Path, Path]:
    """A home directory and its data directory, which is `~/.openai4s` or, with
    ``linked``, a directory elsewhere that `~/.openai4s` points to."""
    home = root / "home"
    data = root / "disk" / "openai4s" if linked else home / ".openai4s"
    home.mkdir(parents=True)
    (data / "envs").mkdir(parents=True)
    (data / "current").symlink_to("envs")
    for name in ("openai4s.db", "openai4s.db-wal"):
        (data / name).write_text("before", encoding="utf-8")
    if linked:
        (home / ".openai4s").symlink_to(data)
    return home, data


def _run_in_home(home: Path, commands: str) -> None:
    done = subprocess.run(
        [shutil.which("bash"), "-ec", commands],
        env={"HOME": str(home), "PATH": os.environ.get("PATH", os.defpath)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.skipif(shutil.which("bash") is None, reason="runs the commands in bash")
@pytest.mark.parametrize("linked", [False, True], ids=["directory", "link"])
@pytest.mark.parametrize("guide", [UPGRADING, UPGRADING_ZH], ids=["en", "zh"])
def test_the_copy_made_before_an_upgrade_is_a_way_back(tmp_path, guide, linked):
    """Every section said `cp -a ~/.openai4s <copy>`, and `cp -a` copies a
    symbolic link as a link. Where `~/.openai4s` is one, as on a machine that
    keeps its data on another disk, the reader got a second link to the
    directory about to be upgraded and nothing to go back to. This runs the
    commands as printed, with a release writing to the data in between."""
    for number, (heading, aside, back) in enumerate(_upgrade_copies(guide)):
        home, _data = _home_with_data(tmp_path / str(number), linked=linked)
        _run_in_home(home, aside)
        [copy] = [path for path in home.iterdir() if path.name != ".openai4s"]
        assert not copy.is_symlink(), f"{heading}: the copy is only a link"
        names = sorted(path.name for path in copy.iterdir())
        assert names == ["current", "envs", "openai4s.db", "openai4s.db-wal"], heading
        assert (copy / "current").is_symlink(), f"{heading}: a link inside was followed"

        opened = home / ".openai4s" / "openai4s.db"
        opened.write_text("after", encoding="utf-8")
        assert (copy / "openai4s.db").read_text(encoding="utf-8") == "before", heading
        if back:
            _run_in_home(home, back)
            assert opened.read_text(encoding="utf-8") == "before", heading
            kept = set(home.iterdir()) - {home / ".openai4s", copy}
            assert [(path / "openai4s.db").read_text("utf-8") for path in kept] == [
                "after"
            ], f"{heading}: the upgraded data was not kept"


def test_the_way_back_behind_a_link_keeps_the_real_path(tmp_path):
    """The printed way back puts a real directory where a link was, so the data
    ends up at another real path. Saved credentials are filed under that path
    (`store_namespace`) and remote jobs under a workspace inside it, so the
    restored data would find neither. Both halves say to restore behind the
    link. Once credentials no longer depend on the path, this fails and the
    advice can go."""
    from types import SimpleNamespace

    from openai4s.security.secret_broker import store_namespace

    home, data = _home_with_data(tmp_path, linked=True)
    store = SimpleNamespace(db_path=home / ".openai4s" / "openai4s.db")
    filed_under = store_namespace(store)
    copy = tmp_path / "copy"
    shutil.copytree(data, copy, symlinks=True)

    data.rename(data.with_name("openai4s-after-upgrade"))
    shutil.copytree(copy, data, symlinks=True)
    assert store_namespace(store) == filed_under

    (home / ".openai4s").rename(home / ".openai4s-after-upgrade")
    shutil.copytree(copy, home / ".openai4s", symlinks=True)
    assert store_namespace(store) != filed_under

    english = " ".join(_section(UPGRADING, TO_105_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_105_ZH).split())
    assert "rename the directory it points to" in english
    assert "Saved credentials and remote jobs are tied to the real path" in english
    assert "把它指向的目录改名" in chinese
    assert "已保存的凭据和远程任务都与数据目录的实际路径绑定" in chinese


def _frozen_properties(route: str, *path: str) -> dict:
    """The properties of one object in a route's frozen answer
    (`docs/response-schemas.json`). A step of ``path`` is a property name, or
    ``[]`` for an array's items."""
    import json

    shapes = json.loads(
        (ROOT / "docs" / "response-schemas.json").read_text(encoding="utf-8")
    )
    schema = shapes["routes"][route]["schema"]
    for step in path:
        schema = schema["items"] if step == "[]" else schema["properties"][step]
    return schema["properties"]


def test_the_next_section_tells_an_api_client_what_the_code_answers():
    """The list under "What an API client sees change" is what someone writing
    a client reads, so each name in it is checked against what answers: a
    route against the routable contract, a field against the frozen answer of
    the route it is said to be on, an error code and an event against the
    module that produces it, and a closed vocabulary against its constant.
    Renaming any of them fails here until both halves say the new name."""
    import json

    from openai4s.server import attention, background_record, continuation
    from openai4s.storage import memories

    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())

    def named(*names: str) -> None:
        for name in names:
            for text in (english, chinese):
                assert f"`{name}`" in text, name

    contract = json.loads(
        (ROOT / "docs" / "response-contract.json").read_text(encoding="utf-8")
    )["routes"]
    for spelled, pattern in {
        "GET /memory/pending": r"/memory/pending",
        "POST /memory/{id}/confirm": r"/memory/([^/]+)/confirm",
        "POST /memory/{id}/dismiss": r"/memory/([^/]+)/dismiss",
        "POST /memory/{id}/restore": r"/memory/([^/]+)/restore",
        "POST /memory/{id}/move": r"/memory/([^/]+)/move",
        "POST /frames/{fid}/seen": r"/frames/([^/]+)/seen",
        "POST /frames/{fid}/continuation": r"/frames/([^/]+)/continuation",
        "GET /frames/{fid}/subagent": r"/frames/([^/]+)/subagent",
        "GET /artifacts/versions/{version_id}/page-preview": (
            r"/artifacts/versions/([^/]+)/page-preview"
        ),
        "GET /artifacts/{id}/word-preview": r"/artifacts/([^/]+)/word-preview",
        "GET /artifacts/{id}/word-preview/document": (
            r"/artifacts/([^/]+)/word-preview/document"
        ),
    }.items():
        assert pattern in contract, pattern
        named(spelled)

    settings = ("memory_enabled", "memory_global", "specialists")
    for route, path, fields in (
        ("GET /memory [ok]", ("memories", "[]"), ("status",)),
        ("GET /memory/search [ok]", ("memories", "[]"), ("status",)),
        ("GET /frames/([^/]+)/review-settings [ok]", (), settings),
        ("PATCH /frames/([^/]+)/review-settings [ok]", (), settings),
        ("GET /frames [ok]", ("frames", "[]"), ("awaiting_answer", "current_step")),
        ("GET /frames/([^/]+)/status [ok]", (), ("awaiting_answer",)),
        ("GET /attention [ok]", ("items", "[]"), ("source_kind", "action_hint")),
        ("POST /frames/([^/]+)/seen [ok]", (), ("frame_id", "seen_at")),
        (
            "GET /frames/([^/]+)/artifacts [ok]",
            ("[]",),
            ("exists", "version_number", "version_count", "kind", "page_preview"),
        ),
        (
            "GET /projects/([^/]+)/artifact-index [ok]",
            ("artifacts", "[]"),
            ("kind", "page_preview"),
        ),
        (
            "GET /frames/([^/]+)/execution-log [ok]",
            ("entries", "[]"),
            ("egress_blocked",),
        ),
        ("GET /usage [ok]", (), ("purposes",)),
        (
            "GET /environments/status [ok]",
            ("environments", "[]"),
            ("environment", "source"),
        ),
    ):
        answered = _frozen_properties(route, *path)
        for field in fields:
            assert field in answered, (route, field)
        if route != "POST /frames/([^/]+)/seen [ok]":
            named(*fields)
    assert "`{frame_id, seen_at}`" in english and "`{frame_id, seen_at}`" in chinese
    assert set(
        _frozen_properties("GET /frames [ok]", "frames", "[]", "current_step")
    ) == {"kind", "title"}
    assert "dock" in _frozen_properties("GET /attention [ok]", "items", "[]", "target")
    named("target.dock", "{kind, title}")

    # The two message-row fields no route test produces a row for: the keys
    # the messages route spreads into a row.
    gateway = _string_literals(ROOT / "openai4s" / "server" / "gateway.py")
    assert continuation.NOTE_KEY == "continuation" and "continuation" in gateway
    assert "background_exec" in gateway
    named("continuation", "background_exec")

    server = ROOT / "openai4s" / "server"
    for code, module in {
        "memory_not_pending": ROOT / "openai4s" / "storage" / "memories.py",
        "memory_not_forgotten": ROOT / "openai4s" / "storage" / "memories.py",
        "memory_no_change": ROOT / "openai4s" / "storage" / "memories.py",
        "continuation_busy": server / "continuation.py",
        "continuation_failed": server / "continuation.py",
        "not_a_subagent_frame": server / "gateway.py",
        "page_preview_unavailable": server / "gateway.py",
        "memory_proposed": server / "memory_capture.py",
        "background_exec_finished": server / "background_record.py",
    }.items():
        assert code in _string_literals(module), code
        named(code)

    assert {"confirmed", "pending", "held"} <= set(memories.MEMORY_STATUSES)
    named("confirmed", "pending", "held")
    assert background_record.STATES == ("completed", "failed", "stopped")
    named(*background_record.STATES)
    assert {"question", "failed", "finished"} <= attention.SOURCE_KINDS
    assert attention._HINT["question"] == "answer"
    assert attention._HINT["failed"] == attention._HINT["finished"] == "open"
    assert attention._DOCK["failed"] == attention._DOCK["finished"] == "conversation"
    assert "conversation" in attention.DOCKS
    named("question", "finished", "answer", "open", "conversation")


def test_the_next_section_says_what_a_session_package_leaves_out():
    """Item 2: what the export leaves out by default and how to keep it, named
    as the code names it -- the route in the routable contract, the error
    code as the gateway spells it, the marker as the projection writes it."""
    import json

    from openai4s.server.share_projection import WITHHELD_MEMORY

    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())
    contract = json.loads(
        (ROOT / "docs" / "response-contract.json").read_text(encoding="utf-8")
    )["routes"]
    assert r"/frames/([^/]+)/session/export" in contract
    gateway = _string_literals(ROOT / "openai4s" / "server" / "gateway.py")
    assert {"invalid_memories", "memories must be project or all"} <= gateway
    for text in (english, chinese):
        for name in (
            "GET /frames/{fid}/session/export",
            "?memories=all",
            "invalid_memories",
            WITHHELD_MEMORY,
            "memory.json",
        ):
            assert f"`{name}`" in text, name


def test_the_next_section_says_which_cited_dois_are_sent_back():
    """Item 15: the field a DOI check's step now carries, as the dispatcher
    and the wrap-up step spell it, and which cited DOIs are sent back."""
    from openai4s.server import cited_dois

    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())
    assert cited_dois.NOT_REGISTERED_KEY == "not_registered"
    assert "not_registered" in _string_literals(ROOT / "openai4s" / "host_dispatch.py")
    for text in (english, chinese):
        assert "`not_registered`" in text
    assert "every check of it found is not registered" in english
    assert "每次核查都发现未登记" in chinese


def test_the_next_section_names_the_later_changes_as_the_code_does():
    """The rest of that list -- network grants, artifact ranges, a sub-agent's
    execution log, how a step or a turn ended, memory, the tools -- and the
    list of changes no route shows. As above: a route is read from the
    routable contract, a field from the frozen answer of the route it is said
    to be on, and every other name from the module that produces it."""
    import json

    from openai4s import egress
    from openai4s.llm import tooling
    from openai4s.server import attention, session_recovery

    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())

    def named(*names: str) -> None:
        for name in names:
            for text in (english, chinese):
                assert f"`{name}`" in text, name

    contract = json.loads(
        (ROOT / "docs" / "response-contract.json").read_text(encoding="utf-8")
    )["routes"]
    for spelled, pattern in {
        "GET /network/settings": r"/network/settings",
        "DELETE /network/grants/{host}": r"/network/grants/([^/]+)",
        "GET /preferences/builtin-allowlist": r"/preferences/builtin-allowlist",
        "GET /artifacts/{id}": r"/artifacts/([^/]+)",
        "GET /artifacts/versions/{version_id}": r"/artifacts/versions/([^/]+)",
        "GET /frames/{fid}/artifacts": r"/frames/([^/]+)/artifacts",
        "GET /projects/{pid}/artifact-index": r"/projects/([^/]+)/artifact-index",
        "GET /frames/{fid}/execution-log": r"/frames/([^/]+)/execution-log",
        "GET /frames/{fid}/plan": r"/frames/([^/]+)/plan",
        "GET /memory/auto": r"/memory/auto",
        "GET /memory/search": r"/memory/search",
        # Round 3: a session's own grant, a pinned row, a hand-written rule.
        "DELETE /frames/{fid}/network-grants/{host}": (
            r"/frames/([^/]+)/network-grants/([^/]+)"
        ),
        "GET /session-pins": r"/session-pins",
        "GET /attention": r"/attention",
        "POST /permissions": r"/permissions",
    }.items():
        assert pattern in contract, pattern
        named(spelled)
    # The routes that answer a sub-agent's frame id with 404 (R3-RUN-4), each
    # as the notes abbreviate it and as the contract routes it.
    for spelled, pattern in {
        "/frames/{fid}/message": r"/frames/([^/]+)/message",
        "/checkpoints": r"/frames/([^/]+)/(?:checkpoints|branches/checkpoints)",
        "/branches/checkpoints": (
            r"/frames/([^/]+)/(?:checkpoints|branches/checkpoints)"
        ),
        "/branches/{branch}/activate": r"/frames/([^/]+)/branches/([^/]+)/activate",
        "/plan/revise": r"/frames/([^/]+)/plan/(approve|resume|revise|discard)",
        "/kernel/install": r"/frames/([^/]+)/kernel/install",
        "/compute/tasks/{job}/refresh": (
            r"/frames/([^/]+)/compute/tasks/([^/]+)/refresh"
        ),
        "/recovery/actions/{action}": (
            r"/frames/([^/]+)/recovery/actions/(restore|retry|restart_fresh)"
        ),
    }.items():
        assert pattern in contract, pattern
        named(spelled)
    named("DELETE /frames/{fid}")

    for route, path, fields in (
        (
            "GET /network/settings [ok]",
            ("grants", "[]"),
            (
                "host",
                "scope",
                "source",
                "effect",
                "revoke",
                "root_frame_id",
                "tool",
                "closed_by_deny",
            ),
        ),
        ("GET /frames/([^/]+)/artifacts [ok]", ("[]",), ("version_created_at",)),
        ("GET /projects/([^/]+)/artifact-index [ok]", (), ("total",)),
        (
            "GET /frames/([^/]+)/execution-log [ok]",
            ("entries", "[]"),
            ("output_artifacts", "files_written", "files_read"),
        ),
        ("GET /memory/auto [ok]", (), ("refused_today",)),
    ):
        answered = _frozen_properties(route, *path)
        for field in fields:
            assert field in answered, (route, field)
        named(*fields)
    # A session row's reason is named with its one value, further down.
    for route, path in (
        ("GET /frames [ok]", ("frames", "[]")),
        ("GET /frames/([^/]+)(?:/.*)? [ok]", ()),
        ("GET /session-pins [ok]", ("pinned", "[]")),
    ):
        assert "status_reason" in _frozen_properties(route, *path), route

    package = ROOT / "openai4s"
    server = package / "server"
    for name, module in {
        # What a grant row says, and the two closed vocabularies in it.
        "session": server / "network_routes.py",
        "process": server / "network_routes.py",
        "saved_rule": server / "network_routes.py",
        "once": server / "network_routes.py",
        "grant": server / "network_routes.py",
        "auto_approve": server / "network_routes.py",
        "tool": server / "network_routes.py",
        "closed_by_deny": server / "network_routes.py",
        "grant_not_found": server / "network_routes.py",
        "granted": server / "gateway.py",
        # A route for a whole session, asked with a sub-agent's frame id.
        "not_a_session_root": server / "errors.py",
        # Partial reads of an artifact's bytes.
        "range_not_satisfiable": server / "gateway.py",
        "Content-Range": server / "gateway.py",
        "ETag": server / "gateway.py",
        "If-None-Match": server / "gateway.py",
        "HEAD": server / "gateway.py",
        "vector_twin_omitted": server / "gateway.py",
        # How a sub-agent, a step and a turn ended.
        "background_stopped": package / "agent" / "delegation.py",
        "agent_decides": package / "host" / "questions.py",
        "asked_by_app": server / "attention.py",
        "question_request": package / "questions.py",
        "more_results": package / "host_dispatch.py",
        "unmarked_steps": server / "plans.py",
        "plan_ready": server / "plans.py",
        # Memory.
        "replaces": package / "storage" / "memories.py",
        "replaced": package / "storage" / "memories.py",
        "memory_proposed": server / "memory_capture.py",
        # Tools.
        "verify_dois": package / "tools" / "literature.py",
        "references": package / "tools" / "literature.py",
        "dois": package / "tools" / "literature.py",
        "verified_by": package / "host" / "literature.py",
        "registry": package / "host" / "literature.py",
        "datacite_error": package / "host" / "literature.py",
        "load_skill": package / "tools" / "skills.py",
        "helpers": package / "host" / "skills.py",
        "year_from": package / "tools" / "science.py",
        "year_to": package / "tools" / "science.py",
        # What no route shows.
        "request_network_access": package / "egress.py",
        "api.datacite.org": package / "tools" / "literature.py",
        "datacite.org": package / "egress.py",
        "REQUESTS_CA_BUNDLE": package / "tls_trust.py",
        "CURL_CA_BUNDLE": package / "tls_trust.py",
        "SSL_CERT_FILE": package / "tls_trust.py",
        "SSL_CERT_DIR": package / "tls_trust.py",
        "main_table": server / "completions.py",
    }.items():
        assert name in _string_literals(module), (name, module.name)
        named(name)

    # The two reasons a step is stored with, as their own modules spell them.
    assert session_recovery.RESTART_REASON == "daemon_restart"
    assert "turn_stopped" in _string_literals(package / "host" / "questions.py")
    for text in (english, chinese):
        assert '`reason: "daemon_restart"`' in text
        assert '`reason: "turn_stopped"`' in text
        assert '`status_reason: "daemon_restart"`' in text
    # A rule is a grant only when its pattern names a host (R2-13, R2-16).
    assert egress.rule_names_host("example.org")
    assert not egress.rule_names_host("*.example.org")
    assert egress.DEFAULT_EGRESS_MODE == "ask"
    named("ask")
    # A rule typed by hand is kept as a client dials it, and an IPv6 address
    # is one host (R3-NET-5, R3-NET-6).
    assert egress.rule_pattern("Example.ORG:443") == "example.org"
    assert egress.rule_pattern("https://Example.org/path") == "example.org"
    assert egress.domain_of("[2001:db8::1]:443") == "2001:db8::1"
    # An interrupted turn's card, as the attention module spells it (R3-RUN-3).
    assert "interrupted" in _string_literals(server / "attention.py")
    assert {"high", "medium"} <= attention.SEVERITIES
    for text in (english, chinese):
        assert '`state: "interrupted"`' in text
        assert '`severity: "medium"`' in text
    named("failed", "high")
    # How deep a model's JSON may nest, as the notes give the number (R3-RUN-6).
    assert tooling.MAX_JSON_NESTING == 100
    assert "more than 100 levels deep" in english and "超过 100 层" in chinese


def test_the_next_section_names_the_skill_and_depth_changes_as_the_code_does():
    """The last entries of both lists: the network list's inert rules, a
    Skill whose files cannot be read, and what happens to a value nested too
    deep. As above, each name is read from the code that makes it true, and
    each number from the constant that holds it."""
    import json

    from openai4s import egress, mcp_client
    from openai4s.sdk.delegation import table
    from openai4s.server.skills import SKILL_FAILURE_STATUS
    from openai4s.skills_loader import loader

    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())

    def named(*names: str) -> None:
        for name in names:
            for text in (english, chinese):
                assert f"`{name}`" in text, name

    contract = json.loads(
        (ROOT / "docs" / "response-contract.json").read_text(encoding="utf-8")
    )["routes"]
    assert r"/skills/([^/]+)" in contract
    named("GET /skills/{name}", "PUT|PATCH /skills/{name}", "DELETE /skills/{name}")
    assert SKILL_FAILURE_STATUS["skill_document_unreadable"] == 409
    for text in (english, chinese):
        assert "409 `skill_document_unreadable`" in text
    # The two that rewrite what they read when they name a Skill that is
    # there, and the import that reads nothing (R5-REV-6).
    assert "/skills" in contract and "/skills/import" in contract
    assert "skill_write_failed" in SKILL_FAILURE_STATUS
    named("POST /skills", "POST /skills/import", "skill_write_failed")
    named("{name, description, body}", "content")

    # A rule the list leaves out, the one it lists as `*`, and the host a
    # rule typed with an ideographic full stop is kept under.
    assert egress.rule_matches_nothing("   ")
    assert egress.rule_matches_nothing("10.0.0.0/8")
    assert not egress.rule_matches_nothing("")
    named("10.0.0.0/8", "*", "grants", "closed_by_deny")
    for stop in "。．｡":
        assert egress.rule_pattern(f"blocked.example{stop}") == "blocked.example"
        named(stop)
    # The other forms an input method types, and the globs the list leaves
    # out, each as the notes spell it (R5-REV-1, R5-REV-2, R5-REV-7).
    assert egress.rule_pattern("*.example.org。") == "*.example.org"
    assert egress.rule_pattern("[::1]。") == "::1"
    assert egress.rule_pattern("blocked.example。。") == "blocked.example"
    assert egress.rule_pattern("。blocked.example") == "blocked.example"
    assert egress.rule_pattern("＊.example.org") == "*.example.org"
    assert egress.rule_pattern("api-？.example.org") == "api-?.example.org"
    assert egress.rule_pattern("https://blocked.example/x?y=1") == "blocked.example"
    assert egress.rule_pattern("*.") == "*." and egress.rule_pattern("＊") == "*"
    named("*.example.org。", "＊", "？")
    for glob in ("data/*.csv", "*.Example.ORG"):
        assert egress.rule_matches_nothing(glob)
        named(glob)
    assert not egress.rule_matches_nothing("*.example.org")

    # A Skill's files: the reader every surface shares, and the size limit.
    assert loader.document_text(ROOT / "docs")[1].startswith("cannot read SKILL.md")
    assert loader._SIDECAR_MAX_BYTES == 2_000_000
    assert "2,000,000 bytes" in english and "2,000,000 字节" in chinese
    named("SKILL.md", "kernel.py", "load_skill")

    # How deep a connector's reply may nest: the model's own limit.
    assert mcp_client.MAX_JSON_NESTING == 100
    assert "nests more than 100 levels deep" in english
    assert "嵌套超过 100 层" in chinese

    # The lines a printed delegation result gains, and the audit row's words.
    printed = table([{"title": "A", "task_status": "completed", "output": {"k": 1}}])
    assert "output keys: 'k'" in printed
    named("output keys", "host.delegate", "output")
    # Two outputs alike up to the cut: a line each, the second saying so (R5-REV-9).
    wide = [{f"k{index:02d}": 1 for index in range(12)} for _ in range(2)]
    wide[0]["first"], wide[1]["second"] = 1, 1
    printed = table(
        [
            {"title": name, "task_status": "completed", "output": output}
            for name, output in zip("AB", wide)
        ]
    )
    assert printed.count("output keys") == 2
    assert "differs from a line above in what was cut" in printed
    assert "differ in what was cut" in english and "差别在被截掉的部分" in chinese
    package = ROOT / "openai4s"
    assert "<unserializable>" in _string_literals(package / "storage" / "metadata.py")
    assert "host_call_log" in (package / "store.py").read_text("utf-8")
    named("<unserializable>", "host_call_log", "host.*")


def test_the_next_section_says_what_the_fetch_checks_refuse_as_the_code_does():
    """The fetch-path changes the section names, read from the code that
    makes them true (the 1.0.x hotfix asks the same of its own section): how
    many redirects `share import` follows, the ranges the address check
    refuses, the longest host that is requested, the error a body cut short
    raises, and the characters a URL is rewritten for besides a space."""
    from openai4s import egress, webtools
    from openai4s.security import egress_proxy
    from openai4s.share import fetch as share_fetch

    english = " ".join(_section(UPGRADING, TO_103_EN).split())
    chinese = " ".join(_section(UPGRADING_ZH, TO_103_ZH).split())
    for text in (english, chinese):
        assert "OPENAI4S_ALLOW_PRIVATE_FETCH=1" in text
        assert "OPENAI4S_SHARE_ALLOW_INSECURE=1" in text
        assert "100.64.0.0/10" in text
        assert "100.100.100.200" in text
        assert "fec0::/10" in text
        assert "ResponseCutShort" in text
    for address in ("100.64.0.1", "100.100.100.200", "100.127.255.254", "fec0::1"):
        assert not egress_proxy.address_is_public(address), address
    assert issubclass(webtools.ResponseCutShort, RuntimeError)
    # The longest host that is asked about, and the characters a request is
    # rewritten for, as the section spells them.
    assert f"{egress.LONGEST_HOST_NAME} characters" in english
    assert f"{egress.LONGEST_HOST_NAME} 个字符" in chinese
    rewritten_for = "".join(sorted(webtools._NEVER_IN_A_URL - {" "}))
    assert f"``{rewritten_for}``" in english
    assert f"``{rewritten_for}``" in chinese
    cap_en, cap_zh = {3: ("three", "三")}[share_fetch._MAX_REDIRECTS]
    assert f"follows {cap_en} at most" in english
    assert f"最多跟{cap_zh}次" in chinese


# -- what each platform can actually download ----------------------------------

WORKFLOWS = ROOT / ".github" / "workflows"
USER_INSTALL_DOCS = (
    ROOT / "README.md",
    ROOT / "README_zh.md",
    ROOT / "docs" / "startup-guide.md",
)


def _macos_asset_defaults_to_omit() -> bool:
    workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    block = workflow.split("      macos_asset:", 1)
    return len(block) == 2 and bool(
        re.search(r"^        default: omit$", block[1].split("\n\n", 1)[0], re.M)
    )


def test_no_install_doc_sends_a_mac_user_to_the_latest_release_for_a_dmg():
    """While the release workflow omits the DMG by default, a release it
    produces has no macOS asset. v0.3.0's preview image was attached by hand,
    so `releases/latest` carries a DMG only until the next workflow release. A
    `macos-arm64.dmg` named a few lines from a `releases/latest` link is a
    download that will not be there. A proximity window rather than one line,
    because the two sat on adjacent wrapped lines."""
    if not _macos_asset_defaults_to_omit():
        pytest.skip("release.yml publishes a DMG by default again")
    offenders = []
    for path in USER_INSTALL_DOCS:
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if "releases/latest" not in line:
                continue
            window = lines[max(0, index - 3) : index + 4]
            if any("macos-arm64.dmg" in near for near in window):
                offenders.append(f"{path.relative_to(ROOT)}:{index + 1}")
    assert not offenders, f"DMG download pointed at the latest release: {offenders}"


#: The release the install docs present as current. v1.0.5 was published by
#: `release.yml`, which omits macOS; its DMG was then built locally from the
#: unchanged tag and attached by hand, ad-hoc signed and not notarized (its
#: supplemental validation record says so), as v1.0.0's through v1.0.4's were.
#: v0.3.1 had no image at all. A fact about a release that exists, so it is a
#: constant rather than the tree's version.
CURRENT_RELEASE = "1.0.5"

#: Per install doc, the words each of its language halves uses to say the
#: current release's image is ad-hoc signed rather than notarized.
_AD_HOC_DMG = {
    "README.md": ("ad-hoc signed, not notarized",),
    "README_zh.md": ("ad-hoc 签名，未经公证",),
    "docs/startup-guide.md": ("ad-hoc signed, not notarized", "ad-hoc 签名、未经公证"),
}

_DMG_NAME = re.compile(r"OpenAI4S-(\d+\.\d+\.\d+)-macos-arm64\.dmg")
_DMG_URL = re.compile(r"https://[^\s)\]]*?/OpenAI4S-(\d+\.\d+\.\d+)-macos-arm64\.dmg")


def test_install_docs_offer_the_ad_hoc_dmg_and_pypi_for_the_current_release():
    """The current release carries a hand-attached, ad-hoc-signed image, so
    every install doc names it pinned to that release, says in each language
    it carries that it is not notarized (a Mac user meets Gatekeeper on first
    launch), and still gives the PyPI install pinned to the release, which is
    the only route on an Intel Mac."""
    if not _macos_asset_defaults_to_omit():
        pytest.skip("release.yml publishes a DMG by default again")
    assert set(_AD_HOC_DMG) == {
        p.relative_to(ROOT).as_posix() for p in USER_INSTALL_DOCS
    }
    dmg = f"OpenAI4S-{CURRENT_RELEASE}-macos-arm64.dmg"
    for name, phrases in _AD_HOC_DMG.items():
        text = _normalised(ROOT / name)
        assert dmg in text, f"{name} does not name {dmg}"
        assert f"{dmg}.sha256" in text, f"{name} gives no checksum for {dmg}"
        for phrase in phrases:
            assert phrase in text, f"{name} does not say {phrase!r}"
        assert f"https://pypi.org/project/openai4s/{CURRENT_RELEASE}/" in text, name
        assert f"openai4s[science]=={CURRENT_RELEASE}" in text, name


def test_install_docs_pin_every_dmg_to_its_own_release():
    """The other half of the rule above: a doc that names an image has to say
    where it is, and that is its own pinned release, never `releases/latest`
    and never another release's page. Older images stay on their release pages
    and install older versions, so the startup guide has to say they must not
    open a data directory the current release has upgraded."""
    for path in USER_INSTALL_DOCS:
        text = path.read_text(encoding="utf-8")
        for match in _DMG_URL.finditer(text):
            assert f"/releases/download/v{match.group(1)}/" in match.group(
                0
            ), f"{path.name} links the {match.group(1)} image elsewhere: {match[0]}"
        for version in set(_DMG_NAME.findall(text)):
            assert (
                f"/releases/download/v{version}/" in text
                or f"/releases/tag/v{version}" in text
            ), f"{path.name} names the {version} image without its release"
            assert "ad-hoc" in text, path.name
    guide = _normalised(ROOT / "docs" / "startup-guide.md")
    for older in ("v1.0.4", "v1.0.3", "v1.0.2", "v1.0.1", "v1.0.0", "v0.3.0", "v0.2.0"):
        assert f"/releases/tag/{older}" in guide, older
    assert (
        f"must not open a data directory that {CURRENT_RELEASE} has upgraded" in guide
    )
    assert f"不能打开已被 {CURRENT_RELEASE} 升级过的数据目录" in guide


def test_platforms_does_not_claim_a_notarized_dmg_ships():
    """The macOS gate column states the current release's fact: an ad-hoc
    image attached outside the workflow. The tier rationale keeps the history,
    that no release has met the notarization gate and which releases carry an
    ad-hoc image, so each is read where it now is."""
    if not _macos_asset_defaults_to_omit():
        pytest.skip("release.yml publishes a DMG by default again")
    text = _normalised(ROOT / "docs" / "platforms.md")
    assert "macOS ships as a signed, notarized" not in text
    assert (
        f"{CURRENT_RELEASE} ships an ad-hoc-signed DMG, attached outside the "
        "release workflow." in text
    )
    assert "No release has met that gate yet" in text
    assert f"{CURRENT_RELEASE}'s is ad-hoc signed" in text
    assert (
        f"v0.2.0, v0.3.0, 1.0.0, 1.0.1, 1.0.2, 1.0.3, 1.0.4 and {CURRENT_RELEASE} "
        "each carry an ad-hoc-signed image" in text
    )
    assert "v0.3.0 publishes no DMG" not in text


#: Wording that defers a package to a later release, per README half.
_DEFERRAL = {
    "README.md": re.compile(
        r"\b(?:coming|later|future|upcoming|next) release\b|ships? later"
        r"|still stabiliz|not yet (?:published|shipped|released)",
        re.IGNORECASE,
    ),
    "README_zh.md": re.compile(
        r"后续版本|之后的版本|以后的版本|将来的版本|稳定化|尚未发布"
    ),
}


def _install_sections(path: Path) -> str:
    """The Linux and Windows install sections of a README half: from the
    `### Linux` heading to the heading after `### Windows`. The news entries
    for older releases sit outside it and may keep their historical wording."""
    text = path.read_text(encoding="utf-8")
    start = text.index("\n### Linux")
    windows = text.index("\n### Windows", start)
    end = text.index("\n### ", windows + 1)
    return text[start:end]


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[。；])|(?<=[.;])\s+|\n", text)
    return [part for part in parts if part.strip()]


def test_the_readmes_do_not_say_the_windows_package_ships_later():
    """`release.yml` stages the Windows zip on every publish; nothing can omit
    it. An install note saying the package ships in a coming release
    contradicts the release it is published with. Matched per sentence rather
    than as one exact phrase, so a paraphrase of the deferral is caught too."""
    workflow = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "Download the verified Windows package" in workflow
    for name, deferral in _DEFERRAL.items():
        sections = _install_sections(ROOT / name)
        assert "Windows" in sections
        deferring = [
            " ".join(sentence.split())
            for sentence in _sentences(sections)
            if "Windows" in sentence and deferral.search(sentence)
        ]
        assert not deferring, f"{name} still defers Windows: {deferring}"


PARITY_AUDIT = ROOT / "docs" / "windows-wsl-parity-audit.md"

#: A limitation the audit's final verification section states, and the words
#: each README half must use to disclose it. Keyed by the audit's own wording,
#: so an audit that later certifies one of them releases the docs from it.
_WINDOWS_LIMITATIONS = {
    # D13 names this one first; the audit's final section says it "does not
    # certify macOS execution" because the macOS side was read from source.
    "macOS execution": ("side-by-side macOS run", "与 macOS 并排运行"),
    "Windows reboot": ("A Windows reboot", "Windows 整机重启"),
    "Conda provisioning": ("Conda environment provisioning", "Conda 环境准备"),
    "real provider login/inference": (
        "Real provider sign-in and inference",
        "真实的供应商登录与推理",
    ),
    "The unmodified full browser script is **not passed**": (
        "full browser smoke did not pass",
        "完整浏览器 smoke 未通过",
    ),
    "WSL service connection timeouts": (
        "WSL service connection timeouts",
        "WSL 服务连接超时",
    ),
}


def test_the_windows_limitations_follow_the_audits_final_verification():
    """The parity audit's "Unverified scope" line belongs to its pre-fix plan.
    The "Fix verification — 2026-09-07" section supersedes it and names more:
    a Windows reboot (only a WSL-distribution restart passed), Conda
    provisioning, and a full browser smoke that did not pass. The disclosure
    copied the plan's list, so it both missed those and said a WSL restart was
    unverified when one had passed."""
    audit = _normalised(PARITY_AUDIT)
    heading = "## Fix verification — 2026-09-07"
    assert heading in audit, "the parity audit's final verification section moved"
    final = audit.split(heading, 1)[1]
    stated = {
        fact: words for fact, words in _WINDOWS_LIMITATIONS.items() if fact in final
    }
    assert stated, "the audit's final section no longer states any known limitation"
    decisions = _normalised(ROOT / "docs" / "v03-decisions.md")
    for index, name in enumerate(("README.md", "README_zh.md")):
        section = " ".join(
            _install_sections(ROOT / name).split("\n### Windows", 1)[1].split()
        )
        missing = [
            words[index] for words in stated.values() if words[index] not in section
        ]
        assert not missing, f"{name}'s Windows section does not disclose {missing}"
    for superseded in (
        "complete recovery after a WSL or Windows restart",
        "WSL 或 Windows 重启后的完整恢复",
    ):
        for path in (ROOT / "README.md", ROOT / "README_zh.md"):
            assert superseded not in _normalised(path), f"{path.name}: {superseded}"
        assert superseded not in decisions, f"v03-decisions.md: {superseded}"
    for fact in (
        "Windows reboot",
        "Conda provisioning",
        "full browser smoke did not pass",
    ):
        assert fact in decisions, f"D13 in v03-decisions.md does not name {fact!r}"


def test_security_does_not_credit_the_one_file_environ_mask_with_linux():
    """The single-user bubblewrap policy keeps the host PID namespace and masks
    exactly one file, `/proc/<daemon>/environ`. The same environment is also
    `/proc/<daemon>/task/<tid>/environ`, and MCP connector children and a
    `uv run` parent carry secrets in theirs. What refuses those reads on a
    default Linux host is bubblewrap's user namespace; setuid bubblewrap runs
    without one and leaves them readable. The doc said the mask "closes" the
    threat, a parity claim with macOS the mask cannot meet."""
    text = _normalised(ROOT / "docs" / "security.md")
    assert "closes on Linux by masking" not in text
    linux = text.split("**Linux — reading another process's environment.**", 1)
    assert len(linux) == 2, "docs/security.md lost its Linux environ paragraph"
    paragraph = linux[1].split("**", 1)[0]
    for claim in (
        "user namespace",
        "task/<tid>/environ",
        "backstop",
        "setuid",
        "--unshare-pid",
    ):
        assert claim in paragraph, f"the Linux environ paragraph omits {claim!r}"


def test_platforms_names_the_published_container_image():
    if not (WORKFLOWS / "publish-image.yml").is_file():
        pytest.skip("no container image workflow")
    text = _normalised(ROOT / "docs" / "platforms.md")
    assert "No registry publishes it" not in text
    assert "ghcr.io/pku-yuangroup/openai4s" in text


def test_the_workflow_readmes_do_not_call_the_linux_boundary_smoke_manual():
    """`ci.yml` runs `harness.smoke.linux_sandbox` as its own job on every CI
    event, and the release receipt attests it. Calling it manual, or saying it
    is unproven "because it is not a current CI gate", describes a workflow
    that no longer exists."""
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    if "python -m harness.smoke.linux_sandbox" not in ci:
        pytest.skip("ci.yml no longer runs the full Linux boundary smoke")
    english = _normalised(WORKFLOWS / "README.md")
    chinese = _normalised(WORKFLOWS / "README_zh.md")
    assert "Linux boundary smoke remains manual" not in english
    assert "because it is not a current CI gate" not in english
    assert "仍需手动执行" not in chinese
    assert "不是当前 CI gate" not in chinese
    assert "ci-linux-sandbox-full" in english and "ci-linux-sandbox-full" in chinese
