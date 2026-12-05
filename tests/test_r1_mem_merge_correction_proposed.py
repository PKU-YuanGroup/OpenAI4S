"""R1-MEM: a correction the extractor files as a merge reaches the person.

H-41 lets the capture's extractor answer "merge into mK" for an item that
"restates, refines or corrects" an existing memory. A merge into a confirmed
memory changes nothing, so when a person said "we use hg38 now" in chat and a
confirmed memory said hg19, the extractor merged the correction into it and
no proposal reached anyone: the stale genome build stayed in every prompt.

A merge whose text corrects the memory it names -- a different value (a
token with a digit), a negation added or dropped, or, between two lines alike
enough to be one memory, a different content word -- is now a proposal to
replace that memory: pending, in that memory's scope and category, with
``replaces`` (the old memory's id and text) in the ``memory_proposed`` event
and the review queue, so it can be shown as old -> new. Keep confirms it and
takes the old memory out of effect undoably (``forgotten``, restorable).
A merge that only restates the memory still changes nothing.
"""

from __future__ import annotations

import json

import pytest

from openai4s import memory_prefs
from openai4s.server.memory_capture import MemoryAutoCapture, corrects
from tests.test_h40_memory_capture_pending import _api, _system_prompt


@pytest.fixture(autouse=True)
def capture_on(monkeypatch):
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)


def _merge_reply(text, into="m1"):
    item = {
        "text": text,
        "lifetime": "durable",
        "category": "project",
        "scope": "project",
        "action": "merge",
        "into": into,
    }

    def model(messages, llm_cfg, **kwargs):
        return {"content": json.dumps([item]), "usage": {}}

    return model


def _project(store):
    store.create_project(name="alpha", description="", context="")
    return {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]


def test_a_spoken_correction_is_proposed_as_a_replacement(tmp_path):
    runner, call = _api(tmp_path)
    store = runner.store
    alpha = _project(store)
    old = store.add_memory(
        content="The reference genome is hg19.", block="project", project_id=alpha
    )
    events = []
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_merge_reply("We use hg38 now."),
        broadcast=lambda root, event: events.append(event),
    )

    saved = service.capture(
        "frame-1", alpha, "We use hg38 now, please redo the alignment.", object()
    )
    service.announce("frame-1", saved)

    replaces = {
        "memory_id": old["memory_id"],
        "content": "The reference genome is hg19.",
    }
    assert [(row["content"], row["status"]) for row in saved] == [
        ("We use hg38 now.", "pending")
    ]
    assert saved[0]["project_id"] == alpha and saved[0]["block"] == "project"
    (event,) = events
    assert event["memories"][0]["replaces"] == replaces

    queue = call("GET", f"/memory/pending?project_id={alpha}")["body"]
    assert [(row["content"], row["replaces"]) for row in queue["pending"]] == [
        ("We use hg38 now.", replaces)
    ]
    # Until a person decides, the old memory stays in effect.
    assert "hg19" in _system_prompt(runner, alpha)

    kept = call(
        "POST", f"/memory/{saved[0]['memory_id']}/confirm?project_id={alpha}", {}
    )
    assert kept["code"] == 200
    assert kept["body"]["status"] == "confirmed"
    assert kept["body"]["replaced"] == replaces
    assert [m["content"] for m in store.list_memories(alpha)] == ["We use hg38 now."]
    prompt = _system_prompt(runner, alpha)
    assert "hg38" in prompt and "hg19" not in prompt

    # The old memory is out of effect, not gone: the person can put it back.
    back = call("POST", f"/memory/{old['memory_id']}/restore?project_id={alpha}", {})
    assert back["code"] == 200 and back["body"]["status"] == "confirmed"


def test_a_dismissed_replacement_leaves_the_memory_and_is_not_proposed_again(
    tmp_path,
):
    runner, call = _api(tmp_path)
    store = runner.store
    alpha = _project(store)
    store.add_memory(content="Plates are 384-well.", block="project", project_id=alpha)
    service = MemoryAutoCapture(
        store=lambda: store, chat_call=_merge_reply("Plates are 96-well.")
    )
    (proposal,) = service.capture("frame-1", alpha, "The plates are 96-well.", object())

    gone = call(
        "POST", f"/memory/{proposal['memory_id']}/dismiss?project_id={alpha}", {}
    )
    assert gone["code"] == 200
    assert [m["content"] for m in store.list_memories(alpha)] == [
        "Plates are 384-well."
    ]
    assert service.capture("frame-2", alpha, "The plates are 96-well.", object()) == []


