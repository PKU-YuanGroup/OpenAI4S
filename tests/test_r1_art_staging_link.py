"""R1-ART-1: a linked staging folder must not let the daemon touch files
outside the workspace.

The kernel stages a figure's vector twin (H-21) and a PDF's page preview
(H-90) under ``<workspace>/.openai4s/``; after the Cell the daemon reads the
staged file and deletes it. Only the last path component was checked for a
link (``lstat`` / ``O_NOFOLLOW``), so a Cell that replaced the staging folder
(or ``.openai4s`` itself) with a link to a folder outside its sandbox made the
unsandboxed daemon delete -- and copy into the artifact store -- whatever
file there had the staged name: ``report.png`` in the workspace meant
``<outside>/report.pdf`` was removed.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.server.artifacts import PAGE_PREVIEW_STAGING, VECTOR_TWIN_STAGING
from tests.test_g101_figure_vector_twin import _Harness

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16
_PDF = b"%PDF-1.4\n% outside the workspace\n%%EOF\n"


def _register(harness: _Harness, name: str, data: bytes) -> dict:
    target = harness.workspace / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return harness.manager.register_file(
        harness.session, target, "cell-1", lambda event: None
    )


@pytest.mark.parametrize("link_at", ["staging", "dot_openai4s"])
def test_a_linked_preview_folder_leaves_the_outside_file_alone(tmp_path, link_at):
    harness = _Harness(tmp_path)
    record = _register(harness, "victim.pdf", b"%PDF-1.4\n%%EOF\n")
    outside = tmp_path / "outside"
    if link_at == "staging":
        outside.mkdir()
        harness.workspace.joinpath(PAGE_PREVIEW_STAGING[0]).mkdir()
        harness.workspace.joinpath(*PAGE_PREVIEW_STAGING).symlink_to(outside)
        secret = outside / "victim.png"
    else:
        (outside / PAGE_PREVIEW_STAGING[1]).mkdir(parents=True)
        harness.workspace.joinpath(PAGE_PREVIEW_STAGING[0]).symlink_to(outside)
        secret = outside / PAGE_PREVIEW_STAGING[1] / "victim.png"
    secret.write_bytes(_PNG)

    result = harness.manager.attach_page_preview(
        record["version_id"], harness.workspace, "victim.pdf"
    )

    assert secret.exists(), "a file outside the workspace was removed"
    assert secret.read_bytes() == _PNG
    assert result is None
    meta = harness.store.version_meta(record["version_id"])
    assert harness.manager.page_preview_file(meta) is None


@pytest.mark.parametrize("link_at", ["staging", "dot_openai4s"])
def test_a_linked_twin_folder_leaves_the_outside_file_alone(tmp_path, link_at):
    harness = _Harness(tmp_path)
    record = _register(harness, "report.png", _PNG)
    outside = tmp_path / "outside"
    if link_at == "staging":
        outside.mkdir()
        harness.workspace.joinpath(VECTOR_TWIN_STAGING[0]).mkdir()
        harness.workspace.joinpath(*VECTOR_TWIN_STAGING).symlink_to(outside)
        secret = outside / "report.pdf"
    else:
        (outside / VECTOR_TWIN_STAGING[1]).mkdir(parents=True)
        harness.workspace.joinpath(VECTOR_TWIN_STAGING[0]).symlink_to(outside)
        secret = outside / VECTOR_TWIN_STAGING[1] / "report.pdf"
    secret.write_bytes(_PDF)

    result = harness.manager.attach_vector_twin(
        record["version_id"], harness.workspace, "report.png"
    )

    assert secret.exists(), "a file outside the workspace was removed"
    assert secret.read_bytes() == _PDF
    assert result is None
    meta = harness.store.version_meta(record["version_id"])
    assert harness.manager.vector_twin_file(meta) is None


def test_a_real_staging_folder_still_works(tmp_path):
    harness = _Harness(tmp_path)
    pdf = _register(harness, "figures/volcano.pdf", b"%PDF-1.4\n%%EOF\n")
    png = _register(harness, "plot.png", _PNG)
    previews = harness.workspace.joinpath(*PAGE_PREVIEW_STAGING)
    twins = harness.workspace.joinpath(*VECTOR_TWIN_STAGING)
    previews.mkdir(parents=True)
    twins.mkdir(parents=True)
    (previews / "figures__volcano.png").write_bytes(_PNG)
    (twins / "plot.pdf").write_bytes(_PDF)

    assert harness.manager.attach_page_preview(
        pdf["version_id"], harness.workspace, "figures/volcano.pdf"
    ) == {"format": "png", "size_bytes": len(_PNG)}
    assert harness.manager.attach_vector_twin(
        png["version_id"], harness.workspace, "plot.png"
    ) == {"format": "pdf", "size_bytes": len(_PDF)}
    # The staged copies are consumed.
    assert list(previews.iterdir()) == [] and list(twins.iterdir()) == []
    meta = harness.store.version_meta(png["version_id"])
    assert Path(harness.manager.vector_twin_file(meta)).read_bytes() == _PDF
