"""G-123: a user turn names the skills that may fit the request.

A whole task ran without searching or loading one skill: the catalogue was in
the system prompt as names and summaries and nothing pointed at the few that
fit. At the start of a user turn the lexical skill search now runs on the
request and up to three candidates go into the model's copy of the message as
one line. Nothing is loaded; a skill that cannot run here is left out.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.host.skills import SkillService
from openai4s.prompts import (
    SKILL_SUGGESTION_MAX,
    SKILL_SUGGESTION_PREFIX,
    skill_suggestion_note,
)
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader import loader as loader_mod

_SKILLS = {
    "dose-response": ("Fit dose-response curves with a logistic model.", ""),
    "figure-polish": ("Publication figure layout and legibility checks.", ""),
    "gpu-fold": ("Protein structure folding prediction.", "requirements: [gpu]\n"),
    "msa": ("Sequence alignment with MAFFT.", ""),
    "phylo": ("Phylogenetic tree building.", ""),
    "sc-cluster": ("Single-cell clustering.", ""),
    "citations": ("Literature citation screening.", ""),
    "peaks": ("Mass spectrometry peak picking.", ""),
    "zebra-a": ("Zebrafish larva morphometry, head.", ""),
    "zebra-b": ("Zebrafish larva morphometry, tail.", ""),
    "zebra-c": ("Zebrafish larva morphometry, fins.", ""),
    "zebra-d": ("Zebrafish larva morphometry, eyes.", ""),
}


def _corpus(root):
    for name, (description, extra) in _SKILLS.items():
        target = root / name
        target.mkdir(parents=True)
        (target / "SKILL.md").write_text(
            "---\n"
            f"name: {name}\n"
            f"description: {description}\n"
            "origin: openai4s\n"
            f"{extra}"
            "---\n\n"
            f"{description}\n",
            "utf-8",
        )


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    bundled = tmp_path / "skills"
    _corpus(bundled)
    # No GPU here, whatever the machine running the test has.
    monkeypatch.setitem(loader_mod._REQUIREMENT_CHECKS, "gpu", lambda: False)
    return Config(
        data_dir=tmp_path / "data",
        skills_dir=bundled,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )


def test_matching_skills_are_named_in_one_line_and_nothing_is_loaded(cfg):
    loader = SkillLoader(cfg=cfg)

    note = skill_suggestion_note(
        loader, "Fit dose-response curves and make a publication figure"
    )

    assert note.startswith(SKILL_SUGGESTION_PREFIX)
    assert "\n" not in note
    assert "dose-response (Fit dose-response curves with a logistic model)" in note
    assert "figure-polish (Publication figure layout and legibility checks)" in note
    assert "not loaded" in note


def test_a_skill_that_cannot_run_here_is_left_out(cfg):
    loader = SkillLoader(cfg=cfg)
    assert loader.search("protein structure folding prediction", limit=1)[0][
        "name"
    ] == ("gpu-fold")
    assert skill_suggestion_note(loader, "protein structure folding prediction") == ""


def test_weak_or_chatty_requests_get_no_line(cfg):
    loader = SkillLoader(cfg=cfg)
    for request in ("thanks, that looks good", "What is this?", "", "   "):
        assert skill_suggestion_note(loader, request) == ""
    assert skill_suggestion_note(None, "dose-response curves") == ""
    assert skill_suggestion_note(SimpleNamespace(), "dose-response curves") == ""


def test_at_most_three_candidates(cfg):
    loader = SkillLoader(cfg=cfg)
    note = skill_suggestion_note(loader, "zebrafish larva morphometry")
    assert note.count("zebra-") == SKILL_SUGGESTION_MAX == 3


def test_the_cli_view_applies_its_allowlist(cfg):
    service = SkillService(cfg)
    service.set_allowed_skills(["figure-polish"])
    note = skill_suggestion_note(
        service, "Fit dose-response curves and make a publication figure"
    )
    assert "figure-polish" in note
    assert "dose-response" not in note


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _StubDispatcher:
    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        return {"ok": True}


@pytest.mark.stubbed_backend
def test_the_web_turn_carries_the_line_and_stores_only_the_words(cfg, monkeypatch):
    from openai4s.server import gateway as gateway_mod

    runner = gateway_mod.SessionRunner(cfg, _Hub())
    seen: list[list[dict]] = []

    def chat(messages, *_args, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {"content": "Noted.", "usage": {}}

    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda state: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)
    loader = SkillLoader(cfg=cfg)
    monkeypatch.setattr(runner, "_skills_for", lambda state: loader)
    runner.cfg.max_turns = 1
    frame_id = runner.store.new_frame(kind="turn", project_id="default", status="ready")
    request = "Fit dose-response curves and make a publication figure"

    runner.run_message(frame_id, "default", request)

    user_turn = [m for m in seen[0] if m.get("role") == "user"][-1]
    assert user_turn["content"].startswith(request)
    assert SKILL_SUGGESTION_PREFIX in user_turn["content"]
    stored = [
        m
        for m in runner.store.list_messages(frame_id, newest_first=False, limit=10)
        if m.get("role") == "user"
    ]
    assert stored[-1]["content"] == request
    runner.store.close()


def test_the_cli_turn_carries_the_line(cfg, monkeypatch):
    import openai4s.agent.loop as loop_mod
    from openai4s.agent import Agent

    seen: list[list[dict]] = []

    def chat(messages, _cfg, **_kwargs):
        seen.append([dict(message) for message in messages])
        return {
            "content": "```python\nhost.submit_output({'summary': 'ok'}, ['Did it'])\n```",
            "reasoning": None,
            "usage": {},
            "finish_reason": "stop",
            "raw": {},
        }

    monkeypatch.setattr(loop_mod, "chat", chat)
    agent = Agent(cfg=cfg, allow_delegate=False, max_turns=1)
    monkeypatch.setattr(agent, "_skill_loader", SkillLoader(cfg=cfg), raising=False)
    agent.run("Fit dose-response curves and make a publication figure")

    first_user = [m for m in seen[0] if m.get("role") == "user"][0]
    assert SKILL_SUGGESTION_PREFIX in first_user["content"]
    assert "dose-response" in first_user["content"]


def test_a_member_of_a_bundled_collection_is_never_suggested_unasked():
    """On a plate-screen request the line named a CRISPR-screen QC recipe from
    the 561-recipe collection, and the model spent three searches ruling it
    out. Proactive suggestions come from curated and user skills only."""
    loader = SkillLoader()
    collection_members = {
        row["name"]
        for row in loader.search("screen quality control", limit=40)
        if row.get("collection")
    }
    assert collection_members, "the bundled collection should match this query"
    note = skill_suggestion_note(
        loader,
        "plate_screen.csv is a cell-viability screen: quality control, Z prime, "
        "dose response curve fitting, IC50 and a quality control figure",
    )
    for name in collection_members:
        assert name not in note


def test_one_very_long_word_costs_no_time(cfg):
    """A DNA sequence is one word of any length. The search for hyphenated words began
    again at each of its letters: ten seconds for this one, minutes for a longer one,
    and nothing else ran meanwhile."""
    sequence = "acgt" * 10_000

    before = time.thread_time()
    assert loader_mod._tokenize(sequence) == {sequence}
    request = f"Fit dose-response curves to {sequence}"
    assert "dose-response" in skill_suggestion_note(SkillLoader(cfg=cfg), request)
    assert time.thread_time() - before < 5


@pytest.mark.parametrize(
    "text, compounds",
    [
        ("chia-pet and hi-c", {"chia-pet", "hi-c"}),
        ("x-ray--like, a-b-c-", {"x-ray", "a-b-c"}),
        ("-seq rna- 5-", set()),
        ("图rna-seq图", {"rna-seq"}),
    ],
)
def test_a_hyphenated_word_is_found_whole(text, compounds):
    assert {word for word in loader_mod._tokenize(text) if "-" in word} == compounds