def test_a_second_session_saying_the_same_correction_joins_the_proposal(tmp_path):
    runner, _call = _api(tmp_path)
    store = runner.store
    alpha = _project(store)
    store.add_memory(content="Plates are 384-well.", block="project", project_id=alpha)
    first = MemoryAutoCapture(
        store=lambda: store, chat_call=_merge_reply("Plates are 96-well.")
    )
    (proposal,) = first.capture("frame-1", alpha, "The plates are 96-well.", object())
    # The second extractor sees the proposal as m1 (newest first) and the
    # memory as m2, and merges into the memory again.
    second = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_merge_reply("We use 96-well plates.", into="m2"),
    )

    (joined,) = second.capture("frame-2", alpha, "We use 96-well plates.", object())

    assert joined["memory_id"] == proposal["memory_id"]
    queue = store.memories.review(alpha)["pending"]
    assert [(row["memory_id"], row["sessions"]) for row in queue] == [
        (proposal["memory_id"], 2)
    ]


def test_a_merge_that_only_restates_still_changes_nothing(tmp_path):
    runner, _call = _api(tmp_path)
    store = runner.store
    alpha = _project(store)
    store.add_memory(
        content="Figures are exported at 300 dpi.", block="project", project_id=alpha
    )
    service = MemoryAutoCapture(
        store=lambda: store,
        chat_call=_merge_reply("Figures should be exported at 300 dpi."),
    )

    assert (
        service.capture("frame-1", alpha, "Export at 300 dpi as usual.", object()) == []
    )
    assert store.memories.review(alpha) == {"pending": [], "held": []}
    assert [m["content"] for m in store.list_memories(alpha)] == [
        "Figures are exported at 300 dpi."
    ]


def test_a_revert_and_its_undo_keep_what_the_proposal_replaces(tmp_path):
    from openai4s.server.session_domain import SessionDomainService
    from openai4s.store import Store

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = Store(tmp_path / "openai4s.db")
    store.create_project(name="Science", project_id="science")
    root = store.new_frame(project_id="science", kind="turn", status="ready")
    domain = SessionDomainService(
        store, data_dir=tmp_path, workspace=lambda _root, _branch: workspace
    )
    old = store.add_memory(content="Plates are 384-well.", project_id="science")
    first = domain.create_checkpoint(root, reason="first")
    service = MemoryAutoCapture(
        store=lambda: store, chat_call=_merge_reply("Plates are 96-well.")
    )
    (proposal,) = service.capture(root, "science", "The plates are 96-well.", object())

    reverted = domain.revert_apply(root, target_checkpoint_id=first["checkpoint_id"])
    assert store.memories.review("science")["pending"] == []
    domain.revert_undo(
        root, revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"]
    )

    (back,) = store.memories.review("science")["pending"]
    assert back["memory_id"] == proposal["memory_id"]
    assert back["replaces"] == {
        "memory_id": old["memory_id"],
        "content": "Plates are 384-well.",
    }
    store.close()


@pytest.mark.parametrize(
    "old, new",
    [
        ("The reference genome is hg19.", "We use hg38 now."),
        ("Use a significance threshold of p < 0.05", "Significance is p < 0.01"),
        ("Plots should use a log scale", "Plots should not use a log scale"),
        (
            "Figure axis labels should be in English",
            "Figure axis labels should be in Chinese",
        ),
        ("图表的坐标轴标签用英文", "图表的坐标轴标签用中文"),
        ("参考基因组是 hg19", "现在用 hg38"),
    ],
)
def test_a_correction_is_told_from_the_memory_it_corrects(old, new):
    assert corrects(new, old)


@pytest.mark.parametrize(
    "old, new",
    [
        ("Figures are exported at 300 dpi.", "Figures should be exported at 300 dpi."),
        ("Prefers answers in Chinese", "The user wants replies in Chinese"),
        ("Do not install packages", "Never install new packages"),
        ("Plates are 384-well.", "We use 384-well plates in this project."),
        ("回答用中文", "用户希望用中文回答"),
    ],
)
def test_a_restatement_is_not_a_correction(old, new):
    assert not corrects(new, old)
