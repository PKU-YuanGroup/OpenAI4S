"""Literature checks the Host makes itself: DOI verification (H-68, H-70).

A literature task "verified" fourteen DOIs by reading ``api.crossref.org``
once per DOI through ``web_fetch`` (~20,000 characters of raw JSON each) and
by following doi.org redirects the egress proxy refuses, and never looked at
retractions. ``verify_dois`` asks Crossref for up to twenty DOIs per request,
reads each registered record's title, year, journal, type and its
retraction / correction updates (``updated-by``, which Crossref fills from
publishers and the Retraction Watch database), asks DataCite (one GET per
DOI) for the title, creators and year of a DOI Crossref does not hold, and
asks doi.org (one HEAD, redirects not followed) only about the DOIs neither
holds. Every DOI gets its own row; one that cannot be checked says why and
never fails the batch.

Requests go out through the Host's guarded fetch (``fetch_web``), so the
egress allowlist and the SSRF guard apply to every hop. Standard library only.
"""

from __future__ import annotations

import html
import re
import unicodedata
import urllib.error
import urllib.parse
from typing import Any, Callable

#: The most DOIs one call checks.
MAX_DOIS = 100
#: DOIs per Crossref filter request (the filter is OR-ed, one URL).
CROSSREF_BATCH = 20
CROSSREF_WORKS = "https://api.crossref.org/works"
#: R1-LIT-21: one DOI's DataCite record (Zenodo, Dryad, figshare, arXiv ...).
DATACITE_DOIS = "https://api.datacite.org/dois/"
DOI_RESOLVER = "https://doi.org/"
_SELECT = (
    "DOI,title,type,issued,published,container-title,update-to,updated-by,"
    "author,publisher,relation"
)

_DOI_RE = re.compile(r"10\.\d{4,9}/\S+")
#: Sentence punctuation after a DOI: ASCII, ideographic and fullwidth.
_SENTENCE_END = (
    ".,;\N{IDEOGRAPHIC FULL STOP}\N{IDEOGRAPHIC COMMA}"
    "\N{FULLWIDTH FULL STOP}\N{FULLWIDTH COMMA}\N{FULLWIDTH SEMICOLON}"
)
#: Closing brackets prose wraps a DOI in (ASCII, fullwidth, CJK), each with
#: its opener: a bracket the DOI opened itself is part of it.
_OPENER_OF = {
    ")": "(",
    "]": "[",
    "}": "{",
    ">": "<",
    "\N{FULLWIDTH RIGHT PARENTHESIS}": "\N{FULLWIDTH LEFT PARENTHESIS}",
    "\N{FULLWIDTH RIGHT SQUARE BRACKET}": "\N{FULLWIDTH LEFT SQUARE BRACKET}",
    "\N{FULLWIDTH RIGHT CURLY BRACKET}": "\N{FULLWIDTH LEFT CURLY BRACKET}",
    "\N{RIGHT ANGLE BRACKET}": "\N{LEFT ANGLE BRACKET}",
    "\N{RIGHT DOUBLE ANGLE BRACKET}": "\N{LEFT DOUBLE ANGLE BRACKET}",
    "\N{RIGHT CORNER BRACKET}": "\N{LEFT CORNER BRACKET}",
    "\N{RIGHT WHITE CORNER BRACKET}": "\N{LEFT WHITE CORNER BRACKET}",
    "\N{RIGHT BLACK LENTICULAR BRACKET}": "\N{LEFT BLACK LENTICULAR BRACKET}",
    "\N{RIGHT TORTOISE SHELL BRACKET}": "\N{LEFT TORTOISE SHELL BRACKET}",
}


def _is_quote(ch: str) -> bool:
    """An ASCII quote, or a typographic one of any script: Unicode's initial
    and final quote punctuation, so curly quotes and guillemets, and U+201C,
    with which German typesetting closes a quote."""

    return ch in "\"'" or unicodedata.category(ch) in ("Pi", "Pf")


#: Crossref update types, strongest first. A record carrying several reports
#: the strongest; every update is still listed.
_STATUS_BY_UPDATE = {
    "retraction": "retracted",
    "partial_retraction": "retracted",
    "removal": "retracted",
    "withdrawal": "withdrawn",
    "expression_of_concern": "expression_of_concern",
    "correction": "corrected",
    "corrigendum": "corrected",
    "erratum": "corrected",
    "addendum": "corrected",
    "clarification": "corrected",
    # Retraction Watch's record of a reversed retraction (R1-LIT-13).
    "reinstatement": "reinstated",
}
_STATUS_RANK = (
    "retracted",
    "withdrawn",
    "reinstated",
    "expression_of_concern",
    "corrected",
    "none",
)

