"""Raman phase identification against a multi-specimen reference library.

Sidecar for the ``raman-phase-identification`` Skill. Pure numpy/scipy, imported lazily so the
OpenAI4S core stays stdlib-only.

Two representations of every spectrum share one grid (default 150-1200 cm^-1, 1 cm^-1):

* ``match``: asymmetric-least-squares baseline removed, clipped, square-root compressed, high-pass
  filtered (Gaussian, ``highpass_sigma``) and L2-normalised. Ranking uses its cosine against every
  reference *spectrum*; a mineral scores its best specimen. The high-pass step removes broad residual
  background that the ALS baseline leaves on RAW (fluorescent) spectra.
* ``linear``: baseline removed, clipped and normalised to unit area. Mixture fits use it, because
  Raman intensities of phases add linearly; fractions are fractions of Raman intensity, not of mass.

``identify`` ranks minerals as for a single phase, then fits one, two and three phases with
non-negative least squares (NNLS) on the linear spectra. A phase is only added when the explained
intensity rises by more than a threshold calibrated on single-phase spectra (see SKILL.md), so a
pure sample is reported as one phase unless the data demand more.
"""

from __future__ import annotations

import copy
import io
import os
import re
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

CONFIG: dict[str, Any] = {
    "grid_min": 150.0,
    "grid_max": 1200.0,
    "grid_step": 1.0,
    "min_coverage": 0.6,  # fraction of the grid the spectrum must cover
    "baseline_lam": 1e5,  # ALS smoothness
    "baseline_p": 0.01,  # ALS asymmetry
    "baseline_niter": 10,
    "intensity_power": 0.5,  # match features: sqrt compresses dominant peaks
    "highpass_sigma": 20.0,  # cm^-1; 0 disables the high-pass step
    "overlap_normalise": True,  # renormalise references within the query's covered range
    "max_shift_cm": 0,  # global wavenumber offset searched when scoring (integer grid steps, +-), best cosine kept
    # axis check: best global shift of the query against the rank-1 reference within +-offset_search_cm; flag
    # "axis_offset" when |shift| >= offset_flag_cm (calibrate the axis, or set max_shift_cm)
    "offset_search_cm": 10,
    "offset_flag_cm": 3,
    # single-phase confidence from the rank-1 minus rank-2 mineral score
    "margin_high": 0.05,
    "margin_moderate": 0.02,
    "low_score": 0.6,
    # phase-count decision (explained-intensity gains on linear spectra)
    "max_phases": 3,
    "pool": 30,  # best-matching spectra considered for each phase
    "specimens_per_phase": 2,  # a phase may use up to this many specimens of one mineral
    # A phase is added when gain + peak_weight * min(unique peaks, peak_cap) exceeds the threshold:
    # gain = rise in explained intensity; unique peaks = the fewest query peaks that any phase of the fit
    # explains alone (the peak evidence of mineral_spectra_analysis). Calibrated on the development
    # split (SKILL.md): score_two = 95th percentile on single-phase spectra, score_three = 95th
    # percentile on two-phase mixtures; peak_weight chosen there from 0.02-0.07.
    "score_two": 0.26,
    "score_three": 0.12,
    "peak_weight": 0.05,
    "peak_cap": 5,
    "min_fraction": 0.08,  # an added phase below this intensity fraction is not reported
    # Peak evidence (the peak-driven idea of mineral_spectra_analysis): peaks are local maxima of the
    # linear spectrum with prominence > peak_sigma x noise and > peak_rel_height x the maximum.
    "peak_sigma": 4.0,
    "peak_rel_height": 0.02,
    "peak_tol_cm": 8.0,  # a query peak is supported by a reference peak within this distance
    "peak_partners": True,  # also propose partners whose peaks sit on the residual's peaks
    # unknown-phase screen: query peaks above unexplained_rel_height x the strongest peak that no reported phase
    # explains (no reference peak within peak_tol_cm); flag "unexplained_peaks" at >= unexplained_min of them
    "unexplained_rel_height": 0.1,
    "unexplained_min": 3,
}

# These settings shape the stored library features, so a query cannot use other values than its library.
_FEATURE_KEYS = (
    "grid_min",
    "grid_max",
    "grid_step",
    "baseline_lam",
    "baseline_p",
    "baseline_niter",
    "intensity_power",
    "highpass_sigma",
)


_DECIMAL_COMMA = re.compile(r"[+-]?\d+,\d+(?:[eE][+-]?\d+)?")
_NUMBER_LIKE = re.compile(r"[+-]?[\d.,]*\d(?:[eE][+-]?\d+)?")


def default_config() -> dict[str, Any]:
    """Return a fresh copy of the configuration."""
    return copy.deepcopy(CONFIG)


