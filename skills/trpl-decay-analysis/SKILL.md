---
name: trpl-decay-analysis
description: Analyse time-resolved photoluminescence (TCSPC) decays. Read PicoQuant .dat or two-column data; check pile-up, inter-pulse carry-over, background and truncation; report t(1/e) with its definition and a Poisson-bootstrap interval, integral/peak, and a Poisson-likelihood multi-exponential tail fit chosen by BIC. For thin films measured at several fluences or from both faces, fit a 1-D rate-equation model (diffusion, surface recombination, shallow traps, doping) globally and decide whether k2 / SRVs are reportable with a grid-convergence check, a known-truth recovery test on the same design and a profile likelihood. Not for IRF deconvolution or sub-IRF kinetics.
title: TRPL decay analysis
origin: openai4s
category: spectroscopy
capabilities:
  network:
    mode: none
    domains: []
---

# TRPL decay analysis

Use for photoluminescence decays from TCSPC: one histogram per measurement, time vs counts. Call the reusable
`kernel.py` sidecar. Do not re-implement the estimators, and do not read lifetimes off a plot.

## 1. Establish the inputs

Obtain these first, and ask the researcher when any is missing:

- **Repetition (sync) rate and detected count rate.** These give the pile-up percentage. The PicoQuant header has both (`Sync_Frequency`,
  `Signal_Rate`); `parse_picoquant_dat` reads them. Pass them to `read_two_column` as `sync_hz` and `signal_cps`. Above 5 % of the sync rate, the decay is distorted towards short times.
- **Bin width and the window relative to the pulse period.** A window shorter than the decay, or a period shorter than
  the slowest component, makes every lifetime too short. `carryover_check` tests this, but the researcher knows the laser settings.
- **Instrument response (IRF).** Without one, fit only the tail that starts after the IRF has decayed (`fit_start_ns`).
  Kinetics faster than the IRF are not recoverable here.
- **What the researcher will compare.** t(1/e) is a convention: first crossing on raw bins, on smoothed data, or on a
  monotone fit. Values from a paper are comparable only with the same definition.
- **For rate-equation fits:** film thickness, absorption coefficient at the excitation wavelength, absorbed photon fluence per
  curve, and which face was excited. Without at least two fluences or two excitation faces, k2 and surface recombination cannot be separated.

## 2. Run: single decays

```python
from importlib import import_module
host.load_skill("trpl-decay-analysis")
trpl = import_module("trpl-decay-analysis.kernel")

d = trpl.parse_picoquant_dat(open(path, encoding="latin1").read())     # or trpl.read_two_column(text, time_unit="ns")
res = trpl.analyze_decay(d, fit_start_ns=1.0, n_boot=200)               # fit_start_ns: after the IRF; None = no fit
print(res["t_1e"]["isotonic"], res["t_1e"]["raw"], res["integral_over_peak_ns"], res["flags"])
print(res["tail_fit"]["n_components"], res["tail_fit"]["tau_int_ns"], res["tail_fit"]["start_sensitivity"])
```

The data must be raw counts. The intervals, the tail fit and the flags use Poisson statistics, so a normalised, averaged or
background-subtracted trace gives wrong intervals and can lose a component (flag `not_raw_counts`).

- **t(1/e):** report the `isotonic` value (a monotone, non-increasing fit, then the 1/e crossing) with its 95 % interval.
  Add `raw` (first crossing on the raw bins) when comparing with the literature, and name the definition.
- **Tail fit:** components are added while BIC improves by more than 10. If it reaches `max_components` (`at_component_limit`), it has hit the fitting limit; that alone does not show non-exponential kinetics.
  Report ⟨τ⟩int and ⟨τ⟩amp, not the individual τi. Always report the start time and `start_sensitivity`.

## 3. Interpret the flags

| flag | meaning | what to do |
| --- | --- | --- |
| `pileup` | detected rate > 5 % of the sync rate | Lifetimes are biased short. Re-measure at lower intensity, or state the pile-up % |
| `not_raw_counts` | fractional or negative counts: a normalised, averaged or background-subtracted trace | Get the raw histogram. Do not quote any interval or the number of components |
| `pileup_unknown` | the sync rate or the signal rate is missing | Ask for them; pile-up was not checked |
| `bin_width_mismatch` | the time axis disagrees with `Meas_BinWidth` in the header by more than 1 % | Check the export and the time unit before using any lifetime |
| `interpulse_carryover` | the pre-pulse window is still decaying: the previous pulse has not died out | All lifetimes are too short. Lower the repetition rate |
| `high_background` | flat pre-pulse level > 2 % of the peak (dark counts or stray light) | The background is subtracted. Check the slow tail and the integral |
| `incomplete_decay` | the signal at the window end is still well above the background (without a pre-pulse level: above 2 % of the peak and still falling) | Lengthen the window. The long component and the averages are lower bounds |
| `no_prepulse_background` | too few bins before the rise | The background is taken as 0. Fit a constant in the tail instead |
| `interval_uncalibrated` | peak signal < 10 000 counts above background, or t(1/e) shorter than 5 or longer than 200 bins | The bootstrap interval under-covers (simulated coverage 11 / 67 / 87 % at 150 / 1000 / 3000 counts for a t(1/e) of 100 bins) and t(1/e) is biased short at low counts. Report the value as approximate and do not quote the interval as a 95 % interval |
| `t_1e_definition_sensitive` | raw and isotonic t(1/e) differ by > 10 % (low counts, slow decay) | Report both with the definition. The raw first crossing is biased short by noise |

