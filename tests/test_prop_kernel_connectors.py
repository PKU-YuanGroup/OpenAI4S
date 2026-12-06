"""Property tests for what a science connector keeps of an upstream answer,
one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
record builders are driven with upstream rows directly; nothing is fetched.

| bug class | property | fixes |
|-----------|----------|-------|
| a link is judged by how its text begins, not by what a fetch will parse | `test_a_geo_files_link_is_kept_only_as_the_https_url_a_fetch_will_read` | 1fb531325, 1428b911c |
| a value outside its domain is published, or missing evidence becomes zero | `test_a_string_confidence_is_published_as_given_in_zero_to_one_or_refused` | b59ed0769 |
"""

from __future__ import annotations

import json
import math
import urllib.parse

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host import science_more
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