Fetch = Callable[..., Any]


def normalize_doi(text: Any) -> str | None:
    """The bare DOI in ``text`` (a DOI, ``doi:`` form or doi.org URL), or None.

    Case is kept as given (DOIs are case-insensitive; Crossref answers in
    lower case). A suffix with an empty, ``.`` or ``..`` segment is refused:
    no registration agency issues one, and a server that normalizes dot
    segments could make an invented identifier look registered.
    """

    value = html.unescape(urllib.parse.unquote(str(text or "").strip()))
    value = re.sub(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", "", value, flags=re.I)
    match = _DOI_RE.match(value)
    if match is None:
        return None
    doi = match.group(0).rstrip(_SENTENCE_END)
    # What prose wraps a DOI in -- "(doi: 10.1/x)." -- is not part of it: a
    # closing quote, typographic ones included, or a closing bracket the DOI
    # never opened. A balanced one stays (SICI DOIs carry "(...)", "<...>").
    while doi and (_is_quote(doi[-1]) or doi[-1] in _OPENER_OF):
        opener = _OPENER_OF.get(doi[-1])
        if opener and doi.count(opener) >= doi.count(doi[-1]):
            break
        doi = doi[:-1].rstrip(_SENTENCE_END)
    if any(seg in ("", ".", "..") for seg in doi.split("/")[1:]):
        return None
    return doi


def quote_doi(doi: str) -> str:
    """A DOI as a URL path: each segment percent-encoded, slashes kept."""

    return "/".join(urllib.parse.quote(seg, safe="") for seg in doi.split("/"))


def _date(value: Any) -> str:
    """``YYYY[-MM[-DD]]`` from Crossref ``date-parts``, as far as it is known.

    Crossref leaves an unknown part null (``[[2021, null]]``); the date stops
    there (R1-LIT-8) instead of failing the whole batch.
    """

    parts = (value or {}).get("date-parts") if isinstance(value, dict) else None
    if not parts or not isinstance(parts[0], list) or not parts[0]:
        return ""
    known: list[str] = []
    for index, part in enumerate(parts[0][:3]):
        text = str(part).strip() if isinstance(part, (int, str)) else ""
        if isinstance(part, bool) or not text.isdigit():
            break
        known.append(f"{int(text):02d}" if index else str(int(text)))
    return "-".join(known)


def _first(values: Any) -> str:
    if isinstance(values, list) and values:
        return str(values[0] or "")
    return str(values or "")


def retraction_status(record: dict) -> tuple[str, list[dict]]:
    """(status, updates) for one Crossref work record.

    ``status`` is ``retracted`` | ``withdrawn`` | ``reinstated`` |
    ``expression_of_concern`` | ``corrected`` | ``none``. A title Crossref
    prefixes with "RETRACTED" or "WITHDRAWN" counts even where no update
    record exists. A reinstatement dated on or after the last retraction or
    withdrawal reverses it: the status is then ``reinstated``.
    """

    updates = []
    found = {"none"}
    for item in record.get("updated-by") or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("type") or "").lower()
        found.add(_STATUS_BY_UPDATE.get(kind, "none"))
        updates.append(
            {
                "type": kind,
                "doi": str(item.get("DOI") or ""),
                "date": _date(item.get("updated")),
                "source": str(item.get("source") or ""),
            }
        )
    reinstated = [u["date"] for u in updates if u["type"] == "reinstatement"]
    removed = [
        u["date"]
        for u in updates
        if _STATUS_BY_UPDATE.get(u["type"]) in ("retracted", "withdrawn")
    ]
    if reinstated and max(reinstated) >= max(removed, default=""):
        found -= {"retracted", "withdrawn"}
        return next(s for s in _STATUS_RANK if s in found), updates
    title = _first(record.get("title")).lstrip().upper()
    if title.startswith("RETRACTED"):
        found.add("retracted")
    elif title.startswith("WITHDRAWN"):
        found.add("withdrawn")
    status = next(s for s in _STATUS_RANK if s in found)
    return status, updates


