"""Engine-owned structured finalization for non-scientific turns.

``finalize_response`` is deliberately not a control-plane ``Tool`` and is
never registered in :mod:`openai4s.tools.registry`.  It is a terminal action
understood by the agent engine: providers receive a metadata-only ``ToolSpec``
and the Host validates the same closed schema again before accepting the
completion.

Scientific execution keeps its existing, stronger cell-completion contract:
``host.submit_output(...)`` remains the only completion signal emitted from a
Python Code-as-Action cell.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Callable, Iterable, Mapping, MutableMapping, TypedDict

from openai4s.host.completion import (
    first_english_word,
    main_table_shape_error,
    validate_completion_bullets,
)
from openai4s.tools import ToolSpec, finalize_tool_batch, validate_json_schema

from .actions import (
    FINALIZE_RESPONSE_NAME,
    FinalizeAction,
    NativeToolCall,
    extract_action,
)
from .models import ExecutionOutcome


class CompletionRecord(TypedDict):
    """The completion payload shared with ``host.submit_output`` consumers."""

    output: dict[str, Any]
    completion_bullets: list[str]


class ExecutionEvidence(TypedDict):
    """What this run has actually executed, counted at the execution sites."""

    cells: int
    tool_calls: int


#: ``RunState.metadata`` key under which executors accumulate the evidence.
EXECUTION_EVIDENCE_KEY = "execution_evidence"

#: Past-tense verbs that assert executed work: computation, real I/O, or a
#: produced file. A deliberately conservative core set — a verb belongs here
#: only when a bullet starting with it is dishonest without a cell or tool run
#: backing it. Reflective verbs (``explained``, ``answered``, ``summarised``,
#: ``compared`` …) stay out: they describe reasoning over what is already in
#: context, which needs no execution.
_EXECUTION_CLAIM_STARTERS = frozenset(
    {
        "aligned",
        "benchmarked",
        "built",
        "calculated",
        "computed",
        "converted",
        "created",
        "downloaded",
        "executed",
        "exported",
        "fetched",
        "fitted",
        "folded",
        "generated",
        "installed",
        "measured",
        "overwrote",
        "plotted",
        "produced",
        "profiled",
        "queried",
        "ran",
        "rebuilt",
        "rendered",
        "reran",
        "retrieved",
        "rewrote",
        "saved",
        "simulated",
        "trained",
        "uploaded",
        "wrote",
    }
)


def note_execution_evidence(
    metadata: MutableMapping[str, Any], *, cells: int = 0, tool_calls: int = 0
) -> None:
    """Record that this run really executed a cell or native tool calls.

    Executors call this at the execution site — after the kernel ran, or after
    a dispatched call reported ok — never for a safety-gate refusal, a static
    precheck block, a permission denial or a failed dispatch, so the
    finalize-time reconciliation reads what happened rather than what was
    attempted.
    """

    current = metadata.get(EXECUTION_EVIDENCE_KEY)
    if not isinstance(current, dict):
        current = {"cells": 0, "tool_calls": 0}
        metadata[EXECUTION_EVIDENCE_KEY] = current
    current["cells"] = _count(current.get("cells")) + cells
    current["tool_calls"] = _count(current.get("tool_calls")) + tool_calls


def execution_evidence(metadata: Mapping[str, Any]) -> ExecutionEvidence:
    """The run's accumulated evidence; zero counts when nothing was recorded."""

    current = metadata.get(EXECUTION_EVIDENCE_KEY)
    if not isinstance(current, Mapping):
        return {"cells": 0, "tool_calls": 0}
    return {
        "cells": _count(current.get("cells")),
        "tool_calls": _count(current.get("tool_calls")),
    }


def _count(value: Any) -> int:
    return value if isinstance(value, int) and value >= 0 else 0


