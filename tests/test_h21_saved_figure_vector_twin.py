"""H-21: a figure the Cell saves as a raster image has a vector copy at once.

G-101 gave only *auto-captured* figures a PDF. In a real run the answer's
main figure was a 300-dpi PNG the model saved itself, and it had no vector
version until the user asked for one in a later message. The kernel's
savefig hook now also writes a PDF of a figure saved to a raster file, while
the Figure still exists, and capture freezes it beside that image's version:
still one Artifact, one version.

Real kernel and real matplotlib.
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel, provenance
from openai4s.server import artifacts as artifacts_mod
from openai4s.server.artifacts import (
    VECTOR_TWIN_STAGING,
    VECTOR_TWIN_SUFFIX,
    ArtifactManager,
)
from openai4s.store import get_store

_PLOT = "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"


def _require_matplotlib() -> None:
    if importlib.util.find_spec("matplotlib") is None:
        pytest.skip("matplotlib is not installed")


class _Harness:
    def __init__(self, tmp_path: Path) -> None:
        self.cfg = Config(
            data_dir=tmp_path / "data",
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.store = get_store(self.cfg.db_path)
        self.frame_id = self.store.new_frame(
            kind="turn", project_id="default", status="ready"
        )
        self.workspace = self.cfg.data_dir / "agent-workspaces" / self.frame_id
        self.workspace.mkdir(parents=True)
        self.manager = ArtifactManager(
            data_dir=self.cfg.data_dir,
            store=self.store,
            workspace_for=lambda frame_id: self.workspace,
            broadcast=lambda frame_id, event: None,
            guess_content_type=lambda name: (
                "image/png" if name.endswith(".png") else "application/octet-stream"
            ),
            checksum=lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
        )
        self.session = SimpleNamespace(
            root_frame_id=self.frame_id,
            project_id="default",
            workspace=self.workspace,
        )

    def run(self, kernel, code: str, index: int):
        before = self.manager.snapshot(self.workspace)
        result = kernel.execute(code, cell_id=f"cell-{index}")
        assert result.get("error") is None, result.get("error")
        return self.manager.capture(
            self.session,
            index,
            f"cell-{index}",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
        )


def test_a_png_the_cell_saved_and_closed_has_a_pdf_twin(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        captured = harness.run(
            kernel,
            _PLOT + "import os\nos.makedirs('figures', exist_ok=True)\n"
            "fig, ax = plt.subplots()\nax.bar(['IL6', 'TNF'], [4.2, 2.9])\n"
            "ax.set_title('qPCR')\n"
            "fig.savefig('qPCR_main_figure.png', dpi=300, bbox_inches='tight')\n"
            "fig.savefig('figures/panel_b.jpg')\n"
            "fig.savefig('figures/panel_b.svg')\n"
            "plt.close(fig)\n",
            11,
        )

    by_name = {a["filename"]: a for a in captured.artifacts}
    # The vector copies are not deliverables of their own.
    assert sorted(by_name) == [
        "figures/panel_b.jpg",
        "figures/panel_b.svg",
        "qPCR_main_figure.png",
    ]
    for name in ("qPCR_main_figure.png", "figures/panel_b.jpg"):
        artifact = by_name[name]
        assert artifact["vector_twin"]["format"] == "pdf", name
        meta = harness.store.version_meta(artifact["version_id"])
        twin = Path(meta["snapshot_path"] + VECTOR_TWIN_SUFFIX)
        assert twin.read_bytes().startswith(b"%PDF-")
        assert harness.manager.vector_twin_info(meta)["size_bytes"] == (
            twin.stat().st_size
        )
    # An SVG is already a vector file.
    assert "vector_twin" not in by_name["figures/panel_b.svg"]
    staging = harness.workspace.joinpath(*VECTOR_TWIN_STAGING)
    assert list(staging.glob("*")) == []


def test_the_kernel_and_the_server_agree_on_the_staging_rule():
    assert provenance.VECTOR_TWIN_STAGING == VECTOR_TWIN_STAGING
    # R1-ART-19: the density rule lives in the kernel alone (the capture
    # snippet calls `stage_vector_twin`); the two sides share the note name.
    assert (
        provenance.VECTOR_TWIN_OMITTED_SUFFIX
        == artifacts_mod.VECTOR_TWIN_OMITTED_SUFFIX
    )
    for name in ("a.png", "figures/panel b.jpg", "auto_figures/Growth.png"):
        assert provenance.vector_twin_staged_name(
            name
        ) == artifacts_mod.vector_twin_staged_name(name)
    assert artifacts_mod.vector_twin_staged_name("figures/x.png") == "figures__x.pdf"
