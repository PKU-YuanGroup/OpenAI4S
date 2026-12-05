"""H-58: Crossref, Europe PMC, bioRxiv / medRxiv and GEO are science sources.

``science_search`` reached thirteen databases and none of the ones a
literature or expression task needs most. The five sources added here answer
from responses recorded on 2026-12-02 (``tests/science_more_recorded.py``),
served through a fake fetch, so the suite stays offline.

What each test pins is one of the module's promises: an identifier finds
exactly its record or says it is not there (a made-up DOI or accession never
reads as "found"), an upstream outage is an error and never "no results", what
a search left out is said, and every record has a title, a link and one line.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse

import pytest

from openai4s import host_dispatch
from openai4s.host import science_more, science_sources
from openai4s.host.science import ScienceConnectorError, ScienceConnectorService
from openai4s.tools.science import ScienceListDatabasesTool, ScienceSearchTool
from tests import literature_recorded as lit
from tests import science_more_recorded as rec

pytestmark = pytest.mark.stubbed_backend

NEW = ("crossref", "europepmc", "biorxiv", "medrxiv", "geo")
MADE_UP_DOI = "10.99999/zz-not-a-real-doi-0001"


class _Fetch:
    """Answer each URL from a table; record every URL asked for."""

    def __init__(self, table):
        self.table = table
        self.calls: list[str] = []

    def __call__(self, url, fmt, timeout, max_chars):
        self.calls.append(url)
        for prefix, answer in self.table:
            if url.startswith(prefix):
                if isinstance(answer, BaseException):
                    raise answer
                return json.dumps(answer)
        raise AssertionError(f"unexpected request {url}")


def _http_error(url, code):
    return urllib.error.HTTPError(url, code, "upstream", {}, None)


def _search(table, database, query, **kwargs):
    fetch = _Fetch(table)
    service = ScienceConnectorService(
        fetch=fetch, extra_sources=True, disabled=frozenset()
    )
    return service.search(database, query, **kwargs), fetch.calls


def _query(url):
    return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))


def _card_ready(result):
    for record in result["results"]:
        assert record["title"] and record["url"].startswith("https://"), record
        assert record["snippet"] and len(record["snippet"]) <= 280, record


# --------------------------------------------------------------------------- #
#  catalogue
# --------------------------------------------------------------------------- #
def test_the_five_sources_are_listed_offered_and_switchable(monkeypatch):
    monkeypatch.setenv("OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS", "0")
    listed = ScienceListDatabasesTool().execute(None, {"domain": "all"})
    ids = [row["id"] for row in listed["databases"]]
    assert set(NEW) <= set(ids)
    assert listed["count"] == 15  # the ten first-batch sources and these five

    literature = ScienceListDatabasesTool().execute(None, {"domain": "literature"})
    assert {"crossref", "europepmc", "biorxiv", "medrxiv"} <= {
        row["id"] for row in literature["databases"]
    }
    geo = next(row for row in listed["databases"] if row["id"] == "geo")
    assert geo["filters"] == ["organism_id", "year_from", "year_to"]

    from openai4s.tools.native import control_tool_specs

    (spec,) = control_tool_specs([ScienceSearchTool()])
    assert set(NEW) <= set(spec.input_schema["properties"]["database"]["enum"])
    assert set(NEW) <= set(science_sources.known_source_ids())

    service = ScienceConnectorService(fetch=_Fetch([]), disabled=frozenset({"geo"}))
    assert "geo" not in {row["id"] for row in service.list_databases()["databases"]}
    with pytest.raises(ScienceConnectorError, match="switched off"):
        service.search("geo", "GSE1")


# --------------------------------------------------------------------------- #
#  Crossref
# --------------------------------------------------------------------------- #
def test_crossref_ranks_by_relevance_pages_by_offset_and_drops_components():
    result, calls = _search(
        [(rec.CROSSREF_QUERY_URL, rec.CROSSREF_QUERY)],
        "crossref",
        "prime editing off-target",
        limit=3,
    )
    (url,) = calls
    assert url == rec.CROSSREF_QUERY_URL
    params = _query(url)
    assert params["query.bibliographic"] == "prime editing off-target"
    assert params["offset"] == "0" and "cursor" not in params
    assert "mailto" not in params  # the network layer alone adds one, if saved

    assert [r["id"] for r in result["results"]] == [
        "10.1007/978-1-0716-5667-9_16",
        "10.3390/cells15050438",
    ]
    assert "1 supplementary-file record(s)" in result["note"]
    assert result["next_cursor"] == "3"
    first = result["results"][0]
    assert first["url"] == "https://doi.org/10.1007/978-1-0716-5667-9_16"
    assert first["snippet"].startswith("book chapter · 2026 · Methods in Molecular")
    _card_ready(result)


def test_crossref_reads_a_doi_exactly_and_says_when_it_holds_none():
    work_url = "https://api.crossref.org/works/10.1038/s41586-019-1711-4"
    result, calls = _search(
        [(work_url, rec.CROSSREF_WORK)], "crossref", "doi:10.1038/s41586-019-1711-4"
    )
    assert calls == [work_url]
    (record,) = result["results"]
    assert record["title"].startswith("Search-and-replace genome editing")
    assert record["attributes"]["year"] == 2019
    assert "note" not in result

    missing_url = f"https://api.crossref.org/works/{MADE_UP_DOI}"
    result, calls = _search(
        [(missing_url, _http_error(missing_url, 404))], "crossref", MADE_UP_DOI
    )
    # A relevance search would have ranked unrelated works first.
    assert calls == [missing_url]
    assert result["results"] == [] and result["count"] == 0
    assert f"Crossref holds no record of DOI {MADE_UP_DOI}" in result["note"]


def test_crossref_names_a_retraction_on_the_record_and_its_line():
    wakefield = "10.1016/S0140-6736(97)11096-0"
    url = "https://api.crossref.org/works/10.1016/S0140-6736%2897%2911096-0"
    result, _calls = _search([(url, lit.CROSSREF_WORK)], "crossref", wakefield)
    (record,) = result["results"]
    assert record["attributes"]["retraction"] == "retracted"
    assert record["snippet"].endswith("RETRACTED")


@pytest.mark.parametrize("code", [429, 503])
def test_an_upstream_failure_is_an_error_not_an_empty_result(code):
    url = "https://api.crossref.org/works?"
    with pytest.raises(ScienceConnectorError, match=f"HTTP {code}.*not an empty"):
        _search([(url, _http_error(url, code))], "crossref", "base editing")


# --------------------------------------------------------------------------- #
#  Europe PMC
# --------------------------------------------------------------------------- #
_EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search?"


def test_europepmc_searches_lite_records_with_a_cursor():
    result, (url,) = _search(
        [(_EPMC, rec.EUROPEPMC_QUERY)], "europepmc", "prime editing off-target", limit=3
    )
    params = _query(url)
    assert params["query"] == "prime editing off-target"
    assert params["resultType"] == "lite" and params["cursorMark"] == "*"
    assert "email" not in params
    first = result["results"][0]
    assert first["id"] == "MED:43015552"
    assert first["url"] == "https://europepmc.org/article/MED/43015552"
    assert first["attributes"]["doi"] == "10.1007/978-1-0716-5667-9_16"
    assert first["snippet"].startswith("journal article · 2027 · Methods Mol Biol")
    assert result["next_cursor"] == rec.EUROPEPMC_QUERY["nextCursorMark"]
    _card_ready(result)


def test_europepmc_names_one_article_type_on_the_line_and_keeps_them_all():
    # The shape Europe PMC answered live for a funded Nature article.
    pub_type = (
        "research support, non-u.s. gov't; research-article; "
        "research support, u.s. gov't, non-p.h.s.; journal article"
    )
    row = dict(rec.EUROPEPMC_QUERY["resultList"]["result"][0], pubType=pub_type)
    answer = dict(rec.EUROPEPMC_QUERY, resultList={"result": [row]})
    result, _ = _search([(_EPMC, answer)], "europepmc", "prime editing", limit=1)
    (record,) = result["results"]
    assert record["snippet"].startswith("journal article · ")
    assert "research support" not in record["snippet"]
    assert record["attributes"]["pub_type"] == pub_type


@pytest.mark.parametrize(
    "query, expression",
    [
        (MADE_UP_DOI, f'DOI:"{MADE_UP_DOI}"'),
        ("PMC99999999", "PMCID:PMC99999999"),
        ("PMID: 999999999", "EXT_ID:999999999 AND SRC:MED"),
    ],
)
def test_europepmc_looks_an_identifier_up_and_says_when_it_is_absent(query, expression):
    result, (url,) = _search([(_EPMC, rec.EUROPEPMC_NO_DOI)], "europepmc", query)
    assert _query(url)["query"] == expression
    assert result["results"] == []
    assert result["note"].startswith("Europe PMC has no record of ")


def test_europepmc_year_filters_and_an_outage():
    _result, (url,) = _search(
        [(_EPMC, rec.EUROPEPMC_QUERY)],
        "europepmc",
        "base editing",
        filters={"year_from": 2020},
    )
    assert _query(url)["query"] == "(base editing) AND PUB_YEAR:[2020 TO 3000]"
    with pytest.raises(ScienceConnectorError, match="Europe PMC is failing upstream"):
        _search([(_EPMC, _http_error(_EPMC, 503))], "europepmc", "base editing")


# --------------------------------------------------------------------------- #
#  bioRxiv / medRxiv
# --------------------------------------------------------------------------- #
def test_a_preprint_text_search_goes_through_europe_pmcs_preprint_index():
    result, (url,) = _search(
        [(_EPMC, rec.EUROPEPMC_BIORXIV)], "biorxiv", "prime editing", limit=3
    )
    assert _query(url)["query"] == '(prime editing) AND SRC:PPR AND PUBLISHER:"bioRxiv"'
    first = result["results"][0]
    assert first["id"] == "10.64898/2026.10.28.762453"
    assert first["type"] == "preprint"
    assert first["attributes"]["server"] == "bioRxiv"
    assert first["attributes"]["peer_reviewed"] is False
    assert first["snippet"].startswith("bioRxiv preprint · 2026-10-28")
    assert first["snippet"].endswith("not peer reviewed")
    _card_ready(result)

    # The same index answers medRxiv only for its own preprints.
    result, (url,) = _search(
        [(_EPMC, rec.EUROPEPMC_BIORXIV)], "medrxiv", "prime editing", limit=3
    )
    assert 'PUBLISHER:"medRxiv"' in _query(url)["query"]
    assert result["results"] == []

    with pytest.raises(ScienceConnectorError, match="which bioRxiv text search"):
        _search([(_EPMC, _http_error(_EPMC, 503))], "biorxiv", "prime editing")


def test_a_preprint_doi_is_read_from_the_server_with_every_version():
    url = "https://api.biorxiv.org/details/biorxiv/10.1101/2020.03.22.002386"
    result, calls = _search(
        [(url, lit.BIORXIV_DETAILS)], "biorxiv", "10.1101/2020.03.22.002386"
    )
    assert calls == [url]
    (record,) = result["results"]
    assert record["attributes"]["version"] == "3"
    assert record["attributes"]["versions"] == 3
    assert record["attributes"]["first_posted"] == "2020-03-22"
    assert record["attributes"]["published_doi"] == "10.1038/s41586-020-2286-9"
    assert record["snippet"] == (
        "bioRxiv preprint v3 · systems biology · 2020-03-27 · "
        "published as 10.1038/s41586-020-2286-9"
    )

    # The 10.64898 prefix openRxiv uses since late 2025 is a DOI like any other.
    url = "https://api.biorxiv.org/details/biorxiv/10.64898/2026.10.28.762453"
    result, _ = _search(
        [(url, rec.BIORXIV_NEW_PREFIX)], "biorxiv", "10.64898/2026.10.28.762453"
    )
    assert result["results"][0]["snippet"].endswith("not peer reviewed")

    url = "https://api.biorxiv.org/details/medrxiv/10.1101/2020.04.14.20062463"
    result, _ = _search(
        [(url, rec.MEDRXIV_DETAILS)], "medrxiv", "10.1101/2020.04.14.20062463"
    )
    assert result["results"][0]["attributes"]["server"] == "medRxiv"
    _card_ready(result)


def test_a_made_up_preprint_doi_is_said_to_be_absent_and_a_429_is_an_error():
    url = "https://api.biorxiv.org/details/medrxiv/10.1101/2099.01.01.999999"
    result, _ = _search(
        [(url, rec.MEDRXIV_NOT_FOUND)], "medrxiv", "10.1101/2099.01.01.999999"
    )
    assert result["results"] == []
    assert result["note"] == (
        "medRxiv has no preprint with DOI 10.1101/2099.01.01.999999 (no posts found)"
    )
    with pytest.raises(ScienceConnectorError, match="bioRxiv rate limited"):
        _search(
            [(url.replace("medrxiv", "biorxiv"), _http_error(url, 429))],
            "biorxiv",
            "10.1101/2099.01.01.999999",
        )


# --------------------------------------------------------------------------- #
#  GEO
# --------------------------------------------------------------------------- #
_ESEARCH = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?"
_ESUMMARY = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?"


def test_geo_searches_series_and_reads_their_summaries():
    result, calls = _search(
        [(_ESEARCH, rec.GEO_SEARCH), (_ESUMMARY, rec.GEO_SUMMARY)],
        "geo",
        "pancreatic cancer single cell",
        limit=3,
    )
    assert calls[0] == rec.GEO_SEARCH_URL
    assert "tool" not in _query(calls[0]) and "email" not in _query(calls[0])
    assert _query(calls[1])["id"] == "200311616,200310925,200350430"
    first = result["results"][0]
    assert first["id"] == "GSE311616"
    assert first["url"] == (
        "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE311616"
    )
    attributes = first["attributes"]
    assert attributes["organism"] == "Homo sapiens"
    assert attributes["platforms"] == ["GPL24676"]
    assert attributes["files_url"].startswith(
        "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE311nnn/GSE311616/"
    )
    assert first["snippet"] == (
        "GSE · Homo sapiens · Expression profiling by high throughput "
        "sequencing · 2 samples · 2026/11/30"
    )
    assert result["next_cursor"] == "3"
    assert "1 sample ·" in result["results"][1]["snippet"]
    _card_ready(result)


@pytest.mark.parametrize(
    ("ftplink", "files_url"),
    [
        (
            "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1000/",
            "https://ftp.ncbi.nlm.nih.gov/geo/series/GSE1nnn/GSE1000/",
        ),
        ("https://ftp.ncbi.nlm.nih.gov/geo/x/", "https://ftp.ncbi.nlm.nih.gov/geo/x/"),
        # What is kept is the parsed URL, so it always begins with https://.
        ("HTTPS://ftp.ncbi.nlm.nih.gov/geo/x/", "https://ftp.ncbi.nlm.nih.gov/geo/x/"),
        (
            "\x01https://ftp.ncbi.nlm.nih.gov/geo/x/",
            "https://ftp.ncbi.nlm.nih.gov/geo/x/",
        ),
        ("ftp://mirror.example.org/ftp.ncbi.nlm.nih.gov/geo/", ""),
        ("ftp://ftp.ncbi.nlm.nih.gov.example.org/geo/", ""),
        ("ftp://ftp.ncbi.nlm.nih.gov@example.org/geo/", ""),
        ("ftp://user@ftp.ncbi.nlm.nih.gov/geo/", ""),
        ("ftp://ftp.ncbi.nlm.nih.gov:2121/geo/", ""),
        ("http://ftp.ncbi.nlm.nih.gov/geo/", ""),
        ("https://", ""),
        ("ftp://[::1/geo/", ""),
        ("", ""),
    ],
)
def test_a_geo_files_link_is_judged_by_its_scheme_and_host(ftplink, files_url):
    """Only NCBI's own FTP host becomes its HTTPS twin; an https link stays as
    it is; anything else, NCBI's name elsewhere in it included, is dropped."""
    record = science_more._geo_record({"accession": "GSE1000", "ftplink": ftplink})
    assert record is not None
    # An empty attribute is left out of a record.
    assert record["attributes"].get("files_url", "") == files_url