def _row_from_crossref(doi: str, record: dict) -> dict:
    status, updates = retraction_status(record)
    authors = [a for a in record.get("author") or [] if isinstance(a, dict)]
    first = authors[0] if authors else {}
    year = _date(record.get("published") or record.get("issued"))[:4]
    row = {
        "doi": doi,
        "registered": True,
        "registry": "crossref",
        "verified_by": "crossref",
        "title": " ".join(_first(record.get("title")).split()),
        "year": int(year) if year.isdigit() else None,
        "journal": _first(record.get("container-title")),
        "type": str(record.get("type") or ""),
        "publisher": str(record.get("publisher") or ""),
        "first_author": str(first.get("family") or first.get("name") or ""),
        "authors": len(authors),
        "retraction": status,
        "updates": updates,
    }
    notices = [
        {"type": str(u.get("type") or ""), "doi": str(u.get("DOI") or "")}
        for u in record.get("update-to") or []
        if isinstance(u, dict)
    ]
    if notices:
        # This record is itself a notice (a retraction, a correction).
        row["notice_for"] = notices
        # R1-LIT-12: which notice, by the strongest update it carries.
        row["notice"] = notice_kind(notices)
    published = published_version(record)
    if published:
        # R1-LIT-14: a preprint's journal version, beside its own DOI.
        row["published_doi"] = published
    return row


def published_version(record: dict) -> str:
    """The DOI a Crossref preprint record says it was published as, or ``""``."""

    relation = record.get("relation")
    links = relation.get("is-preprint-of") if isinstance(relation, dict) else None
    for link in links if isinstance(links, list) else []:
        if isinstance(link, dict) and str(link.get("id-type") or "") == "doi":
            doi = normalize_doi(link.get("id"))
            if doi:
                return doi
    return ""


def published_line(row: dict) -> str:
    """``"preprint 10.1101/x, published as 10.1038/y"``, or ``""``.

    Both DOIs: the row is about the preprint the caller named, and the
    journal version is what a reference list usually wants.
    """

    published = str(row.get("published_doi") or "")
    if not published:
        return ""
    own = str(row.get("doi") or "")
    return f"preprint {own}, published as {published}" if own else ""


def notice_kind(notices: list[dict]) -> str:
    """The kind of notice a record with these ``update-to`` entries is."""

    def rank(notice: dict) -> int:
        status = _STATUS_BY_UPDATE.get(str(notice.get("type") or ""), "none")
        return _STATUS_RANK.index(status)

    strongest = min(notices, key=rank) if notices else {}
    return str(strongest.get("type") or "update")


def notice_line(row: dict) -> str:
    """``"retraction notice for 10.x/y"`` for a notice row, else ``""``."""

    notices = row.get("notice_for") or []
    if not notices:
        return ""
    kind = str(row.get("notice") or notice_kind(notices)).replace("_", " ")
    targets = [str(n.get("doi") or "") for n in notices if n.get("doi")]
    return f"{kind} notice for {', '.join(dict.fromkeys(targets)) or 'another work'}"


# R1-LIT-16: a registered DOI is not yet the work a reference names. A
# reference's title, first author and year, when the caller gives them, are
# compared with the record; the rule is deterministic and spelled out below.

#: A title shorter than this matches only whole (or as a main title).
_MIN_PREFIX_WORDS = 4
#: Distinct words two titles must share (Dice) to match otherwise.
_MIN_DICE = 0.8
_REMOVED_PREFIX = re.compile(
    r"^\s*(?:retracted|withdrawn)(?:\s+article)?\s*(?:[:.\-–—]\s*|\s+)", re.I
)
_SUBTITLE = re.compile(r"\s*(?::|\s[-–—]\s|[–—])\s*")
_CUT_MARK = re.compile(r"(?:…|\.\.\.)\s*$")
_NUMERAL = re.compile(r"\d+|[ivx]{1,4}")
_YEAR = re.compile(r"(?<!\d)(1[5-9]\d\d|20\d\d)(?!\d)")


def _words(text: Any) -> list[str]:
    """Lower-case words of ``text``: HTML, accents and punctuation removed."""

    value = html.unescape(re.sub(r"<[^>]*>", " ", str(text or "")))
    value = unicodedata.normalize("NFKD", value)
    value = "".join(c for c in value if not unicodedata.combining(c))
    return re.sub(r"[\W_]+", " ", value.casefold()).split()


def _title_words(text: Any) -> list[str]:
    return _words(_REMOVED_PREFIX.sub("", str(text or ""), count=1))


def _main_title(text: Any) -> list[str]:
    """The words before a subtitle separator (``:``, a spaced dash, a dash)."""

    raw = _REMOVED_PREFIX.sub("", str(text or ""), count=1)
    return _words(_SUBTITLE.split(raw, maxsplit=1)[0])


