"""Property tests for the automatic memory capture and the slots it competes for.

The capture runs after a turn: it may spend one model call reading the
person's message and what the task found, and it proposes memories for a
person to keep. Each property drives the real ``MemoryAutoCapture`` (or
``project_facts.save``, or the memory repository) against a real store, with
the extractor model replaced by a stub that answers a fixed JSON reply; the
stub never reaches an HTTP route, and ``stubbed_backend`` says so all the same.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A one-line question spent a capture call | ``test_a_one_line_question_spends_no_capture_call`` | 71fad67a7 |
| A session's capture read the same finding again every turn | ``test_a_sessions_capture_reads_each_finding_once`` | 36167520e |
| A fact said again in another session did not count there, or was reworded | ``test_a_proposal_said_again_counts_the_session_and_keeps_the_agents_words`` | e7c3caade, 7a53dc14a, dfe577250 |
| A profile claim was proposed after one session, or from a package only checked for | ``test_a_profile_claim_waits_for_a_second_session_and_a_checked_tool_is_none`` | 807d74d88 |
| Every capture went to the global tier as a preference | ``test_only_a_statement_about_the_person_leaves_the_project`` | 1dff07a5a |
| Near-duplicate items of one reply became two rows | ``test_near_duplicates_in_one_reply_leave_one_row_per_fact`` | 3626f7432 |
| Proposals took the slots of kept memories; dismissals pushed a forgotten one out | ``test_proposals_never_take_a_kept_memorys_slot_and_a_forgotten_one_comes_back`` | f45428097, aa8919e70 |
"""

from __future__ import annotations

import itertools
import json
import re
import unittest.mock
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import memory_prefs
from openai4s.server import project_facts
from openai4s.server.memory_capture import MIN_MESSAGE_CHARS, MemoryAutoCapture
from openai4s.storage import memories as memories_mod
from openai4s.storage.memories import GLOBAL_SCOPE, MemoryLimitError
from openai4s.store import Store

pytestmark = pytest.mark.stubbed_backend

#: One store per test, shared by its examples; each example names its own
#: project and sessions, so no example reads another's rows.
_STATE: dict[str, Any] = {}
_IDS = itertools.count()
#: Every capture call lands on a new day, so the daily allowance never runs out.
_DAYS = itertools.count(1)


@pytest.fixture(autouse=True)
def _store(monkeypatch, tmp_path) -> Iterator[None]:
    monkeypatch.delenv(memory_prefs.AUTO_ENV, raising=False)
    store = Store(tmp_path / "openai4s.db")
    _STATE["store"] = store
    yield
    _STATE.clear()
    store.close()


def _db() -> Store:
    return _STATE["store"]


class _Extractor:
    """The capture's model: records each prompt, answers ``reply(prompt)``."""

    def __init__(self, reply: Callable[[str], str] = lambda prompt: "[]") -> None:
        self.reply = reply
        self.prompts: list[str] = []

    def __call__(self, messages, llm_cfg, **kwargs):
        prompt = str(messages[-1]["content"])
        self.prompts.append(prompt)
        return {"content": self.reply(prompt), "usage": {}}


def _capture(model: _Extractor) -> MemoryAutoCapture:
    return MemoryAutoCapture(
        store=_db,
        chat_call=model,
        clock=lambda: next(_DAYS) * 86_400.0 + 43_200.0,
    )


def _key(text: str) -> str:
    return " ".join(str(text).split()).casefold()


def _rows(scope: str) -> list[dict]:
    return _db().memories.candidates([scope])


def _items(*items: dict) -> str:
    return json.dumps(
        [{"lifetime": "durable", "action": "add", **item} for item in items]
    )


# --- a one-line question -----------------------------------------------------

