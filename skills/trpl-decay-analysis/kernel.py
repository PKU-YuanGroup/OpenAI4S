"""Time-resolved photoluminescence (TCSPC) decay analysis helpers for OpenAI4S.

    read decay -> acquisition checks (pile-up, incomplete decay / inter-pulse carry-over)
    -> background from the pre-pulse window -> model-free metrics with uncertainty
    -> optional multi-exponential tail fit (Poisson likelihood, BIC, bootstrap)

    thin films, several fluences / faces -> global 1-D rate-equation fit -> grid convergence,
    known-truth recovery on the same design, profile likelihood -> verdict on k2 / SRVs

Imports are stdlib-only at module level; numpy / scipy are imported at call time so
the skill can be discovered and compile-checked without them.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

PILEUP_WARN_PERCENT = (
    5.0  # TCSPC rule of thumb: detection rate below ~1-5 % of the sync rate
)
# peak signal (counts above background) below which the t(1/e) bootstrap interval under-covers (see t_one_over_e)
CALIBRATED_SIGNAL_COUNTS = 10000.0
# t(1/e) in bins outside which it under-covers at any count level: with fewer, interpolation inside a bin biases the
# value; with more, the highest of many similar bins is a poor time origin
CALIBRATED_BINS = (5.0, 200.0)


def _np():
    try:
        import numpy
    except ImportError as exc:  # pragma: no cover - exercised only without numpy
        raise ImportError(
            "trpl-decay-analysis needs numpy: python -m pip install numpy scipy"
        ) from exc
    return numpy


def _optimize():
    try:
        from scipy import optimize
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "trpl-decay-analysis needs scipy: python -m pip install scipy"
        ) from exc
    return optimize


@dataclass
class Decay:
    """One histogram: bin start times (ns) and counts, plus acquisition metadata."""

    time_ns: Any
    counts: Any
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def bin_ns(self) -> float:
        # the mean step: a single one is wrong when the export rounds the times (25 ps bins as 0.00, 0.03, 0.05)
        t = self.time_ns
        return float((t[-1] - t[0]) / (len(t) - 1)) if len(t) > 1 else float("nan")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

_NUM = r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?"


# header units -> the unit kept in ``meta`` (Hz, counts/s, ps)
_UNITS = {
    **{"khz": 1e3, "mhz": 1e6, "ghz": 1e9},
    **{"kcps": 1e3, "mcps": 1e6},
    **{"ns": 1e3, "us": 1e6},
}


def _header_number(text: str, key: str) -> float | None:
    """The header value, or None when it is missing or holds a comma (decimal or thousands: ambiguous)."""
    m = re.search(
        rf"^[ \t]*{re.escape(key)}[ \t]*:[ \t]*({_NUM})(,?)[ \t]*([A-Za-z]*)",
        text,
        flags=re.MULTILINE,
    )
    if not m or m.group(2):
        return None
    return float(m.group(1)) * _UNITS.get(m.group(3).lower(), 1.0)


def _row(line: str) -> tuple[float, float] | None:
    """Time and counts of one line, or None when it does not start with two numbers. A comma separates the columns
    only when nothing else does; otherwise it is a decimal comma."""
    parts = [p.rstrip(",") for p in re.split(r"[;\s]+", line.strip())]
    parts = [p for p in parts if p]
    if len(parts) < 2:
        parts = line.split(",")
    if len(parts) < 2:
        return None
    a, b = parts[0], parts[1]
    try:
        row = float(a.replace(",", ".")), float(b.replace(",", "."))
    except ValueError:
        return None
    if "," in a + b and ("." in a + b or "," not in a):
        raise ValueError(f"decimal comma or thousands separator? {line.strip()!r}")
    return row


def _check_axis(t) -> None:
    """Every estimator assumes one histogram with equal bins."""
    np = _np()
    step = (t[-1] - t[0]) / (len(t) - 1)
    off = np.abs(t - t[0] - step * np.arange(len(t)))
    if not step > 0 or off.max() > 0.75 * step:
        k = int(np.argmin(np.diff(t))) + 1
        raise ValueError(
            "the times are not evenly spaced (numeric header, several decays in one file, or times rounded to more "
            f"than a bin?); smallest step before number row {k + 1}: {t[k - 1]:g} -> {t[k]:g}"
        )


def parse_picoquant_dat(text: str) -> Decay:
    """Parse a PicoQuant / EasyTau ``.dat`` export (``Parameters:`` header, then
    ``Time[ns]  counts`` rows). Header values kept in ``meta``: sync frequency (Hz),
    signal rate (cps), bin width (ps), excitation and detection wavelengths (nm).
    Decimal commas are read when a tab, space or semicolon separates the columns. ValueError when a comma is
    ambiguous or the times are not one evenly spaced axis."""
    np = _np()
    t, y = [], []
    for line in text.splitlines():
        row = _row(line)
        if row is not None:
            t.append(row[0])
            y.append(row[1])
    if len(t) < 10:
        raise ValueError("no time/count rows found")
    _check_axis(np.asarray(t, float))
    meta = {
        "sync_hz": _header_number(text, "Sync_Frequency"),
        "signal_cps": _header_number(text, "Signal_Rate"),
        "bin_ps": _header_number(text, "Meas_BinWidth"),
        "exc_nm": _header_number(text, "Exc_Wavelength"),
        "det_nm": _header_number(text, "Det_Wavelength"),
        "sample": (
            re.search(r"^[ \t]*Sample[ \t]*:[ \t]*(.+)$", text, flags=re.MULTILINE)
            or [None, None]
        )[1],
    }
    return Decay(time_ns=np.asarray(t, float), counts=np.asarray(y, float), meta=meta)


def read_two_column(
    text: str,
    time_unit: str = "ns",
    sync_hz: float | None = None,
    signal_cps: float | None = None,
) -> Decay:
    """Two numeric columns (time, counts); lines that do not parse are skipped. Give the sync and signal rates for
    the pile-up check (``analyze_decay`` flags ``pileup_unknown`` without them)."""
    d = parse_picoquant_dat(text)
    scale = {"ns": 1.0, "ps": 1e-3, "us": 1e3, "s": 1e9}[time_unit]
    meta = {"sync_hz": sync_hz, "signal_cps": signal_cps}
    return Decay(time_ns=d.time_ns * scale, counts=d.counts, meta=meta)


# ---------------------------------------------------------------------------
# Acquisition checks
# ---------------------------------------------------------------------------


def pileup_percent(signal_cps: float, sync_hz: float) -> float:
    """Detection rate as a percentage of the excitation rate (classic TCSPC pile-up).
    Above ~5 % the histogram is biased towards early photons."""
    if not signal_cps or not sync_hz:
        raise ValueError("signal rate and sync frequency are both required")
    return 100.0 * signal_cps / sync_hz


def _rise_bin(y, base: float, fraction: float = 0.5) -> int:
    """Where the pulse rises through ``fraction`` of its height above ``base``, walking back from the maximum. In a
    slow, noisy decay the maximum itself is a fluctuation that can sit many bins after the pulse. 0 when nothing
    before the maximum is that low."""
    np = _np()
    i_pk = int(np.argmax(y))
    below = np.nonzero(y[:i_pk] < base + fraction * (y[i_pk] - base))[0]
    return int(below[-1]) + 1 if below.size else 0


def background_window(
    decay: Decay, guard_ns: float = 2.0, min_bins: int = 5
) -> dict[str, Any]:
    """Pre-pulse background from the bins before the rise. The window ends ``guard_ns`` plus twice the 10-50 % rise
    time before the 10 % point, so that it also stays clear of a broad instrument response.

    Returns ``level`` (median counts/bin), ``std``, ``n_bins`` and ``usable``
    (False when fewer than ``min_bins`` pre-pulse bins exist)."""
    np = _np()
    y = np.asarray(decay.counts, float)
    base, top = float(np.mean(y[:min_bins])), float(y.max())
    # a maximum within the Poisson noise of the first bins means that the trace starts inside the decay
    i_end = 0
    if top - base > 6 * math.sqrt(max(top, 1.0)):
        foot, half = _rise_bin(y, base, 0.1), _rise_bin(y, base)
        guard = math.ceil(guard_ns / decay.bin_ns)
        i_end = max(0, foot - 2 * (half - foot) - guard)
    pre = y[:i_end]
    if pre.size < min_bins:
        return {
            "level": float("nan"),
            "std": float("nan"),
            "n_bins": int(pre.size),
            "usable": False,
        }
    return {
        "level": float(np.median(pre)),
        "std": float(np.std(pre)),
        "n_bins": int(pre.size),
        "usable": True,
    }


def carryover_check(
    decay: Decay,
    background: dict[str, Any] | None = None,
    tail_fraction: float = 0.1,
    high_ratio: float = 0.02,
) -> dict[str, Any]:
    """Does the decay finish inside the window, and is the pre-pulse level clean?

    - ``interpulse_carryover``: the pre-pulse window is still *decaying* (first third
      above the last third by more than 3 Poisson sigma). Emission from the previous
      pulse is arriving, i.e. the repetition period is too short for the slowest
      component. Lifetimes and amplitudes are then biased; lower the repetition rate
      or model the periodic sum.
    - ``high_background``: a flat pre-pulse level above ``high_ratio`` x peak. Dark
      counts or ambient light rather than carry-over; it is subtracted, but it limits
      the dynamic range.
    - ``incomplete_decay``: the end of the window is still clearly above the
      pre-pulse level, so the decay is cut off by the window. Without a pre-pulse
      level: the signal is above ``high_ratio`` x peak and still falling there.
    """
    np = _np()
    y = np.asarray(decay.counts, float)
    bg = background or background_window(decay)
    pk = float(y.max())
    flags: list[str] = []
    out: dict[str, Any] = {
        "prepulse_over_peak": float("nan"),
        "prepulse_drop_sigma": float("nan"),
        "tail_over_peak": float("nan"),
        "flags": flags,
    }
    n_tail = max(5, int(len(y) * tail_fraction))
    tail = float(np.median(y[-n_tail:]))
    out["tail_over_peak"] = tail / pk if pk > 0 else float("nan")
    if pk <= 0:
        return out
    if not bg["usable"]:
        before, end = float(y[-2 * n_tail : -n_tail].mean()), float(y[-n_tail:].mean())
        falling = before - end > 3 * math.sqrt(max(before + end, 1.0) / n_tail)
        if falling and tail > high_ratio * pk:
            flags.append("incomplete_decay")
        return out
    pre = y[: bg["n_bins"]]
    third = max(1, pre.size // 3)
    first, last = pre[:third], pre[-third:]
    drop = float(first.mean() - last.mean())
    sigma = math.sqrt(
        max(first.mean(), 1.0) / first.size + max(last.mean(), 1.0) / last.size
    )
    out["prepulse_over_peak"] = bg["level"] / pk
    out["prepulse_drop_sigma"] = drop / sigma
    if drop > 3 * sigma:
        flags.append("interpulse_carryover")
    elif bg["level"] / pk > high_ratio:
        flags.append("high_background")
    if tail - bg["level"] > 3 * max(bg["std"], math.sqrt(max(bg["level"], 1.0))):
        flags.append("incomplete_decay")
    return out


# ---------------------------------------------------------------------------
# Model-free metrics
# ---------------------------------------------------------------------------


def _isotonic_decreasing(y):
    """Pool-adjacent-violators fit of a non-increasing sequence (no tuning parameter)."""
    np = _np()
    vals, wts, lens = [], [], []
    for v in np.asarray(y, float):
        vals.append(v)
        wts.append(1.0)
        lens.append(1)
        while len(vals) > 1 and vals[-2] < vals[-1]:
            w = wts[-2] + wts[-1]
            vals[-2] = (vals[-2] * wts[-2] + vals[-1] * wts[-1]) / w
            wts[-2] = w
            lens[-2] += lens[-1]
            vals.pop()
            wts.pop()
            lens.pop()
    return np.repeat(vals, lens)


def _crossing(t, y, level):
    """Linear-interpolated first time where y drops below level (nan if never)."""
    np = _np()
    below = np.nonzero(y < level)[0]
    if below.size == 0:
        return float("nan")
    j = int(below[0])
    if j == 0:
        return float(t[0])
    y0, y1 = y[j - 1], y[j]
    return (
        float(t[j - 1] + (y0 - level) / (y0 - y1) * (t[j] - t[j - 1]))
        if y0 != y1
        else float(t[j])
    )


def _t_1e_once(t, y, method, smooth_bins):
    np = _np()
    i_pk = int(np.argmax(y))
    tt, yy = t[i_pk:] - t[i_pk], y[i_pk:]
    if method == "raw":
        return _crossing(tt, yy, yy[0] / math.e)
    if method == "boxcar":
        k = max(1, int(smooth_bins))
        ys = np.convolve(y, np.ones(k) / k, mode="same")
        i_pk = int(np.argmax(ys))
        return _crossing(t[i_pk:] - t[i_pk], ys[i_pk:], ys[i_pk] / math.e)
    if method == "isotonic":
        # peak height from the isotonic fit, i.e. the mean of the leading pooled block
        iso = _isotonic_decreasing(yy)
        return _crossing(tt, iso, iso[0] / math.e)
    raise ValueError(f"unknown method {method!r}")


def t_one_over_e(
    decay: Decay,
    background: float | None = None,
    method: str = "isotonic",
    smooth_bins: int = 5,
    n_boot: int = 200,
    seed: int = 0,
) -> dict[str, Any]:
    """Time from the peak until the background-subtracted signal first falls to 1/e.

    The value depends on its definition, so the definition is part of the result:
    - ``raw``: first crossing on the unsmoothed histogram, peak = single maximum bin.
      Noise-dominated and biased short at low counts (the peak bin is inflated by
      upward noise and the first downward fluctuation triggers the crossing).
    - ``boxcar``: the same on a ``smooth_bins`` moving average.
    - ``isotonic`` (default): monotone non-increasing regression of the decay from the
      peak; no tuning parameter.
    A Poisson bootstrap of the counts gives a 95 % interval for every method. The interval is only calibrated at
    high counts: on simulated single exponentials (200 ns, 2 ns bins, background 1 count/bin, 100 traces) the
    isotonic 95 % interval contained the true value in 11 / 67 / 87 / 94 % of traces at a peak signal of
    150 / 1000 / 3000 / 10000 counts above background, and the estimate was biased short at low counts.
    ``interval_calibrated`` is False for the other methods, below ``CALIBRATED_SIGNAL_COUNTS`` and when t(1/e) is
    outside ``CALIBRATED_BINS`` bins. The upper end is inf when more than 2.5 % of the replicates never fall to 1/e
    inside the window (``n_boot_no_crossing``)."""
    np = _np()
    t = np.asarray(decay.time_ns, float)
    y = np.asarray(decay.counts, float)
    bg = background if background is not None else background_window(decay)["level"]
    bg = 0.0 if bg is None or not np.isfinite(bg) else float(bg)
    value = _t_1e_once(t, y - bg, method, smooth_bins)
    rng = np.random.default_rng(seed)
    boots = np.asarray(
        [
            _t_1e_once(t, rng.poisson(np.clip(y, 0, None)) - bg, method, smooth_bins)
            for _ in range(n_boot)
        ]
    )
    no_crossing = ~np.isfinite(boots)
    ci = [float("nan")] * 2
    if boots.size and not no_crossing.all():
        # a replicate without a crossing is one with a long t(1/e): leaving it out would pull the interval short
        big = np.where(no_crossing, 1e300, boots)
        ci = [float(q) for q in np.percentile(big, [2.5, 97.5])]
        ci = [q if q <= t[-1] - t[0] else float("inf") for q in ci]
    return {
        "t_1e_ns": value,
        "ci95_ns": ci,
        "method": method,
        "background": bg,
        "peak_counts": float(y.max()),
        "peak_signal_counts": float(y.max() - bg),
        "interval_calibrated": bool(
            method
            == "isotonic"  # the raw first crossing covers 27 of 100 at 10 000 counts and 200 bins
            and y.max() - bg >= CALIBRATED_SIGNAL_COUNTS
            and CALIBRATED_BINS[0] <= value / decay.bin_ns <= CALIBRATED_BINS[1]
        ),
        "n_boot_no_crossing": int(no_crossing.sum()),
        "bin_ns": decay.bin_ns,
    }


def integral_over_peak(decay: Decay, background: float | None = None) -> float:
    """Background-subtracted area after the peak divided by the (isotonic) peak height, in ns."""
    np = _np()
    y = np.asarray(decay.counts, float)
    bg = background if background is not None else background_window(decay)["level"]
    bg = 0.0 if bg is None or not np.isfinite(bg) else float(bg)
    i_pk = int(np.argmax(y))
    yy = y[i_pk:] - bg
    pk = _isotonic_decreasing(yy)[0]
    return float(yy.sum() * decay.bin_ns / pk)


# ---------------------------------------------------------------------------
# Multi-exponential tail fit
# ---------------------------------------------------------------------------


def _model(theta, t, n):
    np = _np()
    a, tau, b = np.exp(theta[:n]), np.exp(theta[n : 2 * n]), np.exp(theta[-1])
    return (a[None, :] * np.exp(-t[:, None] / tau[None, :])).sum(1) + b


def _nll(theta, t, y, n):
    np = _np()
    mu = _model(theta, t, n)
    return float(np.sum(mu - y * np.log(mu)))


def _fit_n(t, y, n, prev, tau_bounds):
    np = _np()
    minimize = _optimize().minimize
    b0 = max(float(np.mean(y[-max(5, len(y) // 20) :])), 0.1)
    lo, hi = tau_bounds
    starts = []
    for f in (0.02, 0.1, 0.5):
        taus = np.geomspace(max(lo * 2, f * (t[-1] - t[0]) / 50), f * (t[-1] - t[0]), n)
        starts.append(
            np.r_[np.log(np.full(n, max(y[0] - b0, 1) / n)), np.log(taus), np.log(b0)]
        )
    if prev is not None:
        m = n - 1
        for new_tau in np.geomspace(lo * 3, hi / 3, 4):
            starts.append(
                np.r_[
                    prev[:m],
                    np.log(0.3 * np.exp(prev[:m]).sum()),
                    prev[m : 2 * m],
                    np.log(new_tau),
                    prev[-1],
                ]
            )
    bounds = [(-10, 20)] * n + [(math.log(lo), math.log(hi))] * n + [(-10, 15)]
    best = None
    for s in starts:
        r = minimize(_nll, s, args=(t, y, n), method="L-BFGS-B", bounds=bounds)
        if best is None or r.fun < best.fun:
            best = r
    return best


def _summ(theta, n):
    np = _np()
    a, tau = np.exp(theta[:n]), np.exp(theta[n : 2 * n])
    o = np.argsort(tau)
    a, tau = a[o], tau[o]
    return {
        "tau_ns": tau.tolist(),
        "amp_frac": (a / a.sum()).tolist(),
        "tau_amp_ns": float((a * tau).sum() / a.sum()),
        "tau_int_ns": float((a * tau**2).sum() / (a * tau).sum()),
        "background_per_bin": float(np.exp(theta[-1])),
    }


def fit_tail(
    decay: Decay,
    start_after_peak_ns: float,
    max_components: int = 4,
    dbic: float = 10.0,
    tau_bounds_ns: tuple[float, float] | None = None,
    n_boot: int = 40,
    seed: int = 0,
) -> dict[str, Any]:
    """Tail fit y = sum a_i exp(-t/tau_i) + b from ``start_after_peak_ns`` after the peak.

    Poisson maximum likelihood on raw counts, n = 1..max_components, a component is
    added while BIC improves by more than ``dbic``. Without an instrument response
    the start must be after the IRF has decayed; report the start and how the
    averages move when it changes (``start_sensitivity``; None for a start that leaves too
    few bins to fit). A decay that keeps adding
    components (n = max) has reached the fitting limit (``at_component_limit``): this does not by itself
    show non-exponential kinetics; report the averages, not the individual tau_i."""
    np = _np()
    minimize = _optimize().minimize
    t_all = np.asarray(decay.time_ns, float)
    y_all = np.asarray(decay.counts, float)
    lo = tau_bounds_ns[0] if tau_bounds_ns else decay.bin_ns / 2
    hi = tau_bounds_ns[1] if tau_bounds_ns else 10 * (t_all[-1] - t_all[0])

    def window(start):
        i_pk = int(np.argmax(y_all))
        # never earlier than requested; the tolerance absorbs rounding in the times
        s = i_pk + math.ceil(start / decay.bin_ns - 1e-6)
        return t_all[s:] - t_all[min(s, len(t_all) - 1)], y_all[s:]

    t, y = window(start_after_peak_ns)
    if len(y) < 3 * (2 * max_components + 1):
        raise ValueError(
            f"only {len(y)} bins are left {start_after_peak_ns:g} ns after the peak: too few for a tail fit"
        )
    fits, prev = {}, None
    for n in range(1, max_components + 1):
        r = _fit_n(t, y, n, prev, (lo, hi))
        fits[n] = {"theta": r.x, "bic": 2 * r.fun + (2 * n + 1) * math.log(len(y))}
        prev = r.x
    sel = 1
    for n in range(2, max_components + 1):
        if fits[sel]["bic"] - fits[n]["bic"] > dbic:
            sel = n
        else:
            break
    th = fits[sel]["theta"]
    out = _summ(th, sel)
    mu = _model(th, t, sel)
    k = 2 * sel + 1
    dev = 2 * np.sum(
        np.where(y > 0, y * np.log(np.where(y > 0, y, 1) / mu), 0) - (y - mu)
    )
    out.update(
        n_components=sel,
        start_after_peak_ns=start_after_peak_ns,
        deviance_per_dof=float(dev / (len(y) - k)),
        bic={n: float(f["bic"]) for n, f in fits.items()},
        at_component_limit=(sel == max_components),
    )
    rng = np.random.default_rng(seed)
    bounds = [(-10, 20)] * sel + [(math.log(lo), math.log(hi))] * sel + [(-10, 15)]
    boots = [
        _summ(
            minimize(
                _nll,
                th,
                args=(t, rng.poisson(mu), sel),
                method="L-BFGS-B",
                bounds=bounds,
            ).x,
            sel,
        )
        for _ in range(n_boot)
    ]
    out["tau_amp_ns_err"] = float(np.std([b["tau_amp_ns"] for b in boots]))
    out["tau_int_ns_err"] = float(np.std([b["tau_int_ns"] for b in boots]))
    out["tau_ns_err"] = np.std([b["tau_ns"] for b in boots], axis=0).tolist()
    sens = {}
    for s in (start_after_peak_ns / 2, start_after_peak_ns * 2):
        ts, ys = window(s)
        if len(ys) < 3 * k:
            sens[s] = None
            continue
        sens[s] = {
            k2: v
            for k2, v in _summ(_fit_n(ts, ys, sel, None, (lo, hi)).x, sel).items()
            if k2.startswith("tau_")
        }
    out["start_sensitivity"] = sens
    return out


# ---------------------------------------------------------------------------
# One call
# ---------------------------------------------------------------------------


def analyze_decay(
    decay: Decay, fit_start_ns: float | None = None, n_boot: int = 200, seed: int = 0
) -> dict[str, Any]:
    """Checks plus model-free metrics, and a tail fit when ``fit_start_ns`` is given. The counts must be raw: all
    intervals, flags and the tail fit use Poisson statistics (``not_raw_counts`` marks fractional or negative ones).
    """
    np = _np()
    bg = background_window(decay)
    flags = []
    y = np.asarray(decay.counts, float)
    if (y < 0).any() or (y != np.round(y)).any():
        flags.append("not_raw_counts")
    pile = None
    if decay.meta.get("signal_cps") and decay.meta.get("sync_hz"):
        pile = pileup_percent(decay.meta["signal_cps"], decay.meta["sync_hz"])
        if pile > PILEUP_WARN_PERCENT:
            flags.append("pileup")
    else:
        flags.append("pileup_unknown")
    carry = carryover_check(decay, bg)
    flags += carry["flags"]
    if not bg["usable"]:
        flags.append("no_prepulse_background")
    bin_ps = decay.meta.get("bin_ps")
    if bin_ps and abs(1000 * decay.bin_ns / bin_ps - 1) > 0.01:
        flags.append("bin_width_mismatch")  # time axis against the file header
    metrics = {
        m: t_one_over_e(
            decay,
            bg["level"] if bg["usable"] else 0.0,
            method=m,
            n_boot=n_boot,
            seed=seed,
        )
        for m in ("isotonic", "raw")
    }
    iso, raw = metrics["isotonic"]["t_1e_ns"], metrics["raw"]["t_1e_ns"]
    if (
        iso > 0 and abs(raw - iso) / iso > 0.1
    ):  # the two definitions disagree by more than 10 %
        flags.append("t_1e_definition_sensitive")
    if not metrics["isotonic"]["interval_calibrated"]:
        flags.append("interval_uncalibrated")
    result = {
        "background": bg,
        "pileup_percent": pile,
        "carryover": carry,
        "t_1e": metrics,
        "integral_over_peak_ns": integral_over_peak(
            decay, bg["level"] if bg["usable"] else 0.0
        ),
        "flags": flags,
    }
    if fit_start_ns is not None:
        result["tail_fit"] = fit_tail(decay, fit_start_ns, seed=seed)
    return result


# ---------------------------------------------------------------------------
# Global rate-equation fit across fluences / excitation sides (thin films)
# ---------------------------------------------------------------------------
#
# 1-D film of thickness d along z (z = 0: face "a", z = d: face "b"), Beer-Lambert
# generation from the excited face, carriers n (= p for an undoped film), optional shallow
# trap nt and equilibrium holes p0:
#   dn/dt  = D d2n/dz2 - k1 n - k2 n p - kc n + ke nt,   p = n + nt + p0
#   dnt/dt = kc n - ke nt,   D dn/dz = S_a n at z = 0,   -D dn/dz = S_b n at z = d
#   PL(t)  = integral k2 n p dz, normalised to t = 0
# A histogram does not record PL(0): its first bin averages over the bin width and the highest bin carries its own
# noise. The fit therefore gives every curve a free scale and leaves out the point at t = 0.
# Models: "bulk" (uniform n0, k1 k2; analytic), "transport" (+ D, S_a, S_b), "traps" (+ kc, ke),
# "doped" (+ p0). Units: cm, s, cm-3. Residual = log(model) - log(data) on the given points.
#
# A fitted k2 is only reportable when (1) the same design recovers known parameters, (2) the
# spatial grid is converged (dz << 1/alpha) and (3) the fit residual on the data is at the
# noise level. ``assess_rate_fit`` runs all three; a published value from a different model or
# grid is not a check.

RATE_PARAMS = {
    "bulk": ["k1", "k2"],
    "transport": ["k1", "k2", "D", "S_a", "S_b"],
    "traps": ["k1", "k2", "D", "S_a", "S_b", "kc", "ke"],
    "doped": ["k1", "k2", "D", "S_a", "S_b", "kc", "ke", "p0"],
}
RATE_BOUNDS = {
    "k1": (1e2, 1e8),
    "k2": (1e-12, 1e-8),
    "D": (1e-5, 1.0),
    "S_a": (1e-2, 1e5),
    "S_b": (1e-2, 1e5),
    "kc": (1e3, 1e9),
    "ke": (1e3, 1e9),
    "p0": (1e12, 1e18),
}
RATE_START = {
    "k1": 1e5,
    "k2": 1e-10,
    "D": 1e-2,
    "S_a": 10.0,
    "S_b": 10.0,
    "kc": 1e6,
    "ke": 1e6,
    "p0": 1e15,
}


@dataclass
class FilmCurve:
    """One PL transient of a film: times (s, first point = t0), PL in any unit (the fit has a free scale per curve),
    absorbed photon fluence (cm-2) and the excited face ("a" or "b")."""

    t_s: Any
    y: Any
    fluence_cm2: float
    side: str = "a"
    name: str = ""

    def __post_init__(self) -> None:
        if self.side not in ("a", "b"):
            raise ValueError(f'side must be "a" or "b", not {self.side!r}')


def log_bin_curve(
    time_ns,
    y,
    fluence_cm2: float,
    side: str = "a",
    n_bins: int = 120,
    first_ns: float | None = None,
    t_max_ns: float | None = None,
    noise_floor: float = 3.0,
    name: str = "",
) -> FilmCurve:
    """Cut at the rise (t0 = half height), normalise to the maximum, average into log-spaced bins and stop at
    ``noise_floor`` x the std of the last 10 % of the trace (a background-subtracted trace is assumed). The bins start
    ``first_ns`` after t0, by default where the trace reaches 90 % of the maximum (the rising edge is skipped).
    """
    np = _np()
    t = np.asarray(time_ns, float)
    y = np.asarray(y, float)
    i0 = _rise_bin(y, 0.0)
    t = t[i0:] - t[i0]
    y = y[i0:] / y.max()
    noise = float(np.std(y[-max(10, len(y) // 10) :]))
    step = float(t[max(1, int(np.argmax(y >= 0.9)))]) if first_ns is None else first_ns
    end = t[-1] if t_max_ns is None else min(t_max_ns, t[-1])
    edges = np.geomspace(step, end, n_bins)  # exact end points
    edges[-1] *= 1 + 1e-9  # the last sample belongs to the last bin
    tb, yb = [0.0], [float(y[0])]
    for lo, hi in zip(edges[:-1], edges[1:]):
        m = (t >= lo) & (t < hi)
        if not m.any():
            continue
        v = float(y[m].mean())
        if v <= noise_floor * noise:
            break
        tb.append(float(t[m].mean()))
        yb.append(v)
    return FilmCurve(np.asarray(tb) * 1e-9, np.asarray(yb), fluence_cm2, side, name)


class _Film:
    def __init__(self, thickness_cm: float, alpha_cm: float, ncell: int):
        from scipy.sparse import bmat, diags, identity

        np = _np()
        self.d, self.alpha, self.N = thickness_cm, alpha_cm, ncell
        self.dz = thickness_cm / ncell
        self.zc = (np.arange(ncell) + 0.5) * self.dz
        lap = diags(
            [np.ones(ncell - 1), -2 * np.ones(ncell), np.ones(ncell - 1)], [-1, 0, 1]
        ).tolil()
        lap[0, 0] = -1
        lap[-1, -1] = -1
        self.lap = (lap / self.dz**2).tocsr()
        self.e0 = np.zeros(ncell)
        self.e0[0] = 1
        self.eN = np.zeros(ncell)
        self.eN[-1] = 1
        self._diags, self._bmat, self._identity = diags, bmat, identity

    def simulate(self, p: dict, c: FilmCurve, model: str):
        np = _np()
        from scipy.integrate import solve_ivp

        t = np.asarray(c.t_s, float)
        k1, k2 = p["k1"], p["k2"]
        if model == "bulk":
            n0 = c.fluence_cm2 / self.d
            n = k1 * n0 * np.exp(-k1 * t) / (k1 + k2 * n0 * (1 - np.exp(-k1 * t)))
            return (n / n0) ** 2
        diags, bmat, N = self._diags, self._bmat, self.N
        D, Sa, Sb = p["D"], p["S_a"], p["S_b"]
        kc, ke = (p["kc"], p["ke"]) if model in ("traps", "doped") else (0.0, 0.0)
        p0 = p["p0"] if model == "doped" else 0.0
        zl = self.zc if c.side == "a" else self.d - self.zc
        g = np.exp(-self.alpha * zl)
        n0 = c.fluence_cm2 * g / (g.sum() * self.dz)
        A = D * self.lap - diags(Sa / self.dz * self.e0 + Sb / self.dz * self.eN)

        def rhs(_, u):
            n, nt = u[:N], u[N:]
            pp = n + nt + p0
            return np.concatenate(
                [A @ n - k2 * n * pp - (k1 + kc) * n + ke * nt, kc * n - ke * nt]
            )

        def jac(_, u):
            n, nt = u[:N], u[N:]
            pp = n + nt + p0
            return bmat(
                [
                    [A - diags(k2 * (pp + n) + k1 + kc), diags(-k2 * n + ke)],
                    [diags(np.full(N, kc)), diags(np.full(N, -ke))],
                ]
            ).tocsc()

        sol = solve_ivp(
            rhs,
            (0.0, t[-1]),
            np.concatenate([n0, np.zeros(N)]),
            method="BDF",
            t_eval=t,
            jac=jac,
            rtol=1e-6,
            atol=max(1.0, 1e-9 * n0.max()),
        )
        if not sol.success or sol.y.shape[1] != len(t):
            raise RuntimeError(sol.message)
        n, nt = sol.y[:N], sol.y[N:]
        pl = (k2 * n * (n + nt + p0)).sum(0)
        return pl / pl[0]


def simulate_film(
    params: dict,
    curves: list[FilmCurve],
    model: str,
    thickness_cm: float,
    alpha_cm: float,
    ncell: int = 60,
) -> list:
    """Model PL transients (normalised) at the curves' times, fluences and sides."""
    f = _Film(thickness_cm, alpha_cm, ncell)
    return [f.simulate(params, c, model) for c in curves]


