"""Property tests for what a refused request answers and leaves behind.

Every property drives the real handler through ``_route``, so the status
asserted is the status a client receives. A refusal is a status that names
its kind (400 a malformed body, 404 nothing there, 413 too large) and a
state that did not move; each property states that rule for one class of
past fixes. Marked ``stubbed_backend`` like ``test_prop_server_routes.py``:
the generated malformed requests must not widen the captured contract.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A refusal answered 200 or 500, or an unknown path was read as an id | ``test_a_request_the_server_refuses_answers_its_status_and_changes_nothing`` | 1ec00dac9, 784754f3a, 9d3fc3be5, 585aaf410, 2947bec97, 7f4d013f5 |
| A deleted profile's id became the default model's name | ``test_a_deleted_profiles_id_never_becomes_the_default_model`` | 32d41010b |
| Reading memory without naming a project returned every project's | ``test_reading_memory_without_a_project_never_returns_another_projects`` | ae53e8e2e |
| A refused message consumed its pinned comments, or was accepted and refused later | ``test_a_refused_message_starts_nothing_and_leaves_its_pins_open`` | 778487dac, 2c06e19a4 |
"""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _Daemon:
    """One handler class over a scratch data dir; requests go through ``_route``."""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="prop-refusals-")
        self.cfg = Config(
            data_dir=Path(self.dir),
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
            max_turns=1,
        )
        self.runner = gateway_mod.SessionRunner(
            self.cfg, _Hub(), start_idle_sweeper=False
        )
        self.store = self.runner.store
        self.submitted: list[tuple] = []
        # No model may be called: a turn that does start records it here.
        self.runner.run_message = (  # type: ignore[method-assign]
            lambda *a, **k: self.submitted.append((a, k)) or {}
        )
        self.store.create_project(name="props", description="", context="")
        self.project_id = self.store.list_projects()[0]["project_id"]
        self.handler_class = gateway_mod.make_handler(self.cfg, _Hub(), self.runner)
        self.token = local_auth.read_token(Path(self.dir)) or ""
        self.session = self.runner.create_session(self.project_id)

    def close(self) -> None:
        self.runner.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def call(self, method: str, path: str, body: object = None) -> tuple[int, Any]:
        handler = object.__new__(self.handler_class)
        handler._correlation_id = "req-prop"
        sent: dict = {}

        def _send(code, payload, ctype, extra=None, security=None):
            sent["code"] = code
            try:
                sent["body"] = json.loads(payload.decode("utf-8"))
            except ValueError:
                sent["body"] = payload

        handler._send = _send
        handler.command = method
        handler.path = f"/api/v1{path}"
        handler.headers = {
            "Content-Length": "0",
            local_auth.TOKEN_HEADER: self.token,
            "X-Request-Id": "req-prop",
        }
        if body is not None:
            handler._body = lambda: body
        handler._route(method)
        return sent["code"], sent.get("body")

    def table(self, name: str) -> list[tuple]:
        with self.store._lock:  # noqa: SLF001 - read-only snapshot
            conn = self.store._conn  # noqa: SLF001
            return sorted(
                tuple(str(value) for value in row)
                for row in conn.execute(
                    f"SELECT * FROM {name}"
                ).fetchall()  # noqa: S608
            )

    def state(self) -> tuple:
        """What a refusal must leave as it was."""

        return (
            self.table("permission_rules"),
            self.table("folders"),
            self.table("memories"),
            self.table("frames"),
            self.table("messages"),
            self.store.get_setting("llm_model"),
        )


_DAEMON: _Daemon | None = None


@pytest.fixture(autouse=True)
def _scratch_daemon() -> Iterator[None]:
    global _DAEMON
    _DAEMON = _Daemon()
    try:
        yield
    finally:
        _DAEMON.close()
        _DAEMON = None


def _daemon() -> _Daemon:
    assert _DAEMON is not None
    return _DAEMON


# ---------------------------------------------------------------------------
# Refusals and their statuses
# ---------------------------------------------------------------------------

#: Values that are not a string where a string is required, and blanks.
_NOT_STRINGS = (5, 0, True, False, [], ["allow"], {}, {"a": 1}, 1.5)
_BLANKS = ("", " ", "\t\n")


