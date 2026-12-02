"""R1-REV-9..14: the fact that decides a step survives the Reviewer's copy of it.

A real-model Reviewer raised high-severity false alarms because the decisive
fact existed and the copy of the evidence it was handed did not carry it
(R1-RUN-5, R2-6). The Reviewer reads each recorded step through
``_bounded_packet``: its ``input`` to 800 characters, its ``summary`` to 400
and its stored ``output`` to 1,600, as JSON. Each case builds a realistic,
large result for one kind of step, records it the way the dispatcher does
(``step_view`` for the begin; ``_step_end_view`` plus ``summary_parts`` and
the end status for the end), bounds it the way a review does, and checks that
what a reader needs to judge that step is still there: that it failed and
why, that it returned nothing, that it was cut and at what size, how many
rows or files, which file or URL. A fact the step's own input already lists
(a DOI asked for, an option offered) is looked for in the summary and output
only, since the input says what was asked, not what came back.
"""

from __future__ import annotations

import json
import re

from openai4s.host_dispatch import (
    _declared_failure_reason,
    _delegate_step_projection,
    _step_end_view,
    step_view,
)
from openai4s.review import _bounded_packet

LONG_TITLE = (
    "Single-cell transcriptomic atlas of the developing human cortex reveals "
    "lineage-specific regulatory programs across gestational weeks 8 to 26 "
) * 2
PARAGRAPH = (
    "Cells were dissociated, captured on the 10x Chromium platform and sequenced "
    "to a median depth of 42,000 reads per cell; doublets were removed with "
    "scrublet and clusters were annotated against reference markers. "
)
EVERYWHERE = ("title", "status", "summary", "input", "output")
RETURNED = ("status", "summary", "output")


def _reviewed(method: str, args: dict, result, *, ok: bool = True) -> dict[str, str]:
    """The step as the Reviewer reads it: each field as bounded text."""

    kind, title, step_input = step_view(method, [args])
    output, summary, parts = _step_end_view(method, kind, result, ok)
    output = {**output, "summary_parts": parts}
    if kind == "delegate":
        status = _delegate_step_projection(result, ok)[2]
    else:
        status = "done" if ok and _declared_failure_reason(result) is None else "error"
    packet = json.loads(
        _bounded_packet(
            {
                "user_request": "Analyse the cortex atlas.",
                "final_answer": "Done.",
                "tool_evidence": [
                    {
                        "kind": kind,
                        "title": title,
                        "status": status,
                        "summary": summary,
                        "input": step_input,
                        "output": output,
                    }
                ],
            }
        )
    )
    (step,) = packet["tool_evidence"]
    # The packet's own cut marker is not a fact about the step.
    return {key: str(step[key]).replace("[truncated]", "") for key in EVERYWHERE}


def _missing(step: dict[str, str], *facts: str, where=EVERYWHERE) -> list[str]:
    """The facts not in ``where`` (digits compared without separators)."""

    text = " ".join(step[key] for key in where)
    plain = re.sub(r"(?<=\d)[,  ](?=\d{3})", "", text).lower()
    return [fact for fact in facts if fact.lower() not in plain]


# --- controls: kinds whose decisive fact already survived -------------------
def test_fetch_a_download_names_its_size_and_url():
    url = "https://datasets.cellxgene.cziscience.com/7c1a2f0e.h5ad"
    result = {
        "url": url,
        "path": "data/cortex.h5ad",
        "bytes": 734_003_200,
        "content_type": "application/octet-stream",
        "sha256": "a" * 64,
    }
    step = _reviewed("web_download", {"url": url, "path": "data/cortex.h5ad"}, result)
    assert not _missing(step, url, "734003200")


def test_search_that_found_nothing_says_so():
    step = _reviewed(
        "web_search",
        {"query": "SCN9A gain of function cortex"},
        {"results": [], "source": "you.com"},
    )
    assert not _missing(step, "0 results", where=RETURNED)