def fit_rate_model(
    curves: list[FilmCurve],
    model: str,
    thickness_cm: float,
    alpha_cm: float,
    fixed: dict | None = None,
    ncell: int = 60,
    starts: int = 4,
    seed: int = 0,
    bounds: dict | None = None,
    start: dict | None = None,
) -> dict[str, Any]:
    """Global least-squares fit in log10 parameter space, all curves sharing every parameter and each with a free
    scale. Multi-start, the first from ``start`` (default ``RATE_START``), the others random; returns best parameters,
    a Gauss-Newton 95 % interval (a local, optimistic estimate - use the profile), rms of the log residual and the
    spread of the starts."""
    np = _np()
    least_squares = _optimize().least_squares
    fixed = dict(fixed or {})
    unknown = (set(fixed) | set(bounds or {})) - set(RATE_PARAMS[model])
    if unknown:
        raise ValueError(f"not parameters of the {model!r} model: {sorted(unknown)}")
    B = dict(RATE_BOUNDS, **(bounds or {}))
    first = dict(RATE_START, **(start or {}))
    names = [k for k in RATE_PARAMS[model] if k not in fixed]
    lo = np.log10([B[k][0] for k in names])
    hi = np.log10([B[k][1] for k in names])
    film = _Film(thickness_cm, alpha_cm, ncell)
    data = []
    for c in curves:
        t = np.asarray(c.t_s, float)
        if len(t) < 3 or t[0] < 0 or not (np.diff(t) > 0).all():
            raise ValueError(
                f"curve {c.name!r}: needs at least 3 increasing times >= 0"
            )
        after_t0 = t > 0
        y = np.asarray(c.y, float)[after_t0]
        data.append((c, after_t0, np.log(np.clip(y, 1e-6 * y.max(), None))))

    def resid(lx):
        p = dict(zip(names, 10**lx))
        p.update(fixed)
        out = []
        for c, after_t0, log_y in data:
            try:
                m = film.simulate(p, c, model)[after_t0]
            except RuntimeError:  # the solver gave up on these parameters
                out.append(np.full(len(log_y), 27.6))
                continue
            d = np.log(np.clip(m, 1e-12, None)) - log_y
            out.append(d - d.mean())  # the free scale
        return np.concatenate(out)

    rng = np.random.default_rng(seed)
    best, runs = None, []
    for s in range(starts):
        x0 = (
            np.clip(np.log10([first[k] for k in names]), lo, hi)
            if s == 0
            else lo + (hi - lo) * rng.uniform(0.15, 0.85, len(names))
        )
        if not names:  # everything is fixed: nothing to optimise
            f = resid(x0)
            jac = np.zeros((len(f), 0))
            best = SimpleNamespace(x=x0, fun=f, cost=0.5 * float(f @ f), jac=jac)
            break
        r = least_squares(resid, x0, bounds=(lo, hi), diff_step=1e-3, max_nfev=400)
        runs.append(
            {
                "rms": float(np.sqrt(np.mean(r.fun**2))),
                "params": {k: float(10**v) for k, v in zip(names, r.x)},
            }
        )
        if best is None or r.cost < best.cost:
            best = r
    dof = max(1, len(best.fun) - len(names) - len(curves))  # one scale per curve
    s2 = 2 * best.cost / dof
    try:
        se = np.sqrt(
            np.clip(np.diag(np.linalg.pinv(best.jac.T @ best.jac) * s2), 0, None)
        )
    except Exception:
        se = np.full(len(names), np.nan)
    at_bound = [
        k for k, v, a, b in zip(names, best.x, lo, hi) if min(v - a, b - v) < 0.02
    ]
    params = {k: float(10**v) for k, v in zip(names, best.x)}
    params.update(fixed)
    return {
        "model": model,
        "params": params,
        "ci95_local": {
            k: [
                float(10 ** max(v - 1.96 * e, -300)),
                float(10 ** min(v + 1.96 * e, 300)),
            ]
            for k, v, e in zip(
                names, best.x, np.nan_to_num(se, nan=300.0, posinf=300.0)
            )
        },
        "rms_log_resid": float(np.sqrt(np.mean(best.fun**2))),
        "n_points": int(len(best.fun)),
        "at_bound": at_bound,
        "fixed": fixed,
        "starts": runs,
        "ncell": ncell,
    }


