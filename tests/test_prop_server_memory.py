"""Property tests for the daemon's memory capture rules (``server/memory_capture``).

Each property states a rule a memory fix established, over generated lines
rather than the one sentence of its regression test.

| Bug class | Property | Fixes |
| --- | --- | --- |
| a line naming a credential was stored, or an ordinary line was refused as one | ``test_a_line_naming_a_credential_is_refused_in_english_and_chinese``, ``test_pass_as_a_verb_and_a_data_file_name_are_not_credentials`` | bf938258c, d7b123134, e82efa545 |
| a fact a little over the asked-for length was dropped | ``test_a_plain_single_line_up_to_the_cap_is_kept_whole`` | ec3d3f1d1 |
| a corrected value was folded into the memory it corrects | ``test_a_changed_value_is_a_correction_never_a_duplicate`` | c21d6899e |
| a Chinese fact reworded by one particle was a new memory | ``test_a_chinese_fact_reworded_by_a_particle_is_the_same_memory`` | 47454d0b6 |
| a retraction worded without a negation or a number was a restatement | ``test_a_retraction_phrase_makes_a_correction`` | 822782695 |
| a forgotten memory, reworded, was proposed again | ``test_a_forgotten_memory_reworded_is_still_turned_down`` | fdef71a1a |
"""

from __future__ import annotations

from hypothesis import given
from hypothesis import strategies as st

from openai4s.server import memory_capture as mc

# Plain lower-case content words: no credential word, negation, retraction,
# common word, digit, or prefix a key starts with.
_WORDS = (
    "samples",
    "reads",
    "counts",
    "cells",
    "genes",
    "matrix",
    "normalised",
    "filtered",
    "aligned",
    "clustering",
    "analysis",
    "pipeline",
    "protocol",
    "library",
    "assay",
    "plate",
    "replicate",
    "tissue",
    "cortex",
    "liver",
    "embryo",
    "zebrafish",
    "mouse",
    "spectra",
    "peaks",
)
_word = st.sampled_from(_WORDS)
_words = st.lists(_word, min_size=1, max_size=8)

# CJK characters that are neither fillers, negations, nor parts of the
# genetic-code / cryptography exclusions (遗传 / 子 / 学).
_ZH_CONTENT = (
    "阈值基因细胞测序数据分析对照组实验批次标准化归聚类小鼠肝脏组织样品质控比对"
)
_zh_text = st.text(alphabet=_ZH_CONTENT, min_size=0, max_size=8)


@given(
    english=st.tuples(
        _words,
        st.sampled_from(
            (
                "password",
                "passwd",
                "passphrase",
                "secret",
                "token",
                "api key",
                "api_key",
                "private key",
                "credential",
                "ssh key",
            )
        ),
        _words,
    ),
    chinese=st.tuples(
        _zh_text, st.sampled_from(("密码", "密钥", "秘钥", "口令", "令牌")), _zh_text
    ),
)
def test_a_line_naming_a_credential_is_refused_in_english_and_chinese(english, chinese):
    """A line that names a credential is never kept, whatever words surround it
    and whether or not a space separates the term (Chinese has none).

    Generalises: bf938258c
    """

    before, term, after = english
    line = " ".join([*before, term, *after])
    assert mc.acceptable(line) is None, line
    assert mc.refusal(line) == "credential"

    zh_before, zh_term, zh_after = chinese
    zh_line = f"{zh_before}{zh_term}{zh_after}"
    assert mc.acceptable(zh_line) is None, zh_line
    assert mc.refusal(zh_line) == "credential"


_PASS_USES = (
    "pass QC",
    "passed QC",
    "pass the filter",
    "passes the filter",
    "a second pass",
    "in one pass",
)
_EXTENSIONS = ("tsv", "csv", "h5ad", "fastq.gz", "bam", "parquet", "rds", "vcf", "txt")
_name_piece = st.one_of(
    _word,
    st.integers(min_value=1, max_value=2026).map(str),
    st.tuples(_word, st.integers(min_value=1, max_value=99)).map(
        lambda t: f"{t[0]}{t[1]}"
    ),
)
_file_name = st.builds(
    lambda dirs, pieces, sep, ext: "/".join([*dirs, sep.join(pieces) + "." + ext]),
    st.lists(_word, max_size=2),
    st.lists(_name_piece, min_size=1, max_size=5),
    st.sampled_from(("_", "-")),
    st.sampled_from(_EXTENSIONS),
)


@given(before=_words, use=st.sampled_from(_PASS_USES), after=_words, name=_file_name)
def test_pass_as_a_verb_and_a_data_file_name_are_not_credentials(
    before, use, after, name
):
    """An ordinary research line is kept: "pass" used as a verb is not a
    password, and a data file name built of words and numbers is not a key.

    Generalises: d7b123134, e82efa545
    """

    line = " ".join([*before, use, *after])
    assert mc.acceptable(line) == line

    fact = f"The {before[0]} are in {name}."
    if len(fact) <= mc.MAX_LINE_CHARS:
        assert mc.acceptable(fact) == fact, (fact, mc.refusal(fact))


