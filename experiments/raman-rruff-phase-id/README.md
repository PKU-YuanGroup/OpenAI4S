# raman-rruff-phase-id

[中文](README_zh.md)

Validates the [raman-phase-identification](../../skills/raman-phase-identification/README.md) Skill on measured RRUFF Raman
spectra, side by side with the shipped [mineral_spectra_analysis](../../skills/mineral_spectra_analysis/README.md) Skill on
the same files. Results and their scope are in [REPORT.md](REPORT.md).

| Data | Source | Used for |
| --- | --- | --- |
| RRUFF Raman `excellent_unoriented.zip` (11479 files, 5854 Processed), downloaded 2026-11-28 | [RRUFF](https://www.rruff.net/zipped_data_files/raman/excellent_unoriented.zip), Lafuente et al. 2015 | library (Processed), queries (RAW) |

## Run

```bash
mkdir -p inputs/downloads                           # put excellent_unoriented.zip there (URL in inputs/sources.json), then
python fetch_inputs.py                              # checks SHA-256, extracts into inputs/rruff/
python -P run_experiment.py --split dev --no-baseline-skill --out rerun/dev   # calibration split, about 15 min
python -P run_experiment.py --split test --out rerun/test                     # held-out split, both Skills, about 1.5 h on one CPU
python -P verify_experiment.py --results rerun     # summary + acceptance checks; exits 1: two accuracy targets fail (REPORT.md)
```

`run_experiment.py` refuses to overwrite the archived `results/`. `python -P verify_experiment.py` alone checks that archive.

**The archive is one step behind the kernel.** The results were produced by the `kernel.py` whose SHA-256 is recorded in
`results/*/environment.json`. Input-handling fixes were made afterwards (listed in REPORT.md) and the RRUFF zip is needed to rerun
them. The verifier compares the recorded hashes with the files and reports the difference as a note.

Needs numpy and scipy; the comparison with mineral_spectra_analysis also needs pybaselines (see
`requirements-analysis.txt`).

## Files

| File | Content |
| --- | --- |
| `fetch_inputs.py`, `inputs/` | SHA-256 check and safe extraction; the two query splits; see `inputs/README.md`. |
| `run_experiment.py` | Builds the library, runs both Skills on single spectra and on 2- and 3-phase mixtures of measured spectra. |
| `verify_experiment.py` | Summaries and the acceptance criteria (written before the test split was run). |
| `requirements-analysis.txt` | Package versions of the archived run. |
| `REPORT.md`, `REPORT_zh.md` | Results and their scope. |
| `.gitignore` | Keeps the downloaded data and caches out of git. |
| `results/` | Archived records, summary and verification; see `results/README.md`. |
