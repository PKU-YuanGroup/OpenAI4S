"""Test whether two-phase mixtures can be flagged from measured RRUFF data. Result: no (see REPORT). Kept for reproducibility.

Single-phase: the 383 held-out queries (own specimen excluded). Mixtures: 383 pairs of measured patterns of two
different minerals, with a fixed seed. Each pattern is normalised to unit net intensity after background removal; the two are mixed
with weights w and 1-w, w ~ U(0.3, 0.7), on the common 2-theta range; the counts are added after interpolation onto the
first pattern's axis. The threshold is the 95th percentile of `unexplained_fraction` over correctly identified
single-phase queries, i.e. ~5 % false alarms on clean single-phase powders. Detection rate on the mixtures is reported.
Usage: python calibrate_mixture_flag.py [--inputs DIR] [--out DIR]
"""

from __future__ import annotations

import argparse
import csv
import glob
import json
import os
import sys
from importlib import util
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL = ROOT.parents[1] / "skills" / "xrd-phase-identification" / "kernel.py"


def unexplained_fraction(K, np, x, y, lib, index, tolerance_deg=0.3, rel=0.05):
    """Fraction of processed query intensity farther than tolerance_deg from every reflection (> rel of max) of
    library entry `index`. Tested here as a mixture indicator; it did not work, so it is not part of the Skill.
    """
    v, m = K.preprocess_pattern(x, y, lib.grid)
    r = lib.matrix[index]
    near = r > rel * r.max()
    k = int(round(tolerance_deg / (lib.grid[1] - lib.grid[0])))
    near = np.convolve(near.astype(float), np.ones(2 * k + 1), mode="same") > 0
    tot = v[m].sum()
    return float(v[m & ~near].sum() / tot) if tot > 0 else 1.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", default=str(ROOT / "inputs"))
    ap.add_argument("--out", default=str(ROOT / "results"))
    a = ap.parse_args()
    dest = Path(a.out) / "mixture_flag_calibration.json"
    if dest.exists():
        raise SystemExit(f"refusing to overwrite existing results in {dest}")
    spec = util.spec_from_file_location("xrd_kernel_cal", SKILL)
    K = util.module_from_spec(spec)
    sys.modules[spec.name] = K
    spec.loader.exec_module(K)
    import numpy as np

    rr = Path(a.inputs) / "rruff"
    lib = K.build_library(
        [
            K.parse_dif(open(f, encoding="latin1").read(), source=os.path.basename(f))
            for f in sorted(glob.glob(str(rr / "DIF" / "*.txt")))
        ]
    )
    qs = list(csv.DictReader(open(Path(a.inputs) / "split_queries.csv")))
    pats = [K.read_xy(open(rr / q["path"], encoding="latin1").read()) for q in qs]
    single = []
    for q, (x, y) in zip(qs, pats):
        r = K.identify(x, y, lib, exclude_specimens=[q["rruffid"]])
        single.append(
            dict(
                ok=K.normalize_name(r["candidates"][0]["name"])
                == K.normalize_name(q["name"]),
                u=unexplained_fraction(K, np, x, y, lib, r["candidates"][0]["index"]),
                score=r["candidates"][0]["score"],
            )
        )
    rng = np.random.default_rng(20261215)
    mix = []
    for k in range(len(qs)):
        i, j = rng.choice(len(qs), 2, replace=False)
        if K.normalize_name(qs[i]["name"]) == K.normalize_name(qs[j]["name"]):
            continue
        (x1, y1), (x2, y2) = pats[i], pats[j]
        lo, hi = max(x1.min(), x2.min()), min(x1.max(), x2.max())
        m = (x1 >= lo) & (x1 <= hi)
        x = x1[m]
        a1 = y1[m] - np.percentile(y1[m], 5)
        a2 = np.interp(x, x2, y2) - np.percentile(y2, 5)
        a1 = np.clip(a1, 0, None) / max(a1.clip(0).sum(), 1)
        a2 = np.clip(a2, 0, None) / max(a2.clip(0).sum(), 1)
        w = rng.uniform(0.3, 0.7)
        y = (w * a1 + (1 - w) * a2) * 1e6 + 50
        r = K.identify(
            x, y, lib, exclude_specimens=[qs[i]["rruffid"], qs[j]["rruffid"]]
        )
        top = K.normalize_name(r["candidates"][0]["name"])
        mix.append(
            dict(
                u=unexplained_fraction(K, np, x, y, lib, r["candidates"][0]["index"]),
                score=r["candidates"][0]["score"],
                rank1_is_component=top
                in (K.normalize_name(qs[i]["name"]), K.normalize_name(qs[j]["name"])),
            )
        )
    u_ok = np.array([s["u"] for s in single if s["ok"]])
    thr = float(np.percentile(u_ok, 95))
    um = np.array([m_["u"] for m_ in mix])
    res = dict(
        threshold_p95_single_correct=round(thr, 4),
        single_n=len(single),
        single_flag_rate=float(np.mean([s["u"] > thr for s in single])),
        single_wrong_flag_rate=float(
            np.mean([s["u"] > thr for s in single if not s["ok"]])
        ),
        mixture_n=len(mix),
        mixture_flag_rate=float(np.mean(um > thr)),
        mixture_low_score_rate=float(
            np.mean([m_["score"] < K.LOW_SCORE for m_ in mix])
        ),
        mixture_flag_or_low_score=float(
            np.mean([(m_["u"] > thr) or (m_["score"] < K.LOW_SCORE) for m_ in mix])
        ),
        mixture_rank1_is_a_component=float(
            np.mean([m_["rank1_is_component"] for m_ in mix])
        ),
        u_single_correct_quantiles=[
            round(float(v), 3) for v in np.percentile(u_ok, [25, 50, 75, 95])
        ],
        u_mixture_quantiles=[
            round(float(v), 3) for v in np.percentile(um, [5, 25, 50, 75])
        ],
    )
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(res, indent=1) + "\n")
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