def title_matches(cited: Any, record: Any) -> bool:
    """Whether a reference's title names the work a record's title names.

    Both are compared as words: case, accents, punctuation and HTML tags are
    ignored, and a leading "RETRACTED" / "WITHDRAWN" is dropped. They match
    when the words are equal; when one is the other's main title (the part
    before ``:`` or a dash: a dropped or added subtitle); when one is the
    start of the other and that start has at least four words (a cut title;
    a cited title that ends in "…" may end in a cut word); or, both having
    at least four words, when they share at least 80% of their distinct
    words (Dice) and no number or roman numeral is in one but not the other.
    """

    a, b = _title_words(cited), _title_words(record)
    if not a or not b:
        return False
    if a == b or a == _main_title(record) or b == _main_title(cited):
        return True
    short, long = sorted((a, b), key=len)
    if len(short) < _MIN_PREFIX_WORDS:
        return False
    head = long[: len(short)]
    if head == short:
        return True
    if (
        short is a
        and _CUT_MARK.search(str(cited))
        and head[:-1] == a[:-1]
        and head[-1].startswith(a[-1])
    ):
        return True
    words_a, words_b = set(a), set(b)
    if any(_NUMERAL.fullmatch(word) for word in words_a ^ words_b):
        return False
    shared = len(words_a & words_b)
    return 2 * shared / (len(words_a) + len(words_b)) >= _MIN_DICE


def author_matches(cited: Any, family: Any) -> bool:
    """Whether a cited first author is the record's first author.

    The record's family name, with spaces, hyphens, accents and a leading
    "The" removed, must equal a run of consecutive words of the cited
    author ("et al." ignored): "Y. Le Cun et al." is LeCun, "Lindqvist" is
    not Li.
    """

    target = _words(family)
    target = target[1:] if target[:1] == ["the"] else target
    words = _words(re.sub(r"\bet\.?\s*al\b\.?", " ", str(cited or ""), flags=re.I))
    words = words[1:] if words[:1] == ["the"] else words
    name = "".join(target)
    if not name or not words:
        return False
    return any(
        "".join(words[start:end]) == name
        for start in range(len(words))
        for end in range(start + 1, len(words) + 1)
    )


def compare_citation(cited: dict, row: dict) -> tuple[str, list[dict]]:
    """``(matches | mismatch | not compared, the fields that differ)``.

    Only fields both sides have are compared; a year matches within one
    year (online first and print).
    """

    differ: list[dict] = []
    compared = 0
    title = " ".join(str(cited.get("title") or "").split())
    if title and row.get("title"):
        compared += 1
        if not title_matches(title, row["title"]):
            differ.append({"field": "title", "cited": title, "record": row["title"]})
    author = " ".join(str(cited.get("first_author") or "").split())
    if author and row.get("first_author"):
        compared += 1
        if not author_matches(author, row["first_author"]):
            differ.append(
                {
                    "field": "first_author",
                    "cited": author,
                    "record": row["first_author"],
                }
            )
    year = _YEAR.search(str(cited.get("year") or ""))
    if year and row.get("year"):
        compared += 1
        if abs(int(year.group(1)) - int(row["year"])) > 1:
            differ.append(
                {"field": "year", "cited": int(year.group(1)), "record": row["year"]}
            )
    if not compared:
        return "not compared", []
    return ("mismatch" if differ else "matches"), differ


def citation_line(row: dict) -> str:
    """What differs between a reference and its DOI's record, or ``""``."""

    return "; ".join(
        f"{str(m.get('field') or '').replace('_', ' ')} cited \"{m.get('cited')}\", "
        f"registered \"{m.get('record')}\""
        for m in row.get("citation_mismatch") or []
    )


def _failed_status(failure: Any) -> int | None:
    """The HTTP status a failed request reports in its own fields (R1-LIT-23).

    urllib's ``HTTPError.code`` (what the Host fetch raises), ``requests``'
    ``response.status_code``, or a fetch answer's ``status``. Never read from
    the message, which may carry a URL (a DOI with "404" in it) or a port.
    """

    if isinstance(failure, urllib.error.HTTPError):
        value: Any = failure.code
    elif isinstance(failure, dict):
        value = failure.get("status")
    else:
        value = getattr(getattr(failure, "response", None), "status_code", None)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _json(fetch: Fetch, url: str, timeout: float) -> tuple[Any, str | None, int | None]:
    """(document, why it could not be read, the HTTP status of that failure)."""

    try:
        result = fetch(url, fmt="json", timeout=timeout, max_chars=2_000_000)
    except Exception as error:  # noqa: BLE001 - one request's failure is data
        return None, f"{type(error).__name__}: {error}", _failed_status(error)
    if not isinstance(result, dict):
        return None, "no answer", None
    if result.get("error"):
        return None, str(result["error"]), _failed_status(result)
    if "json" in result:
        return result["json"], None, None
    return None, str(result.get("json_error") or "the answer was not JSON"), None


