"""Property tests for how the DOI check reads references and registry
records, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
functions are the pure readers `host.verify_dois` is built from; nothing is
fetched.

| bug class | property | fixes |
|-----------|----------|-------|
| a real DOI copied with its wrapping reads as another, invented, DOI | `test_a_doi_reads_as_itself_however_it_was_wrapped`, `test_a_doi_in_typographic_quotes_reads_as_itself` (typographic quotes, CJK brackets and punctuation) | 778bca87d |
| a registry record with a part left null fails the whole batch | `test_a_crossref_record_with_any_part_null_or_missing_is_read` | d841513b2 |
| a record's retraction status depends on order, or misreads a notice or a reinstatement | `test_a_records_status_is_its_strongest_standing_update` | 615bcc028, d49c31bc1 |
| a reference is matched to a record by its spelling rather than the work | `test_a_reference_matches_the_record_it_was_copied_from_and_no_other` | 424aa3ec3 |
| a registry that could not be read is reported as one that does not hold the DOI | `test_a_registry_that_could_not_be_read_never_reads_as_one_that_said_no` | 5e501add2, 6fbef49fa, 6e066ccea |

The last property drives `verify_dois` through a stub Host fetch that
answers as each generated registry does.
"""

from __future__ import annotations

import random
import re
import urllib.error
import urllib.parse
from types import SimpleNamespace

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


_RDQUO = "\N{RIGHT DOUBLE QUOTATION MARK}"
_RSQUO = "\N{RIGHT SINGLE QUOTATION MARK}"
_FW_CLOSE = "\N{FULLWIDTH RIGHT PARENTHESIS}"
_FW_OPEN = "\N{FULLWIDTH LEFT PARENTHESIS}"
_FULL_STOP = "\N{IDEOGRAPHIC FULL STOP}"
_TYPOGRAPHIC_TAILS = [
    _RDQUO,
    _RSQUO,
    _RDQUO + ".",
    "." + _RDQUO,
    _RSQUO + _RDQUO + ",",
    "\N{RIGHT-POINTING DOUBLE ANGLE QUOTATION MARK}",
    "\N{SINGLE RIGHT-POINTING ANGLE QUOTATION MARK}",
    # German typesetting closes with the curly quote English opens with.
    "\N{LEFT DOUBLE QUOTATION MARK}",
    "\N{RIGHT CORNER BRACKET}",
    "\N{RIGHT WHITE CORNER BRACKET}" + _FULL_STOP,
    _FW_CLOSE,
    _FW_CLOSE + _FULL_STOP,
    _RDQUO + _FW_CLOSE + "\N{FULLWIDTH SEMICOLON}",
    "\N{RIGHT BLACK LENTICULAR BRACKET}",
    "\N{RIGHT DOUBLE ANGLE BRACKET}" + "\N{IDEOGRAPHIC COMMA}",
    "\N{FULLWIDTH RIGHT SQUARE BRACKET}" + "\N{FULLWIDTH COMMA}",
    _FULL_STOP,
]


@given(doi=_dois(), tail=st.sampled_from(_TYPOGRAPHIC_TAILS))
@example(doi="10.1038/nature14539", tail=_RDQUO)
@example(doi="10.1038/nature14539", tail=_FW_CLOSE + _FULL_STOP)
def test_a_doi_in_typographic_quotes_reads_as_itself(doi, tail):
    """The same rule for what formatted and CJK prose closes around a DOI: a
    typographic quote of any script, a fullwidth or CJK bracket the DOI never
    opened, and an ideographic or fullwidth full stop, comma or semicolon
    are wrapping too.

    Generalises: 778bca87d.
    """
    assert literature.normalize_doi(doi + tail) == doi


@pytest.mark.parametrize(
    "doi",
    [
        "10.1234/a" + _FW_OPEN + "b" + _FW_CLOSE,
        "10.1234/" + "\N{LEFT CORNER BRACKET}" + "x" + "\N{RIGHT CORNER BRACKET}",
    ],
)
def test_a_cjk_bracket_the_doi_opened_stays_part_of_it(doi):
    """As with SICI's ASCII brackets, a fullwidth or CJK closing bracket the
    DOI opened itself is part of it, whatever wraps it."""

    assert literature.normalize_doi(doi) == doi
    assert literature.normalize_doi(doi + _FW_CLOSE + _FULL_STOP) == doi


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
        if re.search(rf"\b{number}\b", cited_title) is None:
            flaw = None  # the number was not in the part that was cited
        cited_title = cited_title.replace(str(number), str(number + 1))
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


# ---------------------------------------------------------------------------
# a registry that could not be read is never a registry that said "no"
# ---------------------------------------------------------------------------

#: DOIs whose URLs carry "404", and two the Crossref filter cannot carry.
_CHECKED_DOIS = [
    "10.1000/plain",
    "10.5281/zenodo.404123",
    "10.4040/x.1",
    "10.1000/a,404",
    "10.1000/b,c",
]


class _RequestsStyle(Exception):
    """A failure that carries its HTTP status the way `requests` does."""

    def __init__(self, message, status):
        super().__init__(message)
        self.response = SimpleNamespace(status_code=status)


def _failure(kind, url):
    """A registry request that failed without saying the DOI is not held."""
    return {
        "gateway": lambda: urllib.error.HTTPError(
            url, 502, "Bad Gateway (upstream 127.0.0.1:4040)", {}, None
        ),
        "timeout": lambda: TimeoutError(f"timed out reading {url}"),
        "proxy": lambda: _RequestsStyle(f"proxy at :4040 refused {url}", 503),
        "answer": lambda: {"error": f"upstream 4040 failed for {url}"},
        "answer_5xx": lambda: {"error": f"HTTP 503 for {url}", "status": 503},
    }[kind]()


