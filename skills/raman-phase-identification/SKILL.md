---
name: raman-phase-identification
description: Identify the mineral or crystalline phase(s) in a measured Raman spectrum against a multi-specimen reference library (RRUFF format or your own). Keep every reference spectrum, remove the fluorescence baseline, rank minerals by their best-matching specimen, report a margin-based confidence and review flags, and decide from the data whether one, two or three phases are present (NNLS on baseline-corrected intensities, plus unique-peak evidence, with dev-calibrated thresholds). Use for single-phase identification and for screening simple mixtures; not for quantitative phase analysis.
title: Raman phase identification
origin: openai4s
category: spectroscopy
capabilities:
  network:
    mode: none
    domains: []
---

# Raman phase identification

Use for a measured Raman spectrum (Raman shift in cm^-1 vs intensity) whose phase should be named from a library of
reference spectra. Call the reusable `kernel.py` sidecar. Do not re-implement the matcher and do not hand-pick peaks.

## 1. Establish the inputs

Before matching, obtain the following, and ask the researcher when any is missing or ambiguous:

- **The reference library.** A folder of two-column text files or a RRUFF Raman ZIP already on disk (for example
  `excellent_unoriented.zip`). Keep **every** specimen of a mineral: orientation, composition and instrument differ between
  specimens, and the best-matching specimen is what identifies the mineral. Names come from the `##NAMES=` header and
  specimen ids from `##RRUFFID=`, else from a file name of the form `Mineral__specimen__anything.txt`. A file without either
  becomes a mineral of its own: name three quartz files `Quartz__a.txt`, `Quartz__b.txt`, `Quartz__c.txt`, not `Quartz_1.txt`.
- **The measured range.** The default grid is 150-1200 cm^-1. A spectrum covering less than 60 % of it is refused;
  below 90 % it is flagged `narrow_range`. If the sample's diagnostic bands lie outside (O-H, C-H stretches), say so.
- **Whether the sample may be a mixture.** `mode="auto"` (default) decides from the data. If the researcher knows the
  number of phases, use `mode="mixture"` with `config={"max_phases": k}`.

## 2. Run

```python
from importlib import import_module
host.load_skill("raman-phase-identification")
ram = import_module("raman-phase-identification.kernel")

lib = ram.build_library_from_dir("refs/", "*.txt")        # or ram.build_library_from_zip("excellent_unoriented.zip")
x, y, meta = ram.read_spectrum(open("sample.txt", encoding="utf-8", errors="ignore").read())
res = ram.identify(x, y, lib, mode="auto")                  # exclude_specimens=[...] for held-out tests
print(res["candidates"][:3], res["margin"], res["confidence"], res["flags"])
print(res["n_phases"], res["phases"], res["fits"])          # phases with Raman-intensity fractions
```

`lib.skipped` lists reference files that could not be used. Report how many. RAW spectra with a fluorescence background
are fine; the baseline is removed by asymmetric least squares (`baseline_lam` 1e5, `baseline_p` 0.01).

## 3. Interpret

| field / flag | meaning | what to do |
| --- | --- | --- |
| `confidence` `high` / `moderate` / `low` | Confidence of the **single-phase ranking** only (not of the phase count or a mixture): rank-1 minus rank-2 mineral score >= 0.05 / >= 0.02 / below | Report the top 3 with the margin when not `high` |
| `explained` | Fraction of the baseline-corrected intensity explained by the reported phase(s) (NNLS). For one phase it belongs to the reported mineral; `fits` holds the best NNLS fit for each phase count, whose 1-phase mineral can differ from the ranking | Do not quote a `fits` value for a different mineral than the one named |
| `ambiguous` | margin < 0.02 | Usually an isostructural or solid-solution family (pyroxenes, amphiboles, feldspars, garnets): name the family |
| `margin_unavailable` | only one mineral could be ranked; `margin` is None and `confidence` is `low` | No comparison was possible. Add references before naming a phase |
| `low_score` | best cosine < 0.6 | Mixture, poor signal, or a phase absent from the library |
| `narrow_range` | < 90 % of the grid covered | Fewer bands to match; treat as tentative |
| `mixture`, `n_phases` > 1 | phase score (explained-intensity gain + 0.05 x min(unique peaks, 5)) > 0.26 (2nd) or > 0.12 (3rd) | Report the phases with their intensity fractions, the `fits` gains, and each phase's `unique_peaks` |
| `unexplained_peaks` | >= 3 query peaks above 10 % of the strongest that no reported phase explains (listed in `unexplained_strong_peaks`) | A phase may be missing from the library, or a phase was not reported. Say so; do not present the answer as certain |
| `axis_offset` | the query's bands sit `axis_offset_cm` above (positive) or below (negative) those of its rank-1 reference, by 3 cm^-1 or more | Check the wavenumber calibration (for example with a Si 520.7 cm^-1 standard). With several spectra from one instrument, take the median over the `high`-confidence ones; it underestimates a real offset (3-4 for a true 5). If confirmed, subtract the offset from the axis, or rerun with `config={"max_shift_cm": 6}` |

