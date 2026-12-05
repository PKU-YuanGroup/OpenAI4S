"""R1-LIT-16: a real DOI attached to another paper is a mismatch, not "verified".

``verify_dois`` checked that a DOI is registered, never that it is the paper
the reference names. A fabricated reference that borrows a real DOI -- the
commonest form, e.g. "Schmidhuber J. Deep learning in neural networks: an
overview. 2015" with LeCun et al.'s 10.1038/nature14539 -- read "registered"
with Crossref's own title in the row and nothing else, so the reference
passed.

A caller (``host.verify_dois`` in a cell, the literature skill) may now give
a reference's title, first author and year next to its DOI; they are
compared with the Crossref record and a disagreement is its own status,
``citation: "mismatch"``, naming the fields and the record's values. The
comparison is deterministic and tolerant of case, punctuation, diacritics,
HTML, a "RETRACTED:" prefix, a dropped or added subtitle, and truncation.
Callers that give only DOIs get exactly the result they got before.
"""

from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest

from openai4s.host.literature import author_matches, title_matches, verify_dois
from openai4s.tools.literature import VerifyDoisTool
from tests.literature_recorded import CROSSREF_BATCH

pytestmark = pytest.mark.stubbed_backend

_LECUN = "10.1038/nature14539"
_WAKEFIELD = "10.1016/s0140-6736(97)11096-0"
_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"


def _fetch(url: str, **options):
    if url.startswith("https://api.crossref.org/works?filter="):
        return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
    raise AssertionError(f"unexpected request {url}")


# Near misses that are the same work: tolerated.
@pytest.mark.parametrize(
    "cited, record",
    [
        ("Deep Learning.", "Deep learning"),
        ("Autism: a review", "RETRACTED ARTICLE: Autism: a review"),
        # A short main title cited without its subtitle.
        ("Deep learning", "Deep learning — methods and applications"),
        # A spelling variant (Dice 0.86).
        (
            "Tumour suppressor genes in colorectal cancer development",
            "Tumor suppressor genes in colorectal cancer development",
        ),
        (
            "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and "
            "pervasive developmental disorder in children",
            "RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific "
            "colitis, and pervasive developmental disorder in children",
        ),
        (
            "Mastering the game of Go with deep neural networks…",
            "Mastering the game of Go with deep neural networks and tree search",
        ),
        (
            "Mastering the game of Go with deep neural netw...",
            "Mastering the game of Go with deep neural networks and tree search",
        ),
        (
            "Schrodinger's cat and the <i>E. coli</i> genome",
            "Schrödinger’s cat and the E. coli genome",
        ),
        (
            "Highly accurate protein structure prediction with AlphaFold",
            "Highly accurate protein structure prediction with AlphaFold: a method",
        ),
    ],
)
def test_a_near_miss_of_the_same_title_matches(cited, record):
    assert title_matches(cited, record)


# Near misses that are other works: flagged.
@pytest.mark.parametrize(
    "cited, record",
    [
        ("Deep learning in neural networks: an overview", "Deep learning"),
        (
            "Molecular structure of deoxypentose nucleic acids",
            "Molecular Structure of Nucleic Acids: A Structure for Deoxyribose "
            "Nucleic Acid",
        ),
        (
            "Initial sequencing and analysis of the human genome",
            "The sequence of the human genome",
        ),
        # Same journal, first author and a year apart: only the title tells.
        (
            "Mastering the game of Go without human knowledge",
            "Mastering the game of Go with deep neural networks and tree search",
        ),
        # 86% of the words shared, but another part of the series.
        ("Theory of mind in children. Part I", "Theory of mind in children. Part II"),
    ],
)
def test_a_near_miss_of_another_title_does_not_match(cited, record):
    assert not title_matches(cited, record)


