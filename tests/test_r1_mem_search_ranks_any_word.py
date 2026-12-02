"""R1-MEM: ``memory_search`` ranks by the words it finds instead of needing all.

The prompt tells the agent to search memory "with a few topic words", and
H-44 leaves out of the prompt the memories a turn's budget has no room for,
so a search is the only way to reach them. The search kept only memories
containing *every* word of the query as a substring: "reference genome build"
missed "The reference genome for this project is GRCh38 (hg38)" for want of
"build", and a Chinese query, having no spaces, was one word that had to
appear whole ("基因组版本" never matched "参考基因组使用小鼠 GRCm39").

Measured on the 60 conventions and 20 queries below (written for this test
before the change, twelve English and eight Chinese, each aimed at one
memory), the right memory was in the agent's results (``limit`` 10) for 7 of
20 queries before and is for 20 of 20 now, first each time. The word rules
were shaped while looking at those queries, so 24 more (``HELDOUT``) were
written after the change and not used to tune it: 3 of 24 before, 22 of 24
now (21 first). The two it missed were word forms R1-MEM-20 joins; it now
finds all 24 (``KNOWN_MISSES`` is empty).

Now a memory matching any query word is a candidate, ranked by the words it
matches weighted by how rare each is among the memories; a word matches its
other forms; Chinese text is compared by character pairs; the cap is
unchanged and a query matching nothing still returns nothing.
"""

from __future__ import annotations

import pytest

from openai4s.host import memory as memory_service
from openai4s.store import Store

CONVENTIONS = [
    "The reference genome for this project is GRCh38 (hg38) with GENCODE v44 annotation.",
    "Align RNA-seq reads with STAR 2.7 in two-pass mode.",
    "Quantify transcripts with Salmon using the selective-alignment index.",
    "Normalise counts with DESeq2's median-of-ratios; never use RPKM for comparisons.",
    "Use an adjusted p-value (Benjamini-Hochberg) threshold of 0.05 for differential expression.",
    "Report log2 fold changes shrunk with apeglm.",
    "Figures are exported as 300 dpi PNG plus a vector PDF.",
    "Use the viridis palette for continuous colour scales in plots.",
    "Figure axis labels and legends are in English.",
    "Sample sheets live in data/metadata/samples.tsv.",
    "Raw FASTQ files are stored under /lab/raw and are read-only.",
    "Batch effects are corrected with ComBat-seq before clustering.",
    "Single-cell data is processed with Scanpy, not Seurat.",
    "Cluster cells with the Leiden algorithm at resolution 0.8.",
    "Filter out cells with more than 20% mitochondrial reads.",
    "Doublets are removed with scrublet before integration.",
    "qPCR uses GAPDH and ACTB as reference genes.",
    "Compute qPCR relative expression with the delta-delta Ct method.",
    "Plates are 384-well; column 24 holds no-template controls.",
    "Technical replicates are run in triplicate.",
    "Mouse samples are C57BL/6J males aged 8-10 weeks.",
    "Cell lines are authenticated by STR profiling every six months.",
    "Western blot band intensities are quantified in ImageJ and normalised to beta-actin.",
    "Proteomics data uses MaxQuant LFQ intensities.",
    "Missing proteomics values are imputed with a down-shifted normal distribution.",
    "Python code follows Black formatting and uses type hints.",
    "Statistical analysis is done in R 4.3 with tidyverse.",
    "Random seeds are fixed at 42 for reproducibility.",
    "Use conda environments pinned in envs/analysis.yml.",
    "Gene identifiers are Ensembl IDs without version suffixes.",
    "Convert gene symbols with biomaRt, not by hand.",
    "Pathway enrichment uses GSEA with the MSigDB Hallmark collection.",
    "Volcano plots label the top 20 genes by adjusted p-value.",
    "Heatmaps show z-scored log expression with rows clustered by correlation.",
    "Results tables are delivered as Excel files with one sheet per contrast.",
    "Never upload patient data to external services.",
    "Variant calling uses GATK HaplotypeCaller with base quality recalibration.",
    "ChIP-seq peaks are called with MACS2 at q < 0.01.",
    "Microscopy images are analysed in Fiji with the same threshold for every condition.",
    "Flow cytometry gating starts with FSC/SSC then singlets then live/dead.",
    "参考基因组使用小鼠 GRCm39。",
    "测序深度不低于每个样本 3000 万条读段。",
    "差异分析结果用中文写报告，图表标签用英文。",
    "统计检验默认使用双侧 t 检验，多组比较用方差分析。",
    "原始数据存放在 NAS 的 /share/project 目录下。",
    "图表字体统一使用 Arial 8 号。",
    "细胞计数用血球计数板，每个样本数三次取平均。",
    "免疫荧光图片统一用 63 倍油镜拍摄。",
    "质谱样本前处理使用 FASP 方法。",
    "代码和分析脚本放在 GitLab 的 lab-analysis 仓库。",
    "实验记录每天写在电子实验记录本里。",
    "PCR 引物设计使用 Primer-BLAST，产物长度 80 到 150 bp。",
    "抗体稀释比例按说明书推荐的中间值开始摸索。",
    "动物实验遵守伦理委员会批准的方案编号 2024-017。",
    "单细胞数据降维使用 UMAP，邻居数设为 15。",
    "质控标准：RIN 值低于 7 的 RNA 样本不进入建库。",
    "组会汇报用中文幻灯片。",
    "所有图片保存为 TIFF 格式，分辨率 600 dpi。",
    "样本编号格式为 项目缩写-日期-序号。",
    "数据分析前先做主成分分析检查离群样本。",
]

