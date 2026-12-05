"""H-65: a publisher outside the allowlist no longer looks like a bad DOI.

``doi.org`` is on the literature allowlist and the publishers it redirects to
mostly are not, and the egress boundary does not follow a redirect for the
kernel. ``requests.head(..., allow_redirects=True)`` therefore ended in a proxy
error for every DOI of a reference list, and the task read that as "these
DOIs do not resolve". ``host.resolve_doi(doi)`` makes one HEAD to doi.org,
does not follow it, and says where the DOI points and whether this session
may go there; a HEAD through ``web_fetch`` names the redirect target's access
the same way.
"""

from __future__ import annotations

import re

import pytest

from openai4s.sdk.host import _Host, decode_args
from openai4s.tools.registry import format_tool_result, get_tool
from tests.literature_recorded import DOI_ORG_HEAD

pytestmark = pytest.mark.stubbed_backend


def _hosts(text: str) -> set[str]:
    """The host names a text lists, each an exact token (not a substring)."""
    return set(re.findall(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", text))


class _Runtime:
    """The Host fetch port, answering doi.org HEADs from the 2026-12-02 recordings."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []

    def fetch_web(self, url: str, **options):
        self.calls.append((url, options))
        assert options.get("method") == "HEAD", "resolve_doi must not GET"
        doi = url.removeprefix("https://doi.org/")
        answer = DOI_ORG_HEAD.get(doi, {"status": 404, "location": ""})
        return {"url": url, **answer, "exists": answer["status"] < 400}


def _host(runtime: _Runtime) -> _Host:
    tool = get_tool("web_fetch")
    assert tool is not None

    def host_call(method, args):
        assert method == "web_fetch"
        (spec,) = decode_args(args)
        spec = {k: v for k, v in spec.items() if v is not None}
        assert tool.validation_error(spec) is None
        return tool.execute(runtime, spec)

    return _Host(host_call)


def test_a_registered_doi_with_a_blocked_publisher_is_registered(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    runtime = _Runtime()
    out = _host(runtime).resolve_doi("https://doi.org/10.1038/nature14539")

    assert [u for u, _ in runtime.calls] == ["https://doi.org/10.1038/nature14539"]
    assert out["registered"] is True and out["status"] == 302
    assert out["target_url"] == "https://www.nature.com/articles/nature14539"
    assert out["target_host"] == "www.nature.com"
    assert out["target_access"] == "blocked"
    assert "says nothing about whether the requested URL is valid" in out["note"]


def test_the_same_doi_with_the_network_open_is_allowed(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "off")
    out = _host(_Runtime()).resolve_doi("doi:10.1038/nature14539")
    assert out["registered"] is True
    assert out["target_access"] == "allowed" and "note" not in out


def test_ask_mode_says_the_publisher_needs_approval(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "ask")
    out = _host(_Runtime()).resolve_doi("10.1038/nature14539")
    assert out["target_access"] == "needs approval"
    assert "approval" in out["note"]


def test_an_invented_doi_is_not_registered_and_junk_is_not_sent(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    runtime = _Runtime()
    host = _host(runtime)

    made_up = host.resolve_doi("10.9999/made.up.doi.12345")
    assert made_up["registered"] is False and made_up["status"] == 404
    assert "invented" in made_up["note"]
    assert "target_url" not in made_up

    junk = host.resolve_doi("not a doi")
    assert junk["registered"] is None and "not a DOI" in junk["error"]
    assert len(runtime.calls) == 1  # only the made-up DOI was asked


def test_the_model_reads_the_redirect_target_in_a_plain_head(monkeypatch):
    monkeypatch.setenv("OPENAI4S_EGRESS", "allowlist")
    tool = get_tool("web_fetch")
    assert tool is not None
    result = tool.execute(
        _Runtime(), {"url": "https://doi.org/10.1038/nature14539", "method": "HEAD"}
    )
    text = format_tool_result(tool, result)
    assert {"www.nature.com"} <= _hosts(text) and "blocked" in text
    assert "says nothing about whether the requested URL is valid" in text


def test_the_shared_prompt_names_resolve_doi():
    from openai4s.agent.loop import SYSTEM_PROMPT

    assert "`host.resolve_doi(doi)` shows where one DOI points" in SYSTEM_PROMPT
