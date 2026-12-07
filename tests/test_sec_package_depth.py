"""A Session-package record that names a refused file travels without its
payload, however deep the name sits and however long the text around it.

| rule | where | cases |
|---|---|---|
| a name at any nesting depth withholds the record | `package_runtime._withhold_card`, `_withhold_group` | Hypothesis: 0-120 levels of dict / list / tuple x the name as a key, a value or a command x every refused name and suffix; pinned depths 31-34, 40, 100 |
| a name at any string length withholds the record | `package_runtime.names_secret_file` via `_withhold_card` | padding around the 64 KiB read limit x the name at the start and the end |
| an exported package carries no such payload | `SessionPackageService.export` -> `runtime/activity.json`, `runtime/frames.json` | an activity card and a delegated child's ledger group, real Store rows, the name 40 levels down |
| a shallow record that names nothing is left alone | `_withhold_card` | control |

The name check walked a record 32 levels deep and read the first 64 KiB of
each string, and past either limit it answered "names nothing": a card that
named `.env` further in than that was exported with what was written to or
read from the file. Past either limit it now answers "names one", the cheap
side by the module's own account.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.server import package_runtime
from openai4s.server.session_package import SessionPackageService
from openai4s.storage.snapshots import WorkspaceCAS
from openai4s.store import Store

#: Assembled at run time; what was written to or read from the refused file.
PAYLOAD = "PAY" + "LOAD-" + "db-pass-written-to-the-file"
WITHHELD = {"withheld": package_runtime.WITHHELD}

#: One spelling of every refused name and suffix the artifact filter uses.
REFUSED = (
    ".env",
    ".env.local",
    "credentials",
    "credentials.json",
    "service-account.json",
    "service_account.json",
    "deploy.key",
    "keys/id_rsa.pem",
    "client.p12",
    "client.pfx",
)


def _nest(shapes, leaf):
    """``leaf`` wrapped once per entry of ``shapes``, outermost first."""
    value = leaf
    for shape in reversed(shapes):
        if shape == "dict":
            value = {"k": value}
        elif shape == "list":
            value = [value]
        else:
            value = (value,)
    return value


def _leaf(where: str, name: str):
    if where == "key":
        return {name: "x"}
    if where == "value":
        return {"path": name}
    return {"command": f"cat {name}"}


def _assert_withheld(record) -> None:
    card, hidden = package_runtime._withhold_card(
        {"step_id": "s", "input": record, "output": {"stdout": PAYLOAD}}
    )
    assert hidden is True
    assert card["input"] == WITHHELD and card["output"] == WITHHELD
    assert PAYLOAD not in json.dumps(card, default=str)


# --------------------------------------------------------------------------
# depth
# --------------------------------------------------------------------------


@given(
    shapes=st.lists(st.sampled_from(["dict", "list", "tuple"]), max_size=120),
    where=st.sampled_from(["key", "value", "command"]),
    name=st.sampled_from(REFUSED),
)
@example(shapes=["dict"] * 31, where="value", name=".env")
@example(shapes=["dict"] * 32, where="value", name=".env")
@example(shapes=["dict"] * 33, where="value", name=".env")
@example(shapes=["dict"] * 34, where="key", name="credentials.json")
@example(shapes=["list"] * 40, where="command", name="keys/id_rsa.pem")
@example(shapes=["dict", "list"] * 50, where="value", name=".env.local")
def test_a_refused_name_at_any_depth_withholds_the_card(shapes, where, name):
    _assert_withheld(_nest(shapes, _leaf(where, name)))


@pytest.mark.parametrize("depth", [31, 32, 33, 34, 40, 100])
def test_a_refused_name_at_any_depth_withholds_the_child_group(depth):
    group = {
        "group_id": "g",
        "turn_id": "child-turn",
        "assistant_content": PAYLOAD,
        "assistant_message": _nest(["dict"] * depth, {"path": ".env"}),
        "events": [
            {
                "type": "result",
                "canonical_arguments": {"name": "read_file"},
                "result": {"role": "tool", "name": "read_file", "content": PAYLOAD},
            }
        ],
    }
    projected, hidden = package_runtime._withhold_group(group)
    assert hidden is True
    assert PAYLOAD not in json.dumps(projected, default=str)


# --------------------------------------------------------------------------
# length
# --------------------------------------------------------------------------


@pytest.mark.parametrize("at_end", [True, False], ids=["name_last", "name_first"])
@pytest.mark.parametrize(
    "padding", [0, 1_000, 65_000, 65_530, 65_536, 65_537, 70_000, 200_000]
)
@pytest.mark.parametrize("name", [".env", "credentials.json", "server.pem"])
def test_a_refused_name_at_any_string_length_withholds_the_card(name, padding, at_end):
    filler = "x" * padding
    command = f"{filler} ; cat {name}" if at_end else f"cat {name} ; {filler}"
    _assert_withheld({"command": command})


# --------------------------------------------------------------------------
# control
# --------------------------------------------------------------------------


def test_a_shallow_record_that_names_nothing_is_left_alone():
    step = {
        "step_id": "s",
        "input": _nest(["dict"] * 10, {"path": "results/table.csv"}),
        "output": {"stdout": "rows: 12"},
    }
    card, hidden = package_runtime._withhold_card(step)
    assert hidden is False and card == step


# --------------------------------------------------------------------------
# end to end: what an export writes
# --------------------------------------------------------------------------


def _unpack(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def _service(tmp_path: Path) -> tuple[Store, SessionPackageService]:
    store = Store(tmp_path / "openai4s.db")

    def workspace(root_frame_id, branch_id):
        path = tmp_path / "ws" / root_frame_id / branch_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    return store, SessionPackageService(
        store,
        data_dir=tmp_path,
        workspace=workspace,
        cas=WorkspaceCAS(tmp_path / "cas"),
    )


def test_an_export_carries_no_payload_of_a_deeply_named_record(tmp_path):
    store, service = _service(tmp_path)
    try:
        project = store.create_project(name="Package depth")
        root = store.new_frame(project_id=project["project_id"], kind="turn")
        store.add_message(root_frame_id=root, frame_id=root, role="user", content="go")
        store.append_action_group(
            root_frame_id=root,
            branch_id=root,
            turn_id="turn-1",
            kind="user",
            assistant_message={"role": "user", "content": "go"},
        )
        store.add_step(
            step_id="s-deep",
            frame_id=root,
            kind="bash",
            title="Running",
            input=_nest(["dict"] * 40, {"command": "cat proj/.env"}),
            status="running",
        )
        store.update_step("s-deep", status="done", output={"stdout": PAYLOAD})
        child = store.new_frame(
            parent_id=root, kind="delegate", name="helper", model="m", depth=1
        )
        arguments = _nest(["dict"] * 40, {"path": ".env"})
        group = store.append_tool_action_group(
            root_frame_id=child,
            turn_id="child-turn",
            provider="ark",
            model="m",
            assistant_message={
                "role": "assistant",
                "tool_calls": [{"name": "read_file", "arguments": arguments}],
            },
            events=[
                {
                    "sequence": 0,
                    "type": "proposed",
                    "action_id": "r",
                    "tool_call_id": "r",
                    "canonical_arguments": {
                        "name": "read_file",
                        "arguments": arguments,
                    },
                }
            ],
        )
        store.append_action_event(
            group_id=group["group_id"],
            type="result",
            action_id="r",
            tool_call_id="r",
            result={"role": "tool", "name": "read_file", "content": PAYLOAD},
        )

        files = _unpack(service.export(root)["data"])
    finally:
        store.close()

    for member in ("runtime/activity.json", "runtime/frames.json"):
        assert PAYLOAD not in files[member].decode("utf-8"), member
    cards = {
        step["step_id"]: step
        for frame in json.loads(files["runtime/activity.json"])["frames"]
        for step in frame["steps"]
    }
    assert cards["s-deep"]["output"] == WITHHELD
    sections = json.loads(files["runtime/collection.json"])["sections"]
    assert sections["activity"]["withheld"] == 1
    assert sections["frames"]["withheld"] == 1