def profile_parameter(
    curves: list[FilmCurve],
    model: str,
    name: str,
    values,
    thickness_cm: float,
    alpha_cm: float,
    ncell: int = 60,
    starts: int = 2,
    seed: int = 0,
    start: dict | None = None,
    fixed: dict | None = None,
) -> list[dict[str, Any]]:
    """Profile: refit every other free parameter with ``name`` held at each value; returns value, rms(log) and the
    refitted parameters."""
    out = []
    for v in values:
        fit = fit_rate_model(
            curves,
            model,
            thickness_cm,
            alpha_cm,
            fixed={**(fixed or {}), name: float(v)},
            ncell=ncell,
            starts=starts,
            seed=seed,
            start=start,
        )
        out.append(
            {
                "value": float(v),
                "rms_log_resid": fit["rms_log_resid"],
                "params": fit["params"],
            }
        )
    return out


def grid_convergence(
    params: dict,
    curves: list[FilmCurve],
    model: str,
    thickness_cm: float,
    alpha_cm: float,
    ncell: int = 60,
    factor: int = 4,
) -> dict[str, Any]:
    """rms of log(model at ncell) - log(model at factor x ncell). Also reports cell size x alpha (should be << 1)."""
    np = _np()
    a = simulate_film(params, curves, model, thickness_cm, alpha_cm, ncell)
    b = simulate_film(params, curves, model, thickness_cm, alpha_cm, ncell * factor)
    d = np.concatenate(
        [
            np.log(np.clip(x, 1e-12, None)) - np.log(np.clip(y, 1e-12, None))
            for x, y in zip(a, b)
        ]
    )
    return {
        "rms_log_diff": float(np.sqrt(np.mean(d**2))),
        "dz_alpha": float(thickness_cm / ncell * alpha_cm),
        "ncell": ncell,
        "ncell_fine": ncell * factor,
    }


