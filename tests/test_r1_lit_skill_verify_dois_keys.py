"""R1-LIT-4: the literature skill's ``lr.verify_dois`` keys answers by the input.

``lr.verify_dois(dois)`` returns ``{doi: {...}}``. Its own per-DOI loop keyed
each answer by the DOI string it was given, so a caller reads
``out[doi]`` for every ``doi`` it passed. Since it delegates to the built-in
``verify_dois`` (H-68) it keyed each answer by the built-in's *normalized*
DOI instead: a ``https://doi.org/...`` link, a DOI with its parentheses
percent-encoded (the form SKILL.md tells the model to write in hrefs, and
that ``lr.extract_dois`` then pulls out of the draft) or one with a trailing
full stop came back under another key, and ``out[doi]`` raised ``KeyError``.
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

from openai4s.host.literature import verify_dois
from tests.literature_recorded import CROSSREF_BATCH, DOI_ORG_HEAD

pytestmark = pytest.mark.stubbed_backend

_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"


def _fetch(url: str, **options):
    if options.get("method") == "HEAD":
        answer = DOI_ORG_HEAD.get(url.removeprefix("https://doi.org/"))
        answer = answer or {"status": 404, "location": ""}
        return {"url": url, **answer, "exists": answer["status"] < 400}
    if url.startswith("https://api.crossref.org/works?filter="):
        return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
    raise AssertionError(f"unexpected request {url}")


class _Host:
    def verify_dois(self, dois):
        return verify_dois(dois, fetch=_fetch)


def _skill():
    spec = importlib.util.spec_from_file_location("lr_r1_lit", _KERNEL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.lr_sdk = lambda: _Host()
    return module


def test_every_answer_is_under_the_doi_the_caller_gave():
    lr = _skill()
    given = [
        "https://doi.org/10.1038/nature14539",
        "10.1016/S0140-6736%2897%2911096-0",
        "10.9999/made.up.doi.12345.",
    ]
    out = lr.verify_dois(given)
    assert sorted(out) == sorted(given)
    assert out[given[0]]["ok"] is True
    assert out[given[1]]["ok"] is True and out[given[1]]["retracted"] is True
    assert out[given[2]]["ok"] is False


def test_the_extracted_hrefs_of_a_draft_can_be_looked_up():
    lr = _skill()
    draft = (
        "MMR and autism ([Wakefield 1998](https://doi.org/10.1016/"
        "S0140-6736%2897%2911096-0)) was retracted."
    )
    dois = lr.extract_dois(draft)
    out = lr.verify_dois(dois)
    assert [out[d]["retraction"] for d in dois] == ["retracted"]
