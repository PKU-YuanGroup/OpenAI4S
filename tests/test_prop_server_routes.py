"""Property tests for the gateway's routes: generated ids, query strings and bodies.

Every property drives the real handler through ``_route`` (Host, token and
the gateway's own error mapping included), so the status asserted is the
status a client receives. They are marked ``stubbed_backend``: the
generated malformed requests (and, where a turn could start, a recording
stand-in for ``SessionRunner.run_message``) would otherwise widen the
response shapes ``scripts/capture_response_schemas.py`` publishes as the
routes' contract, so the capture leaves these tests out on purpose.

| Bug class | Property | Fixes |
| --- | --- | --- |
| a sub-agent's frame on a Session-only route answered 500 | ``test_a_session_only_route_refuses_any_sub_frame_with_404`` | 8b516f735, a62fbebd5, 7ce87c283 |
| an unknown or deleted id answered 200 ``{}``, or took a message | ``test_an_id_the_store_does_not_hold_is_404_and_changes_nothing`` | e9b5a2f09, 6d372ab25, ea3f54e69, cc76d379c |
| a malformed ``running`` flag or ``limit`` answered the unfiltered page or 500 | ``test_a_list_query_is_refused_400_unless_it_is_well_formed`` | 1357c1475, b92671c31, ba856f415 |
| ``POST /frames`` without a usable ``project_id`` named a project nobody created | ``test_creating_a_session_needs_a_project_id_string`` | 8ba7645dd |
| an unhandled exception's text reached the client in a tidy envelope | ``test_an_exception_a_route_did_not_author_reaches_the_client_as_internal_error`` | c38ddea00 |
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlencode

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth, project_listing
from openai4s.server.errors import GatewayError, error_code_for

pytestmark = pytest.mark.stubbed_backend


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


class _Daemon:
    """One handler class over a scratch data dir; requests go through ``_route``."""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="prop-routes-")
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
        # No model may be called from a property: a turn that does start
        # records its call here instead of running.
        self.runner.run_message = (  # type: ignore[method-assign]
            lambda *a, **k: self.submitted.append((a, k)) or {}
        )
        self.store.create_project(name="props", description="", context="")
        self.project_id = self.store.list_projects()[0]["project_id"]
        self.handler_class = gateway_mod.make_handler(self.cfg, _Hub(), self.runner)
        self.token = local_auth.read_token(Path(self.dir)) or ""

    def close(self) -> None:
        self.runner.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def call(self, method: str, path: str, body: object = None) -> tuple[int, object]:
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
            # The id the route binds and every error body names.
            "X-Request-Id": "req-prop",
        }
        if body is not None:
            handler._body = lambda: body
        handler._route(method)
        return sent["code"], sent.get("body")

    def counts(self) -> tuple[int, int, int]:
        with self.store._lock:  # noqa: SLF001 - read-only snapshot
            conn = self.store._conn  # noqa: SLF001
            frames = conn.execute("SELECT COUNT(*) FROM frames").fetchone()[0]
            messages = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            projects = conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]
        return frames, messages, projects


_DAEMON: _Daemon | None = None


@pytest.fixture(autouse=True)
def _scratch_daemon():
    """One scratch daemon per test, shared by its examples (~0.1 s to build).

    The suite's autouse isolation closes every Store between tests, so it
    cannot outlive one; within a test, examples share it and each property
    reads the state it needs before acting.
    """

    global _DAEMON
    _DAEMON = _Daemon()
    _CHILDREN.clear()
    try:
        yield
    finally:
        _DAEMON.close()
        _DAEMON = None


def _daemon() -> _Daemon:
    assert _DAEMON is not None
    return _DAEMON


# --------------------------------------------------------------------------- #
# sub-frames on Session-only routes
# --------------------------------------------------------------------------- #

#: The Session-only routes R1-RUN-6, R2-19 and R3-RUN-4 named: Session-wide
#: views and actions that a sub-agent's frame has no answer for.
_SESSION_ONLY = (
    ("GET", "/frames/{c}/context", None),
    ("GET", "/frames/{c}/security", None),
    ("GET", "/frames/{c}/delegations", None),
    ("GET", "/frames/{c}/branches", None),
    ("GET", "/frames/{c}/session/export", None),
    ("GET", "/frames/{c}/session/export-html", None),
    ("POST", "/frames/{c}/recovery/actions/restore", {}),
    ("POST", "/frames/{c}/recovery/actions/retry", {}),
    ("POST", "/frames/{c}/recovery/actions/restart_fresh", {"confirm": True}),
    ("POST", "/frames/{c}/checkpoints", {}),
    ("POST", "/frames/{c}/branches/checkpoints", {}),
    ("POST", "/frames/{c}/branches/{x}/activate", {}),
    ("POST", "/frames/{c}/compute/tasks/{x}/refresh", {}),
    ("POST", "/frames/{c}/kernel/install", {"packages": []}),
    ("POST", "/frames/{c}/message", {"text": "hi", "wait": False}),
    ("POST", "/frames/{c}/plan/revise", {"feedback": "shorter"}),
    ("DELETE", "/frames/{c}", None),
)
_CHILDREN: list[tuple[str, str]] = []


def _children() -> list[tuple[str, str]]:
    """A Session with a sub-agent, and that sub-agent's own sub-agent."""

    if not _CHILDREN:
        node = _daemon()
        root = node.runner.create_session(node.project_id)
        child = node.store.new_frame(
            parent_id=root, project_id=node.project_id, kind="delegate", depth=1
        )
        grandchild = node.store.new_frame(
            parent_id=child, project_id=node.project_id, kind="delegate", depth=2
        )
        _CHILDREN.extend([(root, child), (root, grandchild)])
    return _CHILDREN


