# sem-particle-analysis

[中文](README_zh.md)

Segments particles in SEM images and reports counts and size distributions in nm. The particle edge is placed at an explicit,
model-independent intensity level, so sizes do not depend on which annotators a model was trained on. The recipe is in
[SKILL.md](SKILL.md) and the reusable code is in [kernel.py](kernel.py).

## Install

A Skill is a directory of files, so installing one is copying that directory
somewhere an agent looks. With Node 18+ and `git` on `PATH` (npm resolves a
`github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install sem-particle-analysis --target claude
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
  | tar -xz --strip-components=2 OpenAI4S-main/skills/sem-particle-analysis
python3 -m zipfile -c sem-particle-analysis.zip sem-particle-analysis
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy
`skills/sem-particle-analysis/` out
(`unzip main.zip 'OpenAI4S-main/skills/sem-particle-analysis/*'` unpacks only
that directory). If you already run OpenAI4S there is nothing to install — the
wheel ships every bundled Skill, and a bundled Skill takes precedence over a
same-named copy in `<data_dir>/user-skills`. Targets, provenance, and what the
installer refuses to do:
[`tools/skills-installer/`](../../tools/skills-installer/README.md).

## What it does

| Step | Behaviour | Boundary |
| --- | --- | --- |
| Info bar | Removes burned-in bars: a near-white band (content may continue below it), or a bottom panel with uniform fill. | Other layouts: crop before calling. |
| Instances | Cellpose-SAM at native resolution (GPU); classical CPU fallback (flattened background, adaptive threshold, distance watershed). | The CPU fallback is for sparse, separated particles only and was tested only on synthetic images. |
| Diagnostics | Median ECD in px, touching fraction, count → `small_particles`, `crowded`, `few_particles`. | Decides whether zero-shot is trustworthy or fine-tuning is needed. |
| Edge convention | `refine_boundary(level)` places each particle edge at background + level x (plateau - background) on the local profile. | Fixes the convention, not the truth. Charging halos and edge brightening move the plateau. |
| Measurements | Per-particle area, ECD, length and width (Feret), ellipse axes, aspect, solidity in px and nm. Border particles are excluded. Median/mean/D10/D90 with bootstrap intervals. | 2-D projections. Pass `bar` to exclude particles cut by the info bar too. |
| Fine-tuning | Few-shot Cellpose-SAM on the researcher's images. Partial outlines are merged with zero-shot instances. | GPU; about 15 min for 5-10 images. |
| Scoring | Full annotations (Dice, F1@IoU0.5, counts, median ECD) or partial ones (per annotated particle). | |

## Validation

- **Aversa/NFFA set** (Zenodo 23770920, 153 expert-verified scans, 33 acquisition sessions found from the info bars):
  - Zero-shot score: 0.71.
  - Session-grouped 3-fold fine-tuning, out-of-fold: 0.93 overall and 0.958 on manual-only labels.
  - Without a flag from `diagnose` (49 scans), zero-shot F1 is 0.84 on average but below 0.5 on 4 scans, so the overlay has to be checked every time.
  - Zero-shot fails on particles smaller than 10 px (F1 0.41). Upscaling does not fix this (0.47 at 3x, development runs); fine-tuning does (0.92).
- **nPSize** (Zenodo 5577401/5578641/5578878; BAM and LNE, 176 SEM images, 12 materials, 5216 outlined particles):
  - Zero-shot detection recall is 0.99.
  - Without the edge convention, a model fine-tuned on Aversa sizes particles +9 % (BAM) and +13 % (LNE) too large.
  - With `level=0.5`, the median size bias is -0.6 % (BAM) and +0.5 % (LNE) for zero-shot, and -0.5 % / +0.9 % for the Aversa model. 88-100 % of images are within 5 %.
- **The edge level is the annotators' convention:** `level=0.2` reproduces the Aversa labels (-0.8 %), and 0.5 reproduces the nPSize labels.
- **Few-shot fine-tuning on nPSize** (5 or 10 images of one lab): size bias within 1 % with the 0.5 edge, but BAM recall 0.93-0.945, below the pre-set 0.95 and below zero-shot on the same images (0.96). On LNE it passes (0.99-1.00). For separated particles, zero-shot plus the edge is enough.
- Full rerun: [experiments/sem-particle-validation](../../experiments/sem-particle-validation/README.md).
- The archived validation was run before the last kernel fixes; see "Kernel fixes after the archived run" in its [REPORT.md](../../experiments/sem-particle-validation/REPORT.md).
- Unit tests: 27 offline tests on synthetic images, in `tests/test_sem_particle_analysis_skill.py`.

## Files

| File | Content |
| --- | --- |
| [`SKILL.md`](SKILL.md) | The recipe: info bar, segmentation, diagnostics, edge convention, fine-tuning, limits. |
| [`kernel.py`](kernel.py) | Info-bar detection, Cellpose-SAM and classical segmentation, diagnostics, `refine_boundary`, particle table, bootstrap summary, partial-label merge, fine-tuning and scoring. |

## Dependencies

- numpy and scipy, imported at call time.
- Cellpose >= 4, its pretrained weights and a CUDA GPU for the Cellpose-SAM path. Run it on a GPU host through `host.compute`: the weights download on first use, and the analysis kernel has no network.