@st.composite
def _refused(draw: st.DrawFn) -> tuple[str, Callable[[_Daemon], str], Any, set[int]]:
    """A request the server must refuse: verb, path, body and allowed statuses."""

    kind = draw(
        st.sampled_from(
            (
                "rule_field",
                "rule_decision",
                "install_allow",
                "folder_name",
                "folder_unknown",
                "decision_missing",
                "decision_unknown",
                "skill_name",
                "memory_reserved",
            )
        )
    )
    if kind == "rule_field":
        field = draw(
            st.sampled_from(("scope", "scope_id", "frame_id", "tool", "pattern"))
        )
        body = {"tool": "read_file", "pattern": "*.csv", "decision": "deny"}
        body[field] = draw(st.sampled_from(_NOT_STRINGS))
        return "POST", lambda d: "/permissions", body, {400}
    if kind == "rule_decision":
        decision = draw(
            st.sampled_from(
                ("Allow", "ALLOW", "yes", "allow ", "denied", *_NOT_STRINGS)
            )
        )
        body = {"tool": "read_file", "pattern": "*.csv", "decision": decision}
        return "POST", lambda d: "/permissions", body, {400}
    if kind == "install_allow":
        tool, pattern = draw(
            st.sampled_from(
                (
                    ("env_setup", "*"),
                    ("env_create_task", "numpy"),
                    ("bash", "pip install numpy"),
                    ("bash", "python -m pip install -U scipy"),
                    ("bash", "conda install -y r-base"),
                    ("bash", "Rscript -e 'install.packages(\"x\")'"),
                )
            )
        )
        body = {"tool": tool, "pattern": pattern, "decision": "allow"}
        scope = draw(st.sampled_from(("global", "project", None)))
        if scope:
            body["scope"] = scope
        return "POST", lambda d: "/permissions", body, {400}
    if kind == "folder_name":
        name = draw(st.sampled_from((*_BLANKS, *_NOT_STRINGS, None, "<missing>")))
        body = {} if name == "<missing>" else {"name": name}
        verb = draw(st.sampled_from(("PUT", "PATCH")))

        def folder(d: _Daemon) -> str:
            made = d.store.create_folder(project_id=d.project_id, name="kept")
            return f"/folders/{made['folder_id']}"

        return verb, folder, body, {400}
    if kind == "folder_unknown":
        body = draw(st.sampled_from(({}, {"name": "x"}, {"name": 5})))
        verb = draw(st.sampled_from(("PUT", "PATCH")))
        return verb, lambda d: "/folders/fold-does-not-exist", body, {404}
    if kind in {"decision_missing", "decision_unknown"}:
        body: dict[str, Any] = {"allow": draw(st.booleans())}
        if kind == "decision_unknown":
            body["decision_id"] = draw(
                st.sampled_from(("dec-unknown0001", "x", "../../etc", "é"))
            )
        elif draw(st.booleans()):
            body["decision_id"] = draw(st.sampled_from(("", None)))
        return (
            "POST",
            lambda d: f"/frames/{d.session}/decision",
            body,
            {400} if kind == "decision_missing" else {400, 404},
        )
    if kind == "skill_name":
        name = draw(st.sampled_from((*_BLANKS, None, "<missing>")))
        body = {"description": "d", "body": "b"}
        if name != "<missing>":
            body["name"] = name
        return "POST", lambda d: "/skills", body, {400}
    sub = draw(st.sampled_from(("categories", "context")))
    verb = draw(st.sampled_from(("PATCH", "DELETE", "PUT")))
    if draw(st.booleans()):
        verb, sub = "DELETE", "enabled"
    query = draw(st.sampled_from(("", "?project_id=default", "?project_id=all")))
    body = draw(st.sampled_from((None, {}, {"content": "x"})))
    return verb, lambda d: f"/memory/{sub}{query}", body, {404}


@given(_refused())
@example(
    ("POST", lambda d: "/permissions", {"tool": "read_file", "decision": 5}, {400})
)
@example(
    (
        "POST",
        lambda d: "/permissions",
        {"tool": "bash", "pattern": "pip install numpy", "decision": "allow"},
        {400},
    )
)
@example(("POST", lambda d: f"/frames/{d.session}/decision", {"allow": True}, {400}))
@example(("DELETE", lambda d: "/memory/categories", None, {404}))
def test_a_request_the_server_refuses_answers_its_status_and_changes_nothing(
    request_: tuple[str, Callable[[_Daemon], str], Any, set[int]],
) -> None:
    """A request the server refuses -- a rule field that is not a string or a
    decision it does not know, a standing allow for package installs, a
    folder rename with no usable name, a decision that is missing or not
    there, a Skill with no name, a verb on a reserved ``/memory`` resource --
    is answered with the status that names its kind, never 200 and never
    500, and leaves rules, folders, memories, Sessions and settings as they
    were.

    Generalises: 1ec00dac9, 784754f3a, 9d3fc3be5, 585aaf410, 2947bec97, 7f4d013f5
    """
    node = _daemon()
    method, path_for, body, allowed = request_
    path = path_for(node)
    before = node.state()
    status, payload = node.call(method, path, body)
    assert status in allowed, (method, path, body, status, payload)
    assert node.state() == before, (method, path, body)


# ---------------------------------------------------------------------------
# The default model
# ---------------------------------------------------------------------------


