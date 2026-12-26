"""Property tests for what a science connector keeps of an upstream answer,
one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
record builders are driven with upstream rows directly; nothing is fetched.

| bug class | property | fixes |
|-----------|----------|-------|
| a link is judged by how its text begins, not by what a fetch will parse | `test_a_geo_files_link_is_kept_only_as_the_https_url_a_fetch_will_read` | 1fb531325, 1428b911c |
| a value outside its domain is published, or missing evidence becomes zero | `test_a_string_confidence_is_published_as_given_in_zero_to_one_or_refused` | b59ed0769 |
| a search NCBI ran without some of its terms reads as a search of them all | `test_an_ncbi_search_names_every_term_it_searched_without_each_time` | 06d93382f, 28cc2c517 |

The last property answers the searches with a stub of NCBI's E-utilities.
"""

from __future__ import annotations

import itertools
import json
import math
import urllib.parse

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host import science_more, stage10_science
from openai4s.host.science import ScienceConnectorError, _string_score

# ---------------------------------------------------------------------------
# a GEO files link is kept only as the https URL a fetch will read
# ---------------------------------------------------------------------------

_no_space = st.characters(
    blacklist_categories=("Cs", "Zs", "Zl", "Zp"),
    blacklist_characters="\t\n\r\x0b\x0c\x1c\x1d\x1e\x1f\x85",
)
_links = st.one_of(
    st.builds(
        lambda lead, scheme, host, path: lead + scheme + "://" + host + path,
        st.sampled_from(["", "\x01", "\x08", "\x00\x02"]),
        st.sampled_from(
            ["https", "HTTPS", "Https", "ftp", "FTP", "http", "javascript", "file"]
        ),
        st.sampled_from(
            [
                "ftp.ncbi.nlm.nih.gov",
                "FTP.NCBI.NLM.NIH.GOV",
                "evil.example",
                "",
                "a@b",
                "[::1]",
                "[",
            ]
        ),
        st.sampled_from(
            ["", "/geo/series/GSE1nnn/GSE1/", "/x?y=1#z", "//double", "/%2e%2e/"]
        ),
    ),
    st.text(alphabet=_no_space, max_size=40),
)


def _kept(link: str) -> str:
    record = science_more._geo_record({"accession": "GSE1", "ftplink": link})
    assert record is not None
    return str(record["attributes"].get("files_url") or "")


@given(link=_links)
@example(link="\x01https://ftp.ncbi.nlm.nih.gov/geo/")
@example(link="HTTPS://evil.example/x")
@example(link="https:///geo/")
def test_a_geo_files_link_is_kept_only_as_the_https_url_a_fetch_will_read(link):
    """A GEO record keeps its files link only as an https URL with a host --
    GEO's own ftp tree rewritten to https -- written in the form a fetch
    parses, so what is kept begins with `https://`, names the host the link
    named, and reads the same when it is judged again; any other link is
    dropped.

    Generalises: 1fb531325, 1428b911c.
    """
    kept = _kept(link)
    try:
        parsed = urllib.parse.urlsplit(link)
    except ValueError:
        assert kept == ""
        return
    wanted = bool(parsed.netloc) and (
        parsed.scheme == "https"
        or (parsed.scheme == "ftp" and parsed.netloc == "ftp.ncbi.nlm.nih.gov")
    )
    assert bool(kept) == wanted, (link, kept)
    if kept:
        again = urllib.parse.urlsplit(kept)
        assert kept.startswith("https://"), kept
        assert again.scheme == "https" and again.netloc == parsed.netloc
        assert _kept(kept) == kept


# ---------------------------------------------------------------------------
# a STRING confidence is published as given, in [0, 1], or refused
# ---------------------------------------------------------------------------

_scores = st.one_of(
    st.none(),
    st.just(""),
    st.booleans(),
    st.integers(-3, 3),
    st.floats(allow_nan=True, allow_infinity=True),
    st.floats(min_value=0, max_value=1),
    st.floats(min_value=0, max_value=1).map(repr),
    st.sampled_from(
        ["0.5", " 0.75 ", "1", "1e0", "nan", "inf", "-0.1", "1.0001", "high", "0,5"]
    ),
    st.just([0.5]),
)


