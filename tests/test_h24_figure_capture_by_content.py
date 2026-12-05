"""H-24: an open figure is compared by content before it is captured.

In a real run the gateway's after-Cell capture stored
`figure_cell11_1_THP_1_..._三.png`, a figure identical to the
`qPCR_main_figure.png` the Cell had saved itself, and the model then spent a
step deleting it. The capture only asked whether *this figure object* had been
saved and not changed since. It now also asks whether the same drawing is
already in a file: the kernel remembers the digest of each figure a Cell saves
to a file. A figure that is captured goes into `auto_figures/`, an
intermediate (process) folder outside the deliverables.

Real kernel and real matplotlib: the answer depends on matplotlib's rendering.
"""

from __future__ import annotations

import hashlib
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.artifact_paths import AUTO_FIGURE_DIR, artifact_role
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server.artifacts import ArtifactManager
from openai4s.store import get_store

_PLOT = "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
_DRAW = (
    "fig, ax = plt.subplots()\n"
    "ax.bar(['IL6', 'TNF'], [4.2, 2.9])\n"
    "ax.set_title('qPCR relative expression')\n"
)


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
        self.events: list[dict] = []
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
            self.events.append,
            language="python",
            run_system_cell=kernel.execute,
        )


def test_the_same_drawing_as_a_saved_file_is_not_captured_again(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        # The Cell saves its figure and closes it.
        saved = harness.run(
            kernel,
            _PLOT + _DRAW + "fig.savefig('qPCR_main_figure.png', dpi=300)\n"
            "plt.close(fig)\n",
            11,
        )
        assert saved.figures == []
        assert [a["filename"] for a in saved.artifacts] == ["qPCR_main_figure.png"]

        # The same code again, the figure left open: a new Figure object
        # showing exactly what the saved file shows.
        redrawn = harness.run(kernel, _DRAW, 12)
        assert redrawn.figures == []
        assert redrawn.artifacts == []

        # Saved, then a call that changes nothing on it (the title set to
        # what it already is) marks it changed: still the saved drawing.
        touched = harness.run(
            kernel,
            _DRAW + "fig.savefig('again.png')\nax.set_title(ax.get_title())\n",
            13,
        )
        assert touched.figures == []
        assert [a["filename"] for a in touched.artifacts] == ["again.png"]
        open_figures = kernel.execute("print(plt.get_fignums())")
    assert open_figures["stdout"].strip() == "[]"
    assert not (harness.workspace / AUTO_FIGURE_DIR).exists()


def test_a_captured_figure_is_an_intermediate_file(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        captured = harness.run(kernel, _PLOT + _DRAW, 4)
        # Changed after it was captured: a different drawing, captured again.
        changed = harness.run(kernel, _DRAW + "ax.axhline(1.0, color='k')\n", 5)

    assert len(captured.figures) == 1
    name = captured.figures[0]
    assert name.startswith(AUTO_FIGURE_DIR + "/")
    assert (harness.workspace / name).is_file()
    assert artifact_role(name) == "process"
    created = [e for e in harness.events if e.get("type") == "artifact_created"]
    assert created[0]["artifact"]["role"] == "process"
    assert len(changed.figures) == 1
    assert (harness.workspace / changed.figures[0]).is_file()


def test_the_same_unsaved_drawing_in_a_later_cell_is_not_stored_twice(tmp_path):
    """The capture's own save is remembered too: re-running a plotting Cell
    that never saves its figure leaves one file, reported as the figure of
    each Cell that drew it."""
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        first = harness.run(kernel, _PLOT + _DRAW, 6)
        second = harness.run(kernel, _DRAW, 7)

    assert len(first.figures) == 1
    assert second.figures == first.figures
    assert second.artifacts == []
    assert len(list((harness.workspace / AUTO_FIGURE_DIR).iterdir())) == 1
