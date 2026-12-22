# trpl-tcspc-validation

[中文](README_zh.md)

Validates the [trpl-decay-analysis](../../skills/trpl-decay-analysis/README.md) Skill on measured TCSPC photoluminescence
decays. Results and their scope are in [REPORT.md](REPORT.md).

| Data | Source | Licence | Used for |
| --- | --- | --- | --- |
| 15 PicoQuant decays: FAPbI3, SnO2/FAPbI3, Spiro/FAPbI3; 2 ns bins | [Zenodo 14231027](https://doi.org/10.5281/zenodo.14231027), Kober-Czerny et al., PRX Energy 2025 | CC BY 4.0 | pile-up vs the authors' values, t(1/e) definitions, flags, global rate-equation fit |
| Cs0.1FA0.9PbI3, 7 temperatures, 25 ps bins (optional) | [University of Bath research data 715](https://researchdata.bath.ac.uk/715/) | see the record | tail fit and t(1/e) against an independent reference implementation |

## Run

```bash
python fetch_inputs.py                       # downloads TRPL_Data.zip (288 MB), checks MD5, extracts the Seo_* files
python -P run_experiment.py --stages oxford,bath --out new_run   # minutes; refuses to overwrite existing stages
python -P run_experiment.py --stages rate --out new_run          # hours on one CPU (about 10 rate-equation fits per model)
python -P verify_experiment.py --results new_run                 # acceptance checks; a missing stage fails
python -P coverage_simulation.py                                 # t(1/e) interval coverage on simulated decays
```

Needs numpy and scipy. Put the Bath file in `inputs/downloads/` by hand to run that stage. Without it, the stage is skipped.

## Files

| File | Content |
| --- | --- |
| `fetch_inputs.py`, `inputs/` | Download, MD5 check and safe extraction; see `inputs/README.md`. |
| `inputs/bath_reference.json` | Values from an independent reference workflow for the Bath file. |
| `run_experiment.py` | The three stages; every number comes from the Skill kernel. |
| `verify_experiment.py` | Acceptance criteria (see REPORT.md). |
| `coverage_simulation.py` | Coverage of the t(1/e) interval on simulated decays (about 15 s per row; see REPORT.md). |
| `REPORT.md`, `REPORT_zh.md` | Results and their scope. |
| `.gitignore` | Keeps the downloaded inputs and caches out of git. |
| `results/` | Archived `oxford.json`, `bath.json`, `rate.json` and `verification.json`. |