Per fit, `unexplained_peaks` lists the query peaks no phase of that fit explains. Each phase of a fit lists `supporting_peaks` (query peaks within 8 cm^-1 of one of its reference peaks) and `unique_peaks`
(how many of those no other phase explains); `min_unique_peaks` is the smallest over the phases. This is the peak evidence of
`mineral_spectra_analysis`, used here only to decide whether an extra phase is real.

Thresholds were fixed on a development split of 248 RAW spectra from specimens that are not in the test set: `score_two`
is the 95th percentile of the two-phase score on single-phase spectra (so about 5 % of pure samples are called mixtures),
`score_three` the 95th percentile of the three-phase score on two-phase mixtures.

Fractions are of baseline-corrected Raman intensity, not of mass or volume: Raman cross-sections differ between minerals by
an order of magnitude or more.

## 4. Validation (held-out, measured RRUFF spectra)

See `experiments/raman-rruff-phase-id/REPORT.md`. On 670 RAW spectra, one per mineral with at least two specimens, with
every file of the query specimens removed from the library, against the shipped `mineral_spectra_analysis` Skill on the
same files:

| | this Skill | mineral_spectra_analysis |
| --- | ---: | ---: |
| single phase: top-1 / top-3 | 0.779 / 0.887 | 0.397 / 0.530 |
| single-phase spectra reported as one phase | 0.93 | 0.04 |
| 50:50 two-phase: both named exactly (phase count given) | 0.43 | 0.19 |
| 70:30 two-phase: both named exactly | 0.29 | 0.16 |
| three phases: phases found (of 3) | 1.67 | 0.95 |
| mineral absent from the library: warning raised (`unexplained_peaks` or `low_score`) | 0.48 (0.13 when present) | |
| axis shifted by +5 cm^-1: `axis_offset` raised | 0.63 (0.12 without shift) | |

Single-phase top-1 by confidence: `high` 0.91 (73 % of spectra), `moderate` 0.60, `low` 0.32. In auto mode, 69 % of
50:50 and 45 % of 70:30 mixtures are reported as mixtures (both phases exactly: 0.34 and 0.19), with 7 % of single-phase
spectra called mixtures; a minor phase below ~30 % is often missed. When the mineral is not in the library, 29 % of
spectra still get a `high`-confidence answer with no warning. These numbers are from the third test run on the same test
split (the REPORT gives all three); the changes before runs 2 and 3 were tuned on a separate development split, but the
test split is no longer fully blind.

## 5. Limits (state them in the report)

- Library coverage decides accuracy: a mineral with one reference specimen, or none, is often missed.
- Validated on RRUFF instruments and clean mineral specimens (lasers 514-785 nm). Other spectrometers, strong
  fluorescence, or a different spectral range need their own check.
- The mixtures in the validation are sums of measured spectra. Real mixtures add grain-size, focus and
  fluorescence effects. Treat phase counts above one as a screening result, and confirm with mapping or XRD.
- A wavenumber offset is detected per spectrum (`axis_offset`, 12 % false flags), not corrected by default. A +5 cm^-1
  offset lowers top-1 from about 0.8 to 0.57; `max_shift_cm` 6 restores most of it, but on calibrated spectra the shift
  search lowers accuracy slightly, so use it only after an offset is confirmed.
- A missing phase is flagged in only about half of cases. Every answer is conditional on the library.
- A reference that covers less of the grid than the query is compared as if it were zero outside its range, so it can lose to a
  wrong mineral with a full-range reference, without a flag. Use references that cover the query's range.