def test_search_with_many_results_says_how_many():
    results = [
        {"title": LONG_TITLE, "url": f"https://example.org/p/{i}", "snippet": PARAGRAPH}
        for i in range(10)
    ]
    step = _reviewed(
        "web_search", {"query": "cortex atlas"}, {"results": results, "source": "you"}
    )
    assert not _missing(step, "10 results", where=RETURNED)


def test_read_a_long_table_says_which_lines_of_how_many():
    header = "cell_id,cluster,n_genes,n_counts,percent_mito,sample,age_gw\n"
    content = header + "".join(
        f"AAACCTG{i:07d},c{i % 31},{2000 + i},{9000 + i},2.{i % 9},s{i % 12},"
        f"{8 + i % 18}\n"
        for i in range(1999)
    )
    result = {
        "path": "results/cells.csv",
        "total_lines": 120_001,
        "offset": 0,
        "content": content.rstrip("\n"),
        "truncated": True,
    }
    step = _reviewed("read_file", {"path": "results/cells.csv"}, result)
    assert not _missing(step, "results/cells.csv", "lines 1–2000 of 120001")


def test_write_names_the_file_and_its_size():
    result = {"path": "report/summary.md", "bytes": 48_213}
    step = _reviewed(
        "write_file", {"path": "report/summary.md", "content": PARAGRAPH * 300}, result
    )
    assert not _missing(step, "report/summary.md", "48213")


def test_a_loaded_skill_is_named_and_a_failed_load_says_why():
    result = {
        "name": "single-cell-rna-analysis",
        "description": PARAGRAPH,
        "content": PARAGRAPH * 200,
    }
    step = _reviewed("load_skill", {"name": "single-cell-rna-analysis"}, result)
    assert not _missing(step, "single-cell-rna-analysis", "loaded")
    step = _reviewed(
        "load_skill",
        {"name": "cortex-atlas"},
        {"error": "no such skill: cortex-atlas"},
        ok=False,
    )
    assert not _missing(step, "error", "no such skill: cortex-atlas", where=RETURNED)


def test_a_plan_says_how_many_steps():
    todos = [
        {"content": f"Step {i}: " + PARAGRAPH, "status": "pending"} for i in range(20)
    ]
    step = _reviewed("todo_write", {"todos": todos}, {"todos": todos})
    assert not _missing(step, "20 steps", where=RETURNED)


def test_a_saved_artifact_is_named_and_a_failed_save_says_why():
    saved = _reviewed(
        "save_artifact",
        {"filename": "figures/umap.png"},
        {"filename": "figures/umap.png", "version_id": "v-0a1b2c3d"},
    )
    assert not _missing(saved, "figures/umap.png", "v-0a1b2c3d", "saved")
    failed = _reviewed(
        "save_artifact",
        {"filename": "figures/umap.png"},
        {"error": "no such file: figures/umap.png"},
        ok=False,
    )
    assert not _missing(failed, "error", "no such file: figures/umap.png")


def test_an_environment_listing_and_a_failed_install_keep_their_facts():
    envs = [
        {
            "name": f"env-{i}",
            "path": f"/opt/conda/envs/env-{i}",
            "python": "3.11",
            "packages": [f"package-{j}" for j in range(120)],
        }
        for i in range(4)
    ]
    listed = _reviewed(
        "env_list",
        {},
        {"environments": envs, "missing": ["scanpy", "scvi-tools", "anndata"]},
    )
    assert not _missing(listed, "4 envs", "3 missing", where=RETURNED)
    failed = _reviewed(
        "env_setup",
        {"packages": ["scvi-tools"]},
        {
            "ok": False,
            "failed": ["scvi-tools"],
            "log_tail": "ERROR: No matching distribution found for scvi-tools",
        },
    )
    assert not _missing(failed, "error", "scvi-tools", where=RETURNED)


# --- R1-REV-9: fetch ---------------------------------------------------------
PMC = "https://www.ncbi.nlm.nih.gov/pmc/articles/PMC9876543/"


