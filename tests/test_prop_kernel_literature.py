"""Property tests for how the DOI check reads references and registry
records, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
functions are the pure readers `host.verify_dois` is built from; nothing is
fetched.

| bug class | property | fixes |
|-----------|----------|-------|
| a real DOI copied with its wrapping reads as another, invented, DOI | `test_a_doi_reads_as_itself_however_it_was_wrapped` | 778bca87d |
| a registry record with a part left null fails the whole batch | `test_a_crossref_record_with_any_part_null_or_missing_is_read` | d841513b2 |
| a record's retraction status depends on order, or misreads a notice or a reinstatement | `test_a_records_status_is_its_strongest_standing_update` | 615bcc028, d49c31bc1 |
| a reference is matched to a record by its spelling rather than the work | `test_a_reference_matches_the_record_it_was_copied_from_and_no_other` | 424aa3ec3 |
"""

from __future__ import annotations

import random
import re

import pytest
from hypothesis import assume, example, given
from hypothesis import strategies as st

from openai4s.host import literature

# ---------------------------------------------------------------------------
# a DOI reads as itself however it was wrapped
# ---------------------------------------------------------------------------

_segment = st.lists(
    st.one_of(
        st.text(
            alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._:;",
            min_size=1,
            max_size=6,
        ),
        st.builds(
            lambda inner: f"({inner})",
            st.text(alphabet="ABC123", min_size=1, max_size=4),
        ),
        st.builds(
            lambda inner: f"<{inner}>",
            st.text(alphabet="abc123:", min_size=1, max_size=4),
        ),
    ),
    min_size=1,
    max_size=3,
).map("".join)


@st.composite
def _dois(draw):
    prefix = "10." + draw(st.from_regex(r"[0-9]{4,9}", fullmatch=True))
    segments = draw(st.lists(_segment, min_size=1, max_size=3))
    last = draw(st.sampled_from("abcXYZ0789"))
    doi = prefix + "/" + "/".join(segments) + last
    assume(not any(seg in (".", "..") for seg in doi.split("/")[1:]))
    return doi


_LEADS = [
    "",
    "doi:",
    "doi: ",
    "DOI:",
    "https://doi.org/",
    "http://dx.doi.org/",
    "HTTPS://DOI.ORG/",
]
_TAILS = ["", ".", ",", ";", ")", ").", "]", "].", "}", '"', '".', "'", ">", ')".']


@given(
    doi=_dois(),
    lead=st.sampled_from(_LEADS),
    tail=st.sampled_from(_TAILS),
    html=st.booleans(),
)
@example(doi="10.1038/nature14539", lead="", tail=").", html=False)
@example(
    doi="10.1002/(SICI)1097-4636(199702)34:2<211::AID-JBM10>3.0.CO;2-L",
    lead="doi: ",
    tail="",
    html=True,
)
def test_a_doi_reads_as_itself_however_it_was_wrapped(doi, lead, tail, html):
    """A DOI reads as itself however it was copied: behind `doi:` or a
    doi.org link, before the sentence's punctuation or the bracket or
    quote the prose closed around it, or HTML-escaped from a page -- while a
    bracket the DOI opened itself, as SICI DOIs do, stays part of it.

    Generalises: 778bca87d.
    """
    written = doi.replace("<", "&lt;").replace(">", "&gt;") if html else doi
    assert literature.normalize_doi(doi) == doi
    assert literature.normalize_doi(lead + written + tail) == doi


@pytest.mark.xfail(
    strict=True,
    reason="normalize_doi strips an ASCII closing quote but keeps a typographic "
    "one (U+201D, U+2019), so a DOI quoted in formatted prose is checked as a "
    "different, unregistered DOI",
)
@given(doi=_dois(), tail=st.sampled_from(["”", "’", "”.", ".”"]))
@example(doi="10.1038/nature14539", tail="”")
def test_a_doi_in_typographic_quotes_reads_as_itself(doi, tail):
    """The same rule for the closing quote formatted prose writes: a
    typographic one is wrapping too.

    Generalises: 778bca87d.
    """
    assert literature.normalize_doi(doi + tail) == doi


# ---------------------------------------------------------------------------
# a Crossref record with any part null or missing is read
# ---------------------------------------------------------------------------

