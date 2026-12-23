# Results

[中文](README_zh.md)

Archived output of `../run_experiment.py` (one folder per split) and `../verify_experiment.py`. The interpretation is in `../REPORT.md`.

## Files

| File | Content |
| --- | --- |
| `dev/`, `test/` | The third (current) run, per split: `records.csv` (one row per spectrum or mixture; kinds single, mix50, mix70, mix3, absent, offset5: truth, ranking, confidence, flags, auto and known-count phases, explained intensities, gains, unique peaks, unexplained strong peaks, axis offset, and the shipped Skill's ranking and components), `environment.json`, `library_skipped.json`, `run_log.json`. |
| `summary.json` | Metrics per split and spectrum kind, and the dev-derived thresholds. |
| `verification.json` | The acceptance checks and whether each passed. |
