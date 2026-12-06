"""Property test for what the Action Timeline lets cross into the browser.

The Action Ledger keeps every tool call's canonical arguments and raw result;
the Timeline is the researcher-facing projection of it, rendered in the
browser and on shared pages. The property feeds the real
``ActionTimelineService`` ledger groups whose calls carry credentials in
their arguments and private values in their results, through a stub store.

| Bug class | Property | Fixes |
| --- | --- | --- |
| The public timeline carried raw arguments and tool results | ``test_the_timeline_carries_no_tool_result_and_no_credential`` | 508c798de |
"""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.server.action_timeline import ActionTimelineService

pytestmark = pytest.mark.stubbed_backend

# Built at run time, so the source holds no key-shaped literal.
_CREDENTIALS = (
    "sk-" + "A1b2C3d4E5f6G7h8I9j0K1l2",
    "ark-9f8e7d6c5b4a39281706",
    "xoxb-" + "1234567890-abcdefghij",
)
_PRIVATE = "canary-result-Q4 patient 0117 viral load 3.2e5"
_TOOLS = ("bash", "read_file", "write_file", "web_fetch", "python")


class _Ledger:
    def __init__(self, groups: list[dict]) -> None:
        self.groups = groups

    def list_action_groups(self, root_frame_id: str, **filters: Any) -> list[dict]:
        return list(self.groups)

    def list_execution_attempts(self, **filters: Any) -> list[dict]:
        return []


def _arguments(tool: str, credential: str, where: str) -> dict[str, Any]:
    if where == "header":
        inner = {
            "command": f"curl -H 'Authorization: Bearer {credential}' https://api.example.org/v1"
        }
    elif where == "assignment":
        inner = {"command": f"export API_KEY={credential} && run.sh"}
    else:
        inner = {"path": "data/run.json", "content": f'{{"token": "{credential}"}}'}
    return {"name": tool, "arguments": inner}


@given(
    calls=st.lists(
        st.tuples(
            st.sampled_from(_TOOLS),
            st.sampled_from(_CREDENTIALS),
            st.sampled_from(("header", "assignment", "body")),
            st.booleans(),
        ),
        min_size=1,
        max_size=4,
    ),
    kind=st.sampled_from(("native_tools", "code_cell")),
)
@example(calls=[("bash", _CREDENTIALS[0], "header", False)], kind="native_tools")
def test_the_timeline_carries_no_tool_result_and_no_credential(calls, kind):
    """The Timeline shows each call's name, outcome and artifact ids: no tool
    result body ever reaches it, and no credential from a call's arguments.

    Generalises: 508c798de
    """

    events = []
    for index, (tool, credential, where, failed) in enumerate(calls):
        events.append(
            {
                "event_id": f"e{index}",
                "sequence": index,
                "type": "tool_call",
                "canonical_arguments": _arguments(tool, credential, where),
                "result": {
                    "name": tool,
                    "content": _PRIVATE,
                    "is_error": failed,
                    "status": "failed" if failed else "ok",
                },
                "resource_keys": [],
            }
        )
    group = {
        "group_id": "g1",
        "root_frame_id": "root",
        "branch_id": "root",
        "turn_id": "t1",
        "ordinal": 1,
        "kind": kind,
        "events": events,
        "created_at": 1,
    }
    timeline = ActionTimelineService(_Ledger([group])).get("root")
    text = repr(timeline)
    assert "canary-result-Q4" not in text, text
    assert [c for _tool, c, _where, _failed in calls if c in text] == [], text
