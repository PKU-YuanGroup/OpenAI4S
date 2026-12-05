"""R6-LEAD-7: discovery works out a Skill's keywords once per document.

``SkillLoader.discover`` runs before every ``load_skill``, every Skill search
and read, every catalogue Settings shows, and each save from Settings runs
it more than once. Each run tokenized the name, description and whole body
of every Skill again, to rebuild a keyword set that had not changed since
the last run: the document had not. Over the bundled catalogue that was
most of the run.

The keywords are now kept by the document they were read from -- its
SHA-256, with the name the Skill goes by -- so a second discovery tokenizes
only what changed.

Counted, not timed: the tests count calls of the tokenizer. Offline.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.skills_loader import SkillLoader
from openai4s.skills_loader import loader as loader_mod

NAMES = ["alpha", "beta", "gamma"]


def _document(name: str, body: str) -> str:
    return f"---\nname: {name}\ndescription: about {name}\n---\n{body}\n"


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    """Three Skills, and the bodies the tokenizer was asked to read."""

    for name in NAMES:
        (tmp_path / "skills" / name).mkdir(parents=True)
        (tmp_path / "skills" / name / "SKILL.md").write_text(
            _document(name, f"The {name} recipe uses quantile-{name} steps."),
            encoding="utf-8",
        )
    config = Config(
        data_dir=tmp_path / "data",
        skills_dir=tmp_path / "skills",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    tokenize = loader_mod._tokenize
    bodies: list[str] = []

    def counted(*texts: str):
        if len(texts) == 3:  # a Skill's name, description and body
            bodies.append(texts[2])
        return tokenize(*texts)

    monkeypatch.setattr(loader_mod, "_tokenize", counted)
    monkeypatch.setattr(loader_mod, "_KEYWORD_CACHE", {})
    return config, tmp_path / "skills", bodies


def test_a_second_discovery_tokenizes_nothing(catalogue):
    config, _skills, bodies = catalogue
    loader = SkillLoader(cfg=config)

    first = loader.discover()
    assert len(bodies) == len(NAMES)
    second = loader.discover()

    assert len(bodies) == len(NAMES)
    for name in NAMES:
        assert second[name].keywords == first[name].keywords
        assert f"quantile-{name}" in second[name].keywords


def test_another_loader_reads_the_same_keywords_without_tokenizing(catalogue):
    """The dispatcher, Settings and each scoped loader hold one of their own."""

    config, _skills, bodies = catalogue
    SkillLoader(cfg=config).discover()

    found = SkillLoader(cfg=config).scoped(project_id="p1").discover()

    assert len(bodies) == len(NAMES)
    assert "quantile-beta" in found["beta"].keywords


def test_a_changed_document_is_tokenized_and_the_others_are_not(catalogue):
    config, skills, bodies = catalogue
    loader = SkillLoader(cfg=config)
    loader.discover()

    (skills / "beta" / "SKILL.md").write_text(
        _document("beta", "Now it is about bootstrap-resampling."), encoding="utf-8"
    )
    found = loader.discover()

    assert bodies[len(NAMES) :] == ["Now it is about bootstrap-resampling.\n"]
    assert "bootstrap-resampling" in found["beta"].keywords
    assert "quantile-beta" not in found["beta"].keywords
    # And a search ranks by what the document says now.
    assert [row["name"] for row in loader.search("bootstrap resampling")] == ["beta"]
    assert sorted(row["name"] for row in loader.search("quantile")) == [
        "alpha",
        "gamma",
    ]


def test_one_document_in_two_directories_keeps_each_ones_own_keywords(catalogue):
    """A Skill is found by its name too, and these two declare none."""

    config, skills, _bodies = catalogue
    document = "---\ndescription: a shared one\n---\nOne shared recipe.\n"
    for name in ("delta", "epsilon"):
        (skills / name).mkdir()
        (skills / name / "SKILL.md").write_text(document, encoding="utf-8")

    found = SkillLoader(cfg=config).discover()

    # Byte for byte one document: each goes by its directory's name.
    assert found["delta"].document_sha256 == found["epsilon"].document_sha256
    assert "delta" in found["delta"].keywords
    assert "delta" not in found["epsilon"].keywords
    assert "epsilon" in found["epsilon"].keywords


def test_the_keywords_kept_are_bounded(catalogue, monkeypatch):
    config, skills, _bodies = catalogue
    monkeypatch.setattr(loader_mod, "_KEYWORD_CACHE_LIMIT", 2)
    loader = SkillLoader(cfg=config)

    found = loader.discover()

    assert len(loader_mod._KEYWORD_CACHE) <= 2
    assert all(f"quantile-{name}" in found[name].keywords for name in NAMES)


def test_a_keyword_set_handed_out_cannot_be_changed_for_the_next_reader(catalogue):
    config, _skills, _bodies = catalogue

    keywords = SkillLoader(cfg=config).discover()["alpha"].keywords

    assert isinstance(keywords, frozenset)
