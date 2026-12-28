"""What a request may touch when its body, not its URL, says what.

The path-matching team guards read the URL. `POST /uploads` and the two routes
that keep a DataPro result name their session or project in the JSON body, so
each has to ask for itself, whether or not the body names either, and has to
answer like the rest of the API:

  * a session the caller cannot see, and a project they could not start a
    session in, are 404 and say nothing about whether they exist;
  * a session the caller may read but does not control is 403 `owner_only`;
  * a body that names neither means the shared `default` project, which is
    everybody's until an admin lists members on it, or a guest joins it;
  * the session or project the body names is the only place written to, and
    nothing is written for a session deleted while its request is under way.

An annotation names the file it is pinned to in the same way: a file the caller
cannot see is 404, and so is any other id.

What an earlier release left behind stays harmless: a file recorded outside its
session is read as it was saved, whichever way it is asked for, and a stored
annotation reads no picture but its own file's.

The other half of the file is what must stay as it was: the page's own upload,
an admin, single-user mode, a member's own project and the shared `default`
one, and DataPro results kept in a session of one's own or in none. Every test
drives a running daemon over a real socket. All passwords are fake.
"""

from __future__ import annotations

import base64
import itertools
import json
from pathlib import Path

import pytest

from openai4s import datapro, llm, mcp_client
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.server.session_package import session_import_quarantine_key
from tests.test_team_auth_routes import (  # noqa: F401  (fixture reuse)
    _fast_pbkdf2,
    _get,
    _login,
    _speak,
    _TeamDaemon,
)

#: The daemon's own bookkeeping: the database, and the immutable snapshot each
#: saved version gets, which is named after the version and not the request.
_BOOKKEEPING = ("openai4s.db", "artifact-versions/")

#: The ways a body can carry no session.
_NO_SESSION = ({}, *({"frame_id": empty} for empty in (None, "", 0, False, [])))


def _not_found(what: str) -> tuple[int, dict]:
    """The whole answer for something that is not there, or not for you."""
    return 404, {"error": f"{what} not found", "code": "not_found", "status": 404}


@pytest.fixture()
def daemon(tmp_path: Path):
    node = _TeamDaemon(tmp_path / "team")
    node.seed_user("root", "fake-pw-r", role="admin")
    node.seed_user("alice", "fake-pw-a")
    node.seed_user("bob", "fake-pw-b")
    try:
        yield node
    finally:
        node.close()


@pytest.fixture()
def single_user(tmp_path: Path):
    node = _TeamDaemon(tmp_path / "single-user", team_mode=False)
    try:
        yield node
    finally:
        node.close()


def _send(
    node, path: str, body: dict, cookie: str | None = None, method: str = "POST"
) -> tuple[int, dict]:
    """Ask as a signed-in person, or with the access token without a cookie."""
    payload = json.dumps(body).encode("utf-8")
    head = [
        f"{method} /api/v1{path} HTTP/1.1",
        f"Host: 127.0.0.1:{node.port}",
        "Content-Type: application/json",
        f"Content-Length: {len(payload)}",
        (
            f"{local_auth.TOKEN_HEADER}: {node.token}"
            if cookie is None
            else f"Cookie: {cookie}"
        ),
        "Connection: close",
    ]
    status, raw = _speak(
        node.port, ("\r\n".join(head) + "\r\n\r\n").encode("ascii") + payload
    )
    return status, json.loads(raw.split(b"\r\n\r\n", 1)[1])


def _upload(node, cookie: str | None, text: str, name: str = "notes.txt", **body):
    content = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return _send(
        node, "/uploads", {"filename": name, "content_base64": content, **body}, cookie
    )


def _project(node, name: str, cookie: str | None = None) -> str:
    """A project made over HTTP, which makes its creator a member of it."""
    status, body = _send(node, "/projects", {"name": name}, cookie)
    assert status == 200, body
    return str(body["project_id"])