_maybe_text = st.one_of(st.none(), st.text(max_size=12))
_date_part = st.one_of(
    st.none(),
    st.integers(0, 2100),
    st.integers(0, 2100).map(str),
    st.just(""),
)
_dates = st.one_of(
    st.none(),
    st.fixed_dictionaries(
        {},
        optional={
            "date-parts": st.one_of(
                st.none(),
                st.lists(st.lists(_date_part, max_size=3), max_size=2),
            )
        },
    ),
)
_updates = st.one_of(
    st.none(),
    st.lists(
        st.one_of(
            st.none(),
            st.fixed_dictionaries(
                {},
                optional={
                    "type": st.one_of(
                        st.none(),
                        st.sampled_from(["retraction", "correction", "reinstatement"]),
                    ),
                    "DOI": _maybe_text,
                    "updated": _dates,
                    "source": _maybe_text,
                },
            ),
        ),
        max_size=3,
    ),
)
_records = st.fixed_dictionaries(
    {},
    optional={
        "title": st.one_of(st.none(), st.lists(_maybe_text, max_size=2)),
        "container-title": st.one_of(st.none(), st.lists(_maybe_text, max_size=2)),
        "author": st.one_of(
            st.none(),
            st.lists(
                st.one_of(
                    st.none(),
                    st.fixed_dictionaries(
                        {},
                        optional={
                            "family": _maybe_text,
                            "given": _maybe_text,
                            "name": _maybe_text,
                        },
                    ),
                ),
                max_size=3,
            ),
        ),
        "published": _dates,
        "issued": _dates,
        "type": _maybe_text,
        "publisher": _maybe_text,
        "updated-by": _updates,
        "update-to": _updates,
        "relation": st.one_of(
            st.none(),
            st.fixed_dictionaries(
                {},
                optional={
                    "is-preprint-of": st.one_of(
                        st.none(),
                        st.lists(
                            st.fixed_dictionaries(
                                {},
                                optional={
                                    "id-type": st.one_of(st.none(), st.just("doi")),
                                    "id": _maybe_text,
                                },
                            ),
                            max_size=2,
                        ),
                    )
                },
            ),
        ),
    },
)


def _known_parts(value) -> list[int]:
    """The leading date parts a Crossref date states: digits, until a gap."""
    parts = (value or {}).get("date-parts") if isinstance(value, dict) else None
    if not parts or not isinstance(parts[0], list):
        return []
    known = []
    for part in parts[0][:3]:
        if isinstance(part, bool) or not re.fullmatch(r"[0-9]+", str(part)):
            break
        known.append(int(part))
    return known


@given(record=_records)
@example(record={"published": {"date-parts": [[2021, None]]}, "title": ["A study"]})
def test_a_crossref_record_with_any_part_null_or_missing_is_read(record):
    """A Crossref work record is read into a row whatever optional part it
    leaves null or out, and a date is exactly as far as it is known: the
    year, month and day up to the first part Crossref left unstated.

    Generalises: d841513b2.
    """
    row = literature._row_from_crossref("10.1000/x", record)

    assert row["doi"] == "10.1000/x" and row["registered"] is True
    published = record.get("published") or record.get("issued")
    known = _known_parts(published)
    if not known:
        assert row["year"] is None
    elif 1000 <= known[0] <= 9999:
        assert row["year"] == known[0]
    for update, source in zip(
        row["updates"],
        [u for u in record.get("updated-by") or [] if isinstance(u, dict)],
    ):
        stated = _known_parts(source.get("updated"))
        written = (
            [int(part) for part in update["date"].split("-")] if update["date"] else []
        )
        assert written == stated, (update["date"], source.get("updated"))


# ---------------------------------------------------------------------------
# a record's status is its strongest standing update
# ---------------------------------------------------------------------------

_REMOVALS = {
    "retraction": "retracted",
    "partial_retraction": "retracted",
    "removal": "retracted",
    "withdrawal": "withdrawn",
}
_LESSER = {
    "expression_of_concern": 1,
    "correction": 2,
    "corrigendum": 2,
    "erratum": 2,
    "addendum": 2,
    "clarification": 2,
    "new_version": 3,
    "": 3,
}
_RANK = {
    "retracted": 0,
    "withdrawn": 1,
    "reinstated": 2,
    "expression_of_concern": 3,
    "corrected": 4,
    "none": 5,
}
_TYPE_RANK = {
    **{kind: _RANK[status] for kind, status in _REMOVALS.items()},
    "reinstatement": 2,
    "expression_of_concern": 3,
    **{kind: 4 for kind, rank in _LESSER.items() if rank == 2},
    "new_version": 5,
    "": 5,
}
_dated = st.tuples(st.integers(2000, 2030), st.integers(1, 12), st.integers(1, 28))
_typed_updates = st.lists(
    st.tuples(st.sampled_from(sorted(_TYPE_RANK)), _dated),
    max_size=5,
)


def _crossref_updates(updates):
    return [
        {
            "type": kind,
            "DOI": f"10.1000/notice-{index}",
            "updated": {"date-parts": [list(day)]},
            "source": "retraction-watch",
        }
        for index, (kind, day) in enumerate(updates)
    ]


