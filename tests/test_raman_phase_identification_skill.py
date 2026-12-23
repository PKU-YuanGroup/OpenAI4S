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
    assert res["candidates"][0]["score"] > 0.8  # 0.71 without the normalisation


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
    assert shifted["candidates"][0]["score"] > res["candidates"][0]["score"] + 0.05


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


def test_shift_search_also_aligns_the_mixture_fit():
    lib = library()
    pk = MINERALS["Mineral3"] + MINERALS["Mineral7"]
    y = lines(pk)
    plain = K.identify(AX, y, lib, mode="mixture", config={"max_phases": 2})
    moved = K.identify(
        AX + 5.0,
        y,
        lib,
        mode="mixture",
        config={"max_phases": 2, "max_shift_cm": 6},
    )
    assert {p["mineral"] for p in moved["phases"]} == {"Mineral3", "Mineral7"}
    assert moved["explained"] > plain["explained"] - 0.05
    assert moved["axis_offset_cm"] >= 3  # still reported


def test_identify_refuses_settings_that_shaped_the_library():
    lib = library()
    y = lines(MINERALS["Mineral3"])
    for key, value in (("grid_step", 2.0), ("highpass_sigma", 0.0)):
        with pytest.raises(ValueError, match=key):
            K.identify(AX, y, lib, config={key: value})
    # a full copy of the library's own configuration is fine
    K.identify(AX, y, lib, config=dict(lib.config))
    with pytest.raises(ValueError, match="max_phases"):
        K.identify(AX, y, lib, config={"max_phases": 4})


def test_one_rankable_mineral_is_never_a_confident_answer():
    only = dict(axis=AX, intensity=lines(MINERALS["Mineral3"]), mineral="Mineral3")
    lib = K.build_library([only])
    res = K.identify(AX, lines(MINERALS["Mineral5"]), lib, mode="single")
    assert res["margin"] is None and res["confidence"] == "low"
    assert "margin_unavailable" in res["flags"]


@pytest.mark.parametrize("step", [0.5, 1.0, 1.2, 1.5, 2.0, 3.0])
def test_coarse_axes_do_not_invent_peaks(step):
    lib = library()
    ax = np.arange(100.0, 1300.0, step)
    for seed in range(5):
        y = np.interp(ax, AX, lines(MINERALS["Mineral2"]))
        y = y + np.random.default_rng(seed).normal(0, 0.03 * y.max(), ax.size)
        res = K.identify(ax, y, lib, mode="auto")
        assert res["phases"][0]["mineral"] == "Mineral2" and res["n_phases"] == 1
        assert "unexplained_peaks" not in res["flags"]


def test_a_gap_in_the_measured_range_is_not_coverage():
    lib = library()
    y = lines(MINERALS["Mineral4"])
    keep = (AX < 500) | (AX > 800)
    res = K.identify(AX[keep], y[keep], lib, mode="single")
    assert res["coverage"] < 0.8 and "narrow_range" in res["flags"]
    keep = (AX < 300) | (AX > 1000)
    with pytest.raises(ValueError, match="covers less than"):
        K.identify(AX[keep], y[keep], lib)
    # the two sides of a hole lie at different heights on a sloping background
    keep = (AX < 500) | (AX > 600)
    slope = 30 * y.max() * np.exp(-(AX - 100) / 300)
    res = K.identify(AX[keep], (y + slope)[keep], lib, mode="auto")
    assert res["phases"][0]["mineral"] == "Mineral4" and res["n_phases"] == 1
    assert res["candidates"][0]["score"] > 0.8


def test_names_in_other_scripts_stay_distinct():
    names = ["石英", "方解石", "α-quartz", "β-quartz", "quartz"]
    assert len({K.normalize_name(n) for n in names}) == len(names)
    assert K.normalize_name("Väyrynenite") == K.normalize_name("vayrynenite")


