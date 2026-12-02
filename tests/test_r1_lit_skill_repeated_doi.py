"""R1-LIT-19: a DOI two references share keeps the mismatch in `lr.verify_dois`.

`lr.verify_dois` answers `{doi: entry}`, so two references that cite one DOI
share a key and the later one replaced the earlier. In a pasted list the
commonest fabricated reference borrows a DOI that the list also cites for
its real paper; when the real one came later, its "matches" erased the
borrowed one's MISMATCH. The mismatch now stands and the entry counts how
many references cited the DOI (`cited_times`).
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

from openai4s.host.literature import verify_dois as host_verify_dois
from tests.literature_recorded import CROSSREF_BATCH, not_found

pytestmark = pytest.mark.stubbed_backend

_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"
_LECUN = "10.1038/nature14539"


def _lr(calls: list[str] | None = None):
    spec = importlib.util.spec_from_file_location("lr_r1_lit_19", _KERNEL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def fetch(url: str, **options):
        if calls is not None:
            calls.append(url)
        if url.startswith("https://api.crossref.org/works?filter="):
            return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
        if url.startswith("https://api.datacite.org/dois/"):
            raise not_found(url)  # DataCite holds none of the recorded DOIs
        raise AssertionError(f"unexpected request {url}")

    class _Host:
        def verify_dois(self, dois):
            return host_verify_dois(dois, fetch=fetch)

    module.lr_sdk = lambda: _Host()
    return module


BORROWED = {
    "doi": _LECUN,
    "title": "Deep learning in neural networks: an overview",
    "first_author": "Schmidhuber J",
    "year": 2015,
}
REAL = {
    "doi": _LECUN,
    "title": "Deep learning",
    "first_author": "LeCun Y",
    "year": 2015,
}


@pytest.mark.parametrize("order", [[BORROWED, REAL], [REAL, BORROWED]])
def test_a_later_match_does_not_hide_a_mismatch(order):
    calls: list[str] = []
    entry = _lr(calls).verify_dois(order)[_LECUN]
    # Crossref holds the DOI: one request, nothing for DataCite or doi.org.
    assert len(calls) == 1 and calls[0].startswith("https://api.crossref.org/")
    assert entry["citation"] == "mismatch"
    assert entry["citation_mismatch"][0]["cited"] == BORROWED["title"]
    assert entry["cited_times"] == 2


def test_a_doi_cited_once_has_no_count():
    entry = _lr().verify_dois([REAL])[_LECUN]
    assert entry["citation"] == "matches" and "cited_times" not in entry
    assert "cited_times" not in _lr().verify_dois([_LECUN])[_LECUN]
