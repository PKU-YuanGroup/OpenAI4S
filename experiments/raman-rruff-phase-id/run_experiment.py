"""Held-out Raman phase identification on measured RRUFF spectra: raman-phase-identification vs mineral_spectra_analysis.

Inputs (after fetch_inputs.py): inputs/rruff/excellent_unoriented/*.txt, inputs/split_queries.csv (test: 670 RAW
spectra, one per mineral with >= 2 RRUFF specimens) and inputs/split_dev.csv (dev: 248 RAW spectra of *other*
specimens, used only to calibrate the phase-count thresholds).
Library = every Processed spectrum except all files of the split's query specimens (and, for dev, of the test
specimens too), so no query specimen is ever in its library.

Per split:
  single     the RAW query spectra (one phase each)
  mix50/70   100 two-phase mixtures each (intensity ratio 50:50, 70:30) of two queries of different minerals
  mix3       60 three-phase mixtures (40:35:25)
  absent     the single queries again with every specimen of their mineral removed from the library (the phase is
             missing): does the Skill say so (flags unexplained_peaks / low_score) instead of naming a wrong mineral?
  offset5    the single queries with their axis shifted by +5 cm^-1 (an uncalibrated instrument): is axis_offset raised?
Mixtures are sums of baseline-corrected, unit-area measured spectra (numpy default_rng(seed)).
Both Skills see the same spectra. mineral_spectra_analysis runs unmodified with default_config and its own
one-spectrum-per-mineral library rule applied to the same files.

Usage: python -P run_experiment.py --split test|dev [--inputs DIR] [--out DIR] [--seed 1] [--no-baseline-skill]
"""

from __future__ import annotations

import argparse
import contextlib
import csv
import hashlib
import io
import json
import platform
import sys
import time
from importlib import util
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SKILLS = ROOT.parents[1] / "skills"
NEW = SKILLS / "raman-phase-identification" / "kernel.py"
OLD = SKILLS / "mineral_spectra_analysis" / "kernel.py"
MIXES = (
    ("mix50", (0.5, 0.5), 100),
    ("mix70", (0.7, 0.3), 100),
    ("mix3", (0.4, 0.35, 0.25), 60),
)


