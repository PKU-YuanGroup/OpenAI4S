"""Crossref, Europe PMC, bioRxiv / medRxiv and GEO as science sources (H-58).

``science_search`` reached thirteen databases, but not the ones a literature or
an expression task needs most: no Crossref, no Europe PMC, no preprint server,
no expression archive. These five follow the Stage 10 adapter shape
(``search(service, query, limit, cursor, filters, timeout)`` returning
``(records, next_cursor, request_url)``) and are always offered; each one can
still be switched off on Settings -> Connectors (G-115).

What every source here keeps true:

* **One identifier finds that record, or says it is not there.** A DOI,
  PMID, PMCID or GEO accession is looked up exactly. A relevance search for a
  made-up DOI returns unrelated works ranked first, which reads as "found";
  an exact lookup that misses returns no records and a ``note`` saying which
  registry has no such identifier.
* **An upstream failure is an error, never "no results".** A 429 or a 5xx
  answer raises with the source's name (Europe PMC answered 503 for hours and
  bioRxiv 429 during the live checks of this round).
* **What a search left out is said.** Crossref's supplementary-file records
  (type ``component``) are left out by count, and terms NCBI did not recognise
  (it searches without them) are named, in the envelope's ``note``.
* **Every record has a title, a link and one line** (``snippet``) for the step
  card's result list.
* **No contact address and no tool name is added here.** NCBI, Crossref and
  Europe PMC get the address saved on Settings -> Network on the wire only
  (``network_prefs.with_contact``, G-96), and nothing when none is saved.

bioRxiv and medRxiv publish no keyword search API: a text query goes to Europe
PMC's index of their preprints (``SRC:PPR AND PUBLISHER:"bioRxiv"``) and a DOI
to ``api.biorxiv.org``, which knows every version. Their DOIs carry the
``10.1101`` prefix, and ``10.64898`` for preprints posted since openRxiv took
them over.

Requests go through the service's own fetch (``webtools.web_fetch``), so the
network switch, the egress allowlist, SSRF checks, size caps and response
hashing apply unchanged. Standard library only.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any, Callable, Mapping

from openai4s.host.fulltext import BIORXIV_API, EUROPEPMC_REST
from openai4s.host.literature import (
    CROSSREF_WORKS,
    normalize_doi,
    notice_line,
    published_version,
    quote_doi,
    retraction_status,
)
from openai4s.host.science import (
    ScienceConnectorError,
    ScienceDatabase,
    _record,
    _string,
)

NCBI_EUTILS = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils"
GEO_RECORD = "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc="

MORE_DATABASES: tuple[ScienceDatabase, ...] = (
    ScienceDatabase(
        "crossref",
        "Crossref",
        "DOI registration records for journal articles, books, proceedings and "
        "preprints, with retraction and correction notices.",
        ("literature", "biology", "chemistry", "ml", "physics"),
        "work",
        "Bibliographic text (title words, author, journal) ranked by relevance, "
        "or one DOI for its exact record. Keep the same query and limit when "
        "paging.",
        ("year_from", "year_to", "work_type"),
    ),
    ScienceDatabase(
        "europepmc",
        "Europe PMC",
        "Life-science literature: PubMed abstracts, PubMed Central and Europe "
        "PMC full-text articles, and preprints, with open-access flags.",
        ("literature", "biology"),
        "article",
        "Free text or Europe PMC syntax (TITLE:, AUTH:, OPEN_ACCESS:y); one "
        "DOI, PMID or PMCID finds that record.",
        ("year_from", "year_to"),
    ),
    ScienceDatabase(
        "biorxiv",
        "bioRxiv",
        "Biology preprints (not peer reviewed): versions, subject category and "
        "the journal DOI once published.",
        ("literature", "biology"),
        "preprint",
        "Free text (searched in Europe PMC's index of bioRxiv preprints), or "
        "one bioRxiv DOI (10.1101/... or 10.64898/...) for every version.",
        ("year_from", "year_to"),
    ),
    ScienceDatabase(
        "medrxiv",
        "medRxiv",
        "Health-science preprints (not peer reviewed): versions, subject "
        "category and the journal DOI once published.",
        ("literature", "biology"),
        "preprint",
        "Free text (searched in Europe PMC's index of medRxiv preprints), or "
        "one medRxiv DOI (10.1101/... or 10.64898/...) for every version.",
        ("year_from", "year_to"),
    ),
    ScienceDatabase(
        "geo",
        "GEO",
        "Gene Expression Omnibus: expression and other functional-genomics "
        "series (GSE), curated datasets (GDS), platforms (GPL) and samples.",
        ("biology",),
        "dataset",
        "Free text or Entrez syntax (add gse[ETYP] for series only); one "
        "accession (GSE12345) finds that record. organism_id is an NCBI "
        "taxon id.",
        ("organism_id", "year_from", "year_to"),
    ),
)

_CROSSREF_SELECT = (
    "DOI,title,type,issued,published,container-title,author,publisher,"
    "is-referenced-by-count,updated-by,update-to"
)
#: Crossref refuses an ``offset`` past this; deeper paging needs its cursor,
#: which drops relevance order.
_CROSSREF_MAX_OFFSET = 10_000
_WORK_TYPE = re.compile(r"[a-z][a-z-]{0,49}")
_PMID = re.compile(r"(?i)(?:pmid:?\s*)?([1-9][0-9]{0,8})")
_PMCID = re.compile(r"(?i)(?:pmcid:?\s*)?(pmc[0-9]{1,10})")
_GEO_ACCESSION = re.compile(r"(?i)(?:GSE|GDS|GPL|GSM)[0-9]{1,9}")
_TAGS = re.compile(r"<[^>]+>")
_SNIPPET = 280


def _http_status(error: BaseException) -> int | None:
    """The HTTP status a failed fetch carried (urllib or requests), else None."""

    code = getattr(error, "code", None)
    if isinstance(code, int):
        return code
    response = getattr(error, "response", None)
    status = getattr(response, "status_code", None)
    return status if isinstance(status, int) else None


def _get(service: Any, url: str, timeout: float, label: str) -> Any:
    """One JSON answer; a refusal or an outage upstream raises with ``label``."""

    try:
        return service._json(url, timeout)
    except ScienceConnectorError:
        raise
    except Exception as error:  # noqa: BLE001 - classified, then re-raised
        status = _http_status(error)
        if status == 429:
            raise ScienceConnectorError(
                f"{label} rate limited the request (HTTP 429); this is not an "
                "empty result -- retry later"
            ) from error
        if status is not None and status >= 500:
            raise ScienceConnectorError(
                f"{label} is failing upstream (HTTP {status}); this is not an "
                "empty result -- retry later or use another source"
            ) from error
        raise


def _note(service: Any, text: str) -> None:
    note = getattr(service, "note", None)
    if callable(note):
        note(text)


def _clean(value: Any, limit: int = 1000) -> str:
    """Text without markup (titles carry ``<i>``), whitespace collapsed."""

    return _string(_TAGS.sub(" ", str(value or "")), limit)


def _first(values: Any) -> str:
    if isinstance(values, list):
        return str(values[0] or "") if values else ""
    return str(values or "")


def _year(value: Any) -> int | None:
    parts = value.get("date-parts") if isinstance(value, Mapping) else None
    if isinstance(parts, list) and parts and isinstance(parts[0], list):
        head = parts[0][0] if parts[0] else None
        if isinstance(head, int):
            return head
    return None


def _et_al(authors: list[str]) -> str:
    if not authors:
        return ""
    return authors[0] + (" et al." if len(authors) > 1 else "")


def _with_line(record: dict[str, Any], bits: list[Any]) -> dict[str, Any]:
    """``record`` with the one line the step card shows under its title."""

    line = " · ".join(str(bit) for bit in bits if bit not in (None, ""))
    return {**record, "snippet": _string(line, _SNIPPET)}


def _exact_doi(query: str) -> str | None:
    """The DOI ``query`` consists of (a DOI, ``doi:`` form or doi.org link)."""

    text = query.strip()
    if not text or any(ch.isspace() for ch in text):
        return None
    # One token that starts as a DOI is that DOI (normalize_doi drops only a
    # prefix, encoding, and trailing punctuation or wrapping), so a wrapped
    # DOI is still an exact lookup, never a relevance search.
    return normalize_doi(text)


def _offset(cursor: str, label: str, maximum: int | None = None) -> int:
    if not cursor:
        return 0
    try:
        value = int(cursor)
    except ValueError as error:
        raise ScienceConnectorError(
            f"{label} cursor must be a non-negative integer"
        ) from error
    if value < 0 or (maximum is not None and value > maximum):
        raise ScienceConnectorError(
            f"{label} cursor must be between 0 and {maximum or 'the hit count'}"
        )
    return value


# --------------------------------------------------------------------------- #
#  Crossref
# --------------------------------------------------------------------------- #
def _crossref_record(item: Mapping[str, Any]) -> dict[str, Any] | None:
    doi = _string(item.get("DOI"))
    if not doi:
        return None
    authors = []
    for author in item.get("author") or []:
        if not isinstance(author, Mapping):
            continue
        name = " ".join(
            part
            for part in (_string(author.get("given")), _string(author.get("family")))
            if part
        ) or _string(author.get("name"))
        if name:
            authors.append(name)
    status, updates = retraction_status(dict(item))
    notices = [
        {"type": _string(u.get("type")), "doi": _string(u.get("DOI"))}
        for u in item.get("update-to") or []
        if isinstance(u, Mapping)
    ]
    work_type = _string(item.get("type"))
    year = _year(item.get("published") or item.get("issued"))
    journal = _clean(_first(item.get("container-title")), 500)
    # R1-LIT-14: a preprint's journal version (in a full record; the keyword
    # search's `select` leaves `relation` out).
    published = published_version(dict(item))
    record = _record(
        doi,
        _clean(_first(item.get("title"))) or doi,
        "https://doi.org/" + quote_doi(doi),
        "work",
        {
            "doi": doi,
            "work_type": work_type,
            "year": year,
            "container_title": journal,
            "publisher": _string(item.get("publisher")),
            "authors": authors[:50],
            "cited_by_count": item.get("is-referenced-by-count"),
            "retraction": status if status != "none" else None,
            "updates": updates,
            "notice_for": notices,
            "published_doi": published,
        },
    )
    return _with_line(
        record,
        [
            # R1-LIT-12: a notice is not the work it updates; say so first.
            notice_line({"notice_for": notices}) or work_type.replace("-", " "),
            year,
            journal,
            _et_al(authors),
            status.replace("_", " ").upper() if status != "none" else "",
            f"published as {published}" if published else "",
        ],
    )


def search_crossref(
    service: Any,
    query: str,
    limit: int,
    cursor: str,
    filters: Mapping[str, Any],
    timeout: float,
):
    doi = _exact_doi(query)
    if doi:
        url = f"{CROSSREF_WORKS}/{quote_doi(doi)}"
        try:
            payload = _get(service, url, timeout, "Crossref")
        except Exception as error:  # noqa: BLE001 - a 404 is the answer
            if _http_status(error) != 404:
                raise
            _note(
                service,
                f"Crossref holds no record of DOI {doi} (HTTP 404). Another "
                "agency (DataCite, mEDRA) may hold it, or it does not exist: "
                "verify_dois reads its DataCite record (title, creators, "
                "year) and asks doi.org whether it is registered.",
            )
            return [], "", url
        message = payload.get("message") if isinstance(payload, Mapping) else None
        if not isinstance(message, Mapping):
            raise ScienceConnectorError("Crossref returned an unexpected result schema")
        record = _crossref_record(message)
        return ([record] if record else []), "", url

    offset = _offset(cursor, "Crossref", _CROSSREF_MAX_OFFSET)
    params: dict[str, Any] = {
        "query.bibliographic": query,
        "rows": limit,
        "offset": offset,
        "select": _CROSSREF_SELECT,
    }
    clauses = []
    if filters.get("year_from"):
        clauses.append(f"from-pub-date:{filters['year_from']}-01-01")
    if filters.get("year_to"):
        clauses.append(f"until-pub-date:{filters['year_to']}-12-31")
    work_type = str(filters.get("work_type") or "").strip().lower()
    if work_type:
        if not _WORK_TYPE.fullmatch(work_type):
            raise ScienceConnectorError(
                "work_type is a Crossref type such as journal-article, "
                "posted-content or book-chapter"
            )
        clauses.append(f"type:{work_type}")
    if clauses:
        params["filter"] = ",".join(clauses)
    url = f"{CROSSREF_WORKS}?{urllib.parse.urlencode(params)}"
    payload = _get(service, url, timeout, "Crossref")
    message = payload.get("message") if isinstance(payload, Mapping) else None
    items = message.get("items") if isinstance(message, Mapping) else None
    if not isinstance(items, list):
        raise ScienceConnectorError("Crossref returned an unexpected result schema")
    try:
        total = int(message.get("total-results") or 0)
    except (TypeError, ValueError) as error:
        raise ScienceConnectorError(
            "Crossref returned an unexpected result schema"
        ) from error
    results = []
    components = 0
    for item in items[:limit]:
        if not isinstance(item, Mapping):
            continue
        if item.get("type") == "component" and work_type != "component":
            components += 1
            continue
        record = _crossref_record(item)
        if record is not None:
            results.append(record)
    if components:
        _note(
            service,
            f"{components} supplementary-file record(s) (Crossref type "
            "'component') left out of this page",
        )
    reached = offset + len(items)
    next_cursor = (
        str(reached)
        if len(items) >= limit and reached < total and reached <= _CROSSREF_MAX_OFFSET
        else ""
    )
    return results, next_cursor, url


# --------------------------------------------------------------------------- #
#  Europe PMC (and the preprint servers' keyword search)
# --------------------------------------------------------------------------- #
def _with_years(expression: str, filters: Mapping[str, Any]) -> str:
    start, end = filters.get("year_from"), filters.get("year_to")
    if not start and not end:
        return expression
    return f"({expression}) AND PUB_YEAR:[{start or 1000} TO {end or 3000}]"


def _europepmc_rows(
    service: Any,
    expression: str,
    limit: int,
    cursor: str,
    timeout: float,
    label: str = "Europe PMC",
) -> tuple[list[Mapping[str, Any]], str, str]:
    params = {
        "query": expression,
        "format": "json",
        "resultType": "lite",
        "pageSize": limit,
        "cursorMark": cursor or "*",
    }
    url = f"{EUROPEPMC_REST}/search?{urllib.parse.urlencode(params)}"
    payload = _get(service, url, timeout, label)
    if isinstance(payload, Mapping) and payload.get("errMsg"):
        raise ScienceConnectorError(
            f"Europe PMC refused the query: {_string(payload.get('errMsg'))}"
        )
    result_list = payload.get("resultList") if isinstance(payload, Mapping) else None
    rows = result_list.get("result") if isinstance(result_list, Mapping) else None
    if not isinstance(rows, list):
        raise ScienceConnectorError("Europe PMC returned an unexpected result schema")
    rows = [row for row in rows[:limit] if isinstance(row, Mapping)]
    following = _string(payload.get("nextCursorMark"), 2000)
    next_cursor = (
        following
        if len(rows) >= limit and following and following != (cursor or "*")
        else ""
    )
    return rows, next_cursor, url


def _europepmc_expression(query: str) -> tuple[str, str]:
    """``(expression, the identifier it names or "")`` for a Europe PMC query."""

    text = query.strip()
    doi = _exact_doi(text)
    if doi:
        return f'DOI:"{doi}"', f"DOI {doi}"
    pmcid = _PMCID.fullmatch(text)
    if pmcid:
        value = pmcid.group(1).upper()
        return f"PMCID:{value}", value
    pmid = _PMID.fullmatch(text)
    if pmid:
        return f"EXT_ID:{pmid.group(1)} AND SRC:MED", f"PMID {pmid.group(1)}"
    return query, ""


def _pub_label(pub_type: str) -> str:
    """One readable type for the snippet out of Europe PMC's ``pubType`` list.

    The list mixes the article type with funding tags ("research support,
    non-u.s. gov't; research-article; journal article"); the attribute keeps
    all of it, the one-line summary names the type that says most.
    """
    kinds = [k.strip() for k in pub_type.split(";") if k.strip()]
    kinds = [k for k in kinds if not k.lower().startswith("research support")]
    for wanted in ("retract", "preprint", "review", "journal article"):
        for kind in kinds:
            if wanted in kind.lower():
                return kind
    return kinds[0] if kinds else ""


def _europepmc_record(row: Mapping[str, Any]) -> dict[str, Any] | None:
    source = _string(row.get("source"), 20)
    ident = _string(row.get("id"), 100)
    if not source or not ident:
        return None
    report = row.get("bookOrReportDetails")
    journal = _clean(row.get("journalTitle"), 500) or (
        _clean(report.get("publisher"), 500) if isinstance(report, Mapping) else ""
    )
    authors = _string(row.get("authorString"), 1000)
    first = authors.split(",", 1)[0].rstrip(".") if authors else ""
    open_access = row.get("isOpenAccess") == "Y"
    full_text = row.get("fullTextIdList")
    pub_type = _string(row.get("pubType"), 200)
    record = _record(
        f"{source}:{ident}",
        _clean(row.get("title")).rstrip(".") or f"{source}:{ident}",
        "https://europepmc.org/article/"
        + urllib.parse.quote(source, safe="")
        + "/"
        + urllib.parse.quote(ident, safe=""),
        "article",
        {
            "source": source,
            "pmid": _string(row.get("pmid"), 20),
            "pmcid": _string(row.get("pmcid"), 20),
            "doi": _string(row.get("doi")),
            "authors": authors,
            "journal": journal,
            "year": _string(row.get("pubYear"), 10),
            "pub_type": pub_type,
            "first_published": _string(row.get("firstPublicationDate"), 20),
            "is_open_access": open_access,
            "in_pmc": row.get("inPMC") == "Y",
            "cited_by_count": row.get("citedByCount"),
            "full_text_ids": (
                [_string(i, 40) for i in full_text.get("fullTextId") or []]
                if isinstance(full_text, Mapping)
                else []
            ),
        },
    )
    return _with_line(
        record,
        [
            _pub_label(pub_type),
            _string(row.get("pubYear"), 10),
            journal,
            f"{first} et al." if "," in authors else first,
            "open access" if open_access else "",
        ],
    )


def search_europepmc(
    service: Any,
    query: str,
    limit: int,
    cursor: str,
    filters: Mapping[str, Any],
    timeout: float,
):
    expression, identifier = _europepmc_expression(query)
    rows, next_cursor, url = _europepmc_rows(
        service, _with_years(expression, filters), limit, cursor, timeout
    )
    results = [record for row in rows if (record := _europepmc_record(row))]
    if identifier and not results and not cursor:
        _note(service, f"Europe PMC has no record of {identifier}")
    return results, next_cursor, url


def _preprint_from_europepmc(
    row: Mapping[str, Any], label: str
) -> dict[str, Any] | None:
    report = row.get("bookOrReportDetails")
    publisher = report.get("publisher") if isinstance(report, Mapping) else ""
    if str(publisher or "").lower() != label.lower():
        return None
    ident = _string(row.get("id"), 100)
    doi = _string(row.get("doi")).lower()
    if not doi and not ident:
        return None
    authors = _string(row.get("authorString"), 1000)
    first = authors.split(",", 1)[0].rstrip(".") if authors else ""
    posted = _string(row.get("firstPublicationDate"), 20)
    record = _record(
        doi or f"PPR:{ident}",
        _clean(row.get("title")).rstrip(".") or doi or ident,
        (
            "https://doi.org/" + quote_doi(doi)
            if doi
            else "https://europepmc.org/article/PPR/" + urllib.parse.quote(ident)
        ),
        "preprint",
        {
            "doi": doi,
            "server": label,
            "europepmc_id": ident,
            "authors": authors,
            "year": _string(row.get("pubYear"), 10),
            "posted": posted,
            "is_open_access": row.get("isOpenAccess") == "Y",
            "peer_reviewed": False,
        },
    )
    return _with_line(
        record,
        [
            f"{label} preprint",
            posted or _string(row.get("pubYear"), 10),
            f"{first} et al." if "," in authors else first,
            "not peer reviewed",
        ],
    )


def _preprint_from_server(
    versions: list[Mapping[str, Any]], label: str
) -> dict[str, Any] | None:
    def number(post: Mapping[str, Any]) -> int:
        try:
            return int(post.get("version") or 0)
        except (TypeError, ValueError):
            return 0

    ordered = sorted(versions, key=number)
    latest, first = ordered[-1], ordered[0]
    doi = _string(latest.get("doi")).lower()
    if not doi:
        return None
    published = _string(latest.get("published"))
    published = "" if published.upper() in ("", "NA") else published
    category = _string(latest.get("category"), 200)
    version = _string(latest.get("version"), 10)
    record = _record(
        doi,
        _clean(latest.get("title")) or doi,
        "https://doi.org/" + quote_doi(doi),
        "preprint",
        {
            "doi": doi,
            "server": label,
            "version": version,
            "versions": len(ordered),
            "posted": _string(latest.get("date"), 20),
            "first_posted": _string(first.get("date"), 20),
            "category": category,
            "license": _string(latest.get("license"), 100),
            "preprint_type": _string(latest.get("type"), 100),
            "authors": _string(latest.get("authors"), 1000),
            "published_doi": published,
            "abstract": _clean(latest.get("abstract"), 1500),
            "peer_reviewed": False,
        },
    )
    return _with_line(
        record,
        [
            f"{label} preprint v{version}" if version else f"{label} preprint",
            category,
            _string(latest.get("date"), 20),
            f"published as {published}" if published else "not peer reviewed",
        ],
    )


def _preprint_searcher(server: str, label: str) -> Callable[..., Any]:
    def search(
        service: Any,
        query: str,
        limit: int,
        cursor: str,
        filters: Mapping[str, Any],
        timeout: float,
    ):
        doi = _exact_doi(query)
        if doi:
            url = f"{BIORXIV_API}/{server}/{quote_doi(doi)}"
            payload = _get(service, url, timeout, label)
            collection = (
                payload.get("collection") if isinstance(payload, Mapping) else None
            )
            if not isinstance(collection, list):
                raise ScienceConnectorError(
                    f"{label} returned an unexpected result schema"
                )
            versions = [
                post
                for post in collection
                if isinstance(post, Mapping) and _string(post.get("doi"))
            ]
            if not versions:
                messages = payload.get("messages")
                status = (
                    _string(messages[0].get("status"), 200)
                    if isinstance(messages, list)
                    and messages
                    and isinstance(messages[0], Mapping)
                    else ""
                )
                _note(
                    service,
                    f"{label} has no preprint with DOI {doi}"
                    + (f" ({status})" if status else ""),
                )
                return [], "", url
            record = _preprint_from_server(versions, label)
            return ([record] if record else []), "", url
        expression = f'({query}) AND SRC:PPR AND PUBLISHER:"{label}"'
        rows, next_cursor, url = _europepmc_rows(
            service,
            _with_years(expression, filters),
            limit,
            cursor,
            timeout,
            # A DOI still reaches api.biorxiv.org when Europe PMC is down.
            label=f"Europe PMC (which {label} text search goes through)",
        )
        results = [
            record for row in rows if (record := _preprint_from_europepmc(row, label))
        ]
        return results, next_cursor, url

    search.__name__ = f"search_{server}"
    return search


search_biorxiv = _preprint_searcher("biorxiv", "bioRxiv")
search_medrxiv = _preprint_searcher("medrxiv", "medRxiv")


# --------------------------------------------------------------------------- #
#  GEO (NCBI E-utilities, db=gds)
# --------------------------------------------------------------------------- #
def _geo_files_url(link: str) -> str:
    """GEO's link to a record's files as an https URL, or ``""``.

    Judged by the parsed scheme and host, not by how the text begins.
    """

    try:
        parts = urllib.parse.urlsplit(link)
    except ValueError:  # e.g. an unclosed `[` in the host
        return ""
    if parts.scheme == "ftp" and parts.netloc == "ftp.ncbi.nlm.nih.gov":
        # NCBI serves the same tree over HTTPS, the only scheme a fetch takes.
        return urllib.parse.urlunsplit(parts._replace(scheme="https"))
    # The parsed form, so what is kept always begins with https:// (urlsplit drops
    # leading control characters and lowers the scheme; the text as given keeps them).
    return (
        urllib.parse.urlunsplit(parts)
        if parts.scheme == "https" and parts.netloc
        else ""
    )


def _geo_record(row: Mapping[str, Any]) -> dict[str, Any] | None:
    accession = _string(row.get("accession"), 40).upper()
    if not accession:
        return None
    platforms = [
        f"GPL{item.strip()}"
        for item in str(row.get("gpl") or "").split(";")
        if item.strip().isdigit()
    ]
    files_url = _geo_files_url(_string(row.get("ftplink"), 500))
    samples = row.get("n_samples")
    entry_type = _string(row.get("entrytype"), 20)
    organism = _string(row.get("taxon"), 300)
    data_type = _string(row.get("gdstype"), 300)
    published = _string(row.get("pdat"), 20)
    series = _string(row.get("gse"), 20)
    record = _record(
        accession,
        _clean(row.get("title")) or accession,
        GEO_RECORD + urllib.parse.quote(accession),
        "dataset",
        {
            "accession": accession,
            "entry_type": entry_type,
            "data_type": data_type,
            "organism": organism,
            "samples": samples if isinstance(samples, int) else None,
            "platforms": platforms,
            "series": (
                f"GSE{series}" if series.isdigit() and entry_type != "GSE" else ""
            ),
            "published": published,
            "supplementary_files": _string(row.get("suppfile"), 300),
            "pubmed_ids": [
                _string(item, 20) for item in row.get("pubmedids") or [] if item
            ],
            "bioproject": _string(row.get("bioproject"), 40),
            "files_url": files_url,
            "summary": _clean(row.get("summary"), 1500),
        },
    )
    return _with_line(
        record,
        [
            entry_type,
            organism,
            data_type,
            (
                f"{samples} sample{'' if samples == 1 else 's'}"
                if isinstance(samples, int)
                else ""
            ),
            published,
        ],
    )


def ncbi_term_notes(
    service: Any, result: Mapping[str, Any], found: bool, label: str = "GEO"
) -> bool:
    """Note the terms an E-utilities ``esearchresult`` searched without.

    NCBI drops a term it does not recognise and answers as if nothing was
    dropped; ``errorlist`` / ``warninglist`` are the only trace. True when a
    note was made.
    """
    noted = False
    errors = result.get("errorlist")
    warnings = result.get("warninglist")
    missing = (
        [_string(t, 100) for t in errors.get("phrasesnotfound") or [] if t]
        if isinstance(errors, Mapping)
        else []
    )
    ignored = []
    if isinstance(warnings, Mapping):
        for key in ("phrasesignored", "quotedphrasesnotfound"):
            ignored += [_string(t, 100) for t in warnings.get(key) or [] if t]
    if missing and found:
        _note(
            service,
            f"{label} did not recognise "
            + ", ".join(missing)
            + " and searched without "
            + ("it" if len(missing) == 1 else "them"),
        )
        noted = True
    if ignored:
        _note(service, f"{label} ignored " + ", ".join(ignored))
        noted = True
    return noted


def search_geo(
    service: Any,
    query: str,
    limit: int,
    cursor: str,
    filters: Mapping[str, Any],
    timeout: float,
):
    text = query.strip()
    accession = text.upper() if _GEO_ACCESSION.fullmatch(text) else ""
    term = f"{accession}[ACCN]" if accession else query
    organism_id = str(filters.get("organism_id") or "").strip()
    if organism_id:
        if not organism_id.isdigit():
            raise ScienceConnectorError("organism_id must contain digits only")
        term = f"({term}) AND txid{organism_id}[Organism:noexp]"
    start = 0 if accession else _offset(cursor, "GEO")
    params: dict[str, Any] = {
        "db": "gds",
        "term": term,
        # An accession's own record shares its [ACCN] hit with linked ones.
        "retmax": 20 if accession else limit,
        "retstart": start,
        "retmode": "json",
    }
    if filters.get("year_from") or filters.get("year_to"):
        params.update(
            datetype="pdat",
            mindate=str(filters.get("year_from") or 1000),
            maxdate=str(filters.get("year_to") or 3000),
        )
    search_url = f"{NCBI_EUTILS}/esearch.fcgi?{urllib.parse.urlencode(params)}"
    search = _get(service, search_url, timeout, "GEO")
    result = search.get("esearchresult") if isinstance(search, Mapping) else None
    if isinstance(result, Mapping) and result.get("ERROR"):
        raise ScienceConnectorError(
            f"GEO refused the query: {_string(result.get('ERROR'))}"
        )
    raw_ids = result.get("idlist") if isinstance(result, Mapping) else None
    if not isinstance(result, Mapping) or not isinstance(raw_ids, list):
        raise ScienceConnectorError("GEO returned an unexpected search schema")
    try:
        count = int(result.get("count") or 0)
    except (TypeError, ValueError) as error:
        raise ScienceConnectorError("GEO returned an unexpected search schema") from (
            error
        )
    ids = [str(item) for item in raw_ids if str(item).isdigit()]
    ncbi_term_notes(service, result, bool(ids))
    if not ids:
        if accession:
            _note(service, f"GEO has no record {accession}")
        return [], "", search_url
    summary_url = f"{NCBI_EUTILS}/esummary.fcgi?" + urllib.parse.urlencode(
        {"db": "gds", "id": ",".join(ids), "retmode": "json"}
    )
    summary = _get(service, summary_url, timeout, "GEO")
    payload = summary.get("result") if isinstance(summary, Mapping) else None
    if not isinstance(payload, Mapping):
        raise ScienceConnectorError("GEO returned an unexpected summary schema")
    results = []
    for uid in ids:
        row = payload.get(uid)
        record = _geo_record(row) if isinstance(row, Mapping) else None
        if record is None or (accession and record["id"] != accession):
            continue
        results.append(record)
    if accession and not results:
        _note(service, f"GEO has no record {accession}")
    next_cursor = (
        str(start + len(ids)) if not accession and start + len(ids) < count else ""
    )
    return results[:limit], next_cursor, search_url


MORE_SEARCHERS: dict[str, Callable[..., Any]] = {
    "crossref": search_crossref,
    "europepmc": search_europepmc,
    "biorxiv": search_biorxiv,
    "medrxiv": search_medrxiv,
    "geo": search_geo,
}


__all__ = [
    "MORE_DATABASES",
    "MORE_SEARCHERS",
    "search_biorxiv",
    "search_crossref",
    "search_europepmc",
    "search_geo",
    "search_medrxiv",
]
