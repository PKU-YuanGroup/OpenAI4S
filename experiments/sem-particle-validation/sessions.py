"""Acquisition sessions of the Aversa scans and session-grouped folds (CPU).

The metadata has no sample or session field. The burned-in info bar carries date, time, magnification and working
distance, so scans whose dark bar-text pixels overlap with Jaccard >= 0.9 were taken in the same session. Sessions are
connected components of that graph; whole sessions are assigned greedily (largest first, to the smallest fold) to
3 folds, so no scan is ever scored by a model that saw any scan of its session.
Usage: python -P sessions.py            -> results/session_folds.json
"""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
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
THRESH, NFOLD = 0.9, 3


def main() -> None:
    av = ROOT / "inputs" / "aversa"
    rows = list(csv.DictReader(open(av / "metadata.csv")))
    bars = []
    for r in rows:
        img = np.asarray(Image.open(av / r["image_path"]).convert("L"))
        rr = np.nonzero(K.info_bar_rows(img))[0]
        bars.append(img[rr.min() : rr.max() + 1] < 100 if rr.size else None)
    n = len(rows)
    parent = list(range(n))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(n):
        for j in range(i + 1, n):
            a, b = bars[i], bars[j]
            if a is not None and b is not None and a.shape == b.shape:
                u = (a | b).sum()
                if u and (a & b).sum() / u >= THRESH:
                    parent[find(i)] = find(j)
    groups: dict[int, list[str]] = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(rows[i]["scan_id"])
    folds: list[list[str]] = [[] for _ in range(NFOLD)]
    for g in sorted(groups.values(), key=len, reverse=True):
        min(folds, key=len).extend(g)
    out = {
        "threshold": THRESH,
        "n_sessions": len(groups),
        "largest_sessions": sorted(map(len, groups.values()), reverse=True)[:5],
        "fold_sizes": [len(f) for f in folds],
        "folds": [sorted(f) for f in folds],
    }
    (ROOT / "results").mkdir(exist_ok=True)
    (ROOT / "results" / "session_folds.json").write_text(
        json.dumps(out, indent=1) + "\n"
    )
    print({k: v for k, v in out.items() if k != "folds"})


if __name__ == "__main__":
    main()
