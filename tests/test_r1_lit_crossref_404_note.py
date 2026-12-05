"""R1-LIT-26: science_search's "Crossref holds no record" note names DataCite.

When ``science_search`` on Crossref asks for one exact DOI and Crossref
answers 404, the note sent the model on with "verify_dois asks doi.org".
Since R1-LIT-21 ``verify_dois`` first reads the DOI's DataCite record (its
title, creators and year), which is what makes a reference to a dataset,
software or an arXiv paper comparable; doi.org answers only whether the DOI
is registered. The note now says both.
"""

from __future__ import annotations

import json
import re
import urllib.error

import pytest

from openai4s.host.science import ScienceConnectorService

pytestmark = pytest.mark.stubbed_backend


def _hosts(text: str) -> set[str]:
    """The host names a text lists, each an exact token (not a substring)."""
    return set(re.findall(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", text))


_DOI = "10.5281/zenodo.3242074"  # a DataCite DOI: Crossref has no record


def test_the_note_says_verify_dois_reads_datacite_then_doi_org():
    asked: list[str] = []

    def fetch(url, fmt, timeout, max_chars):
        asked.append(url)
        if url == f"https://api.crossref.org/works/{_DOI}":
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]
        raise AssertionError(f"unexpected request {url}")

    service = ScienceConnectorService(
        fetch=fetch, extra_sources=True, disabled=frozenset()
    )
    result = service.search("crossref", _DOI)
    assert asked == [f"https://api.crossref.org/works/{_DOI}"]
    assert result["results"] == []
    note = result["note"]
    assert f"Crossref holds no record of DOI {_DOI} (HTTP 404)" in note
    assert "verify_dois reads its DataCite record" in note
    assert {"doi.org"} <= _hosts(note)
    json.dumps(result)