def test_a_geo_accession_finds_only_its_own_record_or_says_it_is_absent():
    result, calls = _search(
        [(_ESEARCH, rec.GEO_ACCESSION_SEARCH), (_ESUMMARY, rec.GEO_ACCESSION_SUMMARY)],
        "geo",
        "gse311616",
    )
    assert _query(calls[0])["term"] == "GSE311616[ACCN]"
    # The platform and the two samples the [ACCN] hit links are left out.
    assert [r["id"] for r in result["results"]] == ["GSE311616"]
    assert result["next_cursor"] is None

    result, calls = _search([(_ESEARCH, rec.GEO_NO_ACCESSION)], "geo", "GSE999999999")
    assert len(calls) == 1 and result["results"] == []
    assert result["note"] == "GEO has no record GSE999999999"


def test_geo_says_which_terms_ncbi_searched_without():
    result, _ = _search(
        [
            (_ESEARCH, rec.GEO_UNKNOWN_TERM_SEARCH),
            (_ESUMMARY, rec.GEO_UNKNOWN_TERM_SUMMARY),
        ],
        "geo",
        "pancreatic zqxwvmadeupterm",
        limit=3,
    )
    assert len(result["results"]) == 3
    assert result["note"] == (
        "GEO did not recognise zqxwvmadeupterm and searched without it"
    )
    # The model reads the note ahead of the records.
    view = ScienceSearchTool().render_observation(result)
    assert "did not recognise zqxwvmadeupterm" in view.split("results (3)")[0]


