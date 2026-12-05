"""H-103: a YAML/TOML/INI artifact is described as text, not "No built-in preview".

The workbench draws any extension in its ``TEXT_EXT`` as text. The server's
text renderer only knew ``.txt .log .json .jsonl .py .r``, so ``config.yaml``
fell through to the download renderer and the viewer's header read "No
built-in preview" directly above the YAML it was showing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from openai4s.server.renderers import RendererRegistry

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    "artifact",
    [
        {"filename": "config.yaml"},
        {"filename": "config.yml", "content_type": "application/octet-stream"},
        {"filename": "pipeline.yaml", "content_type": "application/yaml"},
        {"filename": "pipeline.yaml", "content_type": "application/x-yaml"},
        {"filename": "params.yaml", "content_type": "text/yaml; charset=utf-8"},
        {"filename": "pyproject.toml"},
        {"filename": "settings.toml", "content_type": "application/toml"},
        {"filename": "setup.cfg"},
        {"filename": "tox.ini"},
        {"filename": "nginx.conf", "content_type": "text/plain"},
        {"filename": "run.sh", "content_type": "application/x-sh"},
        {"filename": "analysis.jl"},
    ],
)
def test_config_and_source_files_select_the_text_renderer(artifact):
    selected = RendererRegistry().select(artifact)
    assert selected["renderer"]["renderer_id"] == "text", artifact
    assert selected["matched_by"] != "fallback"


def test_formats_with_their_own_viewer_keep_it():
    registry = RendererRegistry()
    assert (
        registry.select({"filename": "notes.md"})["renderer"]["renderer_id"]
        == "markdown"
    )
    assert (
        registry.select({"filename": "paper.tex"})["renderer"]["renderer_id"] == "latex"
    )
    assert (
        registry.select({"filename": "a.fasta"})["renderer"]["renderer_id"]
        == "sequence"
    )
    assert (
        registry.select({"filename": "nb.ipynb"})["renderer"]["renderer_id"]
        == "notebook"
    )
    assert (
        registry.select({"filename": "w.pt"})["renderer"]["renderer_id"] == "download"
    )


def test_every_extension_the_workbench_draws_as_text_has_a_server_renderer():
    """The header and the body agree: no TEXT_EXT name reaches "download"."""
    source = (ROOT / "frontend/src/features/artifacts/types.ts").read_text("utf-8")
    match = re.search(r"export const TEXT_EXT =\s*/\\\.\(([^)]*)\)\$/i;", source)
    assert match, "TEXT_EXT moved; update this test"
    registry = RendererRegistry()
    falling_back = sorted(
        ext
        for ext in match.group(1).split("|")
        if registry.select({"filename": "x." + ext})["renderer"]["renderer_id"]
        == "download"
    )
    assert falling_back == []