_EN_QUESTIONS = (
    "Which {noun} does {thing} use?",
    "What {noun} is used in {thing}?",
    "How many {noun} are there in {thing}?",
    "Where does {thing} keep its {noun}?",
    "Is {thing} using the {noun} from last week?",
)
_EN_NOUNS = (
    "normalisation",
    "reference genome",
    "cutoff for adjusted p-values",
    "batch correction",
    "colour palette",
)
_EN_THINGS = (
    "the counts table in this project",
    "the qPCR analysis",
    "sample_sheet.csv",
    "the clustering step",
)
_ZH_QUESTIONS = (
    "{thing}用的是哪种{noun}？",
    "{thing}里的{noun}是多少？",
    "{thing}的{noun}在哪里呢",
    "{thing}是不是已经做过{noun}了？",
)
_ZH_NOUNS = ("标准化方法", "参考基因组", "批次校正", "显著性阈值")
_ZH_THINGS = (
    "这个项目里那张基因计数表",
    "上次那批定量PCR实验的数据",
    "单细胞测序数据的聚类分析结果",
)


@st.composite
def _question(draw) -> tuple[str, str]:
    """A one-line question and a statement of a standing rule on the same topic."""

    if draw(st.booleans()):
        noun, thing = draw(st.sampled_from(_EN_NOUNS)), draw(
            st.sampled_from(_EN_THINGS)
        )
        question = draw(st.sampled_from(_EN_QUESTIONS)).format(noun=noun, thing=thing)
        return question, f"From now on, report the {noun} for {thing}."
    noun, thing = draw(st.sampled_from(_ZH_NOUNS)), draw(st.sampled_from(_ZH_THINGS))
    question = draw(st.sampled_from(_ZH_QUESTIONS)).format(noun=noun, thing=thing)
    return question, f"以后{thing}都要报告{noun}。"


@given(pair=_question())
@example(
    pair=(
        "Which normalisation does the counts table in this project use?",
        "From now on, report the normalisation for the counts table in this project.",
    )
)
@example(
    pair=(
        "这个项目里那张基因计数表用的是哪种标准化方法？",
        "以后这个项目里那张基因计数表都要报告标准化方法。",
    )
)
def test_a_one_line_question_spends_no_capture_call(pair):
    """A message that is one line asking for information costs no capture call,
    in English or Chinese, while a standing rule on the same topic still does.

    Generalises: 71fad67a7
    """

    question, statement = pair
    # Long enough to be read on length alone: only the asking stops it.
    assert len(question) >= MIN_MESSAGE_CHARS, question
    n = next(_IDS)
    model = _Extractor()
    capture = _capture(model)
    assert capture.capture(f"q{n}", f"p{n}", question, object()) == []
    assert model.prompts == [], question
    capture.capture(f"s{n}", f"p{n}", statement, object())
    assert len(model.prompts) == 1, statement


# --- each finding once --------------------------------------------------------

_FINDINGS = (
    "DESeq2 is not installed in this R environment; edgeR was used instead.",
    "The cluster blocks outbound HTTPS to the NCBI FTP mirror.",
    "Plate 3 has two empty wells, B7 and C2.",
    "The counts table is genes by samples, raw integers.",
    "Seurat 5 renamed the default assay layers.",
    "The export route that works is File, Export, CSV.",
    "Two samples share a barcode in the sample sheet.",
    "matplotlib has no CJK font here; labels fall back to boxes.",
)


def _restyled(line: str, style: str) -> str:
    if style == "upper":
        return line.upper()
    if style == "spaced":
        return "  ".join(line.split()) + "  "
    return line


@given(
    first=st.lists(st.sampled_from(_FINDINGS), min_size=1, max_size=4, unique=True),
    later=st.lists(st.sampled_from(_FINDINGS), max_size=3, unique=True),
    style=st.sampled_from(("same", "upper", "spaced")),
    order=st.randoms(use_true_random=False),
)
@example(first=[_FINDINGS[0]], later=[], style="same", order=None)
def test_a_sessions_capture_reads_each_finding_once(first, later, style, order):
    """Within one session the capture reads each finding of the task once,
    however it is respaced or recased: a turn that repeats only known findings
    makes no call, and a call reads only the lines new to the session -- while
    another session reads them all.

    Generalises: 36167520e
    """

    new = [line for line in later if line not in first]
    again = [_restyled(line, style) for line in first]
    if order is not None:
        order.shuffle(again)
    findings = "\n".join(again + new)
    n = next(_IDS)
    model = _Extractor()
    capture = _capture(model)
    capture.capture(f"a{n}", f"p{n}", "", object(), findings="\n".join(first))
    assert len(model.prompts) == 1
    capture.capture(f"a{n}", f"p{n}", "", object(), findings=findings)
    if not new:
        assert len(model.prompts) == 1, "a turn with no new finding made a call"
    else:
        assert len(model.prompts) == 2
        read = _key(model.prompts[1])
        assert [line for line in first if _key(line) in read] == []
        assert all(_key(line) in read for line in new)
    # Another session has read none of them.
    capture.capture(f"b{n}", f"p{n}", "", object(), findings=findings)
    read = _key(model.prompts[-1])
    assert all(_key(line) in read for line in first + new)


