# Held-out XRD phase identification on measured RRUFF patterns: report

[中文](REPORT_zh.md)

## Scope and sources

- **Data:** the RRUFF project powder XRD release downloaded on 2026-11-28 (DIF.zip 3053 files, XY_RAW.zip 3044 files; the SHA-256
  hashes are in `inputs/sources.json`). Citation: Lafuente et al. 2015. The data are not redistributed here.
- **Queries:** 383 measured Cu powder patterns (XY_RAW), one per mineral, restricted to minerals that also have a DIF
  entry from a **different** RRUFF specimen. Calculated profiles, Mo/Co radiation and mixtures are excluded by the selection.
- **Held-out rule:** for each query, every DIF entry of the query's own specimen is removed before ranking. Many DIF
  cells were refined from that very pattern, and keeping them would leak the answer. The original workflow measured
  this leakage at top-1 0.862 (kept) vs 0.836 (removed).
- **Answer:** the first-line mineral name of the DIF file, compared case- and punctuation-insensitively.
- **What this is not:** no multiphase quantification, no refinement, no nanocrystalline or thin-film samples, and no
  instrument other than the RRUFF diffractometers.

## Results

| variant | library entries used | top-1 | top-3 | top-5 | score (1 / 0.5 / 0) |
| --- | ---: | ---: | ---: | ---: | ---: |
| **default** (Skill) | 3009 (9 skipped) | **0.846** | **0.943** | **0.963** | 0.894 |
| reference (`parse_doublets=False`) | 2939 (79 skipped) | 0.836 | 0.930 | 0.948 | 0.883 |

The only difference between the variants is a parser fix. Seventy DIF files list Kalpha1/Kalpha2 doublets
(`t1 / t2  I1 / I2  d h k l`), and the original workflow dropped them silently. Reading them with the Kalpha1 intensity
brings those references back. No parameter was tuned on the queries. All other settings are the original workflow's (FWHM
0.25 deg, sqrt compression, ALS lam 1e6 p 0.01, shift +-0.3 deg). The reference variant reproduces the archived
original output query by query (383/383 identical rank-1 and top-5; |delta score| < 3e-6).

**Confidence and flags (default variant).**
- Top-1 by quartile of the rank1-rank2 margin, lowest to highest: 0.51 / 0.89 / 0.98 / 1.00.
- `ambiguous` (margin < 0.01) is raised for 12.8 % of queries. Top-1 within that group is 0.51, against 0.91 for unflagged queries.
- `low_score` (< 0.5) is raised for 20 % of queries.

Most misses are within isostructural or solid-solution families (garnets, spinels, feldspars, jarosite/alunite,
apatites, tourmalines, amphiboles). Poorly crystalline patterns, whose broad humps are partly removed as background, are the
other main source of error.

**Mixtures are not detected** (`calibrate_mixture_flag.py`). 383 synthetic two-phase mixtures were made from pairs of measured
patterns of different minerals, with weights 0.3-0.7.
- Rank 1 is one of the two components in 88 % of cases.
- Neither the score nor the fraction of intensity unexplained by rank 1 separates mixtures from single phases:
  - At a threshold that flags 6.8 % of clean single-phase queries, the unexplained-intensity statistic flags only 8.1 % of the mixtures.
  - `low_score` is raised for 17 % of mixtures against 20 % of single phases.
- A mixture flag was therefore *not* added to the Skill. The SKILL.md recipe tells the user to state this limit.

## Verification

`verify_experiment.py` compares the archived files with their manifest, recomputes n and top-1/3/5 from `predictions.csv`, and
checks the split, kernel and runner hashes. The other summary fields are covered by the rerun only. It also reruns both variants in a temporary directory and compares the artifact hashes, and checks query-level identity of the
reference variant with the archived original output. Result with the kernel of the archived run: all 20 checks passed, status `complete`
(`results/verification.json`). The 20th check compares with the original workflow's output, archived as
`results/xrd_id_heldout.csv` (383 queries: rank-1 mineral, scores and top 5); without that file, or with `--skip-rerun`,
the verifier reports status `partial` and exits 1 instead of passing.

After the first run the kernel was changed (the margin is computed from at least two candidates before `top_k`
truncation; new flags `margin_unavailable` and `insufficient_signal`; a ValueError when exclusions remove every entry). Both
variants were rerun: the predictions are byte-identical and the 20 checks pass. The reference variant's top-1 is 320/383
(0.836), the default's 324/383 (0.846).

After the archive was made, review found input-handling bugs in the kernel, and these are fixed without a rerun, because the RRUFF
zips are not redistributed:
- a descending or unsorted 2-theta axis passed to `identify` gave a wrong phase;
- a DIF file without a name line was named after its table header (7 of the 383 default rows, 4 reference rows, at rank 3-5);
- several DIF records in one text became one reference; Greek or Chinese names collapsed into one key;
- decimal-comma files were misread; `exclude_specimens` ignored a bare string, `R040031-1` and lower case;
- a reference with no reflection in the measured range scored 0 and could outrank real references.

On synthetic patterns that need none of these fixes the output is identical before and after. The accuracy figures above should not
change, because the seven mislabelled rows already rank the true mineral above the header line, but this is an expectation until
both variants are rerun. The files hashed by the manifests also gained a final newline.
The tests (`tests/test_xrd_phase_identification_skill.py`, 42 cases) and the harness scenarios
(`harness/evals/xrd_phase_identification*`, 10 cases including refusals) are synthetic and offline.

## Limits and next steps

- **Global zero shift only.** Sample displacement scales as cos theta, and anisotropic cell changes, texture and angle-dependent peak
  widths are not modelled. A Le Bail or Rietveld refinement of the top 3 is the natural next step.
- **Name conventions.** In 342 RRUFF DIF files the first-line name, which comes from the structure model, differs from the
  file-name prefix. Results depend on which convention defines "correct".
- **The numbers apply to clean single-phase mineral powders measured on RRUFF instruments.** Validate on lab data before
  relying on the flags' calibration.