@given(value=_scores)
@example(value=float("nan"))
@example(value=1.7)
@example(value=True)
def test_a_string_confidence_is_published_as_given_in_zero_to_one_or_refused(value):
    """A STRING confidence score is published as the number STRING sent,
    finite and within [0, 1] and so strict JSON, or as absent when STRING
    sent none; anything else -- a boolean, NaN, an infinity, a number out of
    range, text that is no number -- refuses the response rather than being
    published, clamped or read as zero.

    Generalises: b59ed0769.
    """
    try:
        score = _string_score({"score": value}, "score")
    except ScienceConnectorError:
        refused = True
        score = None
    else:
        refused = False

    try:
        number = (
            float(value)
            if not isinstance(value, (bool, list)) and value is not None
            else None
        )
    except ValueError:
        number = None
    in_domain = number is not None and math.isfinite(number) and 0 <= number <= 1

    if value in (None, ""):
        assert not refused and score is None
    elif in_domain:
        assert not refused and score == number
        json.dumps(score, allow_nan=False)
        assert not isinstance(score, bool)
    else:
        assert refused, (value, score)


# ---------------------------------------------------------------------------
# an NCBI search names every term it searched without, every time it is asked
# ---------------------------------------------------------------------------

_term = st.from_regex(r"[a-z]{1,8}( [a-z]{1,8}){0,2}(\[[a-z]{2,4}\])?", fullmatch=True)
_SEARCHES = {
    "pubmed": stage10_science.search_pubmed,
    "clinvar": stage10_science.search_clinvar,
}
_asked = itertools.count()


class _Eutils:
    """NCBI E-utilities as one search answers: its ids and what it dropped."""

    def __init__(self, esearch):
        self._esearch = esearch
        self._responses = []
        self.notes = []

    def note(self, text):
        self.notes.append(text)

    def _json(self, url, timeout):
        if "esearch.fcgi" in url:
            return {"esearchresult": dict(self._esearch)}
        # A row for every hit: a PubMed page that comes with none is an error.
        return {"result": {uid: {"uid": uid} for uid in self._esearch["idlist"]}}


@pytest.mark.stubbed_backend
@given(
    database=st.sampled_from(sorted(_SEARCHES)),
    ids=st.lists(st.integers(1, 10**8).map(str), max_size=3, unique=True),
    not_found=st.lists(_term, max_size=3),
    ignored=st.lists(_term, max_size=2),
    quoted=st.lists(_term, max_size=2),
)
@example(database="clinvar", ids=["1"], not_found=["brca"], ignored=[], quoted=[])
@example(database="pubmed", ids=[], not_found=[], ignored=["the"], quoted=[])
def test_an_ncbi_search_names_every_term_it_searched_without_each_time(
    database, ids, not_found, ignored, quoted
):
    """A PubMed or ClinVar search names, in its notes, every term NCBI
    reports it ignored, and -- when it found anything -- every term NCBI did
    not recognise and searched without; and the same search asked again says
    so again, rather than answering from a cache that kept the hits and lost
    the note.

    Generalises: 06d93382f, 28cc2c517.
    """
    esearch = {
        "idlist": ids,
        "count": str(len(ids)),
        "errorlist": {"phrasesnotfound": not_found},
        "warninglist": {"phrasesignored": ignored, "quotedphrasesnotfound": quoted},
    }
    query = f"prop kernel ncbi {next(_asked)}"
    expected = ignored + quoted + (not_found if ids else [])
    for _attempt in ("asked", "asked again"):
        service = _Eutils(esearch)
        _SEARCHES[database](service, query, 5, "", {}, 1.0)
        said = " | ".join(service.notes)
        unsaid = [term for term in expected if term not in said]
        assert not unsaid, (_attempt, unsaid, service.notes)
