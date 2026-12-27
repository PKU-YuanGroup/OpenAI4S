"""`artifact_role`: which captured files are results and which are working files.

NB-5: the PETase session's ``tmp_lit/turbopetase_pmc10869840.xml`` -- a fetched
paper kept to grep -- was counted under the session's deliverables, and
``scratch/explore_helpers.py`` was a process file only because of its suffix.
"""

from __future__ import annotations

import pytest

from openai4s import artifact_paths
from openai4s.artifact_paths import artifact_role, harvest_root_name


@pytest.mark.parametrize(
    "filename",
    [
        "tmp_lit/turbopetase_pmc10869840.xml",
        "scratch/explore_helpers.csv",
        "scratch/explore_helpers.py",
        "tmp/download.json",
        "temp/partial.tsv",
        "scratch_2/notes.md",
        "tmp-fetch/page.html",
        "TMP/upper.csv",
        "./scratch/dot-relative.csv",
        "scratch\\windows.csv",
    ],
)
def test_files_in_a_top_level_scratch_folder_are_process_files(filename):
    assert artifact_role(filename) == "process"


@pytest.mark.parametrize(
    "filename",
    [
        "results/volcano.png",
        "DE_results_final.csv",
        # Only a top-level working folder: a nested `tmp/` is the user's layout.
        "results/tmp/table.csv",
        # `temp` alone is scratch; `temp_curves` may well mean temperature.
        "temp_curves/melting.csv",
        "temperature/melting.csv",
        "tmpfile.csv",
        "scratchpad.md",
        "templates/report.md",
    ],
)
def test_other_files_stay_deliverables(filename):
    assert artifact_role(filename) == "deliverable"


def test_a_role_the_server_recorded_still_wins():
    assert artifact_role("tmp_lit/paper.xml", "deliverable") == "deliverable"
    assert artifact_role("report.md", "process") == "process"


@pytest.mark.parametrize(
    "folders, called",
    [
        ([], "hpc"),
        (["hpc"], "hpc"),
        (["data", "HPC"], "HPC"),
        (["data", "Hpc", "hpc2"], "Hpc"),
    ],
)
def test_the_folder_of_remote_files_is_called_what_the_workspace_calls_it(
    tmp_path, monkeypatch, folders, called
):
    """As on a Mac: ``hpc`` opens ``HPC``, and a look through the workspace finds
    the files under that name."""
    for name in folders:
        (tmp_path / name).mkdir()

    def opens(path):
        return path.name.lower() in {name.lower() for name in folders}

    with monkeypatch.context() as any_case:
        any_case.setattr(artifact_paths.os.path, "lexists", opens)
        assert harvest_root_name(tmp_path) == called


def test_another_folder_is_not_taken_for_the_one_of_remote_files(tmp_path):
    """Where the two names are two folders, the files go into a new one."""
    (tmp_path / "HPC").mkdir()

    name = harvest_root_name(tmp_path)

    (tmp_path / "hpc").mkdir(exist_ok=True)
    assert name in {one.name for one in tmp_path.iterdir()}
    assert (tmp_path / name).samefile(tmp_path / "hpc")
    assert harvest_root_name(tmp_path / "missing") == "hpc"
