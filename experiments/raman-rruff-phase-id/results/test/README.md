# test

[中文](README_zh.md)

Held-out test split, third run (670 RAW spectra, 260 mixtures, 670 absent, 670 offset5); the shipped Skill is run on the single spectra and mixtures.

## Files

| File | Content |
| --- | --- |
| `records.csv` | One row per spectrum or mixture (columns described in `../README.md`). |
| `environment.json` | Package versions, library size, configuration and the kernel, runner and split hashes. |
| `library_skipped.json` | Library files that could not be used. |
| `run_log.json` | Run time. |
