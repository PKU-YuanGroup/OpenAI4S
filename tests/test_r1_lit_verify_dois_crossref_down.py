"""R1-LIT-2: a Crossref outage is not read as "not a Crossref record".

When the Crossref batch request fails (a 503, a 429, a time-out),
``verify_dois`` asks doi.org about each DOI instead. A registered DOI then
came back with the note "registered ... but not with Crossref, so no title or
retraction record was read; DataCite, mEDRA and others hold such DOIs" and
the column "not checked (not a Crossref record)", while the Crossref error
sat in a ``crossref_error`` field the model's table never showed; the
summary line said "0 retracted or withdrawn". A Crossref DOI -- possibly a
retracted one -- read as a non-Crossref DOI with nothing to check.
"""

from __future__ import annotations

import pytest

from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import DOI_ORG_HEAD, not_found

pytestmark = pytest.mark.stubbed_backend

_CROSSREF_DOI = "10.1038/nature14539"


class _Runtime:
    """The Host fetch port: Crossref down, doi.org answering as recorded."""

    def __init__(self, *, crossref_ok: bool) -> None:
        self.crossref_ok = crossref_ok

    def fetch_web(self, url: str, **options):
        if options.get("method") == "HEAD":
            answer = DOI_ORG_HEAD[url.removeprefix("https://doi.org/")]
            return {"url": url, **answer, "exists": answer["status"] < 400}
        if url.startswith("https://api.crossref.org/works?filter="):
            if self.crossref_ok:
                # Crossref answered and holds none of the DOIs asked about.
                return {"url": url, "json": {"message": {"items": []}}}
            raise RuntimeError("HTTP Error 503: Service Unavailable")
        if url.startswith("https://api.datacite.org/dois/"):
            # R1-LIT-21: DataCite does not hold a Crossref DOI.
            raise not_found(url)
        raise AssertionError(f"unexpected request {url}")


def _verify(runtime: _Runtime) -> tuple[dict, str]:
    tool = get_tool("verify_dois")
    assert tool is not None
    result = tool.execute(runtime, {"dois": [_CROSSREF_DOI]})
    return result, format_tool_result(tool, result)


def test_a_failed_crossref_request_says_the_record_was_not_read():
    result, text = _verify(_Runtime(crossref_ok=False))
    row = result["results"][0]
    assert row["registered"] is True and row["retraction"] == "unknown"
    assert row["registry"] is None  # not "other": Crossref was never answered
    assert "not with Crossref" not in row["note"]
    assert "503" in row["note"]
    # The table the model reads says why the status is missing.
    assert "not a Crossref record" not in text
    assert "not checked (Crossref could not be read)" in text
    assert "HTTP Error 503" in text
    assert "retraction status of 1 registered DOI(s) was not read" in text


def test_a_doi_crossref_does_not_hold_still_reads_as_another_agencys():
    result, text = _verify(_Runtime(crossref_ok=True))
    row = result["results"][0]
    assert row["registry"] == "other" and "crossref_error" not in row
    assert "datacite_error" not in row  # DataCite's 404: it does not hold it
    assert "not checked (not a Crossref record)" in text