@given(
    route=st.sampled_from(_SESSION_ONLY),
    which=st.integers(min_value=0, max_value=1),
    segment=st.text(alphabet="abcdefghij0123456789-_", min_size=1, max_size=12),
)
def test_a_session_only_route_refuses_any_sub_frame_with_404(route, which, segment):
    """A Session-only route asked with a sub-agent's frame id, at any depth,
    answers ``404 not_a_session_root`` -- never a 500 -- and writes nothing
    for the sub-agent or its Session; nor does the sub-agent's recovery menu
    offer an action as enabled.

    Generalises: 8b516f735, a62fbebd5, 7ce87c283
    """

    node = _daemon()
    root, child = _children()[which]
    method, template, body = route
    before = node.counts()
    status, payload = node.call(method, template.format(c=child, x=segment), body)
    assert status == 404, (method, template, payload)
    assert isinstance(payload, dict) and payload.get("code") == "not_a_session_root"
    assert node.counts() == before
    assert node.store.get_frame(child) is not None
    assert node.submitted == []
    # The recovery menu offers nothing the route above refuses.
    status, menu = node.call("GET", f"/frames/{child}/recovery/actions")
    assert status == 200
    assert not [a["id"] for a in menu["actions"] if a.get("enabled")], menu


# --------------------------------------------------------------------------- #
# ids the store does not hold
# --------------------------------------------------------------------------- #

_id = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_.~", min_size=1, max_size=24
).filter(lambda s: s not in (".", ".."))
_UNKNOWN_ROUTES = (
    ("GET", "/frames/{i}", None),
    ("PATCH", "/frames/{i}", {"name": "renamed"}),
    ("POST", "/frames/{i}/message", {"text": "hello", "wait": False}),
    ("POST", "/frames/{i}/execution-queue/resume", {}),
    ("PUT", "/projects/{i}", {"name": "renamed"}),
    ("PATCH", "/projects/{i}", {"name": "renamed"}),
)


@given(ident=_id, route=st.sampled_from(_UNKNOWN_ROUTES))
def test_an_id_the_store_does_not_hold_is_404_and_changes_nothing(ident, route):
    """An id with no Session or project behind it -- deleted elsewhere or never
    made -- reads 404, takes no message and no edit, and writes no row.

    Generalises: e9b5a2f09, 6d372ab25, ea3f54e69, cc76d379c
    """

    node = _daemon()
    if node.store.get_frame(ident) is not None or node.store.get_project(ident):
        return
    method, template, body = route
    before = node.counts()
    status, payload = node.call(method, template.format(i=quote(ident, safe="")), body)
    assert status == 404, (method, template, ident, payload)
    assert node.counts() == before
    assert node.submitted == []


# --------------------------------------------------------------------------- #
# list query parameters
# --------------------------------------------------------------------------- #

_flag_value = st.one_of(
    st.sampled_from(("1", "true", "yes", "0", "false", "", "True", "on", "2", "bogus")),
    st.text(alphabet="abcdefxyz019 ", max_size=4),
)
_limit_value = st.one_of(
    st.integers(min_value=-5, max_value=10**6).map(str),
    st.sampled_from(("", "1.5", "abc", " 3", "+4", "1e3", "0x10", "-0", "٣")),
    st.text(alphabet="0123456789-+. a", max_size=6),
)


@given(
    running=st.lists(st.one_of(st.none(), _flag_value), max_size=3),
    limit=st.lists(_limit_value, max_size=2),
    view=st.sampled_from(("action-timeline", "lineage")),
)
@settings(max_examples=150)
def test_a_list_query_is_refused_400_unless_it_is_well_formed(running, limit, view):
    """``GET /frames?running=`` answers 200 only for one flag spelled 0, false,
    1, true or yes (or none at all) and otherwise ``400 invalid_running``;
    a project view's ``limit`` answers 200 only for a positive integer (or
    none) and otherwise ``400 invalid_limit``; neither is ever a 500.
    (150 examples: two independent query grammars share one budget.)

    Generalises: 1357c1475, b92671c31, ba856f415
    """

    node = _daemon()
    pairs = [("running", v) if v is not None else None for v in running]
    query = "&".join("running" if p is None else urlencode([p]) for p in pairs)
    status, payload = node.call("GET", "/frames" + ("?" + query if query else ""))
    if not running:
        well_formed = True
    else:
        well_formed = len(running) == 1 and running[0] in (
            "1",
            "true",
            "yes",
            "0",
            "false",
        )
    if well_formed:
        assert status == 200, (query, payload)
    else:
        assert status == 400, (query, payload)
        assert payload["code"] == "invalid_running"

    present = [v for v in limit if v != ""]  # `limit=` is no limit at all
    query = urlencode([("limit", v) for v in limit])
    path = f"/projects/{node.project_id}/{view}" + ("?" + query if query else "")
    status, payload = node.call("GET", path)
    if not present:
        assert status == 200, (path, payload)
        return
    try:
        value = int(present[0])
    except ValueError:
        value = None
    if value is not None and value >= 1:
        assert status == 200, (path, payload)
    else:
        assert status == 400, (path, payload)
        assert payload["code"] == "invalid_limit"


