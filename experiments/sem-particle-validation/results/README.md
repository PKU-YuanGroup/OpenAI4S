# Results

[中文](README_zh.md)

Archived output of the experiment scripts. Masks (`masks/`) and model weights (`models/`) are written here too but are git-ignored. The interpretation is in `../REPORT.md`.

## Files

| File | Content |
| --- | --- |
| `session_folds.json` | Session threshold, session sizes and the 3 folds of scan ids. |
| `zeroshot.json`, `groupcv.json` | Per Aversa scan and edge variant: Dice, F1 at IoU 0.5, counts and median ECD (prediction and labels). |
| `aversa_model.json` | Location of the model fine-tuned on all Aversa scans, relative to this folder. |
| `npsize.json`, `fewshot.json` | Per nPSize image, method and edge variant: recall at IoU 0.5, mean IoU, ECD error and bias over the outlined particles. |
| `summary.json` | Output of `../analyze.py`. |
| `rescore_log.json` | Per stage: rows reproduced by the archived kernel and rescored with the fixed kernel; see `../REPORT.md`. The `note` was added by hand. |
| `verification.json` | The acceptance checks and whether each passed. |
