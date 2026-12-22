---
name: sem-particle-analysis
description: Segment particles in scanning electron microscope (SEM) images and report counts and size distributions in nm. Exclude the info bar; segment with Cellpose-SAM (GPU) or a classical CPU fallback; diagnose the image regime (particle size in pixels, crowding); put each particle edge at an explicit, model-independent intensity level; report ECD, shape and bootstrap intervals; fine-tune Cellpose-SAM on a few of the researcher's own labelled images when the regime needs it; score against full or partial annotations.
requirements: [gpu]
capabilities:
  network:
    mode: raw_required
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
  and 0.2 matched the Aversa/NFFA annotators, who draw wider edges. Different levels give different sizes, by several %
  for 20–40 px particles. Ask which convention the comparison needs. The default is 0.5. Always report the level used.
- **Which particles to measure.** Agglomerates as one object or split? Border-touching particles are excluded by default.
- **GPU.** Cellpose-SAM needs a CUDA GPU (cellpose >= 4; weights download on first use). Without one, use
  `segment_classical`, which is reliable only for sparse, well-separated particles.

## 2. Run

```python
from importlib import import_module
host.load_skill("sem-particle-analysis")
sem = import_module("sem-particle-analysis.kernel")

model = sem.load_cpsam()                       # zero-shot cpsam; or sem.load_cpsam("path/to/finetuned")
lab = sem.segment_cpsam(img, model)            # native resolution; info-bar rows removed
diag = sem.diagnose(lab)                       # median ECD px, touching fraction, flags
lab = sem.refine_boundary(img, lab, level=0.5) # explicit edge convention
table = sem.particle_table(lab, pixel_size_nm=px_nm)
summary = sem.size_summary(table, key="ecd_nm")   # without a pixel size: key="ecd_px" (raises otherwise)
```

Run at native resolution. Downscaling made every method worse. Upscaling small particles did not rescue zero-shot
on Aversa: F1 0.41 -> 0.47 at 3x in development runs, against 0.92 after fine-tuning.

## 3. Decide from the diagnostics

| flag / situation | evidence | what to do |
| --- | --- | --- |
| none: separated particles, median ECD >= 10 px | nPSize (2 labs, 12 materials): zero-shot recall 0.99 on raw masks (0.97 BAM / 0.995 LNE after the 0.5 edge), and with the 0.5 edge the median size bias of matched particles is +0.5 % (LNE) and -0.6 % (BAM) | Report directly |
| `small_particles` (median ECD < 10 px) | Aversa: zero-shot F1 0.41 in this regime | Fine-tune (section 4), or image at higher magnification |
| `crowded` (> 30 % touching) or textured substrate | Aversa, 78 of 153 images flagged: zero-shot F1 0.81, fine-tuned 0.94 with session-held-out CV (raw masks) | Fine-tune on 5-10 of the researcher's images |
| `few_particles` (< 20) | | The size statistics are wide. Report the bootstrap intervals and image more fields |

Always inspect an overlay of the final labels before reporting, **including images with no flag**. The flags are a
screen computed from the segmentation itself, not a quality check: on Aversa, 14 of the 20 images whose annotated median
was below 10 px were flagged `small_particles`, 5 more carried `few_particles` / `no_particles`, and one image with no flag
at all had F1 = 0 (the model returned larger, wrong objects, so the predicted median was 16 px).

## 4. Fine-tune on the researcher's own images (GPU)

Pretrained weights carry their training annotators' edge convention. Weights fine-tuned on Aversa were +9 % (BAM) and +13 % (LNE) too large on
nPSize until the explicit edge was applied.

Fine-tune only when section 3 says so. On nPSize (separated particles >= 10 px), fine-tuning on 5 or 10 images did not
beat zero-shot with the 0.5 edge: BAM recall 0.93-0.945 against 0.96 for zero-shot with the edge on the same images, at the same size bias. So:

1. Ask the researcher to outline particles in 5-10 representative images. Partial outlines are fine.
2. Build the training labels with `merge_partial_labels(annotated, segment_cpsam(img, zero_shot))`. This keeps the zero-shot
   instances away from the outlined ones, so unannotated particles are not taught as background.
3. `ckpt = sem.finetune_cpsam(images, labels, save_dir, nimg_per_epoch=40)` uses lr 1e-5, weight decay 0.1, batch 2 and 100 epochs.
   This takes about 13-16 min on one 32-48 GB GPU.
4. Check on held-out images of the same kind with `score_full` (one-to-one instance F1 at IoU 0.5), or `score_partial`
   for partial outlines (`recall_iou50` is one-to-one instance recall; `outline_coverage_iou50` lets one predicted
   instance cover several outlines and is only a coverage measure). Then apply
   `refine_boundary` with the agreed level.

## 5. Limits (state them in the report)

- 2-D projected sizes. ECD assumes compact shapes; for rods, report major and minor axes.
- The edge level fixes the convention, not the truth. Thin shells, charging halos and edge brightening (SE edge effect)
  move the plateau, so check the overlay.
- Overlapping particles in projection cannot be separated reliably. Agglomerate statistics need a stated rule.
- Cellpose-SAM pretrained weights: see the cellpose project for their terms. Fine-tuned weights inherit them.
