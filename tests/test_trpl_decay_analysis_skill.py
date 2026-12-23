"""Offline tests for the trpl-decay-analysis skill kernel (synthetic decays with known truth)."""

import importlib.util
import math
import sys
from pathlib import Path
from types import SimpleNamespace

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
    # a profile range far narrower than the interval leaves both ends open: there is no bound to report
    r = K.assess_rate_fit(
        data, "bulk", 5e-5, 1e5, starts=2, n_profile=5, profile_span=0.005
    )
    assert r["profile_ci95"] == [None, None] and r["verdict"] == "not_identified"


def test_an_interval_open_at_one_end_is_one_sided(monkeypatch):
    curves = _design()
    data = [
        K.FilmCurve(c.t_s, s, c.fluence_cm2, c.side)
        for c, s in zip(
            curves, K.simulate_film(dict(k1=2e5, k2=5e-11), curves, "bulk", 5e-5, 1e5)
        )
    ]
    monkeypatch.setattr(K, "_profile_interval", lambda *_: [4e-11, None])
    r = K.assess_rate_fit(
        data, "bulk", 5e-5, 1e5, noise_log_sigma=0.02, starts=1, n_profile=3
    )
    assert r["profile_ci95"] == [4e-11, None] and r["verdict"] == "one_sided"


def test_low_count_interval_is_flagged_uncalibrated():
    d, _ = _decay([10.0], [1.0], peak=1000, bg=2)
    a = K.analyze_decay(d, n_boot=20)
    assert "interval_uncalibrated" in a["flags"]
    assert not a["t_1e"]["isotonic"]["interval_calibrated"]
    d, _ = _decay([10.0], [1.0], peak=50000, bg=2)
    assert "interval_uncalibrated" not in K.analyze_decay(d, n_boot=20)["flags"]


# --- behaviour corrected in review ---

D_CM, ALPHA = 6e-5, 3e5


def _single(tau, peak, pre_ns, bin_ns=2.0, bg=1.0, n=1500, seed=0):
    t = np.arange(n) * bin_ns
    dt = t - pre_ns
    mu = bg + np.where(dt >= 0, peak * np.exp(-np.clip(dt, 0, None) / tau), 0.0)
    return K.Decay(t, np.random.default_rng(seed).poisson(mu).astype(float))


def _bulk_histograms(true, fluences, peak, seed, bin_ns=2.0, n=1000, n_pre=50):
    """TCSPC histograms of the bulk model: every bin holds the PL integrated over the bin."""
    rng = np.random.default_rng(seed)
    t = np.arange(n) * bin_ns
    sub = (np.arange((n - n_pre) * 20) + 0.5) * bin_ns / 20
    for f in fluences:
        c = K.FilmCurve(np.r_[0.0, sub] * 1e-9, None, f)
        pl = K.simulate_film(true, [c], "bulk", D_CM, ALPHA)[0][1:]
        h = pl.reshape(-1, 20).mean(1)
        mu = np.r_[np.zeros(n_pre), peak * h / h[0]] + 1.0
        yield t, rng.poisson(mu).astype(float), f


def _bulk_curves(true, fluences=(1e12, 1e11), noise=0.03, seed=0, n=40, t_end=2e-6):
    rng = np.random.default_rng(seed)
    t = np.r_[0.0, np.geomspace(1e-9, t_end, n)]
    out = []
    for f in fluences:
        c = K.FilmCurve(t, np.ones_like(t), f)
        y = K.simulate_film(true, [c], "bulk", D_CM, ALPHA)[0]
        out.append(K.FilmCurve(t, y * np.exp(noise * rng.standard_normal(len(t))), f))
    return out


# --- scale and time origin of the rate-equation fit ---


def test_noise_in_the_highest_bin_is_not_a_misfit():
    verdicts = []
    for seed in range(8):
        curves = [
            K.log_bin_curve(t, y - 1.0, f)
            for t, y, f in _bulk_histograms(
                dict(k1=2e5, k2=5e-11), (1e12, 1e11), 3000, seed
            )
        ]
        r = K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, starts=1)
        verdicts.append(r["verdict"])
        assert r["value"] == pytest.approx(5e-11, rel=0.05)
    assert verdicts.count("reportable") >= 7


