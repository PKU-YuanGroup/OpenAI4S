"""H-68 / H-70: DOIs are checked in one built-in call, retractions included.

A literature task "verified" fourteen DOIs with eighteen single ``web_fetch``
reads of Crossref and by following doi.org redirects the egress proxy
refused, and checked no retraction at all; the batch helper lived only in the
literature skill, which was never loaded. ``verify_dois`` is now a native tool
and ``host.verify_dois``: Crossref first (twenty DOIs per request), doi.org
(one HEAD, no redirect) for what Crossref does not hold, and per DOI the
registered title, year, journal, type and retraction / correction status.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import urllib.parse
from pathlib import Path

import pytest

from openai4s import egress
from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import CROSSREF_BATCH, DOI_ORG_HEAD, not_found

pytestmark = pytest.mark.stubbed_backend

_WAKEFIELD = "10.1016/S0140-6736(97)11096-0"
_NOTICE = "10.1016/s0140-6736(10)60175-4"
_MADE_UP = "10.9999/made.up.doi.12345"


class _Recorded:
    """The Host fetch port, answering from the 2026-12-02 recordings."""

    def __init__(self, *, crossref_fails: bool = False) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.crossref_fails = crossref_fails

    def fetch_web(self, url: str, **options):
        self.calls.append((url, options))
        if options.get("method") == "HEAD":
            doi = url.removeprefix("https://doi.org/").replace("%28", "(")
            doi = doi.replace("%29", ")")
            answer = DOI_ORG_HEAD.get(doi, {"status": 404, "location": ""})
            return {"url": url, **answer, "exists": answer["status"] < 400}
        if url.startswith("https://api.crossref.org/works?filter="):
            if self.crossref_fails:
                raise RuntimeError("HTTP Error 503: Service Unavailable")
            return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
        if url.startswith("https://api.datacite.org/dois/"):
            raise not_found(url)  # R1-LIT-21: DataCite holds none of these
        raise AssertionError(f"unexpected request {url}")


def _run(runtime, dois):
    tool = get_tool("verify_dois")
    assert tool is not None
    arguments = {"dois": dois}
    assert tool.validation_error(arguments) is None
    result = tool.execute(runtime, arguments)
    return result, format_tool_result(tool, result)


def test_one_crossref_request_checks_the_list_and_reads_retractions():
    runtime = _Recorded()
    result, text = _run(
        runtime,
        [
            _WAKEFIELD,
            "https://doi.org/10.1038/nature14539",
            _NOTICE,
            _MADE_UP,
            "not a doi",
        ],
    )

    hosts = [(urllib.parse.urlsplit(u).hostname, u) for u, o in runtime.calls]
    crossref = [u for host, u in hosts if host == "api.crossref.org"]
    heads = [u for u, o in runtime.calls if o.get("method") == "HEAD"]
    assert len(crossref) == 1  # one request for the whole list
    assert heads == ["https://doi.org/10.9999/made.up.doi.12345"]  # only the miss
    # R1-LIT-21: the miss is asked of DataCite first, which does not hold it.
    datacite = [u for host, u in hosts if host == "api.datacite.org"]
    assert datacite == ["https://api.datacite.org/dois/10.9999/made.up.doi.12345"]

    rows = result["results"]
    assert [r["doi"] for r in rows] == [
        _WAKEFIELD,
        "10.1038/nature14539",
        _NOTICE,
        _MADE_UP,
        "not a doi",
    ]
    wakefield, nature, notice, made_up, junk = rows
    assert wakefield["registered"] is True
    assert wakefield["journal"] == "The Lancet" and wakefield["year"] == 1998
    assert wakefield["retraction"] == "retracted"
    assert {(u["type"], u["date"][:4]) for u in wakefield["updates"]} == {
        ("retraction", "2010"),
        ("correction", "2004"),
    }
    assert nature["retraction"] == "none" and nature["title"] == "Deep learning"
    assert notice["notice_for"][0]["doi"] == "10.1016/s0140-6736(97)11096-0"
    assert made_up["registered"] is False and "404" in made_up["error"]
    assert "datacite_error" not in made_up
    assert junk["registered"] is None and "not a DOI" in junk["error"]
    assert result["retracted"] == 1 and result["not_registered"] == 1

    # The model reads one table, with the retraction / correction column.
    assert "retraction / correction" in text
    assert "retracted (retraction 2010; correction 2004)" in text
    assert f"| {_MADE_UP} | NO |" in text
    assert len(text) < 4_000


def test_a_failed_crossref_request_is_a_per_doi_answer_not_a_failed_batch():
    runtime = _Recorded(crossref_fails=True)
    result, _text = _run(runtime, ["10.1038/nature14539", _MADE_UP])
    assert "error" not in result
    nature, made_up = result["results"]
    # doi.org still answers: registered, but its record could not be read.
    assert nature["registered"] is True and nature["verified_by"] == "doi.org"
    assert "503" in nature["crossref_error"]
    assert "datacite_error" not in nature  # DataCite answered: not its DOI
    assert made_up["registered"] is False


def test_a_literature_host_the_user_switched_off_is_not_reached(monkeypatch):
    runtime = _Recorded()
    # Egress mode "ask" with the Literature category switched off.
    monkeypatch.setattr(egress, "egress_mode", lambda: "ask")
    monkeypatch.setattr(egress, "domain_in_allowlist", lambda host: False)
    result, _text = _run(runtime, ["10.1038/nature14539"])
    assert runtime.calls == []
    row = result["results"][0]
    assert row["registered"] is None
    assert "Settings -> Network" in row["error"]


def test_the_tool_is_native_and_the_sdk_and_skill_reach_it():
    tool = get_tool("verify_dois")
    assert tool is not None
    assert tool.needs_network and tool.screen_untrusted_output
    assert tool.requires_approval is False  # fixed scholarly hosts, read only
    assert tool.validation_error({"dois": []}) is not None

    from openai4s.sdk.host import _Host, decode_args

    sent: list[tuple[str, list]] = []

    def host_call(method, args):
        sent.append((method, decode_args(args)))
        return {"results": []}

    _Host(host_call).verify_dois(["10.1/a", "10.1/b"])
    assert sent == [("verify_dois", [{"dois": ["10.1/a", "10.1/b"], "timeout": 30}])]

    kernel_path = (
        Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"
    )
    spec = importlib.util.spec_from_file_location("lr_h70", kernel_path)
    assert spec is not None and spec.loader is not None
    lr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lr)

    class _Host:
        def __init__(self) -> None:
            self.asked: list[list[str]] = []

        def verify_dois(self, dois):
            self.asked.append(list(dois))
            return _run(_Recorded(), dois)[0]

    fake = _Host()
    lr.lr_sdk = lambda: fake
    out = lr.verify_dois([_WAKEFIELD, _MADE_UP])
    assert fake.asked == [[_WAKEFIELD, _MADE_UP]]  # one built-in call
    assert out[_WAKEFIELD]["ok"] is True and out[_WAKEFIELD]["retracted"] is True
    assert out[_WAKEFIELD]["retraction"] == "retracted"
    assert out[_MADE_UP]["ok"] is False
    json.dumps(out)  # plain data for a cell


def test_the_shared_prompt_sends_dois_to_verify_dois_and_asks_for_the_column():
    from openai4s.agent.loop import SYSTEM_PROMPT

    assert "ONE native `verify_dois` call" in SYSTEM_PROMPT
    assert '"Retraction / correction" column' in SYSTEM_PROMPT
