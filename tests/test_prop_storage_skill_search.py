"""Property tests for what Skill search counts as evidence.

| bug class | property | fixes |
|---|---|---|
| a Chinese query found nothing, then anything sharing one character pair | `test_a_chinese_query_finds_the_skills_sharing_two_of_its_pairs` | 9ca0fe362, 515070c45 |
| a short fragment of a hyphenated compound earned the description boost | `test_a_short_word_inside_a_compound_earns_no_description_boost` | 9ca0fe362 |
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config
from openai4s.skills_loader import SkillLoader
from openai4s.store import get_store

# Ideographs that are neither a generic pair nor a mapped research term, so a
# match between query and Skill is the character pairs and nothing else.
_IDEOGRAPHS = "甲乙丙丁戊己庚辛"
_RUN = re.compile(f"[{_IDEOGRAPHS}]+")


def _pairs(text: str) -> set[str]:
    return {
        run[index : index + 2]
        for run in _RUN.findall(text)
        for index in range(len(run) - 1)
    }


@pytest.fixture(scope="module")
def data_dir(tmp_path_factory):
    """One data directory (and so one store) for every example."""

    path = tmp_path_factory.mktemp("skill-search-data")
    yield path
    get_store(path / "openai4s.db").close()


def _write(data: Path, top: Path, skills: list[tuple[str, str]]) -> Config:
    for name, description in skills:
        folder = top / name
        folder.mkdir(parents=True)
        (folder / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: {description}\n---\nnotes\n",
            encoding="utf-8",
        )
    return Config(data_dir=data, skills_dir=top)


@st.composite
def _chinese_case(draw) -> tuple[list[str], str]:
    query = draw(st.text(alphabet=_IDEOGRAPHS, min_size=2, max_size=6))
    filler = st.text(alphabet=_IDEOGRAPHS + " ", max_size=4)
    descriptions = []
    for _ in range(draw(st.integers(1, 4))):
        piece = ""
        if draw(st.booleans()):
            # Part of the query (one pair of it, or several), so hits, near
            # misses and misses all turn up.
            start = draw(st.integers(0, len(query) - 2))
            piece = query[start : draw(st.integers(start + 2, len(query)))]
        text = draw(filler) + piece + draw(filler)
        descriptions.append(text.strip() or "甲")
    return descriptions, query


@given(case=_chinese_case())
@example(case=(["甲乙丙丁"], "乙丙丁"))
@example(case=(["甲乙", "丙丁戊"], "甲乙丙丁戊"))
def test_a_chinese_query_finds_the_skills_sharing_two_of_its_pairs(data_dir, case):
    """A Chinese query finds exactly the Skills whose text shares at least two
    of its character pairs: a whole phrase from a description finds that
    Skill, and a single shared pair is not enough to make a Skill a hit.

    Generalises: 9ca0fe362, 515070c45.
    """

    descriptions, query = case
    wanted = _pairs(query)
    with tempfile.TemporaryDirectory() as tmp:
        config = _write(
            data_dir,
            Path(tmp),
            [(f"s{number}", text) for number, text in enumerate(descriptions)],
        )
        loader = SkillLoader(cfg=config)
        hits = {hit["name"] for hit in loader.search(query, limit=99)}
    expected = {
        f"s{number}"
        for number, text in enumerate(descriptions)
        if len(_pairs(text) & wanted) >= 2
    }
    assert hits == expected, (descriptions, query)


@given(
    word=st.sampled_from(("pet", "rna", "pdb", "ab", "seq", "loop", "chip", "omics")),
    prefix=st.sampled_from(("chia", "hi", "x", "single")),
    compound_first=st.booleans(),
)
@example(word="pet", prefix="chia", compound_first=True)
def test_a_short_word_inside_a_compound_earns_no_description_boost(
    data_dir, word, prefix, compound_first
):
    """A word of at most three letters that a description uses only inside a
    hyphenated compound (the ``pet`` of ``ChIA-PET``) earns that Skill no
    description boost: a Skill that uses the word on its own ranks above it.
    A longer fragment still counts, so the two then tie and rank by name.

    Generalises: 9ca0fe362.
    """

    compound, plain = ("alpha", "omega") if compound_first else ("omega", "alpha")
    with tempfile.TemporaryDirectory() as tmp:
        config = _write(
            data_dir,
            Path(tmp),
            [(compound, f"{prefix}-{word} tools"), (plain, f"{word} tools")],
        )
        ranked = [hit["name"] for hit in SkillLoader(cfg=config).search(word)]
    if len(word) <= 3:
        assert ranked == [plain, compound]
    else:
        assert ranked == sorted([plain, compound])
