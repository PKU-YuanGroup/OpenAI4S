"""R5-ROB-4: a value too deep to encode still gets its audit row and its step end.

``HostDispatcher.__call__`` writes the ``host_call_log`` row in its
``finally``, then emits the step-end event. ``MetadataRepository.log``
previewed the arguments with ``json.dumps`` and caught only TypeError and
ValueError, so arguments nested past what ``json.dumps`` follows raised
RecursionError out of that ``finally``: the call's own answer was replaced
by the RecursionError, no audit row was written, and the step-end event
after it never ran, so the step card stayed "running". ``_result_audit``
fell back to ``repr`` for a result ``json.dumps`` refused, and ``repr``
recurses the same way.

Through a real kernel the window is narrow and depends on the interpreter:
on 3.11.16, arguments 951 to 954 levels deep decoded in the manager and
then failed to encode in the ``finally`` (four calls, no audit row, two
step cards never ended). These tests use 1,500,000 levels, past
``json.dumps`` and ``repr`` on every interpreter CI runs, and call the
writer and the dispatcher directly.
"""

from __future__ import annotations

import json

from openai4s.config import Config
from openai4s.host_dispatch import HostDispatcher
from openai4s.store import get_store

DEPTH = 1_500_000


def _nest(depth: int) -> list:
    root: list = []
    node = root
    for _ in range(depth - 1):
        child: list = []
        node.append(child)
        node = child
    return root


def _rows(store) -> list[dict]:
    rows = store._conn.execute(
        "SELECT method, args_preview, result_preview, result_digest, ok "
        "FROM host_call_log"
    ).fetchall()
    return [dict(row) for row in rows]


def test_the_writer_takes_arguments_too_deep_to_encode(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)

    store.log_host_call(
        method="mcp_call",
        args=[{"server": "s", "tool": "t", "args": {"x": _nest(DEPTH)}}],
        ok=False,
        frame_id="frame-deep",
        result={"error": "refused"},
    )

    [row] = _rows(store)
    assert row["method"] == "mcp_call"
    assert row["args_preview"] == "<unserializable>"
    assert row["ok"] == 0


def test_the_writer_takes_a_result_too_deep_to_encode(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)

    store.log_host_call(
        method="mcp_call",
        args=[{"server": "s", "tool": "t"}],
        ok=True,
        frame_id="frame-deep",
        result=_nest(DEPTH),
    )

    [row] = _rows(store)
    assert json.loads(row["result_preview"]) == {"type": "array", "size": 1}
    # No digest rather than the digest of a stand-in text that every such
    # result would share: a digest here claims "this exact content".
    assert row["result_digest"] is None
    assert row["args_preview"] == '[{"server": "s", "tool": "t"}]'


def test_a_call_with_arguments_too_deep_to_encode_answers_and_ends(tmp_path):
    steps: list[dict] = []
    dispatcher = HostDispatcher(Config(data_dir=tmp_path), frame_id="frame-deep")
    dispatcher.on_step = steps.append
    # ``mcp_prompt_get`` puts its arguments on the step card without encoding
    # them, so the card opens at this depth. (``mcp_call`` renders its
    # arguments into the card's request line first; at this depth that fails
    # and the call gets no card at all, leaving no step end to check.)
    spec = {"server": "absent", "name": "p", "arguments": {"x": _nest(DEPTH)}}

    try:
        answer: object = dispatcher("mcp_prompt_get", [spec])
    except RecursionError:
        raise
    except Exception as exc:  # noqa: BLE001 - the call's own refusal
        answer = exc

    # The answer is the call's own, not the audit writer's RecursionError.
    assert "recursion" not in str(answer).lower(), answer
    [row] = _rows(dispatcher.store)
    assert row["method"] == "mcp_prompt_get"
    assert row["args_preview"] == "<unserializable>"
    starts = [s["step_id"] for s in steps if s.get("phase") != "end"]
    ends = [s["step_id"] for s in steps if s.get("phase") == "end"]
    assert starts, "the call projected no step card; nothing to check"
    assert ends == starts
