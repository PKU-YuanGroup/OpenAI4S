"""Offline prespecified replays of the xrd-phase-identification sidecar on synthetic cases with known answers.

Each case in xrd_phase_identification_cases.json defines a small DIF library (name, d-spacings, intensities,
wavelength), a synthetic measured pattern (which entries, d-scale, zero shift, noise seed, background), and the
expectation: the rank1 name, required/forbidden flags, or an expected refusal (exception type + message fragment).
Needs numpy and scipy, which the core environment does not have; without them it exits 2 with that message.
Usage: python -m harness.evals.xrd_phase_identification [--cases PATH]
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import math
import sys
from pathlib import Path

DEFAULT_CASES_PATH = Path(__file__).with_name("xrd_phase_identification_cases.json")
EXPECT_KEYS = {"rank1", "rank1_in", "flags", "not_flags"}


def _kernel():
    path = (
        Path(__file__).resolve().parents[2]
        / "skills/xrd-phase-identification/kernel.py"
    )
    spec = importlib.util.spec_from_file_location(
        "xrd_phase_identification_eval_kernel", path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("XRD sidecar is unavailable")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _dif(entry):
    wl = entry.get("wavelength", 1.541838)
    lines = [
        f"      {entry['name']}",
        f"            X-RAY WAVELENGTH:     {wl}",
        "               2-THETA      INTENSITY    D-SPACING   H   K   L",
    ]
    for d, i in zip(entry["d"], entry["I"]):
        s = wl / (2 * d)
        tt = math.degrees(2 * math.asin(s)) if s < 1 else 0.0
        lines.append(
            f"                {tt:6.2f}        {i:6.2f}        {d:6.4f}    1   0   0"
        )
    return "\n".join(lines) + "\n"


def _pattern(np, xrd, spec, lib_entries):
    if "raw" in spec:
        return np.array(spec["raw"]["x"], float), np.array(spec["raw"]["y"], float)
    rng = np.random.default_rng(spec.get("seed", 0))
    x = np.arange(
        spec.get("start", 5.0), spec.get("stop", 90.0) + 1e-9, spec.get("step", 0.01)
    )
    y = spec.get("background", 200.0) * np.exp(-x / 40) + 20
    for name, weight in spec["phases"].items():
        e = next(e for e in lib_entries if e["name"] == name)
        d = np.array(e["d"]) * spec.get("d_scale", 1.0)
        for tt, i in zip(
            xrd.two_theta_from_d(d, spec.get("wavelength", 1.541838)), e["I"]
        ):
            if np.isfinite(tt):
                y = y + 50 * weight * i * np.exp(
                    -0.5
                    * ((x - tt - spec.get("shift", 0.0)) / spec.get("width", 0.08)) ** 2
                )
    return x, rng.poisson(y).astype(float)


def run_case(xrd, case, shared):
    import numpy as np

    if "expect_error" not in case:
        exp = case.get("expect") or {}
        if not exp or set(exp) - EXPECT_KEYS:
            return False, f"expect must use {sorted(EXPECT_KEYS)}, got {sorted(exp)}"
    lib_entries = shared[case.get("library", "common")] + case.get("extra_entries", [])
    try:
        entries = [
            xrd.parse_dif(
                _dif(e), source=f"{e['name']}__{e.get('id', 'R000000')}__x.txt"
            )
            for e in lib_entries
        ]
        lib = xrd.build_library(
            entries, wavelength=case.get("query_wavelength", xrd.CU_KALPHA_MEAN)
        )
        x, y = _pattern(np, xrd, case["pattern"], lib_entries)
        res = xrd.identify(x, y, lib, exclude_specimens=case.get("exclude", []))
    except Exception as exc:  # noqa: BLE001 - refusals are part of the contract
        exp = case.get("expect_error")
        ok = (
            bool(exp) and type(exc).__name__ == exp["type"] and exp["match"] in str(exc)
        )
        return ok, f"{type(exc).__name__}: {exc}"
    if "expect_error" in case:
        return False, "expected a refusal, got a result"
    rank1 = res["candidates"][0]["name"] if res["candidates"] else None
    ok = rank1 in exp.get("rank1_in", [exp.get("rank1", rank1)])
    ok &= all(f in res["flags"] for f in exp.get("flags", []))
    ok &= not any(f in res["flags"] for f in exp.get("not_flags", []))
    margin = "none" if res["margin"] is None else f"{res['margin']:.3f}"
    return ok, f"rank1={rank1} margin={margin} flags={res['flags']}"


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=str(DEFAULT_CASES_PATH))
    a = ap.parse_args(argv)
    try:
        import numpy  # noqa: F401
        import scipy  # noqa: F401
    except ImportError as exc:
        print(f"this eval needs numpy and scipy: {exc}", file=sys.stderr)
        return 2
    spec = json.loads(Path(a.cases).read_text())
    xrd = _kernel()
    n_ok = 0
    for case in spec["cases"]:
        ok, info = run_case(xrd, case, spec["libraries"])
        n_ok += ok
        print(f"{'PASS' if ok else 'FAIL'}  {case['id']:38s} {info}")
    print(f"{n_ok}/{len(spec['cases'])} scenarios passed")
    return 0 if spec["cases"] and n_ok == len(spec["cases"]) else 1


if __name__ == "__main__":
    sys.exit(main())
