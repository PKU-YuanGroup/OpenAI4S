"""G-78: the prompt and the file tools name the same two writable places.

The Web prompt told the model to put scratch files and clones in ``/tmp``; the
kernel sandbox makes ``/tmp`` read-only and ``write_file`` refused any path
outside the workspace with "stay inside your working dir". Two tasks each spent
a call on that contradiction.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.config import Config, LLMConfig
from openai4s.host_dispatch import HostDispatcher
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def _dispatcher(tmp_path: Path) -> HostDispatcher:
    cfg = Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    return HostDispatcher(cfg=cfg, frame_id="frame-1")


def test_the_web_prompt_names_the_private_temp_dir_not_tmp():
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA

    assert "use /tmp" not in web
    assert "put it in /tmp" not in web
    assert "`tempfile.gettempdir()` in a python cell" in web
    assert "`$TMPDIR` in `host.bash`" in web
    assert "`/tmp` itself is read-only under the kernel sandbox" in web
    assert "reach only the working dir" in web


@pytest.mark.parametrize("path", ["/tmp/scratch.py", "../scratch.py"])
def test_a_write_outside_the_workspace_names_both_valid_places(tmp_path, path):
    dispatcher = _dispatcher(tmp_path)

    with pytest.raises(ValueError) as refused:
        dispatcher("write_file", [{"path": path, "content": "print(1)"}])

    message = str(refused.value)
    assert message.startswith("path escapes the workspace:")
    assert "stay inside your working dir" not in message
    # Place one: the workspace, through a relative path.
    assert "reach only the session workspace" in message
    assert "relative to it" in message
    # Place two: the kernel's private temporary directory, from a cell.
    assert "tempfile.gettempdir()" in message
    assert "$TMPDIR" in message
    assert "/tmp itself is read-only" in message
