"""Open-access full text for a list of DOIs, one summary row each (H-72).

A literature task read abstracts only: the publishers' pages were outside the
allowlist and ``web_fetch`` reads one URL at a time, so a "methods compared"
column was filled from abstracts and memory. The open-access copies of most
biomedical papers sit on hosts already on the literature allowlist:

1. one Europe PMC search for the whole list maps each DOI to its PMC or
   preprint (PPR) id, open-access flag, title, journal and abstract;
2. per DOI, the first full text that answers: Europe PMC ``fullTextXML``, the
   same PMC article from NCBI ``efetch`` (Europe PMC's full-text endpoint
   answers HTTP 500 for hours at a time), then, for a bioRxiv / medRxiv DOI
   (``10.1101/``, or ``10.64898/`` for one posted since openRxiv took the
   servers over), the JATS file named by ``api.biorxiv.org``;
3. otherwise the abstract, and the row says so.

The JATS body is reduced to headed plain text. Each row says which source
answered, at which level (``full_text`` / ``abstract`` / ``none``), the section
headings, and, for each ``find`` term, how often it occurs with a few short
snippets, so the model can compare papers from one table.

``fetch`` is the Host's guarded fetch port (egress, SSRF, size cap). Requests
for different DOIs run on a few threads, each in a copy of the caller's
context, so the Skill/egress context variables apply in every thread.
"""

from __future__ import annotations

import contextvars
import re
import urllib.parse
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from openai4s.host.literature import normalize_doi, quote_doi

Fetch = Callable[..., Any]

#: The most DOIs (or URLs) one batch call takes, and the threads it uses.
MAX_DOCUMENTS = 20
WORKERS = 4
#: The most text one row hands back (``summary=False``); ``find`` reads the
#: whole text (R1-LIT-15).
MAX_TEXT_CHARS = 400_000
EXCERPT_CHARS = 300
SNIPPET_CHARS = 110
SNIPPETS_PER_TERM = 3

EUROPEPMC_REST = "https://www.ebi.ac.uk/europepmc/webservices/rest"
NCBI_PMC_EFETCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi"
BIORXIV_API = "https://api.biorxiv.org/details"
#: The DOI prefixes bioRxiv and medRxiv register under: Cold Spring Harbor
#: Laboratory's, and openRxiv's for preprints posted since it took them over.
PREPRINT_DOI_PREFIXES = ("10.1101/", "10.64898/")


def _local(tag: Any) -> str:
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def _words(element: Any) -> str:
    if element is None:
        return ""
    return " ".join("".join(element.itertext()).split())


_DOCTYPE = re.compile(r"<!DOCTYPE[^\[>]*(?:\[[^\]]*\])?\s*>", re.I)


def jats_text(xml: str) -> dict[str, Any]:
    """``{title, abstract, sections, text}`` from a JATS article, or ``{error}``.

    Headings become ``#`` lines and paragraphs plain text; figures, tables and
    references are left out. A document that declares its own entities is
    refused rather than expanded.
    """

    if re.search(r"<!ENTITY", xml[:20_000], re.I):
        return {"error": "refused: the XML declares its own entities"}
    try:
        root = ET.fromstring(_DOCTYPE.sub("", xml, count=1).strip())
    except ET.ParseError as error:
        return {"error": f"not JATS XML ({error})"}
    article = root if _local(root.tag) == "article" else None
    if article is None:
        article = next((e for e in root.iter() if _local(e.tag) == "article"), None)
    if article is None:
        return {"error": "no <article> in the XML"}

    def first(parent: Any, *path: str) -> Any:
        node = parent
        for name in path:
            node = next((e for e in node.iter() if _local(e.tag) == name), None)
            if node is None:
                return None
        return node

    meta = first(article, "front", "article-meta")
    title = _words(first(meta, "article-title")) if meta is not None else ""
    abstract_node = first(meta, "abstract") if meta is not None else None
    abstract = _words(abstract_node)
    lines: list[str] = []
    sections: list[str] = []
    paragraphs = 0

    def walk(node: Any, depth: int) -> None:
        nonlocal paragraphs
        for child in node:
            tag = _local(child.tag)
            if tag == "p":
                text = _words(child)
                if text:
                    lines.append(text)
                    paragraphs += 1
            elif tag == "sec":
                heading = _words(
                    next((c for c in child if _local(c.tag) == "title"), None)
                )
                if heading:
                    lines.append("#" * min(depth + 2, 4) + " " + heading)
                    if depth == 0:
                        sections.append(heading)
                walk(child, depth + 1)

    body = first(article, "body")
    if body is not None:
        walk(body, 0)
    if not paragraphs:
        # NCBI answers a PMC article whose publisher withholds the XML with
        # its front matter only: a title alone is not the full text.
        return {"error": "no body text (front matter only)"}
    text = "\n".join(([f"# {title}"] if title else []) + lines)
    return {"title": title, "abstract": abstract, "sections": sections, "text": text}


