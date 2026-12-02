"""R1-LIT-12: a retraction or correction notice is not read as the work itself.

Crossref registers a retraction notice as a work of its own, typed
``journal-article`` like the paper it retracts, with ``update-to`` naming
that paper. In the answer recorded on 2026-12-02 the Lancet's notice
10.1016/s0140-6736(10)60175-4 retracts Wakefield et al. 1998. Checked on its
own, the notice read as an ordinary, unretracted article:

* the ``verify_dois`` step card: "registered · 2010 · The Lancet · The
  Editors of The Lancet", and the summary line "0 retracted or withdrawn";
* ``science_search`` on Crossref: "journal article · 2010 · The Lancet ...";
* the literature skill's ``lr.verify_dois``: ``ok: True, retracted: False``
  and nothing else -- the notice a model cites when it copies the DOI from
  the retraction page.
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

from openai4s.host.literature import verify_dois
from openai4s.host.science import ScienceConnectorService
from openai4s.tools.literature import VerifyDoisTool
from tests.literature_recorded import CROSSREF_BATCH

pytestmark = pytest.mark.stubbed_backend

_NOTICE = "10.1016/s0140-6736(10)60175-4"
_PAPER = "10.1016/s0140-6736(97)11096-0"
_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"


def _fetch(url: str, **options):
    if url.startswith("https://api.crossref.org/works?filter="):
        return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
    raise AssertionError(f"unexpected request {url}")


def _notice_item() -> dict:
    items = CROSSREF_BATCH["message"]["items"]
    return copy.deepcopy(next(i for i in items if i["DOI"] == _NOTICE))


def test_verify_dois_says_a_notice_is_a_notice_and_for_which_work():
    result = verify_dois([_NOTICE], fetch=_fetch)
    row = result["results"][0]
    assert row["notice"] == "retraction"
    assert row["notice_for"] == [{"type": "retraction", "doi": _PAPER}]
    assert f"retraction notice for {_PAPER}" in row["snippet"]
    assert result["notices"] == 1

    table = VerifyDoisTool().render_observation(result)
    summary = table.splitlines()[0]
    assert "1 DOI(s) are notices" in summary
    assert f"(this is a retraction notice for {_PAPER})" in table


def test_the_retracted_paper_itself_is_unchanged():
    result = verify_dois([_PAPER], fetch=_fetch)
    row = result["results"][0]
    assert row["retraction"] == "retracted"
    assert "notice" not in row and "notice_for" not in row
    assert result["notices"] == 0
    assert "notices" not in VerifyDoisTool().render_observation(result).splitlines()[0]


def test_science_search_says_a_notice_is_a_notice():
    def fetch(url, fmt, timeout, max_chars):
        return json.dumps({"message": _notice_item()})

    result = ScienceConnectorService(fetch=fetch).search("crossref", _NOTICE, limit=1)
    record = result["results"][0]
    assert record["snippet"].startswith(f"retraction notice for {_PAPER}")
    assert record["attributes"]["notice_for"] == [{"type": "retraction", "doi": _PAPER}]


def test_the_skill_passes_the_notice_on():
    spec = importlib.util.spec_from_file_location("lr_r1_lit_12", _KERNEL)
    assert spec is not None and spec.loader is not None
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)

    class _Host:
        def verify_dois(self, dois):
            return verify_dois(dois, fetch=_fetch)

    lr.lr_sdk = lambda: _Host()
    entry = lr.verify_dois([_NOTICE])[_NOTICE]
    assert entry["ok"] is True
    assert entry["notice"] == "retraction"
    assert entry["notice_for"] == [{"type": "retraction", "doi": _PAPER}]