# --- a proposal said again ----------------------------------------------------

_FACTS = (
    "The qPCR plates use GAPDH as the reference gene.",
    "Samples from batch two were sequenced on a different flow cell.",
    "The cycler exports one sheet per plate.",
    "Cell counts are normalised to ten thousand reads per cell.",
)


def _completion(*facts: str) -> dict:
    """A submitted completion record naming ``facts`` as its project facts."""

    return {
        "output": {"summary": "Done.", "project_facts": list(facts)},
        "completion_bullets": [],
    }


def _alias(prompt: str, content: str) -> str:
    for alias, text in re.findall(r"^(m\d+): (.*)$", prompt, flags=re.M):
        if text == content:
            return alias
    raise AssertionError(f"{content!r} not listed to the extractor:\n{prompt}")


@given(
    fact=st.sampled_from(_FACTS),
    origin=st.sampled_from(("agent", "auto")),
    via=st.sampled_from(("completion", "skip", "merge")),
    punctuated=st.booleans(),
)
@example(fact=_FACTS[0], origin="auto", via="skip", punctuated=False)
@example(fact=_FACTS[0], origin="agent", via="merge", punctuated=True)
@example(fact=_FACTS[0], origin="agent", via="completion", punctuated=False)
def test_a_proposal_said_again_counts_the_session_and_keeps_the_agents_words(
    fact, origin, via, punctuated
):
    """A still-proposed fact said again in another session -- by a completion's
    ``project_facts``, or by the extractor as a skip or a merge into it -- stays
    one row and gains that session as evidence; a skip, a completion, and any
    merge into a fact the agent proposed keep its words.

    Generalises: e7c3caade, 7a53dc14a, dfe577250
    """

    store = _db()
    n = next(_IDS)
    project = f"lab{n}"
    store.create_project(name=project, project_id=project)
    first, second = (
        store.new_frame(project_id=project, kind="turn", status="ready")
        for _ in range(2)
    )
    if origin == "agent":
        (row,) = project_facts.save(store, first, _completion(fact))
    else:
        row = store.memories.add(
            content=fact,
            block="fact",
            project_id=project,
            source="auto",
            status="pending",
            evidence=[first],
        )
    said = fact.rstrip(".") + "!" if punctuated else fact
    if via == "completion":
        project_facts.save(store, second, _completion(said))
    else:
        model = _Extractor(
            lambda prompt: _items(
                {
                    "text": said,
                    "category": "fact",
                    "scope": "project",
                    "action": via,
                    "into": _alias(prompt, fact),
                }
            )
        )
        _capture(model).capture(
            second, project, "Re-run the qPCR analysis on the second plate.", object()
        )
        assert len(model.prompts) == 1
    (after,) = _rows(project)
    assert after["memory_id"] == row["memory_id"]
    assert after["status"] == "pending"
    assert after["evidence"] == [first, second]
    if origin == "agent" or via != "merge":
        assert after["content"] == fact


# --- a claim about the person -------------------------------------------------

_CLAIMS = (
    "Works on single-cell RNA-seq in a neuroscience lab.",
    "Is a structural biologist who reads cryo-EM maps.",
    "Runs plant field trials across three seasons.",
)
_PACKAGES = ("DESeq2", "limma", "Seurat", "edgeR", "scanpy")
_MESSAGE = "Analyse the second qPCR plate and label the figures in English."