def _cfg(config: dict[str, Any] | None) -> dict[str, Any]:
    cfg = default_config()
    if config:
        unknown = set(config) - set(cfg)
        if unknown:
            raise KeyError(f"unknown config keys: {sorted(unknown)}")
        cfg.update(config)
    return cfg


def _np():
    try:
        import numpy

        return numpy
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "raman-phase-identification needs numpy: pip install numpy scipy"
        ) from exc


def normalize_name(name: str) -> str:
    """Case- and punctuation-insensitive mineral name ('Bastnasite-(Ce)' == 'bastnasite-Ce').

    Accents are ignored; letters of other scripts are kept, so two Chinese names, or 'α-quartz' and 'β-quartz', stay
    two minerals."""
    text = unicodedata.normalize("NFKD", str(name)).casefold()
    return "".join(c for c in text if c.isalnum())


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def _decimal_comma(lines) -> bool:
    """True when "100,5<tab>12" means 100.5 and 12: decided once per file, from the first column. Raises when
    the numbers mix decimal commas and points."""
    cells = [re.split(r"[;\s]+", s)[:2] for s in lines]
    cells = [c for c in cells if len(c) == 2 and all(map(_NUMBER_LIKE.fullmatch, c))]
    if not any(_DECIMAL_COMMA.fullmatch(v) for c in cells for v in c):
        return False
    if not any(_DECIMAL_COMMA.fullmatch(c[0]) for c in cells) or any(
        "." in v or v.count(",") > 1 for c in cells for v in c
    ):
        raise ValueError(
            "numbers mix ',' and '.': convert the file to plain decimal points first"
        )
    return True


def read_spectrum(text: str):
    """Parse a two-column spectrum (comma, semicolon, tab or space separated; decimal commas are recognised).

    Lines starting with ``##KEY=value`` (RRUFF headers) are returned as metadata; other non-numeric
    lines are skipped. Returns ``(axis, intensity, meta)`` sorted by axis.
    """
    np = _np()
    meta: dict[str, str] = {}
    xs: list[float] = []
    ys: list[float] = []
    lines = [line.strip() for line in text.lstrip("\ufeff").splitlines()]
    comma = _decimal_comma(s for s in lines if s and not s.startswith("##"))
    for s in lines:
        if not s:
            continue
        if s.startswith("##"):
            if "=" in s:
                k, v = s[2:].split("=", 1)
                meta[k.strip()] = v.strip()
            continue
        parts = s.replace(",", "." if comma else " ").replace(";", " ").split()
        try:
            a, b = float(parts[0]), float(parts[1])
        except (ValueError, IndexError):
            continue
        xs.append(a)
        ys.append(b)
    x, y = np.asarray(xs, float), np.asarray(ys, float)
    o = np.argsort(x, kind="stable")
    return x[o], y[o], meta


def mineral_from_filename(fname: str) -> str:
    """Mineral token before the first ``__`` of a RRUFF file name (without ``.txt`` when there is no ``__``)."""
    token = os.path.basename(fname).split("__", 1)[0]
    return re.sub(r"\.txt$", "", token, flags=re.I)


def specimen_from_filename(fname: str) -> str:
    """RRUFF specimen id from a file name (``R050001`` from ``Name__R050001-2__...``).

    Prefer the ``##RRUFFID`` header: some file names carry another id.
    """
    parts = re.sub(r"\.txt$", "", os.path.basename(fname), flags=re.I).split("__")
    if len(parts) < 2:
        return parts[0]
    return parts[1].split("-", 1)[0].split("_", 1)[0]


# ---------------------------------------------------------------------------
# Preprocessing
# ---------------------------------------------------------------------------


def make_grid(config: dict[str, Any] | None = None):
    cfg = _cfg(config)
    np = _np()
    return np.arange(
        cfg["grid_min"], cfg["grid_max"] + cfg["grid_step"] / 2, cfg["grid_step"]
    )


_PENALTY: dict[tuple[int, float], Any] = {}


def als_baseline(y, lam: float = 1e5, p: float = 0.01, niter: int = 10):
    """Asymmetric least-squares baseline (Eilers & Boelens 2005)."""
    np = _np()
    from scipy import sparse
    from scipy.sparse.linalg import spsolve

    y = np.asarray(y, float)
    n = len(y)
    key = (n, float(lam))
    if key not in _PENALTY:
        d = sparse.diags([1.0, -2.0, 1.0], [0, -1, -2], shape=(n, n - 2))
        _PENALTY[key] = lam * d.dot(d.T)
    w = np.ones(n)
    z = y
    for _ in range(niter):
        z = spsolve((sparse.spdiags(w, 0, n, n) + _PENALTY[key]).tocsc(), w * y)
        w = p * (y > z) + (1 - p) * (y < z)
    return z