def _session(node, project_id: str, cookie: str | None = None) -> str:
    status, body = _send(node, "/frames", {"project_id": project_id}, cookie)
    assert status == 200, body
    return str(body.get("frame_id") or body.get("id"))


def _people(node) -> tuple[str, str, str]:
    return (
        _login(node, "root", "fake-pw-r"),
        _login(node, "alice", "fake-pw-a"),
        _login(node, "bob", "fake-pw-b"),
    )


def _uid(node, username: str) -> str:
    return str(node.store.team.get_user_by_username(username)["id"])


def _tree(node) -> dict[str, bytes]:
    """Every file in the data directory with its bytes, bookkeeping aside.

    Compared whole, so a write is seen wherever it lands and not only in the
    places a test thought to look.
    """
    data_dir = Path(node.cfg.data_dir)
    found = {}
    for path in data_dir.rglob("*"):
        name = path.relative_to(data_dir).as_posix()
        if not name.startswith(_BOOKKEEPING) and path.is_file():
            found[name] = path.read_bytes()
    return found


def _changes(before: dict[str, bytes], node) -> dict[str, bytes | None]:
    """What a request did to the tree: new bytes by name, None for a loss."""
    after = _tree(node)
    return {
        name: after.get(name)
        for name in before.keys() | after.keys()
        if before.get(name) != after.get(name)
    }


def _said(answer: tuple[int, dict]) -> tuple[int, dict]:
    """An answer without the one field that differs between any two requests."""
    status, body = answer
    return status, {key: value for key, value in body.items() if key != "request_id"}


def _workspace(root_frame_id: str, name: str = "notes.txt") -> str:
    return f"agent-workspaces/{root_frame_id}/{name}"


# -- an upload writes only where its session or project says ------------------


@pytest.mark.parametrize("place", ["{theirs}", "..", "../skills", "../.."])
def test_an_upload_lands_only_in_the_scope_it_names(daemon, place):
    """No other field of the body moves the file, or replaces one elsewhere."""
    _root, alice, bob = _people(daemon)
    theirs = _session(daemon, _project(daemon, "bob's", bob), bob)
    assert _upload(daemon, bob, "bob's notes", frame_id=theirs)[0] == 200
    data_dir = Path(daemon.cfg.data_dir)
    for folder in (data_dir, data_dir / "skills"):
        folder.mkdir(exist_ok=True)
        (folder / "notes.txt").write_text("the operator's notes")
    extra = {"workspace_frame_id": place.format(theirs=theirs)}

    # A name nothing has yet, then one that is taken in every other place. Each
    # time in a scope of its own, where neither name is taken.
    seen, expected = {}, {}
    for names, name, if_exists in itertools.product(
        ("a session", "a project"),
        ("new.txt", "notes.txt"),
        ("version", "rename", "error"),
    ):
        ours = _project(daemon, "alice's", alice)
        if names == "a session":
            mine = _session(daemon, ours, alice)
            scope, landed = {"frame_id": mine}, _workspace(mine, name)
        else:
            scope, landed = {"project_id": ours}, f"uploads/{name}"
            # One folder for every project: the case before took this name.
            (data_dir / landed).unlink(missing_ok=True)
        before = _tree(daemon)
        # The text is the case's own, so that no rewrite goes unseen.
        case = f"names {names}, {name}, {if_exists}"
        status, body = _upload(
            daemon, alice, case, name, if_exists=if_exists, **scope, **extra
        )
        seen[case] = (status, body.get("filename"), _changes(before, daemon))
        expected[case] = (200, name, {landed: case.encode("utf-8")})
    assert seen == expected
    assert len(daemon.store.list_artifacts({"root_frame_id": theirs})) == 1


