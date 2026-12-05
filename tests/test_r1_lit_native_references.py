"""R1-LIT-17 / R1-LIT-22: the native `verify_dois` tool compares a cited reference.

R1-LIT-16 let `host.verify_dois` compare a reference's title, first author and
year with the DOI's record, but the native tool -- the model's usual way to
check a reference list -- declared `dois` as strings only, so a reference
object was refused before it reached the Host ("expected string, got
object") and a borrowed DOI read "registered". R1-LIT-17 let an item of
`dois` be either shape; R1-LIT-22 moved the references into their own typed
`references` array (every schema node typed), checked after the `dois`.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from openai4s import host_dispatch
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.tools.registry import execute_tool_call, get_tool
from tests.literature_recorded import CROSSREF_BATCH

pytestmark = pytest.mark.stubbed_backend

_LECUN = "10.1038/nature14539"
_WAKEFIELD = "10.1016/s0140-6736(97)11096-0"
_SKILL = Path(__file__).resolve().parents[1] / "skills/literature-review/SKILL.md"
_BORROWED = {
    "doi": _LECUN,
    "title": "Deep learning in neural networks: an overview",
    "first_author": "Schmidhuber J",
    "year": 2015,
}


def _fetch(url: str, **options):
    if url.startswith("https://api.crossref.org/works?filter="):
        return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
    raise AssertionError(f"unexpected request {url}")


@pytest.fixture
def dispatcher(tmp_path, monkeypatch):
    monkeypatch.setattr(
        HostDispatcher, "_fetch_web", lambda self, url, **options: _fetch(url)
    )
    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    return HostDispatcher(cfg=cfg, frame_id=None)


def test_a_native_call_with_a_cited_reference_is_compared(dispatcher):
    # The model's tool call, through validation, the dispatcher and the tool.
    text, ok = execute_tool_call(
        dispatcher,
        {
            "name": "verify_dois",
            "arguments": {"dois": [_WAKEFIELD], "references": [_BORROWED]},
        },
    )
    assert ok, text
    assert f"| {_LECUN} | MISMATCH |" in text
    assert 'title cited "Deep learning in neural networks: an overview"' in text
    assert f"| {_WAKEFIELD} | yes |" in text  # a bare DOI, as before
    # Rows in the order the description promises: `dois`, then `references`.
    assert text.index(f"| {_WAKEFIELD} |") < text.index(f"| {_LECUN} |")


def test_references_alone_are_checked(dispatcher):
    text, ok = execute_tool_call(
        dispatcher, {"name": "verify_dois", "arguments": {"references": [_BORROWED]}}
    )
    assert ok, text
    assert f"| {_LECUN} | MISMATCH |" in text


@pytest.mark.parametrize(
    "arguments, problem",
    [
        ({"dois": [_LECUN, _BORROWED]}, "$.dois[1]: expected string"),
        ({"dois": [_LECUN, ""]}, "$.dois[1]: length must be >= 1"),
        ({"references": [12]}, "$.references[0]: expected object"),
        ({"references": [None]}, "$.references[0]: expected object"),
        ({"references": [_LECUN]}, "$.references[0]: expected object"),
        ({"references": [{"title": "Deep learning"}]}, "doi: required property"),
        (
            {"references": [{"doi": _LECUN, "journal": "Nature"}]},
            "references[0].journal: unknown property",
        ),
        ({"references": [{"doi": _LECUN, "year": "2015"}]}, "year: expected integer"),
        ({"references": [{"doi": ""}]}, "doi: length must be >= 1"),
        ({}, "at least one DOI in `dois` or `references`"),
        ({"dois": [], "references": []}, "at least one DOI"),
        (
            {"dois": [_LECUN] * 60, "references": [{"doi": _LECUN}] * 41},
            "at most 100 DOIs and references together; got 101",
        ),
    ],
)
def test_an_item_of_the_wrong_shape_is_refused(arguments, problem):
    tool = get_tool("verify_dois")
    assert tool is not None
    detail = tool.validation_error(arguments)
    assert detail is not None and problem in detail, detail


def test_dois_alone_are_still_valid():
    tool = get_tool("verify_dois")
    assert tool is not None
    assert tool.validation_error({"dois": [_LECUN, "https://doi.org/10.1/x"]}) is None
    assert tool.validation_error({"dois": [], "references": [_BORROWED]}) is None
    assert (
        tool.validation_error(
            {"dois": [_LECUN] * 50, "references": [{"doi": _LECUN}] * 50}
        )
        is None
    )


def test_the_step_counts_and_records_both_lists():
    kind, title, recorded = host_dispatch.step_view(
        "verify_dois", [{"dois": [_WAKEFIELD], "references": [_BORROWED]}]
    )
    assert (kind, title) == ("search", "Checking 2 DOIs")
    assert recorded == {"dois": [_WAKEFIELD], "references": [_BORROWED]}
    # A Cell's `host.verify_dois` sends one list under `dois`, as before.
    assert host_dispatch.step_view("verify_dois", [{"dois": [_LECUN]}]) == (
        "search",
        "Checking 1 DOI",
        {"dois": [_LECUN]},
    )


def test_the_skill_says_to_pass_the_reference_with_its_doi():
    # Wording only: where the skill tells the model to check DOIs.
    text = _SKILL.read_text(encoding="utf-8")
    section = text.split("## Retractions and the null result", 1)[1].split("##", 1)[0]
    assert "`references`" in section and "MISMATCH" in section
