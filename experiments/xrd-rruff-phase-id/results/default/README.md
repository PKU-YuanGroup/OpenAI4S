# Results: default

[中文说明](README_zh.md)

Skill defaults (Kalpha doublet lines parsed): top-1 0.846, top-3 0.943, top-5 0.963.

## Files

| File | Purpose |
| --- | --- |
| `predictions.csv` | One row per query: truth, rank1, score, margin, flags, top 5, rank of the truth. |
| `summary.json` | Accuracy, margin-quartile and flag statistics. |
| `library_skipped.json` | DIF files that could not be used, with the reason. |
| `environment.json` | Versions and SHA-256 of split, kernel and runner (machine-dependent, not hashed). |
| `artifact_manifest.json` | SHA-256 of the machine-independent artifacts. |
| `run_log.json` | Wall time (not hashed). |