def test_an_upload_into_someone_elses_project_is_not_found(daemon):
    """With no session to check, the project decides; the refusal is one and
    the same for a project that exists and one that does not."""
    _root, alice, bob = _people(daemon)
    theirs = _project(daemon, "bob's", bob)
    before = _tree(daemon)

    answers = {
        f"{project}, {no_session}": _said(
            _upload(daemon, alice, "alice's", project_id=project, **no_session)
        )
        for no_session in _NO_SESSION
        for project in (theirs, "proj_no_such_project")
    }
    assert answers == dict.fromkeys(answers, _not_found("project"))
    assert _changes(before, daemon) == {}
    assert daemon.store.list_artifacts() == []

    # The project was the only thing in the way: its own member gets in, and so
    # does the same person once they are one.
    assert _upload(daemon, bob, "bob's", project_id=theirs)[0] == 200
    daemon.store.governance.set_member(theirs, _uid(daemon, "alice"), "member")
    assert _upload(daemon, alice, "alice's", "more.txt", project_id=theirs)[0] == 200
    assert len(daemon.store.list_artifacts({"project_id": theirs})) == 2


def test_a_project_named_beside_a_session_is_checked_as_well(daemon):
    """The session decides where the file goes, and a project that contradicts
    it is refused. Which of the two answers it gets must not say whether that
    project exists, and one the caller may not use never reaches the write."""
    _root, alice, bob = _people(daemon)
    own, other = _project(daemon, "one", alice), _project(daemon, "two", alice)
    theirs = _project(daemon, "bob's", bob)
    mine = _session(daemon, own, alice)
    before = _tree(daemon)

    def beside(project):
        return _upload(daemon, alice, "alice's", frame_id=mine, project_id=project)

    for project in (theirs, "proj_no_such_project"):
        assert _said(beside(project)) == _not_found("project")
    status, conflict = beside(other)
    assert (status, conflict["error"]) == (
        409,
        "project_id conflicts with producer frame",
    )
    assert _changes(before, daemon) == {}
    assert beside(own)[0] == 200


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("names_its_project", [False, True])
def test_an_upload_is_not_kept_for_a_session_deleted_meanwhile(
    daemon, monkeypatch, names_its_project
):
    """The session was checked, and is gone when the write takes its turn. The
    file must not move on to a project instead, which here is one that is not
    open to the caller."""
    root, alice, _bob = _people(daemon)
    listed = f"/team/projects/default/members/{_uid(daemon, 'bob')}"
    assert _send(daemon, listed, {"role": "member"}, root, "PUT")[0] == 200
    own = _project(daemon, "alice's", alice)
    mine = _session(daemon, own, alice)
    take_turn, deleted = daemon.runner._state, []

    def delete_first(root_frame_id, *args, **kwargs):
        if root_frame_id == mine and not deleted:
            deleted.append(_send(daemon, f"/frames/{mine}", {}, alice, "DELETE"))
        return take_turn(root_frame_id, *args, **kwargs)

    monkeypatch.setattr(daemon.runner, "_state", delete_first)
    before = _tree(daemon)
    body = {"frame_id": mine, **({"project_id": own} if names_its_project else {})}
    answer = _upload(daemon, alice, "alice's", **body)
    assert [status for status, _body in deleted] == [200]
    assert _said(answer) == _not_found("session")
    # Nor is one that was checked as early and takes its turn later, even when
    # another such request, a message, has made the session's state again.
    for meanwhile in (lambda: None, lambda: take_turn(mine, own)):
        meanwhile()
        with pytest.raises(gateway_mod.GatewayError, match="session not found"):
            daemon.runner.upload_artifact({**body, "content_text": "alice's"})
    assert _changes(before, daemon) == {}
    assert daemon.store.list_artifacts() == []


def test_only_an_exact_project_id_names_a_project(daemon):
    """What is checked is what is used: nothing that is not the id itself is
    read as one, so no spelling passes the check and files somewhere else."""
    _root, alice, bob = _people(daemon)
    ours, theirs = _project(daemon, "alice's", alice), _project(daemon, "bob's", bob)
    before = _tree(daemon)
    spellings = [7, True, 10**30]
    for project in (ours, theirs):
        spellings += [[project], {"project_id": project}, f" {project} "]
    answers = {
        repr(spelling): _said(_upload(daemon, alice, "alice's", project_id=spelling))
        for spelling in spellings
    }
    assert answers == dict.fromkeys(answers, _not_found("project"))
    assert _changes(before, daemon) == {}
    assert daemon.store.list_artifacts() == []


