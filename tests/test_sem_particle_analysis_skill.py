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


def _disk(shape, cy, cx, r):
    yy, xx = np.mgrid[: shape[0], : shape[1]]
    return (yy - cy) ** 2 + (xx - cx) ** 2 <= r * r


def test_info_bar_ignores_separator_lines_and_saturated_images():
    img = np.full((512, 640), 110, np.uint8)
    img[448:] = 0  # black panel under a one-row white separator
    img[447] = 255
    bar = K.info_bar_rows(img)
    assert bar[448:].all() and not bar[:440].any()
    assert not K.info_bar_rows(np.full((512, 640), 250, np.uint8)).any()
    tall = np.full((512, 640), 110, np.uint8)
    tall[360:] = 255  # a white panel over more than a quarter of the image
    assert K.info_bar_rows(tall)[361:].all()
    rgb = np.repeat(img[..., None], 3, axis=2)
    assert (K.info_bar_rows(rgb) == bar).all()
    # dark image content below a white band is not a panel
    dark = np.random.default_rng(0).normal(6, 3, (512, 640)).clip(0, 255)
    dark = dark.astype(np.uint8)
    dark[60:80, 100:400] = 180
    dark[380:420] = 255
    bar = K.info_bar_rows(dark)
    assert bar[380:420].all() and bar.sum() <= 42


def test_refine_boundary_gives_the_same_size_for_every_image_type():
    gt = np.zeros((512, 512), np.int32)
    gt[_disk(gt.shape, 200, 200, 12)] = 1
    img = ndi.gaussian_filter(np.where(gt > 0, 200.0, 110.0), 1.5)
    img = img + np.random.default_rng(0).normal(0, 4, gt.shape)
    grey = np.clip(img, 0, 255).astype(np.uint8)
    want = K.refine_boundary(grey, gt)
    assert (want > 0).sum() == pytest.approx((gt > 0).sum(), rel=0.08)
    for other in (
        np.repeat(grey[..., None], 3, axis=2),
        grey.astype(np.uint16) * 257,
        grey / 255.0,
    ):
        assert (K.refine_boundary(other, gt) > 0).sum() == pytest.approx(
            (want > 0).sum(), rel=0.02
        )
    bad = grey.astype(float)
    bad[0, 0] = np.nan
    with pytest.raises(ValueError, match="finite"):
        K.refine_boundary(bad, gt)


def test_refine_boundary_keeps_enclosed_particles_and_faint_masks():
    lab = np.zeros((200, 200), np.int32)
    lab[_disk(lab.shape, 100, 100, 40)] = 1
    lab[_disk(lab.shape, 100, 100, 6)] = 2
    img = np.where(lab == 1, 160.0, np.where(lab == 2, 230.0, 90.0))
    img = np.clip(ndi.gaussian_filter(img, 1.0), 0, 255).astype(np.uint8)
    with pytest.warns(UserWarning, match="1 of 2 particles keep"):
        out = K.refine_boundary(img, lab)
    assert (out == 2).sum() > 60
    # the mask lies well inside the particle: ring and interior look the same
    inner = np.zeros((200, 200), np.int32)
    inner[_disk(inner.shape, 100, 100, 31)] = 1
    big = np.where(_disk(inner.shape, 100, 100, 50), 180.0, 90.0)
    big = big + np.random.default_rng(1).normal(0, 4, big.shape)
    with pytest.warns(UserWarning, match="1 of 1 particles keep"):
        out = K.refine_boundary(np.clip(big, 0, 255).astype(np.uint8), inner)
    assert (out == inner).all()


def test_refine_boundary_reports_particles_without_a_background_ring():
    lab = np.zeros((120, 120), np.int32)
    for k, (y, x) in enumerate(
        (y, x) for y in range(20, 101, 20) for x in range(20, 101, 20)
    ):
        lab[y - 9 : y + 9, x - 9 : x + 9] = k + 1
    img = np.where(lab > 0, 200, 100).astype(np.uint8)
    with pytest.warns(UserWarning, match="keep the segmentation's own edge"):
        K.refine_boundary(img, lab)


def test_zero_dilation_arguments_mean_no_dilation():
    img, gt = _scene(radii=(12,) * 8)
    fat = ndi.grey_dilation(gt, size=5)
    refined = K.refine_boundary(img, fat, ring=(0, 5))
    assert (refined > 0).sum() < 0.9 * (fat > 0).sum()
    model = gt.copy()
    ann = np.where(gt == 1, 1, 0)
    merged = K.merge_partial_labels(ann, model, margin=0)
    assert np.unique(merged[merged > 0]).size == gt.max()


def test_merge_partial_labels_keeps_close_neighbours():
    model = np.zeros((60, 120), np.int32)
    model[20:40, 20:40], model[20:40, 41:61], model[20:40, 80:100] = 1, 2, 3
    ann = np.where(model == 1, 1, 0)
    merged = K.merge_partial_labels(ann, model)
    assert merged[30, 50] > 0 and merged[30, 90] > 0
    # one wrong model instance over several outlined particles goes
    outlines = np.zeros_like(model)
    outlines[22:28, 22:28], outlines[32:38, 32:38] = 1, 2
    blob = np.where(model == 1, 1, 0)
    # a displaced instance of an outlined particle leaves no crescent behind
    shifted = np.zeros_like(model)
    shifted[20:40, 32:52] = 1
    assert (K.merge_partial_labels(ann, shifted) > 0).sum() == (ann > 0).sum()
    assert (K.merge_partial_labels(outlines, blob) > 0).sum() == (outlines > 0).sum()


