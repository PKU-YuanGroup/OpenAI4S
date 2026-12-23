"""Fetch and prepare the SEM inputs. This is the only step that touches the network; analysis runs offline.

Aversa/NFFA instance set (Zenodo 23770920, CC BY 4.0): data.zip + metadata.csv -> inputs/aversa/.
nPSize SEM (Zenodo 5577401 annotations, 5578641 BAM and 5578878 LNE images, CC0): HDF5 images and polygon outlines ->
inputs/npsize/images/*.png, masks/*_mask.png (16-bit instance ids) and metadata.csv. nPSize outlines only a subset of the
particles in each image (isolated particles chosen for size metrology), so it is scored per annotated particle.
Every file is checked against the MD5 published by Zenodo; archive members that would escape their directory are rejected.
Usage: python fetch_inputs.py [--downloads DIR] [--no-download]       (needs numpy, pillow, h5py, scikit-image)
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = json.loads((ROOT / "inputs" / "sources.json").read_text())


def md5(p: Path) -> str:
    h = hashlib.md5()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def get(f: dict, dl: Path, offline: bool) -> Path:
    p = dl / f["filename"]
    if not p.exists():
        if offline:
            raise SystemExit(f"missing {p}; download {f['url']}")
        print("downloading", f["url"])
        part = p.with_name(p.name + ".part")
        urllib.request.urlretrieve(f["url"], part)
        os.replace(
            part, p
        )  # an interrupted download must not look like the finished file
    if md5(p) != f["md5"]:
        raise SystemExit(f"MD5 mismatch: {p}; delete it and run again")
    return p


def safe_extract(zp: Path, dest: Path) -> None:
    dest = dest.resolve()
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zp) as z:
        for m in z.namelist():
            out = (dest / m).resolve()
            if dest != out and dest not in out.parents:
                raise SystemExit(f"unsafe member {m} in {zp}")
        z.extractall(dest)


def prepare_npsize(dl: Path) -> None:
    import h5py
    import numpy as np
    from PIL import Image
    from skimage.draw import polygon

    raw = ROOT / "inputs" / "npsize" / "raw"
    out = ROOT / "inputs" / "npsize"
    for f in SRC["npsize"]["files"]:
        z = get(f, dl, ARGS.no_download)
        safe_extract(
            z, raw if f["filename"] == "annotations.zip" else raw / f["filename"][:3]
        )
    ann = json.loads((raw / "annotations.json").read_text())
    (out / "images").mkdir(exist_ok=True)
    (out / "masks").mkdir(exist_ok=True)
    rows = []
    for lab in ann.values():
        for mk, mic in lab.items():
            if not mk.startswith("microscope") or mic["type"] != "SEM":
                continue
            for im in mic["data"].values():
                with h5py.File(raw / lab["name"] / im["name"], "r") as h:
                    a = np.asarray(h[list(h.keys())[0]])
                if a.dtype != np.uint8:
                    lo, hi = np.percentile(a, [0.5, 99.5])
                    a = np.clip((a - lo) / max(hi - lo, 1e-9) * 255, 0, 255).astype(
                        np.uint8
                    )
                m = np.zeros(a.shape, np.uint16)
                k = 0
                for key, p in im["particles"].items():
                    if key.startswith("particle_"):
                        rr, cc = polygon(
                            np.asarray(p["annotation"]["y"]),
                            np.asarray(p["annotation"]["x"]),
                            a.shape,
                        )
                        k += 1
                        m[rr, cc] = k
                sid = f"{lab['name']}_{os.path.splitext(im['name'])[0]}".replace(
                    " ", "_"
                )
                Image.fromarray(a).save(out / "images" / f"{sid}.png")
                Image.fromarray(m).save(out / "masks" / f"{sid}_mask.png")
                rows.append(
                    {
                        "scan_id": sid,
                        "lab": lab["name"],
                        "npsize": im["npsize"],
                        "pixel_size_nm": im["pixel_size"],
                        "n_particles": k,
                    }
                )
    with open(out / "metadata.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"nPSize SEM: {len(rows)} images")


def main() -> None:
    dl = Path(ARGS.downloads)
    dl.mkdir(parents=True, exist_ok=True)
    av = ROOT / "inputs" / "aversa"
    files = [get(f, dl, ARGS.no_download) for f in SRC["aversa"]["files"]]
    safe_extract(files[0], av)
    (av / "metadata.csv").write_bytes(files[1].read_bytes())
    print("Aversa:", sum(1 for _ in open(av / "metadata.csv")) - 1, "scans")
    prepare_npsize(dl)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--downloads", default=str(ROOT / "inputs" / "downloads"))
    ap.add_argument("--no-download", action="store_true")
    ARGS = ap.parse_args()
    main()
