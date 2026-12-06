"""G-99: every figure a Cell leaves open gets the geometry check, automatically.

The figure-style Skill's `layout_issues` (overlapping labels, labels outside
the saved image) ran only when the model loaded the Skill and called it. Now
the gateway's after-cell capture runs the Skill's check on each open figure,
in the kernel, before it saves and closes them: the result rides the figure's
Artifact record into its "Saving" card and reaches the model as one
observation line. A re-render is suggested at most twice per figure.
"""

from __future__ import annotations

import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.agent.actions import CodeCell
from openai4s.agent.models import ModelReply, RunState
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.kernel import Kernel
from openai4s.server.agent_run import WebActionExecutor, WebEventSink
from openai4s.server.artifacts import (
    ArtifactManager,
    figure_check_observation,
    parse_figure_checks,
)
from openai4s.store import get_store

SKILLS = Path(__file__).resolve().parent.parent / "skills"

_PLOT = (
    "import matplotlib\n" "matplotlib.use('Agg')\n" "import matplotlib.pyplot as plt\n"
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

    def run(self, kernel, code: str, index: int):
        before = self.manager.snapshot(self.workspace)
        result = kernel.execute(code, cell_id=f"cell-{index}")
        captured = self.manager.capture(
            self.session,
            index,
            f"cell-{index}",
            before,
            lambda event: None,
            language="python",
            run_system_cell=kernel.execute,
            cell_failed=bool(result.get("error")),
        )
        return result, captured


def test_an_auto_captured_figure_carries_its_overlap_check(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\n"
            "ax.set_title('Growth')\n"
            "ax.text(0.5, 0.5, 'label one')\n"
            "ax.text(0.5, 0.5, 'label two')\n",
            3,
        )
        still_open = kernel.execute("print(plt.get_fignums())")

    assert result["error"] is None
    assert captured.figures == ["auto_figures/Growth.png"]
    [check] = captured.figure_checks
    assert check["file"] == "auto_figures/Growth.png"
    assert ["label one", "label two"] in check["overlaps"]
    assert check["rerender"] is True and check["clean"] is False
    [artifact] = captured.artifacts
    assert artifact["figure_check"]["overlaps"] == check["overlaps"]
    assert "file" not in artifact["figure_check"]
    # The gateway, not the check, still closes every figure.
    assert still_open["stdout"].strip() == "[]"


def test_a_figure_the_cell_saved_is_checked_under_its_own_name(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        _result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\n"
            "ax.plot(range(10), range(10), label='rising')\n"
            "ax.legend(loc='center')\n"
            "fig.savefig('plot.png')\n",
            4,
        )

    assert captured.figures == []
    [check] = captured.figure_checks
    assert check["file"] == "plot.png"
    assert check["legend_over_data"] == ["axes 1"]
    [artifact] = captured.artifacts
    assert artifact["filename"] == "plot.png"
    assert artifact["figure_check"]["legend_over_data"] == ["axes 1"]


@pytest.mark.parametrize("loc", ["left", "center", "right"])
def test_a_title_names_the_figure_wherever_it_sits(tmp_path, loc):
    """The figure-style defaults, now applied as pyplot loads, put titles on
    the left, where `ax.get_title()` (the centre one) reads nothing: every
    auto-saved figure was named by a hash and a legend over data by
    "axes 1" -- also whenever the model had loaded the Skill itself."""

    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        _result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\n"
            "ax.plot(range(10), range(10), label='rising')\n"
            "ax.legend(loc='center')\n"
            f"ax.set_title('Growth', loc={loc!r})\n",
            7,
        )

    assert captured.figures == ["auto_figures/Growth.png"]
    [check] = captured.figure_checks
    assert check["legend_over_data"] == ["Growth"]


def test_a_clean_figure_is_reported_clean(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        _result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\n"
            "ax.plot([0, 1], [0, 1])\n"
            "ax.set_xlabel('time (h)')\n",
            5,
        )

    [check] = captured.figure_checks
    assert check["clean"] is True
    assert "1 figure clean" in figure_check_observation(captured.figure_checks)


