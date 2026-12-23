"""Powder XRD single-phase identification against a reference peak-list library (RRUFF DIF format).

Reusable sidecar for the `xrd-phase-identification` Skill. Every reference reflection is converted through its
d-spacing to the query wavelength. The query background is removed with asymmetric least squares, and both sides
are compressed with a power transform. Then each reference, broadened with a Gaussian, is scored by a mean-centred
correlation inside the measured 2-theta range, maximised over a global 2-theta shift. Minerals are ranked, and
ambiguity / low-confidence flags are attached.

Defaults: POWER 0.5, FWHM 0.25 deg, step 0.02 deg, shift +-0.3 deg, ALS lam 1e6 p 0.01. Held-out result on 383 RRUFF Cu
powder patterns, with the query specimen's own DIF removed: top-1 0.846, top-5 0.963. With `parse_doublets=False`,
per-query results are identical to the archived reference workflow (top-1 0.836). See experiments/xrd-rruff-phase-id.

numpy is required. scipy is needed only for `subtract_background` (sparse ALS). Both imports are guarded so that
importing this module never fails. matplotlib is not used.
"""

from __future__ import annotations

import math
import re
import unicodedata
from dataclasses import dataclass, field

try:
    import numpy as np
except ImportError:  # pragma: no cover - reported when a function is called
    np = None

CU_KALPHA_MEAN = 1.541838  # Angstrom, wavelength used by RRUFF DIF files for Cu
DEFAULT_GRID = (5.0, 90.0, 0.02)
DEFAULT_FWHM = 0.25  # deg 2-theta, Gaussian
DEFAULT_POWER = 0.5  # intensity compression (sqrt)
DEFAULT_MAX_SHIFT = 0.30  # deg 2-theta, global zero-shift search
AMBIGUOUS_MARGIN = 0.01  # rank1 - rank2 score below this -> "ambiguous"
LOW_SCORE = 0.50  # rank1 score below this -> "low_score"
MIN_POINTS = 50
MIN_RANGE_DEG = 10.0

_PEAK = re.compile(r"^\s+(\d+\.\d+)\s+(\d+\.\d+)\s+(\d+\.\d+)\s+-?\d+\s+-?\d+\s+-?\d+")
_DOUBLET = re.compile(
    r"^\s+(\d+\.\d+)\s*/\s*(\d+\.\d+)\s+(\d+\.\d+)\s*/\s*(\d+\.\d+)\s+(\d+\.\d+)\s+-?\d+\s+-?\d+\s+-?\d+"
)
_WAVELENGTH = re.compile(r"X-RAY WAVELENGTH:\s*(\d+(?:\.\d+)?)")
_CELL_LINE = re.compile(r"^\s*CELL PARAMETERS\b", re.I | re.M)
_HEADER_LINE = re.compile(
    r"^\s*(CELL PARAMETERS|SPACE GROUP|X-RAY WAVELENGTH|2-THETA)\b", re.I
)
_DECIMAL_COMMA = re.compile(r"[-+]?\d+,\d+(?:[eE][-+]?\d+)?")


def _need_numpy():
    if np is None:
        raise ImportError("xrd-phase-identification needs numpy")


def normalize_name(name: str) -> str:
    """Case/punctuation-insensitive mineral key ("Bastnasite-(Ce)" == "bastnasite ce"). Accents are ignored; letters
    of other scripts are kept, so "α-quartz" and "β-quartz" (or two Chinese names) stay two minerals.
    """
    text = unicodedata.normalize("NFKD", str(name)).casefold()
    return "".join(ch for ch in text if ch.isalnum())


@dataclass
class DifEntry:
    name: str
    wavelength: float | None
    kind: str  # "peaks" | "doublet" | "profile" | "multiple records" | "empty"
    d: "np.ndarray"
    intensity: "np.ndarray"
    source: str = ""
    specimen_id: str = ""