def _crossref_batch(
    fetch: Fetch, dois: list[str], timeout: float
) -> tuple[dict[str, dict], str | None]:
    """{lower-case DOI: record} for one filter request, and its error."""

    filters = ",".join(f"doi:{urllib.parse.quote(d, safe='/')}" for d in dois)
    url = f"{CROSSREF_WORKS}?filter={filters}&rows={len(dois)}&select={_SELECT}"
    document, error, _status = _json(fetch, url, timeout)
    if error is not None:
        return {}, error
    items = (
        (document or {}).get("message", {}).get("items")
        if isinstance(document, dict)
        else None
    )
    if not isinstance(items, list):
        return {}, "Crossref answered without a list of works"
    return {
        str(item.get("DOI") or "").lower(): item
        for item in items
        if isinstance(item, dict) and item.get("DOI")
    }, None


def _crossref_single(
    fetch: Fetch, doi: str, timeout: float
) -> tuple[dict | None, str | None]:
    """One DOI the filter syntax cannot carry (it holds a comma)."""

    url = f"{CROSSREF_WORKS}/{quote_doi(doi)}"
    document, error, status = _json(fetch, url, timeout)
    if error is not None:
        return None, None if status == 404 else error
    message = document.get("message") if isinstance(document, dict) else None
    return (message if isinstance(message, dict) else None), None


def _datacite_record(
    fetch: Fetch, doi: str, timeout: float
) -> tuple[dict | None, str | None]:
    """DataCite's record for one DOI, and why it could not be read (R1-LIT-21).

    ``(None, None)`` when DataCite does not hold the DOI (HTTP 404).
    """

    document, error, status = _json(fetch, DATACITE_DOIS + quote_doi(doi), timeout)
    if error is not None:
        return None, None if status == 404 else error
    data = document.get("data") if isinstance(document, dict) else None
    record = data.get("attributes") if isinstance(data, dict) else None
    if not isinstance(record, dict) or (
        str(record.get("doi") or "").lower() != doi.lower()
    ):
        return None, "DataCite answered without a record for this DOI"
    return record, None


def _datacite_first_author(creators: list[dict]) -> str:
    """The first creator's family name, or ``""`` when it cannot be told.

    An organisation is named whole. A person without ``familyName`` is
    written "Family, Given"; a name with no comma and no type ("John
    Smith", or an organisation) is left out rather than guessed, so it is
    never a false mismatch.
    """

    first = creators[0] if creators else {}
    name = " ".join(str(first.get("name") or "").split())
    if first.get("familyName"):
        return " ".join(str(first["familyName"]).split())
    if first.get("nameType") == "Organizational":
        return name
    return name.split(",")[0].strip() if "," in name else ""


def _row_from_datacite(doi: str, record: dict) -> dict:
    """A row from a DataCite record (R1-LIT-21).

    DataCite keeps no retraction or correction status, so ``retraction``
    stays ``unknown``. ``journal`` is the container's title, else the
    publisher (for a dataset, the repository that holds it).
    """

    titles = [t for t in record.get("titles") or [] if isinstance(t, dict)]
    # The main title has no titleType (the others are a Subtitle, an
    # AlternativeTitle, a TranslatedTitle ...).
    main = next((t for t in titles if not t.get("titleType")), {})
    creators = [c for c in record.get("creators") or [] if isinstance(c, dict)]
    year = str(record.get("publicationYear") or "").strip()
    container = record.get("container")
    container = container if isinstance(container, dict) else {}
    publisher = record.get("publisher")
    if isinstance(publisher, dict):
        publisher = publisher.get("name")
    types = record.get("types")
    types = types if isinstance(types, dict) else {}
    return {
        "doi": doi,
        "registered": True,
        "registry": "datacite",
        "verified_by": "datacite",
        "title": " ".join(str(main.get("title") or "").split()),
        "year": int(year) if len(year) == 4 and year.isdigit() else None,
        "journal": str(container.get("title") or publisher or ""),
        "type": str(types.get("resourceTypeGeneral") or ""),
        "publisher": str(publisher or ""),
        "first_author": _datacite_first_author(creators),
        "authors": len(creators),
        "retraction": "unknown",
        "updates": [],
    }


