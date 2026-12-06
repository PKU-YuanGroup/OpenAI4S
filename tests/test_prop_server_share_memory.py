"""Property test for the memories a share or a session package carries.

A share carries one session, so the words of a memory from outside the
session's project must not ride along in any of the shapes and encodings the
session's records keep them in.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A memory from outside the project reached a share in some shape or encoding, or a word like ``mem_mb`` cost a record its text | ``test_no_word_of_a_memory_from_outside_the_project_survives_and_nothing_else_changes`` | 76d65320a, eb485474c, 7b9eab3bb, 81732496c |
"""

from __future__ import annotations

import json
from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from openai4s.host.memory import STEP_KIND
from openai4s.server.share_projection import WITHHELD_MEMORY, withhold_outside_memories

_ID_SHAPES = (
    "mem_u_{:012x}",
    "mem_g_{:012x}",
    "mem_a_{:012x}",
    "mem_{:012x}",
    "mem_i_{:020x}",
)
#: Words a session can hold that only start like a memory id (Snakemake,
#: SGE), in text that looks like JSON and is not.
_NOISE = (
    "[1] snakemake --resources mem_mb=8000",
    '{"cmd": "qsub -l mem_free=4G", "log": "cut',
    '[Tool: read_text_file]\n{"text": "mem_mb=8000 ...',
    "plain prose about mem_mb",
)


def _record(
    shape: str, memory_id: str, text: str, old: str, content_first: bool
) -> dict[str, Any]:
    """A record naming a memory, in a shape the session's records keep."""

    if shape == "search_row":
        return {
            "memory_id": memory_id,
            "content": text,
            "block": "about",
            "scope": None,
        }
    if shape == "applied":
        return {"memory_id": memory_id, "preview": text}
    change = {
        "action": "update",
        "memory_id": memory_id,
        "project_id": "elsewhere",
        "by": "agent",
        "before": {"content": old, "block": "about"},
        "after": {"content": text, "block": "about"},
        "reason": None,
        "undo": {
            "method": "PATCH",
            "path": f"/memory/{memory_id}?project_id=elsewhere",
            "body": {"content": old, "block": "about"},
        },
    }
    if shape == "change":
        return change
    if shape == "step":
        return {
            "kind": STEP_KIND,
            "input": {"action": "update", "memory_id": memory_id},
            "summary": f"Updated: {text}",
            "output": {"memory": change},
        }
    arguments = (
        {"content": text, "memory_id": memory_id}
        if content_first
        else {"memory_id": memory_id, "content": text}
    )
    return {"method": "memory_update", "args_preview": json.dumps(arguments)}


@st.composite
def _session(draw: st.DrawFn) -> dict[str, Any]:
    """Records about memories inside and outside the project, plus noise."""

    numbers = draw(st.lists(st.integers(1, 2**40), min_size=1, max_size=4, unique=True))
    memories = []
    for index, number in enumerate(numbers):
        memory_id = draw(st.sampled_from(_ID_SHAPES)).format(number)
        memories.append(
            {
                "id": memory_id,
                "own": draw(st.booleans()),
                "text": f"WORDS{index}Q{number:x}",
                "old": f"OLDER{index}Q{number:x}",
            }
        )
    items: list[dict[str, Any]] = []
    for memory in memories:
        shape = draw(
            st.sampled_from(["search_row", "applied", "change", "step", "call"])
        )
        record = _record(
            shape, memory["id"], memory["text"], memory["old"], draw(st.booleans())
        )
        cut_names_nothing = False
        if shape == "call":
            preview = record["args_preview"]
            # Cut at the preview's length limit: anywhere, or just after the
            # memory's words (before its id when the model wrote them first).
            cut = draw(st.sampled_from(["whole", "after_words", "anywhere"]))
            if cut == "after_words":
                end = preview.index(memory["text"]) + len(memory["text"]) + 1
                preview = preview[: min(end, len(preview) - 1)]
            elif cut == "anywhere":
                preview = preview[: draw(st.integers(1, len(preview) - 1))]
            keyed = draw(st.booleans())
            record["resource_keys"] = [f"memory:{memory['id']}"] if keyed else []
            record["args_preview"] = preview
            try:
                json.loads(preview)
            except ValueError:
                cut_names_nothing = memory["id"] not in preview and not keyed
        encoding = draw(
            st.sampled_from(
                ["raw", "listed", "compact", "indented", "observation", "cut"]
            )
        )
        if shape == "call" or encoding == "raw":
            value: Any = record
        elif encoding == "listed":
            value = {"query": "q", "count": 1, "memories": [record]}
        elif encoding == "compact":
            value = json.dumps(record)
        elif encoding == "indented":
            value = json.dumps(record, indent=2)
        elif encoding == "observation":
            value = "[Tool: memory_search]\n" + json.dumps({"memories": [record]})
        else:
            whole = json.dumps(record)
            value = whole[: draw(st.integers(1, len(whole) - 1))]
        items.append(
            {"memory": memory, "value": value, "cut_names_nothing": cut_names_nothing}
        )
    for noise in draw(st.lists(st.sampled_from(_NOISE), max_size=2)):
        items.insert(draw(st.integers(0, len(items))), {"memory": None, "value": noise})
    return {"items": items}


@given(_session())
def test_no_word_of_a_memory_from_outside_the_project_survives_and_nothing_else_changes(
    session: dict[str, Any],
) -> None:
    """Whatever shape a record about a memory from outside the session's
    project takes (a search row, an applied memory, a change, a memory step,
    a ``memory_update`` call) and however it is encoded (nested, JSON text,
    a tool observation, cut off mid-way), none of the memory's words and no
    request to undo its change survive; a record about one of the project's
    own memories, and text that merely contains ``mem_``, are kept as written,
    except a cut call that no longer says which memory it is about.

    Generalises: 76d65320a, eb485474c, 7b9eab3bb, 81732496c
    """
    items = session["items"]
    own = frozenset(
        i["memory"]["id"] for i in items if i["memory"] and i["memory"]["own"]
    )

    out = withhold_outside_memories([item["value"] for item in items], own)

    carried = json.dumps(out, ensure_ascii=False)
    for item, value in zip(items, out):
        memory = item["memory"]
        if memory is None:
            assert value == item["value"]
        elif not memory["own"]:
            assert memory["text"] not in carried and memory["old"] not in carried
            assert f"/memory/{memory['id']}" not in carried
        elif item["cut_names_nothing"]:
            assert value == {**item["value"], "args_preview": WITHHELD_MEMORY}
        else:
            assert value == item["value"]