@pytest.mark.stubbed_backend
def test_a_project_that_cannot_be_looked_up_is_not_found(daemon, monkeypatch):
    """Undecidable is refused, which is what `team_policy` promises."""
    _root, alice, _bob = _people(daemon)
    own = _project(daemon, "alice's", alice)
    before = _tree(daemon)

    def unreadable(_project_id):
        raise OSError("the database did not answer")

    monkeypatch.setattr(daemon.store, "get_project", unreadable)
    answer = _upload(daemon, alice, "alice's", project_id=own)
    assert _said(answer) == _not_found("project")
    assert _changes(before, daemon) == {}


# -- a DataPro result is kept only in a session the caller controls -----------


class _Provider:
    """Stands in for the MCP manager: answers every query, remembers each."""

    def __init__(self) -> None:
        self.queries: list[str] = []

    def disconnect(self, *_args, **_kwargs) -> None:
        return None

    def call_tool(self, _connector_id, _config, _tool, args) -> dict:
        self.queries.append(args["query"])
        return {
            "is_error": False,
            "text": "found",
            "raw": {
                "content": [{"type": "text", "text": "found"}],
                "structuredContent": {"code": 0, "records": [{"title": "A record"}]},
            },
        }


@pytest.fixture()
def provider(monkeypatch) -> _Provider:
    stand_in = _Provider()
    monkeypatch.setattr(mcp_client, "manager", lambda: stand_in)
    return stand_in


def _enable_datapro(node) -> None:
    datapro.save_agent_plan_key(node.store, "fake-agent-plan-key-for-tests")
    node.store.upsert_connector(
        connector_id=datapro.CONNECTOR_ID,
        name="Volcengine DataPro",
        command=datapro.managed_connector_command(),
        enabled=True,
    )


def _ask_datapro(node, route: str, query: str, cookie: str | None = None, **session):
    if route == "search":
        return _send(node, "/datapro/search", {"query": query, **session}, cookie)
    body = {"tool": datapro.TOOL_NAME, "args": {"query": query}, **session}
    return _send(node, f"/connectors/{datapro.CONNECTOR_ID}/call", body, cookie)