def test_geo_organism_and_year_filters_reach_the_query():
    _result, calls = _search(
        [(_ESEARCH, rec.GEO_SEARCH), (_ESUMMARY, rec.GEO_SUMMARY)],
        "geo",
        "pancreatic cancer",
        filters={"organism_id": "10090", "year_from": 2019, "year_to": 2020},
    )
    params = _query(calls[0])
    assert params["term"] == "(pancreatic cancer) AND txid10090[Organism:noexp]"
    assert (params["datetype"], params["mindate"], params["maxdate"]) == (
        "pdat",
        "2019",
        "2020",
    )
    with pytest.raises(ScienceConnectorError, match="digits only"):
        _search([], "geo", "x", filters={"organism_id": "human"})


# --------------------------------------------------------------------------- #
#  the step card
# --------------------------------------------------------------------------- #
def test_the_step_card_lists_a_title_a_link_and_a_line_per_record():
    result, _ = _search(
        [(_ESEARCH, rec.GEO_SEARCH), (_ESUMMARY, rec.GEO_SUMMARY)],
        "geo",
        "pancreatic cancer single cell",
        limit=3,
    )
    output, summary = host_dispatch._step_end("science_search", "search", result, True)
    assert summary == "3 results · GEO"
    for item in output["results"]:
        assert item["title"] and item["url"] and item["snippet"]

    empty, _ = _search([(_ESEARCH, rec.GEO_NO_ACCESSION)], "geo", "GSE999999999")
    output, summary = host_dispatch._step_end("science_search", "search", empty, True)
    assert summary == "0 results · GEO"
    assert output["note"] == "GEO has no record GSE999999999"


