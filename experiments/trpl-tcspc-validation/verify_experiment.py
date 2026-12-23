"""Check the archived results against the acceptance criteria stated in REPORT.md. Exit code 1 on any failure.
Every stage must be present with the expected rows (oxford 15 curves, bath 7 temperatures, rate: the synthetic copy
and the three measured models). A missing stage is a failed check unless --allow-partial is given; then status is
"partial", the skipped stages are listed and all_passed is false.
Usage: python -P verify_experiment.py [--results DIR] [--allow-partial]"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ap = argparse.ArgumentParser()
ap.add_argument("--results", default=str(ROOT / "results"))
ap.add_argument("--allow-partial", action="store_true")
args = ap.parse_args()
R = Path(args.results)
checks: list[tuple[str, bool, str]] = []
skipped: list[str] = []
RATE_TAGS = ("synthetic_traps", "measured_bulk", "measured_transport", "measured_traps")


def check(name: str, ok: bool, detail: str = "") -> None:
    checks.append((name, bool(ok), detail))


def stage(name: str, n_expected, count):
    p = R / f"{name}.json"
    if not p.exists():
        if args.allow_partial:
            skipped.append(name)
        else:
            check(f"stage {name} present", False, f"missing {p}")
        return None
    data = json.loads(p.read_text())
    n = count(data)
    check(f"stage {name}: expected rows", n == n_expected, f"{n} vs {n_expected}")
    return data


ox = stage("oxford", 15, len)
if ox is not None:
    with_auth = [r for r in ox if r["authors_pileup"] is not None]
    check(
        "oxford: pile-up % equals the authors' column (1 decimal) on every curve they report",
        len(with_auth) == 11
        and all(round(r["pileup"], 1) == r["authors_pileup"] for r in with_auth),
        f"{len(with_auth)} curves",
    )
    high = [r for r in ox if r["peak_counts"] >= 3000]
    check(
        "oxford: raw and isotonic t(1/e) agree within 2 % when the peak has >= 3000 counts",
        bool(high)
        and all(
            abs(r["raw_t_1e"] - r["isotonic_t_1e"]) <= 0.02 * r["isotonic_t_1e"]
            for r in high
        ),
        f"{len(high)} curves",
    )
    fapi_perov = [r for r in ox if "FAPI1_Perov" in r["sample"]]
    check(
        "oxford: the low-count FAPbI3 top-side curves are flagged t_1e_definition_sensitive",
        len(fapi_perov) == 3
        and all("t_1e_definition_sensitive" in r["flags"] for r in fapi_perov),
        f"{len(fapi_perov)} curves",
    )
    check(
        "oxford: pile-up above 5 % is flagged",
        bool(ox) and all(("pileup" in r["flags"]) == (r["pileup"] > 5) for r in ox),
    )

bath_rows = stage("bath", 7, len)
if bath_rows is not None:
    bath = {r["T_K"]: r for r in bath_rows}
    ref = {
        r["T_K"]: r
        for r in json.loads((ROOT / "inputs" / "bath_reference.json").read_text())[
            "rows"
        ]
    }
    # a missing temperature has already failed the row count above
    ref = {T: r for T, r in ref.items() if T in bath}
    check(
        "bath: tail fit selects the same number of components as the reference at every temperature",
        bool(ref) and all(bath[T]["n_components"] == ref[T]["n_selected"] for T in ref),
    )
    check(
        "bath: <tau>int and <tau>amp within 0.02 ns of the reference",
        all(
            abs(bath[T]["tau_int"] - ref[T]["tau_int_ns"]) <= 0.02
            and abs(bath[T]["tau_amp"] - ref[T]["tau_amp_ns"]) <= 0.02
            for T in ref
        ),
    )
    check(
        "bath: reference t(1/e) inside the isotonic 95 % interval or within one 25 ps bin of it",
        all(
            bath[T]["t_1e_isotonic_ci95"][0] - 0.025
            <= ref[T]["t_1e_ns"]
            <= bath[T]["t_1e_isotonic_ci95"][1] + 0.025
            for T in ref
        ),
    )
    acq = {  # acquisition flags; interval_uncalibrated is about the uncertainty estimate, not the acquisition
        "pileup",
        "interpulse_carryover",
        "high_background",
        "incomplete_decay",
        "no_prepulse_background",
    }
    check(
        "bath: no acquisition flags",
        all(not acq & set(bath[T]["flags"]) for T in bath),
    )

rate = stage("rate", len(RATE_TAGS), lambda d: sum(t in d for t in RATE_TAGS))
if rate is not None:
    s = rate.get("synthetic_traps")
    if s:
        lo, hi = s["profile_ci95"]
        check(
            "rate: known-truth copy of the design is reportable, k2 within 10 % and inside the profile interval",
            s["verdict"] == "reportable"
            and abs(s["k2"] / 7.45e-11 - 1) <= 0.10
            and (lo or 0) <= 7.45e-11 <= (hi or 1),
            f"k2 {s['k2']:.3g} {s['profile_ci95']}",
        )
    for tag in ("measured_bulk", "measured_transport", "measured_traps"):
        m = rate.get(tag)
        if m:
            check(
                f"rate: {tag} is not reported as a k2 (verdict != reportable)",
                m["verdict"] != "reportable",
                f"{m['verdict']}, k2 {m['k2']:.3g}, residual/noise {m['residual_over_noise']:.1f}",
            )
    m = rate.get("measured_traps")
    if m:
        check(
            "rate: measured, trap model: every refit grid converged",
            m["grid"]["rms_log_diff"] < 0.02,
            f"{m['grid']['rms_log_diff']:.4f}",
        )

for name, ok, detail in checks:
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""))
(R / "verification.json").write_text(
    json.dumps(
        {
            "status": "partial" if skipped else "complete",
            "all_passed": not skipped and all(c[1] for c in checks),
            "skipped": skipped,
            "checks": [{"name": n, "passed": o, "detail": d} for n, o, d in checks],
        },
        indent=1,
    )
    + "\n"
)
for st in skipped:
    print("SKIPPED stage " + st)
sys.exit(0 if not skipped and all(c[1] for c in checks) else 1)