def _indexed(node) -> dict[str, tuple[str, str | None]]:
    """The query of every indexed result, with the project and session it is in."""
    rows = node.store.search_datapro_index("record")["items"]
    return {row["query"]: (row["project_id"], row["root_frame_id"]) for row in rows}


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("route", ["search", "call"])
def test_a_datapro_result_is_not_kept_in_a_session_the_caller_cannot_see(
    daemon, provider, route
):
    _root, alice, bob = _people(daemon)
    _enable_datapro(daemon)
    shared = _project(daemon, "bob's", bob)
    theirs, imported = _session(daemon, shared, bob), _session(daemon, shared, bob)
    child = daemon.store.new_frame(
        parent_id=theirs, project_id=shared, kind="delegation", depth=1
    )
    daemon.store.set_setting(
        session_import_quarantine_key(imported), '{"state":"quarantined"}'
    )
    before = _tree(daemon)

    # One answer, whatever the id is.
    answers = {
        what: _said(
            _ask_datapro(daemon, route, "alice's record", alice, frame_id=frame_id)
        )
        for what, frame_id in {
            "a session": theirs,
            "a frame inside one": child,
            "a session that is view-only for now": imported,
            "nothing": "f-no-such-session",
        }.items()
    }
    assert answers == dict.fromkeys(answers, _not_found("session"))
    assert provider.queries == [], "a refused request must not reach the provider"
    assert _indexed(daemon) == {}
    assert _changes(before, daemon) == {}
    assert daemon.store.list_artifacts() == []


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("route", ["search", "call"])
def test_reading_a_teammates_session_does_not_allow_keeping_a_datapro_result_in_it(
    daemon, provider, route
):
    _root, alice, bob = _people(daemon)
    _enable_datapro(daemon)
    shared = _project(daemon, "bob's", bob)
    theirs = _session(daemon, shared, bob)
    daemon.store.governance.set_member(shared, _uid(daemon, "alice"), "member")
    # Positive control: the project does let her read it.
    assert _get(daemon.port, f"/api/v1/frames/{theirs}", cookie=alice)[0] == 200
    before = _tree(daemon)

    status, body = _ask_datapro(daemon, route, "alice's record", alice, frame_id=theirs)
    assert (status, body.get("code")) == (403, "owner_only"), body
    assert provider.queries == []
    assert _indexed(daemon) == {}
    assert _changes(before, daemon) == {}


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("route", ["search", "call"])
def test_a_datapro_result_is_not_kept_for_a_session_deleted_meanwhile(
    daemon, provider, monkeypatch, route
):
    """The provider can take seconds. A result whose session is gone by then
    must not move on to the shared project, which nobody asked about."""
    _root, alice, _bob = _people(daemon)
    _enable_datapro(daemon)
    mine = _session(daemon, _project(daemon, "alice's", alice), alice)
    answer_query = provider.call_tool

    def delete_first(*call):
        assert _send(daemon, f"/frames/{mine}", {}, alice, "DELETE")[0] == 200
        return answer_query(*call)

    monkeypatch.setattr(provider, "call_tool", delete_first)
    before = _tree(daemon)
    answer = _ask_datapro(daemon, route, "alice's record", alice, frame_id=mine)
    assert _said(answer) == _not_found("session")
    assert provider.queries == ["alice's record"]
    assert _indexed(daemon) == {}
    assert _changes(before, daemon) == {}
    assert daemon.store.list_artifacts() == []


@pytest.mark.stubbed_backend
def test_the_shared_project_is_its_members_once_an_admin_lists_any(daemon, provider):
    """`default` is open to everyone while nobody is listed on it. Once it has
    members, a body that names no session is no way around that."""
    root, alice, bob = _people(daemon)
    _enable_datapro(daemon)
    listed = f"/team/projects/default/members/{_uid(daemon, 'bob')}"
    assert _send(daemon, listed, {"role": "member"}, root, "PUT")[0] == 200
    before = _tree(daemon)

    def answers(who, cookie):
        return {
            "upload": _said(_upload(daemon, cookie, who, f"{who}.txt")),
            "search": _said(_ask_datapro(daemon, "search", f"{who} asks", cookie)),
            "call": _said(_ask_datapro(daemon, "call", f"{who} calls", cookie)),
        }

    refused = answers("alice", alice)
    assert refused == dict.fromkeys(refused, _not_found("project"))
    assert provider.queries == [], "a refused request must not reach the provider"
    assert _indexed(daemon) == {}
    assert _changes(before, daemon) == {}
    assert daemon.store.list_artifacts() == []

    # Positive control: the member who is listed, and an admin, still file there.
    for who, cookie in (("bob", bob), ("root", root)):
        assert [status for status, _body in answers(who, cookie).values()] == [200] * 3
    assert set(_indexed(daemon).values()) == {("default", None)}


# -- an annotation goes only on a file its author may see ---------------------


#: One white pixel, as a GIF: only a picture is read into a turn.
_PICTURE = "R0lGODlhAQABAIAAAP///wAAACwAAAAAAQABAAACAkQBADs="


def _figure(node, cookie: str | None, session: str) -> tuple[str, str]:
    """A picture saved in a session: the ids of the Artifact and its version."""
    status, saved = _upload(
        node, cookie, "", "figure.gif", frame_id=session, content_base64=_PICTURE
    )
    assert status == 200, saved
    artifact_id = saved["artifact_id"]
    return artifact_id, node.store.get_artifact(artifact_id)["latest_version_id"]


