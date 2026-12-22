"""SEM particle segmentation and size analysis helpers for OpenAI4S.

    image -> info-bar rows excluded -> instances (Cellpose-SAM on GPU, or a classical CPU fallback)
    -> image diagnostics (particle size in px, crowding) -> explicit, model-independent boundary
    (iso-intensity level between local background and particle plateau) -> particle table and size
    statistics in nm with bootstrap intervals
    + few-shot fine-tuning on the researcher's own labelled images (partial labels allowed)
    + scoring against full or partial (metrology-style) annotations

Imports are stdlib-only at module level; numpy / scipy / scikit-image / cellpose are imported at
call time so the skill can be discovered and compile-checked without them. scikit-image is needed only by the
classical CPU fallback (segment_classical); cellpose only by the Cellpose-SAM path.
"""

from __future__ import annotations

import inspect
import math
from typing import Any

BOUNDARY_LEVEL = 0.5  # half-way edge: matches metrology outlines (nPSize, BAM/LNE)
SMALL_PARTICLE_PX = (
    10  # median ECD below this: zero-shot cpsam unreliable (Aversa F1 0.41)
)
MIN_AREA_PX = 12


def _np():
    try:
        import numpy
    except ImportError as exc:  # pragma: no cover
        raise ImportError("sem-particle-analysis needs numpy and scipy") from exc
    return numpy


def _ndi():
    from scipy import ndimage

    return ndimage


# ---------------------------------------------------------------------------
# Image handling
# ---------------------------------------------------------------------------


def info_bar_rows(img) -> Any:
    """Boolean per row: rows of a burned-in information bar (scale bar, kV, WD, mag).
    Two layouts: a near-white band (rows > 60 % saturated; image content may continue below it), and,
    when there is none, a bottom panel: the first hard edge in the row-mean profile of the lowest third
    (step > 15 grey levels) followed by uniform black or white fill rows; it runs to the last row.
    """
    np = _np()
    ndi = _ndi()
    img = np.asarray(img)
    bar = ndi.binary_dilation((img >= 240).mean(axis=1) > 0.6, iterations=1)
    if bar.any():
        return bar
    r = img.mean(axis=1)
    h = img.shape[0]
    lo = h * 2 // 3
    for k in (
        lo + 1 + np.nonzero(np.abs(np.diff(r[lo:])) > 15)[0]
    ):  # first hard edge followed by uniform fill rows
        fill = r[k : k + 8]
        if len(fill) >= 3 and ((fill < 15).all() or (fill > 240).all()):
            bar[k:] = True
            break
    return bar


def to_grey_uint8(img) -> Any:
    np = _np()
    a = np.asarray(img)
    if a.ndim == 3:
        a = a[..., :3].mean(axis=2)
    if a.dtype != np.uint8:
        lo, hi = np.percentile(a, [0.5, 99.5])
        a = np.clip((a - lo) / max(hi - lo, 1e-9) * 255, 0, 255)
    return a.astype(np.uint8)


# ---------------------------------------------------------------------------
# Segmentation
# ---------------------------------------------------------------------------


def load_cpsam(pretrained_model: str | None = None, gpu: bool = True):
    """Cellpose-SAM model (pretrained ``cpsam`` or a fine-tuned checkpoint path). Weights are downloaded by
    cellpose on first use."""
    try:
        from cellpose import models
    except ImportError as exc:
        raise ImportError(
            "Cellpose-SAM path needs `pip install cellpose` (>= 4) and a CUDA GPU"
        ) from exc
    return (
        models.CellposeModel(gpu=gpu, pretrained_model=pretrained_model)
        if pretrained_model
        else models.CellposeModel(gpu=gpu)
    )


def segment_cpsam(img, model, bar=None, batch_size: int = 32) -> Any:
    """Instance labels from Cellpose-SAM at native resolution (downscaling hurt on every test set;
    upscaling small particles did not rescue zero-shot). Info-bar rows are zeroed."""
    np = _np()
    img = to_grey_uint8(img)
    m, _, _ = model.eval(img, batch_size=batch_size)
    m = np.asarray(m).astype(np.int32)
    m[info_bar_rows(img) if bar is None else bar] = 0
    return m


