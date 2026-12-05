"""H-77 follow-up: the native ``delegate_task`` tool hands files to a child.

``host.delegate(inputs=[...])`` from a Python Cell records each attached
file's hash, and the child's page shows it. A model that delegates through
the JSON tool could not say which files it was handing over: the tool's
schema refused ``inputs`` (``$.inputs: unknown property is not allowed``).

These drive the native tool through the seam the CLI and Web loops share
(``execute_tool_call``) into a real HostDispatcher, DelegationRunner and
child kernel; only the LLM is scripted.
"""

from __future__ import annotations

import hashlib

import openai4s.agent.loop as loop_mod
from openai4s.agent.delegation_inputs import INPUT_LIMIT
from openai4s.host_dispatch import HostDispatcher
from openai4s.server.subagent_view import subagent_view
from openai4s.tools.delegation import DelegateTaskTool
from openai4s.tools.registry import execute_tool_call
from tests.test_h77_delegation_inputs import SCRIPT, _honest, _runner, _Scripted


def test_the_tool_schema_takes_inputs_like_the_host_method():
    tool = DelegateTaskTool()
    assert (
        tool.validation_error({"request": "Run sim.py.", "inputs": ["sim.py"]}) is None
    )
    # The host method's limit: a list of at most INPUT_LIMIT non-empty paths.
    assert tool.input_schema()["properties"]["inputs"]["maxItems"] == INPUT_LIMIT
    for wrong in ("sim.py", [""], [3], ["sim.py"] * (INPUT_LIMIT + 1)):
        assert tool.validation_error({"request": "Run it.", "inputs": wrong})
    # Explicit null still means absent on this door.
    assert tool.validation_error({"request": "Run it.", "inputs": None}) is None


def test_a_native_call_hands_its_files_to_the_child(monkeypatch, tmp_path):
    scripted = _Scripted(_honest)
    monkeypatch.setattr(loop_mod, "chat", scripted)
    runner, workspace = _runner(tmp_path)
    parent = runner.parent_frame_id
    dispatcher = HostDispatcher(
        runner.cfg, delegate_fn=runner, frame_id=parent, workspace=workspace
    )
    calls: list[tuple[str, list]] = []
    answers: list = []

    def recording(method, args, **kw):
        calls.append((method, args))
        answer = dispatcher(method, args, **kw)
        answers.append(answer)
        return answer

    try:
        text, ok = execute_tool_call(
            recording,
            {
                "name": "delegate_task",
                "arguments": {
                    "request": "Run sim.py and report the total.",
                    "title": "Run the script",
                    "inputs": ["sim.py"],
                },
            },
        )
    finally:
        runner.close()

    assert ok, text
    # The call reached the dispatcher with the paths the model named.
    assert [method for method, _args in calls] == ["delegate"]
    assert calls[0][1][0]["inputs"] == ["sim.py"]

    expected = hashlib.sha256(SCRIPT.encode()).hexdigest()
    # The child's brief names the file by its recorded hash.
    [brief] = scripted.briefs
    assert f"sim.py (sha256 {expected}" in brief
    row = {
        "path": "sim.py",
        "sha256": expected,
        "bytes": len(SCRIPT.encode()),
        "sha256_after": expected,
        "unchanged": True,
    }
    [envelope] = answers
    assert envelope["inputs"] == [row]
    assert envelope["deviations"] == []
    assert envelope["inputs_check"]["same_bytes"] is True

    # The child's stored record, and the page built from it, carry the hashes.
    record = runner.store.delegation_child_record(parent, envelope["child_id"])
    assert record["result"]["inputs"] == [row]
    page = subagent_view(runner.store, envelope["frame_id"])
    assert page is not None
    assert page["result"]["inputs"] == [row]
