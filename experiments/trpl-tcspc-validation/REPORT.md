# trpl-tcspc-validation report

[中文](REPORT_zh.md)

## Scope

Every number below comes from `skills/trpl-decay-analysis/kernel.py`, run by `run_experiment.py` on measured TCSPC decays.
The acceptance criteria in `verify_experiment.py` were written before the final run. All 16 pass (`results/verification.json`):
the original 13, plus 3 completeness checks added after the first run (every stage present with the expected rows).
The verifier now fails when a stage is missing, unless `--allow-partial` is given (then the status is `partial`), and
`run_experiment.py` refuses to overwrite a stage and takes `--out` for a fresh run.

**Kernel revision after the first run.** The Oxford and Bath stages were rerun with the revised kernel, which adds the
`interval_uncalibrated` flag (below). The rerun is deterministic (two reruns gave identical files) and changes only the flags
and, at Bath, ⟨τ⟩ by at most 0.008 ns (optimizer noise; the criterion is 0.02 ns). The rate stage (about 1 h) was not
rerun: the only change that could affect it is the new `one_sided` verdict for an open profile interval, and all four
archived intervals are closed at both ends.

## Oxford (Zenodo 14231027): acquisition checks and t(1/e)

| Check | Result |
| --- | --- |
| Pile-up % against the authors' column, 1 decimal | 11 / 11 curves equal |
| Raw and isotonic t(1/e) agree within 2 % when the peak has ≥ 3000 counts | 6 / 6 curves |
| Low-count FAPbI3 top-side curves (601–1334 peak counts) flagged `t_1e_definition_sensitive` | 3 / 3; isotonic t(1/e) is 18–37 % above the raw first crossing |
| Pile-up above 5 % flagged | yes (the same 3 curves, 5.0–5.8 %) |
| `interval_uncalibrated` (peak signal < 10 000 counts above background) | 11 of 15 curves; not the four Spiro curves (10 553–81 234 counts) |

The authors' t(1/e) column is **not** reproduced and is not an acceptance check.
Their values are 4–9 ns larger than ours on every curve with a short decay (for example 16 vs 11.0 ns on Spiro/Glass).
That is 2–5 bins of 2 ns, which fits a different time zero (rise onset rather than the peak).
The paper does not state its definition, so the Skill reports its own (time from the peak) and says so.

## Bath record 715: tail fit against an independent reference

At all 7 temperatures (50–290 K), the Poisson-MLE tail fit picks the same number of components as the reference (4).
⟨τ⟩int and ⟨τ⟩amp agree within 0.02 ns.
The reference t(1/e) is inside the isotonic 95 % interval, or within one 25 ps bin of it.
No acquisition flags are raised (pile-up, carry-over, high background, incomplete decay, no pre-pulse background).
All 7 temperatures carry `interval_uncalibrated`: with 25 ps bins the peak bin holds fewer than 10 000 signal counts.

## Global rate-equation fit

The Oxford FAPbI3 film is fitted jointly over fluences and both excitation sides.
The film is solved on a depth grid: the carrier density varies through the 500 nm film, the measured PL is its depth integral, and diffusion and surface recombination only act through that profile.
`assess_rate_fit` refits on a 4× finer grid and doubles the grid (up to 480 cells) until the curves change by less than 0.02 rms in log.
It then refits noisy copies of its own best fit (recovery test) and compares the residual with the noise from second differences.
The interval is a profile-likelihood 95 % interval for k2.

| Data, model | Verdict | k2 (cm³ s⁻¹) | 95 % profile interval | Residual / noise | Grid check (rms log) |
| --- | --- | --- | --- | --- | --- |
| Known-truth copy (authors' posterior medians, traps model, 10 % noise) | reportable | 7.55e-11 (truth 7.45e-11) | 7.23e-11 – 7.75e-11 | 0.91 | 0.0069 at 60 cells |
| Measured, bulk | misspecified | 1.56e-10 | — | 64 | 0 |
| Measured, transport | misspecified | 1.35e-11 | — | 37 | 0.0065 at 60 cells |
| Measured, traps | misspecified | 1.43e-11 | — | 28 | 0.0185 at 120 cells (60 failed) |

On the known-truth copy, k2 is recovered within 1.3 % and the interval covers the truth.
In earlier development runs on 6 noise seeds, the interval covered the truth 6 / 6 times.
k1 hits its lower bound (100 s⁻¹, truth 1.62e4 s⁻¹): with these traps, k1 is not constrained by the data.
The Skill reports only the target parameter (k2) and lists bound hits in `at_bound`.

On the measured curves, none of the three models fits within the noise, so no k2 is reported.
The residual falls from 64× to 28× the noise as the model gains transport and trapping.
That fits the data having physics none of the three models has, for example photon recycling or an excitation-dependent background.
The measured trap fit needed 120 cells; the default 60-cell grid changed the curves by more than the tolerance and was refined automatically.

## Calibration of the t(1/e) interval

`coverage_simulation.py` simulates single-exponential decays (200 ns, 2 ns bins, pulse at 100 ns, 850 bins, background
1 count/bin; 100 traces per row, 200 bootstrap replicates, seeds 0–99 / 10000–10099). The interval code is the same
before and after the flag was added, so the current kernel reproduces these rows:

| Peak signal above background | Mean isotonic t(1/e) | 95 % intervals containing 200 ns |
| ---: | ---: | ---: |
| 150 | 175.4 ns | 11 / 100 |
| 1 000 | 193.2 ns | 67 / 100 |
| 3 000 | 197.3 ns | 87 / 100 |
| 10 000 | 199.0 ns | 94 / 100 |
| 30 000 | 199.9 ns | 94 / 100 |

The isotonic fit starts at the noisy maximum bin and the bootstrap reuses that start and a fixed background, so at low
counts t(1/e) is biased short and the interval is too narrow. The Skill now flags `interval_uncalibrated` below 10 000
counts and tells the user not to quote the interval as 95 %. The cause (time origin, background per replicate) is not
fixed here; coverage across bin widths was not measured.

## Limits

- One film system for the rate fit; the verdicts are checks of the Skill's guards, not a published k2.
- The rate stage takes about 1 h on one CPU (synthetic 40 min, traps 15 min).
- Oxford t(1/e) definitions differ from the authors'; see above.
- The successful k2 recovery is on a synthetic known-truth copy of the design; on the measured film all three models are rejected.
- A tail fit that reaches `max_components` has hit the fitting limit; that alone does not show non-exponential kinetics.
