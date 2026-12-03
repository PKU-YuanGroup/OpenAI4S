"""R1-UIB-12: the project artifact index says how many rows match in all.

In project scope the Files panel's count was the number of cards loaded: "50"
beside "Load more" in a project of 1,036 files, "50" for a table filter that
matched about a thousand. ``GET /projects/{pid}/artifact-index`` pages now
carry ``total``, every row the same filter matches across all pages, counted
the way the pages list them (the platform's own spill files left out, hidden
rows only with ``hidden=1``, a PDF's category by content).

R1-UIB-22: that count is an unpaged read, so only the first page (no cursor)
makes it; a later page leaves ``total`` out.
"""

from __future__ import annotations

import hashlib
import json
from urllib.parse import urlencode

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _get(cfg, runner, path):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    handler._correlation_id = "req-r1-uib-12"
    sent: dict = {}
    handler._send = lambda code, body, ctype, extra=None, security=None: sent.update(
        code=code, body=body
    )
    handler.command = "GET"
    handler.path = f"/api/v1{path}"
    handler.headers = {
        "Content-Length": "0",
        local_auth.TOKEN_HEADER: local_auth.read_token(cfg.data_dir) or "",
    }
    handler._route("GET")
    return sent["code"], json.loads(sent["body"].decode("utf-8"))


@pytest.fixture
def server(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        yield cfg, runner
    finally:
        runner.close()


def _project(store, name):
    store.create_project(name=name, description="", context="")
    return [p["project_id"] for p in store.list_projects() if p["name"] == name][0]


def _save(store, frame, pid, filename, *, upload=False, payload=b"x\n1\n"):
    return store.save_artifact(
        path=f"/tmp/{filename}",
        filename=filename,
        content_type="text/csv" if filename.endswith(".csv") else "text/plain",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload + filename.encode()).hexdigest(),
        root_frame_id=frame,
        project_id=pid,
        is_user_upload=upload,
    )


def _index(cfg, runner, pid, **params):
    status, body = _get(
        cfg, runner, f"/projects/{pid}/artifact-index?{urlencode(params)}"
    )
    assert status == 200, body
    return body


def test_every_page_says_how_many_rows_the_filter_matches(server):
    cfg, runner = server
    store = runner.store
    pid = _project(store, "r1uib12")
    first, second = runner.create_session(pid), runner.create_session(pid)
    # 110 tables over two sessions, 7 notes uploaded, 3 hidden tables, and a
    # spill file the listing never offers.
    for i in range(110):
        _save(store, first if i % 2 else second, pid, f"run/table_{i:03}.csv")
    for i in range(7):
        _save(store, first, pid, f"note_{i}.txt", upload=True)
    for i in range(3):
        hidden = _save(store, second, pid, f"old_{i}.csv")
        store.set_priority(hidden["artifact_id"], -1)
    spill = _save(store, first, pid, "context-output-0123456789abcdef.json")
    store.set_priority(spill["artifact_id"], 1)

    # Unfiltered: the first page is 49 cards (the newest row, the spill file,
    # is dropped after the page is cut) of 117 offered rows.
    page = _index(cfg, runner, pid)
    assert (len(page["artifacts"]), page["has_more"], page["total"]) == (49, True, 117)
    # The walk lists that many (R1-UIB-22: its later pages carry no count).
    seen, cursor = len(page["artifacts"]), page["next_cursor"]
    while cursor:
        page = _index(cfg, runner, pid, cursor=cursor)
        assert "total" not in page
        seen += len(page["artifacts"])
        cursor = page["next_cursor"]
    assert seen == 117

    # Each filter counts its own matches.
    assert _index(cfg, runner, pid, kind="table")["total"] == 110
    assert _index(cfg, runner, pid, origin="uploaded")["total"] == 7
    assert _index(cfg, runner, pid, q="table_00")["total"] == 10
    assert _index(cfg, runner, pid, q="nothing-like-this")["total"] == 0
    # "Show hidden" counts the hidden tables; the spill file never.
    hidden_page = _index(cfg, runner, pid, hidden="1")
    assert hidden_page["total"] == 120
    assert all(
        not row["filename"].startswith("context-output-")
        for row in hidden_page["artifacts"]
    )
    # A limit changes the page, not the total.
    small = _index(cfg, runner, pid, kind="table", limit=5)
    assert (len(small["artifacts"]), small["total"]) == (5, 110)


def test_only_the_first_page_counts(server, monkeypatch):
    """R1-UIB-22: the count is one unpaged read of every matching filename,
    and it was made on every page, so each "Load more" on a large project
    paid it again. Only the first page (no cursor) counts now; a later page
    leaves ``total`` out, and the client keeps the first page's number."""
    cfg, runner = server
    store = runner.store
    pid = _project(store, "r1uib22")
    frame = runner.create_session(pid)
    for i in range(12):
        _save(store, frame, pid, f"t_{i:02}.csv")
    unpaged = []
    original = store.browse_artifact_filenames
    monkeypatch.setattr(
        store,
        "browse_artifact_filenames",
        lambda **kw: unpaged.append(kw) or original(**kw),
    )

    first = _index(cfg, runner, pid, limit=5)
    assert (len(first["artifacts"]), first["total"], len(unpaged)) == (5, 12, 1)

    later = _index(cfg, runner, pid, limit=5, cursor=first["next_cursor"])
    assert len(unpaged) == 1, "a later page made the unpaged read again"
    assert set(later) == {"artifacts", "next_cursor", "has_more"}
    assert (len(later["artifacts"]), later["has_more"]) == (5, True)
    last = _index(cfg, runner, pid, limit=5, cursor=later["next_cursor"])
    assert (len(unpaged), len(last["artifacts"]), last["has_more"]) == (1, 2, False)
    assert "total" not in last

    # A new first page (another filter, or a refresh) counts again.
    assert _index(cfg, runner, pid, q="t_0")["total"] == 10
    assert len(unpaged) == 2


def test_an_empty_project_totals_zero(server):
    cfg, runner = server
    pid = _project(runner.store, "r1uib12-empty")
    assert _index(cfg, runner, pid) == {
        "artifacts": [],
        "next_cursor": None,
        "has_more": False,
        "total": 0,
    }