def parse_dif(text: str, *, source: str = "", parse_doublets: bool = True) -> DifEntry:
    """Parse one RRUFF DIF file. The name is the first non-empty line, which is the structure model's mineral name.

    Standard lines `2THETA INTENSITY D H K L` are read. Kalpha1/Kalpha2 doublet lines (`t1 / t2  I1 / I2  d h k l`, 70
    RRUFF files) are read with the Kalpha1 intensity. `parse_doublets=False` reproduces the archived reference
    workflow, which silently dropped those files. Files that contain only a calculated profile and no peak table are
    returned with kind "profile" and no peaks; so are texts that hold several DIF records (kind "multiple records":
    split them first). A file that starts at its table header has no name line; the prefix of `source` is used then.
    """
    _need_numpy()
    # A byte-order mark, also as latin1 shows it
    text = text.removeprefix("\ufeff").removeprefix("\xef\xbb\xbf")
    lines = text.splitlines()
    name = next((ln.strip() for ln in lines if ln.strip()), "")
    if parse_doublets and _HEADER_LINE.match(name):  # the name line is missing
        name = source.split("__")[0] or name
    wl = _WAVELENGTH.search(text)
    d, inten, kind = [], [], "empty"
    for ln in lines:
        m = _PEAK.match(ln)
        if m:
            _, i, dd = map(float, m.groups())
            d.append(dd)
            inten.append(i)
            kind = "peaks"
            continue
        if parse_doublets:
            m = _DOUBLET.match(ln)
            if m:
                _, _, i1, _, dd = map(float, m.groups())
                d.append(dd)
                inten.append(i1)
                kind = "doublet" if kind == "empty" else kind
    if (
        kind == "empty"
        and "2-THETA" not in text
        and sum(1 for ln in lines if re.match(r"^\s+\d+\.\d+\s+\d+\.\d+\s*$", ln)) > 100
    ):
        kind = "profile"
    if max(len(_WAVELENGTH.findall(text)), len(_CELL_LINE.findall(text))) > 1:
        # One reference built from the peaks of several minerals would match none of them, or the wrong one.
        d, inten, kind = [], [], "multiple records"
    sid = re.search(r"__(R\d{6})", source) or re.search(r"\b(R\d{6})", text)
    return DifEntry(
        name=name,
        wavelength=float(wl.group(1)) if wl else None,
        kind=kind,
        d=np.array(d, float),
        intensity=np.array(inten, float),
        source=source,
        specimen_id=sid.group(1) if sid else "",
    )


def _decimal_comma(rows) -> bool:
    """True when "20,5  100,3" means 20.5 and 100.3. Raises when commas and points are mixed inside the numbers."""
    fields = [ln.split()[:2] for ln in rows]
    fields = [
        f
        for f in fields
        if len(f) == 2
        and all(re.fullmatch(r"[-+]?[\d.,]*\d(?:[eE][-+]?\d+)?", v) for v in f)
    ]
    if not any(_DECIMAL_COMMA.fullmatch(v) for f in fields for v in f):
        return False
    if not any(_DECIMAL_COMMA.fullmatch(f[0]) for f in fields) or any(
        "." in v or v.count(",") > 1 for f in fields for v in f
    ):
        raise ValueError(
            "numbers mix ',' and '.': convert the file to plain decimal points first"
        )
    return True


def read_xy(text: str):
    """Two-column pattern (2-theta, intensity); `##` header lines, blank lines and non-numeric rows are skipped.
    Comma or whitespace separated. The result is sorted by 2-theta."""
    _need_numpy()
    xs, ys = [], []
    text = text.removeprefix("\ufeff")
    rows = [ln for ln in text.splitlines() if ln.strip() and not ln.startswith("##")]
    comma = _decimal_comma(rows)
    for ln in rows:
        p = ln.replace(",", "." if comma else " ").split()
        try:
            a, b = float(p[0]), float(p[1])
        except (ValueError, IndexError):
            continue
        xs.append(a)
        ys.append(b)
    x, y = np.array(xs), np.array(ys)
    o = np.argsort(x, kind="stable")
    return x[o], y[o]


def make_grid(lo=DEFAULT_GRID[0], hi=DEFAULT_GRID[1], step=DEFAULT_GRID[2]):
    _need_numpy()
    return np.arange(lo, hi + step / 2, step)


def two_theta_from_d(d, wavelength=CU_KALPHA_MEAN):
    """Bragg angle (deg 2-theta). Reflections that cannot be reached at this wavelength (lambda/2d >= 1) give NaN."""
    _need_numpy()
    s = wavelength / (2 * np.asarray(d, float))
    out = np.full(s.shape, np.nan)
    ok = s < 1
    out[ok] = np.degrees(2 * np.arcsin(s[ok]))
    return out


def render_reference(
    d, intensity, grid, *, wavelength=CU_KALPHA_MEAN, fwhm=DEFAULT_FWHM
):
    """Stick pattern -> Gaussian-broadened profile on `grid` at the query wavelength (conversion via d-spacing)."""
    _need_numpy()
    sig = fwhm / (2 * math.sqrt(2 * math.log(2)))
    y = np.zeros_like(grid, dtype=float)
    for tt, I in zip(two_theta_from_d(d, wavelength), intensity):
        if np.isfinite(tt) and grid[0] - 1 < tt < grid[-1] + 1:
            lo, hi = np.searchsorted(grid, [tt - 4 * sig, tt + 4 * sig])
            y[lo:hi] += I * np.exp(-0.5 * ((grid[lo:hi] - tt) / sig) ** 2)
    return y


