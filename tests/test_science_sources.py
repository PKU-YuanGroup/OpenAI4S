"""Which built-in science sources the agent is offered (lane VM: G-116, G-115)."""

from __future__ import annotations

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
        assert "eutils.ncbi.nlm.nih.gov" in result["error"]
    finally:
        egress.attach_settings_store(None)
        egress.reset_grants()
