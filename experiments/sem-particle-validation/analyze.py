"""Summarise results/<stage>.json into results/summary.json (CPU). Usage: python -P analyze.py"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

R = Path(__file__).resolve().parent / "results"


def load(st: str):
    p = R / f"{st}.json"
    return json.loads(p.read_text()) if p.exists() else []


def full_score(e: dict) -> float:
    def ok(p, g):
        return bool(np.isfinite(p) and np.isfinite(g) and abs(p - g) <= 0.15 * g)

    return float(
        np.mean(
            [
                e["dice"],
                e["f1_iou50"],
                ok(e["count_pred"], e["count_gt"]),
                ok(e["median_ecd_pred_px"], e["median_ecd_gt_px"]),
            ]
        )
    )


def aversa_summary(rows: list[dict]) -> dict:
    out = {}
    for v in sorted({e["variant"] for e in rows}):
        for name, sel in (
            ("all", lambda e: True),
            ("manual_only", lambda e: not e["model_assisted"]),
            ("gt_ecd_lt10px", lambda e: e["median_ecd_gt_px"] < 10),
            ("gt_ecd_10_40px", lambda e: 10 <= e["median_ecd_gt_px"] < 40),
            ("gt_ecd_ge40px", lambda e: e["median_ecd_gt_px"] >= 40),
        ):
            s = [e for e in rows if e["variant"] == v and sel(e)]
            if not s:
                continue
            b = [
                e["median_ecd_pred_px"] / e["median_ecd_gt_px"] - 1
                for e in s
                if np.isfinite(e["median_ecd_pred_px"]) and e["median_ecd_gt_px"] > 0
            ]
            out[f"{v}|{name}"] = {
                "n": len(s),
                "score": float(np.mean([full_score(e) for e in s])),
                "dice": float(np.mean([e["dice"] for e in s])),
                "f1": float(np.mean([e["f1_iou50"] for e in s])),
                "median_ecd_bias": float(np.median(b)) if b else None,
            }
    return out


def partial_summary(rows: list[dict], keys: tuple) -> dict:
    out: dict = {}
    for e in rows:
        out.setdefault("|".join(str(e[k]) for k in keys), []).append(e)
    return {
        k: {
            "n_images": len(v),
            "n_particles": int(sum(e["n"] for e in v)),
            "recall_iou50": float(
                np.average([e["recall_iou50"] for e in v], weights=[e["n"] for e in v])
            ),
            "mean_iou": float(
                np.average([e["mean_iou"] for e in v], weights=[e["n"] for e in v])
            ),
            "median_image_bias": float(np.nanmedian([e["median_ecd_bias"] for e in v])),
            "images_within_5pct": float(
                np.mean(
                    [
                        abs(e["median_ecd_bias"]) <= 0.05
                        for e in v
                        if np.isfinite(e["median_ecd_bias"])
                    ]
                )
            ),
        }
        for k, v in sorted(out.items())
    }


def main() -> None:
    s = {
        "zeroshot": aversa_summary(load("zeroshot")),
        "groupcv": aversa_summary(load("groupcv")),
        "npsize": partial_summary(load("npsize"), ("lab", "method", "variant")),
    }
    fs = load("fewshot")
    if fs:
        s["fewshot"] = partial_summary(fs, ("train_lab", "k", "method", "variant"))
        test_ids = {
            (e["train_lab"], e["k"]): {
                x["scan_id"]
                for x in fs
                if x["train_lab"] == e["train_lab"] and x["k"] == e["k"]
            }
            for e in fs
        }
        base = []
        for (labn, k), ids in test_ids.items():
            base += [
                dict(e, train_lab=labn, k=k)
                for e in load("npsize")
                if e["method"] == "zeroshot" and e["scan_id"] in ids
            ]
        s["fewshot_baseline_zeroshot_same_images"] = partial_summary(
            base, ("train_lab", "k", "method", "variant")
        )
    (R / "summary.json").write_text(json.dumps(s, indent=1) + "\n")
    for part, d in s.items():
        for k, v in d.items():
            print(
                f"{part:38s} {k:40s} "
                + " ".join(
                    f"{a}={b:.3f}" if isinstance(b, float) else f"{a}={b}"
                    for a, b in v.items()
                )
            )


if __name__ == "__main__":
    main()
