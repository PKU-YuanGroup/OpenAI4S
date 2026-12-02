"""H-100: an audio artifact selects the audio player, not the download card.

The viewer had no audio branch, so a WAV fell to the "No built-in preview"
tile with only a download button. The server now names an ``audio`` renderer
(the browser's own ``<audio>`` player over the same-origin byte route) and
claims nothing beyond ``view``.
"""

from __future__ import annotations

import mimetypes
import re
from pathlib import Path

import pytest

from openai4s.server.renderers import RendererRegistry


@pytest.mark.parametrize(
    "filename",
    ["tone.wav", "call.mp3", "take.ogg", "a.oga", "b.opus", "c.flac", "d.m4a", "e.aac"],
)
def test_audio_files_select_the_audio_renderer_by_name_and_by_their_type(filename):
    registry = RendererRegistry()
    by_name = registry.select({"filename": filename})
    assert by_name["renderer"]["renderer_id"] == "audio"
    guessed, _ = mimetypes.guess_type(filename)
    by_type = registry.select({"filename": filename, "content_type": guessed})
    assert by_type["renderer"]["renderer_id"] == "audio", guessed


def test_audio_content_type_without_a_known_name_and_the_kind():
    registry = RendererRegistry()
    assert (
        registry.select({"filename": "clip", "content_type": "audio/wav"})["renderer"][
            "renderer_id"
        ]
        == "audio"
    )
    assert (
        registry.select({"filename": "clip.bin", "kind": "audio"})["renderer"][
            "renderer_id"
        ]
        == "audio"
    )


def test_the_audio_renderer_claims_only_viewing():
    catalog = {item["renderer_id"]: item for item in RendererRegistry().catalog()}
    assert list(catalog["audio"]["capabilities"]) == ["view"]
    assert catalog["audio"]["sandboxed"] is True


def test_the_workbench_accepts_every_renderer_the_server_names():
    """The client turns any renderer id missing from its own list into
    ``download``. ``audio`` was missing, so the live workbench showed "No
    built-in preview" for a WAV the server had matched to the player."""
    source = (
        Path(__file__).resolve().parents[1]
        / "openai4s"
        / "server"
        / "webui"
        / "scientific_renderers.js"
    ).read_text(encoding="utf-8")
    listed = re.search(r"LOCAL_RENDERER_IDS = new Set\(\[(.*?)\]\)", source, re.S)
    assert listed, "LOCAL_RENDERER_IDS not found"
    client = set(re.findall(r'"([^"]+)"', listed.group(1)))
    server = {item["renderer_id"] for item in RendererRegistry().catalog()}
    assert server - client == set()