@dataclass
class Features:
    """Both representations of one spectrum on the common grid."""

    match: Any  # L2-normalised match features
    linear: Any  # unit-area baseline-corrected intensity
    covered: Any  # bool mask of grid points inside the measured range
    coverage: float
    native_step: float = 0.0  # median spacing of the measured axis (cm^-1)


def preprocess(
    axis, intensity, config: dict[str, Any] | None = None
) -> Features | None:
    """Return :class:`Features`, or ``None`` when coverage or signal is insufficient."""
    np = _np()
    from scipy.ndimage import gaussian_filter1d

    cfg = _cfg(config)
    axis = np.asarray(axis, float)
    intensity = np.asarray(intensity, float)
    ok = np.isfinite(axis) & np.isfinite(intensity)
    axis, intensity = axis[ok], intensity[ok]
    if axis.size < 10:
        return None
    o = np.argsort(axis, kind="stable")
    axis, intensity = axis[o], intensity[o]
    grid = make_grid(cfg)
    covered = (grid >= axis.min()) & (grid <= axis.max())
    step = float(np.median(np.diff(axis)))
    # a grid point inside a hole of the measured axis is not covered
    hi = np.clip(np.searchsorted(axis, grid), 1, axis.size - 1)
    covered &= axis[hi] - axis[hi - 1] <= max(10.0, 5 * step)
    coverage = float(covered.mean())
    if coverage < cfg["min_coverage"]:
        return None
    # the baseline runs over the whole range: joining the two sides of a hole would put a step into it
    hull = (grid >= axis.min()) & (grid <= axis.max())
    seg = np.interp(grid[hull], axis, intensity)
    seg = np.clip(
        seg
        - als_baseline(
            seg, cfg["baseline_lam"], cfg["baseline_p"], cfg["baseline_niter"]
        ),
        0,
        None,
    )[covered[hull]]
    area = float(seg.sum())
    if not area > 0:
        return None
    lin = np.zeros(grid.size)
    lin[covered] = seg / area
    m = seg ** cfg["intensity_power"]
    if cfg["highpass_sigma"] > 0:
        m = m - gaussian_filter1d(
            m, cfg["highpass_sigma"] / cfg["grid_step"], mode="nearest"
        )
    match = np.zeros(grid.size)
    match[covered] = m
    n = float(np.linalg.norm(match))
    if n <= 0:
        return None
    return Features(
        match=match / n,
        linear=lin,
        covered=covered,
        coverage=coverage,
        native_step=step,
    )


# ---------------------------------------------------------------------------
# Library
# ---------------------------------------------------------------------------


@dataclass
class Library:
    """Every reference spectrum kept: one row per spectrum, several per mineral."""

    grid: Any
    minerals: list[str]
    specimens: list[str]
    sources: list[str]
    lasers: list[str]
    M: Any  # (n, grid) match features, float32
    L: Any  # (n, grid) linear spectra, float32
    C: Any  # (n, grid) coverage masks, bool
    config: dict[str, Any]
    skipped: list[str] = field(default_factory=list)
    steps: list[float] = field(default_factory=list)  # native axis step per row

    def __len__(self) -> int:
        return len(self.minerals)

    def n_minerals(self) -> int:
        return len({normalize_name(m) for m in self.minerals})


def build_library(
    items: Iterable[Any], config: dict[str, Any] | None = None
) -> Library:
    """Build a :class:`Library`.

    ``items`` yields either ``(source, text)`` pairs of RRUFF-format files (mineral from ``##NAMES`` or
    the file name, specimen from ``##RRUFFID`` or the file name) or dicts with keys ``axis``,
    ``intensity``, ``mineral`` and optional ``specimen``, ``source``, ``laser``.
    """
    np = _np()
    cfg = _cfg(config)
    rows: list[tuple[str, str, str, str, Features]] = []
    skipped: list[str] = []
    for it in items:
        if isinstance(it, dict):
            ax, iv = it["axis"], it["intensity"]
            mineral, source = it["mineral"], it.get("source", it["mineral"])
            specimen, laser = it.get("specimen", source), str(it.get("laser", ""))
        else:
            source, text = it
            try:
                ax, iv, meta = read_spectrum(text)
            except ValueError:  # one unreadable file must not stop the library
                skipped.append(os.path.basename(str(source)))
                continue
            mineral = meta.get("NAMES") or mineral_from_filename(source)
            specimen = meta.get("RRUFFID") or specimen_from_filename(source)
            laser = meta.get("RAMAN WAVELENGTH", "")
        f = preprocess(ax, iv, cfg)
        if f is None:
            skipped.append(os.path.basename(str(source)))
            continue
        rows.append((mineral, specimen, os.path.basename(str(source)), laser, f))
    if not rows:
        raise ValueError("library is empty after preprocessing")
    return Library(
        grid=make_grid(cfg),
        minerals=[r[0] for r in rows],
        specimens=[r[1] for r in rows],
        sources=[r[2] for r in rows],
        lasers=[r[3] for r in rows],
        M=np.array([r[4].match for r in rows], dtype=np.float32),
        L=np.array([r[4].linear for r in rows], dtype=np.float32),
        C=np.array([r[4].covered for r in rows], dtype=bool),
        config=cfg,
        skipped=skipped,
        steps=[r[4].native_step for r in rows],
    )