@pytest.mark.parametrize(
    "cited, family, same",
    [
        ("LeCun Y", "LeCun", True),
        ("Y. Le Cun et al.", "LeCun", True),
        ("Walker-Smith, J. A.", "Walker-Smith", True),
        ("Schmidhuber J", "LeCun", False),
        ("Lindqvist", "Li", False),
    ],
)
def test_the_first_author_is_compared_by_family_name(cited, family, same):
    assert author_matches(cited, family) is same


def test_a_real_doi_on_another_paper_is_a_mismatch_with_the_record_title():
    result = verify_dois(
        [
            {
                "doi": _LECUN,
                "title": "Deep learning in neural networks: an overview",
                "first_author": "Schmidhuber J",
                "year": 2015,
            }
        ],
        fetch=_fetch,
    )
    row = result["results"][0]
    assert row["registered"] is True  # the DOI exists ...
    assert row["citation"] == "mismatch"  # ... but names another work
    assert [m["field"] for m in row["citation_mismatch"]] == ["title", "first_author"]
    assert row["title"] == "Deep learning"  # the record's, to correct with
    assert row["citation_mismatch"][0]["record"] == "Deep learning"
    assert "MISMATCH" in row["snippet"]
    assert result["mismatched"] == 1

    table = VerifyDoisTool().render_observation(result)
    assert "| MISMATCH |" in table
    assert "1 not matching the reference given" in table.splitlines()[0]


def test_a_matching_reference_and_its_tolerated_year():
    result = verify_dois(
        [
            {
                "doi": _WAKEFIELD,
                "title": "Ileal lymphoid nodular hyperplasia, non-specific "
                "colitis and pervasive developmental disorder in children.",
                "first_author": "Wakefield AJ",
                "year": "1997",  # print 1998, a year either side is allowed
            },
            {"doi": _LECUN, "title": "Deep learning", "year": 2016},
        ],
        fetch=_fetch,
    )
    wakefield, lecun = result["results"]
    assert wakefield["citation"] == "matches"
    assert wakefield["retraction"] == "retracted"
    assert lecun["citation"] == "matches"
    assert result["mismatched"] == 0


def test_dois_alone_get_exactly_the_result_they_got_before():
    plain = verify_dois([_LECUN, _WAKEFIELD], fetch=_fetch)
    assert "mismatched" not in plain
    for row in plain["results"]:
        assert not {"citation", "citation_mismatch", "cited"} & set(row)
    table = VerifyDoisTool().render_observation(plain)
    assert "MISMATCH" not in table and "not matching the reference" not in table


def test_a_cells_reference_reaches_the_host_through_the_dispatcher(
    tmp_path, monkeypatch
):
    # host.verify_dois in a cell: SDK -> wire -> HostDispatcher -> the tool.
    from openai4s.config import Config, LLMConfig
    from openai4s.host_dispatch import HostDispatcher
    from openai4s.sdk.host import _Host

    monkeypatch.setattr(
        HostDispatcher, "_fetch_web", lambda self, url, **options: _fetch(url)
    )
    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    dispatcher = HostDispatcher(cfg=cfg, frame_id=None)
    result = _Host(dispatcher).verify_dois(
        {
            "doi": _LECUN,
            "title": "Deep learning",
            "first_author": "Hinton G",
            "year": 2015,
        }
    )
    row = result["results"][0]
    assert row["citation"] == "mismatch"
    assert row["citation_mismatch"] == [
        {"field": "first_author", "cited": "Hinton G", "record": "LeCun"}
    ]


def test_the_skill_passes_a_reference_through():
    spec = importlib.util.spec_from_file_location("lr_r1_lit_16", _KERNEL)
    assert spec is not None and spec.loader is not None
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)

    class _Host:
        def verify_dois(self, dois):
            return verify_dois(dois, fetch=_fetch)

    lr.lr_sdk = lambda: _Host()
    out = lr.verify_dois(
        [{"doi": _LECUN, "title": "Deep learning in neural networks: an overview"}]
    )
    entry = out[_LECUN]
    assert entry["ok"] is True and entry["citation"] == "mismatch"
    assert entry["citation_mismatch"][0]["record"] == "Deep learning"