def test_a_fast_first_bin_does_not_bias_k2():
    # k2 n0 = 0.17 / ns: the 2 ns first bin holds 0.73 of PL(0) at the higher fluence
    true = dict(k1=2e5, k2=1e-10)
    curves = [
        K.log_bin_curve(t, y - 1.0, f)
        for t, y, f in _bulk_histograms(true, (1e14, 1e13), 1e5, 1)
    ]
    fit = K.fit_rate_model(curves, "bulk", D_CM, ALPHA, starts=1)
    assert fit["params"]["k2"] == pytest.approx(true["k2"], rel=0.1)


def test_curve_scale_does_not_change_the_fit():
    curves = _bulk_curves(dict(k1=2e5, k2=5e-11))
    scaled = [
        K.FilmCurve(c.t_s, s * c.y, c.fluence_cm2) for c, s in zip(curves, (1.3, 40.0))
    ]
    a = K.fit_rate_model(curves, "bulk", D_CM, ALPHA, starts=1)
    b = K.fit_rate_model(scaled, "bulk", D_CM, ALPHA, starts=1)
    assert b["params"]["k2"] == pytest.approx(a["params"]["k2"], rel=1e-3)
    assert a["n_points"] == 80  # the points at t = 0 carry no information


def test_noise_estimate_follows_noise_that_grows_along_the_decay():
    t = np.geomspace(1e-9, 1e-6, 2000)
    sigma = np.linspace(0.005, 0.1, len(t))
    noise = sigma * np.random.default_rng(0).standard_normal(len(t))
    c = K.FilmCurve(t, np.exp(-t / 2e-7 + noise), 1e12)
    rms = float(np.sqrt(np.mean(noise**2)))
    assert K._noise_log_sigma([c]) == pytest.approx(rms, rel=0.1)


def test_log_bins_start_at_the_rise_and_keep_the_last_sample():
    t = np.arange(400) * 2.0
    y = np.where(t >= 100, np.exp(-(t - 100) / 5000.0), 0.0)
    y[70] = 1.2  # an upward fluctuation 40 ns after the pulse
    c = K.log_bin_curve(t, y, 1e12, noise_floor=0.0, first_ns=2.0)
    assert c.t_s[1] == pytest.approx(2e-9)  # not 2 ns after the fluctuation
    whole = K.log_bin_curve(t, y, 1e12, noise_floor=0.0, first_ns=2.0, n_bins=2)
    assert whole.t_s[1] == pytest.approx(np.mean(t[51:] - 100) * 1e-9)


# --- pre-pulse window ---


def test_a_slow_noisy_decay_does_not_enter_its_own_background():
    d = _single(600.0, 600, pre_ns=20)
    d.counts[40] = 720  # the highest bin is a fluctuation 60 ns after the pulse
    bg = K.background_window(d)
    assert bg["level"] < 5 and bg["n_bins"] <= 10
    assert K.t_one_over_e(d, n_boot=0)["t_1e_ns"] > 300


def test_background_above_the_signal_is_still_found():
    d = _single(20.0, 150, pre_ns=100, bg=400.0)
    assert K.background_window(d)["level"] == pytest.approx(400, abs=15)


def test_trace_that_starts_inside_the_decay():
    y = np.random.default_rng(0).poisson(5000 * np.exp(-np.arange(600) / 2000.0) + 1)
    d = K.Decay(np.arange(600.0), y.astype(float))
    assert not K.background_window(d)["usable"]
    assert K.carryover_check(d)["flags"] == ["incomplete_decay"]
    finished = K.Decay(
        np.arange(600.0),
        np.random.default_rng(0)
        .poisson(5000 * np.exp(-np.arange(600) / 40.0) + 3)
        .astype(float),
    )
    assert K.carryover_check(finished)["flags"] == []


@pytest.mark.parametrize("sigma", [1.0, 3.0, 8.0])
def test_carryover_is_found_behind_a_broad_instrument_response(sigma):
    x = np.arange(-2000.0, 500.0)
    signal = np.zeros_like(x)
    for k in range(6):
        dt = x - 150.0 + 500.0 * k
        on = dt >= 0
        signal[on] += 5000 * (0.7 * np.exp(-dt[on] / 5) + 0.3 * np.exp(-dt[on] / 400))
    g = np.arange(-6 * sigma, 6 * sigma + 1)
    w = np.exp(-0.5 * (g / sigma) ** 2)
    mu = np.convolve(signal, w / w.sum(), mode="same")[x >= 0] + 1
    y = np.random.default_rng(1).poisson(mu).astype(float)
    flags = K.carryover_check(K.Decay(np.arange(500.0), y))["flags"]
    assert "interpulse_carryover" in flags and "high_background" not in flags


