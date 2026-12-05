"""G-136, corrected by H-22: analysis steps run in cells; the pipeline is a file.

G-136 saw a task write ``s1_covariance_check.py`` and run it, and told the
model that write_file was "never for staging analysis code to run". H-22
found the opposite gap: no analysis left a script that reruns it. What stays
is the M-15 rule -- the steps of an analysis run as cells, so the Notebook
holds them -- and what changed is that the one standalone pipeline script an
analysis ends with is a deliverable, written to a file and run as a whole.
"""

from __future__ import annotations

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA
from openai4s.tools.registry import format_tool_result, get_tool


def test_the_shared_rule_keeps_cells_and_allows_the_pipeline_file():
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "Run analysis code AS a cell." in prompt
        assert "never for staging analysis code to run" not in prompt
        assert "writing it to a file and running it as a whole is right" in prompt


def test_the_web_host_file_tool_line_names_the_pipeline():
    assert "not for staging a script to run" not in _GATEWAY_PROMPT_EXTRA
    assert (
        "including the one standalone pipeline script an analysis ends with; "
        "the analysis steps themselves run as cells." in _GATEWAY_PROMPT_EXTRA
    )


def test_the_written_script_note_leaves_room_for_the_pipeline():
    note = format_tool_result(get_tool("write_file"), {"path": "pipeline.py"})
    assert "nothing has run it" in note
    assert "standalone pipeline script that wraps up a finished analysis" in note
