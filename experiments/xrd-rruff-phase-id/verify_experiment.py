"""Independently check the saved results and rerun the experiment offline.

1. Compare the archived files with artifact_manifest.json, and recompute n and top-1/3/5 from
   results/<variant>/predictions.csv. This does not trust summary.json.
2. Check the archived inputs: split_queries.csv and the kernel/runner hashes recorded in environment.json.
3. Rerun run_experiment.py for each variant into a temporary directory, and compare every artifact hash in
   artifact_manifest.json. The hash files are machine/time-independent; environment.json and run_log.json are excluded.
4. Reference variant only: query-by-query identity with the output of the original reference-workflow run
   (results/xrd_id_heldout.csv by default; --archived-reference CSV to use another copy).
Steps 3 and 4 are needed for a complete verification; when one is skipped, verification.json has status "partial",
lists the skipped steps and all_passed is false.
Writes results/verification.json.
Usage: python verify_experiment.py [--inputs DIR] [--archived-reference CSV] [--skip-rerun]
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def metrics(pred_csv):
    rows = list(csv.DictReader(open(pred_csv)))
    rk = [int(r["rank_true"]) if r["rank_true"] else 99 for r in rows]
    n = len(rk)
    return dict(
        n=n,
        top1=sum(k == 1 for k in rk) / n,
        top3=sum(k <= 3 for k in rk) / n,
        top5=sum(k <= 5 for k in rk) / n,
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--inputs", default=str(ROOT / "inputs"))
    ap.add_argument(
        "--archived-reference", default=str(ROOT / "results" / "xrd_id_heldout.csv")
    )
    ap.add_argument("--skip-rerun", action="store_true")
    a = ap.parse_args()
    checks, fails = [], []

    def check(ok, msg):
        checks.append(dict(ok=bool(ok), check=msg))
        (fails.append(msg) if not ok else None)
        print(("ok    " if ok else "FAIL  ") + msg)

    src = json.loads((ROOT / "inputs" / "sources.json").read_text())
    check(
        sha(Path(a.inputs) / "split_queries.csv") == src["split_queries"]["sha256"],
        "split_queries.csv matches sources.json",
    )
    for v in ("default", "reference"):
        d = ROOT / "results" / v
        manifest = json.loads((d / "artifact_manifest.json").read_text())
        edited = [
            k for k, h in manifest.items() if not (d / k).is_file() or sha(d / k) != h
        ]
        check(
            manifest and not edited,
            f"{v}: archived files match artifact_manifest.json"
            + (f" (not {', '.join(edited)})" if edited else ""),
        )
        s = json.loads((d / "summary.json").read_text())
        m = metrics(d / "predictions.csv")
        for k in ("n", "top1", "top3", "top5"):
            check(
                abs(s[k] - m[k]) < 1e-12,
                f"{v}: {k} recomputed from predictions.csv ({m[k]:.4f})",
            )
        env = json.loads((d / "environment.json").read_text())
        check(
            env["kernel_sha256"]
            == sha(ROOT.parents[1] / "skills/xrd-phase-identification/kernel.py"),
            f"{v}: kernel unchanged since the run",
        )
        check(
            env["runner_sha256"] == sha(ROOT / "run_experiment.py"),
            f"{v}: runner unchanged since the run",
        )
    skipped = []
    have_archive = bool(a.archived_reference) and Path(a.archived_reference).is_file()
    if not have_archive:
        skipped.append(
            f"query-level identity with the archived reference output ({Path(a.archived_reference or 'none').name} not found)"
        )
    if a.skip_rerun:
        skipped.append("offline rerun of both variants (--skip-rerun)")
    if have_archive:
        arch = {r["rruffid"]: r for r in csv.DictReader(open(a.archived_reference))}
        new = {
            r["rruffid"]: r
            for r in csv.DictReader(open(ROOT / "results/reference/predictions.csv"))
        }
        same = sum(
            arch[k]["pred1"] == new[k]["pred1"] and arch[k]["top5"] == new[k]["top5"]
            for k in arch
        )
        check(
            same == len(arch) == len(new),
            f"reference variant reproduces the archived workflow query by query ({same}/{len(arch)})",
        )
    if not a.skip_rerun:
        with tempfile.TemporaryDirectory() as tmp:
            for v in ("default", "reference"):
                r = subprocess.run(
                    [
                        sys.executable,
                        "-P",
                        str(ROOT / "run_experiment.py"),
                        "--inputs",
                        a.inputs,
                        "--out",
                        tmp,
                        "--variant",
                        v,
                    ],
                    capture_output=True,
                    text=True,
                )
                check(r.returncode == 0, f"{v}: rerun exits 0")
                if r.returncode != 0:
                    print("\n".join(r.stderr.strip().splitlines()[-5:]))
                    continue
                old = json.loads(
                    (ROOT / "results" / v / "artifact_manifest.json").read_text()
                )
                new = json.loads((Path(tmp) / v / "artifact_manifest.json").read_text())
                same = sum(old.get(k) == new.get(k) for k in old)
                check(
                    same == len(old) == len(new),
                    f"{v}: {same}/{len(old)} artifact hashes identical after rerun",
                )
    report = dict(
        status="partial" if skipped else "complete",
        all_passed=not fails and not skipped,
        skipped=skipped,
        n_checks=len(checks),
        n_failed=len(fails),
        checks=checks,
    )
    (ROOT / "results" / "verification.json").write_text(
        json.dumps(report, indent=1) + "\n"
    )
    for s_ in skipped:
        print("SKIPPED " + s_)
    print(
        f"{len(fails)} FAILED"
        if fails
        else (
            f"ALL {len(checks)} CHECKS PASSED, PARTIAL"
            if skipped
            else f"ALL {len(checks)} CHECKS PASSED"
        )
    )
    return 1 if fails or skipped else 0


if __name__ == "__main__":
    sys.exit(main())