def test_an_annotation_goes_only_on_a_file_its_author_may_see(daemon):
    """The next turn reads the picture an annotation is pinned to, by the id of
    an Artifact or of a version. So an id that is no Artifact's is not a
    harmless one, and every id the author may not use gets the same answer."""
    _root, alice, bob = _people(daemon)
    mine = _session(daemon, _project(daemon, "alice's", alice), alice)
    theirs = _session(daemon, _project(daemon, "bob's", bob), bob)
    ours, _version = _figure(daemon, alice, mine)

    def pin(artifact_id):
        # What the page sends.
        said = {"artifact_id": artifact_id, "artifact_name": "figure.gif"}
        said |= {"x": 0.5, "y": 0.5, "body": "what is this?"}
        return _send(daemon, f"/frames/{mine}/annotations", said, alice)

    ids = (*_figure(daemon, bob, theirs), "a-000000000000", "v-000000000000")
    answers = {artifact_id: _said(pin(artifact_id)) for artifact_id in ids}
    assert answers == dict.fromkeys(ids, _not_found("artifact"))
    assert daemon.store.list_annotations(mine) == []
    assert pin(ours)[0] == 201


# -- what an earlier release left behind --------------------------------------


def _pictures(node, monkeypatch, session: str, stored: dict) -> list:
    """The pictures that the next message sends for an annotation, as files. The
    marker is not drawn, which would need Pillow."""
    monkeypatch.setattr(llm, "supports_vision_for", lambda cfg: True)
    monkeypatch.setattr(
        gateway_mod, "_figure_with_pins", lambda raw, pins: (raw, "image/gif")
    )
    state = node.runner._state(session, "")
    parts = node.runner._build_annotated_content(state, "what is this?", [stored])
    return [part["data"] for part in parts if part["type"] == "image"]


def test_a_stored_annotation_reads_no_picture_by_a_versions_id(daemon, monkeypatch):
    """1.0.4 and earlier stored an annotation on any id that was no Artifact's,
    a colleague's version included, and the row outlives the upgrade."""
    _root, alice, bob = _people(daemon)
    mine = _session(daemon, _project(daemon, "alice's", alice), alice)
    theirs = _session(daemon, _project(daemon, "bob's", bob), bob)

    def read(artifact_id):
        # What sending does with an annotation stored without a version.
        stored = daemon.store.add_annotation(
            root_frame_id=mine,
            artifact_id=artifact_id,
            artifact_name="figure.gif",
            rel_x=0.5,
            rel_y=0.5,
            body="what is this?",
        )
        return _pictures(daemon, monkeypatch, mine, stored)

    _artifact, version = _figure(daemon, bob, theirs)
    assert read(version) == []
    # One made before annotations recorded a version still finds its own file.
    ours, _version = _figure(daemon, alice, mine)
    assert read(ours) == [base64.b64decode(_PICTURE)]


@pytest.mark.parametrize("route", ["/api/v1/artifacts/", "/preview/"])
def test_a_file_recorded_outside_its_session_is_read_as_it_was_saved(daemon, route):
    """1.0.4 and earlier could record an upload at a path outside its session,
    and the row outlives the upgrade. Asked for by name it must give what asking
    by id gives, the copy saved then, and never what that path holds now."""
    _root, alice, _bob = _people(daemon)
    mine = _session(daemon, _project(daemon, "alice's", alice), alice)
    status, body = _upload(daemon, alice, "as saved", frame_id=mine)
    assert status == 200, body
    outside = Path(daemon.cfg.data_dir) / "notes.txt"
    outside.write_text("the operator's, written since")
    artifact_id = body["artifact_id"]
    with daemon.store._lock:
        changed = daemon.store._conn.execute(
            "UPDATE artifact_versions SET path=? WHERE artifact_id=?",
            (str(outside), artifact_id),
        )
        daemon.store._conn.commit()
    assert changed.rowcount == 1

    def read(name: str) -> tuple[int, bytes]:
        status, raw = _get(daemon.port, route + name, cookie=alice)
        return status, raw.split(b"\r\n\r\n", 1)[1]

    assert read("notes.txt") == read(artifact_id) == (200, b"as saved")


