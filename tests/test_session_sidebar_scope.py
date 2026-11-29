"""Whether a project's sessions are visible when you open that project.

`loadSessions` fetched `/frames?limit=100` — globally, across every project —
and filtered by project in the browser. A project whose sessions sat outside
that global page therefore appeared empty, and `openProject` reads "empty" as
a reason to call `newSession()`. Switching to a quiet project presented a
blank new session while the user's work sat intact in SQLite.

Measured: 120 sessions in one project push a three-session project entirely
out of the global page. 0 of 3 visible before, 3 of 3 after.

The server has supported `project_id` — and cursor paging, and `next_cursor` —
the whole time. This was one unused query parameter.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import quote

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth

APP_JS = Path("openai4s/server/webui/app.js").read_text(encoding="utf-8")


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


@dataclass
class _Crowded:
    get: Callable[[str], dict]
    call: Callable[[str], tuple[int, dict]]
    ids: dict
    runner: gateway_mod.SessionRunner
    quiet: list
    busy: list


@pytest.fixture
def crowded(tmp_path):
    """A busy project that fills the page, and a quiet one that predates it."""
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = runner.store
    store.create_project(name="busy", description="", context="")
    store.create_project(name="quiet", description="", context="")
    ids = {p["name"]: p["project_id"] for p in store.list_projects()}

    quiet, busy = [], []
    for index in range(3):
        frame = runner.create_session(ids["quiet"])
        store.add_message(root_frame_id=frame, role="user", content=f"quiet {index}")
        quiet.append(frame)
    for index in range(120):
        frame = runner.create_session(ids["busy"])
        store.add_message(root_frame_id=frame, role="user", content=f"busy {index}")
        busy.append(frame)

    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(path):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, body, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(body.decode("utf-8"))
            )
        )
        handler.command = "GET"
        handler.path = f"/api/v1{path}"
        handler.headers = {"Content-Length": "0", local_auth.TOKEN_HEADER: token}
        handler._route("GET")
        return sent["code"], sent["body"]

    try:
        yield _Crowded(
            get=lambda path: call(path)[1],
            call=call,
            ids=ids,
            runner=runner,
            quiet=quiet,
            busy=busy,
        )
    finally:
        runner.close()


def test_a_quiet_projects_sessions_survive_a_busy_neighbour(crowded):
    """The defect, as the two numbers that differ."""
    get, ids = crowded.get, crowded.ids
    unscoped = get("/frames?limit=100")
    hidden = [
        f for f in unscoped.get("frames", []) if f.get("project_id") == ids["quiet"]
    ]
    assert hidden == [], "the busy project no longer fills the page; test is stale"

    scoped = get(f"/frames?limit=100&project_id={ids['quiet']}")
    visible = [f for f in scoped.get("frames", []) if not f.get("parent_frame_id")]
    assert len(visible) == 3


def test_the_client_asks_for_the_project_it_is_showing():
    """The server side always worked. The defect was entirely in which query
    the client sent, so this is where the regression would return."""
    start = APP_JS.index("async function loadSessions(")
    body = APP_JS[start : APP_JS.index("\n}", start)]
    assert "project_id=" in body, "loadSessions fetches every project's sessions"
    assert "S.project" in body


def test_the_project_is_set_before_the_sessions_are_fetched():
    """`openProject` assigns `S.project` and then loads. Reversed, the scope
    would be one project behind — which looks like the bug being fixed, only
    intermittently."""
    start = APP_JS.index("async function openProject(")
    body = APP_JS[start : APP_JS.index("\n}", start)]
    assert body.index("S.project = id") < body.index("loadSessions()")


def test_an_empty_project_may_still_open_a_new_session():
    """The fallthrough is not the bug and stays. Once the query is scoped,
    "no sessions" means the project has none — which is exactly when starting
    one is the right thing to do."""
    start = APP_JS.index("async function openProject(")
    body = APP_JS[start : APP_JS.index("\n}", start)]
    assert "await newSession(id)" in body


# --------------------------------------------------------------------------
# P1-1: the home page reads its running sessions with `running=1`
# --------------------------------------------------------------------------
#
# The dashboard read `/frames?limit=50` and filtered `running` in the browser,
# so 50 sessions created later pushed an older running one off the home page.
# The turns below are real `MessageJob`s registered the way `submit_message`
# registers one before its thread starts; nothing the route reads is stubbed
# unless the test is marked `stubbed_backend`.

EMPTY_PAGE = {"frames": [], "next_cursor": None, "has_more": False}


def _live_turn(runner, frame_id):
    job = gateway_mod.MessageJob(f"job-{frame_id}", frame_id)
    with runner._lock:
        runner._jobs[job.job_id] = job
    return job


def _walk(crowded, path):
    seen, cursor = [], None
    for _ in range(200):
        page = crowded.get(path + (f"&cursor={cursor}" if cursor else ""))
        seen.extend(f["id"] for f in page["frames"])
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break
        assert cursor, page
    return seen


def test_a_running_session_past_the_first_history_page_is_on_the_running_page(
    crowded,
):
    oldest = crowded.quiet[0]
    _live_turn(crowded.runner, oldest)

    # The defect: ranked after the 51st row, it is not on the page Home read.
    history = _walk(crowded, "/frames?limit=200")
    assert history.index(oldest) >= 51
    first = crowded.get("/frames?limit=50")
    assert first["has_more"] is True and len(first["frames"]) == 50
    assert oldest not in {f["id"] for f in first["frames"]}

    page = crowded.get("/frames?running=1&limit=50")
    assert [f["id"] for f in page["frames"]] == [oldest]
    assert page["frames"][0]["running"] is True
    assert page["frames"][0]["awaiting_approval"] is False
    assert page["has_more"] is False and page["next_cursor"] is None
    # The project scope still applies: its own project lists it, another not.
    quiet = crowded.get(f"/frames?running=1&limit=50&project_id={crowded.ids['quiet']}")
    assert [f["id"] for f in quiet["frames"]] == [oldest]
    busy = crowded.get(f"/frames?running=1&limit=50&project_id={crowded.ids['busy']}")
    assert busy == EMPTY_PAGE


def test_a_running_row_is_the_history_row_with_the_same_flags(crowded):
    """Same serializer, same flags: the Running card and a history row of one
    session cannot disagree about anything but which page they are on."""
    newest = crowded.busy[-1]
    _live_turn(crowded.runner, newest)
    (running_row,) = crowded.get("/frames?running=1")["frames"]
    history_row = next(
        f for f in crowded.get("/frames?limit=5")["frames"] if f["id"] == newest
    )
    assert running_row == history_row


def test_an_empty_running_snapshot_is_an_empty_page_without_a_read(
    crowded, monkeypatch
):
    store = crowded.runner.store
    calls = []
    real = store.browse_frames

    def spy(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(store, "browse_frames", spy)
    assert crowded.runner.running_frames() == set()
    assert crowded.get("/frames?running=1&limit=50") == EMPTY_PAGE
    assert calls == []
    # Control: the spy sees the history read, so it is wired to the route.
    crowded.get("/frames?limit=5")
    assert calls and calls[0].get("frame_ids") is None


def test_a_finished_turn_leaves_the_running_page(crowded):
    oldest = crowded.quiet[0]
    job = _live_turn(crowded.runner, oldest)
    assert [f["id"] for f in crowded.get("/frames?running=1")["frames"]] == [oldest]
    job.finish(result={"status": "done"})
    assert crowded.get("/frames?running=1") == EMPTY_PAGE


def test_a_session_whose_only_activity_is_a_running_cell_stays_hidden(crowded):
    """The hidden-session rule holds on the running page too (the owner's
    report keeps it), and a Cell is use only once it is recorded, which is
    when it finishes. So a new session whose first activity is a manual
    Notebook Cell, queued as `submit_repl` queues one, is on neither page
    until that Cell is recorded -- as docs/webapp-api.md now says."""
    quiet = crowded.ids["quiet"]
    fresh = crowded.runner.create_session(quiet)
    _live_turn(crowded.runner, fresh)
    assert fresh in crowded.runner.running_frames()
    history = f"/frames?limit=50&project_id={quiet}"
    assert crowded.get("/frames?running=1&limit=50") == EMPTY_PAGE
    assert fresh not in {f["id"] for f in crowded.get(history)["frames"]}

    crowded.runner.store.log_cell(
        frame_id=fresh,
        root_frame_id=fresh,
        project_id=quiet,
        code="1 + 1",
        result={"stdout": "2", "error": None},
        origin="user",
    )
    (row,) = crowded.get("/frames?running=1&limit=50")["frames"]
    assert row["id"] == fresh and row["running"] is True
    assert fresh in {f["id"] for f in crowded.get(history)["frames"]}


@pytest.mark.parametrize("page_size", [1, 2, 3])
def test_running_sessions_sharing_a_timestamp_are_each_listed_once(crowded, page_size):
    live = [*crowded.quiet, *crowded.busy[:2], *crowded.busy[-2:]]
    for fid in live:
        _live_turn(crowded.runner, fid)
    store = crowded.runner.store
    store._conn.execute(
        "UPDATE frames SET created_at=4242 WHERE frame_id IN (%s)"
        % ",".join("?" for _ in live),
        live,
    )
    store._conn.commit()
    seen = _walk(crowded, f"/frames?running=1&limit={page_size}")
    assert len(seen) == len(set(seen)) == len(live)
    assert set(seen) == set(live)
    # Newest first by the same key as the history: (created_at, id) DESC.
    assert seen == sorted(live, reverse=True)


def test_the_running_page_does_work_for_the_running_rows_only(crowded, monkeypatch):
    """Bounded by the running set, not by the history: each row costs a
    message count plus its kernel and approval reads, and the history page
    does that for 51 rows."""
    live = [crowded.quiet[0], crowded.busy[0]]
    for fid in live:
        _live_turn(crowded.runner, fid)
    store = crowded.runner.store
    counted: list[str] = []
    real = store.message_count

    def counting(fid, *args, **kwargs):
        counted.append(fid)
        return real(fid, *args, **kwargs)

    monkeypatch.setattr(store, "message_count", counting)
    page = crowded.get("/frames?running=1&limit=50")
    assert {f["id"] for f in page["frames"]} == set(live)
    assert sorted(counted) == sorted(live)

    counted.clear()
    crowded.get("/frames?limit=50")
    assert len(counted) == 51


@pytest.mark.parametrize("flag", ["1", "true", "yes"])
def test_the_running_flag_spellings_that_mean_running(crowded, flag):
    _live_turn(crowded.runner, crowded.quiet[0])
    page = crowded.get(f"/frames?running={flag}&limit=50")
    assert [f["id"] for f in page["frames"]] == [crowded.quiet[0]]


@pytest.mark.parametrize("flag", ["0", "false"])
def test_running_off_is_the_history_page(crowded, flag):
    _live_turn(crowded.runner, crowded.quiet[0])
    assert crowded.get(f"/frames?limit=5&running={flag}") == crowded.get(
        "/frames?limit=5"
    )


@pytest.mark.parametrize(
    "query",
    [
        *(
            f"running={quote(flag)}"
            for flag in ["2", "on", "TRUE", "no", "running", "1 "]
        ),
        # Empty and bare: dropped by the route's shared query parse, they read
        # as no flag, so the history page answered.
        "running=",
        "running",
        # Repeated: only the first value was checked.
        "running=1&running=bogus",
        "running=bogus&running=1",
        "running=1&running=1",
    ],
)
def test_a_misspelt_running_flag_is_refused_not_ignored(crowded, query):
    """Ignored, a typo answers with the whole history page and the client
    trusts it as the filtered one."""
    _live_turn(crowded.runner, crowded.quiet[0])
    code, body = crowded.call(f"/frames?{query}&limit=5")
    assert code == 400, body
    assert body["code"] == "invalid_running"


@pytest.mark.stubbed_backend
def test_a_running_session_waiting_for_approval_says_so(crowded, monkeypatch):
    """`approval_waiting` is stubbed (a real pending request needs an attached
    approval channel), so the recorder is paused for this test."""
    waiting, working = crowded.quiet[0], crowded.busy[0]
    for fid in (waiting, working):
        _live_turn(crowded.runner, fid)
    monkeypatch.setattr(crowded.runner, "approval_waiting", lambda fid: fid == waiting)
    rows = {f["id"]: f for f in crowded.get("/frames?running=1&limit=50")["frames"]}
    assert set(rows) == {waiting, working}
    assert rows[waiting]["running"] is True
    assert rows[waiting]["awaiting_approval"] is True
    assert rows[working]["awaiting_approval"] is False
