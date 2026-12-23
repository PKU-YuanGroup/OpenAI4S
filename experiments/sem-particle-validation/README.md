# sem-particle-validation

[中文](README_zh.md)

Validates the [sem-particle-analysis](../../skills/sem-particle-analysis/README.md) Skill on human-annotated SEM images from
three labs. Results and their scope are in [REPORT.md](REPORT.md).

| Data | Source | Licence | Used for |
| --- | --- | --- | --- |
| 295 Aversa/NFFA scans with instance masks; 153 expert-verified | [Zenodo 23770920](https://doi.org/10.5281/zenodo.23770920) | CC BY 4.0 | zero-shot, session-grouped fine-tuning, size bands, edge level |
| nPSize SEM: BAM and LNE, 176 images, 12 materials, 5216 outlined particles | [Zenodo 5577401](https://doi.org/10.5281/zenodo.5577401), [5578641](https://doi.org/10.5281/zenodo.5578641), [5578878](https://doi.org/10.5281/zenodo.5578878) | CC0 1.0 | other labs and instruments: detection, size bias, few-shot fine-tuning |

## Run

```bash
python fetch_inputs.py                          # downloads and checks MD5; converts nPSize HDF5 + polygons to PNG + masks
python -P sessions.py                           # acquisition sessions and folds -> results/session_folds.json
python -P run_gpu.py --stages zeroshot,groupcv  # GPU, about 2.5 h on one A40/L40S-class GPU
python -P run_gpu.py --stages aversa,npsize,fewshot   # GPU, about 3 h
python -P analyze.py                            # CPU -> results/summary.json
python -P verify_experiment.py                  # acceptance checks; a missing stage fails (--results DIR, --allow-partial)
```

The stage results are committed, so `run_gpu.py` refuses to overwrite them unless you add `--force`.

Needs numpy, scipy, pillow, h5py, scikit-image and Cellpose >= 4 with a CUDA GPU.

## Files

| File | Content |
| --- | --- |
| `fetch_inputs.py`, `inputs/` | Download, MD5 check, safe extraction and nPSize conversion; see `inputs/README.md`. |
| `sessions.py` | Groups the Aversa scans into acquisition sessions from the info-bar text and assigns whole sessions to 3 folds. |
| `run_gpu.py` | The five GPU stages; every segmentation, fine-tuning and score comes from the Skill kernel. |
| `analyze.py` | Summaries by method, edge level, label tier and particle-size band. |
| `rescore.py` | CPU: rescores the saved masks with the current kernel after checking that an older kernel (`--old-kernel`) reproduces each row. The kernel used for `results/rescore_log.json` was not kept in the repository. |
| `verify_experiment.py` | Acceptance criteria (see REPORT.md). |
| `REPORT.md`, `REPORT_zh.md` | Results and their scope. |
| `.gitignore` | Keeps the inputs, masks, model weights and caches out of git. |
| `results/` | Archived scores, summary and verification; see `results/README.md`. |
