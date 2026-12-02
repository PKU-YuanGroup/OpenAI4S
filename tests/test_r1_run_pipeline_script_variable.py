"""R1-RUN-4: a pipeline script run through a variable counts as run.

H-22's wrap-up looked for the script's file name next to the call. A cell
that keeps the path in a variable -- ``SCRIPT = "pipeline.py"`` and then
``runpy.run_path(SCRIPT)``, in the same cell or a later one of the turn --
ran the script but was refused once, costing the turn a model call and a
reminder to do what it had just done.
"""

from __future__ import annotations

from openai4s.server.pipeline_wrapup import script_ran

_OK = {"status": "ok", "language": "python"}


def test_a_script_run_through_a_variable_counts():
    same_cell = 'import runpy\nSCRIPT = "pipeline.py"\nrunpy.run_path(SCRIPT)'
    assert script_ran([{**_OK, "code": same_cell}], "pipeline.py")

    later_cell = [
        {**_OK, "code": 'OUT = Path("results")\nSCRIPT = OUT / "pipeline.py"'},
        {**_OK, "code": "subprocess.run([sys.executable, SCRIPT], check=True)"},
    ]
    assert script_ran(later_cell, "pipeline.py")

    f_string = 'script: str = "pipeline.py"\nos.system(f"python {script}")'
    assert script_ran([{**_OK, "code": f_string}], "pipeline.py")


def test_a_variable_that_is_only_written_is_still_not_a_run():
    code = 'SCRIPT = "pipeline.py"\nPath(SCRIPT).write_text(SOURCE)\nprint(SCRIPT)'
    assert not script_ran([{**_OK, "code": code}], "pipeline.py")
