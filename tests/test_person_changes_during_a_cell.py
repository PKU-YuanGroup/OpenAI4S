"""A person changes a file on the page while a Cell is running.

When a Cell ends, whatever changed in the workspace since it began is registered
in its name. A file that a person changed meanwhile would be registered twice:
once for the person, and once more as the Cell's, although the Cell never touched
it. The server rules that out by refusing such a change until the Cell is over.

`test_gateway_engine.py` tests the refusal with the locks held by hand. Here a
real Cell runs, everything goes through the routes that the page uses, and what
counts is the list of versions afterwards, however the Cell ended.
"""

from __future__ import annotations

import base64
import threading
from contextlib import contextmanager

import pytest

from tests.test_compute_cancel_ended_job import _until
from tests.test_compute_task_centre import _Client

SEEDED = ("edited.txt", "restored.txt", "renamed.txt", "deleted.txt")


@pytest.fixture
def client(tmp_path):
    made = _Client(tmp_path)
    made.store.set_setting("notebook_repl_enabled", "1")
    yield made
    made.runner.close()


@contextmanager
def _a_cell(client, frame, end="finishes", then=""):
    """A Cell writes `result.txt`, waits for the body of this, and ends.

    Names with a leading dot are not deliverables, so nothing registers them.
    """
    root = client.runner.active_workspace_for(frame)
    started, go = root / ".started", root / ".go"
    started.unlink(missing_ok=True)
    go.unlink(missing_ok=True)
    code = (
        "import pathlib, time\n"
        "pathlib.Path('result.txt').write_text(str(time.time_ns()))\n"
        "pathlib.Path('.started').touch()\n"
        "while not pathlib.Path('.go').exists():\n"
        "    time.sleep(0.02)\n"
        f"{then}"
    )
    if end == "fails":
        code += "raise RuntimeError('no result')\n"
    answer: dict = {}

    def run():
        status, body = client.post(
            f"/frames/{frame}/kernel/execute", {"code": code, "wait": True}
        )
        answer.update(body, http=status)

    cell = threading.Thread(target=run, daemon=True)
    cell.start()
    try:
        _until(lambda: started.exists() or not cell.is_alive(), "the Cell", 60)
        assert started.exists(), answer
        yield
        if end == "is stopped":
            owner = client.get(f"/frames/{frame}/execution")[1]["owner"]
            ticket = {name: owner[name] for name in ("execution_id", "owner")}
            assert client.post(f"/frames/{frame}/cancel", ticket)[0] == 200
            cell.join(timeout=60)
    finally:
        go.touch()
        cell.join(timeout=60)
    assert not cell.is_alive(), "the Cell never ended"
    ended_as = {"finishes": "ok", "fails": "error", "is stopped": "interrupted"}
    assert answer["cell"]["status"] == ended_as[end], answer


def _upload(client, frame, filename, text):
    content = base64.b64encode(text.encode()).decode()
    return client.post(
        "/uploads",
        {"frame_id": frame, "filename": filename, "content_base64": content},
    )


def _files(client, frame) -> dict[str, str]:
    return {
        artifact["filename"]: artifact["artifact_id"]
        for artifact in client.store.list_artifacts({"root_frame_id": frame})
    }


def _versions(client, frame) -> dict[str, list]:
    """The Cell that each version is recorded under, newest first."""
    return {
        name: [
            version["producing_cell_id"]
            for version in client.get(f"/artifacts/{artifact_id}/versions")[1][
                "versions"
            ]
        ]
        for name, artifact_id in _files(client, frame).items()
    }


def _changes(client, frame) -> dict:
    """What a person does on the page, each to a file of its own."""
    edited, restored, renamed, deleted = (
        f"/artifacts/{_files(client, frame)[name]}" for name in SEEDED
    )
    first = client.get(f"{restored}/versions")[1]["versions"][-1]["version_id"]
    return {
        "upload": lambda: _upload(client, frame, "uploaded.txt", "by a person"),
        "edit": lambda: client.post(f"{edited}/edit", {"content": "by a person"}),
        "restore": lambda: client.post(f"{restored}/versions/{first}/restore"),
        "rename": lambda: client.post(f"{renamed}/rename", {"filename": "new.txt"}),
        "delete": lambda: client._call("DELETE", deleted, {}),
    }


@pytest.mark.parametrize("end", ["finishes", "fails", "is stopped"])
def test_a_change_made_while_a_cell_runs_is_never_recorded_as_the_cells(client, end):
    frame = client.session()
    for name in SEEDED:
        for text in ("first", "second"):
            assert _upload(client, frame, name, text)[0] == 200
    changes = _changes(client, frame)

    with _a_cell(client, frame, end):
        answers = {what: change() for what, change in changes.items()}

    versions = _versions(client, frame)
    [own] = versions.pop("result.txt")
    assert own, "what the Cell wrote is recorded under the Cell"
    assert versions == dict.fromkeys(SEEDED, [None, None])
    # The code is what tells the page to keep an upload and send it again.
    assert {
        what: (status, body["code"]) for what, (status, body) in answers.items()
    } == (dict.fromkeys(changes, (409, "trusted_capture_busy")))

    for what, change in changes.items():
        assert change()[0] == 200, what
    changed = {
        "uploaded.txt": [None],
        "edited.txt": [None, None, None],
        "restored.txt": [None, None, None],
        "new.txt": [None, None],
        "result.txt": [own],
    }
    assert _versions(client, frame) == changed

    # A later Cell leaves them alone as well, but for the one that it rewrites.
    rewrite = "pathlib.Path('edited.txt').write_text('by the Cell')\n"
    with _a_cell(client, frame, then=rewrite):
        pass
    versions = _versions(client, frame)
    later = versions["result.txt"][0]
    assert later not in (None, own)
    assert versions == {
        **changed,
        "edited.txt": [later, *changed["edited.txt"]],
        "result.txt": [later, own],
    }