def build_library_from_dir(
    directory, pattern: str = "*.txt", config: dict[str, Any] | None = None
) -> Library:
    """Library from a folder of RRUFF-format text files."""
    paths = sorted(Path(directory).glob(pattern))
    return build_library(
        ((str(p), p.read_text(encoding="utf-8", errors="ignore")) for p in paths),
        config,
    )


def build_library_from_zip(
    zip_path, processed_only: bool = True, config: dict[str, Any] | None = None
) -> Library:
    """Library from a RRUFF Raman ZIP (for example ``excellent_unoriented.zip``) already on disk.

    ``processed_only`` keeps the RRUFF ``Processed`` files; RAW files of the same specimens would
    duplicate them.
    """

    def items():
        with zipfile.ZipFile(zip_path) as z:
            for name in sorted(z.namelist()):
                if name.endswith(".txt") and (
                    not processed_only or "Processed" in name
                ):
                    yield name, io.TextIOWrapper(
                        z.open(name), encoding="utf-8", errors="ignore"
                    ).read()

    return build_library(items(), config)


# ---------------------------------------------------------------------------
# Identification
# ---------------------------------------------------------------------------


def _specimen_key(value) -> str:
    """'r040031-1' and 'R040031' are the same RRUFF specimen; other ids are only stripped and case-folded."""
    text = str(value).strip()
    m = re.match(r"R\d{6}(?!\d)", text, re.I)
    return (m.group(0) if m else text).upper()


def score_spectra(
    feat: Features,
    library: Library,
    exclude_specimens: Iterable[str] = (),
    config: dict[str, Any] | None = None,
):
    """Cosine of the query's match features against every library spectrum (-inf if excluded).

    With ``max_shift_cm`` > 0 the query is also shifted by whole grid steps up to that offset and the best cosine
    per reference spectrum is kept (a global wavenumber calibration offset)."""
    np = _np()
    cfg = library.config if config is None else {**library.config, **config}
    steps = int(round(cfg.get("max_shift_cm", 0) / cfg["grid_step"]))
    renorm = cfg["overlap_normalise"] and feat.coverage < 0.999
    M2 = (library.M.astype(np.float64) ** 2) if renorm else None
    s = None
    for k in range(-steps, steps + 1):
        q = np.roll(feat.match, k)
        cov = np.roll(feat.covered, k)
        if k > 0:
            q[:k], cov[:k] = 0, False
        elif k < 0:
            q[k:], cov[k:] = 0, False
        sk = (library.M @ q.astype(np.float32)).astype(float)
        if renorm:
            sk = sk / np.sqrt(np.maximum(M2 @ cov.astype(float), 1e-12))
        s = sk if s is None else np.maximum(s, sk)
    s = np.asarray(s, float)
    if isinstance(exclude_specimens, str):
        exclude_specimens = (exclude_specimens,)
    ex = {_specimen_key(sp) for sp in exclude_specimens} - {""}
    if ex:
        s[[k for k, sp in enumerate(library.specimens) if _specimen_key(sp) in ex]] = (
            -np.inf
        )
    return s


def rank_minerals(scores, library: Library, top_k: int = 10) -> list[dict[str, Any]]:
    """Minerals ranked by their best-scoring spectrum."""
    np = _np()
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for j in np.argsort(-scores, kind="stable"):
        if not np.isfinite(scores[j]):
            break
        key = normalize_name(library.minerals[j])
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "mineral": library.minerals[j],
                "score": round(float(scores[j]), 4),
                "specimen": library.specimens[j],
                "source": library.sources[j],
            }
        )
        if len(out) == top_k:
            break
    return out


def _explained(q, cols):
    """NNLS of q on the given columns: (explained fraction of ||q||^2, coefficients)."""
    np = _np()
    from scipy.optimize import nnls

    A = np.asarray(cols, float).T
    coef, res = nnls(A, q)
    return 1.0 - (res**2) / float(q @ q), coef