def resolver_answer(fetch: Fetch, doi: str, timeout: float) -> dict:
    """doi.org's own answer for one DOI: one HEAD, redirects not followed.

    302 means the DOI is registered (the Location is the publisher's page,
    which this does not visit); 404 means doi.org has no such DOI.
    """

    url = DOI_RESOLVER + quote_doi(doi)
    try:
        probe = fetch(url, method="HEAD", timeout=timeout)
    except Exception as error:  # noqa: BLE001 - unreachable is an answer
        return {
            "status": 0,
            "location": "",
            "error": f"{type(error).__name__}: {error}",
        }
    if not isinstance(probe, dict):
        return {"status": 0, "location": "", "error": "no answer"}
    if probe.get("error") and not probe.get("status"):
        return {"status": 0, "location": "", "error": str(probe["error"])}
    return {
        "status": int(probe.get("status") or 0),
        "location": str(probe.get("location") or ""),
    }


def _with_card_line(row: dict) -> dict:
    """``row`` with what the "Checking N DOIs" step card lists for it (H-68).

    The card is the generic result list: a title, a link and one line. A DOI
    nobody registered has no title, so it was a blank row -- the one row the
    check exists to show. Each row now carries its doi.org link and a line
    saying whether it is registered, so the card names the DOI either way.
    """

    doi = str(row.get("doi") or "")
    registered = row.get("registered")
    if registered is True:
        # A notice is not the work it updates; the card says so first.
        bits = ["registered", notice_line(row)]
        bits += [
            str(row[key]) for key in ("year", "journal", "first_author") if row.get(key)
        ]
        # R2-6: what was read is said either way. A clean row and one whose
        # status was never read used to be the same line, and the Reviewer
        # (which reads this card) could not tell a check from no check.
        status = str(row.get("retraction") or "unknown")
        if status == "unknown":
            bits.append("retraction status not read")
        elif status == "none":
            bits.append("no retraction or correction on record")
        else:
            bits.append(status.replace("_", " "))
        if row.get("published_doi"):
            bits.append(f"preprint, published as {row['published_doi']}")
        if row.get("citation") == "mismatch":
            # R1-LIT-16: the DOI exists, but its record is not the reference.
            # Said as what differs: a variant or translated title differs too.
            fields = [
                str(m.get("field") or "").replace("_", " ")
                for m in row.get("citation_mismatch") or []
            ]
            listed = " and ".join(
                part for part in (", ".join(fields[:-1]), "".join(fields[-1:])) if part
            )
            verb = "differs" if len(fields) == 1 else "differ"
            bits[0] = f"MISMATCH with the reference ({listed} {verb})"
    elif registered is False:
        bits = ["not registered", doi]
    else:
        bits = ["could not be checked", doi]
    link = "https://doi.org/" + doi if normalize_doi(doi) is not None else ""
    return {**row, "url": link, "snippet": " · ".join(bit for bit in bits if bit)}


def _row_from_resolver(
    doi: str,
    answer: dict,
    crossref_error: str | None,
    datacite_error: str | None = None,
) -> dict:
    status = answer.get("status") or 0
    row: dict[str, Any] = {"doi": doi, "retraction": "unknown", "updates": []}
    if 300 <= status < 400 or 200 <= status < 300:
        row.update(
            registered=True,
            registry="other",
            verified_by="doi.org",
            target=answer.get("location") or "",
            note=(
                "registered (doi.org answers with a redirect) but held by "
                "neither Crossref nor DataCite, so no title or retraction "
                "record was read here; mEDRA, JaLC and others hold such DOIs"
            ),
        )
        if datacite_error:
            # R1-LIT-21: DataCite was not asked successfully; it may hold it.
            # The registry stays "other": Crossref did answer, without it.
            row.update(
                note=(
                    "registered (doi.org answers with a redirect) but not with "
                    f"Crossref; its DataCite record could not be read "
                    f"({datacite_error}), so its title was not checked"
                ),
            )
        if crossref_error:
            # Crossref was not asked successfully: it may well hold the DOI.
            row.update(
                registry=None,
                note=(
                    f"registered (doi.org answers with a redirect); its "
                    f"Crossref record could not be read ({crossref_error}), "
                    "so its title and retraction status were not checked: "
                    "check this DOI again"
                ),
            )
    elif status == 404:
        row.update(
            registered=False,
            registry=None,
            verified_by="doi.org",
            error="doi.org has no such DOI (HTTP 404): a typo or an invented DOI",
        )
    else:
        reason = answer.get("error") or f"doi.org answered HTTP {status}"
        row.update(
            registered=None,
            registry=None,
            verified_by=None,
            error=f"could not be checked: {reason}",
        )
    if crossref_error:
        row["crossref_error"] = crossref_error
    if datacite_error:
        row["datacite_error"] = datacite_error
    return row


