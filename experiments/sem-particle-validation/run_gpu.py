"""GPU stages of the SEM validation; every step calls the sem-particle-analysis Skill kernel.

  zeroshot  Cellpose-SAM zero-shot on the 153 expert-verified Aversa scans.
  groupcv   3-fold session-grouped fine-tuning (results/session_folds.json): each fold trains on the other folds' scans
            (all tiers, 10 % held aside for monitoring) and scores its own expert-verified scans (out-of-fold).
  aversa    one model fine-tuned on the 295 Aversa scans, 10 % held aside (used as the "pretrained elsewhere" model on nPSize).
  npsize    nPSize SEM (other labs, instruments, materials): zero-shot and the Aversa model.
  fewshot   researcher-style fine-tuning on nPSize: per lab, k = 5 or 10 random images (partial outlines merged with
            zero-shot instances), init = cpsam or the Aversa model; scored on that lab's other images.
Every prediction is scored raw and after refine_boundary at levels 0.2 and 0.5.
Masks go to results/masks/ (few-shot masks per k), models to results/models/, scores to results/<stage>.json.
Usage (GPU): python -P run_gpu.py --stages zeroshot,groupcv | aversa,npsize,fewshot
"""

from __future__ import annotations

import argparse
import csv
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location(
    "sem_kernel", ROOT.parents[1] / "skills" / "sem-particle-analysis" / "kernel.py"
)
K = importlib.util.module_from_spec(spec)
sys.modules["sem_kernel"] = K
spec.loader.exec_module(K)
AV, NP, RES = ROOT / "inputs" / "aversa", ROOT / "inputs" / "npsize", ROOT / "results"
LEVELS = (0.2, 0.5)
av_rows = {r["scan_id"]: r for r in csv.DictReader(open(AV / "metadata.csv"))}
np_rows = list(csv.DictReader(open(NP / "metadata.csv")))
expert = sorted(s for s, r in av_rows.items() if r["tier"] == "expert-verified")


def av_img(s: str):
    return np.array(Image.open(AV / av_rows[s]["image_path"]).convert("L"))


def av_lab(s: str):
    return np.array(Image.open(AV / av_rows[s]["mask_path"])).astype(np.int32)


def np_pair(s: str):
    return np.array(Image.open(NP / "images" / f"{s}.png").convert("L")), np.array(
        Image.open(NP / "masks" / f"{s}_mask.png")
    ).astype(np.int32)


def mask_path(tag: str, scan_id: str, k=None) -> Path:
    """One file per run: the few-shot runs with k = 5 and 10 score many of the same images."""
    return RES / "masks" / f"{tag}{'' if k is None else f'_k{k}'}__{scan_id}.npz"


def variants(img, lab):
    yield "raw", lab
    for lv in LEVELS:
        yield f"edge{lv}", K.refine_boundary(img, lab, level=lv)


def score_aversa(model, ids, tag, extra=None):
    out = []
    for s in ids:
        img = av_img(s)
        gt = av_lab(s)
        lab = K.segment_cpsam(img, model)
        np.savez_compressed(mask_path(tag, s), lab=lab)
        d = K.diagnose(lab)
        for v, m in variants(img, lab):
            out.append(
                dict(
                    scan_id=s,
                    method=tag,
                    variant=v,
                    model_assisted=av_rows[s]["model_assisted"] == "True",
                    diag_median_ecd_px=d["median_ecd_px"],
                    diag_touching=d["touching_fraction"],
                    diag_flags=d["flags"],
                    **K.score_full(gt, m),
                    **(extra or {}),
                )
            )
    return out


def score_npsize(model, ids, tag, extra=None):
    out = []
    meta = {r["scan_id"]: r for r in np_rows}
    for s in ids:
        img, gt = np_pair(s)
        lab = K.segment_cpsam(img, model)
        np.savez_compressed(mask_path(tag, s, (extra or {}).get("k")), lab=lab)
        for v, m in variants(img, lab):
            out.append(
                dict(
                    scan_id=s,
                    lab=meta[s]["lab"],
                    npsize=meta[s]["npsize"],
                    method=tag,
                    variant=v,
                    **K.score_partial(gt, m),
                    **(extra or {}),
                )
            )
    return out