def segment_classical(img, bar=None, h_frac: float = 0.2) -> Any:
    """CPU fallback: flattened background, noise-adaptive smoothing, polarity by skewness, Otsu or
    median + 4 MAD, hole filling, distance-transform watershed (h-maxima markers). Sparse, well-separated
    particles only; on dense or textured images use segment_cpsam."""
    np = _np()
    ndi = _ndi()
    from skimage.morphology import h_maxima
    from skimage.segmentation import watershed

    img = to_grey_uint8(img)
    bar = info_bar_rows(img) if bar is None else bar
    x = img.astype(float)
    x[bar] = np.median(x[~bar])
    sm = ndi.median_filter(x[::4, ::4], size=5)
    bg = ndi.zoom(ndi.gaussian_filter(sm, 0.06 * x.shape[1] / 4), 4, order=1)[
        : x.shape[0], : x.shape[1]
    ]
    f = x - bg
    est = (x - ndi.gaussian_filter(x, 2))[~bar].std()
    g = ndi.gaussian_filter(
        f, float(np.interp(est, [3, 8, 15, 25], [0.7, 1.0, 1.5, 2.5]))
    )
    v = g[~bar]
    if np.mean((v - v.mean()) ** 3) < 0:
        g, v = -g, -v
    h, e = np.histogram(v, 256)
    c = (e[:-1] + e[1:]) / 2
    w = np.cumsum(h)
    mm = np.cumsum(h * c)
    t = c[np.argmax((mm[-1] * w / w[-1] - mm) ** 2 / np.maximum(w * (w[-1] - w), 1))]
    if (v > t).mean() > 0.5:
        med = np.median(v)
        t = med + 4 * 1.4826 * np.median(abs(v - med))
    m = ndi.binary_opening(ndi.binary_fill_holes(g > t), iterations=1)
    m[bar] = False
    lab, n = ndi.label(m)
    if n:
        keep = 1 + np.where(ndi.sum(m, lab, range(1, n + 1)) >= MIN_AREA_PX)[0]
        m = np.isin(lab, keep)
    lab0, n0 = ndi.label(m)
    if n0 == 0:
        return lab0.astype(np.int32)
    d = ndi.distance_transform_edt(m)
    r_typ = float(np.median(ndi.maximum(d, lab0, range(1, n0 + 1))))
    ds = ndi.gaussian_filter(d, 1.0)
    markers, _ = ndi.label(h_maxima(ds, max(0.5, h_frac * r_typ)))
    lab = watershed(-ds, markers, mask=m)
    miss = m & (lab == 0)
    if miss.any():
        ol, _ = ndi.label(miss)
        lab[miss] = ol[miss] + lab.max()
    return lab.astype(np.int32)


# ---------------------------------------------------------------------------
# Diagnostics and boundary
# ---------------------------------------------------------------------------


def diagnose(labels) -> dict[str, Any]:
    """Image regime from a first-pass segmentation: median ECD (px), particle count, fraction of
    particles touching another. Flags: ``small_particles`` (median ECD < 10 px: zero-shot misses most
    particles, F1 0.41 on Aversa vs 0.91 after fine-tuning), ``crowded`` (> 30 % touching),
    ``few_particles`` (< 20; size statistics are wide)."""
    np = _np()
    ndi = _ndi()
    lab = np.asarray(labels)
    ids = np.unique(lab)
    ids = ids[ids > 0]
    out: dict[str, Any] = {
        "n": int(ids.size),
        "median_ecd_px": float("nan"),
        "touching_fraction": float("nan"),
        "flags": [],
    }
    if ids.size == 0:
        out["flags"].append("no_particles")
        return out
    area = ndi.sum(np.ones_like(lab), lab, ids)
    out["median_ecd_px"] = float(np.median(2 * np.sqrt(area / np.pi)))
    # a particle touches another when a neighbouring pixel carries a different nonzero label; checking both the
    # maximum and the minimum nonzero neighbour counts both members of a touching pair
    big = int(lab.max()) + 1
    hi = ndi.grey_dilation(lab, size=3)
    lo = ndi.grey_erosion(np.where(lab > 0, lab, big), size=3)
    fg = lab > 0
    touch = np.unique(lab[fg & (((hi != lab) & (hi > 0)) | ((lo != lab) & (lo < big)))])
    out["touching_fraction"] = float(np.isin(ids, touch).mean())
    if out["median_ecd_px"] < SMALL_PARTICLE_PX:
        out["flags"].append("small_particles")
    if out["touching_fraction"] > 0.3:
        out["flags"].append("crowded")
    if ids.size < 20:
        out["flags"].append("few_particles")
    return out