def test_fetch_a_cut_page_says_where_it_was_cut():
    result = {
        "url": PMC,
        "content_type": "text/html; charset=utf-8",
        "truncated": True,
        "content": "# " + LONG_TITLE + "\n\n" + PARAGRAPH * 200,
        "total_chars": 154_321,
        "next_offset": 20_000,
        "note": (
            "truncated at 20000 of 154321 chars; call web_fetch again with "
            "offset=20000 for the rest"
        ),
        "raw_sha256": "f" * 64,
        "raw_bytes": 412_000,
    }
    step = _reviewed("web_fetch", {"url": PMC}, result)
    assert not _missing(step, PMC)
    assert not _missing(step, "truncated at 20000 of 154321", where=RETURNED)


def _paper(index: int, level: str) -> dict:
    row = {
        "doi": f"10.1038/s41586-023-{index:05d}-x",
        "title": LONG_TITLE,
        "year": "2023",
        "journal": "Nature",
        "open_access": level != "none",
        "text_level": level,
    }
    if level == "full_text":
        row.update(
            source="europepmc",
            chars=96_000 + index,
            sections=["Introduction", "Results", "Methods", "Discussion"] * 3,
        )
    elif level == "abstract":
        row.update(source="europepmc", chars=1_900, abstract=PARAGRAPH * 4)
    else:
        row["tried"] = [
            f"europepmc PMC{index}: HTTP 404",
            "not in Europe PMC (no open-access copy found)",
        ]
    return row


def test_fetch_a_batch_of_full_texts_says_what_each_reached():
    from openai4s.host import fulltext

    rows = (
        [_paper(i, "full_text") for i in range(12)]
        + [_paper(i, "abstract") for i in range(12, 16)]
        + [_paper(i, "none") for i in range(16, 20)]
    )
    rows[3].update(truncated=True, total_chars=180_000, returned_chars=20_000)
    result = fulltext.summarize(rows, [])
    step = _reviewed("web_fetch_many", {"dois": [r["doi"] for r in rows]}, result)
    # How many documents, how far each got, which were cut and which got none:
    # from what came back, not from the DOIs the call asked for.
    assert not _missing(
        step,
        "20 documents",
        "12 full text",
        "4 abstract only",
        "4 with no text",
        "1 cut",
        rows[16]["doi"],
        rows[19]["doi"],
        where=RETURNED,
    )
    assert "0 chars" not in step["summary"]


def test_fetch_an_imported_dataset_names_the_file_its_size_and_the_check():
    args = {
        "record_id": "zenodo:7654321",
        "file_key": "counts_matrix.h5",
        "path": "data/counts_matrix.h5",
        "expected_size": 52_428_800,
        "expected_checksum": "md5:" + "b" * 32,
        "max_bytes": 104_857_600,
    }
    result = {
        "url": "https://zenodo.org/api/records/7654321/files/counts_matrix.h5/content",
        "path": "data/counts_matrix.h5",
        "bytes": 52_428_800,
        "content_type": "application/x-hdf5",
        "sha256": "c" * 64,
        "source": {
            "dataset": {
                "title": LONG_TITLE,
                "description": PARAGRAPH * 10,
                "file_verification": "size_and_source_checksum_verified",
                "local_sha256": "c" * 64,
                "downloaded_bytes": 52_428_800,
            }
        },
    }
    step = _reviewed("science_import_dataset", args, result)
    assert not _missing(
        step,
        "data/counts_matrix.h5",
        "52428800",
        "size_and_source_checksum_verified",
        where=RETURNED,
    )
    assert "0 chars" not in step["summary"]


# --- R1-REV-10: search ---------------------------------------------------------
def test_science_search_says_how_many_and_that_more_exist():
    records = [
        {
            "id": f"GSE{200000 + i}",
            "title": LONG_TITLE,
            "attributes": {"summary": PARAGRAPH * 3, "samples": 48 + i},
        }
        for i in range(25)
    ]
    result = {
        "database": "geo",
        "source": "NCBI GEO",
        "query": "human cortex single cell",
        "count": 25,
        "results": records,
        "next_cursor": "retstart=25",
        "request_url": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi",
    }
    step = _reviewed(
        "science_search",
        {"database": "geo", "query": "human cortex single cell", "limit": 25},
        result,
    )
    assert not _missing(step, "geo")
    assert not _missing(step, "25 results", "more_results", where=RETURNED)


