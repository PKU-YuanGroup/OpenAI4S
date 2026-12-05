"""R1-ART-19: a figure too dense for a vector copy skips it and says why.

The kernel's savefig hook wrote a PDF copy of every raster figure counted
under 200,000 "points" (line vertices plus collection offsets). A PDF draws
each marker, collection item and mesh cell one by one, so a 150,000-point
scatter cost about 0.7 s on every savefig (3.4 s coloured) and a pcolormesh,
counted as one point, always got its copy. The copy is now skipped past
10,000 marks (or 200,000 plain line vertices), a note says why, and capture
freezes that beside the version, where `vector_twin_omitted` reads it.

A save that skips the copy also removes a PDF an earlier save of the same file
staged, which no longer shows what the image shows.

Real kernel and real matplotlib.
"""

from __future__ import annotations

import pytest

from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server.artifacts import VECTOR_TWIN_STAGING
from tests.test_h21_saved_figure_vector_twin import (
    _PLOT,
    _Harness,
    _require_matplotlib,
)

_DATA = "import numpy as np\nrng = np.random.default_rng(0)\n"


def _omitted(harness: _Harness, artifact: dict) -> dict | None:
    meta = harness.store.version_meta(artifact["version_id"])
    return harness.manager.vector_twin_omitted(meta)


def test_a_dense_figure_a_cell_saves_has_no_twin_and_says_why(tmp_path):
    _require_matplotlib()
    pytest.importorskip("numpy")
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        captured = harness.run(
            kernel,
            _PLOT + _DATA + "x, y = rng.random(20_000), rng.random(20_000)\n"
            "fig, ax = plt.subplots()\nax.scatter(x, y, s=2, c=y)\n"
            "fig.savefig('scatter.png')\n"
            "fig, ax = plt.subplots()\nax.pcolormesh(rng.random((120, 120)))\n"
            "fig.savefig('mesh.png')\n"
            "fig, ax = plt.subplots()\nax.plot([0, 1], [0, 1])\n"
            "fig.savefig('resaved.png')\n"
            "ax.scatter(x, y, s=2)\nfig.savefig('resaved.png')\n"
            "fig, ax = plt.subplots()\n"
            "ax.plot(np.sort(rng.random(150_000)), rng.random(150_000))\n"
            "fig.savefig('line.png')\n"
            "plt.close('all')\n",
            1,
        )

    by_name = {a["filename"]: a for a in captured.artifacts}
    assert sorted(by_name) == ["line.png", "mesh.png", "resaved.png", "scatter.png"]
    expected = {"scatter.png": 20_000, "mesh.png": 14_400, "resaved.png": 20_000}
    for name, marks in expected.items():
        assert "vector_twin" not in by_name[name], name
        assert _omitted(harness, by_name[name]) == {
            "reason": "marks",
            "count": marks,
            "limit": 10_000,
        }, name
    # A plain line is one path: its copy is cheap, so it keeps one.
    assert by_name["line.png"]["vector_twin"]["format"] == "pdf"
    assert _omitted(harness, by_name["line.png"]) is None
    staging = harness.workspace.joinpath(*VECTOR_TWIN_STAGING)
    assert list(staging.glob("*")) == []


def test_a_dense_figure_the_capture_saves_says_why_too(tmp_path):
    _require_matplotlib()
    pytest.importorskip("numpy")
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        captured = harness.run(
            kernel,
            _PLOT + _DATA + "fig, ax = plt.subplots()\n"
            "ax.scatter(rng.random(20_000), rng.random(20_000), s=2)\n"
            "ax.set_title('Dense')\n",
            1,
        )

    (figure,) = [a for a in captured.artifacts if a["filename"].endswith(".png")]
    assert "vector_twin" not in figure
    assert _omitted(harness, figure) == {
        "reason": "marks",
        "count": 20_000,
        "limit": 10_000,
    }
    staging = harness.workspace.joinpath(*VECTOR_TWIN_STAGING)
    assert list(staging.glob("*")) == []
