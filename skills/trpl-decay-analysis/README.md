# trpl-decay-analysis

[中文](README_zh.md)

Analyses time-resolved photoluminescence decays measured by TCSPC. It checks the acquisition, reports model-free lifetimes with
their definition and uncertainty, and fits multi-exponential tails. For thin films measured at several fluences or from both
faces, it also fits a global rate-equation model and decides whether k2 is reportable. The recipe is in [SKILL.md](SKILL.md)
and the reusable code is in [kernel.py](kernel.py).

## Install

A Skill is a directory of files, so installing one is copying that directory
somewhere an agent looks. With Node 18+ and `git` on `PATH` (npm resolves a
`github:` spec through it), and nothing cloned:

```bash
npx github:PKU-YuanGroup/OpenAI4S install trpl-decay-analysis --target claude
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
  | tar -xz --strip-components=2 OpenAI4S-main/skills/trpl-decay-analysis
python3 -m zipfile -c trpl-decay-analysis.zip trpl-decay-analysis
```

The click-through form of that same download is the
[repository zip](https://github.com/PKU-YuanGroup/OpenAI4S/archive/main.zip),
which is also the route to take on Windows: extract it and copy
`skills/trpl-decay-analysis/` out
(`unzip main.zip 'OpenAI4S-main/skills/trpl-decay-analysis/*'` unpacks only that
directory). If you already run OpenAI4S there is nothing to install — the wheel
ships every bundled Skill, and a bundled Skill takes precedence over a
same-named copy in `<data_dir>/user-skills`. Targets, provenance, and what the
installer refuses to do:
[`tools/skills-installer/`](../../tools/skills-installer/README.md).

## What it does

| Step | Behaviour | Boundary |
| --- | --- | --- |
| Reading | PicoQuant `.dat` exports (header: sync rate, signal rate, bin width), or two-column text. | Other vendors: export two columns and give the rates (`sync_hz`, `signal_cps`). Decimal commas are read. A time axis that is not evenly spaced is refused. |
| Acquisition checks | Pile-up % = signal / sync rate. Pre-pulse window: decaying (inter-pulse carry-over) vs flat and high (dark counts). Truncated decay. | Flags prompt a review. They do not correct the data. |
| Model-free metrics | t(1/e) by a monotone (isotonic) fit, the raw first crossing, or smoothing, each with a Poisson-bootstrap 95 % interval. Integral/peak. | No IRF deconvolution. |
| Tail fit | Poisson maximum likelihood, 1-4 exponentials plus a background, chosen by BIC (Δ > 10). ⟨τ⟩int, ⟨τ⟩amp, bootstrap errors, sensitivity to the start time. | The start must lie after the IRF. |
| Rate-equation fit | 1-D film: diffusion, surface recombination on both faces, shallow trap, doping. Global over fluences and faces. Verdict from grid convergence, known-truth recovery on the same design, residual/noise and a profile likelihood. | Model-conditional. No photon recycling, fields or ion motion. |

## Validation

- **Bath 715 (Cs0.1FA0.9PbI3, 7 temperatures, 25 ps bins):**
  - The tail fit reproduces an independent reference implementation: same component count, and ⟨τ⟩ within 0.02 ns.
  - The reference t(1/e) values fall inside the isotonic intervals, or within one 25 ps bin of them (290 K).
- **Oxford FAPbI3 / SnO2 / Spiro half-stacks** (Zenodo 14231027, Kober-Czerny et al. 2025, 15 curves):
  - Pile-up % matches the authors' column on all 11 curves they report.
  - Isotonic and raw t(1/e) agree on high-count curves. The 4 low-count slow curves are flagged `t_1e_definition_sensitive`.
- **Known-truth recovery** with the Oxford design (2 fluences x 2 faces, trap model, 10 % noise): k2 is recovered within 1.3 %, and the 95 % profile interval covers the truth. This and the rows below come from the kernel before the fixes listed in the report.
- **The Oxford measured curves:**
  - All three models (bulk, transport, traps) are flagged `misspecified`: the residual is 64x, 37x and 28x the noise, so no k2 is reported.
  - The trap fit needed a 120-cell grid; the default 60 cells failed the grid check and was refined automatically.
  - Details: [experiments/trpl-tcspc-validation/REPORT.md](../../experiments/trpl-tcspc-validation/REPORT.md).
- 53 offline unit tests, in `tests/test_trpl_decay_analysis_skill.py`, on synthetic decays with known answers.

## Files

| File | Content |
| --- | --- |
| [`SKILL.md`](SKILL.md) | The recipe: reading, acquisition checks, t(1/e), tail fit, rate-equation fit and its verdicts, limits. |
| [`kernel.py`](kernel.py) | Parsers, flags, isotonic t(1/e) with Poisson bootstrap, Poisson-MLE tail fit, 1-D film solver, `assess_rate_fit`. |

## Dependencies

numpy and scipy, imported behind guards, so the core runtime gains no dependency. No network access is needed.