@given(
    # Spread over the whole range, the 200-300 band included: a plain
    # `st.lists` rarely grows past a few dozen characters.
    words=st.integers(min_value=1, max_value=60).flatmap(
        lambda n: st.lists(_word, min_size=n, max_size=n)
    )
)
def test_a_plain_single_line_up_to_the_cap_is_kept_whole(words):
    """A single plain line up to half again the length the extractor is asked
    for (``MAX_ITEM_CHARS``) is kept exactly as written, never cut and never
    dropped; one over ``MAX_LINE_CHARS`` is refused.

    Generalises: ec3d3f1d1
    """

    line = " ".join(words)
    if len(line) <= mc.MAX_ITEM_CHARS * 3 // 2:
        assert mc.acceptable(line) == line
    if len(line) > mc.MAX_LINE_CHARS:
        assert mc.acceptable(line) is None


@given(
    before=_words,
    after=_words,
    old=st.integers(min_value=1, max_value=10**6),
    new=st.integers(min_value=1, max_value=10**6),
)
def test_a_changed_value_is_a_correction_never_a_duplicate(before, after, old, new):
    """Two lines that differ only in one value are a correction: ``closest``
    never returns the old row for the new line, and ``corrects`` says so.

    Generalises: c21d6899e
    """

    if old == new:
        return
    old_line = " ".join([*before, str(old), *after])
    new_line = " ".join([*before, str(new), *after])
    row = {"memory_id": "m1", "content": old_line}
    assert mc.closest(new_line, [row]) is None
    assert mc.corrects(new_line, old_line) is True
    # The same line is its own duplicate: the veto is about the value.
    assert mc.closest(old_line, [row]) is row


_ZH_REWORDINGS = (
    ("是", "为"),
    ("本", "这个"),
    ("用", "是"),
    ("在", "于"),
    ("和", "与"),
)


@given(
    head=st.text(alphabet=_ZH_CONTENT, min_size=2, max_size=10),
    tail=st.text(alphabet=_ZH_CONTENT, min_size=2, max_size=10),
    pair=st.sampled_from(_ZH_REWORDINGS),
    flip=st.booleans(),
)
def test_a_chinese_fact_reworded_by_a_particle_is_the_same_memory(
    head, tail, pair, flip
):
    """A Chinese fact reworded by swapping one particle or copula for another
    (是/为, 本/这个 ...) is the memory it rewords, not a correction of it.

    Generalises: 47454d0b6
    """

    first, second = pair if not flip else pair[::-1]
    old_line = f"{head}{first}{tail}"
    new_line = f"{head}{second}{tail}"
    row = {"memory_id": "m1", "content": old_line}
    if mc.similarity(new_line, old_line) < mc.SIMILARITY_THRESHOLD:
        return  # too short for the 0.8 ratio: not this rule's case
    assert mc.contradicts(new_line, old_line) is False
    assert mc.closest(new_line, [row]) is row
    assert mc.corrects(new_line, old_line) is False


_RETRACTIONS = (
    "{new} instead of {old}",
    "{new} rather than {old}",
    "switched to {new} from {old}",
    "{old} turned out wrong, use {new}",
    "改用 {new} 而不是 {old}",
)
_TOOLS = (
    "Seurat",
    "Scanpy",
    "DESeq2",
    "edgeR",
    "limma",
    "Nextflow",
    "Snakemake",
    "STAR",
)


@given(
    before=_words,
    tools=st.lists(st.sampled_from(_TOOLS), min_size=2, max_size=2, unique=True),
    template=st.sampled_from(_RETRACTIONS),
)
def test_a_retraction_phrase_makes_a_correction(before, tools, template):
    """A line that retracts what a memory said ("X instead of Y", "switched
    to X", 改用) corrects that memory even with no negation word or number.

    Generalises: 822782695
    """

    old_tool, new_tool = tools
    old_line = " ".join([*before, old_tool])
    new_line = " ".join([*before, template.format(new=new_tool, old=old_tool)])
    assert mc.corrects(new_line, old_line) is True


@given(
    words=st.lists(_word, min_size=2, max_size=6, unique=True),
    order=st.randoms(use_true_random=False),
    status=st.sampled_from((mc.FORGOTTEN, mc.DISMISSED)),
    lead=st.sampled_from(("", "The user ", "Uses ", "We use ")),
)
def test_a_forgotten_memory_reworded_is_still_turned_down(words, order, status, lead):
    """A forgotten or dismissed memory said again with its words moved around
    is still recognised as the one the person turned down.

    Generalises: fdef71a1a
    """

    old_line = " ".join(words)
    moved = list(words)
    order.shuffle(moved)
    new_line = lead + " ".join(moved)
    row = {"memory_id": "m1", "content": old_line, "status": status}
    assert mc.turned_down(new_line, [row]) is row