def refine_boundary(
    img, labels, level: float = BOUNDARY_LEVEL, grow: int = 4, ring=(3, 7)
) -> Any:
    """Explicit, annotator-independent particle edge. Per instance: local background = median of a ring
    ``ring`` px outside (other particles excluded); plateau = 90th (bright) or 10th (dark particle)
    percentile inside; new region = pixels of the Gaussian(1)-smoothed image beyond
    background + level x (plateau - background), within the instance dilated by ``grow`` px, not
    claimed by another instance. ``level`` is the convention: 0.5 (half-way) matched nPSize metrology
    outlines (size bias +0.5 %); 0.2 matched the Aversa annotations (-1 %). Detection is not changed.
    """
    np = _np()
    ndi = _ndi()
    img = to_grey_uint8(img)
    lab = np.asarray(labels).astype(np.int32)
    g = ndi.gaussian_filter(img.astype(float), 1.0)
    out = np.zeros_like(lab)
    H, W = lab.shape
    p = ring[1] + 2
    for i, sl in enumerate(ndi.find_objects(lab), start=1):
        if sl is None:
            continue
        y0, y1 = max(sl[0].start - p, 0), min(sl[0].stop + p, H)
        x0, x1 = max(sl[1].start - p, 0), min(sl[1].stop + p, W)
        L = lab[y0:y1, x0:x1]
        G = g[y0:y1, x0:x1]
        m = L == i
        other = (L > 0) & ~m
        tgt = out[y0:y1, x0:x1]
        rg = (
            ndi.binary_dilation(m, iterations=ring[1])
            & ~ndi.binary_dilation(m, iterations=ring[0])
            & ~ndi.binary_dilation(other, iterations=2)
        )
        if rg.sum() < 10 or m.sum() < 4:
            tgt[m & (tgt == 0)] = i
            continue
        bg = np.median(G[rg])
        inside = G[m]
        bright = np.median(inside) >= bg
        thr = bg + level * (
            (np.percentile(inside, 90) if bright else np.percentile(inside, 10)) - bg
        )
        cand = (
            ndi.binary_dilation(m, iterations=grow)
            & ~other
            & ((G >= thr) if bright else (G <= thr))
        )
        cc, n = ndi.label(cand)
        if n == 0:
            tgt[m & (tgt == 0)] = i
            continue
        ov = np.bincount(cc[m], minlength=n + 1)
        ov[0] = 0
        tgt[ndi.binary_fill_holes(cc == ov.argmax()) & (tgt == 0)] = i
    return out


# ---------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------


def particle_table(
    labels, pixel_size_nm: float | None = None, exclude_border: bool = True
) -> list[dict[str, float]]:
    """Per particle: area, ECD, major/minor axis (from second moments, as for an ellipse of equal moments), aspect
    ratio, solidity (area / convex-hull area of the pixel squares); px, and nm when the pixel size is given.
    Particles touching the image border are excluded by default (their size is truncated). numpy/scipy only.
    """
    np = _np()
    ndi = _ndi()
    from scipy.spatial import ConvexHull

    lab = np.asarray(labels).astype(np.int32)
    border = (
        set(np.r_[lab[0], lab[-1], lab[:, 0], lab[:, -1]].tolist()) - {0}
        if exclude_border
        else set()
    )
    corners = np.array([[-0.5, -0.5], [-0.5, 0.5], [0.5, -0.5], [0.5, 0.5]])
    rows = []
    for i, sl in enumerate(ndi.find_objects(lab), start=1):
        if sl is None or i in border:
            continue
        yy, xx = np.nonzero(lab[sl] == i)
        area = yy.size
        if area < MIN_AREA_PX:
            continue
        cov = (
            np.cov(np.vstack([yy, xx]).astype(float), bias=True) + np.eye(2) / 12.0
        )  # pixel-square second moments
        ev = np.sort(np.linalg.eigvalsh(cov))[::-1]
        pts = (np.column_stack([yy, xx])[:, None, :] + corners[None]).reshape(-1, 2)
        try:
            hull = ConvexHull(pts).volume
        except Exception:
            hull = float(area)
        major, minor = 4 * math.sqrt(max(ev[0], 0)), 4 * math.sqrt(max(ev[1], 0))
        d = dict(
            label=int(i),
            area_px=float(area),
            ecd_px=float(2 * math.sqrt(area / math.pi)),
            major_px=float(major),
            minor_px=float(minor),
            aspect=float(major / max(minor, 1e-9)),
            solidity=float(min(1.0, area / max(hull, 1e-9))),
        )
        if pixel_size_nm:
            d.update(
                ecd_nm=d["ecd_px"] * pixel_size_nm,
                area_nm2=d["area_px"] * pixel_size_nm**2,
                major_nm=d["major_px"] * pixel_size_nm,
                minor_nm=d["minor_px"] * pixel_size_nm,
            )
        rows.append(d)
    return rows


