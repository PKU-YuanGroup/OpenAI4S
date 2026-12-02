"""An `@file` reference is a record, not a token the backend re-parses forever.

The reference used to exist only as `@name#v-id` inside the message text. Two
things followed from that, and both were reproducible before this module:

1. **The same sibling-session file could be referenced exactly once.**
   Materialisation refuses when the live filename is already taken, and after
   the first successful reference *it* is what took it. The second turn naming
   the same file came back `materialise_failed` and the model received nothing
   -- for a reference that had worked one turn earlier.
2. **Two artifacts sharing a name were mutually exclusive.** Referencing a
   sibling's `shared.csv` while this session had its own hit the same refusal,
   so the pinned form -- whose entire purpose is that a name is not an identity
   -- could not actually deliver the version it named.

And nothing durable said what the model read: after a cross-session copy the
text names the *source* version while the bytes came from the local one, so
reopen, branch and export could only re-parse a string into the wrong answer.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import artifact_refs
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.store import get_store
from tests._ports import bound_gateway_server

# ---------------------------------------------------------------------------
# scaffolding
# ---------------------------------------------------------------------------


class _Hub:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emitter(self, root_frame_id: str):
        def emit(event: dict) -> None:
            event.setdefault("root_frame_id", root_frame_id)
            self.events.append(event)

        return emit

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        self.emitter(root_frame_id)(event)

    def has_subscriber(self, root_frame_id: str) -> bool:
        del root_frame_id
        return False

    def drop_frame(self, root_frame_id: str) -> None:
        del root_frame_id


def _cfg(tmp_path, **extra) -> Config:
    return Config(
        data_dir=tmp_path / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        **extra,
    )


def _seed(cfg, store, root_frame_id, project_id, filename, payload):
    """One artifact version whose live file and frozen snapshot are separate.

    They are two files in reality, and pointing both at one path makes the
    pinning assertions unable to fail.
    """
    versions = Path(cfg.data_dir) / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    version_id = f"v-{uuid.uuid4().hex[:12]}"
    snapshot = versions / f"{version_id}__{filename}"
    snapshot.write_bytes(payload)
    return store.record_cell_artifact(
        path=str(snapshot),
        filename=filename,
        content_type="text/csv",
        size_bytes=len(payload),
        checksum=hashlib.sha256(payload).hexdigest(),
        producing_cell_id=None,
        frame_id=root_frame_id,
        root_frame_id=root_frame_id,
        project_id=project_id,
        snapshot_path=str(snapshot),
    )


def _data_service(cfg, store, frame_id, workspace: Path):
    """The real Host data service -- the one thing that must not be faked here.

    Every defect below lives in what `materialise_artifact` refuses and when, so
    a stub that always succeeds would assert nothing.
    """
    from openai4s.host.data import HostDataService

    workspace.mkdir(parents=True, exist_ok=True)

    def _resolve(path, must_exist=False):
        target = (workspace / path).resolve()
        if must_exist and not target.exists():
            raise FileNotFoundError(target)
        return target

    return HostDataService(
        store=store, config=cfg, frame_id=lambda: frame_id, resolve_path=_resolve
    )


# ---------------------------------------------------------------------------
# the two refusals
# ---------------------------------------------------------------------------


def test_a_sibling_file_can_be_referenced_in_more_than_one_turn(tmp_path):
    """The second send used to fail on the copy the first send made."""
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    theirs = store.new_frame(kind="turn", project_id="p")
    mine = store.new_frame(kind="turn", project_id="p")
    seeded = _seed(cfg, store, theirs, "p", "shared.csv", b"col\n1\n")
    service = _data_service(cfg, store, mine, tmp_path / "ws")

    def _materialise(version_id, name):
        return service.materialise_artifact(
            {"version_id": version_id, "filename": name}
        )

    text = f"@shared.csv#{seeded['version_id']}"
    kwargs = dict(
        store=store, root_frame_id=mine, project_id="p", materialise=_materialise
    )
    first, first_problems = artifact_refs.resolve_message_refs(text, **kwargs)
    second, second_problems = artifact_refs.resolve_message_refs(text, **kwargs)

    assert first_problems == []
    assert second_problems == [], "the second turn refused a reference that worked"
    assert "col" in first and "col" in second

    # And it is the same copy, not a second one: a reference repeated across a
    # long conversation must not fill the session with duplicates of one file.
    local = store.list_artifacts({"root_frame_id": mine})
    assert len(local) == 1


def test_two_artifacts_that_share_a_name_are_both_referenceable(tmp_path):
    """A name is not an identity -- which is the whole point of pinning.

    This session has its own `shared.csv`. Referencing a sibling's file of the
    same name used to be refused outright, so the pinned reference could not
    deliver the version it named.
    """
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    theirs = store.new_frame(kind="turn", project_id="p")
    mine = store.new_frame(kind="turn", project_id="p")
    sibling = _seed(cfg, store, theirs, "p", "shared.csv", b"THEIR BYTES\n")

    workspace = tmp_path / "ws"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "shared.csv").write_bytes(b"MY OWN BYTES\n")
    service = _data_service(cfg, store, mine, workspace)

    resolved, problems = artifact_refs.resolve_message_refs(
        f"@shared.csv#{sibling['version_id']}",
        store=store,
        root_frame_id=mine,
        project_id="p",
        materialise=lambda version_id, name: service.materialise_artifact(
            {"version_id": version_id, "filename": name}
        ),
    )

    assert problems == []
    assert "THEIR BYTES" in resolved
    # The session's own file is untouched: disambiguating must not be a
    # euphemism for overwriting what the user already had.
    assert (workspace / "shared.csv").read_bytes() == b"MY OWN BYTES\n"


# ---------------------------------------------------------------------------
# the record
# ---------------------------------------------------------------------------


def test_a_resolved_reference_reports_the_six_fields_the_chip_needs(tmp_path):
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    theirs = store.new_frame(kind="turn", project_id="p")
    mine = store.new_frame(kind="turn", project_id="p")
    payload = b"a,b\n1,2\n"
    seeded = _seed(cfg, store, theirs, "p", "cohort.csv", payload)
    service = _data_service(cfg, store, mine, tmp_path / "ws")

    recorded: list[dict] = []
    resolved, problems = artifact_refs.resolve_message_refs(
        f"@cohort.csv#{seeded['version_id']}",
        store=store,
        root_frame_id=mine,
        project_id="p",
        materialise=lambda version_id, name: service.materialise_artifact(
            {"version_id": version_id, "filename": name}
        ),
        on_resolved=recorded.append,
    )

    assert problems == []
    assert len(recorded) == 1
    ref = recorded[0]
    # Exact, because this record is persisted and every reader depends on its
    # shape. `sent_bytes` joined the six: the docstring called `sha256` "the
    # bytes that were sent", which was false for any file over the inline
    # budget -- the fence read as the whole file and the digest asserted the
    # model had seen it. `truncated` is present only when it is true, so an
    # untruncated record keeps exactly this set.
    assert set(ref) == {
        "artifact_id",
        "version_id",
        "sha256",
        "display_name",
        "source_session",
        "materialized_target",
        "sent_bytes",
    }
    assert ref["sent_bytes"] == len(payload)
    assert "truncated" not in ref
    assert ref["display_name"] == "cohort.csv"
    assert ref["sha256"] == hashlib.sha256(payload).hexdigest()
    # The record names the session the reference came FROM and the version the
    # model actually read -- which is the local copy, not the token's version.
    assert ref["source_session"] == theirs
    assert ref["materialized_target"] == ref["version_id"]
    assert ref["version_id"] != seeded["version_id"]
    assert store.get_artifact(ref["artifact_id"])["root_frame_id"] == mine
    # ...and the prompt says so too, rather than citing a version this session
    # cannot resolve.
    assert ref["materialized_target"] in resolved


def test_a_reference_the_budget_dropped_is_not_recorded_as_sent(tmp_path, monkeypatch):
    """A record of a file the model never received is worse than no record."""
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    root = store.new_frame(kind="turn", project_id="p")
    monkeypatch.setattr(artifact_refs, "MAX_TOTAL_REF_BYTES", 32)
    seeded = _seed(cfg, store, root, "p", "big.csv", b"x" * 4096)

    recorded: list[dict] = []
    _resolved, problems = artifact_refs.resolve_message_refs(
        f"@big.csv#{seeded['version_id']}",
        store=store,
        root_frame_id=root,
        project_id="p",
        on_resolved=recorded.append,
    )

    assert [p["code"] for p in problems] == ["ref_budget_exhausted"]
    assert recorded == []


def test_a_chip_that_was_deleted_before_send_leaves_nothing_behind(tmp_path):
    """The composer is a plain textarea, so deleting the token is the deletion.

    Locked in rather than assumed: the moment anything materialises at insert
    time instead of at send, an abandoned chip starts leaving an unreferenced
    Artifact and a lineage edge in the session.
    """
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    theirs = store.new_frame(kind="turn", project_id="p")
    mine = store.new_frame(kind="turn", project_id="p")
    seeded = _seed(cfg, store, theirs, "p", "shared.csv", b"col\n1\n")
    service = _data_service(cfg, store, mine, tmp_path / "ws")

    calls: list[str] = []

    def _materialise(version_id, name):
        calls.append(version_id)
        return service.materialise_artifact(
            {"version_id": version_id, "filename": name}
        )

    _resolved, problems = artifact_refs.resolve_message_refs(
        "never mind, ignore that",  # the token was typed and then removed
        store=store,
        root_frame_id=mine,
        project_id="p",
        materialise=_materialise,
    )

    assert problems == []
    assert calls == []
    assert store.list_artifacts({"root_frame_id": mine}) == []
    assert store.lineage_edges_for(seeded["version_id"], "down") == []


# ---------------------------------------------------------------------------
# persistence, through the real send path and the real route
# ---------------------------------------------------------------------------


def _runner(monkeypatch, tmp_path):
    runner = gateway_mod.SessionRunner(_cfg(tmp_path, max_turns=1), _Hub())
    monkeypatch.setattr(
        gateway_mod, "build_dispatcher", lambda *a, **k: _StubDispatcher()
    )
    monkeypatch.setattr(runner, "_wire_delegation", lambda state: None)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(
        gateway_mod, "chat", lambda *a, **k: {"content": "Read it.", "usage": {}}
    )
    runner.skills = SimpleNamespace(system_context="", bootstrap_code="")
    return runner


class _StubDispatcher:
    """Only the control plane runs in these turns; no cell, no kernel."""

    def __init__(self) -> None:
        self.last_output = None
        self.active_env_bin = None
        self.active_r_env = None

    def __call__(self, method, args):
        del method, args
        return {"ok": True}


def test_the_send_path_persists_the_reference_it_actually_sent(monkeypatch, tmp_path):
    runner = _runner(monkeypatch, tmp_path)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    payload = b"gene,count\nTP53,7\n"
    seeded = _seed(runner.cfg, store, frame_id, "default", "counts.csv", payload)

    # The turn exhausts its one configured turn without a completion signal,
    # which is beside the point: the reference is resolved and stamped on the
    # user message before the loop runs at all, and that is what is under test.
    result = runner.run_message(
        frame_id, "default", f"summarise @counts.csv#{seeded['version_id']}"
    )
    assert result["frame_id"] == frame_id

    user = [m for m in store.list_messages(frame_id) if m["role"] == "user"][0]
    stored = json.loads(user["metadata"] or "{}")
    refs = stored.get("artifact_refs")
    assert refs, "the reference the turn sent was not persisted with the message"
    assert refs[0]["version_id"] == seeded["version_id"]
    assert refs[0]["sha256"] == hashlib.sha256(payload).hexdigest()
    assert refs[0]["display_name"] == "counts.csv"
    assert refs[0]["source_session"] == frame_id
    assert refs[0]["materialized_target"] is None


def test_reopening_a_session_gets_the_reference_back_from_the_route(
    monkeypatch, tmp_path
):
    """Over real HTTP: reopen reads this route and nothing else.

    A direct call to the projection would not notice the route dropping the
    field, and that is exactly what reopen depends on.
    """
    httpd, port = bound_gateway_server()
    runner = _runner(monkeypatch, tmp_path)
    runner.cfg.port = port
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    seeded = _seed(
        runner.cfg, store, frame_id, "default", "counts.csv", b"gene,count\n"
    )
    runner.run_message(
        frame_id, "default", f"look at @counts.csv#{seeded['version_id']}"
    )

    handler = gateway_mod.make_handler(runner.cfg, runner.hub, runner)
    httpd.RequestHandlerClass = handler
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = local_auth.load_or_mint(runner.cfg.data_dir)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            conn.request(
                "GET",
                f"/api/v1/frames/{frame_id}/messages",
                headers={local_auth.TOKEN_HEADER: token},
            )
            response = conn.getresponse()
            assert response.status == 200
            body = json.loads(response.read() or b"{}")
        finally:
            conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    user = [m for m in body["messages"] if m["role"] == "user"][0]
    assert user["artifact_refs"], "the route dropped the message's references"
    assert user["artifact_refs"][0]["version_id"] == seeded["version_id"]
    assert user["artifact_refs"][0]["display_name"] == "counts.csv"


# ---------------------------------------------------------------------------
# ART-16: the version travels beside the words, never inside them
# ---------------------------------------------------------------------------


def _capture_turn(monkeypatch, runner) -> tuple[list[list[dict]], list[tuple]]:
    """What the model was sent, and what the title summariser was asked."""
    prompts: list[list[dict]] = []
    titles: list[tuple] = []

    def _chat(messages, *args, **kwargs):
        del args, kwargs
        prompts.append([dict(m) for m in messages])
        return {"content": "Read it.", "usage": {}}

    monkeypatch.setattr(gateway_mod, "chat", _chat)
    monkeypatch.setattr(
        runner, "_spawn_title_summary", lambda *args, **kwargs: titles.append(args)
    )
    return prompts, titles


def _user_turn(prompts: list[list[dict]]) -> str:
    users = [m for m in prompts[0] if m.get("role") == "user"]
    content = users[-1]["content"]
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content)
    return str(content)


def test_a_structured_mention_reaches_the_model_and_stays_out_of_the_words(
    monkeypatch, tmp_path
):
    """The workbench sends `@name` plus `mentions`. The stored message and the
    session title are what the user typed; the model still reads the pinned
    version, and is told which one in the block it reads."""
    runner = _runner(monkeypatch, tmp_path)
    prompts, titles = _capture_turn(monkeypatch, runner)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    pinned = _seed(
        runner.cfg, store, frame_id, "default", "cohort.csv", b"patient,age\nP1,40\n"
    )
    # A newer version of the same file: an unpinned read would send this one.
    _seed(runner.cfg, store, frame_id, "default", "cohort.csv", b"NEWER BYTES\n")
    typed = "@cohort.csv 这个文件一共多少行、多少列？"

    runner.run_message(
        frame_id,
        "default",
        typed,
        mentions=[{"filename": "cohort.csv", "version_id": pinned["version_id"]}],
    )

    user = [m for m in store.list_messages(frame_id) if m["role"] == "user"][0]
    assert user["content"] == typed
    refs = json.loads(user["metadata"] or "{}")["artifact_refs"]
    assert [r["version_id"] for r in refs] == [pinned["version_id"]]
    # H-34: the instant title is the rule-made one, from the words typed.
    from openai4s.server.titles import heuristic_title

    assert (store.get_frame(frame_id) or {}).get("task_summary") == (
        heuristic_title(typed)
    )
    assert titles and "#v-" not in titles[0][1]

    seen = _user_turn(prompts)
    assert seen.startswith(typed)
    assert "P1,40" in seen and "NEWER BYTES" not in seen
    assert f"version {pinned['version_id']}" in seen


def test_a_text_form_message_still_pins_but_its_title_drops_the_hash(
    monkeypatch, tmp_path
):
    """A client that still writes `@name#v-<id>` keeps working, and the row
    keeps what it sent. Only what is derived for display loses the hash."""
    runner = _runner(monkeypatch, tmp_path)
    prompts, titles = _capture_turn(monkeypatch, runner)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    pinned = _seed(runner.cfg, store, frame_id, "default", "counts.csv", b"g,c\nA,1\n")
    sent = f"@counts.csv#{pinned['version_id']} how many rows?"

    runner.run_message(frame_id, "default", sent)

    user = [m for m in store.list_messages(frame_id) if m["role"] == "user"][0]
    assert user["content"] == sent
    # H-34: the instant title is the rule-made one (first sentence, no "?").
    assert (store.get_frame(frame_id) or {}).get(
        "task_summary"
    ) == "@counts.csv how many rows"
    assert "#v-" not in titles[0][1]
    assert "A,1" in _user_turn(prompts)


def _post_message(port: int, frame_id: str, token: str, body: dict) -> tuple:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        conn.request(
            "POST",
            f"/api/v1/frames/{frame_id}/message",
            body=json.dumps(body),
            headers={
                local_auth.TOKEN_HEADER: token,
                "Content-Type": "application/json",
            },
        )
        response = conn.getresponse()
        return response.status, json.loads(response.read() or b"{}")
    finally:
        conn.close()


@pytest.mark.stubbed_backend
def test_the_route_carries_mentions_and_refuses_a_malformed_list(monkeypatch, tmp_path):
    """Over real HTTP: the field the workbench posts reaches the resolver, and
    a malformed one is a 400 before any row is written -- not a pin dropped in
    silence while the user believes the version they picked was sent.

    `stubbed_backend`: the turn behind the 200 runs on a stubbed model and
    dispatcher, so its response must not be captured as the route's shape."""
    httpd, port = bound_gateway_server()
    runner = _runner(monkeypatch, tmp_path)
    prompts, _titles = _capture_turn(monkeypatch, runner)
    runner.cfg.port = port
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    pinned = _seed(
        runner.cfg, store, frame_id, "default", "counts.csv", b"gene,count\nTP53,7\n"
    )
    # The bare `@counts.csv` would read this one: only the pin tells them apart.
    _seed(runner.cfg, store, frame_id, "default", "counts.csv", b"NEWER BYTES\n")
    handler = gateway_mod.make_handler(runner.cfg, runner.hub, runner)
    httpd.RequestHandlerClass = handler
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = local_auth.load_or_mint(runner.cfg.data_dir)
    try:
        status, body = _post_message(
            port,
            frame_id,
            token,
            {
                "input_data": {"request": "@counts.csv rows?"},
                "mentions": [{"filename": "counts.csv", "version_id": "not-a-version"}],
            },
        )
        assert status == 400
        assert body.get("code") == "invalid_mentions"
        assert store.list_messages(frame_id) == []

        status, body = _post_message(
            port,
            frame_id,
            token,
            {
                "input_data": {"request": "@counts.csv rows?"},
                "mentions": [
                    {"filename": "counts.csv", "version_id": pinned["version_id"]}
                ],
            },
        )
        assert status == 200, body
    finally:
        httpd.shutdown()
        httpd.server_close()

    user = [m for m in store.list_messages(frame_id) if m["role"] == "user"][0]
    assert user["content"] == "@counts.csv rows?"
    refs = json.loads(user["metadata"] or "{}")["artifact_refs"]
    assert [r["version_id"] for r in refs] == [pinned["version_id"]]
    seen = _user_turn(prompts)
    assert "TP53,7" in seen and "NEWER BYTES" not in seen


