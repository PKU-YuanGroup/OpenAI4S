"""H-90: a PDF card in the file library was a generic icon.

The PDF versions of several figures side by side could not be told apart. A
figure a Cell saves as a PDF now also gets a small PNG of its page, staged by
the kernel's savefig hook and frozen at capture beside the PDF version's
snapshot. Both listings flag it (`page_preview`) and
`GET /artifacts/versions/{id}/page-preview` serves it, so the card shows the
page. Session deletion removes it with the snapshot.
"""

from __future__ import annotations

import json
import struct
from pathlib import Path
from urllib.parse import quote

import pytest

from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel, provenance
from openai4s.server import artifacts as artifacts_mod
from openai4s.server.artifacts import PAGE_PREVIEW_STAGING
from openai4s.server.contract import API_ROOT
from openai4s.storage.artifacts import PAGE_PREVIEW_SUFFIX
from tests.test_g101_figure_vector_twin import (
    _PLOT,
    _Harness,
    _Live,
    _require_matplotlib,
)

_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 16


def _png_size(data: bytes) -> tuple[int, int]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    return struct.unpack(">II", data[16:24])


def test_a_pdf_figure_the_cell_saved_gets_its_page_as_a_small_png(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        result, captured = harness.run(
            kernel,
            _PLOT + "import os\nos.makedirs('figures', exist_ok=True)\n"
            "fig, ax = plt.subplots(figsize=(8, 6))\nax.plot([0, 1], [1, 0])\n"
            "fig.savefig('figures/volcano.pdf')\nfig.savefig('plain.png')\n",
            2,
        )

    assert result["error"] is None
    rows = {row["filename"]: row for row in captured.artifacts}
    assert rows["figures/volcano.pdf"]["page_preview"] is True
    assert "page_preview" not in rows["plain.png"]
    meta = harness.store.version_meta(rows["figures/volcano.pdf"]["version_id"])
    preview = Path(meta["snapshot_path"] + PAGE_PREVIEW_SUFFIX)
    assert harness.manager.page_preview_file(meta) == preview
    width, height = _png_size(preview.read_bytes())
    # A card is about 240 px wide: the longest side is at most 480 px.
    assert max(width, height) <= 480 and width > height
    # The staged copy is gone and was never captured as a file of its own.
    assert list(harness.workspace.joinpath(*PAGE_PREVIEW_STAGING).glob("*")) == []
    names = {a["filename"] for a in harness.store.list_artifacts({})}
    assert not any("figure-previews" in name for name in names)


def test_the_kernel_and_the_server_agree_on_where_a_preview_is_staged():
    assert provenance.PAGE_PREVIEW_STAGING == PAGE_PREVIEW_STAGING
    for name in ("volcano.pdf", "figures/volcano.pdf", "a/b/c.d.pdf"):
        assert provenance.page_preview_staged_name(
            name
        ) == artifacts_mod.page_preview_staged_name(name)
    assert artifacts_mod.page_preview_staged_name("figures/x.pdf") == "figures__x.png"


def test_a_staged_preview_that_is_not_a_png_or_is_a_link_is_refused(tmp_path):
    harness = _Harness(tmp_path)
    target = harness.workspace / "volcano.pdf"
    target.write_bytes(b"%PDF-1.4\n%%EOF\n")
    record = harness.manager.register_file(
        harness.session, target, "cell-1", lambda event: None
    )
    staging = harness.workspace.joinpath(*PAGE_PREVIEW_STAGING)
    staging.mkdir(parents=True)
    (staging / "volcano.png").write_bytes(b"not a png at all")
    attach = harness.manager.attach_page_preview
    assert attach(record["version_id"], harness.workspace, "volcano.pdf") is None
    outside = tmp_path / "secret.png"
    outside.write_bytes(_PNG)
    (staging / "volcano.png").symlink_to(outside)
    assert attach(record["version_id"], harness.workspace, "volcano.pdf") is None
    assert outside.exists(), "the link target is never touched"
    assert list(staging.glob("*")) == []
    meta = harness.store.version_meta(record["version_id"])
    assert harness.manager.page_preview_file(meta) is None


def test_the_preview_is_listed_served_and_deleted_with_its_session(tmp_path):
    live = _Live(tmp_path)
    try:

        def pdf(name: str, *, preview: bool) -> dict:
            target = live.state.workspace / name
            target.write_bytes(b"%PDF-1.4\n" + name.encode() + b"\n%%EOF\n")
            record = live.runner._register_file(
                live.state, target, "cell-1", lambda e: None
            )
            if preview:
                staging = live.state.workspace.joinpath(*PAGE_PREVIEW_STAGING)
                staging.mkdir(parents=True, exist_ok=True)
                (staging / (Path(name).stem + ".png")).write_bytes(_PNG)
                assert live.runner.artifacts.attach_page_preview(
                    record["version_id"], live.state.workspace, name
                ) == {"format": "png", "size_bytes": len(_PNG)}
            return record

        with_preview = pdf("volcano.pdf", preview=True)
        without = pdf("report.pdf", preview=False)

        base = f"{API_ROOT}/artifacts/versions"
        status, headers, body = live.fetch(
            f"{base}/{quote(with_preview['version_id'])}/page-preview"
        )
        assert status == 200
        assert headers["Content-Type"].startswith("image/png")
        assert body == _PNG
        status, _headers, body = live.fetch(
            f"{base}/{quote(without['version_id'])}/page-preview"
        )
        assert status == 404
        assert json.loads(body)["code"] == "page_preview_unavailable"
        status, _headers, _body = live.fetch(f"{base}/no-such-version/page-preview")
        assert status == 404

        status, _headers, body = live.fetch(
            f"{API_ROOT}/frames/{quote(live.frame_id)}/artifacts"
        )
        assert status == 200
        listed = {row["filename"]: row for row in json.loads(body)}
        assert listed["volcano.pdf"]["page_preview"] is True
        assert "page_preview" not in listed["report.pdf"]
        status, _headers, body = live.fetch(
            f"{API_ROOT}/projects/default/artifact-index"
        )
        assert status == 200
        indexed = {row["filename"]: row for row in json.loads(body)["artifacts"]}
        assert indexed["volcano.pdf"]["page_preview"] is True
        assert "page_preview" not in indexed["report.pdf"]

        meta = live.runner.store.version_meta(with_preview["version_id"])
        preview = Path(meta["snapshot_path"] + PAGE_PREVIEW_SUFFIX)
        assert preview.is_file()
        live.runner.delete_session(live.frame_id)
        assert not preview.exists()
        assert not Path(meta["snapshot_path"]).exists()
    finally:
        live.close()


@pytest.mark.parametrize("fmt", ["png", "svg"])
def test_only_a_pdf_save_stages_a_preview(tmp_path, monkeypatch, fmt):
    _require_matplotlib()
    import matplotlib

    matplotlib.use("Agg")
    from matplotlib.figure import Figure

    monkeypatch.chdir(tmp_path)
    fig = Figure()
    fig.add_subplot().plot([0, 1])
    provenance.stage_page_preview(fig, f"out.{fmt}", {})
    assert not tmp_path.joinpath(*PAGE_PREVIEW_STAGING).exists()
    provenance.stage_page_preview(fig, "out.pdf", {})
    staged = tmp_path.joinpath(*PAGE_PREVIEW_STAGING, "out.png")
    assert _png_size(staged.read_bytes())[0] <= 480
    # Outside the working directory nothing is staged.
    provenance.stage_page_preview(fig, str(tmp_path.parent / "elsewhere.pdf"), {})
    assert sorted(p.name for p in staged.parent.iterdir()) == ["out.png"]
