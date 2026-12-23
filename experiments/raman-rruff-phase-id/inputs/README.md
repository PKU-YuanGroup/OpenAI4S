# Inputs

[中文](README_zh.md)

The spectra are not stored in the repository. `../fetch_inputs.py` extracts the RRUFF zip from `downloads/` into `rruff/`; both are git-ignored.

## Files

| File | Content |
| --- | --- |
| `sources.json` | URL, SHA-256, member counts and citation of the RRUFF zip; the rule that defines the test split. |
| `split_queries.csv` | Test split: 670 RAW spectra, one per mineral with Processed spectra from >= 2 specimens (the lexicographically last specimen that has a RAW file). |
| `split_dev.csv` | Development split: 248 RAW spectra of minerals with >= 3 specimens, from the last specimen with a RAW file that is not a test query. Used only to calibrate the phase-count thresholds. |