def test_a_branch_projection_carries_the_reference_with_the_message(
    monkeypatch, tmp_path
):
    """Branching reads the same rows, so the record has to travel with them."""
    runner = _runner(monkeypatch, tmp_path)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    seeded = _seed(
        runner.cfg, store, frame_id, "default", "counts.csv", b"gene,count\n"
    )
    runner.run_message(
        frame_id, "default", f"look at @counts.csv#{seeded['version_id']}"
    )

    branch_id = store.active_session_branch(frame_id)
    rows = store.list_branch_message_boundaries(frame_id, branch_id=branch_id)
    user = [r for r in rows if r["role"] == "user"][0]
    assert json.loads(user["metadata"] or "{}")["artifact_refs"][0]["version_id"] == (
        seeded["version_id"]
    )


def test_metadata_is_merged_into_a_message_rather_than_replacing_it(tmp_path):
    """The blob is shared; an overwrite here would silently drop a co-tenant."""
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    frame_id = store.new_frame(kind="turn", project_id="p")
    message = store.add_message(
        root_frame_id=frame_id,
        role="user",
        content="hi",
        metadata={"kept": "yes"},
    )

    merged = store.update_message_metadata(
        message["message_id"], {"artifact_refs": [{"version_id": "v-1"}]}
    )
    assert merged["kept"] == "yes"
    assert merged["artifact_refs"][0]["version_id"] == "v-1"
    assert store.update_message_metadata("m-does-not-exist", {"x": 1}) is None


