"""Check results/summary.json against the acceptance criteria in REPORT.md (fixed before the rerun, from the
development runs). Exit code 1 on any failure.

Every stage must be present with the expected keys and image counts, and summary.json must equal a fresh summary of
the stage files. A missing stage is a failed check unless --allow-partial is given; then status is "partial", the
skipped stages are listed and all_passed is false.
Usage: python -P verify_experiment.py [--results DIR] [--allow-partial]"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--results", default=str(HERE / "results"))
ap.add_argument("--allow-partial", action="store_true")
args = ap.parse_args()
R = Path(args.results)
S = json.loads((R / "summary.json").read_text())
checks: list[tuple[str, bool, str]] = []
skipped: list[str] = []
complete: set[str] = set()  # stages with every expected entry


def check(name: str, ok: bool, detail: str) -> None:
    checks.append((name, bool(ok), detail))


# expected entries per stage: key prefix -> number of images (n for Aversa, n_images for nPSize)
AVERSA = {
    "all": 153,
    "manual_only": 39,
    "gt_ecd_lt10px": 20,
    "gt_ecd_10_40px": 86,
    "gt_ecd_ge40px": 47,
}
VARIANTS = ("raw", "edge0.2", "edge0.5")
EXPECTED = {
    "zeroshot": {f"{v}|{k}": n for v in VARIANTS for k, n in AVERSA.items()},
    "groupcv": {f"{v}|{k}": n for v in VARIANTS for k, n in AVERSA.items()},
    "npsize": {
        f"{lab}|{m}|{v}": n
        for lab, n in (("BAM", 56), ("LNE", 120))
        for m in ("zeroshot", "aversa_ft")
        for v in VARIANTS
    },
    "fewshot": {
        f"{lab}|{k}|{m}|{v}": n
        for lab, k, n in (
            ("BAM", 5, 51),
            ("BAM", 10, 46),
            ("LNE", 5, 115),
            ("LNE", 10, 110),
        )
        for m in ("fewshot_cpsam", "fewshot_aversa_ft")
        for v in VARIANTS
    },
}
for stage, exp in EXPECTED.items():
    got = S.get(stage) or {}
    if not got:
        if args.allow_partial:
            skipped.append(stage)
        else:
            check(f"stage {stage} present", False, "missing from summary.json")
        continue
    counts = {k: v.get("n", v.get("n_images")) for k, v in got.items()}
    if counts == exp:
        complete.add(stage)
    check(
        f"stage {stage}: expected entries and image counts",
        counts == exp,
        (
            "ok"
            if counts == exp
            else f"missing {sorted(set(exp) - set(counts))}, differing "
            f"{sorted(k for k in exp if k in counts and counts[k] != exp[k])}"
        ),
    )
sys.path.insert(0, str(HERE))
import analyze  # noqa: E402

analyze.R = R
fresh = {
    "zeroshot": analyze.aversa_summary(analyze.load("zeroshot")),
    "groupcv": analyze.aversa_summary(analyze.load("groupcv")),
    "npsize": analyze.partial_summary(
        analyze.load("npsize"), ("lab", "method", "variant")
    ),
}
if analyze.load("fewshot"):
    fresh["fewshot"] = analyze.partial_summary(
        analyze.load("fewshot"), ("train_lab", "k", "method", "variant")
    )
stale = [k for k, v in fresh.items() if json.loads(json.dumps(v)) != (S.get(k) or {})]
check(
    "summary.json equals a fresh summary of the stage files",
    not stale,
    f"stale: {stale}" if stale else "ok",
)
# thresholds need a stage with all its entries; an incomplete one has already failed above
if {"zeroshot", "groupcv"} <= complete:
    z, g = S["zeroshot"], S["groupcv"]
    check(
        "Aversa: session-grouped fine-tuning scores >= 0.90 out of fold and >= 0.15 above zero-shot",
        g["raw|all"]["score"] >= 0.90
        and g["raw|all"]["score"] - z["raw|all"]["score"] >= 0.15,
        f"{g['raw|all']['score']:.3f} vs {z['raw|all']['score']:.3f}",
    )
    check(
        "Aversa: fine-tuning holds on manual-only labels (>= 0.90)",
        g["raw|manual_only"]["score"] >= 0.90,
        f"{g['raw|manual_only']['score']:.3f}",
    )
    check(
        "Aversa: zero-shot fails below 10 px (F1 < 0.6) and fine-tuning recovers it (F1 >= 0.85)",
        z["raw|gt_ecd_lt10px"]["f1"] < 0.6 and g["raw|gt_ecd_lt10px"]["f1"] >= 0.85,
        f"{z['raw|gt_ecd_lt10px']['f1']:.3f} -> {g['raw|gt_ecd_lt10px']['f1']:.3f}",
    )
    check(
        "Aversa: edge level 0.2 reproduces the Aversa labels' size (|bias| <= 3 %) for the fine-tuned model",
        abs(g["edge0.2|all"]["median_ecd_bias"]) <= 0.03,
        f"{g['edge0.2|all']['median_ecd_bias']:+.3f}",
    )
if "npsize" in complete:
    n = S["npsize"]
    for labn in ("BAM", "LNE"):
        check(
            f"nPSize {labn}: zero-shot detects >= 97 % of outlined particles",
            n[f"{labn}|zeroshot|raw"]["recall_iou50"] >= 0.97,
            f"{n[f'{labn}|zeroshot|raw']['recall_iou50']:.3f}",
        )
        check(
            f"nPSize {labn}: the Aversa-trained model oversizes by > 6 % without the edge convention",
            n[f"{labn}|aversa_ft|raw"]["median_image_bias"] > 0.06,
            f"{n[f'{labn}|aversa_ft|raw']['median_image_bias']:+.3f}",
        )
        for m in ("zeroshot", "aversa_ft"):
            b = n[f"{labn}|{m}|edge0.5"]["median_image_bias"]
            check(
                f"nPSize {labn}: {m} with edge level 0.5 has |median size bias| <= 2 %",
                abs(b) <= 0.02,
                f"{b:+.3f}",
            )
if "fewshot" in complete:
    for k, v in S["fewshot"].items():
        if k.endswith("edge0.5"):
            check(
                f"few-shot {k}: |median size bias| <= 3 % and recall >= 0.95",
                abs(v["median_image_bias"]) <= 0.03 and v["recall_iou50"] >= 0.95,
                f"bias {v['median_image_bias']:+.3f}, recall {v['recall_iou50']:.3f}",
            )
for name, ok, d in checks:
    print(("PASS " if ok else "FAIL ") + name + f"  [{d}]")
(R / "verification.json").write_text(
    json.dumps(
        {
            "status": "partial" if skipped else "complete",
            "all_passed": not skipped and all(c[1] for c in checks),
            "skipped": skipped,
            "checks": [{"name": a, "passed": b, "detail": c} for a, b, c in checks],
        },
        indent=1,
    )
    + "\n"
)
for st in skipped:
    print("SKIPPED stage " + st)
sys.exit(0 if not skipped and all(c[1] for c in checks) else 1)
