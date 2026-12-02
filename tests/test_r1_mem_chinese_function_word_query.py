"""R1-MEM-24: a Chinese query of function words alone finds nothing.

``memory_search`` compares a Chinese query by characters and character
pairs, and only English had stopwords. So "的" found every memory with a
的 in it (3 of ten project facts), and "的 了 是 在" found 5: an agent
searching on a filler got memories ranked by how often they say 的. A query
character, or a pair, made only of Chinese function characters is now not
a search word. A pair with one content character still is, so a two-
character word inside a longer run ("阈值" in "差异表达的显著性阈值是") still
finds its fact, and a query mixing function and content words still finds
by the content.
"""

from __future__ import annotations

import pytest

from openai4s.host import memory as memory_service
from openai4s.store import Store

FACTS = [
    ("差异表达的显著性阈值是 FDR < 0.05。", "阈值"),
    ("本项目共有 48 个样本，分两批测序。", "样本"),
    ("单细胞分析统一用 Scanpy，不用 Seurat。", "统一"),
    ("原始计数矩阵放在 data/raw/counts.tsv。", "矩阵"),
    ("图表的坐标轴标签用英文，不要用中文。", "坐标"),
    ("线粒体基因比例超过 20% 的细胞要过滤掉。", "过滤"),
    ("参考基因组使用 GRCh38，注释用 GENCODE v44。", "注释"),
    ("qPCR 内参基因用 GAPDH 和 ACTB。", "内参"),
    ("批次效应用 Harmony 校正。", "校正"),
    ("统计分析在 R 4.3 里做，用 tidyverse。", "统计"),
    # Full of function words, so a query of them alone would match it.
    ("这个项目的数据都是在服务器上处理的，可以直接用一个脚本复现。", "服务"),
]
FUNCTION_QUERIES = [
    "的",
    "的 了 是 在",
    "是在",
    "这个",
    "我们的",
    "在这里",
    "一个",
    "可以",
]


@pytest.fixture
def lab(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    ids = [
        store.add_memory(content=fact, block="project", project_id="lab")["memory_id"]
        for fact, _word in FACTS
    ]
    root = store.new_frame(project_id="lab", kind="turn", status="ready")
    yield store, ids, root
    store.close()


def _found(store, root, query):
    return [
        r["memory_id"] for r in memory_service.search(store, root, query)["memories"]
    ]


@pytest.mark.parametrize("query", FUNCTION_QUERIES)
def test_function_words_alone_find_nothing(lab, query):
    store, _ids, root = lab
    assert _found(store, root, query) == []


@pytest.mark.parametrize("index", range(len(FACTS)))
def test_a_two_character_word_inside_a_run_finds_its_fact(lab, index):
    store, ids, root = lab
    assert _found(store, root, FACTS[index][1]) == [ids[index]]


@pytest.mark.parametrize(
    ("query", "fact"),
    [
        ("本地", "本地缓存放在 ~/.cache/lab。"),
        ("应用", "应用层的日志按天切分。"),
        ("行为", "行为实验每组 12 只小鼠。"),
    ],
)
def test_a_content_word_made_of_common_characters_is_still_a_word(
    tmp_path, query, fact
):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    wanted = store.add_memory(content=fact, block="project", project_id="lab")
    root = store.new_frame(project_id="lab", kind="turn", status="ready")
    assert _found(store, root, query) == [wanted["memory_id"]]
    store.close()


def test_function_words_beside_a_content_word_do_not_widen_the_search(lab):
    store, ids, root = lab
    # 的 and 在 are in five other facts; only the content word decides.
    assert _found(store, root, "内参 的") == [ids[7]]
    assert _found(store, root, "在 Harmony") == [ids[8]]
