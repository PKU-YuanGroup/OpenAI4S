---
name: xrd-phase-identification
description: Identify the crystalline phase of a measured powder X-ray diffraction pattern against a reference peak-list library (RRUFF DIF format). Remove the background, convert every reference through d-spacings to the query wavelength, score with a shift-tolerant correlation, rank minerals, and flag isostructural ambiguity and low-confidence matches. Single-phase identification only; not quantitative phase analysis or refinement.
title: XRD phase identification
origin: openai4s
category: spectroscopy
capabilities:
  network:
    mode: none
    domains: []
---

# Powder XRD phase identification

Use for a measured powder pattern (2-theta vs counts) whose phase should be named from a library of reference
peak lists. Call the reusable `kernel.py` sidecar. Do not re-implement the matcher, and do not hand-pick peaks.

## 1. Establish the inputs

Before matching, obtain the following, and ask the researcher when any is missing or ambiguous:

- **Radiation / wavelength of the query.** RRUFF DIF files list 2-theta for their own wavelength (Cu 1.541838 A, some
  Mo). The kernel always converts through d-spacings, but it needs the *query* wavelength (`build_library(..., wavelength=)`).
  Never assume Cu if the instrument record says otherwise.
- **The reference library.** It must be a folder of DIF files. Names come from the first line of each file, which is the
  mineral of the structure model. In RRUFF, 342 files have a first-line name that differs from the file-name prefix. Use
  one convention throughout and state it.
- **What counts as an answer.** The kernel ranks mineral names. Isostructural families (garnets, spinels, feldspars,
  jarosite/alunite, apatites, tourmalines) differ mostly by cell size and intensities, so rank1 vs rank2 is often
  close to a coin toss. Report the top 3 together with the margin.

## 2. Run

```python
import os
from importlib import import_module
host.load_skill("xrd-phase-identification")
xrd = import_module("xrd-phase-identification.kernel")

entries = [xrd.parse_dif(open(p, encoding="latin1").read(), source=os.path.basename(p)) for p in dif_paths]
lib = xrd.build_library(entries, wavelength=xrd.CU_KALPHA_MEAN)   # query wavelength
x, y = xrd.read_xy(open(pattern_path, encoding="latin1").read())
res = xrd.identify(x, y, lib)            # exclude_specimens=[...] for held-out tests
res["candidates"][:3], res["margin"], res["flags"]
```

`lib.skipped` lists the library files that could not be used: profile-only files, files that hold several DIF records (split
them first) and files with no reflection in range.
Report how many were skipped. `identify` raises `ValueError` for fewer than 50 points, for non-finite values, or for less than
10 deg of overlap with the grid. Report the refusal rather than padding the data.

## 3. Interpret the flags

| flag | meaning | what to do |
| --- | --- | --- |
| `ambiguous` | rank1 - rank2 < 0.01 | Report the family and the top 3. Held-out top-1 is only 51 % in this group (13 % of queries) |
| `low_score` | rank1 score < 0.5 | Check the wavelength first: a pattern from another X-ray tube usually scores low, though a simple structure with few lines may not. Then consider poor crystallinity, strong texture, or a phase missing from the library. It is no sign of a mixture: simulated mixtures raised it no more often than single phases (17 % against 20 %). Do not report a single answer as certain |
| `narrow_range` | < 30 deg of measured overlap | Few reflections. Treat the match as tentative |
| `margin_unavailable` | only one mineral could be ranked; `margin` is None | No comparison was possible. Do not call the match confident |
| `insufficient_signal` | a constant pattern: nothing above the background; no candidates | Check the file and the measurement; do not report a phase. Pure noise still gets a ranking, with `low_score` |

Mixtures are not flagged. On two-phase mixtures synthesised by adding measured RRUFF patterns, the score does not separate them from single phases, and neither does the intensity left unexplained by rank 1. Rank 1 is one component in 88 % of cases. If a mixture is plausible, say so and fit the top candidates jointly.

Validated on 383 measured RRUFF Cu powder patterns, with the query specimen's own DIF removed: top-1 0.846, top-3 0.943,
top-5 0.963. Top-1 by margin quartile, lowest to highest: 0.51 / 0.89 / 0.98 / 1.00. These are numbers for clean
single-phase mineral powders, not for multiphase or nanocrystalline samples.

## 4. Limits (state them in the report)

- Single phase only. Impurity peaks lower the score and can favour a reference with many lines.
- Only a global 2-theta shift (+-0.3 deg) is searched. Anisotropic cell changes, sample-displacement errors (cos-theta
  dependent), preferred orientation and peak-shape variation are not modelled. The sqrt compression only softens texture.
- Broad humps (amorphous or nanocrystalline material) can be removed as background. When the measured peaks are much wider than
  0.25 deg, rebuild the library with their width, `build_library(entries, wavelength=..., fwhm=1.0)`, and compare the scores.
- Use a Rietveld or Le Bail refinement of the top candidates when the decision matters.