def recovery_test(
    curves: list[FilmCurve],
    model: str,
    true_params: dict,
    thickness_cm: float,
    alpha_cm: float,
    noise_log_sigma: float = 0.1,
    ncell: int = 60,
    starts: int = 3,
    seed: int = 0,
    fixed: dict | None = None,
) -> dict[str, Any]:
    """Known-truth test on the measurement design: simulate the curves at ``true_params`` (same times, fluences,
    sides), add lognormal noise, refit, and report fitted / true for every parameter. The refit starts half a decade
    away from the truth in every free parameter: one that the design does not constrain stays there and shows as not
    recovered. ``fixed`` parameters are held at their given values."""
    np = _np()
    rng = np.random.default_rng(seed + 1)
    sims = simulate_film(true_params, curves, model, thickness_cm, alpha_cm, ncell)
    syn = [
        FilmCurve(
            c.t_s,
            s * np.exp(noise_log_sigma * rng.standard_normal(len(s))),
            c.fluence_cm2,
            c.side,
            c.name,
        )
        for c, s in zip(curves, sims)
    ]
    start = {k: v * 10 ** rng.choice([-0.5, 0.5]) for k, v in true_params.items()}
    fit = fit_rate_model(
        syn,
        model,
        thickness_cm,
        alpha_cm,
        fixed=fixed,
        ncell=ncell,
        starts=starts,
        seed=seed + 1,
        start=start,
    )
    return {
        "noise_log_sigma": noise_log_sigma,
        "true": dict(true_params),
        "ratio": {k: fit["params"][k] / true_params[k] for k in RATE_PARAMS[model]},
        "fit": fit,
    }


