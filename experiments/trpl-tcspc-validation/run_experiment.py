"""Validate the trpl-decay-analysis Skill on measured TCSPC data.

Stages (results/<stage>.json):
  oxford  15 PicoQuant decays of FAPbI3, SnO2/FAPbI3 and Spiro/FAPbI3 half-stacks (Zenodo 14231027). Pile-up % against
          the authors' per-curve column; t(1/e) by definition (isotonic, raw first crossing) with Poisson-bootstrap
          intervals against the authors' tau_1/e; flags.
  bath    optional: Bath 715 Cs0.1FA0.9PbI3, 7 temperatures, 25 ps bins: flags, t(1/e), tail fit (start 1 ns, 0.1 ns bins).
  rate    global rate-equation assessment on the FAPbI3 set (2 fluences x 2 faces): a known-truth copy of the design
          (trap model at the authors' posterior medians, 10 % noise), and the measured curves with the bulk, transport
          and trap models. Slow: about 1 h on one CPU (trap model on the copy 40 min, on
          the measured curves 15 min).
Each stage refuses to overwrite an existing <out>/<stage>.json; write a fresh run to a new directory with --out and
check it with verify_experiment.py --results DIR. A stage whose input is absent writes nothing, and the verifier then
reports it missing.
Usage: python -P run_experiment.py [--stages oxford,bath,rate] [--out DIR]
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import json
import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
spec = importlib.util.spec_from_file_location(
    "trpl_kernel", REPO / "skills" / "trpl-decay-analysis" / "kernel.py"
)
K = importlib.util.module_from_spec(spec)
sys.modules["trpl_kernel"] = K
spec.loader.exec_module(K)
OX = ROOT / "inputs" / "oxford"
OUT = ROOT / "results"


def authors_values():
    auth = {}
    for f in glob.glob(str(OX / "*_fit-values_ode.txt")):
        L = open(f).read().splitlines()
        hd = [h.strip() for h in L[0].split("\t")]
        it = next(i for i, h in enumerate(hd) if h.startswith("tau-1/e"))
        ip = next(i for i, h in enumerate(hd) if h.startswith("pile-up"))
        for line in L[1:]:
            p = line.split("\t")
            auth[p[0].strip()] = {"t_1e": float(p[it]), "pileup": float(p[ip])}
    return auth


def stage_oxford():
    auth = authors_values()
    rows = []
    files = sorted(glob.glob(str(OX / "Seo_*_[0-9].dat"))) + sorted(
        glob.glob(str(OX / "Seo_*_Perov.dat"))
    )
    if not files:
        print("oxford: input absent, skipped (run fetch_inputs.py)")
        return None
    for f in files:
        d = K.parse_picoquant_dat(open(f, encoding="latin1").read())
        r = K.analyze_decay(d, n_boot=100)
        s = d.meta["sample"].strip()
        a = auth.get(s, {})
        rows.append(
            {
                "sample": s,
                "file": Path(f).name,
                "peak_counts": r["t_1e"]["raw"]["peak_counts"],
                "pileup": r["pileup_percent"],
                "authors_pileup": a.get("pileup"),
                "authors_t_1e": a.get("t_1e"),
                **{f"{m}_t_1e": r["t_1e"][m]["t_1e_ns"] for m in ("raw", "isotonic")},
                **{f"{m}_ci95": r["t_1e"][m]["ci95_ns"] for m in ("raw", "isotonic")},
                "integral_over_peak": r["integral_over_peak_ns"],
                "flags": r["flags"],
            }
        )
        print(
            f"{s:26s} pile-up {rows[-1]['pileup']:.2f}/{a.get('pileup')} t1e iso {rows[-1]['isotonic_t_1e']:.1f} raw "
            f"{rows[-1]['raw_t_1e']:.1f} authors {a.get('t_1e')} {r['flags']}",
            flush=True,
        )
    return rows


def stage_bath():
    p = ROOT / "inputs" / "downloads" / "20181102_TRPL_CsFA19312.dat"
    if not p.exists():
        print("bath: input absent, skipped")
        return None
    temps, b = [290, 275, 200, 150, 120, 100, 50], 0.025
    lines = p.read_text(encoding="latin1").replace("\r", "").split("\n")
    data = np.loadtxt(lines[lines.index("#counts") + 1 :], ndmin=2)[:, : len(temps)]
    rows = []
    for j, T in enumerate(temps):
        y = data[:, j]
        n4 = len(y) // 4 * 4
        a = K.analyze_decay(K.Decay(np.arange(len(y)) * b, y), n_boot=100)
        f = K.fit_tail(
            K.Decay(np.arange(n4 // 4) * b * 4, y[:n4].reshape(-1, 4).sum(1)),
            1.0,
            max_components=4,
            n_boot=20,
        )
        rows.append(
            {
                "T_K": T,
                "t_1e_isotonic": a["t_1e"]["isotonic"]["t_1e_ns"],
                "t_1e_isotonic_ci95": a["t_1e"]["isotonic"]["ci95_ns"],
                "t_1e_raw": a["t_1e"]["raw"]["t_1e_ns"],
                "integral_over_peak": a["integral_over_peak_ns"],
                "n_components": f["n_components"],
                "tau_int": f["tau_int_ns"],
                "tau_amp": f["tau_amp_ns"],
                "flags": a["flags"],
            }
        )
        print(T, "K", rows[-1], flush=True)
    return rows


def oxford_film():
    lines = (OX / "Seo_FAPI_nuts_data_norm.dat").read_text().splitlines()
    head = lines[0].split("\t")
    arr = np.array([[float(x) for x in line.split("\t")] for line in lines[1:]])
    t_ns = arr[:, 1]
    cfg = [
        line.lstrip("﻿").split(",")
        for line in (OX / "Seo_FAPI_nuts.csv").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    d_cm, alpha, tmax = float(cfg[0][1]) * 1e-7, float(cfg[0][3]), float(cfg[0][6])
    curves = []
    for j, (h, c) in enumerate(zip(head[2:], cfg)):
        y = arr[:, 2 + j]
        noise = y[-500:].std()
        edges = np.concatenate(
            [[0.0], np.logspace(np.log10(2.0), np.log10(min(tmax, t_ns[-1])), 120)]
        )
        tb, yb = [], []
        for lo, hi in zip(edges[:-1], edges[1:]):
            m = (t_ns <= tmax) & (t_ns >= lo) & (t_ns < hi) if lo > 0 else (t_ns == 0)
            if not m.any():
                continue
            v = y[m].mean()
            if lo > 0 and v <= 3 * noise:
                break
            tb.append(t_ns[m].mean())
            yb.append(v)
        curves.append(
            K.FilmCurve(
                np.array(tb) * 1e-9,
                np.array(yb),
                float(h.split("[")[0]),
                "a" if int(c[2]) == 1 else "b",
                c[0],
            )
        )
    return curves, d_cm, alpha


def stage_rate():
    if not (OX / "Seo_FAPI_nuts_data_norm.dat").exists():
        print("rate: input absent, skipped (run fetch_inputs.py)")
        return None
    curves, d_cm, alpha = oxford_film()
    out = {}
    true = dict(
        k1=1.62e4, k2=7.45e-11, D=0.0104, S_a=7.22, S_b=3.61, kc=1.30e6, ke=7.47e5
    )  # authors' posterior medians
    rng = np.random.default_rng(7)
    syn = [
        K.FilmCurve(
            c.t_s,
            s * np.exp(0.1 * rng.standard_normal(len(s))),
            c.fluence_cm2,
            c.side,
            c.name,
        )
        for c, s in zip(curves, K.simulate_film(true, curves, "traps", d_cm, alpha))
    ]
    for tag, data, model in (
        ("synthetic_traps", syn, "traps"),
        ("measured_bulk", curves, "bulk"),
        ("measured_transport", curves, "transport"),
        ("measured_traps", curves, "traps"),
    ):
        t0 = time.time()
        r = K.assess_rate_fit(data, model, d_cm, alpha, target="k2", starts=3)
        out[tag] = {
            "verdict": r["verdict"],
            "k2": r["value"],
            "profile_ci95": r["profile_ci95"],
            "rms_log": r["fit"]["rms_log_resid"],
            "noise_log_sigma": r["noise_log_sigma"],
            "residual_over_noise": r["residual_over_noise"],
            "recovery_ratio": r["recovery"]["ratio"],
            "grid": r["grid"],
            "params": r["fit"]["params"],
            "profile": r["profile"],
            "seconds": round(time.time() - t0),
        }
        print(
            tag,
            out[tag]["verdict"],
            f"k2 {r['value']:.3g}",
            out[tag]["profile_ci95"],
            f"{out[tag]['seconds']} s",
            flush=True,
        )
        dump("rate.partial", out)  # rate.json is written when all fits are done
    out["true_synthetic"] = true
    return out


def dump(stage: str, res) -> None:
    (OUT / f"{stage}.json").write_text(json.dumps(res, indent=1, default=float) + "\n")


STAGES = {"oxford": stage_oxford, "bath": stage_bath, "rate": stage_rate}


def main() -> None:
    ap = argparse.ArgumentParser()
    global OUT
    ap.add_argument("--stages", default="oxford,bath,rate")
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    OUT = Path(a.out)
    OUT.mkdir(parents=True, exist_ok=True)
    stages = a.stages.split(",")
    unknown = [st for st in stages if st not in STAGES]
    if unknown:
        raise SystemExit(f"unknown stages {unknown}; choose from {list(STAGES)}")
    clash = [st for st in stages if (OUT / f"{st}.json").exists()]
    if clash:
        raise SystemExit(f"refusing to overwrite {clash} in {OUT}; use --out NEW_DIR")
    for st in stages:
        res = STAGES[st]()
        if res is not None:
            dump(st, res)
            (OUT / f"{st}.partial.json").unlink(missing_ok=True)


if __name__ == "__main__":
    main()