def verify_dois(dois: list[Any], *, fetch: Fetch, timeout: float = 30.0) -> dict:
    """Check DOIs against their registration records, in input order.

    Each row: ``doi``, ``registered`` (True / False / None = could not be
    checked), ``verified_by`` (``crossref`` / ``datacite`` / ``doi.org`` /
    None), and for a Crossref record ``title``, ``year``, ``journal``,
    ``type``, ``publisher``, ``first_author``, ``authors``, ``retraction`` and
    ``updates``. A DOI Crossref does not hold is asked of DataCite, whose
    record has the same fields but no retraction status (``unknown``); one
    neither holds is asked of doi.org. A DOI that is not a DOI, or cannot be
    checked, has an ``error``.

    An item may instead be a reference, ``{"doi", "title", "first_author",
    "year"}`` (any of the last three): its row then also has ``citation``
    (``matches`` / ``mismatch`` / ``not compared``) and
    ``citation_mismatch`` ([{field, cited, record}]), compared by
    :func:`title_matches`, :func:`author_matches` and the year within one;
    the result counts ``mismatched``. Bare DOIs get neither (R1-LIT-16).
    """

    if isinstance(dois, (str, dict)):
        dois = [dois]
    raw = list(dois or [])
    if not raw:
        return {"error": "verify_dois needs at least one DOI"}
    if len(raw) > MAX_DOIS:
        return {
            "error": f"verify_dois takes at most {MAX_DOIS} DOIs per call; got "
            f"{len(raw)}. Call it again for the rest."
        }
    rows: list[dict | None] = [None] * len(raw)
    pending: dict[str, list[int]] = {}
    cited: dict[int, dict] = {}
    for index, item in enumerate(raw):
        if isinstance(item, dict):
            fields = {
                key: item[key]
                for key in ("title", "first_author", "year")
                if item.get(key) not in (None, "")
            }
            if fields:
                cited[index] = fields
            item = item.get("doi") or ""
        doi = normalize_doi(item)
        if doi is None:
            rows[index] = {
                "doi": str(item),
                "registered": None,
                "verified_by": None,
                "retraction": "unknown",
                "updates": [],
                "error": "not a DOI (expected 10.<prefix>/<suffix>)",
            }
            continue
        pending.setdefault(doi, []).append(index)

    records: dict[str, dict] = {}
    errors: dict[str, str] = {}
    unique = list(pending)
    filterable = [d for d in unique if "," not in d]
    for start in range(0, len(filterable), CROSSREF_BATCH):
        chunk = filterable[start : start + CROSSREF_BATCH]
        found, error = _crossref_batch(fetch, chunk, timeout)
        records.update(found)
        if error is not None:
            errors.update({d: f"Crossref: {error}" for d in chunk})
    for doi in unique:
        if "," in doi:
            record, error = _crossref_single(fetch, doi, timeout)
            if record is not None:
                records[doi.lower()] = record
            elif error is not None:
                errors[doi] = f"Crossref: {error}"

    for doi, indexes in pending.items():
        record = records.get(doi.lower())
        if record is not None:
            row = _row_from_crossref(doi, record)
        else:
            # R1-LIT-21: DataCite holds most DOIs Crossref does not
            # (datasets, software, arXiv); its record has a title to compare.
            found, datacite_error = _datacite_record(fetch, doi, timeout)
            if found is not None:
                row = _row_from_datacite(doi, found)
            else:
                row = _row_from_resolver(
                    doi,
                    resolver_answer(fetch, doi, timeout),
                    errors.get(doi),
                    datacite_error,
                )
        for index in indexes:
            rows[index] = dict(row)
    for index, fields in cited.items():
        target = rows[index]
        if target is not None:
            status, differ = compare_citation(fields, target)
            target.update(citation=status, citation_mismatch=differ)

    results = [_with_card_line(row) for row in rows if row is not None]
    summary = {
        "results": results,
        "count": len(results),
        "registered": sum(1 for r in results if r.get("registered") is True),
        "not_registered": sum(1 for r in results if r.get("registered") is False),
        "unverified": sum(1 for r in results if r.get("registered") is None),
        "retracted": sum(
            1 for r in results if r.get("retraction") in ("retracted", "withdrawn")
        ),
        "concern_or_corrected": sum(
            1
            for r in results
            if r.get("retraction") in ("expression_of_concern", "corrected")
        ),
        # Records that are themselves notices (a retraction, a correction)
        # for another DOI, not the work a reference means (R1-LIT-12).
        "notices": sum(1 for r in results if r.get("notice_for")),
        "source": "api.crossref.org, then api.datacite.org and doi.org for "
        "DOIs Crossref does not hold",
    }
    if cited:
        summary["mismatched"] = sum(
            1 for r in results if r.get("citation") == "mismatch"
        )
    summary["note"] = check_note(results)
    return summary


