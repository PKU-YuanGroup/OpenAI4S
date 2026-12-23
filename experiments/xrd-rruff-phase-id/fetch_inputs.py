"""Prepare the RRUFF powder XRD inputs. This is the only step that touches files obtained from outside; analysis runs offline.

RRUFF serves its bulk zips behind a browser check, so they cannot be fetched by script. Download these files by hand
into inputs/downloads/:
  https://rruff.info/zipped_data_files/powder/DIF.zip
  https://rruff.info/zipped_data_files/powder/XY_RAW.zip
  https://rruff.info/zipped_data_files/powder/XY_Processed.zip   (not used by the analysis; optional)
This script checks their SHA-256 against the versions used for the archived results. RRUFF updates the zips, so a
mismatch means a different database release: the results can still be produced, but they are not comparable.
It then extracts DIF/ and XY_RAW/ into inputs/rruff/ and rejects any archive member that would escape that directory.
Data: RRUFF project (Lafuente et al. 2015, doi:10.1515/9783110417104-003). Check the RRUFF terms of use before redistributing.
Usage: python fetch_inputs.py [--downloads DIR] [--allow-mismatch]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCES = json.loads((ROOT / "inputs" / "sources.json").read_text())


def sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--downloads", default=str(ROOT / "inputs" / "downloads"))
    ap.add_argument("--allow-mismatch", action="store_true")
    a = ap.parse_args()
    dest = ROOT / "inputs" / "rruff"
    for f in SOURCES["files"]:
        p = Path(a.downloads) / f["filename"]
        if not p.exists():
            if not f["extract"]:
                continue
            raise SystemExit(
                f"missing {p}: download {f['url']} by hand (see docstring)"
            )
        got = sha(p)
        if got != f["sha256"]:
            msg = f"{p.name}: sha256 {got} differs from the archived release {f['sha256']}"
            if not a.allow_mismatch:
                raise SystemExit(
                    msg + " (use --allow-mismatch to continue with a different release)"
                )
            print("WARNING", msg)
        if not f["extract"]:
            continue
        if (dest / f["extract_to"]).exists():
            raise SystemExit(
                f"{dest / f['extract_to']} already exists: delete it first, so that two releases are never mixed"
            )
        root = os.path.realpath(dest)
        with zipfile.ZipFile(p) as z:
            for n in z.namelist():
                t = os.path.realpath(os.path.join(dest, f["extract_to"], n))
                if not t.startswith(root + os.sep):
                    raise SystemExit(f"unsafe archive member {n}")
            z.extractall(dest / f["extract_to"])
        print(f"{p.name}: ok, extracted to {dest / f['extract_to']}")


if __name__ == "__main__":
    main()