def test_particle_table_excludes_particles_cut_by_the_bar():
    lab = np.zeros((200, 200), np.int32)
    lab[_disk(lab.shape, 80, 60, 15)] = 1
    lab[_disk(lab.shape, 150, 120, 15)] = 2
    bar = np.zeros(200, bool)
    bar[150:170] = True
    lab[bar] = 0
    assert [r["label"] for r in K.particle_table(lab)] == [1, 2]
    assert [r["label"] for r in K.particle_table(lab, bar=bar)] == [1]


def test_classical_segmentation_on_empty_and_sparse_fields():
    rng = np.random.default_rng(3)
    for seed in range(4):
        blank = np.random.default_rng(seed).normal(110, 20, (256, 256))
        lab = K.segment_classical(np.clip(blank, 0, 255).astype(np.uint8))
        assert np.unique(lab[lab > 0]).size <= 3
    gt = np.zeros((512, 512), np.int32)
    for k, (y, x) in enumerate(((100, 100), (100, 380), (390, 120), (400, 400)), 1):
        gt[_disk(gt.shape, y, x, 8)] = k
    img = ndi.gaussian_filter(np.where(gt > 0, 150.0, 110.0), 1.5)
    img = np.clip(img + rng.normal(0, 8, img.shape), 0, 255).astype(np.uint8)
    assert K.score_full(gt, K.segment_classical(img))["f1_iou50"] == 1.0


def test_classical_segmentation_splits_touching_particles():
    gt = np.zeros((200, 240), np.int32)
    gt[_disk(gt.shape, 100, 80, 20)] = 1
    gt[_disk(gt.shape, 100, 117, 20) & (gt == 0)] = 2
    img = ndi.gaussian_filter(np.where(gt > 0, 200.0, 100.0), 1.0).astype(np.uint8)
    assert np.unique(K.segment_classical(img)).size == 3


def test_diagnose_accepts_full_range_label_types():
    lab = np.zeros((40, 40), np.uint8)
    lab[10:20, 10:20] = 255
    assert K.diagnose(lab)["n"] == 1


def test_skill_does_not_ask_for_raw_network():
    # raw_required is refused at load time, so the Skill would be unusable
    from openai4s.skills_loader.capabilities import parse_network_frontmatter

    network = parse_network_frontmatter(
        (KERNEL.parent / "SKILL.md").read_text(encoding="utf-8")
    )
    assert network is not None and network.mode == "none"


def test_finetune_reports_options_that_cellpose_does_not_take(monkeypatch):
    import types

    seen = {}

    def train_seg(net, train_data=None, train_labels=None, n_epochs=2000, **_):
        seen["n_epochs"] = n_epochs
        return "checkpoint"

    # a signature without **kwargs, as in cellpose
    def renamed(net, train_data=None, train_labels=None, epochs=2000):
        return train_seg(net, train_data, train_labels, n_epochs=epochs)

    cellpose = types.ModuleType("cellpose")
    cellpose.train = types.SimpleNamespace(train_seg=renamed)
    monkeypatch.setitem(sys.modules, "cellpose", cellpose)
    monkeypatch.setattr(K, "load_cpsam", lambda init: types.SimpleNamespace(net=None))
    img, gt = _scene(radii=(10,) * 3)
    with pytest.warns(UserWarning, match="n_epochs"):
        assert K.finetune_cpsam([img], [gt], "out", epochs=7) == "checkpoint"
    assert seen["n_epochs"] == 2000


def test_rod_length_and_width_are_not_the_ellipse_axes():
    yy, xx = np.mgrid[:200, :200] - 100.0
    for deg in (0, 30):
        a = np.deg2rad(deg)
        u, v = xx * np.cos(a) + yy * np.sin(a), yy * np.cos(a) - xx * np.sin(a)
        d = np.hypot(np.clip(np.abs(u) - 40, 0, None), v)
        (r,) = K.particle_table((d <= 10).astype(np.int32), pixel_size_nm=2.0)
        assert r["length_px"] == pytest.approx(100, rel=0.03)
        assert r["width_px"] == pytest.approx(20, rel=0.08)
        assert r["length_nm"] == pytest.approx(2 * r["length_px"])
        assert r["major_px"] > 1.08 * r["length_px"]


def test_a_binary_annotation_is_reported():
    lab = np.zeros((80, 80), np.int32)
    lab[10:20, 10:20], lab[40:50, 40:50] = 1, 2
    binary = np.where(lab > 0, 255, 0)
    for call in (K.score_full, K.score_partial, K.merge_partial_labels):
        with pytest.warns(UserWarning, match="one label on 2 separate regions"):
            call(binary, lab)
    assert K.score_full(lab, lab)["f1_iou50"] == 1.0


def test_refine_boundary_still_corrects_faint_particles():
    gt = np.zeros((400, 400), np.int32)
    centres = [(y, x) for y in range(40, 380, 45) for x in range(40, 380, 45)]
    for k, (y, x) in enumerate(centres, 1):
        gt[_disk(gt.shape, y, x, 6)] = k
    img = ndi.gaussian_filter(np.where(gt > 0, 135.0, 110.0), 1.0)
    img = img + np.random.default_rng(2).normal(0, 12, gt.shape)
    fat = ndi.grey_dilation(gt, size=5)
    out = K.refine_boundary(np.clip(img, 0, 255).astype(np.uint8), fat)
    ratio = np.bincount(out.ravel())[1:] / np.bincount(gt.ravel())[1:]
    assert np.median(ratio) < 1.4 < np.median(np.bincount(fat.ravel())[1:] / 113)
