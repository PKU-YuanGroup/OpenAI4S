"""G-136: analysis code runs in cells; write_file is for deliverables.

One task wrote ``s1_covariance_check.py`` with write_file and then said it
would "run it directly as a cell and clean up the scratch script"; another
ran its whole R analysis as one script file. The Notebook was incomplete both
times. The shared prompt already said "Run analysis code AS a cell"; it now
also says what write_file is for, where the host file tools are listed too.
"""

from __future__ import annotations

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def test_the_shared_rule_says_what_write_file_is_for():
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "Run analysis code AS a cell." in prompt
        assert "is for those deliverables and for configuration files" in prompt
        assert "never for staging analysis code to run" in prompt


def test_the_web_host_file_tool_line_repeats_it():
    assert (
        "write_file is for deliverables and configuration, not for staging a "
        "script to run: analysis code runs as a cell." in _GATEWAY_PROMPT_EXTRA
    )