def _not_held(kind, url):
    """A registry's own "no such DOI": an HTTP 404 in the failure's fields."""
    if kind == "answer":
        return {"error": "Not Found", "status": 404}
    return urllib.error.HTTPError(url, 404, "Not Found", {}, None)


_failures = st.sampled_from(["gateway", "timeout", "proxy", "answer", "answer_5xx"])


@st.composite
def _registry_worlds(draw):
    dois = draw(st.lists(st.sampled_from(_CHECKED_DOIS), min_size=1, max_size=4))
    world = {}
    for doi in dict.fromkeys(dois):
        world[doi] = {
            "crossref": draw(st.sampled_from(["hold", "absent", "fail"])),
            "datacite": draw(st.sampled_from(["hold", "absent", "fail"])),
            "doi.org": draw(st.sampled_from([302, 404, 500, "fail"])),
            "failure": draw(_failures),
            "absence": draw(st.sampled_from(["status", "answer"])),
        }
    return dois, world


def _registries(world):
    """A Host fetch that answers as ``world`` says each registry does."""

    def fetch(url, **kwargs):
        if url.startswith(literature.CROSSREF_WORKS + "?"):
            asked = url.split("filter=", 1)[1].split("&", 1)[0].split(",")
            chunk = [urllib.parse.unquote(part[len("doi:") :]) for part in asked]
            failing = [world[d] for d in chunk if world[d]["crossref"] == "fail"]
            if failing:
                raise_or_answer = _failure(failing[0]["failure"], url)
            else:
                items = [
                    {"DOI": d, "title": ["A work"], "type": "journal-article"}
                    for d in chunk
                    if world[d]["crossref"] == "hold"
                ]
                return {"json": {"message": {"items": items}}}
        else:
            for prefix, registry in (
                (literature.CROSSREF_WORKS + "/", "crossref"),
                (literature.DATACITE_DOIS, "datacite"),
                (literature.DOI_RESOLVER, "doi.org"),
            ):
                if url.startswith(prefix):
                    doi = urllib.parse.unquote(url[len(prefix) :])
                    break
            facts = world[doi]
            answer = facts[registry]
            if registry == "doi.org":
                if answer == "fail":
                    raise ConnectionResetError(f"reset reading {url}")
                return {"status": answer, "location": "https://publisher.example/x"}
            if answer == "hold" and registry == "crossref":
                return {"json": {"message": {"DOI": doi, "title": ["A work"]}}}
            if answer == "hold":
                record = {"doi": doi, "titles": [{"title": "A dataset"}]}
                return {"json": {"data": {"attributes": record}}}
            if answer == "absent":
                raise_or_answer = _not_held(facts["absence"], url)
            else:
                raise_or_answer = _failure(facts["failure"], url)
        if isinstance(raise_or_answer, BaseException):
            raise raise_or_answer
        return raise_or_answer

    return fetch


@pytest.mark.stubbed_backend
@given(case=_registry_worlds())
@example(
    case=(
        ["10.5281/zenodo.404123"],
        {
            "10.5281/zenodo.404123": {
                "crossref": "absent",
                "datacite": "fail",
                "doi.org": 302,
                "failure": "gateway",
                "absence": "status",
            }
        },
    )
)
def test_a_registry_that_could_not_be_read_never_reads_as_one_that_said_no(case):
    """A DOI check reads a DOI as registered when a registry holds it, from
    that registry's record; as not registered only when doi.org itself says
    there is no such DOI; and a registry whose answer was a failure -- an
    outage, a time-out, a gateway, whatever "404" its message or URL names
    -- is never read as one that does not hold the DOI: the row says it
    could not be read, and does not say the DOI is held by neither.

    Generalises: 5e501add2, 6fbef49fa, 6e066ccea.
    """
    dois, world = case
    answer = literature.verify_dois(dois, fetch=_registries(world), timeout=1.0)
    rows = {row["doi"]: row for row in answer["results"]}
    for doi, facts in world.items():
        row = rows[doi]
        crossref = facts["crossref"]
        if "," not in doi:
            # One filter request asks for them all; failed, it read none.
            batch = [d for d in world if "," not in d]
            if any(world[d]["crossref"] == "fail" for d in batch):
                crossref = "fail"
        said = (row, literature.status_cell(row))
        if crossref == "hold":
            assert row["registered"] is True and row["verified_by"] == "crossref", said
            continue
        if facts["datacite"] == "hold":
            assert row["registered"] is True and row["verified_by"] == "datacite", said
            continue
        redirected = facts["doi.org"] == 302
        both_said_no = crossref == "absent" and facts["datacite"] == "absent"
        held_by_neither = "neither Crossref nor DataCite" in str(row.get("note"))
        assert held_by_neither == (both_said_no and redirected), said
        # Another registry's DOI only when Crossref answered without it.
        assert (row.get("registry") == "other") == (
            crossref == "absent" and redirected
        ), said
        assert (crossref == "fail") == bool(row.get("crossref_error")), said
        assert (facts["datacite"] == "fail") == bool(row.get("datacite_error")), said
        if crossref == "fail":
            assert "not a Crossref record" not in said[1], said
        expected = {302: True, 404: False}.get(facts["doi.org"])
        assert row["registered"] is expected, said