def assess_rate_fit(
    curves: list[FilmCurve],
    model: str,
    thickness_cm: float,
    alpha_cm: float,
    target: str = "k2",
    noise_log_sigma: float | None = None,
    ncell: int = 60,
    starts: int = 4,
    seed: int = 0,
    recovery_tol: float = 0.25,
    profile_span: float = 1.0,
    n_profile: int = 7,
    max_ncell: int = 480,
    n_refine: int = 6,
    fixed: dict | None = None,
    progress: bool = False,
) -> dict[str, Any]:
    """Fit, then decide whether ``target`` is reportable:
    1. grid: refine 4x at the fitted parameters; rms(log) change must be < 0.02. If not, the grid is
       doubled and the model refitted, up to ``max_ncell`` (steep profiles: small D, fast traps);
    2. recovery: simulate the design at the fitted parameters with the data's own residual scale (or
       ``noise_log_sigma``), refit; ``target`` must come back within ``recovery_tol``;
    3. adequacy: rms(log) of the real fit vs the noise scale of the recovery fit (ratio > 2 => misspecified);
    4. profile of ``target`` over +-``profile_span`` decades; 95 % profile interval where
       n (rms^2 - rms_min^2) / s^2 <= 3.84, s = max(noise scale, rms_min) (inflated when the model misfits).
       Each end is refined with up to ``n_refine`` further refits, because the scan steps are much wider than a
       typical interval. An end that reaches the scanned range is reported as None (open). When a profile point
       fits better than the main fit, that fit had stopped at a local optimum and is repeated from there.
    verdict: "reportable", "one_sided" (passes 1-3 but one end of the 95 % interval is open: report only the bound,
    not a point value; or widen ``profile_span``), "not_identified" (also when both ends are open: there is no
    bound), "misspecified" or "grid_not_converged".
    ``fixed`` holds parameters at independently measured values in every step. ``progress`` prints a line after each
    stage: a trap-model run takes many minutes and returns only at the end.
    """
    np = _np()
    if target not in RATE_PARAMS[model] or target in (fixed or {}):
        raise ValueError(f"target {target!r} is not a free parameter of {model!r}")
    sigma = noise_log_sigma if noise_log_sigma is not None else _noise_log_sigma(curves)
    start = None
    for _ in range(3):
        while True:
            fit = fit_rate_model(
                curves,
                model,
                thickness_cm,
                alpha_cm,
                fixed=fixed,
                ncell=ncell,
                starts=starts,
                seed=seed,
                start=start,
            )
            grid = grid_convergence(
                fit["params"], curves, model, thickness_cm, alpha_cm, ncell
            )
            if progress:
                print(f"fit on {ncell} cells: {fit['params']} {grid}", flush=True)
            converged = model == "bulk" or grid["rms_log_diff"] <= 0.02
            if converged or ncell * 2 > max_ncell:
                break
            ncell *= 2

        def scan(values):
            return profile_parameter(
                curves,
                model,
                target,
                values,
                thickness_cm,
                alpha_cm,
                ncell=ncell,
                seed=seed,
                start=fit["params"],
                fixed=fixed,
            )

        v0 = fit["params"][target]
        prof = scan(
            np.logspace(
                np.log10(v0) - profile_span, np.log10(v0) + profile_span, n_profile
            )
        )
        better = min(prof, key=lambda p: p["rms_log_resid"])
        if better["rms_log_resid"] >= 0.99 * fit["rms_log_resid"]:
            break
        start = better["params"]

    best = [{"value": v0, "rms_log_resid": fit["rms_log_resid"]}]
    scale = max(sigma, fit["rms_log_resid"])
    interval = _profile_interval(prof + best, fit["n_points"], scale)
    for end in (0, 1):
        for _ in range(n_refine):
            if interval[end] is None:
                break
            # refit at the interpolated crossing, then interpolate again between closer neighbours
            prof += scan([interval[end]])
            rms2 = [p["rms_log_resid"] ** 2 for p in prof + best]
            excess = fit["n_points"] * (prof[-1]["rms_log_resid"] ** 2 - min(rms2))
            interval = _profile_interval(prof + best, fit["n_points"], scale)
            if abs(math.sqrt(excess) / scale - 1.96) < 0.1:
                break
    prof.sort(key=lambda p: p["value"])
    if progress:
        print(f"profile: 95 % interval of {target} {interval}", flush=True)
    rec = recovery_test(
        curves,
        model,
        {k: fit["params"][k] for k in RATE_PARAMS[model]},
        thickness_cm,
        alpha_cm,
        noise_log_sigma=sigma,
        ncell=ncell,
        starts=max(2, starts - 1),
        seed=seed,
        fixed=fixed,
    )
    ratio = fit["rms_log_resid"] / max(sigma, 1e-6)
    if grid["rms_log_diff"] > 0.02:
        verdict = "grid_not_converged"
    elif abs(rec["ratio"][target] - 1) > recovery_tol or target in fit["at_bound"]:
        verdict = "not_identified"
    elif ratio > 2.0:
        verdict = "misspecified"
    elif interval == [None, None]:
        verdict = "not_identified"
    elif None in interval:
        verdict = "one_sided"
    else:
        verdict = "reportable"
    return {
        "verdict": verdict,
        "target": target,
        "value": v0,
        "fit": fit,
        "grid": grid,
        "recovery": rec,
        "noise_log_sigma": sigma,
        "residual_over_noise": ratio,
        "profile": prof,
        "profile_ci95": interval,
    }


