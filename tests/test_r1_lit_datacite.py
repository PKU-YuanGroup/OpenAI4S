"""R1-LIT-21: a DOI Crossref does not hold is read from DataCite.

DataCite registers most DOIs Crossref does not: Zenodo, Dryad, figshare,
arXiv, many datasets and preprints. ``verify_dois`` asked doi.org about
them, which says only "registered" (a redirect), so a reference to a
dataset or an arXiv paper was never compared with anything: no title, no
first author, no year, and ``citation: "not compared"`` for any reference.
DataCite's REST API (``api.datacite.org/dois/<doi>``) has the title,
creators and publication year; it keeps no retraction status. The DataCite
answer below was recorded on 2026-12-02 (``DATACITE_ZENODO``).
"""

from __future__ import annotations

import copy
import urllib.parse

import pytest

from openai4s import egress
from openai4s.host.literature import verify_dois
from openai4s.skills_loader.loader import SkillLoader
from openai4s.tools.literature import VerifyDoisTool
from tests.literature_recorded import (
    CROSSREF_BATCH,
    DATACITE_ZENODO,
    DOI_ORG_HEAD,
    not_found,
)

pytestmark = pytest.mark.stubbed_backend

_ZENODO = "10.5281/zenodo.3242074"
_MISSING = "10.5281/zenodo.1234567"
_LECUN = "10.1038/nature14539"
_TITLE = "Simple requirements.txt based example for repo2docker"


class _Recorded:
    def __init__(self, datacite: str = "recorded") -> None:
        self.calls: list[str] = []
        self.datacite = datacite

    def __call__(self, url: str, **options):
        self.calls.append(url)
        if options.get("method") == "HEAD":
            doi = url.removeprefix("https://doi.org/")
            answer = DOI_ORG_HEAD.get(doi, {"status": 404, "location": ""})
            return {"url": url, **answer}
        if url.startswith("https://api.crossref.org/works?filter="):
            return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
        if url.startswith("https://api.datacite.org/dois/"):
            if self.datacite == "down":
                return {"error": "HTTP Error 503: Service Unavailable"}
            if url == "https://api.datacite.org/dois/" + _ZENODO:
                return {"url": url, "json": copy.deepcopy(DATACITE_ZENODO)}
            raise not_found(url)  # R1-LIT-23: as the Host fetch raises it
        raise AssertionError(f"unexpected request {url}")


def test_a_datacite_doi_has_its_title_creator_and_year():
    fetch = _Recorded()
    result = verify_dois([_ZENODO], fetch=fetch)
    row = result["results"][0]
    assert row["registered"] is True and row["verified_by"] == "datacite"
    assert row["title"] == _TITLE
    assert (row["first_author"], row["year"]) == ("Binder", 2019)
    assert (row["journal"], row["type"]) == ("Zenodo", "Software")
    # DataCite keeps no retraction status; nothing claims one was read.
    assert row["retraction"] == "unknown" and row["updates"] == []
    assert "retraction status not read" in row["snippet"]
    assert fetch.calls[-1] == "https://api.datacite.org/dois/" + _ZENODO
    assert not any(url.startswith("https://doi.org/") for url in fetch.calls)

    table = VerifyDoisTool().render_observation(result)
    assert f"| {_ZENODO} | yes | 2019 | Zenodo | {_TITLE} | Binder |" in table
    assert "not checked (DataCite keeps no retraction status) | datacite" in table


def test_a_reference_to_a_datacite_doi_is_compared():
    cited = {"doi": _ZENODO, "title": "Deep learning", "first_author": "LeCun Y"}
    row = verify_dois([cited], fetch=_Recorded())["results"][0]
    assert row["citation"] == "mismatch"
    assert [m["field"] for m in row["citation_mismatch"]] == ["title", "first_author"]

    right = {"doi": _ZENODO, "title": _TITLE, "first_author": "Binder P", "year": 2019}
    assert verify_dois([right], fetch=_Recorded())["results"][0]["citation"] == (
        "matches"
    )


