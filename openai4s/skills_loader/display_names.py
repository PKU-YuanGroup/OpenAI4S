"""The name a person reads for a Skill (G-122).

A Skill's id is its key everywhere -- the loader, `load_skill`, the `/`
picker's insertion, the enable switch -- and it stays that way. The catalog
showed only that id, so the Skills page read `admet_genetic`, `audit-dataset`,
`did-analysis`: underscores and hyphens mixed, acronyms in lower case.

The display name is the frontmatter ``title`` (or ``display_name``) when a
Skill declares one, otherwise one derived from the id: separators become
spaces, the first word is capitalised, and the words a table below knows
(acronyms and tool names with their own spelling) keep that spelling. The id
is still shown beside it, so nothing is hidden by the rewording.
"""

from __future__ import annotations

import re

#: Words with a spelling of their own, keyed by their lower-case id token.
_WORDS: dict[str, str] = {
    "admet": "ADMET",
    "alphafold2": "AlphaFold2",
    "bioprobench": "BioProBench",
    "chai1": "Chai-1",
    "datapro": "DataPro",
    "did": "DiD",
    "diffdock": "DiffDock",
    "esm2": "ESM2",
    "esmfold2": "ESMFold2",
    "evo2": "Evo 2",
    "fair": "FAIR",
    "gpu": "GPU",
    "ligandmpnn": "LigandMPNN",
    "mcp": "MCP",
    "ml": "ML",
    "nvidia": "NVIDIA",
    "openfold3": "OpenFold3",
    "pdf": "PDF",
    "proteinmpnn": "ProteinMPNN",
    "rfdiffusion": "RFdiffusion",
    "rna": "RNA",
    "sar": "SAR",
    "scgpt": "scGPT",
    "scvi": "scVI",
    "solublempnn": "SolubleMPNN",
    "ssh": "SSH",
    "volcengine": "Volcengine",
}

#: Words spelled differently only where they open the name: ``is-...`` is
#: Information Systems, while a later "is" is the English word.
_LEADING_WORDS: dict[str, str] = {"is": "IS"}

_SEPARATORS = re.compile(r"[\s_\-]+")

#: A declared title is one line of reasonable length; anything else is ignored.
MAX_TITLE_CHARS = 80


def declared_title(meta: dict) -> str:
    """The frontmatter title a Skill declares, or ``""``."""

    for key in ("title", "display_name", "displayname"):
        value = " ".join(str(meta.get(key) or "").split())
        if value and len(value) <= MAX_TITLE_CHARS:
            return value
    return ""


def derived_name(skill_id: str) -> str:
    """A readable name made from an id: ``did-analysis`` -> ``DiD analysis``."""

    words = [word for word in _SEPARATORS.split(str(skill_id or "")) if word]
    if not words:
        return str(skill_id or "")
    shown: list[str] = []
    for index, word in enumerate(words):
        key = word.lower()
        if index == 0 and key in _LEADING_WORDS:
            shown.append(_LEADING_WORDS[key])
        elif key in _WORDS:
            shown.append(_WORDS[key])
        elif word != key:
            shown.append(word)  # the author's own capitals stand
        elif index == 0:
            shown.append(word[:1].upper() + word[1:])
        else:
            shown.append(word)
    return " ".join(shown)


def display_name(skill_id: str, title: str = "") -> str:
    """The declared title when there is one, else the derived name."""

    return title or derived_name(skill_id)


__all__ = ["MAX_TITLE_CHARS", "declared_title", "derived_name", "display_name"]
