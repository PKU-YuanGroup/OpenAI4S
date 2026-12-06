"""Property tests for what the Reviewer is shown, and what memory hands back.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a turn's steps lost from the review packet without a count | ``test_every_step_of_the_turn_is_shown_or_counted`` | ae4b136b9, 620a96a68 |
| a session's Cells lost or stripped from the review packet | ``test_every_cell_of_the_session_is_indexed_and_cited_ones_shown_first`` | 6dcef6e4a, 9eaf83402, 896863304 |
| a re-check finding still open reported closed | ``test_a_recheck_never_closes_a_finding_reported_open`` | 46d3b211f |
| remembered context unbounded, clipped or dropped silently | ``test_remembered_context_is_bounded_whole_and_accounted`` | 1842d85c6 |
| a memory search that needs every word, or finds filler | ``test_memory_search_finds_any_word_and_never_filler`` | 0192a9518, 46b595511 |
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import LLMConfig
from openai4s.memory_budget import search_tokens, select_with_rows
from openai4s.review import (
    MAX_PACKET_STEPS,
    _bounded_packet,
    _title_key,
    review_evidence,
)
from openai4s.storage.memories import MAX_SEARCH_RESULTS, MemoryRepository

_LIMIT = 60_000
_SETTLED = {"done", "completed"}

# --- tool steps -------------------------------------------------------------

_STEP_KINDS = ["web_fetch", "bash", "read_text_file", "ask_user"]
_STATUSES = ["done", "done", "completed", "error", "refused", "warning", "cancelled"]


@st.composite
def _steps(draw: Any) -> list[dict]:
    kinds = draw(
        st.lists(
            st.tuples(
                st.sampled_from([*_STEP_KINDS, "background_job", "host_calls"]),
                st.sampled_from(_STATUSES),
            ),
            max_size=40,
        )
    )
    return [
        {
            "kind": kind,
            "title": f"step {number}",
            "status": status,
            "summary": "s",
            "input": {"n": number},
            "output": "o",
        }
        for number, (kind, status) in enumerate(kinds)
    ]


def _titles(steps: list[dict]) -> list[str]:
    return [step["title"] for step in steps]


@given(steps=_steps(), not_read=st.integers(0, 5))
@example(
    steps=[
        {"kind": "web_fetch", "title": f"step {n}", "status": status, "output": "o"}
        for n, status in enumerate(["error"] + ["done"] * 39)
    ],
    not_read=0,
).via("ae4b136b9")
@example(
    steps=[{"kind": "host_calls", "title": "step 0", "status": "done"}]
    + [
        {"kind": "bash", "title": f"step {n}", "status": "done", "output": "o"}
        for n in range(1, 30)
    ],
    not_read=0,
).via("620a96a68")
def test_every_step_of_the_turn_is_shown_or_counted(steps, not_read):
    """Every recorded step reaches the Reviewer, in full or in the count.

    For any turn's steps, the packet shows up to ten ordinary steps -- every
    one that did not end done before any that did, newest first, in the
    turn's order -- beside the latest background jobs and unrecorded Host
    calls, and counts every ordinary step it leaves out, by kind and status,
    together with the steps that were never read.

    Generalises: ae4b136b9, 620a96a68.
    """

    packet = _bounded_packet({"tool_evidence": steps, "tool_steps_not_read": not_read})
    assert len(packet) <= _LIMIT
    shown = json.loads(packet)["tool_evidence"]
    ordinary = [s for s in steps if s["kind"] not in ("background_job", "host_calls")]
    jobs = [s for s in steps if s["kind"] == "background_job"][-8:]
    calls = [s for s in steps if s["kind"] == "host_calls"][-16:]
    shown_ordinary = [
        s for s in shown if s["kind"] not in ("background_job", "host_calls")
    ]

    unsettled = [s for s in ordinary if s["status"] not in _SETTLED]
    must = unsettled[-MAX_PACKET_STEPS:]
    assert len(shown_ordinary) == min(len(ordinary), MAX_PACKET_STEPS)
    assert set(_titles(must)) <= set(_titles(shown_ordinary))
    order = {title: n for n, title in enumerate(_titles(ordinary))}
    assert _titles(shown_ordinary) == sorted(_titles(shown_ordinary), key=order.get)
    assert _titles(shown)[len(shown_ordinary) :] == _titles(jobs) + _titles(calls)

    left = len(ordinary) - len(shown_ordinary)
    omitted = json.loads(packet).get("tool_evidence_omitted")
    if left or not_read:
        assert omitted["steps_left_out"] == left + not_read
        assert omitted["not_read"] == not_read
        assert sum(row["count"] for row in omitted["by_kind_and_status"]) == left
    else:
        assert omitted is None


# --- Cells ------------------------------------------------------------------


@st.composite
def _session(draw: Any) -> tuple[list[dict], list[int]]:
    """A session's Cell record (earlier turns first) and the Cells cited."""

    # A long session too, whose bare index lines overflow their half of the
    # budget, so the oldest uncited Cells are grouped into ranges.
    total = draw(st.one_of(st.integers(0, 40), st.integers(700, 900)))
    earlier = draw(st.integers(0, total))
    sizes = [0, 40, 2_000, 9_000] if total <= 40 else [0, 40]
    cells = []
    for number in range(1, total + 1):
        size = draw(st.sampled_from(sizes))
        cell: dict[str, Any] = {
            "cell_index": number,
            "turn": "earlier" if number <= earlier else "this",
            "status": draw(st.sampled_from(["ok", "error"])),
            "source": f"print({number})",
            "stdout": (f"line {number}\n" * (size // 8 + 1))[:size],
        }
        wall = draw(st.one_of(st.none(), st.floats(0, 1e4), st.just(-1.0)))
        if wall is not None:
            cell["wall_s"] = wall
        cells.append(cell)
    cited = draw(st.lists(st.integers(1, max(1, total)), max_size=4, unique=True))
    return cells, [n for n in cited if n <= total]


def _expanded(index: list[dict]) -> list[int]:
    numbers: list[int] = []
    for entry in index:
        if "cells" in entry:
            first, last = (int(part) for part in entry["cells"].split("-"))
            assert last - first + 1 == entry["count"]
            numbers.extend(range(first, last + 1))
        else:
            numbers.append(entry["cell"])
    return numbers


def _wall(cell: dict) -> float | None:
    value = cell.get("wall_s")
    return round(float(value), 2) if value is not None and value >= 0 else None


@given(session=_session())
@example(
    session=(
        [
            {
                "cell_index": n,
                "turn": "earlier" if n <= 17 else "this",
                "status": "ok",
                "stdout": "row\n" * 2_000,
                "wall_s": 6.04,
            }
            for n in range(1, 21)
        ],
        [2],
    )
).via("9eaf83402")
def test_every_cell_of_the_session_is_indexed_and_cited_ones_shown_first(session):
    """Every Cell of the session is indexed; cited Cells get detail first.

    For any session record and any Cells the answer cites, the packet stays
    within its limit; its index lists every Cell once and in order (only the
    oldest uncited earlier-turn Cells may share a range line), each with its
    measured duration; its overview counts them by turn; and no uncited Cell
    gets detail while a cited one goes without, each detail with its duration.

    Generalises: 6dcef6e4a, 9eaf83402, 896863304.
    """

    cells, cited = session
    answer = "Results: " + ", ".join(f"cell {n}" for n in cited)
    packet = _bounded_packet({"final_answer": answer, "execution": cells})
    assert len(packet) <= _LIMIT
    bounded = json.loads(packet)
    index, detail = bounded["execution_index"], bounded["execution"]
    overview = bounded["execution_overview"]

    assert _expanded(index) == [cell["cell_index"] for cell in cells]
    earlier = sum(1 for cell in cells if cell["turn"] == "earlier")
    assert (overview["cells_total"], overview["earlier_turn_cells"]) == (
        len(cells),
        earlier,
    )
    by_number = {cell["cell_index"]: cell for cell in cells}
    singles = {entry["cell"]: entry for entry in index if "cell" in entry}
    for number, cell in by_number.items():
        if number in cited or cell["turn"] == "this":
            assert number in singles
        if number in singles:
            assert singles[number].get("wall_s") == _wall(cell)

    detailed = {item["cell_index"] for item in detail}
    if detailed - set(cited):
        assert set(cited) <= detailed
    for item in detail:
        assert item.get("wall_s") == _wall(by_number[item["cell_index"]])


# --- a re-check of handed-back findings --------------------------------------

_WORDS = ["N", "is", "not", "stated", "the", "dose", "unit", "missing", "axis", "label"]


@st.composite
def _recheck(draw: Any) -> tuple[list[dict], list[tuple[int, str]]]:
    """Handed-back findings, and how the Reviewer reports each still open."""

    numbers = sorted(draw(st.sets(st.integers(1, 20), min_size=1, max_size=5)))
    findings = []
    for position, number in enumerate(numbers):
        words = draw(st.lists(st.sampled_from(_WORDS), min_size=1, max_size=3))
        # Distinct titles: a title two findings share names neither.
        title = " ".join([*words, "in", f"table{position}"])
        findings.append({"id": number, "title": title, "outcome": "fixed"})
    ways = draw(
        st.lists(
            st.sampled_from(["closed", "own", "misnumbered", "unnumbered"]),
            min_size=len(findings),
            max_size=len(findings),
        )
    )
    return findings, list(zip(numbers, ways))


def _respell(title: str, data: Any) -> str:
    """The title as a Reviewer copying it may write it: case and spacing."""

    words = title.split()
    if data is not None and data.draw(st.booleans()):
        words = [word.upper() for word in words]
    spacer = "  " if data is None else data.draw(st.sampled_from([" ", "  ", "\t"]))
    return spacer.join(words)


@pytest.mark.stubbed_backend
@given(case=_recheck(), data=st.data())
@example(
    case=(
        [
            {"id": 1, "title": "dose unit missing", "outcome": "fixed"},
            {"id": 3, "title": "N is not stated", "outcome": "fixed"},
        ],
        [(1, "closed"), (3, "misnumbered")],
    ),
    data=None,
).via("46d3b211f")
def test_a_recheck_never_closes_a_finding_reported_open(case, data):
    """A handed-back finding the Reviewer reports still open stays open.

    For any findings handed back (numbered with gaps, titles distinct) and a
    re-check answer that reports some still open -- under their own number,
    under a number it was not given while copying the title in any case and
    spacing, or with no number -- every one reported open is in the verdict
    under its own number, and the verdict is ``pass`` only when none is.

    Generalises: 46d3b211f.
    """

    findings, ways = case
    numbers = [number for number, _way in ways]
    title_of = {item["id"]: item["title"] for item in findings}
    unused = [n for n in range(1, 30) if n not in numbers]
    issues = []
    for position, (number, way) in enumerate(ways):
        if way == "closed":
            continue
        issue: dict[str, Any] = {
            "title": title_of[number],
            "detail": "still not fixed",
            "evidence": "the table",
        }
        if way == "own":
            issue["finding"] = number
        elif way == "misnumbered":
            issue["finding"] = unused[position]
            issue["title"] = _respell(title_of[number], data)
        issues.append(issue)
    answer = {"verdict": "issues" if issues else "pass", "issues": issues}

    def chat_call(messages, cfg, **kwargs):
        return {"content": json.dumps(answer), "usage": {}}

    cfg = LLMConfig(
        provider="chatgpt", api_key="k", base_url="https://x.invalid", model="m"
    )
    verdict = review_evidence(
        {"recheck": findings, "final_answer": "fixed"}, cfg, chat_call=chat_call
    )

    still_open = sorted(n for n, way in ways if way in ("own", "misnumbered"))
    reported = sorted(i["finding"] for i in verdict["issues"] if "finding" in i)
    assert reported == still_open
    assert (verdict["verdict"] == "pass") == (not issues)


# --- remembered context -----------------------------------------------------

_DAY = 86_400_000
_NOW = 400 * 365 * _DAY


@st.composite
def _memories(draw: Any) -> list[Any]:
    rows: list[Any] = []
    for _ in range(draw(st.integers(0, 30))):
        size = draw(st.sampled_from([0, 3, 200, 1_999, 2_000, 2_001, 5_000]))
        text = (" " if size == 0 else "") + "m" * size
        if draw(st.booleans()):
            rows.append(text)
            continue
        age_days = draw(st.sampled_from([None, 1, 364, 366, 1_000]))
        row: dict[str, Any] = {"content": text}
        if age_days is not None:
            row["updated_at"] = _NOW - age_days * _DAY
        rows.append(row)
    return rows


@given(
    memories=_memories(),
    max_items=st.integers(0, 20),
    max_chars=st.sampled_from([50, 2_000]),
    max_total=st.sampled_from([100, 4_000, 16_000]),
)
@example(
    memories=["p" * 10_000] * 60, max_items=50, max_chars=2_000, max_total=16_000
).via("1842d85c6")
def test_remembered_context_is_bounded_whole_and_accounted(
    memories, max_items, max_chars, max_total
):
    """Remembered context is bounded, never clipped, and every drop reported.

    For any memories (newest first) and any budgets, what is injected holds
    at most ``max_items`` memories, none longer than ``max_chars``, at most
    ``max_total`` characters in all, none past retention; each is a whole
    memory, in the given order; and every non-blank memory is either
    injected or reported dropped, exactly once.

    Generalises: 1842d85c6.
    """

    rows, texts, dropped = select_with_rows(
        memories,
        max_items=max_items,
        max_chars=max_chars,
        max_total=max_total,
        now_ms=_NOW,
    )

    def text_of(memory: Any) -> str:
        return str(
            memory.get("content") if isinstance(memory, dict) else memory
        ).strip()

    assert len(texts) <= max_items
    assert all(len(text) <= max_chars for text in texts)
    assert sum(len(text) for text in texts) <= max_total
    assert texts == [text_of(row) for row in rows]
    positions = [next(i for i, m in enumerate(memories) if m is row) for row in rows]
    assert positions == sorted(positions)
    for row in rows:
        if isinstance(row, dict) and row.get("updated_at"):
            assert _NOW - row["updated_at"] <= 365 * _DAY
    non_blank = [m for m in memories if text_of(m)]
    assert len(rows) + len(dropped) == len(non_blank)


# --- memory search ------------------------------------------------------------

_TOPICS = [
    "reference",
    "genome",
    "GRCh38",
    "hg38",
    "DESeq2",
    "threshold",
    "batch",
    "normalization",
    "参考基因组",
    "显著性阈值",
    "样本",
    "内参",
]
_FILLER_EN = ["the", "of", "and", "is", "for", "with", "this"]
_FILLER_ZH = ["的", "了", "是", "在", "这个", "可以", "和"]


class _Memories(MemoryRepository):
    """The repository's search over given rows, without a database."""

    def __init__(self, rows: list[dict]) -> None:
        super().__init__(None, None, clock_ms=lambda: _NOW)  # type: ignore[arg-type]
        self._rows = rows

    def resolve(self, project_id):  # type: ignore[override]
        return {"memories": self._rows}


@st.composite
def _texts(draw: Any) -> list[str]:
    return [
        " ".join(
            draw(
                st.lists(st.sampled_from(_TOPICS + _FILLER_EN), min_size=1, max_size=6)
            )
        )
        for _ in range(draw(st.integers(1, MAX_SEARCH_RESULTS)))
    ]


@given(
    texts=_texts(),
    query=st.lists(
        st.sampled_from(_TOPICS + ["build", "assembly"]), min_size=1, max_size=4
    ),
    more=st.lists(st.sampled_from(_TOPICS + ["build"]), max_size=3),
    filler=st.lists(st.sampled_from(_FILLER_EN + _FILLER_ZH), min_size=1, max_size=4),
)
@example(
    texts=["The reference genome for this project is GRCh38 (hg38)"],
    query=["reference", "genome", "build"],
    more=[],
    filler=["的"],
).via("0192a9518")
@example(
    texts=["样本 的 内参"], query=["样本"], more=[], filler=["的", "了", "是", "在"]
).via("46b595511")
def test_memory_search_finds_any_word_and_never_filler(texts, query, more, filler):
    """A memory holding any word of the query is found; filler finds nothing.

    For any memories (no more than one search returns) and any query, every
    memory sharing a search word with the query is returned, adding words to
    a query never loses a memory it found, and a query made only of English
    or Chinese function words returns nothing.

    Generalises: 0192a9518, 46b595511.
    """

    rows = [
        {"id": str(n), "content": text, "updated_at": _NOW}
        for n, text in enumerate(texts)
    ]
    repository = _Memories(rows)

    def found(words: list[str]) -> set[str]:
        return {row["id"] for row in repository.search("default", " ".join(words))}

    wanted = search_tokens(" ".join(query))
    sharing = {
        row["id"]
        for row in rows
        if wanted & search_tokens(f"{row['content']} ", stored=True)
    }
    assert sharing <= found(query)
    assert found(query) <= found(query + more)
    assert found(filler) == set()