def test_datacite_is_asked_only_for_what_crossref_did_not_return():
    fetch = _Recorded()
    result = verify_dois([_LECUN, _MISSING], fetch=fetch)
    lecun, missing = result["results"]
    assert lecun["verified_by"] == "crossref"
    assert [u for u in fetch.calls if "datacite" in u] == [
        "https://api.datacite.org/dois/" + _MISSING
    ]
    # DataCite's 404 is "not held"; doi.org then decides, as before.
    assert missing["registered"] is False and missing["verified_by"] == "doi.org"


def test_datacite_down_is_said_and_doi_org_still_answers():
    biorxiv = "10.1101/2020.03.22.002386"  # doi.org 302, not in this batch
    row = verify_dois([biorxiv], fetch=_Recorded("down"))["results"][0]
    assert row["registered"] is True and row["verified_by"] == "doi.org"
    assert row["registry"] == "other"  # Crossref answered, without it
    assert "503" in row["datacite_error"]
    assert "its DataCite record could not be read" in row["note"]
    held = verify_dois([biorxiv], fetch=_Recorded())["results"][0]
    assert "neither Crossref nor DataCite" in held["note"]


def test_a_creator_name_that_cannot_be_split_is_not_compared():
    record = copy.deepcopy(DATACITE_ZENODO)
    creator = record["data"]["attributes"]["creators"][0]
    for key in ("givenName", "familyName"):
        del creator[key]

    def fetch(name: str, name_type: str | None = None):
        creator["name"] = name
        creator.pop("nameType", None)
        if name_type:
            creator["nameType"] = name_type

        def answer(url: str, **options):
            if urllib.parse.urlsplit(url).hostname == "api.crossref.org":
                return {"url": url, "json": {"message": {"items": []}}}
            return {"url": url, "json": copy.deepcopy(record)}

        cited = {"doi": _ZENODO, "first_author": "Binder P"}
        return verify_dois([cited], fetch=answer)["results"][0]

    assert fetch("Binder, Project")["citation"] == "matches"
    assert fetch("Project Binder")["first_author"] == ""
    assert fetch("Project Binder")["citation"] == "not compared"
    organisation = fetch("Binder Project Consortium", "Organizational")
    assert organisation["first_author"] == "Binder Project Consortium"


def _with_titles(titles: list[dict]) -> dict:
    record = copy.deepcopy(DATACITE_ZENODO)
    record["data"]["attributes"]["titles"] = titles

    def answer(url: str, **options):
        if urllib.parse.urlsplit(url).hostname == "api.crossref.org":
            return {"url": url, "json": {"message": {"items": []}}}
        return {"url": url, "json": copy.deepcopy(record)}

    cited = {"doi": _ZENODO, "title": _TITLE}
    return verify_dois([cited], fetch=answer)["results"][0]


def test_the_main_title_is_the_one_without_a_title_type():
    """R1-LIT-25: a translated or alternative title listed first is not it."""

    row = _with_titles(
        [
            {"title": "Ein einfaches Beispiel", "titleType": "TranslatedTitle"},
            {"title": "repo2docker example", "titleType": "AlternativeTitle"},
            {"title": _TITLE},
            {"title": "a subtitle", "titleType": "Subtitle"},
        ]
    )
    assert row["title"] == _TITLE and row["citation"] == "matches"
    # Only typed titles: none is the main one, so the title is not compared.
    only_typed = _with_titles(
        [{"title": "Ein Beispiel", "titleType": "TranslatedTitle"}]
    )
    assert only_typed["title"] == "" and only_typed["citation"] == "not compared"


def test_the_datacite_host_is_declared_where_crossref_is():
    assert egress.domain_in_allowlist("api.datacite.org")
    literature = next(g for g in egress.EGRESS_GROUPS if g["id"] == "literature")
    assert {"datacite.org"} <= set(literature["domains"])
    assert "network:api.datacite.org" in VerifyDoisTool().resource_keys({})
    skill = SkillLoader().get("literature-review")
    assert skill is not None and {"api.datacite.org"} <= set(skill.network.domains)