def load(path, name):
    spec = util.spec_from_file_location(name, path)
    mod = util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def dump(obj, path, **kw):
    Path(path).write_text(json.dumps(obj, **kw) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=["test", "dev"], required=True)
    ap.add_argument("--inputs", default=str(ROOT / "inputs"))
    ap.add_argument("--out", default=None)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--no-baseline-skill", action="store_true")
    ap.add_argument(
        "--config",
        default="",
        help="JSON overrides of the kernel config (development only)",
    )
    a = ap.parse_args()
    import numpy as np

    K = load(NEW, "raman_phase_identification_kernel")
    out = Path(a.out or ROOT / "results" / a.split)
    if out.exists() and any(p.suffix in (".json", ".csv") for p in out.iterdir()):
        raise SystemExit(f"refusing to overwrite existing results in {out}")
    out.mkdir(parents=True, exist_ok=True)
    src = Path(a.inputs) / "rruff" / "excellent_unoriented"
    queries = list(
        csv.DictReader(
            open(
                Path(a.inputs)
                / f"split_{'queries' if a.split == 'test' else 'dev'}.csv"
            )
        )
    )
    excluded = {q["rruffid"] for q in queries}
    if a.split == "dev":
        excluded |= {
            q["rruffid"]
            for q in csv.DictReader(open(Path(a.inputs) / "split_queries.csv"))
        }
    t0 = time.time()
    texts = []
    for p in sorted(src.glob("*.txt")):
        if "Processed" not in p.name:
            continue
        t = p.read_text(encoding="utf-8", errors="ignore")
        _, _, meta = K.read_spectrum(t)
        if (meta.get("RRUFFID") or K.specimen_from_filename(p.name)) not in excluded:
            texts.append((p.name, t))
    lib = K.build_library(texts, json.loads(a.config) if a.config else None)
    norm = K.normalize_name
    print(
        f"library {len(lib)} spectra, {lib.n_minerals()} minerals, {time.time() - t0:.0f}s",
        flush=True,
    )

    O = None
    if not a.no_baseline_skill:
        O = load(OLD, "mineral_spectra_analysis_kernel")
        ogrid = O.common_grid()
        per = {}
        for name, text in texts:
            _, ax, iv = O.parse_rruff_text(text)
            if ax.size >= 100:
                per.setdefault(O.mineral_from_filename(name), []).append((name, ax, iv))
        names, cols = [], []
        for m in sorted(per):
            _, ax, iv = max(
                per[m],
                key=lambda it: (
                    1 if "Processed" in it[0] else 0,
                    O._grid_coverage(it[1], ogrid),
                ),
            )
            c = np.clip(O.resample(ax, iv, ogrid), 0, None)
            if c.max() > 0:
                names.append(m)
                cols.append(O.normalise(c, "area"))
        olib = O.Library(grid=ogrid, names=names, A=np.array(cols).T)
        ocfg = O.default_config()

    def baseline_skill(ax, iv):
        clean = O.preprocess(O.resample(ax, iv, ogrid), ocfg)
        with contextlib.redirect_stdout(io.StringIO()):
            o = O.run_blind_loop(clean, olib, ocfg, verbose=False)
        comps = {norm(n): float(f) for n, f in o.best_result.fractions.items()}
        sc = O.rank_library(clean, olib, ocfg["match_metric"])
        ranked = [norm(olib.names[j]) for j in np.argsort(-sc)[:3]]
        return comps, ranked

    rows = []

    by_mineral = {}
    for j in range(len(lib)):
        by_mineral.setdefault(norm(lib.minerals[j]), set()).add(lib.specimens[j])

    def run(kind, ax, iv, truth, weights, extra, exclude=(), baseline=True):
        r = dict(
            kind=kind,
            truth=";".join(truth),
            weights=";".join(f"{w:g}" for w in weights),
            **extra,
        )
        try:
            res = K.identify(
                ax, iv, lib, mode="auto", top_k=5, exclude_specimens=exclude
            )
        except ValueError as e:
            r["error"] = str(e)
            rows.append(r)
            return
        ranked = [norm(c["mineral"]) for c in res["candidates"]]
        fits = {f["n_phases"]: f for f in res["fits"]}
        known = fits.get(len(truth), fits[max(fits)])
        r.update(
            rank=";".join(ranked),
            score1=res["candidates"][0]["score"],
            margin=res["margin"],
            confidence=res["confidence"],
            flags=";".join(res["flags"]),
            auto_phases=";".join(norm(p["mineral"]) for p in res["phases"]),
            auto_fractions=";".join(f"{p['fraction']:.3f}" for p in res["phases"]),
            known_k_phases=";".join(norm(p["mineral"]) for p in known["phases"]),
            known_k_fractions=";".join(f"{p['fraction']:.3f}" for p in known["phases"]),
            explained=";".join(f"{fits[k]['explained']:.4f}" for k in sorted(fits)),
            gains=";".join(f"{fits[k]['gain']:.4f}" for k in sorted(fits) if k > 1),
            min_unique_peaks=";".join(
                str(fits[k]["min_unique_peaks"]) for k in sorted(fits)
            ),
            axis_offset_cm=res["axis_offset_cm"],
            unexplained_strong_peaks=";".join(
                f"{x:g}" for x in res["unexplained_strong_peaks"]
            ),
        )
        if O is not None and baseline:
            comps, oranked = baseline_skill(ax, iv)
            top = sorted(comps, key=comps.get, reverse=True)
            r.update(
                baseline_rank=";".join(oranked),
                baseline_components=";".join(top),
                baseline_fractions=";".join(f"{comps[c]:.3f}" for c in top),
            )
        rows.append(r)

    feats = []
    for i, q in enumerate(queries):
        ax, iv, _ = K.read_spectrum((src / q["member"]).read_text(encoding="latin1"))
        feats.append(K.preprocess(ax, iv, lib.config))
        run(
            "single",
            ax,
            iv,
            [norm(q["name"])],
            [1.0],
            dict(rruffid=q["rruffid"], laser_nm=q["laser_nm"]),
        )
        run(
            "offset5",
            ax + 5.0,
            iv,
            [norm(q["name"])],
            [1.0],
            dict(rruffid=q["rruffid"], laser_nm=q["laser_nm"]),
            baseline=False,
        )
        run(
            "absent",
            ax,
            iv,
            [norm(q["name"])],
            [1.0],
            dict(rruffid=q["rruffid"], laser_nm=q["laser_nm"]),
            exclude=by_mineral.get(norm(q["name"]), ()),
            baseline=False,
        )
        if i % 100 == 0:
            print(f"single {i} {time.time() - t0:.0f}s", flush=True)
    rng = np.random.default_rng(a.seed)
    grid = K.make_grid(lib.config)
    ok = [i for i, f in enumerate(feats) if f is not None]
    for kind, w, n in MIXES:
        made = 0
        while made < n:
            idx = [int(x) for x in rng.choice(ok, len(w), replace=False)]
            ms = [norm(queries[i]["name"]) for i in idx]
            if len(set(ms)) < len(ms):
                continue
            cov = np.logical_and.reduce([feats[i].covered for i in idx])
            if cov.mean() < lib.config["min_coverage"]:
                continue
            lin = sum(wi * feats[i].linear for wi, i in zip(w, idx))
            run(
                kind,
                grid[cov],
                lin[cov],
                ms,
                w,
                dict(rruffid=";".join(queries[i]["rruffid"] for i in idx)),
            )
            made += 1
        print(f"{kind} done {time.time() - t0:.0f}s", flush=True)
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(out / "records.csv", "w", newline="") as fh:
        wr = csv.DictWriter(fh, keys)
        wr.writeheader()
        wr.writerows(rows)
    dump(lib.skipped, out / "library_skipped.json", indent=1)
    env = dict(
        python=platform.python_version(),
        numpy=np.__version__,
        scipy=__import__("scipy").__version__,
        platform=platform.platform(),
        network_during_analysis=False,
        randomness=f"mixture draw, numpy default_rng({a.seed})",
        library_spectra=len(lib),
        library_minerals=lib.n_minerals(),
        kernel_sha256=sha(NEW),
        baseline_kernel_sha256=sha(OLD),
        runner_sha256=sha(__file__),
        split_sha256=sha(
            Path(a.inputs) / f"split_{'queries' if a.split == 'test' else 'dev'}.csv"
        ),
        config=lib.config,
    )
    dump(env, out / "environment.json", indent=1, sort_keys=True)
    dump(dict(seconds=round(time.time() - t0)), out / "run_log.json")
    print(f"done {time.time() - t0:.0f}s", flush=True)


if __name__ == "__main__":
    main()
