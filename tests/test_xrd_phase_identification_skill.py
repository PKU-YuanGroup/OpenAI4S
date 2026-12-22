"""Offline contracts for the xrd-phase-identification sidecar.

Synthetic DIF texts and patterns with known answers. No network or RRUFF download is needed. numpy and scipy are
optional science dependencies, so the module is skipped when they are absent.
"""

from __future__ import annotations

import builtins
import importlib.util
import math
import sys
from pathlib import Path

import pytest

from openai4s.skills_loader import SkillLoader

ROOT = Path(__file__).resolve().parents[1]
KERNEL = ROOT / "skills" / "xrd-phase-identification" / "kernel.py"


def test_skill_discovery_and_sidecar_compilation():
    skill = SkillLoader().discover()["xrd-phase-identification"]
    assert skill.read_only and skill.has_kernel
    assert skill.origin == "openai4s"
    assert skill.sidecar_gate() == {"ok": True, "error": None}


def test_sidecar_imports_without_science_packages(monkeypatch):
    """The core runtime is stdlib-only: importing the sidecar must not need numpy/scipy."""
    original = builtins.__import__

    def deny(name, *args, **kwargs):
        if name.split(".")[0] in {"numpy", "scipy"}:
            raise ImportError("science package unavailable in stdlib runtime")
        return original(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", deny)
    spec = importlib.util.spec_from_file_location(
        "xrd_phase_identification_stdlib", KERNEL
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert module.normalize_name("Bastnasite-(Ce)") == "bastnasitece"
    with pytest.raises(ImportError, match="needs numpy"):
        module.make_grid()


np = pytest.importorskip("numpy")
pytest.importorskip("scipy")


def _load():
    spec = importlib.util.spec_from_file_location(
        "xrd_phase_identification_test_kernel", KERNEL
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


xrd = _load()

HEADER = """      {name}
      Synthetic test entry
            X-RAY WAVELENGTH:     {wl}
               2-THETA      INTENSITY    D-SPACING   H   K   L
"""


def dif_text(name, d_list, intensities, wl=1.541838):
    lines = [HEADER.format(name=name, wl=wl)]
    for d, i in zip(d_list, intensities):
        tt = math.degrees(2 * math.asin(wl / (2 * d)))
        lines.append(
            f"                {tt:6.2f}        {i:6.2f}        {d:6.4f}    1   0   0"
        )
    return "\n".join(lines) + "\n"


MINERALS = {
    "Alphaite": ([4.10, 3.20, 2.55, 2.05, 1.71, 1.52], [100, 40, 60, 25, 30, 15]),
    "Betaite": ([5.60, 3.85, 2.95, 2.40, 1.93, 1.62], [70, 100, 35, 50, 20, 30]),
    "Gammaite": ([6.80, 3.40, 2.72, 2.27, 1.84, 1.45], [100, 20, 80, 45, 25, 10]),
}


def library(extra=(), **kw):
    entries = [
        xrd.parse_dif(
            dif_text(n, d, i), source=f"{n}__R00000{k}__Powder__DIF_File__x.txt"
        )
        for k, (n, (d, i)) in enumerate(MINERALS.items())
    ]
    entries += [xrd.parse_dif(t, source=s) for s, t in extra]
    return xrd.build_library(entries, **kw)


def measured(d, intensities, shift=0.08, seed=0, bg=200.0):
    """Synthetic 'measured' pattern: broadened peaks, sloping background, Poisson noise, zero shift."""
    rng = np.random.default_rng(seed)
    x = np.arange(5, 90.0001, 0.01)
    y = bg * np.exp(-x / 40) + 20
    for tt, i in zip(xrd.two_theta_from_d(d), intensities):
        y += 50 * i * np.exp(-0.5 * ((x - tt - shift) / 0.08) ** 2)
    return x, rng.poisson(y).astype(float)


def test_bragg_conversion_matches_hand_value():
    assert xrd.two_theta_from_d([3.0])[0] == pytest.approx(
        math.degrees(2 * math.asin(1.541838 / 6.0)), abs=1e-9
    )
    assert math.isnan(xrd.two_theta_from_d([0.5])[0])  # unreachable at Cu


def test_mo_file_is_rendered_at_the_cu_angle_through_d_spacing():
    e = xrd.parse_dif(
        dif_text("Moite", [3.0], [100], wl=0.70930), source="Moite__R000009__x.txt"
    )
    assert e.wavelength == pytest.approx(0.7093)
    grid = xrd.make_grid()
    peak = grid[np.argmax(xrd.render_reference(e.d, e.intensity, grid))]
    assert peak == pytest.approx(xrd.two_theta_from_d([3.0])[0], abs=0.02)


def test_kalpha_doublet_lines_use_kalpha1_and_legacy_mode_drops_them():
    text = (
        HEADER.format(name="Dubletite", wl=1.540562)
        + "             6.14 /  6.15     1.38 /  0.69      14.3894    -1   0   1\n"
    )
    e = xrd.parse_dif(text)
    assert (
        e.kind == "doublet"
        and e.intensity.tolist() == [1.38]
        and e.d.tolist() == [14.3894]
    )
    assert xrd.parse_dif(text, parse_doublets=False).kind == "empty"


def test_profile_only_file_is_skipped_with_reason():
    prof = "\n".join(f"           {5 + 0.01 * k:.3f}     0.000" for k in range(300))
    lib = library(extra=[("Profileite__R060699-9__x.txt", prof)])
    assert "Profileite__R060699-9__x.txt" in lib.skipped
    assert "profile" in lib.skipped["Profileite__R060699-9__x.txt"]


@pytest.mark.parametrize("name", list(MINERALS))
def test_identifies_each_synthetic_phase_despite_background_noise_and_shift(name):
    lib = library()
    res = xrd.identify(*measured(*MINERALS[name]), lib)
    assert res["candidates"][0]["name"] == name
    assert res["margin"] > 0.1 and "ambiguous" not in res["flags"]


def test_isostructural_pair_is_flagged_ambiguous():
    d, i = MINERALS["Alphaite"]
    twin = dif_text("Alphaite-(Fe)", [x * 1.004 for x in d], i)
    lib = library(extra=[("Alphaite-(Fe)__R000099__x.txt", twin)])
    res = xrd.identify(*measured([x * 1.002 for x in d], i, shift=0.0), lib)
    assert {c["name"] for c in res["candidates"][:2]} == {"Alphaite", "Alphaite-(Fe)"}
    assert "ambiguous" in res["flags"]


def test_exclude_specimens_removes_own_entry():
    lib = library()
    sid = lib.specimen_ids[lib.names.index("Betaite")]
    res = xrd.identify(*measured(*MINERALS["Betaite"]), lib, exclude_specimens=[sid])
    assert "Betaite" not in [c["name"] for c in res["candidates"]]
    assert "low_score" in res["flags"]


def test_names_are_compared_case_and_punctuation_insensitively():
    assert xrd.normalize_name("Bastnasite-(Ce)") == xrd.normalize_name("bastnasite ce")


@pytest.mark.parametrize(
    "x, y, msg",
    [
        (np.linspace(10, 20, 20), np.ones(20), ">= 50"),
        (np.linspace(95, 120, 500), np.ones(500), "overlaps the grid"),
        (np.r_[np.linspace(10, 60, 499), np.nan], np.ones(500), "finite"),
    ],
)
def test_refuses_unusable_patterns(x, y, msg):
    with pytest.raises(ValueError, match=msg):
        xrd.identify(x, y, library())


def test_refuses_empty_library():
    with pytest.raises(ValueError, match="library is empty"):
        xrd.build_library([xrd.parse_dif("      Nothing\n")])


def test_background_needs_scipy_and_says_so(monkeypatch):
    real = builtins.__import__

    def fake(name, *a, **k):
        if name.startswith("scipy"):
            raise ImportError("no scipy")
        return real(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", fake)
    with pytest.raises(ImportError, match="needs scipy"):
        xrd.subtract_background(np.ones(100))


def test_margin_and_ambiguity_do_not_depend_on_top_k():
    d, i = MINERALS["Alphaite"]
    twin = dif_text("Alphaite-(Fe)", d, i)  # exact tie with Alphaite
    lib = library(extra=[("Alphaite-(Fe)__R000099__x.txt", twin)])
    x, y = measured(d, i, shift=0.0)
    one, two = xrd.identify(x, y, lib, top_k=1), xrd.identify(x, y, lib, top_k=2)
    assert len(one["candidates"]) == 1 and one["margin"] == two["margin"] == 0.0
    assert "ambiguous" in one["flags"] and "ambiguous" in two["flags"]


def test_lone_reference_empty_library_and_flat_pattern():
    d, i = MINERALS["Gammaite"]
    lone = xrd.build_library(
        [xrd.parse_dif(dif_text("Gammaite", d, i), source="Gammaite__R000002__x.txt")]
    )
    res = xrd.identify(*measured(d, i), lone)
    assert res["margin"] is None and "margin_unavailable" in res["flags"]
    with pytest.raises(ValueError):
        xrd.identify(*measured(d, i), lone, exclude_specimens=lone.specimen_ids)
    x = np.arange(5, 90.0001, 0.01)
    flat = xrd.identify(x, np.full_like(x, 100.0), library())
    assert flat["candidates"] == [] and flat["flags"] == ["insufficient_signal"]