def test_a_search_with_no_further_page_does_not_claim_more():
    result = {
        "database": "geo",
        "source": "NCBI GEO",
        "query": "q",
        "count": 2,
        "results": [{"id": "GSE1"}, {"id": "GSE2"}],
        "next_cursor": None,
    }
    step = _reviewed("science_search", {"database": "geo", "query": "q"}, result)
    assert _missing(step, "more_results") == ["more_results"]


# --- R1-REV-11: read -----------------------------------------------------------
def test_read_a_binary_file_says_it_is_binary_not_empty():
    result = {
        "path": "models/scvi_model.pt",
        "binary": True,
        "size_bytes": 10_485_760,
        "content": "",
    }
    step = _reviewed("read_file", {"path": "models/scvi_model.pt"}, result)
    assert not _missing(step, "binary", "10485760", where=RETURNED)


def test_read_cut_by_its_size_budget_says_how_much_was_scanned():
    result = {
        "path": "data/expression_matrix.tsv",
        "total_lines": 812,
        "offset": 0,
        "content": ("GENE\t" + "0.0\t" * 60 + "\n") * 812,
        "truncated": True,
        "budget_truncated": True,
        "seen_chars": 4_000_000,
        "retained_chars": 200_000,
        "dropped_chars": 3_800_000,
        "scanned_bytes": 4_000_000,
        "size_bytes": 524_288_000,
    }
    step = _reviewed("read_file", {"path": "data/expression_matrix.tsv"}, result)
    assert not _missing(step, "4000000", "524288000", where=RETURNED)


# --- R1-REV-12: files ----------------------------------------------------------
def test_a_search_in_files_that_stopped_early_says_so():
    result = {
        "pattern": "SCN9A",
        "count": 0,
        "matches": [],
        "truncated": True,
        "files_searched": 5_000,
        "files_seen": 12_480,
        "files_dropped": 7_480,
    }
    step = _reviewed("grep", {"pattern": "SCN9A"}, result)
    assert not _missing(step, "0 items", "truncated", "5000", "12480", where=RETURNED)


def test_a_capped_file_listing_says_how_many_there_were():
    matches = [f"raw/run_{i:05d}/sample_{i:05d}_R1_001.fastq.gz" for i in range(1000)]
    result = {
        "pattern": "**/*.fastq.gz",
        "count": 1000,
        "total_count": 5_234,
        "dropped": 4_234,
        "truncated": True,
        "matches": matches,
    }
    step = _reviewed("glob", {"pattern": "**/*.fastq.gz"}, result)
    assert not _missing(step, "1000", "5234", "truncated", where=RETURNED)


# --- R1-REV-13: delegate -------------------------------------------------------
def _child(index: int, failed: bool) -> dict:
    child = {
        "name": f"scout-{index}",
        "title": f"Check cohort {index}: " + LONG_TITLE[:120],
        "role": "scout",
        "child_id": f"c-{index:04d}",
        "frame_id": f"f-{index:012d}",
        "task_status": "failed" if failed else "completed",
        "turns": 7,
        "max_turns": 20,
        "output": PARAGRAPH * 6,
        "limitations": [PARAGRAPH] * 4,
        "artifacts": [f"results/cohort_{index}/table_{j}.csv" for j in range(20)],
    }
    if failed:
        child["error"] = "kernel died: MemoryError while loading 38 GB matrix"
    return child


def test_a_fan_out_with_one_failed_child_says_which_and_why():
    result = [_child(i, failed=(i == 9)) for i in range(12)]
    step = _reviewed(
        "delegate", {"tasks": [{"task": f"cohort {i}"} for i in range(12)]}, result
    )
    assert not _missing(
        step, "12 children", "1 failed", "scout-9", "MemoryError", where=RETURNED
    )


