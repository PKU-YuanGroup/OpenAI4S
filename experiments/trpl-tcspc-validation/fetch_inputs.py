"""Fetch the Oxford TCSPC set (Zenodo 14231027, CC BY 4.0) and extract only the files the experiment reads.

This is the only step that touches the network; the analysis runs offline. The zip (288 MB) is checked against the
MD5 published by Zenodo, and archive members that would escape inputs/oxford/ are rejected. The optional Bath 715
TRPL file (see inputs/sources.json) must be downloaded by hand into inputs/downloads/.
Usage: python fetch_inputs.py [--downloads DIR] [--no-download]
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCES = json.loads((ROOT / "inputs" / "sources.json").read_text())
KEEP = [
    "TRPL_Data/Seo_*.dat",
    "TRPL_Data/Seo_*_fit-values_ode.txt",
    "TRPL_Data/Seo_FAPI_nuts.csv",
]


def md5(p: Path) -> str:
    h = hashlib.md5()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--downloads", default=str(ROOT / "inputs" / "downloads"))
    ap.add_argument("--no-download", action="store_true")
    a = ap.parse_args()
    dl = Path(a.downloads)
    dl.mkdir(parents=True, exist_ok=True)
    f = SOURCES["files"][0]
    p = dl / f["filename"]
    if not p.exists():
        if a.no_download:
            raise SystemExit(f"missing {p}; download {f['url']}")
        print(f"downloading {f['url']} ({f['size'] / 1e6:.0f} MB)")
        part = p.with_name(p.name + ".part")
        urllib.request.urlretrieve(f["url"], part)
        part.replace(p)  # an interrupted download must not look like the finished file
    if md5(p) != f["md5"]:
        raise SystemExit(
            f"MD5 mismatch for {p}: not the archived Zenodo file; delete it and run again"
        )
    dest = (ROOT / "inputs" / "oxford").resolve()
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    with zipfile.ZipFile(p) as z:
        for m in z.namelist():
            if not any(fnmatch.fnmatch(m, k) for k in KEEP):
                continue
            out = (dest / Path(m).name).resolve()
            if dest not in out.parents:
                raise SystemExit(f"unsafe member {m}")
            out.write_bytes(z.read(m))
            n += 1
    print(f"extracted {n} files to {dest}")
    bath = dl / SOURCES["optional_manual"][0]["filename"]
    print(
        "Bath 715 TRPL:",
        "present" if bath.exists() else "absent (optional; see inputs/sources.json)",
    )


if __name__ == "__main__":
    main()