def reconcile_completion_claims(
    arguments: Mapping[str, Any], evidence: Mapping[str, Any]
) -> str | None:
    """Reject completion payloads whose claims outrun the turn's ledger.

    A run that executed nothing — no code cell, no native tool — cannot have
    computed metrics, produced artifacts, or completed an execution-shaped
    action. Accepting such a payload publishes provenance that is wrong rather
    than absent, so it is refused as a repairable validation error: the model
    can perform the work and finalize again, or restate the completion in
    non-execution terms.

    The check is conservative on purpose: any recorded cell or tool call
    satisfies it, and CJK bullets (no tense morphology) are never flagged.

    ``artifacts`` and ``metrics`` inside the ``fields`` object are claims too:
    a delegating parent reads that object lifted to the top of the child's
    output (Item 12), where the same values would have been refused.
    """

    if _count(evidence.get("cells")) > 0 or _count(evidence.get("tool_calls")) > 0:
        return None
    fields = arguments.get("fields")
    nested: Mapping[str, Any] = fields if isinstance(fields, Mapping) else {}
    claims: list[str] = []
    bullets = arguments.get("completion_bullets")
    if isinstance(bullets, list):
        # R3-CMP-4: a hyphenated verb is read joined, as the tense rule reads
        # it: "Re-ran" passes that rule since R2-1 and is the claim "Reran" is.
        flagged = [
            str(bullet)
            for bullet in bullets
            if (first_english_word(bullet) or "").replace("-", "")
            in _EXECUTION_CLAIM_STARTERS
        ]
        if flagged:
            claims.append(
                "completion bullets claim executed work ("
                + "; ".join(repr(item) for item in flagged)
                + ")"
            )
    if arguments.get("artifacts"):
        claims.append("'artifacts' names produced files")
    elif nested.get("artifacts"):
        claims.append("'fields.artifacts' names produced files")
    if arguments.get("metrics"):
        claims.append("'metrics' reports measured values")
    elif nested.get("metrics"):
        claims.append("'fields.metrics' reports measured values")
    if not claims:
        return None
    return (
        "completion claims are not backed by this run's ledger: "
        + "; ".join(claims)
        + ". No code cell and no tool ran this turn. Either perform the "
        "claimed work first (run a cell or call a tool), or restate the "
        "completion without execution claims and omit artifacts/metrics."
    )