def _get(fetch: Fetch, url: str, timeout: float, fmt: str) -> tuple[Any, str | None]:
    try:
        result = fetch(url, fmt=fmt, timeout=timeout, max_chars=4_000_000)
    except Exception as error:  # noqa: BLE001 - one request's failure is data
        return None, f"{type(error).__name__}: {error}"
    if not isinstance(result, dict):
        return None, "no answer"
    if result.get("error"):
        return None, str(result["error"])
    if fmt == "json":
        if "json" in result:
            return result["json"], None
        return None, str(result.get("json_error") or "the answer was not JSON")
    return str(result.get("content") or ""), None


def europepmc_records(
    fetch: Fetch, dois: list[str], timeout: float
) -> tuple[dict[str, dict], str | None]:
    """{lower-case DOI: Europe PMC record} from one search, and its error."""

    if not dois:
        return {}, None
    query = " OR ".join(f'DOI:"{doi}"' for doi in dois)
    params = urllib.parse.urlencode(
        {
            "query": query,
            "format": "json",
            "resultType": "core",
            "pageSize": max(len(dois) * 2, 25),
        }
    )
    data, error = _get(fetch, f"{EUROPEPMC_REST}/search?{params}", timeout, "json")
    if error:
        return {}, f"Europe PMC search: {error}"
    records: dict[str, dict] = {}
    results = ((data or {}).get("resultList") or {}).get("result") or []
    for record in results:
        doi = str(record.get("doi") or "").lower()
        # The peer-reviewed record wins over its preprint for the same DOI.
        if doi and (doi not in records or record.get("pmcid")):
            records[doi] = record
    return records, None


def _full_text_ids(record: dict) -> list[str]:
    ids = list(((record.get("fullTextIdList") or {}).get("fullTextId")) or [])
    if record.get("pmcid") and record["pmcid"] not in ids:
        ids.insert(0, record["pmcid"])
    return [str(i) for i in ids if re.fullmatch(r"(?:PMC|PPR)\d+", str(i))]


def _biorxiv_record(
    fetch: Fetch, doi: str, timeout: float, tried: list[str]
) -> dict | None:
    for server in ("biorxiv", "medrxiv"):
        url = f"{BIORXIV_API}/{server}/{quote_doi(doi)}"
        data, error = _get(fetch, url, timeout, "json")
        if error:
            tried.append(f"{server} details: {error}")
            continue
        posts = (data or {}).get("collection") or []
        if posts:
            return {**posts[-1], "_server": server}
        tried.append(f"{server} details: no such preprint")
    return None


def _matches(text: str, terms: list[str]) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for term in terms:
        hits = list(re.finditer(re.escape(term), text, re.I))
        snippets = []
        for hit in hits[:SNIPPETS_PER_TERM]:
            start = max(0, hit.start() - SNIPPET_CHARS)
            end = min(len(text), hit.end() + SNIPPET_CHARS)
            snippets.append(" ".join(text[start:end].split()))
        found[term] = {"count": len(hits), "snippets": snippets}
    return found


