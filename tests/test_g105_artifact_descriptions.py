"""G-105: a one-line description per delivered file.

The answer's file list said only "ic50_results.csv". A description now comes
from the completion (`deliverables` in `finalize_response`, or the same key in
a `host.submit_output` output) or from `host.save_artifact(...,
description=...)`, is stored with the exact version in the settings table, and
is shown after the file's link in the answer and in the Files panel's index.
"""

from __future__ import annotations

import hashlib

from openai4s.agent.finalize import validate_finalize_arguments
from openai4s.config import Config
from openai4s.host_dispatch import build_dispatcher
from openai4s.server import artifact_notes
from openai4s.server.artifact_index import browse_index
from openai4s.server.completions import completion_message
from openai4s.store import get_store


def test_finalize_takes_a_bounded_description_per_file():
    base = {"summary": "Done", "completion_bullets": ["Fitted the curves"]}
    ok = {
        **base,
        "deliverables": [
            {"path": "ic50_results.csv", "description": "all fitted parameters"}
        ],
    }
    assert validate_finalize_arguments(ok) is None
    too_long = {**base, "deliverables": [{"path": "a.csv", "description": "x" * 201}]}
    assert validate_finalize_arguments(too_long)
    unknown = {**base, "deliverables": [{"path": "a.csv", "colour": "red"}]}
    assert validate_finalize_arguments(unknown)


def test_descriptions_are_matched_stored_and_rendered(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    rows = [
        {
            "artifact_id": "a-1",
            "filename": "results/ic50_results.csv",
            "version_id": "v-1",
        },
        {"artifact_id": "a-2", "filename": "dose_response.png", "version_id": "v-2"},
        {"artifact_id": "a-3", "filename": "fit.py", "version_id": "v-3"},
    ]
    completion = {
        "output": {
            "summary": "Three of eight compounds are reliable.",
            "deliverables": [
                # By basename, unique in this turn.
                {"path": "ic50_results.csv", "description": "All fitted\nparameters"},
                {"path": "./dose_response.png", "description": "dose-response curves"},
                {"path": "missing.csv", "description": "not produced"},
            ],
        },
        "completion_bullets": ["Fitted the curves"],
    }
    annotated = artifact_notes.annotate_completion_rows(store, completion, rows)
    assert annotated[0]["description"] == "All fitted parameters"
    assert annotated[1]["description"] == "dose-response curves"
    assert "description" not in annotated[2]
    # Stored with the exact version.
    assert artifact_notes.description(store, "v-1") == "All fitted parameters"
    assert artifact_notes.description(store, "v-3") == ""

    text = completion_message(completion, annotated)

    def line_of(name: str) -> str:
        return next(line for line in text.splitlines() if f"[{name}]" in line)

    assert line_of("results/ic50_results.csv").endswith(") — All fitted parameters")
    assert line_of("dose_response.png").endswith(") — dose-response curves")
    # A process file is listed without one.
    assert "—" not in line_of("fit.py")

    # A later answer that lists the same version without a description
    # still shows the stored one.
    again = artifact_notes.annotate_completion_rows(
        store, {"output": {"summary": "x"}}, rows[:1]
    )
    assert again[0]["description"] == "All fitted parameters"


def test_the_files_index_carries_the_description(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    store.create_project(name="g105", description="", context="")
    pid = [p["project_id"] for p in store.list_projects() if p["name"] == "g105"][0]
    fid = store.new_frame(kind="turn", project_id=pid, status="ready")
    payload = b"a,b\n1,2\n"
    record = store.save_artifact(
        path=str(tmp_path / "ic50_results.csv"),
        filename="ic50_results.csv",
        content_type="text/csv",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        root_frame_id=fid,
        project_id=pid,
    )
    artifact_notes.write_note(
        store, record["version_id"], description="all fitted parameters"
    )
    page = browse_index(store, project_id=pid, q={}, visible_to_user_id=None)
    [row] = page["artifacts"]
    assert row["description"] == "all fitted parameters"


def test_host_save_artifact_takes_a_description(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "ic50_results.csv").write_text("a,b\n1,2\n")
    dispatcher = build_dispatcher(
        Config(data_dir=tmp_path / "data"), workspace=workspace
    )
    dispatcher.frame_id = dispatcher.store.new_frame(
        kind="turn", project_id="proj-g105", status="ready"
    )
    dispatcher.store.set_permission_rule(
        scope="global",
        scope_id="",
        tool="save_artifact",
        pattern="*",
        decision="allow",
    )
    record = dispatcher(
        "save_artifact",
        [{"path": "ic50_results.csv", "description": "  all fitted   parameters "}],
    )
    assert record.get("version_id"), record
    assert (
        artifact_notes.description(dispatcher.store, record["version_id"])
        == "all fitted parameters"
    )
