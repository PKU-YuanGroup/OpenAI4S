# Sun–Abraham example

[中文说明](README_zh.md)

95 individuals × ten periods from one public fixed simulation. Point-estimate comparison includes known simulation truth and naive TWFE.

## Files

| File | Purpose |
| --- | --- |
| `candidate_events.csv` | *Generated on demand, not tracked.* Known dates, exposure transitions and exploratory numeric candidates. |
| `cohort_event_att.csv` | Unaggregated Sun–Abraham cohort-event coefficients. |
| `dynamic_comparison.csv` | TWFE, interaction-weighted estimates, simulation truth and support. |
| `event_alignment.csv` | *Generated on demand, not tracked.* Candidate dates compared with independently recorded treatment dates. |
| `event_alignment.json` | *Generated on demand, not tracked.* Window eligibility and exact-date alignment counts; descriptive only. |
| `manifest.json` | *Generated on demand, not tracked.* Skill configuration, transformation provenance and exported-data hashes. |
| `metric-1.png` | Selected individual trajectories and event markers, PNG. |
| `metric-1.svg` | Selected individual trajectories and event markers, SVG. |
| `panel.csv` | *Generated on demand, not tracked.* Processed long panel, source-row positions and current exposure. |
| `sample-coverage.png` | Observed entities per period, using the entire panel, PNG. |
| `sample-coverage.svg` | Observed entities per period, using the entire panel, SVG. |
| `screening_sensitivity.json` | *Generated on demand, not tracked.* Complete two-/three-period screening specifications and candidates. |
| `summary.json` | *Generated on demand, not tracked.* Full-panel coverage, missingness and descriptive summaries. |
| `visualization.json` | Selected/excluded IDs, configuration and diagnostic-figure hashes. |
| `window-readiness.png` | Complete, unfilled-window readiness and variability diagnostics for the full sample, PNG. |
| `window-readiness.svg` | Vector version of the full-sample window-readiness figure. |
| `window_assessment.csv` | *Generated on demand, not tracked.* Coverage, exclusions and diagnostics for each entity, anchor and candidate window. |
| `window_assessment.json` | *Generated on demand, not tracked.* Complete window-audit configuration, summaries, anchor evidence and recommendations. |

Entries marked *generated on demand* are not tracked. From the repository root, `python experiments/did-arxiv-replication/run_experiment.py --output <new directory>/results` writes them byte for byte; [`generated-files.sha256`](../../generated-files.sha256) records their SHA-256, and the [experiment README](../../README.md) gives the command that checks them.

## Directories

- `candidate-review/`: see its bilingual README for contents and scope.