def _document_row(
    fetch: Fetch,
    doi: str,
    record: dict | None,
    *,
    timeout: float,
    search_error: str | None = None,
) -> dict[str, Any]:
    tried: list[str] = []
    row: dict[str, Any] = {"doi": doi}
    if record:
        row.update(
            title=str(record.get("title") or "").rstrip("."),
            year=str(record.get("pubYear") or ""),
            journal=str(
                record.get("journalTitle")
                or ((record.get("journalInfo") or {}).get("journal") or {}).get("title")
                or (record.get("bookOrReportDetails") or {}).get("publisher")
                or ""
            ),
            open_access=record.get("isOpenAccess") == "Y",
        )
        if record.get("pmcid"):
            row["pmcid"] = record["pmcid"]

    parsed: dict[str, Any] | None = None
    for ident in _full_text_ids(record or {}):
        xml, error = _get(
            fetch, f"{EUROPEPMC_REST}/{ident}/fullTextXML", timeout, "html"
        )
        if error is None and xml:
            candidate = jats_text(xml)
            if candidate.get("text") and "error" not in candidate:
                parsed, row["source"] = candidate, "europepmc"
                break
            error = candidate.get("error") or "no body text"
        tried.append(f"europepmc {ident}: {error}")
        if ident.startswith("PMC"):
            params = urllib.parse.urlencode({"db": "pmc", "id": ident[3:]})
            xml, error = _get(fetch, f"{NCBI_PMC_EFETCH}?{params}", timeout, "html")
            if error is None and xml:
                candidate = jats_text(xml)
                if candidate.get("text") and "error" not in candidate:
                    parsed, row["source"] = candidate, "pmc"
                    break
                error = candidate.get("error") or "no body text"
            tried.append(f"pmc {ident}: {error}")

    preprint = None
    if parsed is None and doi.lower().startswith(PREPRINT_DOI_PREFIXES):
        preprint = _biorxiv_record(fetch, doi, timeout, tried)
        if preprint:
            row["title"] = row.get("title") or str(preprint.get("title") or "")
            row["year"] = row.get("year") or str(preprint.get("date") or "")[:4]
            row["journal"] = row.get("journal") or str(preprint.get("server") or "")
            if preprint.get("published") not in (None, "", "NA"):
                row["published_doi"] = preprint["published"]
            jats_url = str(preprint.get("jatsxml") or "")
            if jats_url.startswith("https://"):
                xml, error = _get(fetch, jats_url, timeout, "html")
                if error is None and xml:
                    candidate = jats_text(xml)
                    if candidate.get("text") and "error" not in candidate:
                        parsed, row["source"] = candidate, preprint["_server"]
                    else:
                        error = candidate.get("error") or "no body text"
                if parsed is None:
                    tried.append(f"{preprint['_server']} full text: {error}")

    if parsed is not None:
        row["text_level"] = "full_text"
        row["title"] = row.get("title") or parsed["title"]
        row["sections"] = parsed["sections"]
        row["abstract"] = parsed["abstract"]
        row["text"] = parsed["text"]
    else:
        abstract = ""
        if record and record.get("abstractText"):
            abstract, row["source"] = str(record["abstractText"]), "europepmc"
        elif preprint and preprint.get("abstract"):
            abstract, row["source"] = str(preprint["abstract"]), preprint["_server"]
        abstract = " ".join(re.sub(r"<[^>]+>", " ", abstract).split())
        row["text_level"] = "abstract" if abstract else "none"
        row["abstract"] = abstract
        row["text"] = abstract
        if not record and not preprint:
            # A failed search says nothing about whether the paper is there.
            tried.append(
                search_error or "not in Europe PMC (no open-access copy found)"
            )
    if tried and row["text_level"] != "full_text":
        row["tried"] = tried
    return row


def cut_sentence(returned: int, total: int, *, find_covers_all: bool = True) -> str:
    """The sentence a cut text ends with (R1-LIT-15)."""

    scope = (
        "`find` counts cover the whole text"
        if find_covers_all
        else "`find` counts cover only this part"
    )
    return (
        f"\n\n[Text cut here: {returned:,} of {total:,} characters returned. "
        "The rest of this document is not in this text, so do not conclude "
        f"that it lacks something; {scope}. Ask again with a larger max_chars "
        "to read on.]"
    )