# --- t(1/e) interval ---


@pytest.mark.parametrize(
    "tau, calibrated", [(3.0, False), (100.0, True), (1200.0, False)]
)
def test_interval_is_uncalibrated_outside_the_simulated_bin_widths(tau, calibrated):
    d = _single(tau, 40000, pre_ns=100, n=4000)
    assert K.t_one_over_e(d, n_boot=5)["interval_calibrated"] is calibrated
    assert not K.t_one_over_e(d, method="raw", n_boot=5)["interval_calibrated"]


def test_replicates_without_a_crossing_open_the_interval():
    y = np.random.default_rng(1).poisson(300 * np.exp(-np.arange(400) * 2 / 900.0))
    d = K.Decay(np.arange(400) * 2.0, y.astype(float))
    r = K.t_one_over_e(d, background=0.0)
    assert r["n_boot_no_crossing"] > 5
    assert r["ci95_ns"][0] < 800 and r["ci95_ns"][1] == math.inf


# --- tail fit window ---


def test_tail_start_is_never_before_the_requested_one():
    d = _single(50.0, 20000, pre_ns=20, bin_ns=0.4, n=1500)
    i_pk = int(np.argmax(d.counts))
    d.counts[i_pk + 2] = (
        1e6  # 0.8 ns after the peak: would dominate a fit that starts there
    )
    d.counts[i_pk] = 2e6
    r = K.fit_tail(d, 1.0, max_components=1, n_boot=1)
    assert r["tau_int_ns"] == pytest.approx(50.0, rel=0.05)


def test_tail_start_near_the_end_of_the_trace():
    d = _single(10.0, 20000, pre_ns=20, bin_ns=0.5, n=160)  # 60 ns after the peak
    r = K.fit_tail(d, 32.0, max_components=1, n_boot=1)
    assert r["start_sensitivity"][64.0] is None
    assert r["start_sensitivity"][16.0]["tau_int_ns"] == pytest.approx(10, rel=0.1)
    with pytest.raises(ValueError, match="too few"):
        K.fit_tail(d, 70.0, max_components=1, n_boot=1)


# --- reading ---

ROWS = [(0.025 * i, max(0, 1000 - 10 * i)) for i in range(60)]


def _text(fmt, rows=ROWS):
    return "\n".join(fmt(t, c) for t, c in rows)


def _comma(x):
    return f"{x:.3f}".replace(".", ",")


@pytest.mark.parametrize(
    "fmt",
    [
        lambda t, c: f"{_comma(t)}\t{c}",
        lambda t, c: f"{_comma(t)};{c}",
        lambda t, c: f"{_comma(t)} {_comma(c)}",
        lambda t, c: f"{t:.2f}\t{c}",  # 0.00 0.03 0.05: the first step is not the bin width
    ],
)
def test_decimal_commas_and_rounded_times(fmt):
    d = K.read_two_column(_text(fmt))
    assert d.bin_ns == pytest.approx(0.025, rel=0.01)
    assert d.counts[1] == 990 and d.time_ns[-1] == pytest.approx(1.475, abs=0.006)


@pytest.mark.parametrize(
    "text",
    [
        "4096 1\n" + _text(lambda t, c: f"{t:.3f} {c}"),
        _text(lambda t, c: f"{t:.3f}\t{c}", ROWS + ROWS),
        _text(lambda t, c: f"{t:.3f}\t{c + 1000:,}"),
        _text(lambda t, c: f"{_comma(t)},{c}"),
    ],
    ids=["numeric header", "two decays", "thousands separator", "comma twice"],
)
def test_ambiguous_files_are_refused(text):
    with pytest.raises(ValueError, match="evenly spaced|separator"):
        K.read_two_column(text)


def test_header_fields_do_not_run_over_the_line_end():
    rows = _text(lambda t, c: f"{t:.3f}\t{c}")
    d = K.parse_picoquant_dat(
        "Sample :\nSync_Frequency :\n 25 ps\nMeas_BinWidth : 50 ps\n" + rows
    )
    assert d.meta["sample"] is None and d.meta["sync_hz"] is None
    assert "bin_width_mismatch" in K.analyze_decay(d, n_boot=0)["flags"]


