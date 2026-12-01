"""Which built-in science sources the agent is offered.

PubMed, ClinVar and ClinicalTrials.gov on by default (G-116)
------------------------------------------------------------
The three sources arrived behind ``OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS``,
default off, so a literature task had no PubMed and the agent hand-built
E-utilities URLs thirty-odd times instead. They are offered by default now.
The variable still turns them off: set it to ``0`` (or ``false``/``no``/
``off``). Set to ``1`` it keeps its Stage 10 meaning as well -- a successful
search is recorded on a versioned Artifact -- which stays opt-in and is read
from ``Config.roadmap_features`` as before. The sources keep using the shared
Web fetch path, so the network switch, the egress allowlist (NCBI and
ClinicalTrials.gov sit in its built-in categories), SSRF checks, size caps and
timeouts apply unchanged.
"""

from __future__ import annotations

import os
from typing import Mapping

#: The variable that can still turn the three sources off.
SOURCES_ENV = "OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS"

#: The sources this switch governs, in catalog order.
EXTRA_SOURCE_IDS = ("clinvar", "pubmed", "clinicaltrials")


def extra_sources_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """True unless ``OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS`` says off.

    Unset or blank means on. An unknown spelling is refused, as the roadmap
    flags refuse one, rather than silently choosing either branch.
    """

    from openai4s.config import _STRICT_FALSE_VALUES, _STRICT_TRUE_VALUES

    env = os.environ if environ is None else environ
    raw = env.get(SOURCES_ENV)
    if raw is None or not raw.strip():
        return True
    value = raw.strip().lower()
    if value in _STRICT_FALSE_VALUES:
        return False
    if value in _STRICT_TRUE_VALUES:
        return True
    choices = ", ".join(sorted(_STRICT_TRUE_VALUES | _STRICT_FALSE_VALUES))
    raise ValueError(f"invalid {SOURCES_ENV}: expected one of {choices}")


__all__ = ["EXTRA_SOURCE_IDS", "SOURCES_ENV", "extra_sources_enabled"]