def test_a_reference_over_the_budget_says_it_was_cut(tmp_path):
    """Bounding the read fixed what the daemon allocated and nothing else.

    A file over `MAX_REF_BYTES` arrived as a fenced block that reads as the
    whole file, in a record whose `sha256` is the version's checksum -- so the
    durable answer to "what did the model read" asserted it had read all of it.
    That is a statement that is wrong rather than absent, which this repository
    treats as the worse failure.

    Two channels for the same fact, because they have different readers: an
    in-band marker inside the fence, which is what the model sees, and
    `sent_bytes`/`truncated` on the record, which is what a reopened session,
    an export and an audit see.
    """
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    mine = store.new_frame(kind="turn", project_id="p")
    payload = b"x" * (artifact_refs.MAX_REF_BYTES + 5_000)
    seeded = _seed(cfg, store, mine, "p", "big.csv", payload)

    recorded: list[dict] = []
    resolved, problems = artifact_refs.resolve_message_refs(
        f"@big.csv#{seeded['version_id']}",
        store=store,
        root_frame_id=mine,
        project_id="p",
        materialise=lambda version_id, name: None,
        on_resolved=recorded.append,
    )

    # Both readers told, and told the same thing. `_record` synthesises this
    # for either ref spelling in one place so the two cannot drift.
    assert [p["code"] for p in problems] == ["ref_truncated"]
    assert "200,000" in problems[0]["message"]
    assert "205,000" in problems[0]["message"]

    ref = recorded[0]
    assert ref["truncated"] is True
    assert ref["sent_bytes"] == 200_000
    assert ref["sent_bytes"] < len(payload)
    # The digest still names the version; the record no longer implies it names
    # what was sent.
    assert ref["sha256"] == hashlib.sha256(payload).hexdigest()

    assert "truncated" in resolved
    assert "Open the file in a cell" in resolved