def train(images, labels, name, init=None, nimg=None, val=0.1, seed=0):
    rng = np.random.default_rng(seed)
    order = rng.permutation(len(images))
    nv = int(round(val * len(images)))
    vi, ti = order[:nv], order[nv:]
    return K.finetune_cpsam(
        [images[i] for i in ti],
        [labels[i] for i in ti],
        str(RES / "models"),
        name=name,
        init=init,
        nimg_per_epoch=nimg,
        val_images=[images[i] for i in vi] or None,
        val_labels=[labels[i] for i in vi] or None,
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stages", required=True)
    ap.add_argument(
        "--force", action="store_true", help="overwrite archived stage results"
    )
    a = ap.parse_args()
    done = [
        st
        for st in a.stages.split(",")
        if (RES / f"{st}.json").exists()
        or (st == "aversa" and (RES / "aversa_model.json").exists())
    ]
    if done and not a.force:
        raise SystemExit(
            f"refusing to overwrite archived results for stages {done} (use --force)"
        )
    for d in ("masks", "models"):
        (RES / d).mkdir(parents=True, exist_ok=True)
    for st in a.stages.split(","):
        t0 = time.time()
        if st == "zeroshot":
            res = score_aversa(K.load_cpsam(), expert, "zeroshot")
        elif st == "groupcv":
            folds = json.loads((RES / "session_folds.json").read_text())["folds"]
            res = []
            for k, held in enumerate(folds):
                pool = sorted(s for j, f in enumerate(folds) if j != k for s in f)
                ck = train(
                    [av_img(s) for s in pool],
                    [av_lab(s) for s in pool],
                    f"groupcv_fold{k}",
                    seed=20261219 + k,
                )
                res += score_aversa(
                    K.load_cpsam(ck),
                    sorted(set(held) & set(expert)),
                    "groupcv",
                    {"fold": k},
                )
                print(f"groupcv fold {k} done {time.time() - t0:.0f}s", flush=True)
        elif st == "aversa":
            ck = train(
                [av_img(s) for s in sorted(av_rows)],
                [av_lab(s) for s in sorted(av_rows)],
                "aversa_all",
                seed=20261219,
            )
            (RES / "aversa_model.json").write_text(
                json.dumps({"checkpoint": str(Path(ck).resolve().relative_to(RES))})
                + "\n"
            )
            res = None
        elif st == "npsize":
            ck = str(
                RES / json.loads((RES / "aversa_model.json").read_text())["checkpoint"]
            )
            ids = [r["scan_id"] for r in np_rows]
            res = score_npsize(K.load_cpsam(), ids, "zeroshot") + score_npsize(
                K.load_cpsam(ck), ids, "aversa_ft"
            )
        elif st == "fewshot":
            ck = str(
                RES / json.loads((RES / "aversa_model.json").read_text())["checkpoint"]
            )
            zs = K.load_cpsam()
            res = []
            for labname in ("BAM", "LNE"):
                ids = sorted(r["scan_id"] for r in np_rows if r["lab"] == labname)
                for k in (5, 10):
                    rng = np.random.default_rng(20261219 + k + (labname == "LNE"))
                    tr = sorted(rng.choice(ids, k, replace=False).tolist())
                    te = [s for s in ids if s not in tr]
                    X, Y = [], []
                    for s in tr:
                        img, gt = np_pair(s)
                        X.append(img)
                        Y.append(K.merge_partial_labels(gt, K.segment_cpsam(img, zs)))
                    for init in ("cpsam", "aversa_ft"):
                        c2 = K.finetune_cpsam(
                            X,
                            Y,
                            str(RES / "models"),
                            name=f"fewshot_{labname}_k{k}_{init}",
                            init=None if init == "cpsam" else ck,
                            nimg_per_epoch=40,
                        )
                        res += score_npsize(
                            K.load_cpsam(c2),
                            te,
                            f"fewshot_{init}",
                            {"k": k, "train": tr, "train_lab": labname},
                        )
                        print(
                            f"fewshot {labname} k{k} {init} done {time.time() - t0:.0f}s",
                            flush=True,
                        )
        else:
            raise SystemExit(f"unknown stage {st}")
        if res is not None:
            (RES / f"{st}.json").write_text(json.dumps(res, default=float) + "\n")
        print(f"stage {st} done in {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
