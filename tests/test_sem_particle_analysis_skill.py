"""Offline tests for the sem-particle-analysis skill kernel (synthetic images with known particles; no GPU)."""

import importlib.util
import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")
from scipy import ndimage as ndi  # noqa: E402

KERNEL = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "sem-particle-analysis"
    / "kernel.py"
)


def _kernel():
    spec = importlib.util.spec_from_file_location(
        "sem_particle_analysis_kernel", KERNEL
    )
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


K = _kernel()


def _scene(
    radii=(12,) * 12,
    shape=(400, 500),
    blur=1.5,
    noise=4.0,
    seed=0,
    bar="white",
    dark=False,
):
    """Bright (or dark) disks on a grey substrate, Gaussian-blurred, with a burned-in info bar; returns image and truth labels."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[: shape[0], : shape[1]]
    lab = np.zeros(shape, np.int32)
    k = 0
    for r in radii:
        for _ in range(200):
            cy, cx = rng.integers(r + 5, int(shape[0] * 0.75) - r - 5), rng.integers(
                r + 5, shape[1] - r - 5
            )
            disk = (yy - cy) ** 2 + (xx - cx) ** 2 <= r * r
            if not (ndi.binary_dilation(lab > 0, iterations=4) & disk).any():
                k += 1
                lab[disk] = k
                break
    img = np.where(lab > 0, 60.0 if dark else 200.0, 110.0)
    img = ndi.gaussian_filter(img, blur) + rng.normal(0, noise, shape)
    img = np.clip(img, 0, 255).astype(np.uint8)
    if bar == "white":
        img[int(shape[0] * 0.8) : int(shape[0] * 0.86)] = 255
    elif bar == "black_panel":
        img[int(shape[0] * 0.85) :] = 0
        img[int(shape[0] * 0.9), 20:200] = 255
    return img, lab


def test_info_bar_both_layouts():
    img, _ = _scene(bar="white")
    b = K.info_bar_rows(img)
    assert (
        b[int(400 * 0.82)] and not b[100] and not b[-1]
    )  # white band; content continues below
    img, _ = _scene(bar="black_panel")
    b = K.info_bar_rows(img)
    assert b[int(400 * 0.87)] and b[-1] and not b[100]


def test_classical_segmentation_finds_separated_particles():
    pytest.importorskip("skimage")
    img, gt = _scene()
    lab = K.segment_classical(img)
    s = K.score_full(gt, lab)
    assert s["f1_iou50"] > 0.9 and s["count_pred"] == s["count_gt"]


@pytest.mark.parametrize("dark", [False, True])
def test_half_level_boundary_recovers_true_size_from_a_dilated_or_eroded_mask(dark):
    img, gt = _scene(radii=(15,) * 10, blur=2.0, dark=dark)
    fat = ndi.grey_dilation(gt, size=7)  # a model that draws edges 3 px too wide
    thin = gt * ndi.binary_erosion(gt > 0, iterations=2)
    for start in (fat, thin):
        ref = K.refine_boundary(img, start, level=0.5)
        p = K.score_partial(gt, ref)
        assert abs(p["median_ecd_bias"]) < 0.04 and p["recall_iou50"] == 1.0
    raw = K.score_partial(gt, fat)["median_ecd_bias"]
    assert raw > 0.15


def test_boundary_level_is_the_size_convention():
    img, gt = _scene(radii=(15,) * 10, blur=3.0)
    sizes = [
        np.median(
            [
                r["ecd_px"]
                for r in K.particle_table(K.refine_boundary(img, gt, level=lv))
            ]
        )
        for lv in (0.2, 0.5, 0.8)
    ]
    assert sizes[0] > sizes[1] > sizes[2]


def test_diagnose_flags_small_and_crowded():
    img, gt = _scene(radii=(3,) * 30)
    assert "small_particles" in K.diagnose(gt)["flags"]
    lab = np.zeros((60, 200), np.int32)
    for i in range(10):
        lab[20:40, i * 20 : (i + 1) * 20] = i + 1  # touching tiles
    d = K.diagnose(lab)
    assert "crowded" in d["flags"] and "few_particles" in d["flags"]


def test_particle_table_units_border_and_summary():
    img, gt = _scene(radii=(10,) * 15)
    gt[:, :3] = 0
    gt[50:60, 0:12] = 99  # a particle cut by the border
    t = K.particle_table(gt, pixel_size_nm=2.0)
    assert 99 not in [r["label"] for r in t]
    assert np.median([r["ecd_nm"] for r in t]) == pytest.approx(2 * 2 * 10, rel=0.05)
    s = K.size_summary(t, n_boot=200)
    assert s["median_ci95"][0] <= s["median"] <= s["median_ci95"][1] and s["n"] == len(
        t
    )
    r = t[0]
    assert r["aspect"] == pytest.approx(1.0, abs=0.1) and r["solidity"] > 0.9  # disks
    rod = np.zeros((40, 80), np.int32)
    rod[15:25, 10:70] = 1
    (q,) = K.particle_table(rod)
    assert (
        q["major_px"] == pytest.approx(60 * 2 / np.sqrt(3), rel=0.02)
        and q["aspect"] > 5
        and q["solidity"] > 0.98
    )


def test_merge_partial_labels_keeps_model_instances_away_from_annotations():
    ann = np.zeros((50, 50), np.int32)
    ann[5:15, 5:15] = 1
    model = np.zeros((50, 50), np.int32)
    model[4:16, 4:16] = 1
    model[30:40, 30:40] = 2
    m = K.merge_partial_labels(ann, model)
    assert m[10, 10] > 0 and m[35, 35] > 0 and m[10, 10] != m[35, 35]
    assert (
        m[4, 4:16] == 0
    ).all()  # the model's version of the annotated particle is dropped


def test_score_partial_ignores_unannotated_particles():
    img, gt = _scene(radii=(10,) * 10)
    partial = np.where(np.isin(gt, [1, 2, 3]), gt, 0)
    s = K.score_partial(partial, gt)
    assert s["n"] == 3 and s["recall_iou50"] == 1.0 and abs(s["median_ecd_bias"]) < 1e-9


def test_instance_matching_is_one_to_one():
    gt = np.zeros((20, 20), int)
    gt[5:15, 5:15] = 1
    split = np.zeros_like(gt)
    split[5:15, 5:10], split[5:15, 10:15] = 1, 2
    assert K.score_full(gt, split)["f1_iou50"] == pytest.approx(2 / 3)
    merged_gt = split
    one = (split > 0).astype(int)
    s = K.score_partial(merged_gt, one)
    assert s["recall_iou50"] == 0.5 and s["outline_coverage_iou50"] == 1.0


def test_touching_counts_both_members_of_a_pair():
    lab, n = np.zeros((100, 100), int), 0
    for i in range(4):
        lab[10 + i * 20 : 16 + i * 20, 10:16] = n + 1
        lab[10 + i * 20 : 16 + i * 20, 16:22] = n + 2
        n += 2
    for i in range(12):
        n += 1
        r, c = 10 + (i % 4) * 20, 40 + (i // 4) * 20
        lab[r : r + 6, c : c + 6] = n
    d = K.diagnose(lab)
    assert d["touching_fraction"] == pytest.approx(0.4) and "crowded" in d["flags"]


def test_size_summary_refuses_a_missing_unit():
    with pytest.raises(ValueError):
        K.size_summary([{"ecd_px": 5.0}, {"ecd_px": 7.0}])
    assert K.size_summary([{"ecd_px": 5.0}, {"ecd_px": 7.0}], key="ecd_px")["n"] == 2