def test_a_reference_at_exactly_the_budget_is_not_called_truncated(tmp_path):
    """The +1 probe is what tells "ended at the cap" from "there is more". A
    boundary reported as a cut is the same class of wrong answer, pointing the
    other way."""
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    mine = store.new_frame(kind="turn", project_id="p")
    payload = b"y" * artifact_refs.MAX_REF_BYTES
    seeded = _seed(cfg, store, mine, "p", "exact.csv", payload)

    recorded: list[dict] = []
    artifact_refs.resolve_message_refs(
        f"@exact.csv#{seeded['version_id']}",
        store=store,
        root_frame_id=mine,
        project_id="p",
        materialise=lambda version_id, name: None,
        on_resolved=recorded.append,
    )

    assert "truncated" not in recorded[0]
    assert recorded[0]["sent_bytes"] == len(payload)


def test_the_legacy_spelling_reports_the_cut_the_same_way(tmp_path):
    """The two spellings are two ways of writing one request.

    `_read_snapshot` has two production callers and this repository's signature
    defect is fixing one of them. A legacy `@name` that silently truncates
    while the pinned form says so is that defect with a user-visible tell.
    """
    cfg = _cfg(tmp_path)
    store = get_store(cfg.db_path)
    mine = store.new_frame(kind="turn", project_id="p")
    payload = b"z" * (artifact_refs.MAX_REF_BYTES + 1_234)
    _seed(cfg, store, mine, "p", "legacy.csv", payload)

    recorded: list[dict] = []
    resolved, problems = artifact_refs.resolve_message_refs(
        "look at @legacy.csv",
        store=store,
        root_frame_id=mine,
        project_id="p",
        materialise=lambda version_id, name: None,
        on_resolved=recorded.append,
    )

    assert [p["code"] for p in problems] == ["ref_truncated"]
    assert recorded[0]["truncated"] is True
    assert recorded[0]["sent_bytes"] == 200_000
    assert "truncated" in resolved


