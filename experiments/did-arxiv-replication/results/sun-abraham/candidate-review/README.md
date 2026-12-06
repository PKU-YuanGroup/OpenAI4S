# Candidate trajectory review

[中文说明](README_zh.md)

First four distinct entities among chronologically sorted numerical candidates, explicitly selected based on outcomes. Exposure and candidate dates can differ. Coverage includes all 95 individuals.

## Files

| File | Purpose |
| --- | --- |
| `metric-1.png` | Selected individual trajectories and event markers, PNG. |
| `metric-1.svg` | Selected individual trajectories and event markers, SVG. |
| `sample-coverage.png` | Observed entities per period, using the entire panel, PNG. |
| `sample-coverage.svg` | Observed entities per period, using the entire panel, SVG. |
| `selection.json` | *Generated on demand, not tracked.* Outcome-based candidate-review selection rule and selected IDs. |
| `visualization.json` | Selected/excluded IDs, configuration and diagnostic-figure hashes. |
| `window-readiness.png` | Complete, unfilled-window readiness and variability diagnostics for the full sample, PNG. |
| `window-readiness.svg` | Vector version of the full-sample window-readiness figure. |

Entries marked *generated on demand* are not tracked. From the repository root, `python experiments/did-arxiv-replication/run_experiment.py --output <new directory>/results` writes them byte for byte; [`generated-files.sha256`](../../../generated-files.sha256) records their SHA-256, and the [experiment README](../../../README.md) gives the command that checks them.
