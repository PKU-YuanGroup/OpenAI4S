"""A code-mode entry point too deep for ``compile()`` is refused, not a crash (R4-DEEP-2).

The completion verifier compiles each Python entry point the model names. A
long operator chain -- a generated table written as one ``a + b + ...``
expression -- makes ``compile()`` raise ``RecursionError`` (or, on 3.14, its
"Stack overflow ... during compilation" form), which the verifier did not
catch. Through ``host.submit_output`` that error reached the Cell; through a
native ``finalize_response`` nothing caught it, and the Web turn ended
"internal error" instead of telling the model what to fix.

The source below fails to compile on every supported interpreter (3.10,
supported through 1.0.2, and 3.11 at about 3k terms, 3.12/3.13 at about 10k,
3.14 at about 75k).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from openai4s.agent.actions import (
    FINALIZE_RESPONSE_NAME,
    FinalizeAction,
    NativeToolCall,
)
from openai4s.agent.finalize import execute_finalize_action
from openai4s.host.code_evidence import CodeEvidenceContext, verify_code_evidence
from openai4s.host.completion import CompletionService

_DEEP_SOURCE = "c = 1\ntotal = " + "+".join(["c"] * 200_000) + "\n"


def _workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    (root / "tests").mkdir(parents=True)
    (root / "pipeline.py").write_text(_DEEP_SOURCE, encoding="utf-8")
    (root / "tests" / "test_pipeline.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    return root


def _context(root: Path) -> CodeEvidenceContext:
    paths = ("pipeline.py", "tests/test_pipeline.py")
    return CodeEvidenceContext(
        search_roots=(root,),
        artifact_checksums={
            path: frozenset({hashlib.sha256((root / path).read_bytes()).hexdigest()})
            for path in paths
        },
        test_receipt=lambda cell_id, command: cell_id == "cell-7",
        turn_id="turn-current",
        branch_id="frame-1",
        artifact_names=frozenset(paths),
        cell_lookup=lambda cell_id: {
            "root_frame_id": "frame-1",
            "status": "ok",
            "stdout": "1 passed in 0.01s\n",
        },
        frame_id="frame-1",
    )


def _payload() -> dict:
    return {
        "summary": "built the pipeline",
        "completion_bullets": ["Wrote the pipeline"],
        "source_files": [{"path": "pipeline.py"}, {"path": "tests/test_pipeline.py"}],
        "entry_points": ["pipeline.py"],
        "architecture_summary": "pipeline.py computes the total; tests/ covers it.",
        "test_evidence": [
            {"command": "python -m pytest tests/", "producing_cell_id": "cell-7"}
        ],
    }


def test_an_entry_point_too_deep_to_compile_is_refused(tmp_path):
    root = _workspace(tmp_path)
    error = verify_code_evidence(
        _payload(), task_mode="reusable_pipeline", context=_context(root)
    )
    assert error and "does not compile" in error and "pipeline.py" in error


def test_finalize_answers_the_model_instead_of_failing_the_turn(tmp_path):
    root = _workspace(tmp_path)
    service = CompletionService(
        task_mode=lambda: "reusable_pipeline", code_evidence=lambda: _context(root)
    )
    call = NativeToolCall(
        id="call-1",
        wire_id="w-1",
        name=FINALIZE_RESPONSE_NAME,
        ordinal=0,
        raw_arguments="{}",
        arguments=_payload(),
    )
    outcome = execute_finalize_action(
        FinalizeAction(call=call), code_evidence=service.verify_code_claims
    )
    assert outcome.completion is None
    assert outcome.history_messages[0]["is_error"] is True
    assert "does not compile" in outcome.history_messages[0]["content"]