@given(
    updates=_typed_updates,
    notices=_typed_updates,
    title=st.sampled_from(
        ["A study", "RETRACTED: A study", "  withdrawn: A study", "Retractable gels"]
    ),
    seed=st.integers(0, 2**16),
)
@example(
    updates=[("retraction", (2020, 1, 1)), ("reinstatement", (2021, 1, 1))],
    notices=[],
    title="A study",
    seed=0,
)
@example(
    updates=[],
    notices=[("correction", (2020, 1, 1)), ("retraction", (2020, 1, 1))],
    title="A study",
    seed=0,
)
def test_a_records_status_is_its_strongest_standing_update(
    updates, notices, title, seed
):
    """A record's status is the strongest update that still stands, in any
    order Crossref lists them: a reinstatement dated on or after the last
    retraction or withdrawal reverses it, a later one re-imposes it, and a
    record that is itself a notice is named by its strongest notice and
    takes no status from the works it updates.

    Generalises: 615bcc028, d49c31bc1.
    """
    record = {"title": [title], "updated-by": _crossref_updates(updates)}
    status, _ = literature.retraction_status(record)
    shuffled = list(record["updated-by"])
    random.Random(seed).shuffle(shuffled)
    assert literature.retraction_status({**record, "updated-by": shuffled})[0] == status

    removed = [day for kind, day in updates if kind in _REMOVALS]
    reinstated = [day for kind, day in updates if kind == "reinstatement"]
    if reinstated and max(reinstated) >= max(removed, default=(0, 0, 0)):
        assert status == "reinstated"
    elif removed or title.lstrip().upper().startswith(("RETRACTED", "WITHDRAWN")):
        assert status in ("retracted", "withdrawn")
        if any(_REMOVALS.get(kind) == "retracted" for kind, _ in updates):
            assert status == "retracted"
    else:
        lesser = [_TYPE_RANK[kind] for kind, _ in updates]
        assert _RANK[status] == min(lesser, default=5)

    row = literature._row_from_crossref(
        "10.1000/x", {**record, "update-to": _crossref_updates(notices)}
    )
    assert row["retraction"] == status
    if notices:
        # A notice of no stated type is an "update".
        named = row["notice"] if row["notice"] != "update" else ""
        assert named in {kind for kind, _ in notices}
        assert _TYPE_RANK[named] == min(_TYPE_RANK[kind] for kind, _ in notices)
    else:
        assert "notice" not in row


# ---------------------------------------------------------------------------
# a reference matches the record it was copied from, and no other
# ---------------------------------------------------------------------------

_word = st.text(alphabet="abcdefghijklmnopqrstuvwxyz", min_size=3, max_size=9)
_EDITS = [
    "upper",
    "title",
    "tags",
    "period",
    "subtitle",
    "cut",
    "cut-word",
    "retracted",
]


@st.composite
def _references(draw):
    words = draw(st.lists(_word, min_size=5, max_size=9, unique=True))
    number = draw(st.integers(2, 9))
    words.insert(draw(st.integers(0, len(words))), str(number))
    split = draw(st.integers(2, len(words) - 2))
    family = draw(_word).capitalize()
    year = draw(st.integers(1950, 2025))
    record_title = " ".join(words)
    cited_title = record_title
    edit = draw(st.sampled_from(_EDITS))
    if edit == "upper":
        cited_title = record_title.upper()
    elif edit == "title":
        cited_title = record_title.title()
    elif edit == "tags":
        cited_title = " ".join(
            f"<i>{w}</i>" if i % 2 else w for i, w in enumerate(words)
        )
    elif edit == "period":
        cited_title = record_title + "."
    elif edit == "subtitle":
        record_title = " ".join(words[:split]) + ": " + " ".join(words[split:])
        cited_title = " ".join(words[:split])
    elif edit == "cut":
        cited_title = " ".join(words[: max(4, split)]) + " …"
    elif edit == "cut-word":
        keep = max(4, split)
        cited_title = " ".join(words[: keep - 1] + [words[keep - 1][:2]]) + "..."
    elif edit == "retracted":
        record_title = "RETRACTED: " + record_title
    cited_author = draw(
        st.sampled_from([f"{family} et al.", f"A. {family}", f"{family}, A."])
    )
    cited_year = year + draw(st.sampled_from([-1, 0, 1]))
    flaw = draw(st.sampled_from([None, "number", "year", "author"]))
    if flaw == "number":
        cited_title = cited_title.replace(str(number), str(number + 1))
        if str(number) not in " ".join(words[: max(4, split)]) and edit in (
            "subtitle",
            "cut",
            "cut-word",
        ):
            flaw = None  # the number was not in the part that was cited
    elif flaw == "year":
        cited_year = year + draw(st.sampled_from([-3, -2, 2, 3]))
    elif flaw == "author":
        cited_author = "Zz" + family.lower() + " et al."
    cited = {
        "title": cited_title,
        "first_author": cited_author,
        "year": str(cited_year),
    }
    row = {"title": record_title, "first_author": family, "year": year}
    return cited, row, flaw


@given(reference=_references())
def test_a_reference_matches_the_record_it_was_copied_from_and_no_other(reference):
    """A reference matches the record its DOI names when it was copied from
    it with the edits citing makes -- case, HTML markup, a closing period, a
    dropped subtitle, a cut title, a RETRACTED prefix, the year off by one --
    and is a mismatch, naming the field, when a number in its title, its
    year by more than one, or its first author differs.

    Generalises: 424aa3ec3.
    """
    cited, row, flaw = reference
    verdict, differ = literature.compare_citation(cited, row)
    fields = [item["field"] for item in differ]
    expected = {
        None: [],
        "number": ["title"],
        "year": ["year"],
        "author": ["first_author"],
    }[flaw]
    assert (verdict, fields) == ("mismatch" if flaw else "matches", expected), (
        cited,
        row,
    )