def check_note(results: list[dict]) -> str:
    """What a check covered and found, in a sentence or two (R2-6).

    The step card shows at most ``CARD_ROWS`` rows and the Reviewer a bounded
    copy of them; this carries the totals for every row: how many are
    registered, for how many of those the retraction status was read, and
    what it was. Nothing is said about retractions when none was read.
    """

    count = len(results)
    registered = [r for r in results if r.get("registered") is True]
    missing = sum(1 for r in results if r.get("registered") is False)
    unverified = count - len(registered) - missing
    text = (
        f"{count} DOI{'' if count == 1 else 's'} checked: {len(registered)} "
        f"registered, {missing} not registered"
        + (f", {unverified} could not be checked" if unverified else "")
        + "."
    )
    if registered:
        read = [
            r for r in registered if str(r.get("retraction") or "unknown") != "unknown"
        ]
        unread = "not Crossref records, or Crossref could not be read"
        if not read:
            text += (
                " Retraction and correction status could not be read for any "
                f"of them ({unread})."
            )
        else:
            found = [
                f"{n} {label}"
                for label, statuses in (
                    ("retracted or withdrawn", ("retracted", "withdrawn")),
                    ("reinstated after a retraction", ("reinstated",)),
                    (
                        "corrected or under an expression of concern",
                        ("expression_of_concern", "corrected"),
                    ),
                )
                if (n := sum(1 for r in read if r.get("retraction") in statuses))
            ]
            text += (
                f" Retraction and correction status read for {len(read)} of "
                f"{len(registered)} registered"
                + ("" if len(read) == len(registered) else f" (the rest are {unread})")
                + ": "
                + (
                    "; ".join(found)
                    or "none retracted, withdrawn, corrected or under an "
                    "expression of concern"
                )
                + "."
            )
    mismatched = sum(1 for r in results if r.get("citation") == "mismatch")
    if mismatched:
        text += (
            f" {mismatched} {'does' if mismatched == 1 else 'do'} not match "
            "the reference given."
        )
    notices = sum(1 for r in results if r.get("notice_for"))
    if notices:
        text += (
            f" {notices} {'is a notice' if notices == 1 else 'are notices'} "
            "for another work, not the work itself."
        )
    return text


#: The most rows the "Checking N DOIs" step card lists.
CARD_ROWS = 20


def _attention(row: dict) -> int:
    """How soon a row belongs on the card: the lower, the sooner."""

    if row.get("registered") is False:
        return 0
    if row.get("registered") is not True:
        return 1
    if row.get("citation") == "mismatch":
        return 2
    status = str(row.get("retraction") or "unknown")
    if status in ("retracted", "withdrawn"):
        return 3
    if row.get("notice_for"):
        return 4
    if status == "unknown":
        return 6
    return 7 if status == "none" else 5


def card_rows(results: list[Any]) -> list[dict]:
    """The rows the step card lists: what needs a look first (R2-6).

    The card listed the first eight DOIs asked, so in a list of twenty an
    unregistered or retracted one further down was not on it. Rows keep
    their order within a kind; at most ``CARD_ROWS``.
    """

    rows = [row for row in results if isinstance(row, dict)]
    return sorted(rows, key=_attention)[:CARD_ROWS]


def status_cell(row: dict) -> str:
    """The "Retraction / correction" column for one row, as a reader reads it."""

    status = str(row.get("retraction") or "unknown")
    if status == "unknown":
        if not row.get("registered"):
            return ""
        if row.get("crossref_error"):
            return "not checked (Crossref could not be read)"
        if row.get("verified_by") == "datacite":
            return "not checked (DataCite keeps no retraction status)"
        return "not checked (not a Crossref record)"
    if status == "none":
        return "none"
    relevant = [
        u
        for u in row.get("updates") or []
        if _STATUS_BY_UPDATE.get(str(u.get("type") or ""))
    ]
    relevant.sort(
        key=lambda u: _STATUS_RANK.index(_STATUS_BY_UPDATE[str(u.get("type"))])
    )
    dated = [
        f"{u.get('type', '').replace('_', ' ')} {u.get('date', '')[:4]}".strip()
        for u in relevant
    ]
    label = status.replace("_", " ")
    return f"{label} ({'; '.join(dated)})" if dated else label


__all__ = [
    "CARD_ROWS",
    "MAX_DOIS",
    "card_rows",
    "check_note",
    "normalize_doi",
    "notice_kind",
    "notice_line",
    "published_line",
    "published_version",
    "quote_doi",
    "resolver_answer",
    "retraction_status",
    "status_cell",
    "verify_dois",
]