@given(
    st.lists(st.booleans(), min_size=1, max_size=4),
    st.data(),
)
@example([True], None)
def test_a_deleted_profiles_id_never_becomes_the_default_model(
    deleted: list[bool], data: st.DataObject | None
) -> None:
    """``PUT /models/default`` naming a profile that has been deleted is
    refused with 404 and the model setting stays as it was; a live profile's
    id never answers 404.

    Generalises: 32d41010b
    """
    node = _daemon()
    profiles = [
        {
            "id": f"mp-prop{index}",
            "name": f"profile {index}",
            "provider": "deepseek",
            "model": f"deepseek-model-{index}",
            **({"deleted_at": 1_700_000_000} if gone else {}),
        }
        for index, gone in enumerate(deleted)
    ]
    node.store.set_model_profiles(profiles)
    node.store.set_setting("llm_model", "kept-model")
    index = data.draw(st.integers(0, len(deleted) - 1)) if data else 0
    chosen = profiles[index]
    status, payload = node.call("PUT", "/models/default", {"model_id": chosen["id"]})
    if chosen.get("deleted_at"):
        assert status == 404, (status, payload)
        assert node.store.get_setting("llm_model") == "kept-model"
        assert (payload or {}).get("default_model_id") != chosen["id"]
    else:
        assert status != 404, (status, payload)


# ---------------------------------------------------------------------------
# Memory scope
# ---------------------------------------------------------------------------


@given(
    st.lists(
        st.sampled_from(("default", "p-alpha", "p-beta", "global")),
        min_size=1,
        max_size=6,
    ),
    st.sampled_from(("/memory", "/memory/categories", "/memory/context")),
)
@example(["p-alpha"], "/memory")
def test_reading_memory_without_a_project_never_returns_another_projects(
    scopes: list[str], path: str
) -> None:
    """Reading memory without naming a project answers for the default scope
    only: no memory written in another project ever appears in the list, the
    category counts or the context text.

    Generalises: ae53e8e2e
    """
    node = _daemon()
    # The examples share one daemon. Without this their memories add up: a
    # scope fills to its limit, and the context text, which is cut to a
    # budget, could leave out the one mark that leaked.
    node.store.clear_memories("all")
    node.store.set_setting("memory_enabled", "1")
    marks: dict[str, str] = {}
    for index, scope in enumerate(scopes):
        mark = f"remembered-{scope}-{index}-zq"
        node.store.add_memory(
            content=f"Fact {mark}", block=f"block-{scope}", project_id=scope
        )
        marks[mark] = scope
    status, payload = node.call("GET", path)
    assert status == 200, payload
    text = json.dumps(payload, ensure_ascii=False)
    foreign = sorted(
        mark
        for mark, scope in marks.items()
        if scope not in {"default", "global"}
        and (mark in text or f"block-{scope}" in text)
    )
    assert not foreign, f"{path} without a project returned {foreign}"


# ---------------------------------------------------------------------------
# A refused message
# ---------------------------------------------------------------------------


@given(
    st.sampled_from(("too_long", "task_mode")),
    st.integers(1, 3),
    st.booleans(),
)
@example("too_long", 1, False)
def test_a_refused_message_starts_nothing_and_leaves_its_pins_open(
    refusal: str, pins: int, wait: bool
) -> None:
    """A message the server refuses at send -- too long to keep, or naming a
    task mode that does not exist -- is answered with its status (413, 400)
    before anything is queued: no turn starts, no message is stored, and the
    pinned comments it carried are still open for the next send.

    Generalises: 778487dac, 2c06e19a4
    """
    node = _daemon()
    root = node.runner.create_session(node.project_id)
    ids = [
        node.store.add_annotation(
            root_frame_id=root,
            artifact_id="a-prop",
            artifact_name="fig.png",
            rel_x=0.5,
            rel_y=0.5,
            body=f"comment {index}",
        )["annotation_id"]
        for index in range(pins)
    ]
    body: dict[str, Any] = {"request": "Redo the figure.", "annotation_ids": ids}
    if not wait:
        body["wait"] = False
    expected = 413
    if refusal == "too_long":
        body["request"] = "x" * (gateway_mod.MAX_MESSAGE_CHARS + 1)
    else:
        body["task_mode"] = "not-a-task-mode"
        expected = 400
    messages_before = node.table("messages")
    submitted_before = len(node.submitted)
    status, payload = node.call("POST", f"/frames/{root}/message", body)
    assert status == expected, (status, payload)
    assert node.table("messages") == messages_before
    assert len(node.submitted) == submitted_before
    still = {
        row["annotation_id"]: row["status"] for row in node.store.list_annotations(root)
    }
    assert all(still.get(pin) == "open" for pin in ids), still