_TEXT_ITEM = {"type": "string", "minLength": 1, "maxLength": 2_000}
_FINALIZE_RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "summary": {
            "type": "string",
            "minLength": 1,
            "maxLength": 4_000,
            "description": (
                "The answer, grounded in work that actually completed. Its "
                "first sentence states the conclusion (e.g. '3 of 8 compounds "
                "are reliable, 3 usable with caveats, 2 undetermined'). "
                "Markdown is rendered: short paragraphs, sections named for "
                "their content, and a table for per-item results. Shown "
                "only when this reply has no text of its own: when the reply "
                "text already answers, the user reads that text, so never "
                "recap, restate or describe the reply here."
            ),
        },
        "main_table": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 200},
                "columns": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 120},
                    "minItems": 1,
                    "maxItems": 12,
                },
                "rows": {
                    "type": "array",
                    "items": {
                        "type": "array",
                        "items": {"type": "string", "maxLength": 500},
                        "maxItems": 12,
                    },
                    "maxItems": 50,
                },
                "path": {"type": "string", "minLength": 1, "maxLength": 1_000},
                "max_rows": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            "additionalProperties": False,
            "description": (
                "When the user asked for a table (a literature table, per-gene "
                "or per-sample results), that table: it is shown in the answer "
                "body right under the summary, and the other fields only "
                "supplement it. Give `columns` + `rows` (cells as text, at "
                "most 50 rows), or `path` of the CSV/TSV this run wrote, whose "
                "first `max_rows` rows (default 20) are shown with a link to "
                "the rest. Add a `#` column when the answer refers to rows by "
                "number."
            ),
        },
        "pipeline_script": {
            "type": "string",
            "minLength": 1,
            "maxLength": 1_000,
            "description": (
                "Workspace path of the ONE standalone pipeline script that "
                "reruns this analysis from its input files to its main results "
                "(parameters as constants at the top), which this run executed "
                "once as a whole. An analysis that produced deliverables names "
                "it here; a generated Word/PowerPoint/PDF names its generator."
            ),
        },
        "project_facts": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 200},
            "maxItems": 5,
            "description": (
                "What a later session in this project should know so it does "
                "not find it out again, one short sentence each: what the data "
                "is (files, layout, units), design decisions taken and why, and "
                "this environment's pitfalls (a missing package, a blocked "
                "site, the export route that works). Put to the user as "
                "proposed memories for this project; each is kept only when "
                "the user keeps it. [] when there is nothing worth keeping. "
                "Never results, data values or credentials."
            ),
        },
        "findings": {
            "type": "array",
            "items": _TEXT_ITEM,
            "maxItems": 50,
            "description": "Optional evidence-backed findings.",
        },
        "metrics": {
            "type": "object",
            "additionalProperties": {"type": "number"},
            "description": (
                "Optional finite numeric metrics a reader needs, keyed by short "
                "plain-language labels rather than code identifiers, in the "
                "user's language and with the unit (e.g. 'IL6 fold change', "
                "'IL6 CI low', 'IL6 CI high', 'IL6 p (adjusted)'): label "
                "several quantities of one item '<item> <quantity>' and they "
                "share a row. Only measured or estimated quantities: counts of "
                "the work itself (papers included, DOIs verified, files "
                "written) are not metrics; with none, leave this out."
            ),
        },
        "artifacts": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 1_000},
            "maxItems": 100,
            "description": "Optional artifact IDs, version IDs, or workspace paths.",
        },
        "deliverables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1_000},
                    "description": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 200,
                    },
                    "primary": {"type": "boolean"},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            "maxItems": 100,
            "description": (
                "Optional: per delivered file (workspace path), one line on "
                "what it holds, e.g. 'all fitted parameters, one row per "
                "compound'. Shown beside the file in the answer and in Files. "
                "Mark the files the answer is for `primary: true`; the rest "
                "are folded under 'Other files' (by default reports and "
                "figures lead)."
            ),
        },
        "limitations": {
            "type": "array",
            "items": _TEXT_ITEM,
            "maxItems": 50,
            "description": "Optional limitations or unresolved uncertainty.",
        },
        "next_steps": {
            "type": "array",
            "items": _TEXT_ITEM,
            "maxItems": 20,
            "description": "Optional concrete follow-up steps.",
        },
        "completion_bullets": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 500},
            "minItems": 1,
            "maxItems": 4,
            "description": (
                "One to four short phrases naming the work this turn completed, "
                "kept for the record; in English each starts with a past-tense "
                "verb ('Computed ...', 'Saved ...'). Not a recap of the reply."
            ),
        },
        "source_files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "minLength": 1, "maxLength": 1_000},
                    "sha256": {"type": "string", "minLength": 64, "maxLength": 64},
                },
                "required": ["path"],
                "additionalProperties": False,
            },
            "maxItems": 200,
            "description": (
                "Source files this run saved. Required and verified for the "
                "reusable_pipeline and codebase_change task modes."
            ),
        },
        "entry_points": {
            "type": "array",
            "items": {"type": "string", "minLength": 1, "maxLength": 1_000},
            "maxItems": 20,
            "description": (
                "Runnable entry-point paths. Python entries must compile from "
                "their own source; they are never executed to check that."
            ),
        },
        "architecture_summary": {
            "type": "string",
            "minLength": 1,
            "maxLength": 4_000,
            "description": "One paragraph naming what each module owns.",
        },
        "test_evidence": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "command": {"type": "string", "minLength": 1, "maxLength": 1_000},
                    "producing_cell_id": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 200,
                    },
                },
                "required": ["command", "producing_cell_id"],
                "additionalProperties": False,
            },
            "maxItems": 50,
            "description": (
                "Test commands and the id of the cell that ran each. There is "
                "deliberately no field for the output: pass/fail is read off "
                "the recorded stdout of that cell, never from a claim."
            ),
        },
        "review_outcomes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "finding": {"type": "integer", "minimum": 1, "maximum": 99},
                    "outcome": {
                        "type": "string",
                        "enum": ["fixed", "not_reproduced", "unresolved"],
                    },
                    "note": {"type": "string", "maxLength": 500},
                },
                "required": ["finding", "outcome"],
                "additionalProperties": False,
            },
            "maxItems": 50,
            "description": (
                "Only when this turn answers review findings: one entry per "
                "finding, by its number, saying whether it was fixed (and the "
                "corrected file saved), did not reproduce, or is unresolved."
            ),
        },
        "reusable": {
            "type": "boolean",
            "description": (
                "Optional: true when this work would be worth rerunning on "
                "similar inputs (same layout, same pipeline); the user is "
                "then offered to save it as a Skill. Nothing is saved for "
                "them."
            ),
        },
        "task_status": {
            "type": "string",
            "enum": ["completed", "partial", "blocked", "failed"],
            "description": (
                "Optional honest machine-readable completion status; omitted "
                "means completed. Declare partial/blocked/failed instead of "
                "dressing an incomplete task as done."
            ),
        },
        "fields": {
            "type": "object",
            "additionalProperties": True,
            "description": (
                "Only for a delegated task whose brief lists required output "
                "fields: those fields by name with their values, e.g. "
                '{"gene": "TP53", "n_rows": 1500}. Leave it out otherwise.'
            ),
        },
    },
    "required": ["summary", "completion_bullets"],
    "additionalProperties": False,
}


