"""R1-LIT-17: the native `verify_dois` tool compares a cited reference too.

R1-LIT-16 let `host.verify_dois` compare a reference's title, first author and
year with the DOI's record, but the native tool -- the model's usual way to
check a reference list -- declared `dois` as strings only, so a reference
object was refused before it reached the Host ("expected string, got
object") and a borrowed DOI read "registered". An item of `dois` may now be a
DOI string or a reference object `{doi, title?, first_author?, year?}`; both
shapes are validated, and anything else is refused.
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.tools.registry import execute_tool_call, get_tool
from tests.literature_recorded import CROSSREF_BATCH

pytestmark = pytest.mark.stubbed_backend

_LECUN = "10.1038/nature14539"
_WAKEFIELD = "10.1016/s0140-6736(97)11096-0"
_SKILL = Path(__file__).resolve().parents[1] / "skills/literature-review/SKILL.md"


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
            "arguments": {
                "dois": [
                    {
                        "doi": _LECUN,
                        "title": "Deep learning in neural networks: an overview",
                        "first_author": "Schmidhuber J",
                        "year": 2015,
                    },
                    _WAKEFIELD,
                ]
            },
        },
    )
    assert ok, text
    assert f"| {_LECUN} | MISMATCH |" in text
    assert 'title cited "Deep learning in neural networks: an overview"' in text
    assert f"| {_WAKEFIELD} | yes |" in text  # a bare DOI, as before


@pytest.mark.parametrize(
    "item, problem",
    [
        (12, "expected a DOI string or a reference object"),
        (None, "expected a DOI string or a reference object"),
        ({"title": "Deep learning"}, "doi: required property is missing"),
        ({"doi": _LECUN, "journal": "Nature"}, "journal: unknown property"),
        ({"doi": _LECUN, "year": "2015"}, "year: expected integer"),
        ({"doi": ""}, "doi: length must be >= 1"),
        ("", "length must be >= 1"),
    ],
)
def test_an_item_that_is_neither_shape_is_refused(item, problem):
    tool = get_tool("verify_dois")
    assert tool is not None
    detail = tool.validation_error({"dois": [_LECUN, item]})
    assert detail is not None and problem in detail, detail


def test_dois_alone_are_still_valid():
    tool = get_tool("verify_dois")
    assert tool is not None
    assert tool.validation_error({"dois": [_LECUN, "https://doi.org/10.1/x"]}) is None
    assert tool.validation_error({"dois": []}) is not None


def test_the_skill_says_to_pass_the_reference_with_its_doi():
    # Wording only: where the skill tells the model to check DOIs.
    text = _SKILL.read_text(encoding="utf-8")
    section = text.split("## Retractions and the null result", 1)[1].split("##", 1)[0]
    assert "first_author" in section and "MISMATCH" in section
