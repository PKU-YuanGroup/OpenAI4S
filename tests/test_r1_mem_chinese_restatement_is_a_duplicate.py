"""R1-MEM-23: a Chinese fact reworded is the same fact; a changed number is not.

The duplicate check (``closest``) refuses to call two lines the same when
``contradicts`` sees a word replaced, and ``corrects`` calls a merge a
correction when one content word is swapped. Chinese is compared character
by character, so swapping one function character for another -- 是 / 为,
用 / 是, 本 / 这个 -- was a replaced "word". Of ten realistic project facts
restated in other words, four were not recognised (a second proposal of the
same fact), and two merged into a confirmed memory would have been put to the
person as corrections of themselves.

A swap between Chinese fillers (particles, copulas, locatives, light verbs,
"and") is now a rewording. Nine of the ten restatements are recognised; the
tenth swaps a verb (做 / 进行) and stays a known miss. A changed number is
still a correction, and a swap that changes what the line says -- 和 / 或,
需要 / 可以, 英 / 中, 一 / 两 -- is still not a duplicate.
"""

from __future__ import annotations

import pytest

from openai4s.server import project_facts
from openai4s.server.memory_capture import closest, contradicts, corrects
from openai4s.store import Store

# (fact, the same fact reworded, the fact with a number changed or None)
FACTS = [
    (
        "差异表达的显著性阈值是 FDR < 0.05。",
        "差异表达显著性阈值为 FDR < 0.05",
        "差异表达的显著性阈值是 FDR < 0.01。",
    ),
    (
        "本项目共有 48 个样本，分两批测序。",
        "这个项目一共 48 个样本，分两批测序",
        "本项目共有 96 个样本，分两批测序。",
    ),
    (
        "单细胞分析统一用 Scanpy，不用 Seurat。",
        "单细胞分析统一使用 Scanpy，不用 Seurat",
        None,
    ),
    (
        "原始计数矩阵放在 data/raw/counts.tsv。",
        "原始计数矩阵在 data/raw/counts.tsv",
        None,
    ),
    ("图表的坐标轴标签用英文，不要用中文。", "图表坐标轴标签用英文，不要中文", None),
    (
        "线粒体基因比例超过 20% 的细胞要过滤掉。",
        "线粒体基因比例超过 20% 的细胞需要过滤",
        "线粒体基因比例超过 15% 的细胞要过滤掉。",
    ),
    (
        "参考基因组使用 GRCh38，注释用 GENCODE v44。",
        "参考基因组用 GRCh38，注释用 GENCODE v44",
        "参考基因组使用 GRCh38，注释用 GENCODE v45。",
    ),
    ("qPCR 内参基因用 GAPDH 和 ACTB。", "qPCR 的内参基因是 GAPDH 和 ACTB", None),
    ("批次效应用 Harmony 校正。", "批次效应使用 Harmony 校正", None),
    (
        "统计分析在 R 4.3 里做，用 tidyverse。",
        "统计分析在 R 4.3 中进行，用 tidyverse",
        "统计分析在 R 4.4 里做，用 tidyverse。",
    ),
]
#: 做 -> 进行 swaps a verb, not a filler.
KNOWN_MISSES = {9}
ROWS = [
    {"memory_id": f"m{index}", "content": fact}
    for index, (fact, _, _) in enumerate(FACTS)
]

DIFFERENT = [
    ("样本 A 和 B 一起测序", "样本 A 或 B 一起测序"),
    ("线粒体比例高的细胞需要过滤", "线粒体比例高的细胞可以过滤"),
    ("图表标签用英文", "图表标签用中文"),
    ("样本分一批测序", "样本分两批测序"),
    ("把对照组换成处理组", "被对照组换成处理组"),
]


@pytest.mark.parametrize("index", range(len(FACTS)))
def test_a_reworded_fact_is_recognised_as_the_same(index):
    fact, again, _changed = FACTS[index]
    hit = closest(again, ROWS)
    if index in KNOWN_MISSES:
        assert hit is None
        return
    assert hit is not None and hit["memory_id"] == f"m{index}"
    # Merged into a confirmed memory, it is not a correction of it.
    assert not corrects(again, fact)


@pytest.mark.parametrize("index", [i for i, (_, _, c) in enumerate(FACTS) if c])
def test_a_changed_number_is_a_correction(index):
    fact, _again, changed = FACTS[index]
    assert corrects(changed, fact)
    hit = closest(changed, ROWS)
    assert hit is None or hit["memory_id"] != f"m{index}"


@pytest.mark.parametrize(("old", "new"), DIFFERENT)
def test_a_swap_that_changes_the_line_is_not_a_rewording(old, new):
    assert contradicts(new, old)
    assert closest(new, [{"memory_id": "m", "content": old}]) is None


def test_a_reworded_completion_fact_is_not_proposed_twice(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    first = store.new_frame(project_id="lab", kind="turn", status="ready")
    second = store.new_frame(project_id="lab", kind="turn", status="ready")

    def record(fact):
        return {
            "output": {"summary": "完成。", "project_facts": [fact]},
            "completion_bullets": [],
        }

    (row,) = project_facts.save(store, first, record(FACTS[0][0]))
    again = project_facts.save(store, second, record(FACTS[0][1]))

    assert [r["memory_id"] for r in again] == [row["memory_id"]]
    assert len(store.memories.candidates(["lab", "global"])) == 1
    store.close()
