"""R1-ART-27: ``GET /artifacts/{id}/versions`` says why a dense figure has no PDF.

R1-ART-19 put ``vector_twin_omitted`` ({reason, count, limit}) on a version
row of that route, but its tests read `ArtifactManager.vector_twin_omitted`
directly, so no test traffic carried the key through the route and the
response-schema capture, which is recorded from test traffic, never saw it.
This drives a real kernel and real matplotlib: a Cell saves a dense scatter
and a plain line, capture freezes the note beside the scatter's snapshot, and
the route's JSON carries it for that version only.
"""

from __future__ import annotations

import json

import pytest

from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server import gateway as gateway_mod
from tests.test_h21_saved_figure_vector_twin import (
    _PLOT,
    _Harness,
    _require_matplotlib,
)
from tests.test_r1_art_byte_ranges import _get, _Hub


def test_the_versions_route_carries_why_a_dense_figure_has_no_twin(tmp_path):
    _require_matplotlib()
    pytest.importorskip("numpy")
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        captured = harness.run(
            kernel,
            _PLOT + "import numpy as np\nrng = np.random.default_rng(0)\n"
            "fig, ax = plt.subplots()\n"
            "ax.scatter(rng.random(20_000), rng.random(20_000), s=2)\n"
            "fig.savefig('scatter.png')\n"
            "fig, ax = plt.subplots()\nax.plot([0, 1], [0, 1])\n"
            "fig.savefig('line.png')\n"
            "plt.close('all')\n",
            1,
        )
    by_name = {a["filename"]: a for a in captured.artifacts}
    assert sorted(by_name) == ["line.png", "scatter.png"]

    runner = gateway_mod.SessionRunner(harness.cfg, _Hub(), start_idle_sweeper=False)
    try:
        rows = {}
        for name, artifact in by_name.items():
            status, _headers, body = _get(
                harness.cfg, runner, f"/artifacts/{artifact['artifact_id']}/versions"
            )
            assert status == 200, body[:300]
            (rows[name],) = json.loads(body)["versions"]
    finally:
        runner.close()

    assert rows["scatter.png"]["vector_twin"] is None
    assert rows["scatter.png"]["vector_twin_omitted"] == {
        "reason": "marks",
        "count": 20_000,
        "limit": 10_000,
    }
    assert rows["line.png"]["vector_twin"]["format"] == "pdf"
    assert "vector_twin_omitted" not in rows["line.png"]
