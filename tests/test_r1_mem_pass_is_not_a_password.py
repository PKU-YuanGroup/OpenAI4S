"""R1-MEM-18: "pass" is not a credential word.

``acceptable`` -- the line filter both the capture and the completion's
``project_facts`` go through -- refuses a line naming a credential, and its
word list began ``pass(word|wd)?``: the bare word "pass" counted. So "All
samples pass QC", "Reads that pass the quality filter are kept" and "A
second pass removes doublets" were dropped as credential lines, and a
completion's "plate 7 failed QC ...; the remaining 11 plates pass" never
reached the person. Now only password / passwd / passphrase / passcode do.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config
from openai4s.server import project_facts
from openai4s.server.memory_capture import acceptable
from openai4s.store import get_store

QC_FACTS = [
    "All samples pass QC.",
    "Reads that pass the quality filter are kept.",
    "A second pass removes doublets.",
    "Cells must pass three filters: genes, counts and mitochondrial fraction.",
]
CREDENTIALS = [
    "The cluster password is in the lab wiki.",
    "The passwd file lists the service accounts.",
    "The passphrase for the archive is the project code.",
    "The door passcode changes monthly.",
    "Our API key lives in .env.",
]


@pytest.mark.parametrize("line", QC_FACTS)
def test_a_line_that_says_pass_is_kept(line):
    assert acceptable(line) == line


@pytest.mark.parametrize("line", CREDENTIALS)
def test_a_line_about_a_credential_is_still_refused(line):
    assert acceptable(line) is None


def test_a_completion_proposes_its_qc_fact(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    fact = (
        "Plate 7 failed QC (median reads per cell below 500) and is excluded "
        "from every analysis; the remaining 11 plates pass."
    )
    record = {
        "output": {"summary": "Done.", "project_facts": [fact]},
        "completion_bullets": [],
    }

    assert [row["content"] for row in project_facts.save(store, "f1", record)] == [fact]