def test_the_turn_tells_the_user_its_reference_was_cut(monkeypatch, tmp_path):
    """The wiring, not the mechanism.

    `resolve_message_refs` returning a problem proves nothing about whether
    anyone is told: the gateway is what turns a problem list into the
    `artifact_ref_problems` event the composer renders, and it caps that list.
    """
    runner = _runner(monkeypatch, tmp_path)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    payload = b"w" * (artifact_refs.MAX_REF_BYTES + 7)
    seeded = _seed(runner.cfg, store, frame_id, "default", "wide.csv", payload)

    runner.run_message(
        frame_id, "default", f"summarise @wide.csv#{seeded['version_id']}"
    )

    cards = [e for e in runner.hub.events if e.get("type") == "artifact_ref_problems"]
    assert cards, "the turn resolved a partial reference and told nobody"
    codes = [p["code"] for card in cards for p in card["problems"]]
    assert "ref_truncated" in codes


def test_reopening_a_session_still_shows_the_reference_was_partial(
    monkeypatch, tmp_path
):
    """Over real HTTP, because the projection is an allowlist.

    A field the record carries and the route drops leaves reopen, branch and
    export asserting -- via a `sha256` that names the whole version -- that the
    model read a file it only saw the front of.
    """
    httpd, port = bound_gateway_server()
    runner = _runner(monkeypatch, tmp_path)
    runner.cfg.port = port
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    payload = b"q" * (artifact_refs.MAX_REF_BYTES + 99)
    seeded = _seed(runner.cfg, store, frame_id, "default", "big.csv", payload)
    runner.run_message(frame_id, "default", f"read @big.csv#{seeded['version_id']}")

    handler = gateway_mod.make_handler(runner.cfg, runner.hub, runner)
    httpd.RequestHandlerClass = handler
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = local_auth.load_or_mint(runner.cfg.data_dir)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            conn.request(
                "GET",
                f"/api/v1/frames/{frame_id}/messages",
                headers={local_auth.TOKEN_HEADER: token},
            )
            response = conn.getresponse()
            assert response.status == 200
            body = json.loads(response.read() or b"{}")
        finally:
            conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()

    user = [m for m in body["messages"] if m["role"] == "user"][0]
    ref = user["artifact_refs"][0]
    assert ref["truncated"] is True
    assert ref["sent_bytes"] == 200_000
    assert ref["sha256"] == hashlib.sha256(payload).hexdigest()


