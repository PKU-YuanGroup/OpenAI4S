"""Offline tests for the trpl-decay-analysis skill kernel (synthetic decays with known truth)."""

import importlib.util
import math
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

KERNEL = (
    Path(__file__).resolve().parents[1] / "skills" / "trpl-decay-analysis" / "kernel.py"
)


def _kernel():
    spec = importlib.util.spec_from_file_location("trpl_decay_analysis_kernel", KERNEL)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


K = _kernel()


def _decay(
    taus,
    amps,
    peak=5000.0,
    bg=2.0,
    bin_ns=0.5,
    n=2000,
    t0_bin=100,
    seed=0,
    period_ns=None,
):
    """Poisson histogram of a multi-exponential decay starting at bin t0_bin, plus a flat background.
    With period_ns, the tails of earlier pulses are added (inter-pulse carry-over)."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) * bin_ns
    dt = t - t[t0_bin]
    mu = np.full(n, float(bg))
    shifts = [0.0] if period_ns is None else [k * period_ns for k in range(0, 20)]
    for s in shifts:
        d = dt + s
        on = d >= 0
        for a, tau in zip(amps, taus):
            mu[on] += peak * a * np.exp(-d[on] / tau)
    return K.Decay(time_ns=t, counts=rng.poisson(mu).astype(float), meta={}), mu


def test_parse_picoquant_header_and_rows():
    text = "\n".join(
        [
            "Parameters:",
            "  Sample : film_OD0.0",
            "  Exc_Wavelength : 397.7 nm",
            "  Det_Wavelength : 806.0 nm",
            "  Meas_BinWidth : 2000 ps",
            "  Sync_Frequency : 53960 Hz",
            "  Signal_Rate : 1540 cps",
            "",
            "Time[ns]\tcounts",
            *[f"{2.0 * i:.1f}\t{max(0, 1000 - 10 * i)}" for i in range(50)],
        ]
    )
    d = K.parse_picoquant_dat(text)
    assert d.meta["sync_hz"] == 53960 and d.meta["signal_cps"] == 1540
    assert d.meta["sample"].strip() == "film_OD0.0"
    assert d.bin_ns == pytest.approx(2.0)
    assert len(d.counts) == 50
    assert K.pileup_percent(1540, 53960) == pytest.approx(2.854, abs=1e-3)


def test_pileup_flag_and_missing_rates():
    d, _ = _decay([10.0], [1.0])
    d.meta.update(signal_cps=6000, sync_hz=100000)
    assert "pileup" in K.analyze_decay(d, n_boot=10)["flags"]
    with pytest.raises(ValueError):
        K.pileup_percent(0, 1e5)


def test_t_one_over_e_recovers_a_single_exponential():
    d, _ = _decay([10.0], [1.0], peak=20000, bg=5)
    for method in ("isotonic", "raw"):
        r = K.t_one_over_e(d, method=method, n_boot=50)
        assert r["t_1e_ns"] == pytest.approx(10.0, abs=0.8)
        assert r["ci95_ns"][0] <= r["t_1e_ns"] <= r["ci95_ns"][1]


def test_raw_crossing_is_biased_short_at_low_counts_and_isotonic_is_not():
    raw, iso = [], []
    for seed in range(30):
        d, _ = _decay(
            [200.0], [1.0], peak=300, bg=1, bin_ns=2.0, n=1500, t0_bin=50, seed=seed
        )
        raw.append(K.t_one_over_e(d, method="raw", n_boot=0)["t_1e_ns"])
        iso.append(K.t_one_over_e(d, method="isotonic", n_boot=0)["t_1e_ns"])
    assert np.mean(raw) < 0.85 * 200  # noise-triggered early crossing
    assert abs(np.mean(iso) - 200) < 0.15 * 200


def test_background_window_and_unusable_case():
    d, _ = _decay([10.0], [1.0], bg=7.0)
    bg = K.background_window(d)
    assert bg["usable"] and bg["level"] == pytest.approx(7.0, abs=1.5)
    d2, _ = _decay([10.0], [1.0], t0_bin=2)
    assert not K.background_window(d2)["usable"]
    assert "no_prepulse_background" in K.analyze_decay(d2, n_boot=5)["flags"]


def test_carryover_is_distinguished_from_flat_dark_counts():
    # slow component, period shorter than its decay: previous pulses still arriving before the rise
    d, _ = _decay(
        [5.0, 400.0],
        [0.7, 0.3],
        peak=5000,
        bg=1,
        bin_ns=1.0,
        n=500,
        t0_bin=150,
        period_ns=500.0,
    )
    c = K.carryover_check(d)
    assert "interpulse_carryover" in c["flags"]
    # flat dark counts at 5 % of the peak: high background, not carry-over
    d2, _ = _decay([5.0], [1.0], peak=1000, bg=50, bin_ns=1.0, n=500, t0_bin=150)
    c2 = K.carryover_check(d2)
    assert "interpulse_carryover" not in c2["flags"]
    assert "high_background" in c2["flags"]
    # clean decay: no flags
    d3, _ = _decay([5.0], [1.0], peak=5000, bg=1, bin_ns=1.0, n=500, t0_bin=150)
    assert K.carryover_check(d3)["flags"] == []


def test_incomplete_decay_is_flagged():
    d, _ = _decay([2000.0], [1.0], peak=3000, bg=1, bin_ns=1.0, n=600, t0_bin=100)
    assert "incomplete_decay" in K.carryover_check(d)["flags"]


def test_tail_fit_recovers_a_biexponential():
    d, _ = _decay(
        [3.0, 30.0], [0.6, 0.4], peak=50000, bg=3, bin_ns=0.25, n=2400, t0_bin=40
    )
    r = K.fit_tail(d, start_after_peak_ns=0.5, max_components=3, n_boot=5)
    assert r["n_components"] == 2
    assert r["tau_ns"][0] == pytest.approx(3.0, rel=0.1)
    assert r["tau_ns"][1] == pytest.approx(30.0, rel=0.05)
    amp_true = 0.4 * 30 * 30 + 0.6 * 3 * 3
    assert r["tau_int_ns"] == pytest.approx(amp_true / (0.4 * 30 + 0.6 * 3), rel=0.05)
    assert set(r["start_sensitivity"]) == {0.25, 1.0}


def test_integral_over_peak_of_an_exponential_is_its_lifetime():
    d, _ = _decay([20.0], [1.0], peak=20000, bg=2, bin_ns=0.5, n=2000)
    assert K.integral_over_peak(d) == pytest.approx(20.0, rel=0.06)


def test_definition_sensitivity_flag_on_a_low_count_slow_decay():
    # about 150 counts in the peak bin: the definitions disagree by > 10 % in most realisations (82 % over 40 seeds)
    flagged = 0
    for seed in range(20):
        d, _ = _decay(
            [200.0], [1.0], peak=150, bg=1, bin_ns=2.0, n=1500, t0_bin=50, seed=seed
        )
        flagged += "t_1e_definition_sensitive" in K.analyze_decay(d, n_boot=0)["flags"]
    assert flagged >= 12
    d, _ = _decay([10.0], [1.0], peak=50000, bg=2)
    assert "t_1e_definition_sensitive" not in K.analyze_decay(d, n_boot=0)["flags"]


# --- global rate-equation fit -------------------------------------------------------------


def _design(n=40, t_end=2e-6):
    t = np.concatenate([[0.0], np.logspace(-9, np.log10(t_end), n)])
    return [
        K.FilmCurve(t, np.ones_like(t), F, side)
        for F, side in ((1e12, "a"), (1e11, "a"), (1e12, "b"))
    ]


def test_bulk_rate_fit_is_reportable_on_its_own_model():
    curves = _design()
    true = dict(k1=2e5, k2=5e-11)
    rng = np.random.default_rng(3)
    sims = K.simulate_film(true, curves, "bulk", 5e-5, 1e5)
    data = [
        K.FilmCurve(
            c.t_s, s * np.exp(0.03 * rng.standard_normal(len(s))), c.fluence_cm2, c.side
        )
        for c, s in zip(curves, sims)
    ]
    r = K.assess_rate_fit(
        data, "bulk", 5e-5, 1e5, starts=2, n_profile=9, profile_span=0.5
    )
    assert r["verdict"] == "reportable"
    assert r["value"] == pytest.approx(5e-11, rel=0.1)
    lo, hi = r["profile_ci95"]
    assert lo is not None and hi is not None and lo <= 5e-11 <= hi and hi / lo < 3


def test_bulk_model_on_diffusion_data_is_flagged_misspecified():
    curves = _design(n=30, t_end=1e-6)
    true = dict(k1=1e5, k2=5e-11, D=0.05, S_a=1e3, S_b=1.0)
    sims = K.simulate_film(true, curves, "transport", 5e-5, 2e5, ncell=30)
    data = [K.FilmCurve(c.t_s, s, c.fluence_cm2, c.side) for c, s in zip(curves, sims)]
    r = K.assess_rate_fit(
        data, "bulk", 5e-5, 2e5, noise_log_sigma=0.02, starts=2, n_profile=3
    )
    assert r["verdict"] in ("misspecified", "not_identified")
    assert r["residual_over_noise"] > 2


def test_grid_check_detects_a_coarse_grid():
    curves = _design(n=20, t_end=2e-7)
    p = dict(k1=1e5, k2=5e-11, D=0.01, S_a=10.0, S_b=10.0)
    coarse = K.grid_convergence(
        p, curves, "transport", 6e-5, 3e5, ncell=2
    )  # dz * alpha = 9
    fine = K.grid_convergence(
        p, curves, "transport", 6e-5, 3e5, ncell=60
    )  # dz * alpha = 0.3
    assert coarse["dz_alpha"] > 1 > fine["dz_alpha"]
    assert coarse["rms_log_diff"] > 5 * fine["rms_log_diff"]
    assert fine["rms_log_diff"] < 0.02


def test_open_profile_interval_is_not_reportable():
    curves = _design()
    rng = np.random.default_rng(3)
    sims = K.simulate_film(dict(k1=2e5, k2=5e-11), curves, "bulk", 5e-5, 1e5)
    data = [
        K.FilmCurve(
            c.t_s, s * np.exp(0.03 * rng.standard_normal(len(s))), c.fluence_cm2, c.side
        )
        for c, s in zip(curves, sims)
    ]
    # a profile range far narrower than the interval leaves both ends open
    r = K.assess_rate_fit(
        data, "bulk", 5e-5, 1e5, starts=2, n_profile=5, profile_span=0.005
    )
    assert None in r["profile_ci95"] and r["verdict"] == "one_sided"


def test_low_count_interval_is_flagged_uncalibrated():
    d, _ = _decay([10.0], [1.0], peak=1000, bg=2)
    a = K.analyze_decay(d, n_boot=20)
    assert "interval_uncalibrated" in a["flags"]
    assert not a["t_1e"]["isotonic"]["interval_calibrated"]
    d, _ = _decay([10.0], [1.0], peak=50000, bg=2)
    assert "interval_uncalibrated" not in K.analyze_decay(d, n_boot=20)["flags"]
