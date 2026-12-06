"""R2-12: a turn that ran a background job reruns its pipeline script there too.

In a real-model run of the background-job task the model put a 25-second job
in the background, waited for it without a sleeping Cell, and finished. The
H-22 reminder then asked for a pipeline script, "run once as a whole from a
cell", so the model reran the 25-second job in a Cell that blocked until it
ended: the thing the background job was there to avoid. For work that takes an
hour, that is an hour in a blocked Cell.

The reminder of a turn that ran a background job now asks for the whole run as
a background job, and says what to do when a rerun is not worth its time. The
prompt says to write the script first and make it the background job, so long
work runs once.
"""

from __future__ import annotations

from types import SimpleNamespace

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.config import Config
from openai4s.server.artifacts import BACKGROUND_KERNEL_ID, record_background_cell
from openai4s.server.pipeline_wrapup import (
    NUDGED_KEY,
    PipelineWrapup,
    _ran_a_background_job,
)
from openai4s.store import get_store

_DONE = {"summary": "Done.", "completion_bullets": ["Wrote the result"]}
_JOB = "import time\ntime.sleep(25)\nopen('slow_result.txt', 'w').write('4242')\n"
_RUNS_IT = 'import runpy\nrunpy.run_path("pipeline.py", run_name="__main__")\n'


class _Store:
    """The four reads the wrap-up check makes, over plain lists."""

    def __init__(self):
        self.cells: list[dict] = []
        self.artifacts: list[dict] = []

    def cell_count(self, _root):
        return len(self.cells)

    def list_cells(self, _root):
        return list(self.cells)

    def list_artifacts(self, _filters):
        return [dict(row) for row in self.artifacts]

    def artifact_role_marks(self, _ids):
        return {}


def _job(code=_JOB, *, status="ok", job_id="exec-66eea5f3bb12"):
    return {
        "producing_cell_id": job_id,
        "kernel_id": BACKGROUND_KERNEL_ID,
        "language": "python",
        "status": status,
        "code": code,
    }


def _turn(tmp_path, *, before=(), cells=()):
    """A turn that ran ``cells`` after an analysis Cell and delivered a file."""

    store = _Store()
    store.cells.extend(before)
    wrapup = PipelineWrapup(
        store=store, root_frame_id="f1", workspace=tmp_path, applies=True
    )
    store.cells.append(
        {
            "producing_cell_id": "c-1",
            "kernel_id": "python",
            "language": "python",
            "status": "ok",
            "code": "print(2**100)",
        }
    )
    store.cells.extend(cells)
    store.artifacts.append(
        {"artifact_id": "a1", "filename": "slow_result.txt", "latest_version_id": "v1"}
    )
    return wrapup


def test_a_turn_that_ran_a_background_job_is_asked_for_a_background_run(tmp_path):
    wrapup = _turn(tmp_path, cells=[_job()])
    metadata: dict = {}

    note = wrapup.check(dict(_DONE), metadata)

    assert note is not None and "names no `pipeline_script`" in note
    assert "This turn ran a background job" in note
    assert "do not rerun it in a cell" in note
    assert "`exec_background` with `import runpy; runpy.run_path(" in note
    assert "then `exec_wait`" in note
    assert "leave `pipeline_script` out" in note and "not rerun" in note
    assert "In one final python cell" not in note
    assert note.count("this reminder is not repeated") == 1
    assert metadata[NUDGED_KEY] is True
    assert wrapup.check(dict(_DONE), metadata) is None


def test_a_turn_without_one_is_asked_as_before(tmp_path):
    # A job of an earlier turn is not this turn's long work.
    wrapup = _turn(tmp_path, before=[_job()])

    note = wrapup.check(dict(_DONE), {})

    assert note is not None
    assert "In one final python cell, write it, run it once as a whole" in note
    assert '(`runpy.run_path("pipeline.py", run_name="__main__")`)' in note
    assert "exec_background" not in note and "background job" not in note
    assert "{run}" not in note and "{problem}" not in note


def test_the_background_run_it_asks_for_is_accepted_as_the_whole_run(tmp_path):
    (tmp_path / "pipeline.py").write_text(_JOB)
    named = {**_DONE, "pipeline_script": "pipeline.py"}

    ran = _turn(tmp_path, cells=[_job(_RUNS_IT)])
    assert ran.check(dict(named), {}) is None

    # The job that failed ran nothing as a whole, and the script is still long.
    failed = _turn(tmp_path, cells=[_job(_RUNS_IT, status="error")])
    note = failed.check(dict(named), {})
    assert note is not None and "no cell of this turn ran `pipeline.py`" in note
    assert "Run it once as a whole as a background job" in note


def test_a_recorded_background_job_is_what_the_reminder_looks_for(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    try:
        root = store.new_frame(kind="turn", status="ready")
        store.log_cell(
            frame_id=root,
            root_frame_id=root,
            code="print(2**100)",
            result={"stdout": "1267650600228229401496703205376\n"},
            cell_index=1,
            state_revision=1,
        )
        assert not _ran_a_background_job(store.list_cells(root))

        session = SimpleNamespace(root_frame_id=root, project_id="default")
        record_background_cell(
            store,
            session,
            "exec-66eea5f3bb12",
            {"code": _JOB, "stdout": "wrote 4242\n", "origin": "agent"},
            [{"filename": "slow_result.txt"}],
        )

        assert _ran_a_background_job(store.list_cells(root))
    finally:
        store.close()


def test_the_prompt_makes_the_script_the_background_job():
    prompt = " ".join(SYSTEM_PROMPT.split())

    assert (
        "When the work includes a long-running job, write the script first and "
        "run IT as the background job (`exec_background` with `import runpy; "
        'runpy.run_path("pipeline.py", run_name="__main__")`, then `exec_wait`)'
    ) in prompt
    assert "never again in a Cell that blocks until it ends" in prompt