# ---------------------------------------------------------------------------
# M-10: the files a message was sent with
# ---------------------------------------------------------------------------

_COHORT = {"artifact_id": "a-0123456789ab", "name": "cohort.csv"}


def _get_messages(runner, frame_id: str) -> dict:
    """GET /frames/{id}/messages over real HTTP: reopen reads nothing else."""
    httpd, port = bound_gateway_server()
    runner.cfg.port = port
    httpd.RequestHandlerClass = gateway_mod.make_handler(runner.cfg, runner.hub, runner)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = local_auth.load_or_mint(runner.cfg.data_dir)
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
        try:
            conn.request(
                "GET",
                f"/api/v1/frames/{frame_id}/messages",
                headers={local_auth.TOKEN_HEADER: token},
            )
            response = conn.getresponse()
            assert response.status == 200
            return json.loads(response.read() or b"{}")
        finally:
            conn.close()
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_the_files_a_message_was_sent_with_come_back_after_a_reload(
    monkeypatch, tmp_path
):
    """The composer's chip went with the live bubble only: after a reload the
    message no longer said which uploads it had been sent with. The list is
    stored on the user row and both the reopen route and the live event carry
    it; a message sent without files gains no field."""
    runner = _runner(monkeypatch, tmp_path)
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    runner.run_message(frame_id, "default", "summarise this", attachments=[_COHORT])
    runner.run_message(frame_id, "default", "and now without files")

    body = _get_messages(runner, frame_id)

    users = [m for m in body["messages"] if m["role"] == "user"]
    assert users[0]["attachments"] == [_COHORT]
    assert "attachments" not in users[1]
    live = [e for e in runner.hub.events if e.get("type") == "user_message"]
    assert live[0]["attachments"] == [_COHORT]
    assert "attachments" not in live[1]


