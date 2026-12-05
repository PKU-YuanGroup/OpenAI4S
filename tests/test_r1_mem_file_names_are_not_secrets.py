"""R1-MEM-22: a fact naming a data file is kept; a key is still refused.

The memory line filter refuses any line in which ``observability.redact_text``
would hide a word, and the redactor reads any 24+ character run of letters,
digits and ``_-./`` that does not start with "/" as credential material. So
"The counts are in counts_matrix_2026_batch3.tsv" -- the "what the data is"
a completion's ``project_facts`` is asked for -- was refused as a secret, as
were an Illumina FASTQ name and an Ensembl genome FASTA, and neither the
person nor the model was told.

The capture now makes its own decision (the redactor is shared with logs and
telemetry and stays as it is): a token the redactor would hide is still
refused unless it is a file name -- a known data or code extension, or
directories, no part starting like a known key, and every piece between
``/ . _ -`` reading as a name. Keys, hex and base64 runs stay refused, with
and without an extension glued on. And a refused line is counted by reason
in ``GET /memory/auto`` (``refused_today``), so a refusal is not silence.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.server import project_facts
from openai4s.server.memory_capture import MemoryAutoCapture, acceptable, refusal
from tests.test_h40_memory_capture_pending import _api

FILE_FACTS = [
    "The counts are in counts_matrix_2026_batch3.tsv",
    "Raw counts live in data/raw/counts_matrix_2026_batch3.tsv.",
    "Results are in results/deseq2_2026-03-14_treated_vs_control.csv",
    "Reads are in Sample1_S1_L001_R1_001.fastq.gz",
    "The genome is Homo_sapiens.GRCh38.dna.primary_assembly.fa",
    "The matrix is in filtered_feature_bc_matrix_2026_v3.h5ad.",
    "Outputs go to results/2026_batch3/plots_v2",
    "GSE123456_RAW_2026_counts.tar.gz is the source.",
]
# The provider-shaped ones are built, so the source holds no key-shaped
# literal (scripts/source_secret_scan.py reads tests too).
KEYS = [
    "sk-" + "live-4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c",
    "gh" + "p_16C7e42F292c6912E7710c838347Ae178B4a",
    "4f9a8b7c6d5e4f3a2b1c0d9e8f7a6b5c",
    "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    "wJalrXUtnF/EMIK7MDENG/bPxRfiCYEXA/MPLEKEY12",
    "AKIAIOSFODNN7EXAMPLE1234",
    "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9",
    "xox" + "b-1234567890-1234567890-abcdefghijklmnop",
    "QWxhZGRpbjpvcGVuIHNlc2FtZQ==",
]


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


@pytest.mark.parametrize("fact", FILE_FACTS)
def test_a_fact_naming_a_data_file_is_kept(fact):
    assert acceptable(fact) == fact


@pytest.mark.parametrize("key", KEYS)
@pytest.mark.parametrize("shape", ["{}", "{}.txt", "{}.tsv.gz", "data/{}.csv"])
def test_a_key_is_refused_with_or_without_an_extension(key, shape):
    line = f"Use {shape.format(key)} for the upload."
    assert acceptable(line) is None
    assert refusal(line) == "credential"


def test_a_url_with_a_key_in_it_is_still_refused():
    line = "Records come from https://api.example.org/v1/records?api_key=4f9a8b7c6d5e4f3a2b1c0d9e8f7a"
    assert refusal(line) == "credential"


def test_a_completion_proposes_the_file_fact_and_counts_the_key(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    store.create_project(name="Lab", project_id="lab")
    frame = store.new_frame(project_id="lab", kind="turn", status="ready")
    record = {
        "output": {
            "summary": "Done.",
            "project_facts": [FILE_FACTS[0], f"Uploads use {KEYS[0]}.txt"],
        },
        "completion_bullets": [],
    }

    rows = project_facts.save(store, frame, record)

    assert [row["content"] for row in rows] == [FILE_FACTS[0]]
    state = call("GET", "/memory/auto")["body"]
    assert state["refused_today"] == {"credential": 1}


def test_a_capture_counts_what_it_refused(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    items = [
        {"text": text, "lifetime": "durable", "category": "fact", "scope": "project"}
        for text in (FILE_FACTS[3], f"Uploads use {KEYS[1]}", "x" * 400)
    ]
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=lambda messages, cfg, **kw: {
            "content": json.dumps(items),
            "usage": {},
        },
    )

    saved = service.capture(
        "frame-1", "lab", "Reads are in Sample1_S1_L001_R1_001.fastq.gz.", object()
    )

    assert [row["content"] for row in saved] == [FILE_FACTS[3]]
    state = call("GET", "/memory/auto")["body"]
    assert state["refused_today"] == {"credential": 1, "too_long": 1}
