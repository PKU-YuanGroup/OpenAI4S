"""G-20: a missing R package is answered with what the managed R environment has.

The owner's rule stays: there is no R package installer in a session. What
changed is the answer. "R packages cannot be installed from a session: run
`openai4s setup`" now says which package is missing, whether the managed `r`
environment ships it, and how to build that environment (Settings → Compute,
G-25) -- and `envs/r.yml` carries what common analyses need, so that answer is
"yes" for survival curves, mixed models and tidy output.

The server (`environments.managed_r_packages`) and the Notebook
(`frontend/src/features/notebook/managedR.ts`) each hold the set; this file
fails when they drift.
"""

from __future__ import annotations

import re
from pathlib import Path

from openai4s.kernel import environments as E
from openai4s.kernel.readiness import load_standard_profile_requirements

MANAGED_R_TS = (
    Path(__file__).resolve().parents[1]
    / "frontend"
    / "src"
    / "features"
    / "notebook"
    / "managedR.ts"
)


def test_the_managed_r_spec_carries_what_common_analyses_need():
    required = set(load_standard_profile_requirements()["r"])
    for package in (
        "r-survival",
        "r-survminer",
        "r-lme4",
        "r-broom",
        "r-data-table",
        "r-tidyverse",
        "r-ggplot2",
    ):
        assert package in required, package


def test_the_managed_r_set_covers_the_spec_and_the_tidyverse():
    packages = E.managed_r_packages()
    for name in ("survival", "survminer", "lme4", "broom", "dplyr", "tidyr", "readr"):
        assert E.managed_r_provides(name), name
    assert E.managed_r_provides("data.table")  # R spelling of r-data.table
    assert not E.managed_r_provides("Seurat")
    assert "base" not in packages and "r-base" not in packages


def test_the_notebook_holds_the_same_set_as_the_server():
    source = MANAGED_R_TS.read_text(encoding="utf-8")
    block = source.split("MANAGED_R_PACKAGES", 1)[1].split("];", 1)[0]
    listed = set(re.findall(r'"([^"]+)"', block))
    assert listed, "the extraction matched nothing; the comparison would be vacuous"
    assert listed == set(E.managed_r_packages())
