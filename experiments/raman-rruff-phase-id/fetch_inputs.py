"""Prepare the RRUFF Raman input. This is the only step that touches a file obtained from outside; analysis runs offline.

Download excellent_unoriented.zip (URL in inputs/sources.json) into inputs/downloads/ by hand or with
    curl -L --create-dirs -o inputs/downloads/excellent_unoriented.zip https://www.rruff.net/zipped_data_files/raman/excellent_unoriented.zip
This script checks its SHA-256 against the release used for the archived results. RRUFF updates the zip, so a mismatch
means a different database release: results can still be produced, but they are not comparable.
It then extracts the members into inputs/rruff/excellent_unoriented/ and rejects any member that would escape it.
Data: RRUFF project (Lafuente et al. 2015). Check the RRUFF terms of use before redistributing.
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
    for f in SOURCES["files"]:
        p = Path(a.downloads) / f["filename"]
        if not p.exists():
            raise SystemExit(f"missing {p}: download {f['url']} (see docstring)")
        got = sha(p)
        if got != f["sha256"]:
            msg = f"{p.name}: sha256 {got} differs from the archived release {f['sha256']}"
            if not a.allow_mismatch:
                raise SystemExit(
                    msg + " (use --allow-mismatch to continue with a different release)"
                )
            print("WARNING", msg)
        dest = ROOT / "inputs" / "rruff" / f["extract_to"]
        if dest.exists() and any(dest.iterdir()):
            raise SystemExit(
                f"{dest} is not empty: delete it first, so that two releases are never mixed"
            )
        dest.mkdir(parents=True, exist_ok=True)
        root = os.path.realpath(dest)
        with zipfile.ZipFile(p) as z:
            for n in z.namelist():
                if not os.path.realpath(os.path.join(dest, n)).startswith(
                    root + os.sep
                ):
                    raise SystemExit(f"unsafe archive member {n}")
            z.extractall(dest)
        print(f"{p.name}: ok, extracted to {dest}")


if __name__ == "__main__":
    main()