def subtract_background(y, lam=1e6, p=0.01, niter=10):
    """Asymmetric least-squares baseline (Eilers & Boelens 2005). Returns the baseline. Needs scipy."""
    _need_numpy()
    try:
        from scipy import sparse
        from scipy.sparse.linalg import spsolve
    except ImportError as exc:
        raise ImportError("Background subtraction needs scipy (sparse ALS)") from exc
    L = len(y)
    D = sparse.diags([1.0, -2.0, 1.0], [0, -1, -2], shape=(L, L - 2))
    H = lam * D.dot(D.T)
    w = np.ones(L)
    z = y
    for _ in range(niter):
        z = spsolve((sparse.spdiags(w, 0, L, L) + H).tocsc(), w * y)
        w = p * (y > z) + (1 - p) * (y < z)
    return z


def preprocess_pattern(
    two_theta, intensity, grid, *, power=DEFAULT_POWER, background=True
):
    """Interpolate a measured pattern onto `grid`, remove the ALS background inside the measured range, clip at 0 and
    compress. Returns (vector, mask of grid points inside the measured range)."""
    _need_numpy()
    x, y = np.asarray(two_theta, float), np.asarray(intensity, float)
    if len(x) < MIN_POINTS:
        raise ValueError(f"pattern needs >= {MIN_POINTS} finite points")
    bad = int(np.sum(~(np.isfinite(x) & np.isfinite(y))))
    if bad:
        raise ValueError(f"pattern has {bad} non-finite point(s); remove them first")
    if np.any(np.diff(x) < 0):  # np.interp needs ascending 2-theta
        o = np.argsort(x, kind="stable")
        x, y = x[o], y[o]
    m = (grid >= x.min()) & (grid <= x.max())
    if m.sum() * (grid[1] - grid[0]) < MIN_RANGE_DEG:
        raise ValueError(
            f"measured range overlaps the grid by less than {MIN_RANGE_DEG} deg"
        )
    g = np.interp(grid, x, y)
    g[~m] = 0
    if background:
        seg = g[m]
        g[m] = seg - subtract_background(seg)
    return np.clip(g, 0, None) ** power, m


@dataclass
class Library:
    grid: "np.ndarray"
    matrix: "np.ndarray"  # rendered ** power, one row per usable entry
    names: list
    specimen_ids: list
    sources: list
    skipped: dict = field(default_factory=dict)  # source -> reason
    power: float = (
        DEFAULT_POWER  # compression applied to `matrix`; the query must get the same
    )


def build_library(
    entries,
    *,
    grid=None,
    wavelength=CU_KALPHA_MEAN,
    fwhm=DEFAULT_FWHM,
    power=DEFAULT_POWER,
) -> Library:
    """Render DifEntry objects at the query `wavelength`. Entries without usable peaks are skipped, with the reason recorded."""
    _need_numpy()
    grid = make_grid() if grid is None else grid
    rows, names, ids, srcs, skipped = [], [], [], [], {}
    for e in entries:
        if e.kind in ("empty", "profile", "multiple records") or len(e.d) == 0:
            skipped[e.source or e.name] = f"no peak table ({e.kind})"
            continue
        r = render_reference(e.d, e.intensity, grid, wavelength=wavelength, fwhm=fwhm)
        if r.sum() <= 0:
            skipped[e.source or e.name] = "no reflection inside the grid"
            continue
        rows.append(r**power)
        names.append(e.name)
        ids.append(e.specimen_id)
        srcs.append(e.source)
    if not rows:
        raise ValueError("library is empty after parsing")
    return Library(
        grid=grid,
        matrix=np.array(rows),
        names=names,
        specimen_ids=ids,
        sources=srcs,
        skipped=skipped,
        power=power,
    )


def score_library(vector, mask, library: Library, *, max_shift=DEFAULT_MAX_SHIFT):
    """Best mean-centred correlation of every library row with the query, inside `mask`, over integer grid shifts
    of up to +-max_shift degrees. Mean-centring stops dense quasi-continuous references from matching everything.
    A reference with no reflection in the measured range cannot be judged and gets -inf.
    """
    _need_numpy()
    step = library.grid[1] - library.grid[0]
    k = int(round(max_shift / step))
    Lm = library.matrix[:, mask]
    Lm = Lm - Lm.mean(1, keepdims=True)
    Ln = np.linalg.norm(Lm, axis=1)
    Ln[Ln == 0] = np.inf
    best = np.full(len(Lm), -1.0)
    for s in range(-k, k + 1):
        vs = np.roll(vector, s)
        if s > 0:
            vs[:s] = 0
        elif s < 0:
            vs[s:] = 0
        vs = vs[mask] - vs[mask].mean()
        nv = np.linalg.norm(vs)
        if nv == 0:
            continue
        best = np.maximum(best, (Lm @ vs) / (Ln * nv))
    best[np.isinf(Ln)] = -np.inf
    return best


