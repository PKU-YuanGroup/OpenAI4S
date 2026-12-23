# raman-rruff-phase-id report

[中文](REPORT_zh.md)

## Scope

- **Data:** RRUFF Raman `excellent_unoriented.zip` (2026-11-28; SHA-256 in `inputs/sources.json`). Library = Processed spectra; queries = RAW spectra with their fluorescence background.
- **Held-out rule:** for each split, every file of the query specimens is removed from the library (specimen from `##RRUFFID`). Test library: 4670 spectra, 1977 minerals.
- **Two splits.** All tuning used the **dev** split (248 RAW spectra of other specimens; the test specimens are also excluded from its library). The **test** split (670 RAW spectra, one per mineral with >= 2 specimens) has been run three times (below). It is no longer a fully blind test: runs 2 and 3 followed method changes made after seeing earlier results, although every change was tuned on dev only and the acceptance criteria were written before each run.
- **Mixtures:** sums of baseline-corrected, unit-area measured query spectra of different minerals: 100 at 50:50, 100 at 70:30, 60 three-phase at 40:35:25 (seed 1). Neither source specimen is in the library.
- **Missing phase (`absent`, run 3):** the 670 single queries again, with every specimen of their mineral removed from the library.
- **Axis offset (`offset5`, run 3):** the 670 single queries with the wavenumber axis shifted by +5 cm^-1.
- **Comparison:** the shipped `mineral_spectra_analysis` Skill, unmodified, default configuration, with its own one-spectrum-per-mineral library rule on the same files.

## Three test runs

Only the current run's per-record files are in `results/`; the run 1 and 2 numbers are kept in the tables below.

| Run | Per-record output | What changed before it (tuned on dev only) | Checks |
| --- | --- | --- | --- |
| 1 | not included | first version: phase count from the explained-intensity gain (0.19 / 0.08) | 5 / 7 |
| 2 | not included | peak evidence of `mineral_spectra_analysis` added to the phase count (`score_two` 0.26, `score_three` 0.13) | 5 / 7 |
| 3 | `results/dev/`, `results/test/` | NNLS only on the measured bins (`score_three` recalibrated to 0.12); `explained` belongs to the reported mineral; new flags `unexplained_peaks` and `axis_offset`; two checks added for them before the run | **7 / 9** |

**Peak evidence (run 2).** Peaks are local maxima of the baseline-corrected query (prominence > 4x noise and > 2 % of the maximum).
A query peak is supported by a phase when one of its reference spectra has a peak within 8 cm^-1. For each fit,
`min_unique_peaks` is the fewest query peaks that any one phase explains alone. A phase is added when
`gain + 0.05 * min(min_unique_peaks, 5)` exceeds `score_two` (second phase) or `score_three` (third). Partners are
also proposed from references whose peaks sit on the residual's unexplained peaks.

**Run 3 changes.**
- *Measured range only.* NNLS and residuals use only the bins the query covers, with each reference renormalised to unit area there; before, a reference band outside the measured range counted as unexplained intensity. 13 of the 260 known-count mixture fits changed (mixtures cover only the range both sources share).
- *Unknown phase.* `unexplained_strong_peaks` lists query peaks above 10 % of the strongest that no reported phase explains (no reference peak within 8 cm^-1); `unexplained_peaks` is raised at >= 3. Dev: with `low_score`, a warning on 12.1 % of spectra whose mineral is in the library and 39.1 % of those whose mineral is not.
- *Axis offset.* `axis_offset_cm` is how far the query sits above its rank-1 reference (best alignment within +-10 cm^-1; subtract it to correct the axis); `axis_offset` is raised at >= 3 cm^-1. `max_shift_cm` (default 0) searches a global shift while scoring. On dev, a +5 cm^-1 offset lowers top-1 from 0.806 to 0.532 and `max_shift_cm` 6 restores it to 0.794, but on the calibrated RRUFF spectra the search lowers top-1 (0.802 at 3, 0.786 at 6), so it stays off by default.

## Results on the test split

| | run 3 | run 2 | run 1 | mineral_spectra_analysis |
| --- | ---: | ---: | ---: | ---: |
| **Single phase (n = 670): top-1** | **0.779** | 0.779 | 0.779 | 0.397 (rank_library) / 0.349 (largest loop component) |
| top-3 / top-5 | 0.887 / 0.906 | same | same | 0.530 (top-3) |
| single-phase spectra reported as one phase | 0.93 | 0.93 | 0.93 | 0.04 (mean 3.9 components) |
| **50:50: both phases named exactly (number of phases given)** | **0.43** | 0.42 | 0.42 | 0.19 (two largest components) |
| 50:50: reported as a mixture in auto mode | 0.69 | 0.69 | 0.64 | 1.00 (mean 4.7 components; exact set 0.02) |
| 50:50: both phases exactly, auto mode | 0.34 | 0.35 | 0.30 | 0.02 |
| **70:30: both phases named exactly** | **0.29** | 0.27 | 0.27 | 0.16 |
| 70:30: reported as a mixture in auto mode | 0.45 | 0.45 | 0.28 | 0.99 (exact set 0.03) |
| 70:30: both phases exactly, auto mode | 0.19 | 0.17 | 0.09 | 0.03 |
| **3 phases: phases found (of 3)** | **1.67** | 1.65 | 1.65 | 0.95 |
| 3 phases: auto mode gives 3 phases | 0.40 | 0.27 | 0.18 | |
| 3 phases: all three named exactly (number given / auto mode) | 0.13 / 0.03 | | | |
| **Mineral absent from the library: warning** (`unexplained_peaks` or `low_score`) | **0.48** | | | |
| same, mineral present (false warning) | 0.13 | | | |
| mineral absent, `high` confidence and no warning (a confident wrong answer) | 0.29 | | | |
| **Axis +5 cm^-1: `axis_offset` raised** | **0.63** | | | |
| same, no offset (false flag) | 0.12 | | | |
| axis +5 cm^-1: top-1 with the default `max_shift_cm` 0 | 0.57 | | | |

