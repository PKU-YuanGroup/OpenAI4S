"""R1-RUN-3: the H-22 wrap-up counts a pipeline script as run only when a call ran it.

``script_ran`` looked for the script's file name next to a "run" word on the
same source line. The file name in a comment, in a ``print`` telling the user
how to rerun it, or in the docstring of the script source that the cell itself
writes out ("Usage: python pipeline.py") counted as a run, so a completion
naming a script that never ran was accepted without the one reminder.
"""

from __future__ import annotations

from openai4s.server.pipeline_wrapup import script_ran

_OK = {"status": "ok", "language": "python"}

_WRITES_ITS_SOURCE = '''from pathlib import Path
SOURCE = """#!/usr/bin/env python3
\\"\\"\\"Rerun the whole analysis.

Usage:
    python pipeline.py
\\"\\"\\"
import pandas as pd
"""
Path("pipeline.py").write_text(SOURCE)
'''


def test_writing_or_mentioning_the_script_is_not_running_it():
    for code in (
        _WRITES_ITS_SOURCE,
        'Path("pipeline.py").write_text(SOURCE)\n'
        'print("Saved. Rerun with: python pipeline.py")',
        'Path("pipeline.py").write_text(SOURCE)  # later: python pipeline.py',
        'host.bash("cat pipeline.py")',
    ):
        assert not script_ran([{**_OK, "code": code}], "pipeline.py"), code


def test_a_call_that_runs_the_script_still_counts():
    for code in (
        'import runpy\nrunpy.run_path("pipeline.py", run_name="__main__")',
        'exec(open("pipeline.py").read())',
        'host.bash("python pipeline.py --seed 1")',
        'subprocess.run(\n    [sys.executable, "out/pipeline.py"], check=True)',
        'os.system("python3 pipeline.py")',
        _WRITES_ITS_SOURCE + 'runpy.run_path("pipeline.py")',
    ):
        assert script_ran([{**_OK, "code": code}], "pipeline.py"), code
