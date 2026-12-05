"""R1-MEM-15: a correction without a number or a negation word is proposed.

R1-MEM-12 made a merge that corrects a confirmed memory a proposal to replace
it, and ``corrects`` recognised a correction by a changed value, a negation
added or dropped, or one content word swapped in an otherwise identical line.
A correction worded as a retraction has none of those: "single-cell data is
now processed with Seurat instead of Scanpy", "the lane explanation turned out
to be wrong", "the pipelines switched from Snakemake to Nextflow", 改用 Seurat.
The extractor merged each into the memory it corrects, a merge into a
confirmed memory changes nothing, and the stale fact stayed in every prompt.

A line that adds such a retraction phrase (one the old line does not use) now
corrects it; a restatement still does not.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.server.memory_capture import MemoryAutoCapture, corrects
from tests.test_h40_memory_capture_pending import _api

RETRACTIONS = [
    (
        "Single-cell data is processed with Scanpy.",
        "Single-cell data is now processed with Seurat instead of Scanpy.",
    ),
    (
        "Counts are normalized with DESeq2 size factors.",
        "Counts are normalized with TMM rather than DESeq2 size factors.",
    ),
    (
        "The batch effect comes from the sequencing lane.",
        "The sequencing-lane explanation of the batch effect turned out to be wrong.",
    ),
    (
        "Pipelines run on Snakemake.",
        "The pipelines switched from Snakemake to Nextflow.",
    ),
    (
        "The cohort excludes smokers.",
        "That the cohort excludes smokers was incorrect; smokers are included.",
    ),
    ("Batch correction uses Harmony.", "Harmony is outdated here; scVI is used."),
    ("单细胞数据用 Scanpy 处理。", "单细胞数据改用 Seurat 处理。"),
    ("批次效应来自测序批次。", "批次效应来自测序批次的说法有误，实际来自建库日期。"),
    ("比对用 STAR。", "比对换成 HISAT2。"),
]

RESTATEMENTS = [
    (
        "Single-cell data is processed with Scanpy.",
        "We process single-cell data in Scanpy.",
    ),
    ("Reads are aligned with STAR.", "Reads are aligned using the STAR aligner."),
    ("单细胞数据用 Scanpy 处理。", "单细胞数据都用 Scanpy 来处理。"),
    ("FDR cut-off is 0.05.", "The false discovery rate cut-off is 0.05."),
    ("Missing values are set to zero.", "Missing values are filled with zeros."),
    # The old line already retracts; saying it again is not a new correction.
    (
        "Counts are normalized with TMM rather than DESeq2.",
        "Counts are normalized with TMM rather than with DESeq2.",
    ),
]


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _merge_reply(text):
    item = {
        "text": text,
        "lifetime": "durable",
        "category": "project",
        "scope": "project",
        "action": "merge",
        "into": "m1",
    }
    return lambda messages, llm_cfg, **kwargs: {
        "content": json.dumps([item]),
        "usage": {},
    }


@pytest.mark.parametrize(("old", "new"), RETRACTIONS)
def test_a_retraction_corrects_the_memory(old, new):
    assert corrects(new, old)


@pytest.mark.parametrize(("old", "new"), RESTATEMENTS)
def test_a_restatement_does_not(old, new):
    assert not corrects(new, old)


@pytest.mark.parametrize(("old", "new"), RETRACTIONS[:1] + RETRACTIONS[6:7])
def test_a_merged_retraction_is_proposed_as_the_replacement(tmp_path, old, new):
    runner, call = _api(tmp_path)
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    memory = store.add_memory(content=old, block="project", project_id=alpha)
    events = []
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_merge_reply(new),
        broadcast=lambda root, event: events.append(event),
    )

    saved = service.capture("frame-1", alpha, new + " Please redo it.", object())
    service.announce("frame-1", saved)

    assert [(row["content"], row["status"]) for row in saved] == [(new, "pending")]
    (event,) = events
    assert event["memories"][0]["replaces"] == {
        "memory_id": memory["memory_id"],
        "content": old,
    }
    queue = call("GET", f"/memory/pending?project_id={alpha}")["body"]["pending"]
    assert [row["content"] for row in queue] == [new]
