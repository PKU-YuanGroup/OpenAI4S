"""Rescore the saved masks (results/masks/) with the current kernel (CPU, no retraining).

Why: the first scoring matched instances many-to-one at IoU >= 0.5 and counted only one member of a touching pair.
For every row of results/<stage>.json this reloads the saved mask, recomputes the raw / edge0.2 / edge0.5 variants and
scores them with the current kernel (one-to-one matching, both touching members counted).

In the archived run a mask file was named <method>__<scan>, so a scan scored in several few-shot runs (k = 5 and 10)
kept only the mask of the last run; run_gpu.py now adds _k<k> to the few-shot names, and both names are read. Each row is first rescored with the archived kernel (--old-kernel); only rows whose archived numbers are
reproduced use the saved mask. Rows whose mask was overwritten keep their archived values and are listed in
rescore_log.json with reproduced=false.

Writes <out>/<stage>.json and <out>/rescore_log.json; refuses to overwrite.
Usage: python -P rescore.py --old-kernel OLD_KERNEL.py --out DIR [--stages zeroshot,groupcv,npsize,fewshot]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
RES = ROOT / "results"


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        if a is None or b is None:
            return a is b
        if math.isnan(a) and math.isnan(b):
            return True
        return abs(a - b) <= 1e-9 * max(1.0, abs(a))
    return a == b


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--old-kernel", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--stages", default="zeroshot,groupcv,npsize,fewshot")
    a = ap.parse_args()
    out = Path(a.out)
    if out.exists() and any(out.glob("*.json")):
        raise SystemExit(f"refusing to overwrite results in {out}")
    out.mkdir(parents=True, exist_ok=True)
    sys.argv = [sys.argv[0]]
    G = load(
        ROOT / "run_gpu.py", "run_gpu"
    )  # data readers, variants and the current kernel
    K, O = G.K, load(a.old_kernel, "sem_kernel_old")
    log = {}
    for stage in a.stages.split(","):
        rows = json.loads((RES / f"{stage}.json").read_text())
        full = "f1_iou50" in rows[0]
        cache, n_rep, n_changed, missing = {}, 0, 0, []
        new_rows = [None] * len(rows)
        order = sorted(
            range(len(rows)),
            key=lambda i: (rows[i]["method"], rows[i]["scan_id"], rows[i].get("k", 0)),
        )
        for i in order:  # grouped by mask, so only one image is held in memory
            r = rows[i]
            key = (r["method"], r["scan_id"], r.get("k"))
            if key not in cache:
                cache.clear()
                f = G.mask_path(*key)
                if not f.exists():  # masks of the archived run, saved without k
                    f = G.mask_path(*key[:2])
                if not f.exists():
                    cache[key] = None
                else:
                    lab = np.load(f)["lab"]
                    if full:
                        img, gt = G.av_img(r["scan_id"]), G.av_lab(r["scan_id"])
                    else:
                        img, gt = G.np_pair(r["scan_id"])
                    cache[key] = (gt, lab, dict(G.variants(img, lab)))
            got = cache[key]
            if got is None:
                missing.append(key)
                new_rows[i] = dict(r, rescored=False)
                continue
            gt, lab, var = got
            m = var[r["variant"]]
            score_old = (O.score_full if full else O.score_partial)(gt, m)
            ok = all(same(r[k], v) for k, v in score_old.items())
            if not ok:
                new_rows[i] = dict(r, rescored=False)
                continue
            n_rep += 1
            nr = dict(r, **(K.score_full if full else K.score_partial)(gt, m))
            if full:
                d = K.diagnose(lab)
                nr.update(diag_touching=d["touching_fraction"], diag_flags=d["flags"])
            nr["rescored"] = True
            n_changed += any(not same(r.get(k), nr[k]) for k in nr if k != "rescored")
            new_rows[i] = nr
        (out / f"{stage}.json").write_text(json.dumps(new_rows, indent=1) + "\n")
        log[stage] = dict(
            rows=len(rows),
            reproduced=n_rep,
            not_reproduced=len(rows) - n_rep - len(missing),
            missing_mask=len(missing),
            rows_changed_by_rescoring=n_changed,
        )
        print(stage, log[stage], flush=True)
    (out / "rescore_log.json").write_text(json.dumps(log, indent=1) + "\n")


if __name__ == "__main__":
    main()