def test_one_failed_child_says_why():
    step = _reviewed("delegate", {"task": "cohort 9"}, _child(9, failed=True))
    assert not _missing(step, "failed", "MemoryError", where=RETURNED)


# --- R1-REV-14: question -------------------------------------------------------
def test_a_question_keeps_every_answer():
    questions = [
        {
            "id": f"q{i}",
            "header": f"Choice {i}",
            "question": f"Question {i}: " + PARAGRAPH * 2,
            "options": [
                {"label": f"Option {i}A", "description": PARAGRAPH},
                {"label": f"Option {i}B", "description": PARAGRAPH},
            ],
        }
        for i in range(1, 5)
    ]
    answers = [
        {
            "id": f"q{i}",
            "question": questions[i - 1]["question"],
            "choice": f"Option {i}B",
            "text": "use 8 donors" if i == 3 else None,
            "decided_by": "user",
        }
        for i in range(1, 4)
    ] + [
        {
            "id": "q4",
            "question": questions[3]["question"],
            "choice": None,
            "text": None,
            "decided_by": "agent",
        }
    ]
    result = {"status": "answered", "questions": questions, "answers": answers}
    step = _reviewed("ask_user", {"questions": questions}, result)
    assert not _missing(
        step,
        "Option 1B",
        "Option 2B",
        "Option 3B",
        "use 8 donors",
        "q4",
        where=RETURNED,
    )
    # The fourth was left to the agent, and the copy says so.
    assert "agent" in step["output"].split("q4", 1)[1][:80]


def test_an_edited_answer_rewrites_the_note(tmp_path):
    """The edit route keeps the note leading and true to the edited answers."""

    from openai4s.host.questions import question_step_end, validated_answers
    from openai4s.server import question_routes
    from openai4s.store import Store
    from openai4s.tools.ask_user import normalize_questions

    store = Store(tmp_path / "q.db")
    root = store.new_frame(project_id="default", status="ready")
    questions = normalize_questions(
        {
            "questions": [
                {
                    "id": "q1",
                    "header": "Reference",
                    "question": "Which reference genome?",
                    "options": [
                        {"label": "GRCh38", "description": "The usual one."},
                        {"label": "T2T-CHM13", "description": "Gapless."},
                    ],
                }
            ]
        }
    )
    first = validated_answers(questions, [{"id": "q1", "choice": "GRCh38"}])
    output, _summary, _parts = question_step_end(
        {"status": "answered", "questions": questions, "answers": first}
    )
    store.add_step(
        step_id="s-q1",
        frame_id=root,
        kind="question",
        title="Asking you 1 question",
        input={"questions": questions},
    )
    store.update_step("s-q1", status="done", output=output)
    store.create_plan(
        frame_id=root,
        title="Align",
        rationale="",
        confidence="high",
        steps=[{"id": "s1", "title": "Align"}],
        status="draft",
    )

    question_routes.edit(store, root, "s-q1", [{"id": "q1", "choice": "T2T-CHM13"}])
    (step,) = [s for s in store.list_steps(root) if s["step_id"] == "s-q1"]
    assert next(iter(step["output"])) == "note"
    assert step["output"]["note"] == "q1: T2T-CHM13"
    store.close()