# (query, index of the memory it is after)
QUERIES = [
    ("reference genome build", 0),
    ("read alignment tool", 1),
    ("p-value threshold", 4),
    ("figure export format", 6),
    ("colour palette", 7),
    ("where are sample sheets", 9),
    ("batch correction", 11),
    ("mitochondrial filter", 14),
    ("qPCR housekeeping genes", 16),
    ("random seed", 27),
    ("gene ID format", 29),
    ("peak calling", 37),
    ("基因组版本", 40),
    ("测序深度要求", 41),
    ("统计检验方法", 43),
    ("原始数据存放", 44),
    ("图表字体", 45),
    ("引物设计", 51),
    ("降维方法", 54),
    ("RNA 质量标准", 55),
]

# Written after the change, not used to tune it.
HELDOUT = [
    ("quantification software", 2),
    ("normalization method", 3),
    ("fold change shrinkage", 5),
    ("clustering resolution", 13),
    ("doublet removal", 15),
    ("mouse strain", 20),
    ("cell line authentication", 21),
    ("western blot normalisation", 22),
    ("missing value imputation", 24),
    ("code style", 25),
    ("conda environment", 28),
    ("enrichment analysis", 31),
    ("volcano plot labels", 32),
    ("patient data upload", 35),
    ("variant caller", 36),
    ("flow gating strategy", 39),
    ("细胞计数方法", 46),
    ("免疫荧光拍摄", 47),
    ("代码仓库", 49),
    ("伦理审批", 53),
    ("抗体浓度", 52),
    ("图片格式", 57),
    ("样本命名规则", 58),
    ("离群值检测", 59),
]

# Word forms the matching did not join until R1-MEM-20 ("quantification" /
# "quantify", "normalization" / "normalise"); it now misses none.
KNOWN_MISSES: set[str] = set()


def _store(tmp_path):
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Lab", project_id="lab")
    ids = [
        store.add_memory(content=text, block="project", project_id="lab")["memory_id"]
        for text in CONVENTIONS
    ]
    root = store.new_frame(project_id="lab", kind="turn", status="ready")
    return store, ids, root


def _found(store, root, query):
    result = memory_service.search(store, root, query)
    return [row["memory_id"] for row in result["memories"]]


def test_the_right_memory_is_found_for_every_query(tmp_path):
    store, ids, root = _store(tmp_path)
    missed = [
        query
        for query, wanted in QUERIES
        if ids[wanted] not in _found(store, root, query)
    ]
    assert missed == []
    store.close()


def test_queries_not_used_to_tune_it_miss_only_the_known_two(tmp_path):
    store, ids, root = _store(tmp_path)
    missed = {
        query
        for query, wanted in HELDOUT
        if ids[wanted] not in _found(store, root, query)
    }
    assert missed <= KNOWN_MISSES
    store.close()


def test_the_memory_with_more_and_rarer_words_ranks_first(tmp_path):
    store, ids, root = _store(tmp_path)
    first = {query: _found(store, root, query)[0] for query, _wanted in QUERIES}
    # Each of these names its memory by words no other memory has.
    for query, wanted in (
        ("reference genome build", 0),
        ("qPCR housekeeping genes", 16),
        ("gene ID format", 29),
        ("基因组版本", 40),
        ("测序深度要求", 41),
    ):
        assert first[query] == ids[wanted], query
    store.close()


def test_of_two_memories_matching_one_word_the_rarer_word_wins(tmp_path):
    store, ids, root = _store(tmp_path)
    # "data" is in four English memories, "qPCR" in two; none has both. The
    # newest "data" memory would come first if each word counted the same.
    found = _found(store, root, "qPCR data")
    assert set(found[:2]) == {ids[16], ids[17]}
    assert set(found[2:]) == {ids[9], ids[12], ids[23], ids[35]}
    store.close()


@pytest.mark.parametrize("query", ["zebrafish husbandry", "斑马鱼饲养", "the of and"])
def test_a_query_matching_nothing_finds_nothing(tmp_path, query):
    # Stopwords alone ("the of and") say nothing about a topic.
    store, _ids, root = _store(tmp_path)
    assert _found(store, root, query) == []
    store.close()


def test_a_value_matches_only_itself_and_a_short_word_only_whole(tmp_path):
    store, ids, root = _store(tmp_path)
    assert _found(store, root, "hg38") == [ids[0]]
    assert _found(store, root, "R 4.3") == [ids[26]]
    assert _found(store, root, "deseq") == [ids[3]]  # "DESeq2's"
    assert _found(store, root, "hg19") == []
    store.close()


def test_the_cap_is_unchanged(tmp_path):
    store, _ids, root = _store(tmp_path)
    query = "data analysis cells samples"
    assert len(_found(store, root, query)) == memory_service.MAX_RESULTS == 10
    assert len(store.memories.search("lab", query)) <= 20
    store.close()
