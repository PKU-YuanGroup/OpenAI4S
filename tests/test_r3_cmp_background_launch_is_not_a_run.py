"""R3-CMP-2: starting a background job is not running the pipeline script.

R2-12 tells a turn that ran a background job to rerun its pipeline script as
a background job (``exec_background`` running ``runpy.run_path``, then
``exec_wait``), and the prompt asks for that on the first completion. Its
commit pins that a failed job does not count as the whole run. Through the
job's own record it does not; but the Cell that *started* the job --
``host.exec_background("import runpy; runpy.run_path('pipeline.py', ...)")``
-- finished ``ok`` whatever the job then did, and ``exec_background`` was one
of the callables ``script_ran`` reads as running a file. So a pipeline whose
only run failed, or was still running, was accepted at once, and the answer
printed it as the script that "reruns the whole analysis".
"""

from __future__ import annotations

from types import SimpleNamespace

from openai4s.config import Config
from openai4s.server.artifacts import record_background_cell
from openai4s.server.pipeline_wrapup import PipelineWrapup, script_ran
from openai4s.store import get_store

_RUN = "import runpy; runpy.run_path('pipeline.py', run_name='__main__')"
_LAUNCH = f'job = host.exec_background("{_RUN}")\nprint(job["exec_id"])'
_NAMED = {
    "summary": "Done.",
    "pipeline_script": "pipeline.py",
    "project_facts": [],
    "completion_bullets": ["Wrote the pipeline"],
}


def _turn(tmp_path, job_outcome):
    """A turn that analysed, delivered a file, and launched pipeline.py."""

    store = get_store(Config(data_dir=tmp_path / "data").db_path)
    root = store.new_frame(kind="turn", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "pipeline.py").write_text("print(4242)\n")
    wrapup = PipelineWrapup(
        store=store, root_frame_id=root, workspace=workspace, applies=True
    )
    for index, code in enumerate(("print(2**100)", _LAUNCH), 1):
        store.log_cell(
            frame_id=root,
            root_frame_id=root,
            code=code,
            result={"stdout": "ok\n"},
            cell_index=index,
            state_revision=index,
        )
    store.save_artifact(
        path=str(workspace / "result.csv"),
        filename="result.csv",
        content_type="text/csv",
        size_bytes=5,
        checksum=None,
        frame_id=root,
        root_frame_id=root,
    )
    if job_outcome is not None:
        session = SimpleNamespace(root_frame_id=root, project_id="default")
        record_background_cell(
            store, session, "exec-66eea5f3bb12", {"code": _RUN, **job_outcome}, []
        )
    return store, root, wrapup


def test_a_failed_background_run_of_the_script_is_not_the_whole_run(tmp_path):
    store, root, wrapup = _turn(
        tmp_path, {"stdout": "", "error": "Traceback: FileNotFoundError"}
    )
    try:
        cells = store.list_cells(root)
        assert not script_ran(cells, "pipeline.py")
        note = wrapup.check(dict(_NAMED), {})
        assert note is not None
        assert "no cell of this turn ran `pipeline.py` as a whole" in note
        # The reminder knows this turn ran a background job.
        assert "Run it once as a whole as a background job" in note
    finally:
        store.close()


def test_a_background_run_still_going_is_not_the_whole_run(tmp_path):
    store, root, wrapup = _turn(tmp_path, None)
    try:
        assert not script_ran(store.list_cells(root), "pipeline.py")
        note = wrapup.check(dict(_NAMED), {})
        assert note is not None and "no cell of this turn ran `pipeline.py`" in note
    finally:
        store.close()


def test_a_background_run_that_finished_is_the_whole_run(tmp_path):
    store, root, wrapup = _turn(tmp_path, {"stdout": "4242\n"})
    try:
        assert script_ran(store.list_cells(root), "pipeline.py")
        assert wrapup.check(dict(_NAMED), {}) is None
    finally:
        store.close()