@pytest.mark.stubbed_backend
def test_the_route_keeps_only_ids_and_names_and_refuses_a_malformed_list(
    monkeypatch, tmp_path
):
    """Over real HTTP: the field the workbench posts reaches the stored row as
    `{artifact_id, name}` and nothing else, and a malformed list is a 400
    before any row is written.

    `stubbed_backend`: the turn behind the 200 runs on a stubbed model."""
    httpd, port = bound_gateway_server()
    runner = _runner(monkeypatch, tmp_path)
    runner.cfg.port = port
    store = runner.store
    frame_id = store.new_frame(kind="turn", project_id="default", status="ready")
    httpd.RequestHandlerClass = gateway_mod.make_handler(runner.cfg, runner.hub, runner)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    token = local_auth.load_or_mint(runner.cfg.data_dir)
    try:
        for bad in (
            "cohort.csv",
            [{"artifact_id": "../../etc", "name": "cohort.csv"}],
            [{"artifact_id": "a-1", "name": ""}],
            [{"artifact_id": "a-1", "name": "line\nbreak.csv"}],
            [_COHORT] * (artifact_refs.MAX_ATTACHMENTS + 1),
        ):
            status, body = _post_message(
                port,
                frame_id,
                token,
                {"input_data": {"request": "rows?"}, "attachments": bad},
            )
            assert status == 400, bad
            assert body.get("code") == "invalid_attachments"
        assert store.list_messages(frame_id) == []

        status, body = _post_message(
            port,
            frame_id,
            token,
            {
                "input_data": {"request": "rows?"},
                "attachments": [
                    {**_COHORT, "size": 3355, "path": "/elsewhere/cohort.csv"},
                    _COHORT,
                ],
            },
        )
        assert status == 200, body
    finally:
        httpd.shutdown()
        httpd.server_close()

    user = [m for m in store.list_messages(frame_id) if m["role"] == "user"][0]
    assert user["content"] == "rows?"
    assert json.loads(user["metadata"] or "{}")["attachments"] == [_COHORT]
