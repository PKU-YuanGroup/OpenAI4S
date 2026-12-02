"""H-16: re-running a plotting Cell does not leave a second set of figures.

Auto-captured figures were named `figure_cell<N>_<k>_<title>.png`, so the
revision round of a real run, which re-ran the plotting code, left
`figure_cell6_*` and `figure_cell28_*` side by side. The name is now the
figure's title (or a hash of its PNG when it has none), without the Cell
number: the same figure joins the Artifact it already has, and a changed
figure with the same title becomes that Artifact's next version.

Real kernel and real matplotlib; a kernel restart is included because the
kernel's own memory of saved figures (H-24) does not survive one.
"""

from __future__ import annotations

import hashlib
import importlib.util
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.artifact_paths import AUTO_FIGURE_DIR
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server.artifacts import ArtifactManager
from openai4s.store import get_store

_PLOT = "import matplotlib\nmatplotlib.use('Agg')\nimport matplotlib.pyplot as plt\n"
_GROWTH = (
    _PLOT + "fig, ax = plt.subplots()\nax.plot([0, 1, 2], [1, 3, 9])\n"
    "ax.set_title('Growth curve')\n"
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

    def kernel(self) -> Kernel:
        dispatcher = HostDispatcher(cfg=self.cfg, frame_id=self.frame_id)
        return Kernel(dispatcher=dispatcher, cwd=str(self.workspace))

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


def test_a_rerun_joins_the_figure_it_already_has(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    with harness.kernel() as kernel:
        first = harness.run(kernel, _GROWTH, 6)
    # A revision round in a new kernel runs the same plotting code.
    with harness.kernel() as kernel:
        rerun = harness.run(kernel, _GROWTH, 28)
        changed = harness.run(
            kernel,
            _GROWTH + "ax.set_yscale('log')\n",
            29,
        )

    name = f"{AUTO_FIGURE_DIR}/Growth_curve.png"
    assert first.figures == [name]
    # Identical content: reported as the Cell's figure, no new file or version.
    assert rerun.figures == [name]
    assert rerun.artifacts == []
    # Same title, new drawing: the next version of the same Artifact.
    assert changed.figures == [name]
    [artifact] = harness.store.list_artifacts({"root_frame_id": harness.frame_id})
    assert artifact["filename"] == name
    assert len(harness.store.list_versions(artifact["artifact_id"])) == 2
    assert sorted(p.name for p in (harness.workspace / AUTO_FIGURE_DIR).iterdir()) == [
        "Growth_curve.png"
    ]


def test_names_carry_no_cell_number(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    with harness.kernel() as kernel:
        captured = harness.run(
            kernel,
            _PLOT + "a, ax = plt.subplots()\nax.plot([1, 2])\nax.set_title('Dose')\n"
            "b, bx = plt.subplots()\nbx.plot([2, 1])\nbx.set_title('Dose')\n"
            "c, cx = plt.subplots()\ncx.plot([5, 5])\n"
            "d, dx = plt.subplots()\ndx.plot([1])\n"
            "dx.set_title('THP-1 巨噬细胞 LPS 处理 6 h 的 qPCR 相对表达（效率校正，三次生物学重复）')\n",
            11,
        )

    names = captured.figures
    assert names[:2] == [f"{AUTO_FIGURE_DIR}/Dose.png", f"{AUTO_FIGURE_DIR}/Dose_2.png"]
    assert re.fullmatch(rf"{AUTO_FIGURE_DIR}/figure_[0-9a-f]{{10}}\.png", names[2])
    assert names[3].startswith(f"{AUTO_FIGURE_DIR}/THP_1_")
    assert len(Path(names[3]).stem) <= 40
    assert not any("cell" in name for name in names)
    for name in names:
        assert (harness.workspace / name).is_file()