def test_read_spectrum_decimal_commas_and_byte_order_mark():
    for sep in (" ", "\t", ";", "; "):
        x, y, _ = K.read_spectrum(f"100,5{sep}12,3\n101,5{sep}13,0\n")
        assert x.tolist() == [100.5, 101.5] and y.tolist() == [12.3, 13.0]
        x, y, _ = K.read_spectrum(f"100,5{sep}12\n101{sep}13,5\n102,5{sep}14\n")
        assert x.tolist() == [100.5, 101.0, 102.5] and y.tolist() == [12.0, 13.5, 14.0]
    with pytest.raises(ValueError, match="mix"):
        K.read_spectrum("100,5\t1.2\n101,5\t1.3\n")
    x, y, _ = K.read_spectrum("200.0, 1.0\n201.0, 2.0\n")
    assert x.tolist() == [200.0, 201.0] and y.tolist() == [1.0, 2.0]
    _, _, meta = K.read_spectrum("\ufeff##NAMES=Quartz\n100, 1\n101, 2\n")
    assert meta["NAMES"] == "Quartz"


def test_names_from_plain_and_structured_file_names():
    assert K.mineral_from_filename("refs/Quartz.txt") == "Quartz"
    assert K.specimen_from_filename("refs/Quartz.txt") == "Quartz"
    assert K.mineral_from_filename("Quartz__a.txt") == "Quartz"
    assert K.specimen_from_filename("Quartz__a.txt") == "a"
    rruff = "Quartz__R040031-3__Raman__532__0__unoriented__Processed.txt"
    assert K.mineral_from_filename(rruff) == "Quartz"
    assert K.specimen_from_filename(rruff) == "R040031"


def test_exclude_specimens_takes_one_id_as_a_string():
    lib = library()
    y = measured(MINERALS["Mineral5"])
    best = K.identify(AX, y, lib, mode="single")["candidates"][0]["specimen"]
    other = {"Mineral5-S0": "Mineral5-S1", "Mineral5-S1": "Mineral5-S0"}[best]
    for exclude in (best, [best], best.lower() + " "):
        res = K.identify(AX, y, lib, mode="single", exclude_specimens=exclude)
        assert res["candidates"][0]["specimen"] == other


def test_shift_search_also_aligns_the_unexplained_peak_check():
    lib = library()
    y = lines(MINERALS["Mineral4"])
    # further off than peak_tol_cm: without the shift no reference peak is near a query peak
    res = K.identify(AX + 10, y, lib, mode="single", config={"max_shift_cm": 12})
    assert res["candidates"][0]["mineral"] == "Mineral4"
    assert "unexplained_peaks" not in res["flags"]


def test_an_unreadable_file_does_not_stop_the_library():
    good = "\n".join(f"{a},{b}" for a, b in zip(AX, lines(MINERALS["Mineral1"])))
    lib = K.build_library(
        [("Bad__x.txt", "100,5 1.2\n101,5 1.3\n"), ("Good__y.txt", good)]
    )
    assert lib.minerals == ["Good"] and lib.skipped == ["Bad__x.txt"]


@pytest.mark.parametrize("level", [0.0, 5.0])
def test_an_empty_or_constant_spectrum_is_refused(level):
    with pytest.raises(ValueError, match="spectrum is empty"):
        K.identify(AX, np.full_like(AX, level), library())


def test_explained_is_the_ranked_mineral_even_when_another_one_fits_better():
    weak = [(300.0, 0.1), (450.0, 0.1), (700.0, 0.1), (850.0, 0.1), (1100.0, 0.1)]
    lib = K.build_library(
        [
            dict(axis=AX, intensity=lines([(580.0, 0.12)] + weak), mineral="Many"),
            dict(axis=AX, intensity=lines([(580.0, 1.0)]), mineral="One"),
        ]
    )
    query = lines([(580.0, 1.0)] + weak)
    res = K.identify(AX, query, lib, mode="auto", config={"max_phases": 1})
    assert res["phases"][0]["mineral"] == "Many"
    assert res["fits"][0]["phases"][0]["mineral"] == "One"
    assert res["explained"] < res["fits"][0]["explained"]
