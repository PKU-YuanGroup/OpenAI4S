"""G-87: category allowlists are on by default; a host outside them asks.

The default egress mode was ``off``: the agent's ``web_fetch`` reached any
host without a word. The default is now ``ask``. The categories (package
indexes, literature, web search, NCBI / NIH, genomics, proteomics and
structures, clinical and pharmacology, professional datasets) are toggles on
Settings -> Network; a page or download outside the enabled ones raises the
domain approval card (once / conversation / project / global), and an
unattended run is refused with a message naming the host and the setting.
Loopback is never asked about, nothing is hard-blocked, Cell admission is
unchanged, and the model provider's endpoint never passes through here.

The offline suite pins ``OPENAI4S_EGRESS=off`` (``tests/conftest.py``); every
test here removes the pin to exercise the default.
"""

from __future__ import annotations

import threading
import time

import pytest

from openai4s import egress
from openai4s.config import Config
from openai4s.store import get_store


@pytest.fixture
def default_mode(tmp_path, monkeypatch):
    """The product default: no OPENAI4S_EGRESS, a Store attached."""

    monkeypatch.delenv("OPENAI4S_EGRESS", raising=False)
    st = get_store(Config(data_dir=tmp_path / "store").db_path)
    egress.attach_settings_store(st)
    egress.reset_grants()
    yield st
    egress.attach_settings_store(None)
    egress.reset_grants()


def test_the_default_mode_is_ask(default_mode):
    assert egress.DEFAULT_EGRESS_MODE == "ask"
    assert egress.egress_mode() == "ask"
    assert egress.egress_mode_source() == "default"
    assert egress.egress_mode_state()["modes"] == ["off", "ask", "allowlist"]


@pytest.mark.parametrize(
    "url",
    [
        "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
        "https://pubmed.ncbi.nlm.nih.gov/123/",
        "https://api.crossref.org/works",
        "https://api.datacite.org/dois/10.5281/zenodo.3242074",
        "https://api.openalex.org/works",
        "https://www.ebi.ac.uk/europepmc/webservices/rest/search",
        "https://export.arxiv.org/api/query",
        "https://doi.org/10.1000/x",
        "https://pypi.org/simple/numpy/",
        "https://rest.uniprot.org/uniprotkb/P69905",
        "https://files.rcsb.org/download/6EQE.cif",
        "https://clinicaltrials.gov/api/v2/studies",
        "https://api.fda.gov/drug/label.json",
        "https://html.duckduckgo.com/html/",
        "https://api.tavily.com/search",
    ],
)
def test_a_host_in_an_enabled_category_does_not_ask(default_mode, url):
    assert egress.ask_host(url) is None


@pytest.mark.parametrize(
    "url, host",
    [
        ("https://example.org/page", "example.org"),
        ("https://www.nejm.org/doi/x", "www.nejm.org"),
        # look-alikes: a suffix entry needs the boundary dot
        ("https://evilnih.gov/x", "evilnih.gov"),
        ("https://xpypi.org/simple", "xpypi.org"),
        ("https://nih.gov.evil.example/x", "nih.gov.evil.example"),
        (
            "https://ncbi.nlm.nih.gov.attacker.example/x",
            "ncbi.nlm.nih.gov.attacker.example",
        ),
        ("https://pypi.org.evil.example/simple", "pypi.org.evil.example"),
        # an exact entry covers no child host
        ("https://x.api.tavily.com/search", "x.api.tavily.com"),
        (
            "https://evil.datapro.hqd.cn-beijing.volces.com/",
            "evil.datapro.hqd.cn-beijing.volces.com",
        ),
    ],
)
def test_a_host_outside_the_categories_asks(default_mode, url, host):
    assert egress.ask_host(url) == host


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost:8888/x",
        "http://127.0.0.1/x",
        "http://[::1]:9/x",
        "http://lab.localhost/",
    ],
)
def test_loopback_is_never_asked_about(default_mode, url):
    assert egress.ask_host(url) is None


