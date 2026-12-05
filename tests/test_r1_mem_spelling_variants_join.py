"""R1-MEM-20: a search word meets its other spellings, and only those.

``memory_search`` compares a query word with a memory's words by stripping
English endings, which never joined two spellings of one word: a memory
"Normalise counts with DESeq2" was not found by "normalization method", nor
"Quantify transcripts with Salmon" by "quantification software" (the two
held-out misses R1-MEM-13 recorded), nor British "colour" by "color", nor
"copies" by "copy". Each form is now also compared in one spelling (-ise /
-isation / -yse and -our as -ize / -ization / -yze and -or, -ification as
-ify, -ies as -ys), as well as -- never instead of -- the word as written.

A false join is worse than a miss, so each rule needs a few letters in front
of it. Measured over the 9,988 words of the bundled Skills and docs, the
rules add 163 joins, every one a spelling of the same word (the few that look
odd, "copies" / "copyright", come from the prefix rule that already joined
"copy" / "copyright"); the pairs below that must stay apart do.
"""

from __future__ import annotations

import pytest

from openai4s.host import memory as memory_service
from openai4s.storage.memories import _same_word
from openai4s.store import Store

JOIN = [
    ("normalise", "normalize"),
    ("normalised", "normalized"),
    ("normalisation", "normalization"),
    ("normalization", "normalise"),
    ("randomisation", "randomized"),
    ("analysed", "analyzed"),
    ("quantification", "quantify"),
    ("classification", "classify"),
    ("identifications", "identify"),
    ("colour", "color"),
    ("colours", "colors"),
    ("tumour", "tumor"),
    ("behavioural", "behavioral"),
    ("copies", "copy"),
    ("flies", "fly"),
    ("libraries", "library"),
]
APART = [
    ("four", "for"),
    ("hour", "her"),
    ("your", "yor"),
    ("tour", "tor"),
    ("scour", "score"),
    ("flour", "floor"),
    ("prise", "prize"),
    ("advise", "advice"),
    ("hg19", "hg38"),
]


@pytest.mark.parametrize(("term", "word"), JOIN)
def test_two_spellings_of_one_word_join(term, word):
    assert _same_word(term, word) and _same_word(word, term)


@pytest.mark.parametrize(("term", "word"), APART)
def test_different_words_stay_apart(term, word):
    assert not _same_word(term, word) and not _same_word(word, term)


@pytest.mark.parametrize(
    ("query", "memory"),
    [
        ("normalization method", "Normalise counts with DESeq2's median-of-ratios."),
        ("quantification software", "Quantify transcripts with Salmon."),
        ("tumor", "Tumour purity is estimated with ESTIMATE."),
        ("colour", "Plots use the viridis color palette."),
    ],
)
def test_memory_search_finds_the_other_spelling(tmp_path, query, memory):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    wanted = store.add_memory(content=memory, block="project", project_id="lab")
    store.add_memory(
        content="Raw FASTQ files are read-only.", block="project", project_id="lab"
    )
    root = store.new_frame(project_id="lab", kind="turn", status="ready")

    found = memory_service.search(store, root, query)["memories"]

    assert [row["memory_id"] for row in found] == [wanted["memory_id"]]
    store.close()
