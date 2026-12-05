"""R3-CMP-1: a run's completion is held by the wrap-up step once, not once per step.

The wrap-up steps -- the pipeline script (H-22), the project facts (H-46) and,
since R2-11, the DOIs the answer cites -- each say "[Completion not accepted
yet: wrap-up step, asked once] ... this reminder is not repeated", and each
module's rule is that the next completion is accepted whatever it says. But
each step kept its own "asked" flag, so a step that did not hold the first
completion could hold the second.

R2-11 made that the common case for a literature answer: held for a DOI it
had not checked, the model checks it with ``host.verify_dois`` from a Cell
and fills the table's retraction column, as the prompt asks. That Cell is an
analysis Cell and the table a deliverable, so the next completion was held
again, now for a pipeline script -- a second full model round after being
told the first reminder would not be repeated. The reverse order (held for
the pipeline script, then for a DOI the rewritten answer added) did the same.

The steps are composed here exactly as ``SessionRunner`` composes them, over
a real Store.
"""

from __future__ import annotations

from openai4s.config import Config
from openai4s.server import cited_dois, project_facts
from openai4s.server.pipeline_wrapup import PipelineWrapup
from openai4s.store import get_store

_DOI = "10.1186/s13059-014-0550-8"


def _turn(tmp_path):
    store = get_store(Config(data_dir=tmp_path / "data").db_path)
    root = store.new_frame(kind="turn", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    # As in SessionRunner: the turn's baseline is taken before it runs.
    pipeline = PipelineWrapup(
        store=store, root_frame_id=root, workspace=workspace, applies=True
    )
    check = cited_dois.CitedDoiWrapup(
        store=store,
        root_frame_id=root,
        inner=project_facts.ProjectFactsWrapup(
            store=store, pipeline=pipeline, root_frame_id=root
        ).check,
        applies=True,
    ).check
    return store, root, workspace, check


def _cell(store, root, code):
    index = store.cell_count(root) + 1
    store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code=code,
        result={"stdout": "ok\n"},
        cell_index=index,
        state_revision=index,
    )


def _deliver(store, root, workspace, name):
    store.save_artifact(
        path=str(workspace / name),
        filename=name,
        content_type="text/csv",
        size_bytes=10,
        checksum=None,
        frame_id=root,
        root_frame_id=root,
    )


def _verified(store, root, dois):
    step_id = f"s-{root}-{store.step_count(root)}"
    store.add_step(step_id=step_id, frame_id=root, kind="search", input={"dois": dois})
    store.update_step(step_id, status="done", output={"results": []})


def test_held_for_a_doi_then_not_again_for_the_table_the_check_filled(tmp_path):
    store, root, workspace, check = _turn(tmp_path)
    try:
        metadata: dict = {}
        answer = {
            "summary": f"One paper fits: doi:{_DOI}.",
            "project_facts": [],
            "completion_bullets": ["Listed one paper"],
        }

        first = check(dict(answer), metadata)
        assert first is not None and _DOI in first and "not repeated" in first

        # As asked: one verify_dois call from a Cell, and the table of
        # papers written with its retraction column.
        _cell(store, root, f'rows = host.verify_dois(["{_DOI}"])["results"]')
        _verified(store, root, [_DOI])
        _deliver(store, root, workspace, "papers.csv")

        assert check(dict(answer), metadata) is None
    finally:
        store.close()


def test_held_for_the_pipeline_then_not_again_for_a_doi_added(tmp_path):
    store, root, workspace, check = _turn(tmp_path)
    try:
        _cell(store, root, "df = load()\nplot(df)")
        _deliver(store, root, workspace, "fig1.csv")
        metadata: dict = {}
        answer = {
            "summary": "IL6 is up 2.1-fold.",
            "project_facts": [],
            "completion_bullets": ["Plotted fig1"],
        }

        first = check(dict(answer), metadata)
        assert first is not None and "pipeline_script" in first

        rewritten = {
            **answer,
            "summary": f"IL6 is up 2.1-fold (DESeq2, doi:{_DOI}).",
            "pipeline_script": "pipeline.py",
        }
        assert check(rewritten, metadata) is None
    finally:
        store.close()


def test_one_reminder_still_asks_for_everything_that_holds(tmp_path):
    store, root, workspace, check = _turn(tmp_path)
    try:
        _cell(store, root, "df = load()\nplot(df)")
        _deliver(store, root, workspace, "fig1.csv")
        metadata: dict = {}

        note = check(
            {"summary": f"See doi:{_DOI}.", "completion_bullets": ["Plotted"]},
            metadata,
        )

        assert note is not None
        assert note.count("[Completion not accepted yet") == 1
        assert "pipeline_script" in note and "project_facts" in note and _DOI in note
        assert check({"summary": "x", "completion_bullets": ["Did"]}, metadata) is None
    finally:
        store.close()