def test_other_modes_never_ask(default_mode, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    assert egress.ask_host("https://example.org/") is None
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    # The strict mode refuses instead of asking.
    assert egress.ask_host("https://example.org/") is None
    assert egress.domain_allowed("https://example.org/") is False


def test_ask_neither_hard_blocks_nor_gates_cells(default_mode):
    egress.check_url("https://example.org/")  # no EgressBlocked
    assert egress.domain_allowed("https://example.org/") is True
    assert egress.scan_command("curl https://example.org/x") is None
    assert egress.cell_admission_refusal(None) is None


def test_only_tools_whose_destination_the_agent_chooses_ask(default_mode):
    url = [{"url": "https://example.org/data.csv"}]
    assert egress.ask_host_for_call("web_fetch", url) == "example.org"
    assert egress.ask_host_for_call("web_download", url) == "example.org"
    assert (
        egress.ask_host_for_call("web_fetch", [{"url": "example.org/x"}])
        == "example.org"
    )
    for method in ("web_search", "science_search", "request_network_access", "llm"):
        assert egress.ask_host_for_call(method, url) is None


def test_a_category_switched_off_asks_and_back_on_does_not(default_mode):
    st = default_mode
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi"
    egress.set_category_enabled(st, "ncbi", False)
    # E-utilities serves every NCBI database, so it goes off with NCBI / NIH.
    assert egress.ask_host(url) == "eutils.ncbi.nlm.nih.gov"
    # PubMed is also a literature host, which is still on.
    assert egress.ask_host("https://pubmed.ncbi.nlm.nih.gov/1/") is None
    assert {c["id"]: c["enabled"] for c in egress.category_state()}["ncbi"] is False
    egress.set_category_enabled(st, "ncbi", True)
    assert egress.ask_host(url) is None
    with pytest.raises(ValueError):
        egress.set_category_enabled(st, "everything", False)


def test_a_switched_off_category_narrows_the_strict_mode_too(default_mode, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    egress.set_category_enabled(default_mode, "packages", False)
    assert egress.domain_allowed("https://pypi.org/simple/") is False
    egress.set_category_enabled(default_mode, "packages", True)
    assert egress.domain_allowed("https://pypi.org/simple/") is True


def test_every_earlier_catalog_host_is_still_in_a_category():
    earlier = {
        "ncbi.nlm.nih.gov",
        "ebi.ac.uk",
        "uniprot.org",
        "rcsb.org",
        "ensembl.org",
        "openalex.org",
        "string-db.org",
        "bindingdb.org",
        "crossref.org",
        "arxiv.org",
        "biorxiv.org",
        "doi.org",
        "pubmed.ncbi.nlm.nih.gov",
        "europepmc.org",
        "semanticscholar.org",
        "pypi.org",
        "files.pythonhosted.org",
        "anaconda.org",
        "repo.anaconda.com",
        "conda.anaconda.org",
        "conda-forge.org",
        "r-project.org",
        "bioconductor.org",
        "npmjs.org",
        "npmjs.com",
        "registry.npmjs.org",
        "github.com",
        "raw.githubusercontent.com",
        "codeload.github.com",
        "objects.githubusercontent.com",
        "ftp.ncbi.nlm.nih.gov",
        "sra-download.ncbi.nlm.nih.gov",
        "trace.ncbi.nlm.nih.gov",
        "cellxgene.cziscience.com",
        "ftp.ebi.ac.uk",
        "zenodo.org",
        "datapro.hqd.cn-beijing.volces.com",
        "open.feedcoopapi.com",
        "ollama.com",
        "api.you.com",
        "ydc-index.io",
        "mcp.parallel.ai",
        "api.tavily.com",
        "api.specstream.ai",
        "bing.com",
        "duckduckgo.com",
        "html.duckduckgo.com",
        "lite.duckduckgo.com",
        "mojeek.com",
    }
    assert earlier <= egress.builtin_domains()
    assert len(egress.EGRESS_CATEGORY_IDS) == len(set(egress.EGRESS_CATEGORY_IDS))


# --------------------------------------------------------------------------
# the dispatcher: the domain card, unattended refusal, remembered rules
# --------------------------------------------------------------------------


def _dispatcher(tmp_path, frame_id, monkeypatch):
    from openai4s import webtools
    from openai4s.host_dispatch import build_dispatcher

    disp = build_dispatcher(Config(data_dir=tmp_path / "data"))
    disp.frame_id = frame_id
    egress.attach_settings_store(disp.store)
    fetched: list[str] = []

    def fetch(url, **_kwargs):
        fetched.append(url)
        return {"url": url, "content": "{}", "content_type": "application/json"}

    monkeypatch.setattr(webtools, "web_fetch", fetch)
    return disp, fetched


@pytest.mark.stubbed_backend
def test_unattended_it_is_refused_naming_the_host_and_the_setting(
    default_mode, tmp_path, monkeypatch
):
    disp, fetched = _dispatcher(tmp_path, "frame-unattended", monkeypatch)
    result = disp("web_fetch", [{"url": "https://example.org/data.json"}])
    assert fetched == []
    message = result["error"]
    assert "'example.org'" in message and "Settings -> Network" in message
    asked = disp.store.list_permission_requests(root_frame_id="frame-unattended")
    assert [(r["tool"], r["target"], r["state"]) for r in asked] == [
        ("request_network_access", "example.org", "denied")
    ]
    disp.store.close()


@pytest.mark.stubbed_backend
def test_a_host_in_a_category_fetches_without_a_card(
    default_mode, tmp_path, monkeypatch
):
    disp, fetched = _dispatcher(tmp_path, "frame-listed", monkeypatch)
    url = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=gds"
    result = disp("web_fetch", [{"url": url}])
    assert "error" not in result and fetched == [url]
    assert disp.store.list_permission_requests(root_frame_id="frame-listed") == []
    disp.store.close()


@pytest.mark.stubbed_backend
def test_the_suite_pin_off_never_asks(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    disp, fetched = _dispatcher(tmp_path, "frame-off", monkeypatch)
    result = disp("web_fetch", [{"url": "https://example.org/x"}])
    assert "error" not in result and fetched == ["https://example.org/x"]
    egress.attach_settings_store(None)
    disp.store.close()


@pytest.mark.stubbed_backend
def test_the_card_is_the_domain_card_and_a_remembered_answer_stands(
    default_mode, tmp_path, monkeypatch
):
    from openai4s.permissions import broker

    disp, fetched = _dispatcher(tmp_path, "frame-card", monkeypatch)
    events: list[dict] = []
    broker().register_channel("frame-card", events.append)
    try:
        out: dict = {}
        worker = threading.Thread(
            target=lambda: out.setdefault(
                "result", disp("web_fetch", [{"url": "https://example.org/a.json"}])
            )
        )
        worker.start()
        for _ in range(500):
            if any(e.get("type") == "await_permission" for e in events):
                break
            time.sleep(0.01)
        card = next(e for e in events if e.get("type") == "await_permission")
        assert card["tool"] == "request_network_access"
        assert card["target"] == "example.org"
        assert card["scopes"] == ["once", "conversation", "project", "global"]
        assert {"example.org"} <= set(card["suggested_patterns"])
        decided = broker().resolve_result(
            card["decision_id"],
            allow=True,
            scope="conversation",
            pattern="example.org",
            store=disp.store,
            root_frame_id="frame-card",
        )
        assert decided["ok"] is True
        worker.join(timeout=10)
        assert fetched == ["https://example.org/a.json"]

        # Remembered for the conversation: the next fetch there does not ask.
        before = len([e for e in events if e.get("type") == "await_permission"])
        again = disp("web_fetch", [{"url": "https://example.org/b.json"}])
        assert "error" not in again
        assert fetched[-1] == "https://example.org/b.json"
        assert len([e for e in events if e.get("type") == "await_permission"]) == before
        # ... and the rule names that host only.
        assert (
            disp.store.resolve_permission(
                root_frame_id="frame-card",
                project_id="default",
                tool="request_network_access",
                pattern_input="example.org.evil.example",
            )
            == "ask"
        )
    finally:
        broker().unregister_channel("frame-card")
        disp.store.close()


@pytest.mark.stubbed_backend
def test_a_standing_deny_on_the_fetch_still_wins(default_mode, tmp_path, monkeypatch):
    disp, fetched = _dispatcher(tmp_path, "frame-deny", monkeypatch)
    disp.store.set_permission_rule(
        scope="conversation",
        scope_id="frame-deny",
        tool="request_network_access",
        pattern="example.org",
        decision="allow",
    )
    disp.store.set_permission_rule(
        scope="global", scope_id="", tool="web_fetch", pattern="*", decision="deny"
    )
    result = disp("web_fetch", [{"url": "https://example.org/x"}])
    assert "error" in result and fetched == []
    disp.store.close()