# --------------------------------------------------------------------------- #
# creating a Session
# --------------------------------------------------------------------------- #

_json_scalar = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-3, max_value=3),
    st.text(alphabet=" \tabc", max_size=3),
    st.lists(st.integers(), max_size=2),
)


@given(
    project_id=st.one_of(st.just("<missing>"), _json_scalar),
    extra=st.dictionaries(
        st.sampled_from(("model", "name", "plan")), _json_scalar, max_size=2
    ),
)
def test_creating_a_session_needs_a_project_id_string(project_id, extra):
    """``POST /frames`` without a non-blank string ``project_id`` is
    ``400 project_id_required`` and creates nothing; a string naming no
    project is a 404; neither is a 500.

    Generalises: 8ba7645dd
    """

    node = _daemon()
    body = dict(extra)
    if project_id != "<missing>":
        body["project_id"] = project_id
    before = node.counts()
    status, payload = node.call("POST", "/frames", body)
    assert node.counts() == before
    if isinstance(project_id, str) and project_id.strip() and project_id != "<missing>":
        assert status == 404, (body, payload)
    else:
        assert status == 400, (body, payload)
        assert payload["code"] == "project_id_required"


# --------------------------------------------------------------------------- #
# what an exception may say to the client
# --------------------------------------------------------------------------- #

#: Text an exception can carry that the client must never be sent.
_CANARIES = (
    "authorization: Bearer sk-live-CANARY0123456789",
    "/Users/canary/Documents/grant-embargo.csv",
    "rsync -av --delete /srv/raw root@10.0.0.4:/backup",
)
_BASES = (
    RuntimeError,
    OSError,
    PermissionError,
    FileNotFoundError,
    ValueError,
    KeyError,
    TypeError,
    sqlite3.OperationalError,
    Exception,
)
_GATEWAY_STATUSES = (400, 403, 404, 409, 413, 422, 429, 500, 503)


@st.composite
def _raised(draw) -> Exception:
    """An exception a route's backend raises: unknown, or a ``GatewayError``."""

    if draw(st.integers(0, 3)) == 0:
        status = draw(st.sampled_from(_GATEWAY_STATUSES))
        message = draw(st.text(min_size=1, max_size=20))
        code = draw(
            st.one_of(st.none(), st.sampled_from(["model_unavailable", "busy"]))
        )
        return GatewayError(status, message, code)
    base: type[Exception] = draw(st.sampled_from(_BASES))
    if draw(st.booleans()):
        # A private subclass: its name is the caller's, not this repository's.
        name = draw(st.from_regex(r"[A-Z][A-Za-z_]{2,20}", fullmatch=True))
        base = type(name, (base,), {})
    message = draw(st.sampled_from(_CANARIES)) + draw(st.text("abc /:", max_size=6))
    error = base(message)
    if draw(st.booleans()):
        error.output_committed = True  # type: ignore[attr-defined]
    return error


@given(_raised())
def test_an_exception_a_route_did_not_author_reaches_the_client_as_internal_error(
    error,
):
    """An exception a route's backend raises reaches the client as ``500
    internal error`` with the request's id and nothing of its text or type
    name; a ``GatewayError`` keeps the status, message and code it was
    written with. ``output_committed`` is carried out, and only as true.

    Generalises: c38ddea00
    """

    node = _daemon()
    with mock.patch.object(project_listing, "list_projects_page", side_effect=error):
        status, payload = node.call("GET", "/projects")
    if isinstance(error, GatewayError):
        assert status == error.code
        assert payload["error"] == error.message
        assert payload["code"] == (error.error_code or error_code_for(error.code))
        assert payload["status"] == error.code
        assert payload["request_id"] == "req-prop"
        return
    expected: dict = {
        "error": "internal error",
        "code": "internal_error",
        "status": 500,
        "request_id": "req-prop",
    }
    if getattr(error, "output_committed", False):
        expected["output_committed"] = True
    assert (status, payload) == (500, expected)
    text = json.dumps(payload)
    if type(error) not in _BASES:
        assert type(error).__name__ not in text
    for canary in _CANARIES:
        assert canary not in text