- **Single-phase confidence** (margin between rank 1 and 2): `high` 487 spectra, top-1 0.91; `moderate` 77, 0.60; `low` 106, 0.32.
- **Top-1 by laser:** 514 nm 0.76, 532 nm 0.78, 780 nm 0.73, 785 nm 0.86.
- **Where the single-phase gain comes from** (dev split, top-1): one spectrum per mineral 0.681 → every specimen 0.762 → + high-pass features 0.794 → + range-renormalised cosine 0.798 (with the rank-1 rule in auto mode, 0.806).
- **Phase-count thresholds** (`score_two` 0.26, `score_three` 0.12) are the dev 95th percentiles of the phase score (0.2606 and 0.1205). On the test split they call 7.2 % of single-phase spectra mixtures (dev 5.2 %).

## Acceptance checks

Run 3: 7 of 9 pass (runs 1 and 2: 5 of 7). `results/verification.json` lists 11 checks, 9 passed: these nine and the two row counts below. **Two fail in all three runs:** the absolute
targets for naming both phases exactly when the number of phases is known were set from the dev split (0.57 and 0.40)
as >= 0.45 at 50:50 and >= 0.30 at 70:30. On the test split the values are 0.43 and 0.29 (runs 1-2: 0.42 and 0.27). Both
are still 2.3x and 1.8x the shipped Skill (0.19 and 0.16), which the same checks also required. The thresholds were
not changed after any run. The two checks added before run 3 (missing-phase warning >= 30 % and >= 2x the false rate;
`axis_offset` >= 50 % at +5 cm^-1 and <= 15 % without offset) pass: 0.484 vs 0.133, and 0.633 / 0.118.
The verifier also requires every stage with its expected row count; a missing stage fails unless `--allow-partial`.

## Kernel fixes after run 3 (not rerun)

Review found bugs that the archived run does not exercise. They are fixed in `kernel.py`; the RRUFF zip is not redistributed, so the
results above are still those of the kernel recorded in `results/*/environment.json`:
- `identify(config={"max_shift_cm": ...})` was ignored: the shift search read the library's configuration (the dev figures above set it
  in `build_library`). The fits now also use the aligned query, and settings that shape the library are refused in `identify`;
- a library with a single rankable mineral gave `high` confidence; it now gives `low` and `margin_unavailable`;
- spectra measured in steps above 1 cm^-1 got false `unexplained_peaks` and false mixtures;
- gaps in the measured range counted as covered; decimal commas and a byte-order mark were misread (a file that mixes decimal commas
  and points is now refused, and listed under `skipped` in a library); Greek or Chinese names collapsed into
  one key; `exclude_specimens` ignored a bare string; ties in the mixture search depended on the hash seed.

On 60 synthetic queries with RRUFF-like steps (0.5-1 cm^-1) and names, the output before and after is identical. The figures above should
therefore stay the same, but that is an expectation until the experiment is rerun.

## Limits

- **Minor phases are hard.** At 70:30, auto mode reports a mixture for only 45 %, and the minor phase is often an isostructural partner of a library mineral. The phase-count decision is a screen, not a proof.
- **Mixtures are synthetic sums of measured spectra.** Real mixtures add grain-size, focus and fluorescence effects and are harder.
- **Fractions are of Raman intensity**, not mass or volume.
- **A missing phase is often not noticed.** When the mineral is not in the library, 29 % of spectra still get a `high`-confidence answer with no warning, which is necessarily wrong. Report the top 3 and the flags, and treat any single answer as conditional on the library.
- **The axis check is per spectrum and noisy** (12 % false flags). With several spectra from one instrument, use the median `axis_offset_cm` of the `high`-confidence ones; if it is 3 cm^-1 or more in either direction, calibrate the axis or set `max_shift_cm`. The median underestimates: with a true +5 cm^-1 it is 3.0 over all spectra and 4.0 over the `high`-confidence ones.
- **A reference with a shorter range than the query is compared as if it were zero outside it**, and can lose to a wrong mineral without a flag.
- **Library coverage decides accuracy.** Most single-phase misses are isostructural or solid-solution partners, or minerals with only one other reference specimen.
- RRUFF instruments only (514-785 nm lasers). Other spectrometers or ranges need their own check.
- The validation covers matching and decomposition only; it does not test the full scenarios of the OpenAI4S paper (axis calibration workflows, missing phases in real samples, reaction monitoring, joint Raman-FTIR analysis).
