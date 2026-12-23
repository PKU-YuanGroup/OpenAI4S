"""Held-out phase identification of measured RRUFF powder XRD patterns with the xrd-phase-identification Skill.

Inputs (after fetch_inputs.py): inputs/rruff/DIF/*.txt and inputs/rruff/XY_RAW/*.txt, plus inputs/split_queries.csv
(383 measured Cu powder patterns, one per mineral, restricted to minerals that also have a DIF from a different
RRUFF specimen). For every query, all DIF entries of the query's own specimen are excluded, because many DIF cells were
refined from that very pattern. Analysis is offline and deterministic.

Usage: python run_experiment.py [--inputs DIR] [--out DIR] [--variant default|reference]
  default   = Skill defaults (Kalpha1/Kalpha2 doublet DIF lines parsed)
  reference = parse_doublets=False, reproduces the archived reference workflow query by query
"""

from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import os
import platform
import sys
import time
from importlib import util
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILL = ROOT.parents[1] / "skills" / "xrd-phase-identification" / "kernel.py"


def load_kernel():
    spec = util.spec_from_file_location("xrd_phase_identification_kernel", SKILL)
    mod = util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def dump(obj, path, **kw):
    Path(path).write_text(json.dumps(obj, **kw) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", default=str(ROOT / "inputs"))
    ap.add_argument("--out", default=str(ROOT / "results"))
    ap.add_argument("--variant", default="default", choices=["default", "reference"])
    a = ap.parse_args()
    K = load_kernel()
    import numpy as np

    out = Path(a.out) / a.variant
    if out.exists() and any(p.suffix in (".json", ".csv") for p in out.iterdir()):
        raise SystemExit(f"refusing to overwrite existing results in {out}")
    out.mkdir(parents=True, exist_ok=True)
    rr = Path(a.inputs) / "rruff"
    t0 = time.time()
    entries = [
        K.parse_dif(
            open(f, encoding="latin1").read(),
            source=os.path.basename(f),
            parse_doublets=(a.variant == "default"),
        )
        for f in sorted(glob.glob(str(rr / "DIF" / "*.txt")))
    ]
    lib = K.build_library(entries)
    queries = list(csv.DictReader(open(Path(a.inputs) / "split_queries.csv")))
    rows = []
    for q in queries:
        x, y = K.read_xy(open(rr / q["path"], encoding="latin1").read())
        r = K.identify(x, y, lib, exclude_specimens=[q["rruffid"]])
        names = [K.normalize_name(c["name"]) for c in r["candidates"]]
        t = K.normalize_name(q["name"])
        rows.append(
            dict(
                rruffid=q["rruffid"],
                query_file=q["path"],
                true=t,
                pred1=names[0] if names else "",
                score1=round(r["candidates"][0]["score"], 6) if names else 0.0,
                margin=0.0 if r["margin"] is None else round(r["margin"], 6),
                rank_true=names.index(t) + 1 if t in names else "",
                flags=";".join(r["flags"]),
                top5=";".join(names[:5]),
            )
        )
    with open(out / "predictions.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    rk = [int(r["rank_true"]) if r["rank_true"] != "" else 99 for r in rows]
    corr = np.array([k == 1 for k in rk])
    mg = np.array([r["margin"] for r in rows])
    qs = np.quantile(mg, [0.25, 0.5, 0.75])
    by_q = [
        float(corr[(mg >= lo) & (mg < hi)].mean())
        for lo, hi in zip([-9, *qs], [*qs, 9])
    ]

    def flag(f):
        return np.array([f in r["flags"] for r in rows])

    summ = dict(
        variant=a.variant,
        n=len(rows),
        top1=float(corr.mean()),
        top3=float(np.mean([k <= 3 for k in rk])),
        top5=float(np.mean([k <= 5 for k in rk])),
        task_score=float(np.mean([1 if k == 1 else 0.5 if k <= 3 else 0 for k in rk])),
        top1_by_margin_quartile=[round(v, 3) for v in by_q],
        ambiguous_fraction=float(flag("ambiguous").mean()),
        top1_if_ambiguous=float(corr[flag("ambiguous")].mean()),
        top1_if_not_flagged=float(
            corr[np.array([r["flags"] == "" for r in rows])].mean()
        ),
        low_score_fraction=float(flag("low_score").mean()),
        library_entries=len(lib.names),
        library_skipped=len(lib.skipped),
    )
    dump(summ, out / "summary.json", indent=1)
    dump(lib.skipped, out / "library_skipped.json", indent=1, sort_keys=True)
    env = dict(
        python=platform.python_version(),
        numpy=np.__version__,
        platform=platform.platform(),
        scipy=__import__("scipy").__version__,
        network_during_analysis=False,
        randomness="none",
        kernel_sha256=sha(SKILL),
        runner_sha256=sha(__file__),
        split_sha256=sha(Path(a.inputs) / "split_queries.csv"),
    )
    dump(env, out / "environment.json", indent=1, sort_keys=True)
    dump(dict(seconds=round(time.time() - t0)), out / "run_log.json")
    volatile = {
        "artifact_manifest.json",
        "environment.json",
        "run_log.json",
    }  # machine/time dependent
    dump(
        {
            p.name: sha(p)
            for p in sorted(out.iterdir())
            if p.suffix in (".json", ".csv") and p.name not in volatile
        },
        out / "artifact_manifest.json",
        indent=1,
    )
    print(json.dumps(summ, indent=1))


if __name__ == "__main__":
    main()
