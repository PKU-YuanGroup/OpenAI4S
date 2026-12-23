---
name: sem-particle-analysis
description: Segment particles in scanning electron microscope (SEM) images and report counts and size distributions in nm. Exclude the info bar; segment with Cellpose-SAM (GPU) or a classical CPU fallback; diagnose the image regime (particle size in pixels, crowding); put each particle edge at an explicit, model-independent intensity level; report ECD, shape and bootstrap intervals; fine-tune Cellpose-SAM on a few of the researcher's own labelled images when the regime needs it; score against full or partial annotations.
title: SEM particle analysis
origin: openai4s
category: microscopy
requirements: [gpu]
capabilities:
  network:
    mode: none
    domains: []
---

# SEM particle analysis

Use for SEM micrographs of particles (nanoparticles, powders, colloids) when the researcher needs counts, sizes or shapes.
Call the reusable `kernel.py` sidecar. Do not re-implement the edge definition, and do not size particles by eye.

## 1. Establish the inputs

- **Pixel size (nm/px).** Read it from the instrument metadata (TIFF tags, the info bar's "Width = ..." field, or a scale
  bar measured by the researcher). Never guess it. Without it, report px only.
- **What counts as the particle edge.** This is a convention. The kernel's `level` (0..1) is the fraction of the way from the
  local background to the particle plateau. On the validation data, 0.5 matched metrology outlines (nPSize, BAM/LNE),
  and 0.2 matched the Aversa/NFFA annotators, who draw wider edges. Different levels give different sizes: 0.2 and 0.5
  differ by about 9–13 % on the validation images. Ask which convention the comparison needs. The default is 0.5. Always report the level used.
- **Which particles to measure.** Agglomerates as one object or split? Border-touching particles are excluded by default.
- **GPU.** Cellpose-SAM needs a CUDA GPU, cellpose >= 4 and its pretrained weights, which it downloads on first use. The
  analysis kernel has no network, so run `segment_cpsam` and `finetune_cpsam` as a job on a GPU host through
  `host.compute` (see the `remote-compute-ssh` / `remote-compute-nvidia` skills): submit the images, a copy of this
  Skill's `kernel.py` and a short script, and save the label arrays with `np.savez_compressed`. They also run locally
  when the weights are already on a machine with a GPU. Everything else runs in the analysis kernel.
- **No GPU at all.** `segment_classical` is a fallback for sparse, well-separated particles. It has only been tested on
  synthetic images, so check its overlay on every image.

## 2. Run

```python
from importlib import import_module
host.load_skill("sem-particle-analysis")
sem = import_module("sem-particle-analysis.kernel")

bar = sem.info_bar_rows(img)                   # check these rows on the image; pass your own mask if they are wrong
model = sem.load_cpsam()                       # GPU: zero-shot cpsam; or sem.load_cpsam("path/to/finetuned")
lab = sem.segment_cpsam(img, model, bar=bar)   # GPU: native resolution; info-bar rows removed
diag = sem.diagnose(lab)                       # median ECD px, touching fraction, flags
lab = sem.refine_boundary(img, lab, level=0.5) # explicit edge convention
table = sem.particle_table(lab, pixel_size_nm=px_nm, bar=bar)  # drops particles cut by the image border or the bar
summary = sem.size_summary(table, key="ecd_nm")   # without a pixel size: key="ecd_px" (raises otherwise)
```

`refine_boundary` warns when particles keep the segmentation's own edge, because neighbours leave no background ring
around them or they have no contrast to it. Report that number: those sizes do not follow `level`.

Run at native resolution. Downscaling made every method worse. Upscaling small particles did not rescue zero-shot
on Aversa: F1 0.41 -> 0.47 at 3x in development runs, against 0.92 after fine-tuning.

## 3. Decide from the diagnostics