# -- what stays as it was -----------------------------------------------------


def test_the_pages_own_upload_is_unchanged(daemon):
    """The composer's exact body: its project, its session and `if_exists`."""
    _root, alice, _bob = _people(daemon)
    project = _project(daemon, "alice's", alice)
    mine = _session(daemon, project, alice)
    page = {"project_id": project, "frame_id": mine}
    before = _tree(daemon)

    status, first = _upload(daemon, alice, "one", if_exists="error", **page)
    assert status == 200, first
    row = daemon.store.get_artifact(first["artifact_id"])
    assert (row["project_id"], row["root_frame_id"]) == (project, mine)
    assert _changes(before, daemon) == {_workspace(mine): b"one"}

    status, taken = _upload(daemon, alice, "two", if_exists="error", **page)
    assert (status, taken["code"]) == (409, "artifact_exists")
    assert _changes(before, daemon) == {_workspace(mine): b"one"}

    status, replaced = _upload(daemon, alice, "two", if_exists="version", **page)
    assert (status, replaced["artifact_id"]) == (200, first["artifact_id"])
    assert len(daemon.store.list_versions(first["artifact_id"])) == 2

    status, renamed = _upload(daemon, alice, "three", if_exists="rename", **page)
    assert (status, renamed["filename"]) == (200, "notes-2.txt")
    assert _changes(before, daemon) == {
        _workspace(mine): b"two",
        _workspace(mine, "notes-2.txt"): b"three",
    }


def test_a_frame_inside_ones_own_session_is_that_session(daemon):
    """Ownership is recorded for the session, and a frame in it resolves to it."""
    _root, alice, _bob = _people(daemon)
    project = _project(daemon, "alice's", alice)
    mine = _session(daemon, project, alice)
    child = daemon.store.new_frame(
        parent_id=mine, project_id=project, kind="delegation", depth=1
    )
    before = _tree(daemon)
    status, saved = _upload(daemon, alice, "from inside", frame_id=child)
    assert status == 200, saved
    assert daemon.store.get_artifact(saved["id"])["root_frame_id"] == mine
    assert _changes(before, daemon) == {_workspace(mine): b"from inside"}


def test_a_member_still_uploads_without_a_session(daemon):
    """To their own project, to one nobody has claimed, and to the shared
    `default` one, whether it is named or left out."""
    _root, alice, _bob = _people(daemon)
    own = _project(daemon, "alice's", alice)
    unclaimed = str(daemon.store.create_project(name="nobody's")["project_id"])
    for number, (body, project) in enumerate(
        [
            ({"project_id": own}, own),
            ({"project_id": unclaimed}, unclaimed),
            ({"project_id": "default"}, "default"),
            *((no_session, "default") for no_session in ({}, {"frame_id": None})),
            *(({"project_id": empty}, "default") for empty in (None, "", 0, False, [])),
        ]
    ):
        name, before = f"loose-{number}.txt", _tree(daemon)
        status, saved = _upload(daemon, alice, "loose", name, **body)
        assert status == 200, (body, saved)
        row = daemon.store.get_artifact(saved["artifact_id"])
        assert (row["project_id"], row["root_frame_id"]) == (project, None), body
        assert _changes(before, daemon) == {f"uploads/{name}": b"loose"}


