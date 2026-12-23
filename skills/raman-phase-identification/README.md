# raman-phase-identification

[中文](README_zh.md)

Names the mineral or crystalline phase(s) in a measured Raman spectrum from a library that keeps every reference specimen.
It removes the fluorescence baseline, ranks minerals by their best-matching specimen with a margin-based confidence, and
decides from the data whether one, two or three phases are present. The recipe is in [SKILL.md](SKILL.md) and the
reusable code is in [kernel.py](kernel.py).

## Install

A Skill is a directory of files, so installing one is copying that directory
somewhere an agent looks. With Node 18+ and `git` on `PATH` (npm resolves a
`github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install raman-phase-identification --target claude
```

`--target claude` writes to `~/.claude/skills`, `claude-project` to
`./.claude/skills`, `openai4s` to `<data_dir>/user-skills`, and `--dir <path>`
to anywhere you name. The resolved absolute path is printed before anything is
written there, and `--dry-run` stops at that plan. A reinstall refuses to
overwrite a copy you have edited or one it did not install, and `uninstall`
removes only the files it wrote. npm 0.3.0 does not include this recipe. Use the
GitHub installation command above.

Without Node, take the directory itself — and turn it into a `.zip` if an upload
field wants one. The tarball is the whole repository (over 100 MB), and the pipe
is a POSIX shell recipe (macOS, Linux, WSL) that extracts only this directory:

```bash
curl -L https://codeload.github.com/PKU-YuanGroup/OpenAI4S/tar.gz/refs/heads/main \
  | tar -xz --strip-components=2 OpenAI4S-main/skills/raman-phase-identification
python3 -m zipfile -c raman-phase-identification.zip raman-phase-identification
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy
`skills/raman-phase-identification/` out
(`unzip main.zip 'OpenAI4S-main/skills/raman-phase-identification/*'` unpacks
only that directory). If you already run OpenAI4S there is nothing to install —
the wheel ships every bundled Skill, and a bundled Skill takes precedence over a
same-named copy in `<data_dir>/user-skills`. Targets, provenance, and what the
installer refuses to do:
[`tools/skills-installer/`](../../tools/skills-installer/README.md).

## What it does

| Step | Behaviour | Boundary |
| --- | --- | --- |
| Reading | Two-column text (comma, tab or space); RRUFF `##` headers give mineral, specimen and laser. Libraries from a folder or a RRUFF zip on disk. | No vendor binary formats. |
| Library | Every reference spectrum is kept, several per mineral (multi-specimen references). | Accuracy depends on library coverage. |
| Features | 150-1200 cm^-1, 1 cm^-1 grid; ALS baseline; sqrt and a 20 cm^-1 high-pass for matching; unit-area linear spectra for mixtures. | < 60 % coverage is refused. |
| Single phase | Cosine against every spectrum, renormalised within the query's range; mineral = best specimen; margin -> `high` / `moderate` / `low`; flags `ambiguous`, `low_score`, `narrow_range`. | Isostructural families are often confused; report the top 3. |
| Phase count | NNLS on linear spectra for 1, 2 and 3 phases (pairs from the top 30 plus residual-anchored partners); plus partners whose peaks sit on residual peaks; a phase is added only when gain + unique-peak evidence exceeds the dev-calibrated score (0.26, 0.12). NNLS only on the measured range. | Fractions are of Raman intensity, not mass. |

## Validation

[experiments/raman-rruff-phase-id](../../experiments/raman-rruff-phase-id/README.md): 670 measured RRUFF RAW spectra with
the query specimens removed from the library, and 260 two- and three-phase mixtures of measured spectra, against the shipped
`mineral_spectra_analysis` Skill on the same files. Thresholds were calibrated on a separate development split.

- Single phase: top-1 **0.779** (shipped Skill 0.397), top-3 0.887; 93 % reported as one phase (shipped: 4 %).
- Two phases, number given: both named exactly in 0.43 at 50:50 and 0.29 at 70:30 (shipped: 0.19 and 0.16). These are
  below the pre-set targets of 0.45 and 0.30; see the REPORT.
- Auto mode: 69 % of 50:50 and 45 % of 70:30 mixtures reported as mixtures, 7 % of single-phase spectra.
- Three phases: 1.67 of 3 found (shipped: 0.95).
- Mineral missing from the library: a warning in 48 % of cases (13 % false warnings); 29 % still get a confident answer.
- Axis shifted by +5 cm^-1: `axis_offset` raised for 63 % (12 % false flags).
- These are from the third of three runs on the same test split (7 of 9 checks pass); the REPORT gives all three.
- Unit tests: 32 offline tests on synthetic spectra, in `tests/test_raman_phase_identification_skill.py`.

## Files

| File | Content |
| --- | --- |
| [`SKILL.md`](SKILL.md) | The recipe: inputs, run, flags and thresholds, validation, limits. |
| [`kernel.py`](kernel.py) | Reader, preprocessing, multi-specimen library, scoring, ranking, NNLS phase fits and `identify`. |

## Dependencies

numpy and scipy, imported at call time, so the core runtime gains no dependency. No network access is needed.
