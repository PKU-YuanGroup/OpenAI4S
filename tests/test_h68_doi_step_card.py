"""H-68: the "Checking N DOIs" step card names every DOI and its status.

The built-in DOI check returned everything to the model, but its step card
is the generic result list (title, link, one line) and the rows carried
neither a link nor a line: a registered DOI showed its title only, and a DOI
nobody registered -- the row the check exists to show -- was blank. Seen in a
real run on the integration branch with a made-up DOI among three.
"""

from __future__ import annotations

import pytest

from openai4s import host_dispatch
from openai4s.tools.registry import get_tool
from tests.test_h70_verify_dois import _MADE_UP, _WAKEFIELD, _Recorded

pytestmark = pytest.mark.stubbed_backend


def _card(dois):
    tool = get_tool("verify_dois")
    result = tool.execute(_Recorded(), {"dois": dois})
    output, summary = host_dispatch._step_end("verify_dois", "search", result, True)
    return result, output["results"], summary


def test_every_row_of_the_card_names_its_doi_and_says_what_was_found():
    result, rows, summary = _card(
        [_WAKEFIELD, "10.1038/nature14539", _MADE_UP, "not a doi"]
    )
    # R2-6: the card lists what needs a look first; the result keeps the
    # order asked.
    made_up, junk, wakefield, nature = rows

    assert nature["title"] == "Deep learning"
    assert nature["url"] == "https://doi.org/10.1038/nature14539"
    assert nature["snippet"].startswith("registered · 2015 · Nature")
    assert wakefield["snippet"].startswith("registered · 1998 · The Lancet")
    assert wakefield["snippet"].endswith("· retracted")

    # The made-up DOI is no longer a blank row.
    assert made_up["url"] == "https://doi.org/" + _MADE_UP
    assert made_up["title"] == made_up["url"]
    assert made_up["snippet"] == "not registered · " + _MADE_UP
    # Text that is not a DOI gets no link, and still says what it was.
    assert junk["url"] == "" and junk["snippet"] == "could not be checked · not a doi"

    assert summary.startswith("4 results")
    # The rows the model and a Cell read keep their fields.
    assert [r["doi"] for r in result["results"]][2] == _MADE_UP
    assert result["results"][2]["registered"] is False