def test_an_admin_still_uploads_anywhere(daemon):
    root, _alice, bob = _people(daemon)
    theirs = _project(daemon, "bob's", bob)
    session = _session(daemon, theirs, bob)
    for number, (body, project, landed) in enumerate(
        [
            ({"frame_id": session}, theirs, f"agent-workspaces/{session}/"),
            ({"project_id": theirs}, theirs, "uploads/"),
            ({"project_id": "proj_unknown"}, "proj_unknown", "uploads/"),
            ({}, "default", "uploads/"),
        ]
    ):
        name, before = f"admin-{number}.txt", _tree(daemon)
        status, saved = _upload(daemon, root, "admin", name, **body)
        assert status == 200, (body, saved)
        assert daemon.store.get_artifact(saved["id"])["project_id"] == project
        assert _changes(before, daemon) == {landed + name: b"admin"}


def test_single_user_mode_annotates_as_before(single_user, monkeypatch):
    """Nobody else owns a file there, so a version's id names its picture too."""
    session = _session(single_user, _project(single_user, "one"))
    for artifact_id in _figure(single_user, None, session):
        said = {"artifact_id": artifact_id, "body": "what is this?"}
        status, _pinned = _send(
            single_user, f"/frames/{session}/annotations", said, None
        )
        assert status == 201
        stored = single_user.store.list_annotations(session, artifact_id=artifact_id)
        assert len(stored) == 1
        assert _pictures(single_user, monkeypatch, session, stored[0]) == [
            base64.b64decode(_PICTURE)
        ]


def test_single_user_mode_uploads_as_before(single_user):
    """The token's holder owns the instance: no project or session is refused."""
    project = _project(single_user, "one")
    session = _session(single_user, project)
    for number, (body, stored_in, landed) in enumerate(
        [
            ({"frame_id": session}, project, f"agent-workspaces/{session}/"),
            (
                {"frame_id": session, "project_id": project},
                project,
                f"agent-workspaces/{session}/",
            ),
            ({"project_id": project}, project, "uploads/"),
            ({"project_id": "proj_unknown"}, "proj_unknown", "uploads/"),
            ({}, "default", "uploads/"),
        ]
    ):
        name, before = f"file-{number}.txt", _tree(single_user)
        status, saved = _upload(single_user, None, "mine", name, **body)
        assert status == 200, (body, saved)
        assert single_user.store.get_artifact(saved["id"])["project_id"] == stored_in
        assert _changes(before, single_user) == {landed + name: b"mine"}


def _keeps_datapro_results(node, route, cookie, project, session) -> None:
    """In the session named, or in the shared project when none is."""
    for query, body, scope, folder in (
        (
            "in a session",
            {"frame_id": session},
            (project, session),
            f"agent-workspaces/{session}/",
        ),
        ("in none", {}, ("default", None), "uploads/"),
    ):
        before = _tree(node)
        status, answer = _ask_datapro(node, route, query, cookie, **body)
        assert status == 200, answer
        assert _indexed(node)[query] == scope
        changed = list(_changes(before, node))
        if route == "call":  # indexes the answer and saves no file
            assert changed == []
            continue
        assert len(changed) == 1 and changed[0].startswith(folder + "datapro-search-")
        row = node.store.get_artifact(answer["artifact"]["id"])
        assert (row["project_id"], row["root_frame_id"]) == scope


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("route", ["search", "call"])
def test_datapro_results_are_kept_as_before_in_team_mode(daemon, provider, route):
    root, _alice, bob = _people(daemon)
    _enable_datapro(daemon)
    project = _project(daemon, "bob's", bob)
    session = _session(daemon, project, bob)
    _keeps_datapro_results(daemon, route, bob, project, session)
    _keeps_datapro_results(daemon, route, root, project, session)
    assert len(provider.queries) == 4


@pytest.mark.stubbed_backend
@pytest.mark.parametrize("route", ["search", "call"])
def test_datapro_results_are_kept_as_before_in_single_user_mode(
    single_user, provider, route
):
    _enable_datapro(single_user)
    project = _project(single_user, "one")
    _keeps_datapro_results(
        single_user, route, None, project, _session(single_user, project)
    )
    assert len(provider.queries) == 2