# --- R1-REV-15: bash -----------------------------------------------------------
def _shell_step(tmp_path, report: dict) -> dict[str, str]:
    """A ``host.bash`` command's card, recorded the way the kernel reports it."""

    from openai4s.host.bash import BashAuthorizationService, command_digest

    ended: list[dict] = []
    service = BashAuthorizationService(
        workspace=lambda: tmp_path,
        frame_id=lambda: "frame-1",
        step_sink=lambda: ended.append,
        token_factory=lambda: "test-token-0123456789abcdef0123456789",
    )
    command = "Rscript de.R"
    proposal = {
        "command": command,
        "command_sha256": command_digest(command),
        "cwd": str(tmp_path.resolve()),
        "workspace": str(tmp_path.resolve()),
        "generation": "python:g-7",
        "challenge": "challenge-0123456789abcdef",
        "timeout": 30,
    }
    kind, title, step_input = step_view("authorize_bash", [proposal])
    capability = service.authorize(proposal)
    assert service.attach_step(
        capability["token"], step_id="s-bash", view=(kind, title, step_input)
    )
    binding = {
        key: capability[key]
        for key in ("token", "command_sha256", "cwd", "generation", "challenge")
    }
    assert service.consume(binding)["ok"] is True
    assert service.record_result({**binding, **report})["ok"] is True
    (end,) = ended
    packet = json.loads(
        _bounded_packet(
            {
                "user_request": "Run the differential expression.",
                "final_answer": "Done.",
                "tool_evidence": [
                    {
                        "kind": kind,
                        "title": title,
                        "status": end["status"],
                        "summary": end["summary"],
                        "input": step_input,
                        "output": end["output"],
                    }
                ],
            }
        )
    )
    (step,) = packet["tool_evidence"]
    return {key: str(step[key]).replace("[truncated]", "") for key in EVERYWHERE}


def test_a_failed_shell_command_says_why_how_much_was_cut_and_what_it_wrote(
    tmp_path,
):
    stdout = "".join(f"sample_{i:03d}\tQC pass\treads=4{i:05d}\n" for i in range(900))
    stderr = (
        "Warning: package 'DESeq2' was built under R version 4.3.2\n" * 3
        + "Error in DESeqDataSetFromMatrix(countData = counts, colData = meta): "
        "ncol(countData) == nrow(colData) is not TRUE\nExecution halted\n"
    )
    step = _shell_step(
        tmp_path,
        {
            "status": "completed",
            "exit_code": 1,
            "stdout": stdout[-30000:],
            "stdout_seen_chars": 480000,
            "stderr": stderr,
            "workspace_diff": {"created": ["qc/summary.tsv"]},
            "duration_ms": 8123,
        },
    )
    assert step["status"] == "error"
    assert not _missing(
        step, "exit 1", "ncol(countData) == nrow(colData)", "480000", where=RETURNED
    )
    assert not _missing(step, "qc/summary.tsv", where=RETURNED)


def test_a_clean_shell_command_does_not_claim_a_cut_or_an_error(tmp_path):
    step = _shell_step(
        tmp_path,
        {
            "status": "completed",
            "exit_code": 0,
            "stdout": "42 genes\n",
            "stderr": "",
            "workspace_diff": {},
        },
    )
    assert step["status"] == "done"
    assert "exit 0" in step["output"]
    assert "cut" not in step["output"] and "stderr ends" not in step["output"]


# --- R1-REV-16: mcp ------------------------------------------------------------
def test_a_connector_call_that_errored_says_so():
    detail = json.dumps(
        {"request": {"target": "CHEMBL203", "limit": 1000}, "trace": [PARAGRAPH] * 20}
    )
    text = (
        "ChEMBL API error 429: rate limit exceeded for bioactivity queries; "
        "retry after 60 s\n" + detail
    )
    result = {
        "is_error": True,
        "text": text,
        "raw": {"content": [{"type": "text", "text": text}], "isError": True},
    }
    step = _reviewed(
        "mcp_call",
        {
            "server": "chembl",
            "tool": "get_bioactivity",
            "args": {"target": "CHEMBL203"},
        },
        result,
    )
    assert '"is_error": true' in step["output"]
    assert not _missing(step, "rate limit exceeded", where=RETURNED)


def test_a_connector_answer_is_still_its_text():
    result = {"is_error": False, "text": "1380", "raw": {"isError": False}}
    step = _reviewed(
        "mcp_call", {"server": "example", "tool": "calc", "args": {}}, result
    )
    assert step["summary"] == "1380"
    assert '"is_error": false' in step["output"] and "1380" in step["output"]
