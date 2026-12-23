"""Coverage of the t(1/e) bootstrap interval against the peak signal, on simulated single-exponential decays.

Design: 200 ns lifetime, 2 ns bins, pulse at 100 ns, 850 bins, background 1 count/bin; 100 Poisson traces per row
(seeds 0-99), 200 bootstrap replicates each (seeds 10000-10099). Prints the mean t(1/e) and how many of the 100
95 % intervals contain 200 ns. Every number comes from the Skill kernel.
Usage: python -P coverage_simulation.py [--heights 150,1000,3000,10000,30000] [--kernel PATH]
"""

from __future__ import annotations

import argparse
import importlib.util
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
DEFAULT_KERNEL = HERE.parents[1] / "skills" / "trpl-decay-analysis" / "kernel.py"
TAU_NS = 200.0


def load_kernel(path: Path):
    spec = importlib.util.spec_from_file_location("trpl_kernel", path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["trpl_kernel"] = mod  # dataclasses need the module registered
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--heights", default="150,1000,3000,10000,30000")
    ap.add_argument("--kernel", type=Path, default=DEFAULT_KERNEL)
    args = ap.parse_args()
    K = load_kernel(args.kernel)
    t = np.arange(850) * 2.0
    for height in (int(h) for h in args.heights.split(",")):
        mu = 1.0 + np.where(t >= 100, height * np.exp(-(t - 100) / TAU_NS), 0.0)
        est, hits = [], 0
        for seed in range(100):
            y = np.random.default_rng(seed).poisson(mu)
            a = K.t_one_over_e(K.Decay(t, y), n_boot=200, seed=10000 + seed)
            est.append(a["t_1e_ns"])
            lo, hi = a["ci95_ns"]
            hits += int(lo <= TAU_NS <= hi)
        print(f"{height}\tmean {np.mean(est):.2f} ns\tcoverage {hits}/100", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