def _profile_interval(prof, n, s):
    np = _np()
    P = sorted(prof, key=lambda p: p["value"])
    x = np.log10([p["value"] for p in P])
    r = np.array([p["rms_log_resid"] for p in P])
    # q = sqrt(chi2 excess) is ~linear in log(value) near the optimum; interpolate q = 1.96
    c = np.sqrt(np.clip(n * (r**2 - r.min() ** 2) / s**2, 0, None)) - 1.96
    i = int(np.argmin(c))
    lo = hi = None
    for j in range(i, 0, -1):
        if c[j - 1] > 0:
            lo = float(
                10 ** (x[j] + (x[j - 1] - x[j]) * (0 - c[j]) / (c[j - 1] - c[j]))
            )
            break
    for j in range(i, len(x) - 1):
        if c[j + 1] > 0:
            hi = float(
                10 ** (x[j] + (x[j + 1] - x[j]) * (0 - c[j]) / (c[j + 1] - c[j]))
            )
            break
    return [lo, hi]


def _noise_log_sigma(curves: list[FilmCurve]) -> float:
    """Point-to-point scatter of log(y); the smooth decay cancels in fourth differences. It is an rms, like the fit
    residual it is compared with: Poisson noise grows along a decay, and a median would leave out the noisy end.
    """
    np = _np()
    d4 = []
    for c in curves:
        y = np.asarray(c.y, float)[np.asarray(c.t_s, float) > 0]
        d4.append(np.diff(np.log(np.clip(y, 1e-12, None)), 4))
    d4 = np.concatenate(d4)
    if d4.size < 5:
        raise ValueError(
            "curves too short to estimate their noise: give noise_log_sigma"
        )
    return float(np.sqrt(np.mean(d4**2) / 70))