| flag / situation | evidence | what to do |
| --- | --- | --- |
| none: separated particles, median ECD >= 10 px | nPSize (2 labs, 12 materials): zero-shot recall 0.99 on raw masks (0.97 BAM / 0.995 LNE after the 0.5 edge), and with the 0.5 edge the median size bias of matched particles is +0.5 % (LNE) and -0.6 % (BAM). Aversa, 49 of 153 images without a flag: zero-shot F1 0.84, but below 0.5 on 4 of them (three were large particles split into many pieces) | Report once the overlay agrees with the image |
| `small_particles` (median ECD < 10 px) | Aversa: zero-shot F1 0.41 on the 20 images whose labels have a median ECD below 10 px, 0.60 on the 17 with this flag | Fine-tune (section 4), or image at higher magnification |
| `crowded` (> 30 % touching) or textured substrate | Aversa, 78 of 153 images flagged: zero-shot F1 0.81, fine-tuned 0.94 with session-held-out CV (raw masks), trained on 176-177 scans | Fine-tune. Start with 5-10 of the researcher's images and check held-out ones: so few images have not been tested on crowded fields |
| `few_particles` (< 20) | Aversa, 16 images with this flag alone: zero-shot F1 0.56, and 5 of them really hold 20 or more particles | Check the overlay for missed particles first. If the count is right, report the bootstrap intervals and image more fields |
| `no_particles` | Aversa, 2 images: both hold 26 or more labelled particles | The segmentation failed; do not report "none". Fine-tune, or image at higher magnification |

Always inspect an overlay of the final labels before reporting, **including images with no flag**. The flags are a
screen computed from the segmentation itself, not a quality check: on Aversa, 14 of the 20 images whose annotated median
was below 10 px were flagged `small_particles`, 5 more carried `few_particles` / `no_particles`, and one image with no flag
at all had F1 = 0 (the model returned larger, wrong objects, so the predicted median was 16 px).

## 4. Fine-tune on the researcher's own images (GPU)

Pretrained weights carry their training annotators' edge convention. Weights fine-tuned on Aversa were +9 % (BAM) and +13 % (LNE) too large on
nPSize until the explicit edge was applied.

Fine-tune only when section 3 says so. On nPSize (separated particles >= 10 px), fine-tuning on 5 or 10 images did not
beat zero-shot with the 0.5 edge: BAM recall 0.93-0.945 against 0.96 for zero-shot with the edge on the same images, at the same size bias. So:

1. Ask the researcher to outline particles in 5-10 representative images. Partial outlines are fine. Every
   outlined particle needs its own integer; label a 0/255 mask with `scipy.ndimage.label` first.
2. Build the training labels with `merge_partial_labels(annotated, segment_cpsam(img, zero_shot))`. This drops the
   zero-shot version of each outlined particle and keeps the others, so unannotated particles are not taught as background.
3. `ckpt = sem.finetune_cpsam(images, labels, save_dir, nimg_per_epoch=40)` uses lr 1e-5, weight decay 0.1, batch 2 and 100 epochs.
   This takes about 13-16 min on one 32-48 GB GPU.
4. Check on held-out images of the same kind with `score_full` (one-to-one instance F1 at IoU 0.5), or `score_partial`
   for partial outlines (`recall_iou50` is one-to-one instance recall; `outline_coverage_iou50` lets one predicted
   instance cover several outlines and is only a coverage measure).
5. The fine-tuned model already draws the edge of the outlines it was trained on. Apply `refine_boundary` only when the
   report needs another convention, and compare both on the held-out outlines: on Aversa it lowered F1 from 0.95 to 0.94
   at level 0.2 and to 0.84 at 0.5.

## 5. Limits (state them in the report)

- 2-D projected sizes. ECD assumes compact shapes; for rods, report `length` and `width` (Feret diameters). `major` and
  `minor` are the axes of the ellipse with equal second moments, up to 16 % larger than the length and width of a rod.
- Large particles touch the image border more often and are excluded more often, so a broad size distribution comes out
  too small (the mean by several per cent when the large particles are a tenth of the image height or more). The bootstrap
  interval does not cover this.
- Solidity rises with the size in pixels even for perfect discs (about 0.92 at 10 px, 0.99 at 120 px). Compare it only
  between particles of similar size.
- The edge level fixes the convention, not the truth. Thin shells, charging halos and edge brightening (SE edge effect)
  move the plateau, so check the overlay.
- Overlapping particles in projection cannot be separated reliably. Agglomerate statistics need a stated rule.
- Cellpose-SAM pretrained weights: see the cellpose project for their terms. Fine-tuned weights inherit them.
