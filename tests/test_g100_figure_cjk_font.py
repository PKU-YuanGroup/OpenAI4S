"""G-100: `apply_figure_style` gives Chinese, Japanese and Korean text a font.

The default sans-serif family (DejaVu Sans) has no CJK glyphs. A task that
applied the figure-style rules to a figure with Chinese labels rendered every
character as a box, printed 83 "Glyph ... missing from font(s) DejaVu Sans"
warnings, and spent another render switching to a system CJK font by hand.

`apply_figure_style` now probes a short per-platform list of CJK-capable
families through matplotlib's own font list (nothing is downloaded) and adds
the first installed one behind the primary family, so matplotlib's per-glyph
fallback draws CJK text with it. When none is installed, the check that reads
the figure's text warns once instead.
"""

from __future__ import annotations

import importlib
import warnings
from pathlib import Path

import pytest

matplotlib = pytest.importorskip("matplotlib")
matplotlib.use("Agg")

SKILLS = Path(__file__).resolve().parent.parent / "skills"
OURS = "no installed font has those glyphs"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(SKILLS))
    monkeypatch.chdir(tmp_path)
    with matplotlib.rc_context():
        yield


def _kernel():
    module = importlib.import_module("figure-style.kernel")
    # Module state is per kernel; every test starts as a fresh kernel would.
    module._CJK_WARNED.clear()
    return module


def _fonts(monkeypatch, *names: str) -> None:
    """Make matplotlib's font list exactly these families plus DejaVu Sans."""
    from matplotlib import font_manager as fm

    keep = [f for f in fm.fontManager.ttflist if f.name == "DejaVu Sans"]
    fake = [fm.FontEntry(fname=f"/fonts/{n}.ttf", name=n) for n in names]
    monkeypatch.setattr(fm.fontManager, "ttflist", keep + fake)


def test_an_installed_cjk_font_becomes_the_fallback_family(monkeypatch):
    _fonts(monkeypatch, "Noto Sans CJK SC")
    _kernel().apply_figure_style()
    families = list(matplotlib.rcParams["font.family"])
    # Behind the primary family: Latin text keeps the font it had, and
    # matplotlib takes a glyph the primary font lacks from the next family.
    assert families == ["sans-serif", "Noto Sans CJK SC"]
    assert matplotlib.rcParams["font.sans-serif"][0] == "DejaVu Sans"


def test_an_explicit_font_keeps_first_place(monkeypatch):
    _fonts(monkeypatch, "Microsoft YaHei")
    _kernel().apply_figure_style(font="Arial")
    assert list(matplotlib.rcParams["font.sans-serif"])[:1] == ["Arial"]
    assert list(matplotlib.rcParams["font.family"]) == ["sans-serif", "Microsoft YaHei"]


def test_applying_twice_does_not_repeat_the_family(monkeypatch):
    _fonts(monkeypatch, "PingFang SC")
    kernel = _kernel()
    kernel.apply_figure_style()
    kernel.apply_figure_style()
    assert list(matplotlib.rcParams["font.family"]).count("PingFang SC") == 1


def test_the_probe_prefers_this_platforms_families(monkeypatch):
    kernel = _kernel()
    _fonts(monkeypatch, "Noto Sans CJK SC", "PingFang SC", "Microsoft YaHei")
    monkeypatch.setattr(kernel.sys, "platform", "darwin")
    assert kernel.cjk_font() == "PingFang SC"
    monkeypatch.setattr(kernel.sys, "platform", "win32")
    assert kernel.cjk_font() == "Microsoft YaHei"
    monkeypatch.setattr(kernel.sys, "platform", "linux")
    assert kernel.cjk_font() == "Noto Sans CJK SC"


def test_no_cjk_font_warns_once_when_the_figure_has_cjk_text(monkeypatch):
    import matplotlib.pyplot as plt

    _fonts(monkeypatch)
    kernel = _kernel()
    assert kernel.cjk_font() is None
    kernel.apply_figure_style()
    fig, ax = plt.subplots()
    ax.set_title("各条件下的生长速率")
    try:
        with warnings.catch_warnings(record=True) as first:
            warnings.simplefilter("always")
            kernel.layout_issues(fig, "cjk-1")
        with warnings.catch_warnings(record=True) as second:
            warnings.simplefilter("always")
            kernel.layout_issues(fig, "cjk-2")
    finally:
        plt.close(fig)
    ours = [w for w in first if OURS in str(w.message)]
    assert len(ours) == 1, [str(w.message) for w in first]
    assert "boxes" in str(ours[0].message)
    assert not [w for w in second if OURS in str(w.message)]


def test_latin_only_text_never_warns(monkeypatch):
    import matplotlib.pyplot as plt

    _fonts(monkeypatch)
    kernel = _kernel()
    fig, ax = plt.subplots()
    ax.set_title("growth rate by condition")
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            kernel.layout_issues(fig, "latin")
    finally:
        plt.close(fig)
    assert not [w for w in caught if OURS in str(w.message)]


def test_cjk_text_renders_without_missing_glyphs_when_a_font_exists():
    """End to end with this machine's real fonts, when it has a CJK one."""
    import matplotlib.pyplot as plt

    kernel = _kernel()
    if kernel.cjk_font() is None:
        pytest.skip("no CJK-capable font is installed on this machine")
    kernel.apply_figure_style()
    fig, ax = plt.subplots()
    ax.set_title("各条件下的生长速率")
    ax.set_xlabel("时间 (h)")
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            fig.canvas.draw()
    finally:
        plt.close(fig)
    missing = [w for w in caught if "missing from font" in str(w.message)]
    assert missing == [], [str(w.message) for w in missing[:3]]
