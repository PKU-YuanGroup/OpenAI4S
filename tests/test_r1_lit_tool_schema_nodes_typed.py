"""R1-LIT-22: every node of every built-in tool's schema declares its type.

R1-LIT-17 gave ``verify_dois`` an untyped ``dois.items`` node that carried
string keywords and object keywords at once, so one item could be a DOI or a
reference. The project's schema subset allows it, but no built-in tool had
sent a provider such a node before, and a provider that refuses one tool's
schema refuses every request carrying the tool list. A node that constrains
anything now says what it is; ``verify_dois`` takes references in a typed
``references`` array beside its ``dois`` strings.
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest

from openai4s.tools.registry import TOOL_TYPES


def _nodes(schema: Any, path: str) -> Iterator[tuple[str, dict]]:
    if not isinstance(schema, dict):
        return
    yield path, schema
    for name, child in (schema.get("properties") or {}).items():
        yield from _nodes(child, f"{path}.properties.{name}")
    if isinstance(schema.get("items"), dict):
        yield from _nodes(schema["items"], f"{path}.items")
    if isinstance(schema.get("additionalProperties"), dict):
        yield from _nodes(
            schema["additionalProperties"], f"{path}.additionalProperties"
        )


def _untyped(tool_type: type) -> list[str]:
    tool = tool_type()
    found = []
    for schema in (tool.input_schema(), tool.provider_input_schema()):
        for path, node in _nodes(schema, tool.name):
            if "type" not in node and set(node) - {"description"}:
                found.append(f"{path}: {sorted(node)}")
    return sorted(set(found))


@pytest.mark.parametrize("tool_type", TOOL_TYPES, ids=lambda t: t.__name__)
def test_every_schema_node_that_constrains_declares_its_type(tool_type):
    assert _untyped(tool_type) == []


def test_the_walk_reaches_nested_nodes():
    """The guard itself: an untyped node two levels down is found."""

    class _Probe:
        name = "probe"

        def input_schema(self):
            return {
                "type": "object",
                "properties": {
                    "a": {
                        "type": "array",
                        "items": {"minLength": 1, "properties": {}},
                    }
                },
            }

        provider_input_schema = input_schema

    assert _untyped(_Probe) == ["probe.properties.a.items: ['minLength', 'properties']"]