@given(
    claim=st.sampled_from(_CLAIMS),
    sessions=st.lists(st.sampled_from("abc"), min_size=1, max_size=4),
    package=st.sampled_from(_PACKAGES),
)
@example(claim=_CLAIMS[0], sessions=["a"], package="DESeq2")
@example(claim=_CLAIMS[0], sessions=["a", "a", "b"], package="limma")
def test_a_profile_claim_waits_for_a_second_session_and_a_checked_tool_is_none(
    claim, sessions, package
):
    """A claim about who the person is stays held, put to nobody, until a
    second different session says it too, when it is proposed; and a habit
    resting on a package the message only checked for is never kept.

    Generalises: 807d74d88
    """

    store = _db()
    store.memories.clear(GLOBAL_SCOPE)
    n = next(_IDS)
    reply = _items({"text": claim, "category": "user", "scope": "person"})
    capture = _capture(_Extractor(lambda prompt: reply))
    seen: list[str] = []
    for session in sessions:
        frame = f"f{n}{session}"
        capture.capture(frame, f"p{n}", _MESSAGE, object())
        seen = list(dict.fromkeys([*seen, frame]))
        (row,) = [r for r in _rows(GLOBAL_SCOPE) if r["content"] == claim]
        assert row["evidence"] == seen
        assert row["status"] == ("held" if len(seen) < 2 else "pending"), seen

    store.memories.clear(GLOBAL_SCOPE)
    habit = f"Habitually uses {package} for differential expression."
    probe = _capture(
        _Extractor(
            lambda prompt: _items(
                {"text": habit, "category": "user", "scope": "person"}
            )
        )
    )
    probe.capture(
        f"g{n}",
        f"p{n}",
        f"Check whether {package} is installed in this environment.",
        object(),
    )
    assert _rows(GLOBAL_SCOPE) == []


# --- where a capture goes -----------------------------------------------------

_STATEMENTS = (
    "Wants figure labels in English.",
    "The plate layout puts controls in column twelve.",
    "Prefers violin plots to box plots.",
    "Reads go through adapter trimming before alignment.",
    "Uses a false discovery rate of five percent.",
    "The qPCR runs use three technical replicates.",
)
_CATEGORY_LABELS = (
    "user",
    "preference",
    "project",
    "fact",
    "Preference",
    "habit",
    "",
    None,
)
_SCOPE_LABELS = ("person", "project", "Person ", "team", "", None)


@given(
    items=st.lists(
        st.tuples(
            st.sampled_from(_STATEMENTS),
            st.sampled_from(_CATEGORY_LABELS),
            st.sampled_from(_SCOPE_LABELS),
        ),
        min_size=1,
        max_size=3,
        unique_by=lambda item: item[0],
    )
)
@example(items=[(_STATEMENTS[1], "fact", "project")])
@example(items=[(_STATEMENTS[0], "preference", "person")])
def test_only_a_statement_about_the_person_leaves_the_project(items):
    """A capture is stored in the session's project under a real category; it
    goes to the global tier only when it is a statement about the person (a
    ``user`` or ``preference`` item said to be about the person).

    Generalises: 1dff07a5a
    """

    store = _db()
    store.memories.clear(GLOBAL_SCOPE)
    n = next(_IDS)
    project = f"p{n}"
    reply = _items(
        *(
            {"text": text, "category": category, "scope": scope}
            for text, category, scope in items
        )
    )
    saved = _capture(_Extractor(lambda prompt: reply)).capture(
        f"s{n}", project, _MESSAGE, object()
    )
    assert len(saved) == len(items)
    about = {
        text: (
            str(scope or "").strip().casefold() == "person"
            and str(category or "").strip().casefold()
            in ("user", "preference", "habit", "")
        )
        for text, category, scope in items
    }
    for row in saved:
        assert row["block"] in ("user", "preference", "project", "fact"), row
        if row["project_id"] == GLOBAL_SCOPE:
            assert about[row["content"]], row
            assert row["block"] in ("user", "preference"), row
        else:
            assert row["project_id"] == project, row
            assert not about[row["content"]], row
            assert row["block"] in ("project", "fact"), row


# --- near-duplicates in one reply ---------------------------------------------


def _variant(fact: str, style: int) -> str:
    body = fact.rstrip(".")
    return (fact, body, body + "!", body + ";", body.replace(" ", "-", 1))[style]


