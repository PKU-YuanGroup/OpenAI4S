"""Offline tests for the raman-phase-identification Skill kernel, on synthetic spectra with known answers."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

KERNEL = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "raman-phase-identification"
    / "kernel.py"
)


def _kernel():
    spec = importlib.util.spec_from_file_location(
        "raman_phase_identification_kernel_test", KERNEL
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


K = _kernel()
AX = np.arange(100.0, 1300.0, 1.0)


def lines(peaks, width=6.0):
    y = np.zeros_like(AX)
    for c, h in peaks:
        y += h / (1 + ((AX - c) / width) ** 2)
    return y


MINERALS = {
    f"Mineral{i}": [
        (float(c), float(h))
        for c, h in zip(
            np.random.default_rng(i).uniform(170, 1180, 5),
            np.random.default_rng(100 + i).uniform(0.3, 1.0, 5),
        )
    ]
    for i in range(12)
}


def library(specimens=2, seed=0):
    rng = np.random.default_rng(seed)
    items = []
    for m, pk in MINERALS.items():
        for s in range(specimens):
            jitter = [
                (c + rng.normal(0, 1.5), h * rng.uniform(0.8, 1.2)) for c, h in pk
            ]
            items.append(
                dict(
                    axis=AX,
                    intensity=lines(jitter) + 0.01 * rng.random(AX.size),
                    mineral=m,
                    specimen=f"{m}-S{s}",
                    source=f"{m}_{s}.txt",
                )
            )
    return K.build_library(items)


def measured(peaks, seed=1, background=True):
    rng = np.random.default_rng(seed)
    bg = 2.0 * np.exp(-(AX - 100) / 600) if background else 0.0
    return lines(peaks) + bg + 0.01 * rng.standard_normal(AX.size)


def test_read_spectrum_parses_rruff_headers_and_skips_text():
    text = "##NAMES=Quartz\n##RRUFFID=R040031\nnot data\n200.0, 1.0\n100.0, 2.0\n\n300.0\t3.0\n"
    x, y, meta = K.read_spectrum(text)
    assert meta["NAMES"] == "Quartz" and meta["RRUFFID"] == "R040031"
    assert list(x) == [100.0, 200.0, 300.0] and list(y) == [2.0, 1.0, 3.0]
    assert (
        K.specimen_from_filename("Quartz__R040031-1__Raman__532__0__Processed__x.txt")
        == "R040031"
    )


def test_library_keeps_every_specimen():
    lib = library(specimens=3)
    assert len(lib) == 36 and lib.n_minerals() == 12


def test_single_phase_on_fluorescent_background_and_names_normalised():
    lib = library()
    res = K.identify(AX, measured(MINERALS["Mineral3"]), lib, mode="auto")
    assert K.normalize_name(res["candidates"][0]["mineral"]) == "mineral3"
    assert res["n_phases"] == 1 and "mixture" not in res["flags"]
    assert res["phases"][0]["mineral"] == "Mineral3"
    assert K.normalize_name("Bastnasite-(Ce)") == K.normalize_name("bastnasite-Ce")


def test_exclude_specimens_removes_the_measured_specimen():
    lib = library(specimens=1)
    res = K.identify(
        AX,
        measured(MINERALS["Mineral5"]),
        lib,
        mode="single",
        exclude_specimens=["Mineral5-S0"],
    )
    assert all(c["mineral"] != "Mineral5" for c in res["candidates"])


def test_two_phase_mixture_is_reported_with_fractions():
    lib = library()
    a, b = MINERALS["Mineral1"], MINERALS["Mineral7"]
    y = 0.6 * lines(a) / lines(a).sum() + 0.4 * lines(b) / lines(b).sum()
    res = K.identify(AX, y * 1e3, lib, mode="auto")
    assert res["n_phases"] >= 2 and "mixture" in res["flags"]
    names = {p["mineral"] for p in res["phases"]}
    assert {"Mineral1", "Mineral7"} <= names
    frac = {p["mineral"]: p["fraction"] for p in res["phases"]}
    assert abs(frac["Mineral1"] - 0.6) < 0.1


def test_mixture_mode_reports_max_phases_and_single_mode_one():
    lib = library()
    y = measured(MINERALS["Mineral2"])
    assert K.identify(AX, y, lib, mode="mixture")["n_phases"] == 3
    assert len(K.identify(AX, y, lib, mode="single")["phases"]) == 1


def test_coverage_refusal_and_bad_mode():
    lib = library()
    with pytest.raises(ValueError):
        K.identify(np.arange(150.0, 300.0), np.ones(150), lib)
    with pytest.raises(ValueError):
        K.identify(AX, measured(MINERALS["Mineral2"]), lib, mode="guess")
    with pytest.raises(KeyError):
        K.default_config() and K._cfg({"no_such_key": 1})


def test_narrow_range_flag_and_overlap_normalisation():
    lib = library()
    keep = (AX >= 150) & (AX <= 900)
    pk = [p for p in MINERALS["Mineral4"] if p[0] < 900] or MINERALS["Mineral4"]
    res = K.identify(AX[keep], measured(pk)[keep], lib, mode="single")
    assert "narrow_range" in res["flags"]


def test_peak_evidence_and_phase_score():
    lib = library()
    a, b = MINERALS["Mineral1"], MINERALS["Mineral7"]
    y = 0.6 * lines(a) / lines(a).sum() + 0.4 * lines(b) / lines(b).sum()
    fits = {f["n_phases"]: f for f in K.identify(AX, y * 1e3, lib)["fits"]}
    two = fits[2]
    assert all(p["unique_peaks"] >= 1 for p in two["phases"])
    assert two["min_unique_peaks"] == min(p["unique_peaks"] for p in two["phases"])
    assert len(two["unexplained_peaks"]) <= len(fits[1]["unexplained_peaks"])
    cfg = K.default_config()
    expected = two["gain"] + cfg["peak_weight"] * min(
        two["min_unique_peaks"], cfg["peak_cap"]
    )
    assert abs(K.phase_score(two, cfg) - expected) < 1e-12
    assert K.phase_score(two) > cfg["score_two"]


def test_explained_belongs_to_the_reported_mineral():
    lib = library()
    y = measured(MINERALS["Mineral6"])
    for mode in ("single", "auto"):
        res = K.identify(AX, y, lib, mode=mode)
        assert res["n_phases"] == 1 and res["phases"][0]["mineral"] == "Mineral6"
        feat = K.preprocess(AX, y, lib.config)
        js = [j for j in range(len(lib)) if lib.minerals[j] == "Mineral6"]
        own = K._explained(feat.linear, [lib.L[j] for j in js])[0]
        assert abs(res["explained"] - own) < 0.02


def test_axis_offset_is_estimated_and_flagged():
    lib = library()
    y = measured(MINERALS["Mineral3"])
    assert "axis_offset" not in K.identify(AX, y, lib)["flags"]
    res = K.identify(AX + 5.0, y, lib)
    assert res["axis_offset_cm"] >= 3 and "axis_offset" in res["flags"]
    shifted = K.identify(AX + 5.0, y, lib, mode="single", config={"max_shift_cm": 6})
    assert shifted["candidates"][0]["mineral"] == "Mineral3"


def test_unexplained_strong_peaks_flag_a_missing_phase():
    lib = library()
    extra = [(205.0, 1.0), (620.0, 0.9), (880.0, 0.8), (1120.0, 0.9)]
    y = measured(MINERALS["Mineral2"] + extra)
    res = K.identify(AX, y, lib, mode="single")
    assert (
        len(res["unexplained_strong_peaks"]) >= 3
        and "unexplained_peaks" in res["flags"]
    )
    clean = K.identify(AX, measured(MINERALS["Mineral2"]), lib, mode="single")
    assert "unexplained_peaks" not in clean["flags"]


def test_fit_uses_only_the_measured_range():
    lib = library()
    keep = (AX >= 150) & (AX <= 900)
    pk = [p for p in MINERALS["Mineral8"] if p[0] < 900]
    res = K.identify(AX[keep], measured(pk)[keep], lib, mode="auto")
    # reference bands above 900 cm^-1 must not count as unexplained intensity of the query
    assert res["fits"][0]["explained"] > 0.8