def _finish(row: dict, find: list[str], summary: bool, max_chars: int) -> dict:
    # R1-LIT-15: `find` and `chars` see the whole text; only the text handed
    # back is cut, and a cut is flagged with both lengths and said in the
    # text itself. `total_chars` already set means the text arrived cut.
    text = str(row.pop("text", "") or "")
    abstract = str(row.pop("abstract", "") or "")
    row["ok"] = row.get("text_level") in ("full_text", "abstract") or bool(
        row.get("ok")
    )
    arrived_cut = bool(row.get("truncated"))
    total = max(int(row.get("total_chars") or 0), len(text))
    row["chars"] = total
    if arrived_cut:
        # What `find` and the excerpt saw of a document that came cut.
        row.update(total_chars=total, read_chars=len(text))
    row["excerpt"] = (abstract or text)[:EXCERPT_CHARS]
    if find:
        row["matches"] = _matches(text, find)
    if not summary:
        keep = min(max(0, int(max_chars)), MAX_TEXT_CHARS)
        returned = text[:keep]
        if len(returned) < total:
            row.update(truncated=True, total_chars=total, returned_chars=len(returned))
            row["text_truncated"] = True
            returned += cut_sentence(
                len(returned), total, find_covers_all=not arrived_cut
            )
        row["text"] = returned
    return row


def fetch_documents(
    dois: list[Any],
    *,
    fetch: Fetch,
    find: list[str] | None = None,
    summary: bool = True,
    max_chars: int = 20_000,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """One row per DOI: the best open-access text, at which level, and matches."""

    items = [dois] if isinstance(dois, str) else list(dois or [])
    if not items:
        return {"error": "give at least one DOI"}
    if len(items) > MAX_DOCUMENTS:
        return {
            "error": f"at most {MAX_DOCUMENTS} DOIs per call; got {len(items)}. "
            "Call it again for the rest."
        }
    terms = [str(t) for t in (find or []) if str(t).strip()]
    normalized = [normalize_doi(item) for item in items]
    records, search_error = europepmc_records(
        fetch, sorted({d for d in normalized if d}), timeout
    )

    def one(index: int) -> dict[str, Any]:
        doi = normalized[index]
        if doi is None:
            return {
                "doi": str(items[index]),
                "ok": False,
                "text_level": "none",
                "error": "not a DOI (a DOI looks like 10.1234/abc)",
            }
        row = _document_row(
            fetch,
            doi,
            records.get(doi.lower()),
            timeout=timeout,
            search_error=search_error,
        )
        if search_error:
            row["search_error"] = search_error
        return _finish(row, terms, summary, max_chars)

    with ThreadPoolExecutor(max_workers=min(WORKERS, len(items))) as pool:
        futures = [
            pool.submit(contextvars.copy_context().run, one, index)
            for index in range(len(items))
        ]
        rows = [future.result() for future in futures]
    return summarize(rows, terms)


def summarize(rows: list[dict], terms: list[str]) -> dict[str, Any]:
    """The batch answer: the rows and how many reached each text level."""

    return {
        "results": rows,
        "count": len(rows),
        "full_text": sum(1 for r in rows if r.get("text_level") == "full_text"),
        "abstract_only": sum(1 for r in rows if r.get("text_level") == "abstract"),
        "pages": sum(1 for r in rows if r.get("text_level") == "page"),
        "none": sum(1 for r in rows if r.get("text_level") == "none"),
        "find": terms,
    }


def url_row(
    url: str,
    result: Any,
    *,
    find: list[str],
    summary: bool,
    max_chars: int,
) -> dict[str, Any]:
    """The summary row of one ``web_fetch`` answer, for the URL form."""

    if not isinstance(result, dict) or result.get("error"):
        error = result.get("error") if isinstance(result, dict) else str(result)
        return {"url": url, "ok": False, "text_level": "none", "error": str(error)}
    text = str(result.get("content") or "")
    heading = re.search(r"^#\s+(.+)$", text, re.M)
    row: dict[str, Any] = {
        "url": url,
        "final_url": result.get("url") or url,
        "ok": True,
        "text_level": "page",
        "title": heading.group(1).strip()[:200] if heading else "",
        "content_type": result.get("content_type") or "",
    }
    if result.get("truncated"):
        # web_fetch cut the page: `total_chars` is the whole page's length.
        row.update(truncated=True, total_chars=int(result.get("total_chars") or 0))
    return _finish({**row, "text": text}, find, summary, max_chars)


__all__ = [
    "MAX_DOCUMENTS",
    "cut_sentence",
    "fetch_documents",
    "jats_text",
    "summarize",
    "url_row",
]
