#!/usr/bin/env python3
"""Re-read finished tasks from the daemon's database and score them again.

    python -m harness.live_eval.rescore <data_dir> <out_dir> [T01,T05]

No daemon needed: the database is opened read-only, and no request is sent.
Use it after changing a check in ``tasks.py``, so the change is measured on
the run you already paid for.
"""

from __future__ import annotations

import json
import pathlib
import sys

from harness.live_eval import bench
from harness.live_eval.tasks import TASKS


def rescore(
    data_dir: pathlib.Path, out_dir: pathlib.Path, only: set[str] | None = None
) -> list[dict]:
    """Score every record in `out_dir` again from the database in `data_dir`."""
    d = bench.Daemon(0, data_dir)
    by_id = {t["id"]: t for t in TASKS}
    rows = []
    for f in sorted(pathlib.Path(out_dir).glob("T*.json")):
        rec = json.loads(f.read_text("utf-8"))
        if (only and rec["id"] not in only) or "frame" not in rec:
            rows.append(rec)
            continue
        seen = {
            "questions": rec.get("questions", 0),
            "plan": rec.get("plan")
            or {"seen": False, "cells_before": 0, "detail": "not recorded"},
            "decisions": rec.get("decisions", []),
        }
        ctx = bench.collect(d, rec["frame"], rec["project"], seen)
        try:
            checks = by_id[rec["id"]]["check"](ctx)
        except Exception as exc:  # noqa: BLE001 — a broken check is a result
            checks = [("the check itself ran", False, f"{type(exc).__name__}: {exc}")]
        old = {c["name"]: c["ok"] for c in rec.get("checks", [])}
        if "plan" not in rec:
            # The plan card was only seen live: keep what the live run recorded for it.
            checks = [
                (n, old.get(n, ok) if "plan" in n.lower() else ok, detail)
                for n, ok, detail in checks
            ]
        rec["checks"] = [{"name": n, "ok": ok, "detail": dt} for n, ok, dt in checks]
        rec["passed"] = sum(1 for _, ok, _ in checks if ok)
        rec["total"] = len(checks)
        rec["bounces"] = ctx["bounces"]
        rec["answers_n"] = ctx["answers_n"]
        rec["last_answer"] = ctx["last_answer"][:3000]
        rec["answer"] = ctx["answer"][:9000]
        f.write_text(json.dumps(rec, ensure_ascii=False, indent=1), "utf-8")
        rows.append(rec)
        print(
            f"{rec['id']} {rec['passed']}/{rec['total']}  answers {rec['answers_n']}  bounces {len(rec['bounces'])}"
        )
        for c in rec["checks"]:
            if not c["ok"]:
                print("     FAIL", c["name"], "—", str(c["detail"])[:140])
        for b in rec["bounces"]:
            print("     bounce", b)
    return rows


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    only = set(filter(None, (argv[2] if len(argv) > 2 else "").split(",")))
    rescore(pathlib.Path(argv[0]), pathlib.Path(argv[1]), only)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
