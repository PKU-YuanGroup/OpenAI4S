"""`matplotlib.pyplot` loads with the figure-style Skill's defaults.

The shared prompt asked the model to load the `figure-style` Skill and call
`apply_figure_style()` before every delivered figure (G-98): a model call, and
18 KB of checklist carried by every later prompt of the turn, for a fixed set
of rcParams. The kernel now applies them as pyplot first loads
(`provenance._apply_figure_defaults`), through the import hook that already
wraps `Figure.savefig`, and the prompt says so. A value moved off matplotlib's
default before that (a `matplotlibrc` in the working directory, an rcParams
assignment) keeps its value; one set afterwards wins. The after-cell check
(G-99) still runs on every figure a Cell leaves open.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from openai4s.kernel import Kernel

ROOT = Path(__file__).resolve().parent.parent

_KEYS = (
    "font.size",
    "legend.fontsize",
    "savefig.dpi",
    "savefig.bbox",
    "axes.spines.top",
    "xtick.direction",
    "pdf.fonttype",
    "axes.titlelocation",
)

#: Run in a fresh interpreter: the defaults change the process's own rcParams.
_PROBE = f"""
import json, sys
from openai4s.kernel import provenance
provenance._install_matplotlib_figure_hook()
import matplotlib as mpl
mpl.use("Agg")
if "--preset-size" in sys.argv:
    mpl.rcParams["font.size"] = 11
import matplotlib.pyplot as plt
first = {{key: plt.rcParams[key] for key in {_KEYS!r}}}
plt.rcParams["savefig.dpi"] = 150
print(json.dumps({{
    "first": first,
    "after": plt.rcParams["savefig.dpi"],
    "loaded": "_openai4s_figure_check" in sys.modules,
}}))
"""


def _require_matplotlib() -> None:
    if importlib.util.find_spec("matplotlib") is None:
        pytest.skip("matplotlib is not installed")


def _probe(cwd: Path, *args: str) -> dict:
    env = dict(os.environ, MPLBACKEND="Agg", PYTHONPATH=str(ROOT))
    completed = subprocess.run(
        [sys.executable, "-c", _PROBE, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert completed.returncode == 0, completed.stderr[-2000:]
    return json.loads(completed.stdout.strip().splitlines()[-1])


def test_pyplot_loads_with_the_figure_style_defaults(tmp_path):
    _require_matplotlib()
    seen = _probe(tmp_path)

    assert seen["loaded"] is True
    assert seen["first"] == {
        "font.size": 8.0,
        "legend.fontsize": 7.0,
        "savefig.dpi": 300.0,
        "savefig.bbox": "tight",
        "axes.spines.top": False,
        "xtick.direction": "out",
        "pdf.fonttype": 42,
        # Not the Skill's "left": `ax.get_title()` reads the centre title, so
        # code reading a title back got "" (H-24's no-op `set_title` erased it).
        "axes.titlelocation": "center",
    }
    # Set after pyplot loaded: the Cell's own choice wins.
    assert seen["after"] == 150.0


def test_a_value_chosen_before_pyplot_loads_is_kept(tmp_path):
    _require_matplotlib()
    seen = _probe(tmp_path, "--preset-size")

    assert seen["first"]["font.size"] == 11.0
    # Only that key: the rest of the ladder still arrives.
    assert seen["first"]["legend.fontsize"] == 7.0
    assert seen["first"]["savefig.dpi"] == 300.0


def test_a_matplotlibrc_in_the_working_directory_is_kept(tmp_path):
    _require_matplotlib()
    (tmp_path / "matplotlibrc").write_text(
        "savefig.dpi: 120\naxes.spines.top: True\n", encoding="utf-8"
    )
    seen = _probe(tmp_path)

    assert seen["first"]["savefig.dpi"] == 120.0
    # matplotlib's own default, but written in the file: still chosen.
    assert seen["first"]["axes.spines.top"] is True
    assert seen["first"]["savefig.bbox"] == "tight"
    assert seen["first"]["font.size"] == 8.0


def test_a_kernel_cell_draws_with_the_defaults_without_loading_the_skill(
    tmp_path, monkeypatch
):
    """Through the real worker, whose provenance install adds the hook."""

    _require_matplotlib()
    # The sandbox is not under test; off, the kernel keeps the shared font
    # cache instead of scanning into an empty private one.
    monkeypatch.setenv("OPENAI4S_KERNEL_SANDBOX", "off")
    with Kernel(dispatcher=lambda method, args: None, cwd=str(tmp_path)) as kernel:
        before = kernel.execute(
            "import sys\nprint('_openai4s_figure_check' in sys.modules)"
        )
        drawn = kernel.execute(
            "import matplotlib\n"
            "matplotlib.use('Agg')\n"
            "import matplotlib.pyplot as plt\n"
            "print(plt.rcParams['savefig.dpi'], plt.rcParams['savefig.bbox'],"
            " plt.rcParams['axes.spines.right'])\n"
            "print('apply_figure_style' in globals())\n"
        )

    assert before["error"] is None and before["stdout"].strip() == "False"
    assert drawn["error"] is None, drawn["error"]
    assert drawn["stdout"].split() == ["300.0", "tight", "False", "False"]