def _cols(library: Library, idx, covered):
    """Reference linear spectra restricted to the query's measured bins and renormalised to unit area there, so
    bands outside the measured range neither count as unexplained nor pull the fit."""
    np = _np()
    out = []
    for j in idx:
        c = np.asarray(library.L[j], float)[covered]
        a = float(c.sum())
        out.append(c / a if a > 0 else c)
    return out


def _best_specimens(library, scores, mineral, cfg) -> list[int]:
    np = _np()
    key = normalize_name(mineral)
    return [
        int(j)
        for j in np.argsort(
            -np.where(np.isfinite(scores), scores, -np.inf), kind="stable"
        )
        if np.isfinite(scores[j]) and normalize_name(library.minerals[j]) == key
    ][: cfg["specimens_per_phase"]]


def unexplained_strong_peaks(feat, library, scores, minerals, cfg) -> list[float]:
    """Strong query peaks (>= unexplained_rel_height x the strongest) with no reference peak of any of ``minerals``
    within peak_tol_cm. Several of them suggest a phase missing from the library (or not reported).
    """
    np = _np()
    qpk = find_peaks_cm(feat.linear, library.grid, feat.covered, cfg, feat.native_step)
    if len(qpk) == 0:
        return []
    grid = np.asarray(library.grid, float)
    h = np.asarray(feat.linear, float)[np.searchsorted(grid, qpk)]
    strong = h >= cfg["unexplained_rel_height"] * h.max()
    refs = [
        _ref_peaks(library, j)
        for m in minerals
        for j in _best_specimens(library, scores, m, cfg)
    ]
    ref = np.concatenate(refs) if refs else np.zeros(0)
    sup = _near(qpk, ref, cfg["peak_tol_cm"])
    return [round(float(x), 1) for x in qpk[strong & ~sup]]


def _mineral_explained(feat, library, scores, mineral, cfg) -> float:
    """Explained fraction of the linear spectrum by one mineral (its best-scoring specimens, NNLS)."""
    js = _best_specimens(library, scores, mineral, cfg)
    q = feat.linear.astype(float)[feat.covered]
    return round(float(_explained(q, _cols(library, js, feat.covered))[0]), 4)


def find_peaks_cm(
    lin,
    grid,
    covered,
    config: dict[str, Any] | None = None,
    native_step: float = 0.0,
):
    """Peak positions (cm^-1) of a linear spectrum inside the covered range.

    ``native_step`` is the spacing of the measured axis. Neighbouring grid points of a coarser axis lie on one
    interpolated line, so their difference says nothing about the noise; a longer lag is used then.
    """
    np = _np()
    from scipy.signal import find_peaks

    cfg = _cfg(config) if config is None or "peak_sigma" not in config else config
    y = np.asarray(lin, float)[covered]
    if y.size < 5 or y.max() <= 0:
        return np.zeros(0)
    ratio = native_step / cfg["grid_step"]
    lag = min(1 if ratio <= 1.001 else int(np.ceil(ratio)) + 1, y.size - 1)
    noise = 1.4826 * float(np.median(np.abs(y[lag:] - y[:-lag]))) or 1e-12
    prom = max(cfg["peak_sigma"] * noise, cfg["peak_rel_height"] * float(y.max()))
    idx, _ = find_peaks(y, prominence=prom)
    return np.asarray(grid, float)[covered][idx]


def _ref_peaks(library: Library, j: int):
    cache = library.__dict__.setdefault("_peak_cache", {})
    if j not in cache:
        cache[j] = find_peaks_cm(
            library.L[j],
            library.grid,
            library.C[j],
            library.config,
            library.steps[j] if library.steps else 0.0,
        )
    return cache[j]


def _near(a, b, tol):
    np = _np()
    if len(a) == 0 or len(b) == 0:
        return np.zeros(len(a), bool)
    return (
        np.min(np.abs(np.asarray(a)[:, None] - np.asarray(b)[None, :]), axis=1) <= tol
    )


