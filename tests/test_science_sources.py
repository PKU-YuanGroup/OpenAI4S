"""Which built-in science sources the agent is offered (lane VM: G-116, G-115)."""

from __future__ import annotations

import re

import pytest

from openai4s import egress
from openai4s.config import Config
from openai4s.host.science import ScienceConnectorService
from openai4s.host.science_sources import SOURCES_ENV, extra_sources_enabled
from openai4s.store import get_store
from openai4s.tools.science import ScienceListDatabasesTool, ScienceSearchTool

EXTRA = {"clinvar", "pubmed", "clinicaltrials"}


def _served() -> set[str]:
    result = ScienceListDatabasesTool().execute(None, {"domain": "all"})
    return {item["id"] for item in result["databases"]}


def _offered() -> set[str]:
    schema = ScienceSearchTool().provider_input_schema()
    return set(schema["properties"]["database"]["enum"])


# ---- G-116: PubMed, ClinVar and ClinicalTrials.gov by default ----------------


def test_pubmed_clinvar_and_clinicaltrials_are_offered_by_default(monkeypatch):
    monkeypatch.delenv(SOURCES_ENV, raising=False)
    assert extra_sources_enabled() is True
    assert EXTRA <= _served()
    assert EXTRA <= _offered()
    ids = {
        item["id"] for item in ScienceConnectorService().list_databases()["databases"]
    }
    assert EXTRA <= ids


@pytest.mark.parametrize("value", ["0", "false", "no", "off"])
def test_the_variable_still_turns_them_off(monkeypatch, value):
    monkeypatch.setenv(SOURCES_ENV, value)
    assert not EXTRA & _served()
    assert not EXTRA & _offered()


def test_an_unknown_spelling_is_refused_rather_than_guessed():
    with pytest.raises(ValueError, match=SOURCES_ENV):
        extra_sources_enabled({SOURCES_ENV: "flase"})
    assert extra_sources_enabled({SOURCES_ENV: "  "}) is True


def test_artifact_recording_stays_opt_in(monkeypatch, tmp_path):
    """The roadmap flag itself (Artifact recording) did not flip with them."""
    monkeypatch.delenv(SOURCES_ENV, raising=False)
    assert (
        Config(data_dir=tmp_path).roadmap_features.stage10_scientific_connectors
        is False
    )
    assert ScienceSearchTool().read_only_for(None) is True


def test_they_obey_the_egress_allowlist(monkeypatch, tmp_path):
    """Under the strict mode a switched-off category refuses before any I/O."""
    monkeypatch.delenv(SOURCES_ENV, raising=False)
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    store = get_store(Config(data_dir=tmp_path / "store").db_path)
    egress.attach_settings_store(store)
    egress.reset_grants()
    try:
        egress.set_category_enabled(store, "ncbi", False)
        result = ScienceSearchTool().execute(
            None, {"database": "clinvar", "query": "BRCA1", "limit": 1}
        )
        assert "error" in result
        assert re.search(
            r"(?<![\w.-])eutils\.ncbi\.nlm\.nih\.gov(?![\w-])", result["error"]
        )
    finally:
        egress.attach_settings_store(None)
        egress.reset_grants()


# ---- G-115: the Connectors page lists the sources, one switch each ----------


def _api(tmp_path):
    import io
    import json

    from openai4s.config import LLMConfig
    from openai4s.server import gateway as gateway_mod
    from openai4s.server import local_auth

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(raw)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw if body is not None else b"")
        handler._route(method)
        return sent

    return runner, call


@pytest.fixture
def page(tmp_path, monkeypatch):
    monkeypatch.delenv(SOURCES_ENV, raising=False)
    _runner, call = _api(tmp_path)
    yield call
    egress.attach_settings_store(None)


def _status(body) -> dict[str, str]:
    return {row["id"]: row["status"] for row in body["sources"]}


def test_the_page_lists_every_built_in_source_with_its_status(page):
    answer = page("GET", "/connectors/science-sources")
    assert answer["code"] == 200
    status = _status(answer["body"])
    assert {"pubmed", "chembl", "uniprot", "zenodo", "clinvar"} <= set(status)
    assert set(status.values()) == {"on"}
    labels = {row["id"]: row["label"] for row in answer["body"]["sources"]}
    assert labels["pubmed"] == "PubMed"


def test_a_switched_off_source_is_not_offered_to_the_agent(page):
    answer = page("PUT", "/connectors/science-sources/pubmed", {"enabled": False})
    assert answer["code"] == 200
    assert _status(answer["body"])["pubmed"] == "off"
    assert "pubmed" not in _served()
    assert "pubmed" not in _offered()
    # Named anyway, it is refused before any request is made.
    refused = ScienceSearchTool().execute(None, {"database": "pubmed", "query": "x"})
    assert "switched off" in refused["error"]

    page("PUT", "/connectors/science-sources/pubmed", {"enabled": True})
    assert "pubmed" in _served()


@pytest.mark.stubbed_backend
def test_a_switched_off_pubmed_asks_nothing_and_back_on_counts_what_is_missing(
    page, monkeypatch
):
    """Counting a page's missing details changes nothing about the switch: off,
    PubMed is refused before a request, whatever was read while it was on."""
    import json

    from openai4s import webtools
    from openai4s.host import stage10_science

    sent: list[str] = []

    def web_fetch(url, **_options):
        sent.append(url)
        ids = ["1", "2", "3"]
        if "esearch" in url:
            body = {"esearchresult": {"count": "3", "idlist": ids}}
        else:
            body = {"result": {"1": {"title": "One"}, "3": {"title": "Three"}}}
        return {"content": json.dumps(body)}

    def switch(enabled):
        page("PUT", "/connectors/science-sources/pubmed", {"enabled": enabled})

    def ask():
        return ScienceSearchTool().execute(
            None, {"database": "pubmed", "query": "switch and missing", "limit": 3}
        )

    monkeypatch.setattr(webtools, "web_fetch", web_fetch)
    with stage10_science._CACHE_LOCK:
        stage10_science._CACHE.clear()

    switch(False)
    assert set(ask()) == {"error"}
    assert "switched off" in ask()["error"]
    assert sent == []

    switch(True)
    answer = ask()
    assert [row["id"] for row in answer["results"]] == ["1", "3"]
    assert "2 returned, 1 missing" in answer["note"]
    assert len(sent) == 2

    switch(False)
    assert "switched off" in ask()["error"]
    # The server's own switch refuses it too, as a source it does not have.
    switch(True)
    monkeypatch.setenv(SOURCES_ENV, "0")
    assert "unknown scientific database 'pubmed'" in ask()["error"]
    assert len(sent) == 2


def test_a_bad_switch_is_refused(page):
    assert page("PUT", "/connectors/science-sources/nope", {"enabled": False})[
        "code"
    ] == (404)
    assert page("PUT", "/connectors/science-sources/pubmed", {"enabled": "no"})[
        "code"
    ] == (400)


def test_the_server_switch_shows_as_server_off(page, monkeypatch):
    monkeypatch.setenv(SOURCES_ENV, "0")
    body = page("GET", "/connectors/science-sources")["body"]
    assert _status(body)["clinvar"] == "server_off"
    assert _status(body)["chembl"] == "on"
    assert body["server_switch"]["extra_sources"] is False