def test_a_failed_cell_is_not_checked(tmp_path):
    _require_matplotlib()
    harness = _Harness(tmp_path)
    dispatcher = HostDispatcher(cfg=harness.cfg, frame_id=harness.frame_id)
    with Kernel(dispatcher=dispatcher, cwd=str(harness.workspace)) as kernel:
        result, captured = harness.run(
            kernel,
            _PLOT + "fig, ax = plt.subplots()\n"
            "ax.text(0.5, 0.5, 'a')\n"
            "ax.text(0.5, 0.5, 'b')\n"
            "raise ValueError('boom')\n",
            6,
        )

    assert result["error"]
    assert captured.figure_checks == [] and captured.figures == []


def test_the_after_cell_check_stops_asking_for_rerenders_after_two(monkeypatch):
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    monkeypatch.syspath_prepend(str(SKILLS))
    module = importlib.import_module("figure-style.kernel")
    module._CAPTURE_ROUNDS.clear()
    fig, ax = plt.subplots()
    ax.text(0.5, 0.5, "label one")
    ax.text(0.5, 0.5, "label two")
    try:
        rounds = [module.capture_check(fig, "capped") for _ in range(3)]
    finally:
        plt.close(fig)
    assert [r["rerender"] for r in rounds] == [True, True, False]
    lines = [figure_check_observation([dict(r, figure="capped")]) for r in rounds]
    assert "2 re-renders left" in lines[0]
    assert "1 re-render left" in lines[1]
    assert "re-render budget spent" in lines[2]
    assert all("limitations" in line for line in lines)


def test_the_kernel_payload_is_bounded_and_retyped():
    payload = json.dumps(
        [
            {
                "figure": "x" * 500,
                "file": "a.png",
                "overlaps": [["a", "b"]] * 50 + ["not a pair"],
                "overlap_count": 51,
                "out_of_bounds": list(range(30)),
                "legend_over_data": "not a list",
                "missing_cjk_font": "yes",
                "round": 10_000,
                "rerender": 1,
            },
            "not a dict",
        ]
        * 40
    )
    checks = parse_figure_checks(payload)
    # The first 20 entries are read; half of them are not dicts.
    assert len(checks) == 10
    first = checks[0]
    assert len(first["figure"]) == 60
    assert len(first["overlaps"]) == 8 and first["overlap_count"] == 51
    assert first["out_of_bounds"] == [str(i) for i in range(8)]
    assert first["legend_over_data"] == []
    assert first["missing_cjk_font"] is False
    assert first["round"] == 99 and first["rerender"] is False
    assert parse_figure_checks("{broken") == []


def test_the_check_reaches_the_model_as_one_observation_line():
    check = {
        "figure": "Growth",
        "file": "figure_cell3_1_Growth.png",
        "overlaps": [["label one", "label two"]],
        "overlap_count": 1,
        "out_of_bounds": [],
        "legend_over_data": [],
        "missing_cjk_font": False,
        "round": 0,
        "rerender": True,
        "clean": False,
    }
    dispatcher = SimpleNamespace(last_output=None)
    executor = WebActionExecutor(
        dispatcher=lambda: dispatcher,
        apply_pending=lambda: None,
        execute_cell=lambda action: {
            "result": {"stdout": "", "stderr": "", "error": None, "usage": {}},
            "executed": True,
            "figure_checks": [check],
        },
        events=WebEventSink(lambda event: None, "frame-1", [], lambda usage: None),
        prose_nudge="submit-nudge",
        explore_nudge="explore-nudge",
    )
    outcome = executor.execute(
        CodeCell("python", "plot()\n"),
        ModelReply(content="```python\nplot()\n```"),
        RunState([]),
    )
    lines = [
        line for line in outcome.observation.splitlines() if "[figure check]" in line
    ]
    assert len(lines) == 1
    assert "figure_cell3_1_Growth.png" in lines[0]
    assert "'label one' / 'label two'" in lines[0]
    assert "2 re-renders left" in lines[0]