def fit_phases(
    feat: Features, library: Library, scores, config: dict[str, Any] | None = None
) -> list[dict[str, Any]]:
    """Best one-, two- and three-phase NNLS explanations of the linear spectrum.

    A phase is one mineral represented by up to ``specimens_per_phase`` of its best-matching spectra.
    Two-phase candidates: pairs of minerals among the ``pool`` best spectra, plus the best single
    phase anchored with partners ranked against its residual (finds a minor phase under a dominant
    one). Three phases extend the best pair the same way. Returns one entry per phase count with
    ``explained``, ``phases`` (mineral, intensity fraction, specimens) and the gain over the previous.
    """
    np = _np()
    cfg = dict(library.config)
    if config:
        cfg.update(config)
    cov = feat.covered
    q = feat.linear.astype(float)[cov]  # NNLS only on measured bins
    finite = np.isfinite(scores)
    order = [
        int(j)
        for j in np.argsort(-np.where(finite, scores, -np.inf), kind="stable")
        if finite[j]
    ]
    by_mineral: dict[str, list[int]] = {}
    for j in order:
        lst = by_mineral.setdefault(normalize_name(library.minerals[j]), [])
        if len(lst) < cfg["specimens_per_phase"]:
            lst.append(j)
    pool_minerals: list[str] = []
    for j in order[: cfg["pool"]]:
        k = normalize_name(library.minerals[j])
        if k not in pool_minerals:
            pool_minerals.append(k)
    col_cache: dict[int, Any] = {}

    def Lf(j):
        if j not in col_cache:
            col_cache[j] = _cols(library, [j], cov)[0]
        return col_cache[j]

    def fit(minerals: tuple[str, ...]):
        idx = [j for m in minerals for j in by_mineral[m]]
        e, c = _explained(q, [Lf(j) for j in idx])
        frac: dict[str, float] = {}
        spec: dict[str, list[str]] = {}
        for j, cj in zip(idx, c):
            m = normalize_name(library.minerals[j])
            frac[m] = frac.get(m, 0.0) + float(cj)
            if cj > 0:
                spec.setdefault(m, []).append(library.specimens[j])
        tot = sum(frac.values()) or 1.0
        return e, {m: v / tot for m, v in frac.items()}, spec

    def partners(base: tuple[str, ...], frac: dict[str, float]) -> list[str]:
        idx = [j for m in base for j in by_mineral[m]]
        _, c = _explained(q, [Lf(j) for j in idx])
        resid = np.zeros(feat.linear.size)
        resid[cov] = np.clip(q - np.asarray([Lf(j) for j in idx], float).T @ c, 0, None)
        if resid.sum() <= 0:
            return []
        rf = Features(
            match=_match_from_linear(resid, feat.covered, cfg),
            linear=resid,
            covered=feat.covered,
            coverage=feat.coverage,
        )
        rs = score_spectra(rf, library, config=cfg)
        rs[~finite] = -np.inf
        out: list[str] = []
        for j in np.argsort(-rs, kind="stable")[: cfg["pool"] + 10]:
            k = normalize_name(library.minerals[int(j)])
            if k not in base and k not in out and k in by_mineral:
                out.append(k)
        if cfg["peak_partners"]:
            rp = find_peaks_cm(resid, library.grid, feat.covered, cfg, feat.native_step)
            if len(rp):
                hits = []
                for m, js in by_mineral.items():
                    if m in base:
                        continue
                    n = max(
                        int(_near(rp, _ref_peaks(library, j), cfg["peak_tol_cm"]).sum())
                        for j in js
                    )
                    if n:
                        hits.append((n, float(max(scores[j] for j in js)), m))
                for _, _, m in sorted(hits, reverse=True)[: cfg["pool"]]:
                    if m not in out:
                        out.append(m)
        return out

    results: list[dict[str, Any]] = []
    best1 = max(((fit((m,)), (m,)) for m in pool_minerals[:10]), key=lambda t: t[0][0])
    results.append(_pack(best1, library, None))
    if cfg["max_phases"] >= 2 and len(pool_minerals) >= 1:
        cands = set()
        half = pool_minerals[: max(2, len(pool_minerals) // 2)]
        for a, m1 in enumerate(half):
            for m2 in pool_minerals[a + 1 :]:
                cands.add(tuple(sorted((m1, m2))))
        for m2 in partners(best1[1], best1[0][1]):
            cands.add(tuple(sorted((best1[1][0], m2))))
        if cands:
            best2 = max(((fit(c), c) for c in sorted(cands)), key=lambda t: t[0][0])
            results.append(_pack(best2, library, results[-1]))
            if cfg["max_phases"] >= 3:
                c3 = {
                    tuple(sorted(best2[1] + (m3,)))
                    for m3 in partners(best2[1], best2[0][1])
                }
                c3 |= {
                    tuple(sorted(best2[1] + (m3,)))
                    for m3 in pool_minerals[:15]
                    if m3 not in best2[1]
                }
                if c3:
                    best3 = max(
                        ((fit(c), c) for c in sorted(c3)), key=lambda t: t[0][0]
                    )
                    results.append(_pack(best3, library, results[-1]))
    qpk = find_peaks_cm(feat.linear, library.grid, feat.covered, cfg, feat.native_step)
    for r in results:
        refs = {
            normalize_name(p["mineral"]): np.concatenate(
                [
                    _ref_peaks(library, j)
                    for j in by_mineral[normalize_name(p["mineral"])]
                ]
            )
            for p in r["phases"]
        }
        sup = {m: _near(qpk, pk, cfg["peak_tol_cm"]) for m, pk in refs.items()}
        for p in r["phases"]:
            m = normalize_name(p["mineral"])
            others = np.zeros(len(qpk), bool)
            for m2, v in sup.items():
                if m2 != m:
                    others |= v
            p["supporting_peaks"] = [round(float(x), 1) for x in qpk[sup[m]]]
            p["unique_peaks"] = int((sup[m] & ~others).sum())
        explained = np.zeros(len(qpk), bool)
        for v in sup.values():
            explained |= v
        r["unexplained_peaks"] = [round(float(x), 1) for x in qpk[~explained]]
        r["min_unique_peaks"] = min(p["unique_peaks"] for p in r["phases"])
    return results


def _match_from_linear(lin, covered, cfg):
    np = _np()
    from scipy.ndimage import gaussian_filter1d

    m = np.clip(lin[covered], 0, None) ** cfg["intensity_power"]
    if cfg["highpass_sigma"] > 0:
        m = m - gaussian_filter1d(
            m, cfg["highpass_sigma"] / cfg["grid_step"], mode="nearest"
        )
    out = np.zeros(lin.size)
    out[covered] = m
    n = float(np.linalg.norm(out))
    return out / n if n > 0 else out


def _pack(best, library: Library, prev):
    (e, frac, spec), minerals = best
    names = {normalize_name(m): m for m in library.minerals}
    phases = sorted(
        (
            {
                "mineral": names[m],
                "fraction": round(frac.get(m, 0.0), 3),
                "specimens": spec.get(m, []),
            }
            for m in minerals
        ),
        key=lambda d: -d["fraction"],
    )
    return {
        "n_phases": len(minerals),
        "explained": round(float(e), 4),
        "gain": None if prev is None else round(float(e - prev["explained"]), 4),
        "phases": phases,
    }


def phase_score(fit: dict[str, Any], config: dict[str, Any] | None = None) -> float:
    """Evidence for the last added phase of a fit: explained-intensity gain plus peak evidence."""
    cfg = _cfg(None) if config is None else config
    return float(fit["gain"]) + cfg["peak_weight"] * min(
        int(fit["min_unique_peaks"]), cfg["peak_cap"]
    )


def estimate_axis_offset(feat, library, j, cfg) -> tuple[float, float]:
    """Global shift (cm^-1, query relative to reference ``j``) that maximises the match cosine, and the cosine gain
    over no shift. Positive: the query's bands sit at higher wavenumbers than the reference's.
    """
    np = _np()
    steps = int(round(cfg["offset_search_cm"] / cfg["grid_step"]))
    ref = np.asarray(library.M[j], float)
    best, base = (0, -np.inf), None
    for k in range(-steps, steps + 1):
        q = np.roll(feat.match, -k)  # undo a +k offset of the query
        cov = np.roll(feat.covered, -k)
        if k > 0:
            q[-k:], cov[-k:] = 0, False
        elif k < 0:
            q[:-k], cov[:-k] = 0, False
        c = float(q @ ref) / max(float(np.sqrt((ref**2) @ cov)), 1e-12)
        if k == 0:
            base = c
        if c > best[1]:
            best = (k, c)
    return best[0] * cfg["grid_step"], best[1] - (base or 0.0)


def _finish_unexplained(out, feat, library, scores, cfg, aligned):
    np = _np()
    un = unexplained_strong_peaks(
        aligned, library, scores, [p_["mineral"] for p_ in out["phases"]], cfg
    )
    out["unexplained_strong_peaks"] = un
    if len(un) >= cfg["unexplained_min"]:
        out["flags"].append("unexplained_peaks")
    j = int(np.nanargmax(np.where(np.isfinite(scores), scores, -np.inf)))
    off, gain = estimate_axis_offset(feat, library, j, cfg)
    out["axis_offset_cm"] = off
    out["axis_offset_gain"] = round(gain, 4)
    if abs(off) >= cfg["offset_flag_cm"]:
        out["flags"].append("axis_offset")
    return out


def identify(
    axis,
    intensity,
    library: Library,
    *,
    mode: str = "auto",
    top_k: int = 5,
    exclude_specimens: Iterable[str] = (),
    config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Identify the phase(s) of a measured Raman spectrum.

    ``mode``: ``"single"`` ranks minerals assuming one phase; ``"auto"`` (default) also fits 1-3
    phases and keeps an extra phase only when :func:`phase_score` (explained-intensity gain plus
    unique-peak evidence) exceeds the calibrated threshold; ``"mixture"`` reports the best fit at ``max_phases`` regardless of the thresholds.
    ``exclude_specimens`` removes reference spectra of the measured specimen (held-out tests).
    Raises ``ValueError`` when the spectrum covers less than ``min_coverage`` of the grid.
    """
    if mode not in ("auto", "single", "mixture"):
        raise ValueError("mode must be 'auto', 'single' or 'mixture'")
    np = _np()
    cfg = dict(library.config)
    if config:
        fixed = sorted(
            k for k in _FEATURE_KEYS if k in config and config[k] != library.config[k]
        )
        if fixed:
            raise ValueError(
                f"{', '.join(fixed)} shaped the library: pass config to build_library instead"
            )
        cfg.update(config)
    if cfg["max_phases"] not in (1, 2, 3):
        raise ValueError("max_phases must be 1, 2 or 3")
    values = np.asarray(intensity, float)
    values = values[np.isfinite(values)]
    if values.size == 0 or np.ptp(values) == 0:
        raise ValueError("spectrum is empty: every intensity is missing or the same")
    feat = preprocess(axis, intensity, cfg)
    if feat is None:
        raise ValueError(
            f"spectrum covers less than {cfg['min_coverage']:.0%} of {cfg['grid_min']:.0f}-{cfg['grid_max']:.0f} cm^-1 "
            "or is empty after baseline removal"
        )
    scores = score_spectra(feat, library, exclude_specimens, cfg)
    cands = rank_minerals(scores, library, max(top_k, 2))
    if not cands:
        raise ValueError("no reference spectra left after exclusions")
    # with one mineral left to rank there is nothing to compare it with
    margin = cands[0]["score"] - cands[1]["score"] if len(cands) > 1 else None
    if margin is None or margin < cfg["margin_moderate"]:
        confidence = "low"
    else:
        confidence = "high" if margin >= cfg["margin_high"] else "moderate"
    flags: list[str] = []
    if cands[0]["score"] < cfg["low_score"]:
        flags.append("low_score")
        confidence = "low"
    if margin is None:
        flags.append("margin_unavailable")
    elif margin < cfg["margin_moderate"]:
        flags.append("ambiguous")
    if feat.coverage < 0.9:
        flags.append("narrow_range")
    out: dict[str, Any] = {
        "mode": mode,
        "candidates": cands[:top_k],
        "margin": None if margin is None else round(float(margin), 4),
        "confidence": confidence,
        "flags": flags,
        "coverage": round(feat.coverage, 3),
    }
    aligned = feat  # what the fits see: the query moved back by the offset that the score search allowed
    if cfg["max_shift_cm"]:
        best = int(np.argmax(np.where(np.isfinite(scores), scores, -np.inf)))
        search = {**cfg, "offset_search_cm": cfg["max_shift_cm"]}
        offset = estimate_axis_offset(feat, library, best, search)[0]
        if offset:
            moved = preprocess(np.asarray(axis, float) - offset, intensity, cfg)
            aligned = feat if moved is None else moved
    one = [
        {
            "mineral": cands[0]["mineral"],
            "fraction": 1.0,
            "specimens": [cands[0]["specimen"]],
        }
    ]
    if mode == "single":
        out["n_phases"] = 1
        out["phases"] = one
        out["explained"] = _mineral_explained(
            aligned, library, scores, cands[0]["mineral"], cfg
        )
        return _finish_unexplained(out, feat, library, scores, cfg, aligned)
    fits = fit_phases(aligned, library, scores, cfg)
    out["fits"] = fits
    if mode == "mixture":
        chosen = fits[-1]
    else:
        chosen = fits[0]
        thresholds = {2: cfg["score_two"], 3: cfg["score_three"]}
        for f in fits[1:]:
            if (
                phase_score(f, cfg) > thresholds[f["n_phases"]]
                and min(p["fraction"] for p in f["phases"]) >= cfg["min_fraction"]
            ):
                chosen = f
            else:
                break
    out["n_phases"] = chosen["n_phases"]
    if chosen["n_phases"] > 1:
        # in a mixture the single-phase ranking is not the answer; name the fitted phases instead
        flags.append("mixture")
        out["phases"] = chosen["phases"]
        out["explained"] = chosen["explained"]
    else:
        # one phase: the cosine ranking is more accurate than the best NNLS fit (development split).
        # Report the explained intensity of that mineral itself, not of the best 1-phase fit in ``fits``
        # (which may be a different mineral).
        out["phases"] = one
        out["explained"] = _mineral_explained(
            aligned, library, scores, cands[0]["mineral"], cfg
        )
    return _finish_unexplained(out, feat, library, scores, cfg, aligned)
