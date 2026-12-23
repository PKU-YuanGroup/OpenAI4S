"""Summarise results/<split>/records.csv and check the acceptance criteria (written before the test split was run).

Thresholds: score_two and score_three in the kernel must equal the dev-split 95th percentiles of phase_score (2-phase fit on single
spectra; 3-phase fit on two-phase mixtures) within 0.01. All other checks are on the test split. The first seven are unchanged since the first run;
the absent and axis checks were added before the third run.
Every stage must be present with the expected row count (dev: 248 single + 100 + 100 + 60 mixtures + 248 absent + 248
offset5; test: 670 + 100 + 100 + 60 + 670 + 670). A missing stage is a failed check unless --allow-partial is given; then status is "partial", the skipped
checks are listed and all_passed is false.
The kernel, runner and split hashes recorded in environment.json are compared with the files; a difference is reported as a note,
because the records are then those of an earlier version.
Writes <results>/summary.json and <results>/verification.json; exit code 1 on any failure.
Usage: python -P verify_experiment.py [--results DIR] [--allow-partial]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from importlib import util
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
R = ROOT / "results"
EXPECTED = {
    "dev": dict(single=248, mix50=100, mix70=100, mix3=60, absent=248, offset5=248),
    "test": dict(single=670, mix50=100, mix70=100, mix3=60, absent=670, offset5=670),
}
spec = util.spec_from_file_location(
    "rk", ROOT.parents[1] / "skills" / "raman-phase-identification" / "kernel.py"
)
K = util.module_from_spec(spec)
sys.modules["rk"] = K
spec.loader.exec_module(K)


def records(split):
    rows = list(csv.DictReader(open(R / split / "records.csv")))
    for r in rows:
        r["truth"] = r["truth"].split(";")
        for k in (
            "rank",
            "auto_phases",
            "known_k_phases",
            "baseline_rank",
            "baseline_components",
        ):
            r[k] = [x for x in r.get(k, "").split(";") if x]
        r["gains"] = [float(x) for x in r.get("gains", "").split(";") if x]
        r["unique"] = [int(x) for x in r.get("min_unique_peaks", "").split(";") if x]
    return rows


def summarise(rows):
    out = {}
    for kind in ("single", "mix50", "mix70", "mix3", "absent", "offset5"):
        rs = [r for r in rows if r["kind"] == kind and not r.get("error")]
        if not rs:
            continue
        k = len(rs[0]["truth"])
        m = lambda f: float(np.mean([f(r) for r in rs]))  # noqa: E731
        s = dict(
            n=len(rs),
            n_errors=sum(1 for r in rows if r["kind"] == kind and r.get("error")),
        )
        s["auto_reports_mixture"] = m(lambda r: len(r["auto_phases"]) > 1)
        s["auto_right_phase_count"] = m(lambda r: len(r["auto_phases"]) == k)
        s["auto_exact"] = m(lambda r: set(r["auto_phases"]) == set(r["truth"]))
        s["auto_correct_phases"] = m(
            lambda r: len(set(r["auto_phases"]) & set(r["truth"]))
        )
        fl = lambda r, f: f in r["flags"].split(";")  # noqa: E731
        s["flag_unexplained_peaks"] = m(lambda r: fl(r, "unexplained_peaks"))
        s["flag_low_score"] = m(lambda r: fl(r, "low_score"))
        s["flag_missing_phase_warning"] = m(
            lambda r: fl(r, "unexplained_peaks") or fl(r, "low_score")
        )
        s["high_confidence_without_warning"] = m(
            lambda r: r["confidence"] == "high"
            and not (fl(r, "unexplained_peaks") or fl(r, "low_score"))
        )
        s["flag_axis_offset"] = m(lambda r: fl(r, "axis_offset"))
        if kind in ("absent", "offset5"):
            if kind == "offset5":
                s["top1"] = m(lambda r: r["rank"][0] == r["truth"][0])
            out[kind] = s
            continue
        if kind == "single":
            s["top1"] = m(lambda r: r["rank"][0] == r["truth"][0])
            s["top3"] = m(lambda r: r["truth"][0] in r["rank"][:3])
            s["top5"] = m(lambda r: r["truth"][0] in r["rank"][:5])
            s["by_confidence"] = {
                c: dict(
                    n=sum(r["confidence"] == c for r in rs),
                    top1=(
                        float(
                            np.mean(
                                [
                                    r["rank"][0] == r["truth"][0]
                                    for r in rs
                                    if r["confidence"] == c
                                ]
                            )
                        )
                        if any(r["confidence"] == c for r in rs)
                        else None
                    ),
                )
                for c in ("high", "moderate", "low")
            }
            s["top1_by_laser"] = {
                lz: float(
                    np.mean(
                        [
                            r["rank"][0] == r["truth"][0]
                            for r in rs
                            if r["laser_nm"] == lz
                        ]
                    )
                )
                for lz in sorted({r["laser_nm"] for r in rs})
            }
        else:
            s["known_k_exact"] = m(
                lambda r: set(r["known_k_phases"]) == set(r["truth"])
            )
            s["known_k_correct_phases"] = m(
                lambda r: len(set(r["known_k_phases"]) & set(r["truth"]))
            )
            s["rank1_is_a_phase"] = m(lambda r: r["rank"][0] in r["truth"])
        if rs[0].get("baseline_rank"):
            s["baseline_rank1_correct"] = m(
                lambda r: r["baseline_rank"][0] in r["truth"]
            )
            s["baseline_mean_components"] = m(lambda r: len(r["baseline_components"]))
            s["baseline_single_component_rate"] = m(
                lambda r: len(r["baseline_components"]) == 1
            )
            s["baseline_exact"] = m(
                lambda r: set(r["baseline_components"]) == set(r["truth"])
            )
            s["baseline_top_k_exact"] = m(
                lambda r: set(r["baseline_components"][:k]) == set(r["truth"])
            )
            s["baseline_top_k_correct_phases"] = m(
                lambda r: len(set(r["baseline_components"][:k]) & set(r["truth"]))
            )
            s["baseline_contains_all"] = m(
                lambda r: set(r["truth"]) <= set(r["baseline_components"])
            )
        out[kind] = s
    return out


def main():
    global R
    ap = argparse.ArgumentParser()
    ap.add_argument("--results", default=str(R))
    ap.add_argument("--allow-partial", action="store_true")
    a = ap.parse_args()
    R = Path(a.results)
    summary, checks, skipped, notes = {}, [], [], []

    def check(name, ok, detail):
        checks.append(dict(name=name, passed=bool(ok), detail=detail))

    def compare_hashes(split):
        env = R / split / "environment.json"
        if not env.exists():
            notes.append(f"{split}: no environment.json, versions unknown")
            return
        recorded = json.loads(env.read_text())
        queries = f"split_{'queries' if split == 'test' else 'dev'}.csv"
        for key, path in (
            ("kernel_sha256", Path(spec.origin)),
            ("runner_sha256", ROOT / "run_experiment.py"),
            ("split_sha256", ROOT / "inputs" / queries),
        ):
            if recorded.get(key) != hashlib.sha256(path.read_bytes()).hexdigest():
                notes.append(f"{split}: {path.name} has changed since the run")

    def present(split):
        f = R / split / "records.csv"
        if not f.exists():
            if a.allow_partial:
                skipped.append(f"{split} split (no {f.relative_to(R)})")
            else:
                check(f"{split} records present", False, f"missing {f}")
            return None
        rows = records(split)
        n = {
            k: sum(r["kind"] == k and not r.get("error") for r in rows)
            for k in EXPECTED[split]
        }
        absent = [k for k, v in n.items() if v == 0]
        if absent and a.allow_partial:
            skipped.append(f"{split} split (no rows for {', '.join(absent)})")
            return None
        check(
            f"{split}: every stage has the expected number of rows",
            n == EXPECTED[split],
            f"{n} vs {EXPECTED[split]}",
        )
        compare_hashes(split)
        return None if absent else rows

    dev = present("dev") or []
    if dev:
        summary["dev"] = summarise(dev)
        cfg = K.default_config()

        def score(r, k):  # phase_score of the k-phase fit (k = 2 or 3)
            return r["gains"][k - 2] + cfg["peak_weight"] * min(
                r["unique"][k - 1], cfg["peak_cap"]
            )

        g2 = float(
            np.quantile(
                [score(r, 2) for r in dev if r["kind"] == "single" and r["gains"]], 0.95
            )
        )
        g3 = float(
            np.quantile(
                [
                    score(r, 3)
                    for r in dev
                    if r["kind"] in ("mix50", "mix70") and len(r["gains"]) > 1
                ],
                0.95,
            )
        )
        summary["thresholds"] = dict(
            dev_score_two_q95=round(g2, 4),
            dev_score_three_q95=round(g3, 4),
            kernel_score_two=cfg["score_two"],
            kernel_score_three=cfg["score_three"],
            peak_weight=cfg["peak_weight"],
            peak_cap=cfg["peak_cap"],
        )
        check(
            "kernel phase-count thresholds equal the dev-split 95th percentiles (within 0.01)",
            abs(cfg["score_two"] - g2) <= 0.01 and abs(cfg["score_three"] - g3) <= 0.01,
            f"score_two {cfg['score_two']} vs {g2:.4f}, score_three {cfg['score_three']} vs {g3:.4f}",
        )
    test = present("test")
    if test is not None:
        t = summarise(test)
        summary["test"] = t
        s = t["single"]
        check(
            "single phase: top-1 >= 0.77 and >= the shipped Skill's top-1 + 0.25",
            s["top1"] >= 0.77 and s["top1"] >= s["baseline_rank1_correct"] + 0.25,
            f"{s['top1']:.3f} vs {s['baseline_rank1_correct']:.3f}",
        )
        check(
            "single phase: auto mode reports a mixture for <= 8 % of single-phase spectra",
            s["auto_reports_mixture"] <= 0.08,
            f"{s['auto_reports_mixture']:.3f}",
        )
        for kind, lo in (("mix50", 0.45), ("mix70", 0.30)):
            v = t[kind]
            check(
                f"{kind}: known-count fit names exactly both phases in >= {lo:.0%} and more often than the shipped Skill's top-2",
                v["known_k_exact"] >= lo
                and v["known_k_exact"] > v["baseline_top_k_exact"],
                f"{v['known_k_exact']:.3f} vs {v['baseline_top_k_exact']:.3f}",
            )
        check(
            "mix50: auto mode reports a mixture for >= 50 %",
            t["mix50"]["auto_reports_mixture"] >= 0.5,
            f"{t['mix50']['auto_reports_mixture']:.3f}",
        )
        v = t["mix3"]
        check(
            "mix3: known-count fit finds more of the 3 phases than the shipped Skill's top-3",
            v["known_k_correct_phases"] > v["baseline_top_k_correct_phases"],
            f"{v['known_k_correct_phases']:.2f} vs {v['baseline_top_k_correct_phases']:.2f}",
        )
        # Added before the third test run, from the dev split of that kernel (dev values in brackets).
        ab, of = t["absent"], t["offset5"]
        check(
            "absent: a missing-phase warning (unexplained_peaks or low_score) for >= 30 % of spectra whose mineral is "
            "not in the library, and >= 2x the rate when it is [dev 0.391 vs 0.121]",
            ab["flag_missing_phase_warning"] >= 0.30
            and ab["flag_missing_phase_warning"] >= 2 * s["flag_missing_phase_warning"],
            f"{ab['flag_missing_phase_warning']:.3f} vs {s['flag_missing_phase_warning']:.3f}",
        )
        check(
            "axis: axis_offset raised for >= 50 % of spectra shifted by +5 cm^-1 and <= 15 % of unshifted ones "
            "[dev 0.637 / 0.089]",
            of["flag_axis_offset"] >= 0.50 and s["flag_axis_offset"] <= 0.15,
            f"{of['flag_axis_offset']:.3f} / {s['flag_axis_offset']:.3f}",
        )
    (R / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    (R / "verification.json").write_text(
        json.dumps(
            dict(
                status="partial" if skipped else "complete",
                all_passed=not skipped and all(c["passed"] for c in checks),
                skipped=skipped,
                notes=notes,
                checks=checks,
            ),
            indent=1,
        )
        + "\n"
    )
    for c in checks:
        print(("PASS " if c["passed"] else "FAIL ") + c["name"] + f"  [{c['detail']}]")
    for s in skipped:
        print("SKIPPED " + s)
    for s in notes:
        print("NOTE " + s)
    sys.exit(0 if not skipped and all(c["passed"] for c in checks) else 1)


if __name__ == "__main__":
    main()