def _specimen_key(value) -> str:
    """ "r040031-1" and "R040031" are the same RRUFF specimen; other ids are only stripped and case-folded."""
    text = str(value).strip()
    m = re.match(r"R\d{6}(?!\d)", text, re.I)
    return (m.group(0) if m else text).upper()


def rank(scores, library: Library, *, top_k=10, exclude_specimens=()):
    """Distinct mineral names by best entry score. Entries of `exclude_specimens` are ignored (for held-out tests)."""
    _need_numpy()
    sc = np.array(scores, float)
    if exclude_specimens:
        if isinstance(exclude_specimens, str):
            exclude_specimens = (exclude_specimens,)
        ex = {_specimen_key(s) for s in exclude_specimens} - {""}
        sc[
            [i for i, s in enumerate(library.specimen_ids) if _specimen_key(s) in ex]
        ] = -np.inf
    out, seen = [], set()
    for j in np.argsort(-sc, kind="stable"):
        key = normalize_name(library.names[j])
        if key in seen or not np.isfinite(sc[j]):
            continue
        seen.add(key)
        out.append(
            dict(
                name=library.names[j],
                score=float(sc[j]),
                source=library.sources[j],
                index=int(j),
            )
        )
        if len(out) == top_k:
            break
    return out


def identify(
    two_theta,
    intensity,
    library: Library,
    *,
    max_shift=DEFAULT_MAX_SHIFT,
    top_k=10,
    exclude_specimens=(),
    ambiguous_margin=AMBIGUOUS_MARGIN,
    low_score=LOW_SCORE,
    power=None,
):
    """End to end for one measured pattern. Returns the ranked candidates, the margin and the review flags.

    Flags are review prompts, not verdicts: "ambiguous" (rank1 - rank2 < ambiguous_margin, typically an isostructural or
    solid-solution family), "low_score" (rank1 score < low_score: wrong wavelength, poor crystallinity, or a phase
    absent from the library), "narrow_range" (< 30 deg of overlap with the grid), "margin_unavailable" (only one
    mineral to rank; margin is None), "insufficient_signal" (nothing above the background; no candidates).
    Raises ValueError when exclude_specimens removes every reference entry.
    Two-phase mixtures are NOT detected: on measured RRUFF mixtures neither the score nor an unexplained-intensity
    statistic separates them from single phases (experiments/xrd-rruff-phase-id/calibrate_mixture_flag.py). For 88 % of
    the mixtures, rank1 is one of the two components."""
    if power is not None and power != library.power:
        raise ValueError(
            f"the library was built with power={library.power}; build it again with power={power}"
        )
    power = library.power
    v, m = preprocess_pattern(two_theta, intensity, library.grid, power=power)
    assumptions = "single phase present in the library; isotropic peak shape; global zero shift only"
    scale = float(np.max(np.abs(np.asarray(intensity, float))))
    if not np.any(v > 0) or float(v.max()) ** (1 / power) <= 1e-6 * scale:
        # nothing above the background: no ranking is meaningful
        return dict(
            candidates=[],
            margin=None,
            flags=["insufficient_signal"],
            assumptions=assumptions,
        )
    # rank at least two before truncating, so the margin and the ambiguity flag do not depend on top_k
    ranked = rank(
        score_library(v, m, library, max_shift=max_shift),
        library,
        top_k=max(top_k, 2),
        exclude_specimens=exclude_specimens,
    )
    if not ranked:
        raise ValueError(
            "no reference entries left after exclude_specimens and the measured range"
        )
    margin = ranked[0]["score"] - ranked[1]["score"] if len(ranked) > 1 else None
    flags = []
    if margin is None:
        flags.append("margin_unavailable")  # only one mineral in the library
    elif margin < ambiguous_margin:
        flags.append("ambiguous")
    if ranked[0]["score"] < low_score:
        flags.append("low_score")
    if m.sum() * (library.grid[1] - library.grid[0]) < 30:
        flags.append("narrow_range")
    return dict(
        candidates=ranked[:top_k],
        margin=None if margin is None else float(margin),
        flags=flags,
        assumptions=assumptions,
    )