@given(
    chosen=st.lists(
        st.tuples(st.sampled_from(_FACTS), st.integers(0, 4)), min_size=1, max_size=3
    ),
    seeded=st.booleans(),
)
@example(chosen=[(_FACTS[0], 0), (_FACTS[0], 1)], seeded=False)
@example(chosen=[(_FACTS[1], 2), (_FACTS[2], 0)], seeded=True)
def test_near_duplicates_in_one_reply_leave_one_row_per_fact(chosen, seeded):
    """Items of one extractor reply that say the same fact in near-identical
    words -- or repeat a fact already proposed -- leave one row per fact.

    Generalises: 3626f7432
    """

    store = _db()
    n = next(_IDS)
    project = f"p{n}"
    if seeded:
        store.memories.add(
            content=chosen[0][0],
            block="fact",
            project_id=project,
            source="auto",
            status="pending",
            evidence=[f"old{n}"],
        )
    reply = _items(
        *(
            {"text": _variant(fact, style), "category": "fact", "scope": "project"}
            for fact, style in chosen
        )
    )
    _capture(_Extractor(lambda prompt: reply)).capture(
        f"s{n}", project, _MESSAGE, object()
    )
    facts = {fact for fact, _style in chosen}
    rows = _rows(project)
    assert len(rows) == len(facts), [row["content"] for row in rows]


# --- the slots ------------------------------------------------------------------

_LIMIT = 3
_OPS = ("keep", "propose", "confirm", "dismiss", "forget", "restore")


def _attempt(
    call: Callable[..., Any], *args: Any, **kwargs: Any
) -> tuple[str | None, Any]:
    """``(None, result)``, or ``(code, None)`` for a refused write."""

    try:
        return None, call(*args, **kwargs)
    except MemoryLimitError as exc:
        return exc.code, None


@given(ops=st.lists(st.sampled_from(_OPS), min_size=1, max_size=14))
@example(ops=["propose", "propose", "propose", "keep"])
@example(ops=["keep", "propose", "confirm"])
@example(
    ops=[
        "keep",
        "forget",
        "propose",
        "dismiss",
        "propose",
        "dismiss",
        "propose",
        "dismiss",
        "restore",
    ]
)
def test_proposals_never_take_a_kept_memorys_slot_and_a_forgotten_one_comes_back(ops):
    """A memory kept on purpose -- written, confirmed or restored -- is refused
    only when the memories in effect already fill the scope: proposals never
    take its slot, and a forgotten memory can be put back however many
    proposals were dismissed after it.

    Generalises: f45428097, aa8919e70
    """

    repo = _db().memories
    scope = f"slots{next(_IDS)}"
    kept: list[str] = []
    proposed: list[str] = []
    forgotten: list[str] = []
    with unittest.mock.patch.multiple(
        memories_mod,
        MAX_MEMORIES_PER_SCOPE=_LIMIT,
        MAX_STORED_PER_SCOPE=2 * _LIMIT,
        DISMISSED_KEEP=2,
    ):
        for step, op in enumerate(ops):
            full = None if len(kept) < _LIMIT else "memory_scope_full"
            if op == "keep":
                code, row = _attempt(
                    repo.add, content=f"kept {step}", project_id=scope, source="user"
                )
                assert code == full, (ops, step)
                if row is not None:
                    kept.append(row["memory_id"])
            elif op == "propose":
                code, row = _attempt(
                    repo.add,
                    content=f"proposed {step}",
                    project_id=scope,
                    source="auto",
                    status="pending",
                )
                crowded = len(kept) + len(proposed) >= _LIMIT
                assert code == ("memory_scope_full" if crowded else None), (ops, step)
                if row is not None:
                    proposed.append(row["memory_id"])
            elif op == "confirm" and proposed:
                code, _row = _attempt(repo.set_status, proposed[0], scope, "confirmed")
                assert code == full, (ops, step)
                if code is None:
                    kept.append(proposed.pop(0))
            elif op == "dismiss" and proposed:
                code, _row = _attempt(repo.set_status, proposed[0], scope, "dismissed")
                assert code is None, (ops, step)
                proposed.pop(0)
            elif op == "forget" and kept:
                code, _row = _attempt(repo.forget, kept[0], scope)
                assert code is None, (ops, step)
                forgotten.append(kept.pop(0))
            elif op == "restore" and forgotten:
                code, _row = _attempt(repo.restore, forgotten[-1], scope)
                assert code == full, (ops, step)
                if code is None:
                    kept.append(forgotten.pop())
