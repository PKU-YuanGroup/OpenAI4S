"""The output fields a delegating parent asks a sub-agent for (Item 12).

``host.delegate(output_schema=...)`` names what a child's result must carry,
and the path used to end at the parent's last check: the child was never told
the fields, ``finalize_response`` had nowhere to put them, and a result
without them was recorded as the child failing. This module is the one place
that reads such a schema on the child's behalf:

* ``output_fields_brief`` -- the section of the child's brief that names the
  fields and says how to return them;
* ``delegated_output`` -- the output the parent reads, with the ``fields``
  object of a ``finalize_response`` lifted into it;
* ``output_fields_reminder`` -- what a result lacks, as the one reminder that
  sends it back to the child.

The schema is the subset ``validate_output_schema`` (``host/completion.py``)
enforces at the end: a top-level ``type``, and for an object its ``required``
names. ``properties`` lend a field a type and a description to show; nothing
else is read.
"""

from __future__ import annotations

from typing import Any, Mapping

#: What the parent asked for when it is not an object with named fields.
_KINDS = {"array": "a list", "string": "a string", "number": "a number"}
#: A child that says it could not finish is not pressed for the fields.
_UNFINISHED = frozenset({"partial", "blocked", "failed"})
_DESCRIPTION_CHARS = 200


def required_fields(schema: Any) -> list[str]:
    """The field names an object ``schema`` requires, in its order."""
    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        return []
    required = schema.get("required")
    if not isinstance(required, (list, tuple)):
        return []
    names: list[str] = []
    for name in required:
        if isinstance(name, str) and name and name not in names:
            names.append(name)
    return names


def _field_line(schema: Mapping[str, Any], name: str) -> str:
    properties = schema.get("properties")
    declared = properties.get(name) if isinstance(properties, Mapping) else None
    line = f"- `{name}`"
    if isinstance(declared, Mapping):
        kind = declared.get("type")
        if isinstance(kind, str) and kind:
            line += f" ({kind})"
        description = declared.get("description")
        if isinstance(description, str) and description.strip():
            text = " ".join(description.split())[:_DESCRIPTION_CHARS]
            line += f": {text}"
    return line


def _how_to_return(names: list[str]) -> str:
    example = ", ".join(f'"{name}": ...' for name in names[:3])
    return (
        "Return each one by name: as the `fields` object of `finalize_response` "
        f'(`"fields": {{{example}}}`), or as keys of the dict a Python cell '
        "passes to `host.submit_output({...}, [...])`."
    )


def _honesty(what: str) -> str:
    return (
        f"If you cannot produce {what}, do not invent a value: finish with "
        '`task_status` "partial" or "blocked" and say why in `limitations`.'
    )


def output_fields_brief(schema: Any) -> str | None:
    """The brief's section naming what the parent asked for, or None."""
    if not isinstance(schema, Mapping):
        return None
    names = required_fields(schema)
    if names:
        lines = "\n".join(_field_line(schema, name) for name in names)
        return (
            "## Required output fields\n"
            "The agent that delegated this task needs these fields in your "
            f"result:\n{lines}\n{_how_to_return(names)} A result missing one "
            f"is sent back to you once. {_honesty('a field')}"
        )
    noun = _KINDS.get(str(schema.get("type") or ""))
    if noun is None:
        return None
    return (
        "## Required output\n"
        f"The agent that delegated this task needs your result to be {noun}: "
        "pass it as the output of `host.submit_output(<value>, [...])` from a "
        "Python cell. A result of another kind is sent back to you once. "
        f"{_honesty('it')}"
    )


def delegated_output(output: Any, schema: Any) -> Any:
    """The output a delegating parent reads: ``fields`` lifted to the top.

    Only for an object schema, and never when the schema itself asks for a
    field called ``fields``: then that key is the answer, not a container.
    Where both carry a key, the named field wins, since it is what the parent
    asked for.
    """
    names = required_fields(schema)
    if not names or "fields" in names or not isinstance(output, Mapping):
        return output
    fields = output.get("fields")
    if not isinstance(fields, Mapping):
        return output
    lifted = {key: value for key, value in output.items() if key != "fields"}
    lifted.update(fields)
    return lifted


def _shortfall(output: Any, schema: Mapping[str, Any]) -> str | None:
    names = required_fields(schema)
    if names:
        if not isinstance(output, Mapping):
            return "your result has no named fields"
        missing = [name for name in names if name not in output]
        if not missing:
            return None
        return "your result is missing " + ", ".join(f"`{name}`" for name in missing)
    kind = str(schema.get("type") or "")
    # The same test ``validate_output_schema`` applies at the end, so nothing
    # is sent back that the parent's check would then accept.
    expected = {"array": list, "string": str, "number": (int, float)}.get(kind)
    if expected is None or isinstance(output, expected):
        return None
    return f"your result is not {_KINDS[kind]}"


def output_fields_reminder(
    output: Any, schema: Any, task_status: Any = None
) -> str | None:
    """The one reminder for a result short of what the parent asked, or None.

    ``output`` is what the parent would read (``delegated_output``). A child
    that declared it could not finish (``partial``, ``blocked``, ``failed``)
    is not pressed: it said why, and the parent reads that.
    """
    if not isinstance(schema, Mapping) or task_status in _UNFINISHED:
        return None
    shortfall = _shortfall(output, schema)
    if shortfall is None:
        return None
    names = required_fields(schema)
    how = (
        _how_to_return(names)
        if names
        else "Pass it as the output of `host.submit_output(<value>, [...])`."
    )
    asked = (
        ", ".join(f"`{name}`" for name in names)
        if names
        else _KINDS[str(schema.get("type"))]
    )
    return (
        f"[Output fields] The agent that delegated this task asked for {asked}, "
        f"and {shortfall}. {how} Then finish again. This is the only reminder: "
        "the next result is accepted as it is, and one still short of what was "
        f"asked counts as failed. {_honesty('a field' if names else 'it')}"
    )


__all__ = [
    "delegated_output",
    "output_fields_brief",
    "output_fields_reminder",
    "required_fields",
]