# --------------------------------------------------------------------------- #
#  egress and the prompt
# --------------------------------------------------------------------------- #
#: The hosts the five sources call, by the egress category each belongs to.
_NEW_SOURCE_HOSTS = {
    "literature": ("api.crossref.org", "api.biorxiv.org"),
    # Europe PMC REST: the europepmc source, and the bioRxiv / medRxiv text
    # search through its preprint index.
    "genomics": ("www.ebi.ac.uk",),
    # GEO, through E-utilities.
    "ncbi": ("eutils.ncbi.nlm.nih.gov",),
}


def test_the_default_categories_reach_every_new_source(monkeypatch):
    from openai4s import egress

    monkeypatch.setattr(egress, "disabled_categories", lambda: frozenset())
    for hosts in _NEW_SOURCE_HOSTS.values():
        for host in hosts:
            assert egress.domain_in_allowlist(host), host


@pytest.mark.parametrize("category", sorted(_NEW_SOURCE_HOSTS))
def test_a_switched_off_category_stops_the_new_sources_it_serves(monkeypatch, category):
    """Decision: a category the user switched off wins. Europe PMC REST lives
    on www.ebi.ac.uk beside every other EBI service and GEO is read through
    E-utilities, so Literature alone reaches neither: Genomics and NCBI / NIH
    stay real switches, and both are on by default."""
    from openai4s import egress

    monkeypatch.setattr(egress, "disabled_categories", lambda: frozenset({category}))
    for owner, hosts in _NEW_SOURCE_HOSTS.items():
        for host in hosts:
            assert egress.domain_in_allowlist(host) is (owner != category), host
    monkeypatch.setattr(
        egress,
        "disabled_categories",
        lambda: frozenset(set(egress.EGRESS_CATEGORY_IDS) - {"literature"}),
    )
    for host in ("www.ebi.ac.uk", "ftp.ebi.ac.uk", "eutils.ncbi.nlm.nih.gov"):
        assert not egress.domain_in_allowlist(host), host


def test_the_literature_line_names_the_new_sources():
    from openai4s import prompts

    for source in ("europepmc", "biorxiv", "medrxiv", "crossref"):
        assert f"`{source}`" in prompts.LITERATURE_SOURCES_LINE, source
