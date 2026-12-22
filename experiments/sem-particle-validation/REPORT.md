# sem-particle-validation report

[中文](REPORT_zh.md)

## Scope

Every number below comes from `skills/sem-particle-analysis/kernel.py`, run by `run_gpu.py` and summarised by `analyze.py`.
The acceptance criteria in `verify_experiment.py` were fixed from development runs before this rerun. 21 of 25 pass: the
original 20 criteria (16 pass; the 4 failures are reported below, and the thresholds were not changed afterwards) plus 5
completeness checks added after the first run (each stage present with the expected entries and image counts, and
`summary.json` equal to a fresh summary of the stage files). A missing stage now fails unless `--allow-partial` is given.

**Rescoring after the first run.** Two scoring defects were found after the first run: instance matching was not one-to-one
(a particle split into two equal halves gave F1 = 1.33), and the touching fraction counted only one member of each
touching pair. Both are fixed in the kernel. `rescore.py` reloaded the saved masks, first confirmed that the archived
kernel reproduces every archived row, then rescored with the fixed kernel (`results/rescore_log.json`):
- **No score changed** on any of the 3031 rows that could be rescored (Aversa 918, nPSize 1056, few-shot 1057). The
  875 few-shot rows of the k = 5 runs keep their archived values: their masks were overwritten by the k = 10 run of the
  same image, so they could not be rescored. `summary.json` is unchanged.
- Only the diagnostics changed: the touching fraction rose by up to 0.44, and `crowded` is newly raised on 27 of the
  153 zero-shot and 25 of the group-CV Aversa images.
- `score_partial` now also reports `outline_coverage_iou50` (one predicted instance may cover several outlines); the
  `recall_iou50` used everywhere is one-to-one instance recall.

- **Aversa/NFFA** (one lab, many sessions): scored on the 153 expert-verified scans. Score = mean of Dice, F1 at IoU 0.5, count within 15 % and median ECD within 15 %.
- **Session grouping:** the metadata has no session field. Scans whose info-bar text pixels overlap with Jaccard >= 0.9 form one session (33 sessions). Whole sessions go to one of 3 folds, so no scan is scored by a model that saw its session. A random split overstates fine-tuning (0.973 vs 0.948 in development runs).
- **nPSize** (BAM and LNE, other instruments and materials): only isolated particles are outlined, so the scores are per outlined particle: recall at IoU 0.5, mean IoU and the per-image median ECD bias.

## Aversa: zero-shot vs session-grouped fine-tuning

| Particles (label median ECD) | n scans | zero-shot F1 | fine-tuned F1 (out of fold) |
| --- | ---: | ---: | ---: |
| < 10 px | 20 | 0.41 | 0.92 |
| 10–40 px | 86 | 0.85 | 0.97 |
| >= 40 px | 47 | 0.77 | 0.94 |
| all (score) | 153 | 0.712 | 0.930 |
| manual-only labels (score) | 39 | 0.820 | 0.958 |

- Fine-tuning holds on the labels drawn without model assistance (0.958), so it is not just learning the assisting model.
- Zero-shot fails below 10 px. In development runs, upscaling 3x raised F1 only to 0.47. The Skill flags `small_particles` and recommends fine-tuning.

## Edge level is the annotators' convention

`refine_boundary` puts every edge at `bg + level x (plateau - bg)`, measured locally per particle.

| Labels | Level that reproduces them | Median size bias at that level |
| --- | --- | --- |
| Aversa (fine-tuned model) | 0.2 | −0.8 % |
| nPSize BAM (zero-shot / Aversa model) | 0.5 | −0.6 % / −0.5 % |
| nPSize LNE (zero-shot / Aversa model) | 0.5 | +0.5 % / +0.9 % |

Without the explicit edge, the Aversa-trained model sizes nPSize particles +8.7 % (BAM) and +12.9 % (LNE) too large: it learned the Aversa annotators' edge. With level 0.5, 88–100 % of nPSize images are within 5 % of the labels' median size. Zero-shot recall is 0.988 (BAM) and 0.995 (LNE) on the raw masks; after the 0.5 edge it is 0.967 (BAM) and 0.995 (LNE), and the edge-corrected median size bias of matched particles is −0.6 % (BAM) and +0.5 % (LNE).

## Few-shot fine-tuning on nPSize

Per lab, k = 5 or 10 random images (partial outlines merged with zero-shot instances), starting from Cellpose-SAM or the Aversa model, scored on that lab's other images with edge level 0.5.

| Lab, k | recall (cpsam / Aversa init) | median size bias | zero-shot + edge on the same images: recall |
| --- | --- | --- | --- |
| BAM, 5 | 0.941 / 0.933 | −0.8 % / −0.7 % | 0.963 |
| BAM, 10 | 0.945 / 0.941 | −0.8 % / −0.7 % | 0.960 |
| LNE, 5 | 0.986 / 0.997 | +0.2 % / +0.3 % | 0.994 |
| LNE, 10 | 0.997 / 0.997 | +0.5 % / +0.4 % | 0.994 |

**The 4 BAM checks fail** (recall >= 0.95 was required). The size bias is within 1 %, but few-shot fine-tuning is below zero-shot plus the edge on the same images. For separated particles of >= 10 px, fine-tuning does not help; SKILL.md now says to fine-tune only for `small_particles` or `crowded`.

## Limits

- Two annotation conventions and three labs. Other detectors (in-lens, BSE), charging or thin shells move the plateau, so check overlays.
- nPSize outlines only isolated particles; it does not test crowded scenes.
- The flags are a screen, not a quality check. On Aversa, 14 of the 20 images with an annotated median below 10 px were
  flagged `small_particles` and 5 more `few_particles` / `no_particles`; one image with no flag had F1 = 0 (scan
  L2_00f4f3df56e9b433826d81425f07daa1: larger, wrong objects, predicted median 16 px). Review overlays even when no flag is raised.
- The fine-tuned Aversa score is 0.930 here and 0.940 in the development run (different fold assignment and GPU nondeterminism); differences of 0.01 are not meaningful.