def size_summary(
    table: list[dict[str, float]],
    key: str = "ecd_nm",
    n_boot: int = 1000,
    seed: int = 0,
) -> dict[str, Any]:
    """Number-weighted median, mean, sd, D10/D50/D90 with bootstrap 95 % intervals (resampling particles)."""
    np = _np()
    if table and not any(key in r for r in table):
        raise ValueError(
            f"no particle has {key!r}; without a pixel size use key='ecd_px' (sizes in pixels)"
        )
    x = np.array([r[key] for r in table if key in r], float)
    if x.size == 0:
        return {"n": 0}
    rng = np.random.default_rng(seed)
    stat = lambda v: (np.median(v), v.mean(), *np.percentile(v, [10, 90]))  # noqa: E731
    b = np.array([stat(rng.choice(x, x.size)) for _ in range(n_boot)])
    names = ["median", "mean", "d10", "d90"]
    s = stat(x)
    out = {
        "n": int(x.size),
        "key": key,
        "sd": float(x.std(ddof=1)) if x.size > 1 else float("nan"),
    }
    for j, nme in enumerate(names):
        out[nme] = float(s[j])
        out[nme + "_ci95"] = [
            float(np.percentile(b[:, j], 2.5)),
            float(np.percentile(b[:, j], 97.5)),
        ]
    return out


# ---------------------------------------------------------------------------
# Fine-tuning on the researcher's own images
# ---------------------------------------------------------------------------


def merge_partial_labels(annotated, model_labels, margin: int = 2) -> Any:
    """Training labels from a partial annotation: the researcher's outlines plus the model's instances that do
    not touch an annotated particle (otherwise unannotated particles would be taught as background).
    """
    np = _np()
    ndi = _ndi()
    gt = np.asarray(annotated).astype(np.int32)
    z = np.asarray(model_labels).astype(np.int32)
    touch = np.unique(z[ndi.binary_dilation(gt > 0, iterations=margin)])
    keep = np.where((z > 0) & ~np.isin(z, touch), z, 0)
    return np.where(gt > 0, gt + keep.max(), keep).astype(np.int32)


def finetune_cpsam(
    images,
    labels,
    save_dir: str,
    name: str = "cpsam_user",
    init: str | None = None,
    epochs: int = 100,
    nimg_per_epoch: int | None = None,
    learning_rate: float = 1e-5,
    batch_size: int = 2,
    val_images=None,
    val_labels=None,
) -> str:
    """Fine-tune Cellpose-SAM (GPU). Settings validated here: lr 1e-5, weight decay 0.1, batch 2 (fits 32 GB),
    100 epochs; for few images set nimg_per_epoch ~ 40. Returns the checkpoint path."""
    np = _np()
    from cellpose import train

    model = load_cpsam(init)
    want = dict(
        train_data=[to_grey_uint8(i).astype(np.float32) for i in images],
        train_labels=[np.asarray(l, np.int32) for l in labels],
        test_data=(
            [to_grey_uint8(i).astype(np.float32) for i in val_images]
            if val_images
            else None
        ),
        test_labels=(
            [np.asarray(l, np.int32) for l in val_labels] if val_labels else None
        ),
        batch_size=batch_size,
        n_epochs=epochs,
        learning_rate=learning_rate,
        weight_decay=0.1,
        save_path=save_dir,
        model_name=name,
        min_train_masks=1,
        nimg_per_epoch=nimg_per_epoch,
    )
    sig = inspect.signature(train.train_seg).parameters
    out = train.train_seg(
        model.net, **{k: v for k, v in want.items() if k in sig and v is not None}
    )
    return str(out[0] if isinstance(out, (tuple, list)) else out)


# ---------------------------------------------------------------------------
# Scoring against annotations
# ---------------------------------------------------------------------------