def finalize_response_schema() -> dict[str, Any]:
    """Return an isolated copy of the Host-enforced completion schema."""

    return copy.deepcopy(_FINALIZE_RESPONSE_SCHEMA)


def finalize_response_tool_spec() -> ToolSpec:
    """Return the provider-neutral terminal declaration.

    The schema is closed and is strictly revalidated by the Host.  Wire-level
    ``strict`` stays false because the portable strict subset requires every
    declared property to be required, which would make the structured fields
    that are intentionally optional impossible to omit.
    """

    return ToolSpec(
        name=FINALIZE_RESPONSE_NAME,
        description=(
            "Finish the current response with a structured, evidence-grounded "
            "completion. Call this only when it is the sole tool call in the "
            "assistant turn. It does not replace host.submit_output for a "
            "Python scientific cell. Lead with the conclusion in one "
            "sentence; put per-item results in a Markdown table; numeric "
            "metrics are shown as a table. When the user asked for a table, "
            "give it as `main_table`: it is the body of the answer."
        ),
        input_schema=finalize_response_schema(),
        strict=False,
    )


def with_finalize_response(tools: Iterable[Any]) -> tuple[Any, ...]:
    """Append the engine terminal declaration to a provider tool catalogue."""

    values = tuple(tools)
    names = {_tool_spec_name(tool) for tool in values}
    if FINALIZE_RESPONSE_NAME in names:
        raise ValueError(
            "finalize_response is engine-owned and cannot be supplied by a tool registry"
        )
    return (*values, finalize_response_tool_spec())


def _tool_spec_name(tool: Any) -> str:
    if not isinstance(tool, Mapping):
        return str(getattr(tool, "name", "") or "")
    function = tool.get("function")
    source = function if isinstance(function, Mapping) else tool
    return str(source.get("name") or "")


def validate_finalize_arguments(arguments: Any) -> str | None:
    """Host-side validation for one provider-originated terminal payload."""

    issues = validate_json_schema(
        arguments,
        _FINALIZE_RESPONSE_SCHEMA,
        unknown_properties="forbid",
    )
    if issues:
        return "invalid arguments: " + "; ".join(str(issue) for issue in issues)
    # Preserve parity with the in-kernel completion contract: JSON Schema can
    # express the cardinality and non-empty strings, while this semantic guard
    # verifies that the bullets describe completed work.
    bullet_error = validate_completion_bullets(arguments["completion_bullets"])
    if bullet_error is not None:
        return str(bullet_error)
    error = _main_table_error(arguments.get("main_table"))
    fields = arguments.get("fields")
    nested = fields.get("main_table") if isinstance(fields, Mapping) else None
    if error is None and isinstance(nested, Mapping):
        # Item 12: a parent reads ``fields`` lifted to the top of the child's
        # output, so a table there answers to the same rule.
        error = _main_table_error(nested, parent="fields.")
    return error


def _main_table_error(table: Any, parent: str = "") -> str | None:
    """H-18: a main table needs rows to show -- inline, or a file's.

    ``parent`` is the path to the object holding the table, for the error.
    """

    if table is None:
        return None
    rows = table.get("rows")
    if rows:
        if not table.get("columns"):
            return f"invalid arguments: $.{parent}main_table: `rows` need `columns`"
        shape = main_table_shape_error(table)
        return f"invalid arguments: $.{parent}{shape}" if shape else None
    if table.get("path"):
        return None
    return (
        f"invalid arguments: $.{parent}main_table: give `columns` + `rows`, or "
        "the `path` of the CSV/TSV this run wrote"
    )


def _completion_record(arguments: Mapping[str, Any]) -> CompletionRecord:
    """Build the existing renderer-compatible completion envelope."""

    payload = copy.deepcopy(dict(arguments))
    bullets = list(payload.pop("completion_bullets"))
    return {
        "output": payload,
        "completion_bullets": bullets,
    }


