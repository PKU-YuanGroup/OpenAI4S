# Results

[中文说明](README_zh.md)

Held-out top-1 0.846 (default) / 0.836 (reference); all 20 verification checks passed. See `../REPORT.md` for scope.

## Files

| File | Purpose |
| --- | --- |
| `mixture_flag_calibration.json` | Mixture-flag test on 383 single phases and 383 two-phase mixtures (negative result). |
| `xrd_id_heldout.csv` | Output of the original reference workflow (383 queries: truth, rank 1, scores, rank of truth, top 5); check 20 compares `reference/predictions.csv` with it. |
| `verification.json` | Recomputed metrics, hash checks and rerun comparison. |

## Directories

- `default/`: Skill defaults; see its bilingual README.
- `reference/`: original reference workflow (`parse_doublets=False`); see its bilingual README.
