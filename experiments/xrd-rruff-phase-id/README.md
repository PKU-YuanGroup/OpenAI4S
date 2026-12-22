# Held-out phase identification of measured RRUFF powder XRD patterns

[中文](README_zh.md)

Validates the [xrd-phase-identification](../../skills/xrd-phase-identification/SKILL.md) Skill on public measured data.
Findings and scope are in [REPORT.md](REPORT.md).

## Inputs (not redistributed)

`inputs/sources.json` pins the three RRUFF powder zips (SHA-256, size, member count) and the query-selection rule.
RRUFF serves the zips behind a browser check, so download them by hand into `inputs/downloads/`, then:

```bash
python fetch_inputs.py            # verifies SHA-256, extracts DIF/ and XY_RAW/ to inputs/rruff/, rejects unsafe members
```

`inputs/split_queries.csv` lists the 383 query patterns: measured Cu powder XY_RAW files, one per mineral, restricted to
minerals that also have a DIF entry from a different RRUFF specimen. A newer RRUFF release changes the hashes, and
`fetch_inputs.py` then stops unless `--allow-mismatch` is given. Results from another release are not comparable.

## Run

```bash
pip install -r requirements-analysis.txt      # numpy, scipy (versions of the archived run)
bash run_all.sh                                # ~25 min on one CPU, offline
```

| Script | Output |
| --- | --- |
| `run_experiment.py --variant default` | `results/default/`: Skill defaults |
| `run_experiment.py --variant reference` | `results/reference/`: `parse_doublets=False`, the original reference workflow |
| `calibrate_mixture_flag.py` | `results/mixture_flag_calibration.json`: can two-phase mixtures be flagged? (no) |
| `verify_experiment.py` | `results/verification.json`: metrics recomputed from predictions, hashes, full rerun |

Each `results/<variant>/` folder holds `predictions.csv` (one row per query: truth, rank1, score, margin, flags, top 5,
rank of the truth), `summary.json`, `library_skipped.json` (unusable DIF files and why), `environment.json` (versions
and hashes of the inputs, kernel and runner) and `artifact_manifest.json`. The runners refuse to overwrite existing results.

## Files

| File | Purpose |
| --- | --- |
| `.gitignore` | Keeps the downloaded RRUFF zips and extracted files (`inputs/rruff/`, `inputs/downloads/`) out of the repository. |
| `fetch_inputs.py` | Verifies the hand-downloaded RRUFF zips against `inputs/sources.json` and extracts them safely. |
| `run_experiment.py` | Held-out identification of the 383 queries with the Skill (`--variant default` or `reference`). |
| `calibrate_mixture_flag.py` | Tests whether two-phase mixtures can be flagged (they cannot); kept for reproducibility. |
| `verify_experiment.py` | Recomputes metrics, checks hashes, reruns both variants and compares artifacts, and compares the reference variant with `results/xrd_id_heldout.csv`. |
| `run_all.sh` | Runs the three scripts above in order, then verification. |
| `requirements-analysis.txt` | numpy / scipy versions of the archived run. |
| `REPORT.md` / `REPORT_zh.md` | Findings, scope and limits. |

## Directories

- `inputs/`: pinned sources and the query list; see its bilingual README.
- `results/`: archived outputs and verification; see its bilingual README.