def displaced_cell_refusal(reply_content: str | None) -> str | None:
    """Refuse a completion sent beside a complete cell that did not run.

    Routing runs only the native call when a reply carries both, so the cell
    never executes -- and an accepted ``finalize_response`` then ends the turn
    on results that were never computed. Seen live (usability re-test,
    2026-11-24): a reply carried the analysis cell and the finalize, the
    finalize was accepted, and the answer cited a figure that was never drawn.
    Refusing keeps the turn open so the next reply can run the cell.
    """

    if not isinstance(reply_content, str) or not reply_content:
        return None
    cell = extract_action(reply_content)
    if cell is None:
        return None
    return (
        f"this reply also carried a ```{cell.language} cell, which was not "
        "executed, so a completion cannot rest on it. Run the cell first (as "
        "the only action of your next reply), then finalize with what it "
        "actually produced."
    )


def execute_finalize_action(
    action: FinalizeAction,
    *,
    refusal: str | None = None,
    stop_reason: str | None = None,
    evidence: Mapping[str, Any] | None = None,
    code_evidence: Callable[[Mapping[str, Any]], str | None] | None = None,
    reply_content: str | None = None,
    output_fields: Callable[[Mapping[str, Any]], str | None] | None = None,
) -> ExecutionOutcome:
    """Close the provider call, then optionally accept structured completion.

    Even malformed, cancelled, or plan-mode declarations produce exactly one
    canonical provider tool result.  A validation failure is observable but is
    never a completion signal, allowing the model to repair it next turn.

    ``evidence`` is the run's execution ledger (see ``execution_evidence``);
    when supplied, completion claims are reconciled against it and a payload
    claiming unexecuted work is refused. ``None`` preserves the legacy
    behaviour for callers that keep no ledger.

    ``code_evidence`` is the Host's code-mode check (see
    ``openai4s.host.code_evidence``), bound by the executor to the dispatcher
    that knows this turn's task mode. It receives the accepted arguments and
    returns a refusal string or ``None``. Omitted, the finalize contract is
    exactly what it was — which is also what an ``analysis_run`` turn gets.

    ``reply_content`` is the text of the reply that carried the call; when it
    also holds a complete code cell, the completion is refused
    (``displaced_cell_refusal``).

    ``output_fields`` is a delegated child's check of the fields its parent
    asked for (``HostDispatcher.verify_output_fields``): it runs last, so only
    an otherwise accepted completion can use up its one reminder. Omitted, as
    for every turn that is not such a child, nothing changes.
    """

    call = action.call
    error = refusal or _call_error(call)
    if error is None:
        error = displaced_cell_refusal(reply_content)
    record: CompletionRecord | None = None
    if error is None:
        error = validate_finalize_arguments(call.arguments)
    if error is None and evidence is not None:
        assert call.arguments is not None
        error = reconcile_completion_claims(call.arguments, evidence)
    if error is None and code_evidence is not None:
        assert call.arguments is not None
        error = code_evidence(call.arguments)
    if error is None and output_fields is not None:
        assert call.arguments is not None
        error = output_fields(call.arguments)
    if error is None:
        assert call.arguments is not None
        record = _completion_record(call.arguments)
        text = json.dumps(
            {"status": "accepted", "action": FINALIZE_RESPONSE_NAME},
            ensure_ascii=False,
            separators=(",", ":"),
        )
    else:
        text = f"[Tool error] {FINALIZE_RESPONSE_NAME}: {error}"

    result = {
        "role": "tool",
        "tool_call_id": call.id,
        "wire_id": call.wire_id,
        "name": FINALIZE_RESPONSE_NAME,
        "content": text,
        "is_error": error is not None,
    }
    return ExecutionOutcome(
        (result,),
        observation=finalize_tool_batch([text], 1, []),
        completion=record,
        stop_reason=stop_reason,
    )


def _call_error(call: NativeToolCall) -> str | None:
    if call.name != FINALIZE_RESPONSE_NAME:
        return f"unexpected terminal action name {call.name!r}"
    if call.parse_error is not None:
        return call.parse_error
    if call.arguments is None:
        return "arguments are not a JSON object"
    return None


__all__ = [
    "CompletionRecord",
    "EXECUTION_EVIDENCE_KEY",
    "ExecutionEvidence",
    "execute_finalize_action",
    "execution_evidence",
    "finalize_response_schema",
    "finalize_response_tool_spec",
    "note_execution_evidence",
    "displaced_cell_refusal",
    "reconcile_completion_claims",
    "validate_finalize_arguments",
    "with_finalize_response",
]