def _match_one_to_one(cands):
    """Greedy one-to-one matching of (iou, gt_id, pred_id) candidates with IoU >= 0.5, highest IoU first."""
    used_g, used_p, out = set(), set(), []
    for iou, a, b in sorted(cands, key=lambda t: -t[0]):
        if iou >= 0.5 and a not in used_g and b not in used_p:
            used_g.add(a)
            used_p.add(b)
            out.append((iou, a, b))
    return out


def score_full(gt, pred) -> dict[str, float]:
    """Exhaustive annotation: pixel Dice, instance F1 at IoU >= 0.5 (one-to-one matching), counts and median ECD
    (interior particles)."""
    np = _np()
    g = np.asarray(gt).astype(np.int64).ravel()
    p = np.asarray(pred).astype(np.int64).ravel()
    sel = (g > 0) & (p > 0)
    pairs, inter = np.unique(np.stack([g[sel], p[sel]]), axis=1, return_counts=True)
    ga = dict(zip(*np.unique(g[g > 0], return_counts=True)))
    pa = dict(zip(*np.unique(p[p > 0], return_counts=True)))
    tp = len(
        _match_one_to_one(
            [(i / (ga[a] + pa[b] - i), a, b) for (a, b), i in zip(pairs.T, inter)]
        )
    )
    f1 = 2 * tp / (len(ga) + len(pa)) if ga or pa else 1.0
    tg, tq = particle_table(gt), particle_table(pred)
    return dict(
        dice=float(2 * sel.sum() / max((g > 0).sum() + (p > 0).sum(), 1)),
        f1_iou50=float(f1),
        tp=int(tp),
        count_gt=len(tg),
        count_pred=len(tq),
        median_ecd_gt_px=(
            float(np.median([r["ecd_px"] for r in tg])) if tg else float("nan")
        ),
        median_ecd_pred_px=(
            float(np.median([r["ecd_px"] for r in tq])) if tq else float("nan")
        ),
    )


def score_partial(gt, pred) -> dict[str, Any]:
    """Partial annotation (only some particles outlined).

    ``recall_iou50`` is instance recall: annotated particles matched one-to-one to predicted instances at IoU >= 0.5,
    so one prediction covering two outlines counts once. ``outline_coverage_iou50`` is the looser per-outline value
    (each outline's best-overlap instance, which may be shared). Also mean best IoU, and the median |ECD error| and
    median-ECD bias of the one-to-one matched particles.
    """
    np = _np()
    gt = np.asarray(gt).astype(np.int64)
    pr = np.asarray(pred).astype(np.int64)
    P, cands = [], []
    for i in np.unique(gt[gt > 0]):
        gm = gt == i
        ag = int(gm.sum())
        ids, cnt = np.unique(pr[gm], return_counts=True)
        best = (0.0, 0)
        for j, c in zip(ids, cnt):
            if j:
                ap = int((pr == j).sum())
                iou = c / (ag + ap - c)
                cands.append((float(iou), int(i), int(j), ag, ap))
                if iou > best[0]:
                    best = (float(iou), ap)
        P.append(
            (best[0], math.sqrt(4 * ag / math.pi), math.sqrt(4 * best[1] / math.pi))
        )
    if not P:
        return {"n": 0}
    P = np.array(P)
    area = {(a, b): (ag, ap) for _, a, b, ag, ap in cands}
    matched = _match_one_to_one([(iou, a, b) for iou, a, b, _, _ in cands])
    hit = np.array(
        [
            (
                iou,
                math.sqrt(4 * area[(a, b)][0] / math.pi),
                math.sqrt(4 * area[(a, b)][1] / math.pi),
            )
            for iou, a, b in matched
        ]
    ).reshape(-1, 3)
    return dict(
        n=int(len(P)),
        recall_iou50=float(len(hit) / len(P)),
        outline_coverage_iou50=float((P[:, 0] >= 0.5).mean()),
        mean_iou=float(P[:, 0].mean()),
        median_abs_ecd_err=(
            float(np.median(np.abs(hit[:, 2] / hit[:, 1] - 1)))
            if len(hit)
            else float("nan")
        ),
        median_ecd_bias=(
            float(np.median(hit[:, 2]) / np.median(hit[:, 1]) - 1)
            if len(hit) >= 3
            else float("nan")
        ),
    )