def test_header_units_scale_to_the_documented_ones():
    rows = "\n".join(f"{i * 0.05:.2f} {i}" for i in range(20))

    def meta(sync, rate, width):
        head = (
            f"Sync_Frequency : {sync}\nSignal_Rate : {rate}\nMeas_BinWidth : {width}\n"
        )
        return K.parse_picoquant_dat(head + rows).meta

    m = meta("40 MHz", "12.5 kcps", "0.05 ns")
    assert (m["sync_hz"], m["signal_cps"], m["bin_ps"]) == (40e6, 12500.0, 50.0)
    m = meta("40000000", "12500 cps", "50 ps")
    assert (m["sync_hz"], m["signal_cps"], m["bin_ps"]) == (40e6, 12500.0, 50.0)
    # a comma could be a decimal or a thousands separator: unknown rather than a wrong rate
    assert meta("40,5 MHz", "12500", "50")["sync_hz"] is None


def test_missing_rates_are_flagged_and_can_be_given():
    rows = _text(lambda t, c: f"{t:.3f}\t{c}")
    flags = K.analyze_decay(K.read_two_column(rows), n_boot=0)["flags"]
    assert "pileup_unknown" in flags
    d = K.read_two_column(rows, sync_hz=1e5, signal_cps=8e3)
    flags = K.analyze_decay(d, n_boot=0)["flags"]
    assert "pileup" in flags and "pileup_unknown" not in flags


# --- verdict on the rate-equation fit ---


def test_profile_interval_does_not_depend_on_the_scan_width():
    curves = _bulk_curves(dict(k1=2e5, k2=5e-11), noise=0.1)
    kw = dict(noise_log_sigma=0.1, starts=1)
    a = K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, **kw)
    b = K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, profile_span=3.0, **kw)
    assert b["profile_ci95"] == pytest.approx(a["profile_ci95"], rel=0.03)
    # at both ends the chi-square excess is the 95 % quantile of one parameter
    s = max(0.1, a["fit"]["rms_log_resid"])
    ends = K.profile_parameter(
        curves, "bulk", "k2", a["profile_ci95"], D_CM, ALPHA, starts=1
    )
    for p in ends:
        excess = p["rms_log_resid"] ** 2 - a["fit"]["rms_log_resid"] ** 2
        assert a["fit"]["n_points"] * excess / s**2 == pytest.approx(3.84, rel=0.1)


def test_the_recovery_refit_does_not_start_at_the_truth(monkeypatch):
    # a parameter without influence stays where the search starts, and would pass as recovered
    starts, real = [], K._optimize()

    def spy(fun, x0, **kw):
        starts.append(x0)
        return real.least_squares(fun, x0, **kw)

    monkeypatch.setattr(K, "_optimize", lambda: SimpleNamespace(least_squares=spy))
    truth = {k: K.RATE_START[k] for k in ("k1", "k2")}
    K.recovery_test(_bulk_curves(truth), "bulk", truth, D_CM, ALPHA, starts=1)
    assert (np.abs(starts[0] - np.log10(list(truth.values()))) > 0.4).all()


def test_a_profile_that_beats_the_main_fit_restarts_it(monkeypatch):
    curves = _bulk_curves(dict(k1=2e5, k2=5e-11))
    real, calls = K.fit_rate_model, []

    def stuck_first(*args, **kw):
        calls.append(kw)
        if len(calls) == 1:  # a local optimum: k2 four times too large
            kw = dict(kw, fixed={"k2": 2e-10})
        return real(*args, **kw)

    monkeypatch.setattr(K, "fit_rate_model", stuck_first)
    r = K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, starts=1)
    assert r["value"] == pytest.approx(5e-11, rel=0.1)
    assert r["verdict"] == "reportable"
    lo, hi = r["profile_ci95"]
    assert lo < r["value"] < hi


def test_fixed_parameters_are_held_in_every_step():
    curves = _bulk_curves(dict(k1=2e5, k2=5e-11))
    r = K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, starts=1, fixed={"k1": 2e5})
    assert r["verdict"] == "reportable"
    assert r["fit"]["params"]["k1"] == 2e5 and r["recovery"]["ratio"]["k1"] == 1
    assert r["value"] == pytest.approx(5e-11, rel=0.05)
    with pytest.raises(ValueError, match="S_c"):
        K.fit_rate_model(curves, "transport", D_CM, ALPHA, fixed={"S_c": 1.0})
    with pytest.raises(ValueError, match="free parameter"):
        K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, fixed={"k2": 5e-11})


