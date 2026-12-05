#!/usr/bin/env python3
"""Summarise one benchmark run, or compare two.

    python -m harness.live_eval.summary <out_dir> [<other_out_dir>]

One row per task: checks passed, model calls, cells and failed cells,
completions sent back (bounces), input and output tokens, the cached share and
seconds. With a second directory, also the per-task difference (second minus
first).
"""

from __future__ import annotations

import json
import pathlib
import sys


def load(directory: pathlib.Path) -> dict[str, dict]:
    rows = {}
    for f in sorted(pathlib.Path(directory).glob("T*.json")):
        rows[f.stem] = json.loads(f.read_text("utf-8"))
    return rows


def kinds(bounces: list | None) -> str:
    out = []
    for b in bounces or []:
        head = str(b).split(":", 1)[0].strip()
        text = str(b)
        if "project_facts" in text:
            out.append("facts")
        elif "pipeline" in text.lower():
            out.append("pipeline")
        elif "past tense" in text or "past-tense" in text:
            out.append("tense")
        else:
            out.append(head[:10])
    return ",".join(out) or "-"


def show(rows: dict[str, dict]) -> dict[str, int]:
    tot = dict(
        passed=0,
        total=0,
        calls=0,
        cells=0,
        failed=0,
        bounces=0,
        tin=0,
        tout=0,
        cached=0,
        secs=0,
    )
    print(
        f"{'task':5} {'pass':5} {'calls':>5} {'cells':>5} {'fail':>4} {'bnc':>3} {'in':>9} {'out':>7} {'cached%':>7} {'secs':>5}  review / bounces"
    )
    for k, d in rows.items():
        b = d.get("bounces") or []
        tin = d.get("tokens_in") or 0
        cached = d.get("cached") or 0
        print(
            f"{k:5} {d.get('passed')}/{d.get('total'):<3} {d.get('calls') or 0:>5} {d.get('cells') or 0:>5} {d.get('cells_failed') or 0:>4} {len(b):>3} {tin:>9} {d.get('tokens_out') or 0:>7} {(100*cached//tin if tin else 0):>6}% {d.get('seconds') or 0:>5}  {','.join(d.get('review') or []) or '-'} / {kinds(b)}"
        )
        tot["passed"] += d.get("passed") or 0
        tot["total"] += d.get("total") or 0
        tot["calls"] += d.get("calls") or 0
        tot["cells"] += d.get("cells") or 0
        tot["failed"] += d.get("cells_failed") or 0
        tot["bounces"] += len(b)
        tot["tin"] += tin
        tot["tout"] += d.get("tokens_out") or 0
        tot["cached"] += cached
        tot["secs"] += d.get("seconds") or 0
    print(
        f"{'ALL':5} {tot['passed']}/{tot['total']:<3} {tot['calls']:>5} {tot['cells']:>5} {tot['failed']:>4} {tot['bounces']:>3} {tot['tin']:>9} {tot['tout']:>7} {(100*tot['cached']//tot['tin'] if tot['tin'] else 0):>6}% {tot['secs']:>5}"
    )
    return tot


def compare(a: dict[str, dict], b: dict[str, dict]) -> None:
    print("\nper task (after - before): calls, bounces, failed cells, tokens_in")
    for k in a:
        if k in b:
            x, y = a[k], b[k]
            print(
                f"{k:5} calls {y.get('calls',0)-x.get('calls',0):+4}  bounces {len(y.get('bounces') or [])-len(x.get('bounces') or []):+3}  failed {(y.get('cells_failed') or 0)-(x.get('cells_failed') or 0):+3}  in {(y.get('tokens_in') or 0)-(x.get('tokens_in') or 0):+9}  pass {x.get('passed')}/{x.get('total')} -> {y.get('passed')}/{y.get('total')}"
            )


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    a = load(pathlib.Path(argv[0]))
    show(a)
    if len(argv) > 1:
        print()
        b = load(pathlib.Path(argv[1]))
        show(b)
        compare(a, b)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