## 4. Run: global rate-equation fit (thin films, several fluences or faces)

```python
curves = [trpl.log_bin_curve(t_ns, counts_minus_bg, fluence_cm2=F, side="a")   # "a" = face at z = 0
          for t_ns, counts_minus_bg, F in data]
a = trpl.assess_rate_fit(curves, "transport", thickness_cm=600e-7, alpha_cm=3e5, target="k2", starts=2)
print(a["verdict"], a["value"], a["profile_ci95"], a["residual_over_noise"], a["grid"], a["recovery"]["ratio"])
```

A foreground cell is stopped after 900 s by default (`OPENAI4S_CELL_TIMEOUT`). `bulk` takes seconds and `transport` 4-6 minutes
with `starts=2` (do not use 1: a single start often stops in a wrong minimum). `traps` and `doped` can take longer, so
run them in the background. A background kernel cannot import a Skill by name, so load `kernel.py` by its path:

```python
import json
json.dump([dict(t_s=list(c.t_s), y=list(c.y), fluence_cm2=c.fluence_cm2, side=c.side) for c in curves], open("curves.json", "w"))
code = f"""
import importlib.util, json, sys
spec = importlib.util.spec_from_file_location("trpl_kernel", {trpl.__file__!r})
trpl = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(trpl)
curves = [trpl.FilmCurve(**c) for c in json.load(open("curves.json"))]
a = trpl.assess_rate_fit(curves, "traps", 600e-7, 3e5, starts=2, progress=True)
json.dump(a, open("rate_fit.json", "w"), default=float)
print(a["verdict"], a["value"], a["profile_ci95"])
"""
print(host.exec_background(code))   # then wait with exec_wait
```

Models, in increasing complexity: `bulk` (k1, k2), `transport` (+ D, S_a, S_b), `traps` (+ kc, ke), `doped` (+ p0).
`assess_rate_fit` fits, then runs three checks:
1. **Grid convergence:** refines the grid 4x at the fitted parameters.
2. **Known-truth recovery:** simulates the same design (times, fluences, faces) at the fitted parameters with the data's own noise level, then refits.
3. **Profile likelihood:** profiles `target` and reports a 95 % interval.

| verdict | report |
| --- | --- |
| `reportable` | The value, `profile_ci95`, the model and the grid. Name the model: k2 is conditional on it |
| `one_sided` | Passes grid, recovery and adequacy, but exactly one end of `profile_ci95` is open (None). Report only the bound (for example k2 >= lower end), not a point value, or widen `profile_span` and rerun |
| `misspecified` | The design can recover the parameters, but the residual is > 2x the noise. Do not report k2. Report the misfit and try the next model |
| `not_identified` | Recovery fails, the parameter sits at a bound, or both ends of `profile_ci95` are open. Add fluences or the other face, or fix a parameter from an independent measurement, for example `fixed={"k1": 2e5}` |
| `grid_not_converged` | Increase `ncell` until cell size x alpha << 1 |

A published k2 obtained with another model or grid is not a validation target. On the Oxford FAPbI3 set (Kober-Czerny et al.,
PRX Energy 2025), the best-fit k2 moves from 1.6e-10 (bulk) to 1.3e-11 (transport) and 1.4e-11 cm3/s (traps), and all three models are
`misspecified` (residual 28-64x the noise). These numbers come from the kernel before the fixes listed in the experiment's report.

## 5. Limits (state them in the report)

- No IRF deconvolution: kinetics within ~2x the IRF width are not measured.
- t(1/e), integral/peak and the averages assume a background-subtracted, pile-up-free histogram.
- The rate model is 1-D (laterally uniform), with no photon recycling, no drift field and no ion migration. A `reportable`
  verdict means "consistent with this model", not "the material's true k2".
- Every curve gets a free scale, because a histogram does not record PL(0). The fit does not use the absolute PL ratio between curves.