def test_progress_is_printed_per_stage(capsys):
    curves = _bulk_curves(dict(k1=2e5, k2=5e-11))
    K.assess_rate_fit(curves, "bulk", D_CM, ALPHA, starts=1, progress=True)
    out = capsys.readouterr().out
    assert "fit on 60 cells" in out and "95 % interval" in out


def test_traces_that_are_not_raw_counts_are_flagged():
    d = _single(50.0, 20000, pre_ns=100)
    assert "not_raw_counts" not in K.analyze_decay(d, n_boot=0)["flags"]
    for y in (d.counts / d.counts.max(), d.counts - 3):
        other = K.Decay(d.time_ns, y)
        assert "not_raw_counts" in K.analyze_decay(other, n_boot=0)["flags"]


def test_wrong_side_and_wrong_times_are_refused():
    t = np.linspace(0, 1e-6, 20)
    with pytest.raises(ValueError, match="side"):
        K.FilmCurve(t, np.ones(20), 1e12, "front")
    shuffled = K.FilmCurve(t[::-1].copy(), np.exp(-t[::-1] / 2e-7), 1e12)
    with pytest.raises(ValueError, match="increasing"):
        K.fit_rate_model([shuffled], "transport", D_CM, ALPHA, starts=1)


# --- parts of the film model and verdicts that no other test reaches ---


def test_traps_doping_and_the_excited_face_change_the_decay():
    t = np.r_[0.0, np.geomspace(1e-9, 1e-6, 20)]
    base = dict(k1=1e5, k2=5e-11, D=1e-2, S_a=1e4, S_b=1.0)

    def pl(model, side="a", **extra):
        curve = K.FilmCurve(t, None, 1e12, side)
        return K.simulate_film({**base, **extra}, [curve], model, D_CM, ALPHA, 30)[0]

    plain = pl("transport")
    empty = pl("traps", kc=1e3, ke=1e9)  # hardly any carrier stays trapped
    assert empty == pytest.approx(plain, rel=0.01)
    trapped = pl("traps", kc=1e7, ke=1e6)
    assert trapped[12] < 0.8 * plain[12]
    undoped = pl("doped", kc=1e3, ke=1e9, p0=1e12)
    # late in the decay even 1e12 holes per cm3 outnumber the electrons
    assert undoped[:15] == pytest.approx(plain[:15], rel=0.01)
    # equilibrium holes make the radiative decay first order
    assert pl("doped", kc=1e3, ke=1e9, p0=1e18)[-1] < 0.5 * plain[-1]
    # the recombining face is the excited one only for side "a"
    assert plain[8] < 0.9 * pl("transport", side="b")[8]


def test_a_grid_that_cannot_be_refined_is_reported():
    t = np.r_[0.0, np.geomspace(1e-9, 2e-7, 15)]
    curves = [K.FilmCurve(t, None, F) for F in (1e13, 1e12)]
    true = dict(k1=1e5, k2=5e-11, D=0.01, S_a=1e3, S_b=1.0)
    sims = K.simulate_film(true, curves, "transport", D_CM, ALPHA, 60)
    data = [K.FilmCurve(t, s, c.fluence_cm2) for c, s in zip(curves, sims)]
    r = K.assess_rate_fit(
        data,
        "transport",
        D_CM,
        ALPHA,
        noise_log_sigma=0.02,
        ncell=2,
        max_ncell=2,
        starts=1,
        n_profile=3,
        n_refine=0,
        fixed={"k1": 1e5, "S_a": 1e3, "S_b": 1.0},
    )
    assert r["verdict"] == "grid_not_converged"


def test_the_component_limit_is_reported():
    d, _ = _decay([3.0, 30.0], [0.6, 0.4], peak=50000, bg=3, bin_ns=0.25, n=2400)
    assert K.fit_tail(d, 0.5, max_components=1, n_boot=1)["at_component_limit"]
    assert not K.fit_tail(d, 0.5, max_components=3, n_boot=1)["at_component_limit"]
