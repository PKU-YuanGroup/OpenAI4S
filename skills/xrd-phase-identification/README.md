# xrd-phase-identification

[中文](README_zh.md)

Identifies the single crystalline phase of a measured powder XRD pattern against a library of reference peak lists
in RRUFF DIF format. The recipe is in [SKILL.md](SKILL.md) and the reusable code is in [kernel.py](kernel.py).

## Install

A Skill is a directory of files, so installing one is copying that directory
somewhere an agent looks. With Node 18+ and `git` on `PATH` (npm resolves a
`github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install xrd-phase-identification --target claude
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
  | tar -xz --strip-components=2 OpenAI4S-main/skills/xrd-phase-identification
python3 -m zipfile -c xrd-phase-identification.zip xrd-phase-identification
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy
`skills/xrd-phase-identification/` out
(`unzip main.zip 'OpenAI4S-main/skills/xrd-phase-identification/*'` unpacks only
that directory). If you already run OpenAI4S there is nothing to install — the
wheel ships every bundled Skill, and a bundled Skill takes precedence over a
same-named copy in `<data_dir>/user-skills`. Targets, provenance, and what the
installer refuses to do:
[`tools/skills-installer/`](../../tools/skills-installer/README.md).

## What it does

| Step | Behaviour | Boundary |
| --- | --- | --- |
| Library parsing | First-line mineral name, wavelength, peak table; Kalpha1/Kalpha2 doublet lines with the Kalpha1 intensity; profile-only files skipped with a recorded reason. | Names follow the structure model, which is not always the RRUFF sample name. |
| Wavelength | Every reflection is converted through its d-spacing to the query wavelength (Cu, Mo, ...). | The query wavelength must be supplied by the researcher. |
| Query preprocessing | Interpolation onto a 0.02 deg grid, asymmetric-least-squares background removal inside the measured range, sqrt compression. | Very broad diffraction humps can be removed as background. |
| Matching | Gaussian-broadened references (FWHM 0.25 deg); mean-centred correlation inside the measured range, maximised over a global +-0.3 deg shift. | No anisotropic cell change, sample displacement or texture model. |
| Ranking and flags | Distinct mineral names; `ambiguous` (margin < 0.01), `low_score` (< 0.5), `narrow_range`, `margin_unavailable` (only one mineral to rank), `insufficient_signal` (nothing above the background, no candidates); `exclude_specimens` for held-out tests. | The flags prompt a review. They are not verdicts. Mixtures are not detected (see the REPORT). |

## Files

| File | Content |
| --- | --- |
| [`SKILL.md`](SKILL.md) | Recipe: inputs to confirm, calls, how to read the flags, limits. |
| [`kernel.py`](kernel.py) | DIF parsing, wavelength conversion, ALS background, matching, ranking and flags; numpy/scipy are guarded optional imports. |

## Validation

[experiments/xrd-rruff-phase-id](../../experiments/xrd-rruff-phase-id/README.md): 383 measured RRUFF Cu powder
patterns, each matched against 3009 DIF entries with the query specimen's own entries removed. Results and their
scope are in the experiment's REPORT.md.

## Dependencies

numpy is required, and scipy is required for background removal. Both are imported behind guards, so the core runtime gains no dependency.
No network access is needed.
