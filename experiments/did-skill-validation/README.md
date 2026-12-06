# Synthetic DiD Skill validation

[中文说明](README_zh.md)

This offline experiment executes the actual `skills/did-analysis/kernel.py` sidecar and independently checks its arithmetic against statsmodels and SciPy. Six prespecified data-generating processes cover a known effect, a null, violated pretrends, correlated cluster noise, triple differences and heterogeneous staggered adoption. The report retains finite-cluster calibration problems instead of turning statistical rates into pass gates.

## Reproduce

Use an analysis Python environment with the optional packages in `requirements-analysis.txt`. The OpenAI4S core receives no dependency. Preserved `inputs/` and `results/` are immutable: the runner refuses an existing output directory's input or result subdirectory; the verifier refuses an existing audit report.

```bash
python experiments/did-skill-validation/run_experiment.py --output /tmp/did-new-bundle --plots
(cd /tmp/did-new-bundle && shasum -a 256 -c) < experiments/did-skill-validation/generated-files.sha256
python experiments/did-skill-validation/verify_experiment.py --bundle /tmp/did-new-bundle --replay
```

The 16 CSV/JSON data files under `inputs/` and `results/` that a rerun reproduces byte for byte are not tracked. `generated-files.sha256` lists them with the SHA-256 that `results/artifact_manifest.json` also records, and the `shasum` line checks a fresh bundle against it (`sha256sum -c` works the same way). The README pairs under `inputs/` and `results/` are run output whose hashes `results/artifact_manifest.json` records, so they stay byte-identical and still list the untracked files. The verifier reads a complete bundle, so give it a fresh one with `--bundle`; run on this directory, it stops at the first untracked input. Choose fresh `/tmp` paths on subsequent runs. `--plots` executes the Skill's guarded optional matplotlib renderer. A replay runs the actual Skill again in a temporary directory and compares every preserved deterministic artifact, including the SVG and PNG when requested. Byte comparison assumes the recorded Python/package/font environment; independent numerical comparison uses explicit tolerances. Source files are hashed before execution and checked again before a manifest is finalized.

## Contents

| Entry | Purpose |
| --- | --- |
| `prespecification.json` | DGPs, assignment clusters, event dates, estimands, fixed seeds, simulation size and inference scope set before running. |
| `requirements-analysis.txt` | Versions used for independent numerical analysis and optional plotting. |
| `run_experiment.py` | Generate and save inputs, execute the actual Skill APIs and pipeline, preserve requested refusals, and freeze checksums. |
| `verify_experiment.py` | Independently recompute regressions, full joint covariance, t/F inference, all Monte Carlo decisions, artifact hashes and replay. |
| `REPORT.md` | Scientific findings, calibration limitations and exact replication scope. |
| `REPORT_zh.md` | Chinese scientific report. |
| `generated-files.sha256` | SHA-256 of the 16 untracked data files, as `shasum -a 256` lines relative to this directory. |
| `inputs/` | Six long-form example panels plus all 512 simulated panels in a lossless wide CSV, all generated on demand. |
| `results/` | Skill results, pipeline exports/diagnostics, retained refusals, Monte Carlo summaries, environment and independent audit; the data files a rerun reproduces are generated on demand. |

The historical `experiments/did-arxiv-replication/` archive is not an input and is not modified. This experiment supplies synthetic validation, not an empirical causal claim or a full conditional/doubly robust Callaway–Sant'Anna bootstrap replication.

The current artifact manifest SHA-256 is `e3c89d3b6fb855b04dcd54efd9bc7b18bb4994e9ddfb6c91ba3861c8057bc454`. After the origin/category and deterministic validation-order maintenance update, the actual runner and full independent replay passed **12,238 checks with zero failures**. All input, numeric and plot files remain byte-identical to `ab9cfc48`; only source/environment manifests and the audit report were refreshed. See `REPORT.md` for current hashes and refresh provenance.
