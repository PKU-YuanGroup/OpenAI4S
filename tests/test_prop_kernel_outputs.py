"""Property tests for what a Cell's output and a step's record keep, one per
fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring.

| bug class | property | fixes |
|-----------|----------|-------|
| a bounded output channel keeps more, or other, than the head it promises | `test_a_bounded_output_channel_keeps_the_head_whatever_the_chunking` | 1881eed3f, fd94a3355 |
| the fact that decided a step is cut from the Reviewer's bounded copy | `test_the_fact_that_decided_a_step_survives_the_reviewers_bounded_copy` | 0fdd1ca35, 1cd517c7b, 6944b1492, 51a700f7e, ef8c70c9b, 7beff1489, d060dbb51, a407b367a, d896b9c86 |
| a delegation answer prints as an unreadable dump or merges unlike outputs | `test_a_delegation_answer_prints_one_row_per_child_and_one_line_per_output_shape` | fcba7639d, 3be3f4432, 139430c56 |
| a cut text does not say where it was cut | `test_a_cut_text_says_exactly_where_it_was_cut`, `test_reading_on_ends_whatever_the_page_size` (a page size of 0 or less) | 06ebb4564, 85f06f30f |
"""

from __future__ import annotations

import codecs
import json
import re
import tempfile
import threading
from pathlib import Path
from unittest import mock

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import host_dispatch, webtools
from openai4s.host import fulltext
from openai4s.kernel import background as background_mod
from openai4s.kernel import sink_drain
from openai4s.sdk import delegation as sdk_delegation

# ---------------------------------------------------------------------------
# a bounded channel keeps the head, whatever the chunking
# ---------------------------------------------------------------------------


def _chunked(data, cuts):
    """``data`` split at the (sorted, de-duplicated) cut points."""
    points = sorted({min(len(data), c) for c in cuts})
    pieces, start = [], 0
    for point in points:
        pieces.append(data[start:point])
        start = point
    pieces.append(data[start:])
    return pieces


def _drain(cap, on_text):
    """A host sink drain without its fifo and thread: the absorbing half."""
    drain = sink_drain._StreamDrain.__new__(sink_drain._StreamDrain)
    drain.path = "<fifo>"
    drain.cap = cap
    drain.seen = 0
    drain._on_text = on_text
    drain._kept = bytearray()
    drain._decoder = codecs.getincrementaldecoder("utf-8")("replace")
    drain._stop = threading.Event()
    drain._lock = threading.Lock()
    drain._thread = threading.Thread(target=lambda: None)
    drain._thread.start()
    drain._thread.join()
    return drain


_bytes_streams = st.one_of(
    st.binary(max_size=40),
    st.text(max_size=20).map(lambda t: t.encode("utf-8")),
    st.sampled_from([b"\xc3\xa9" * 9, "中文输出".encode() * 3, b"a\xffb\xc3"]),
)


@given(
    channel=st.sampled_from(["r-sink", "background-peek"]),
    stream=_bytes_streams,
    cuts=st.lists(st.integers(min_value=0, max_value=40), max_size=6),
    cap=st.integers(min_value=0, max_value=30),
)
@example(channel="r-sink", stream=b"x" * 31, cuts=[], cap=30)
@example(channel="background-peek", stream=b"x" * 31, cuts=[7], cap=30)
def test_a_bounded_output_channel_keeps_the_head_whatever_the_chunking(
    channel, stream, cuts, cap
):
    """A capped output channel -- the host's drain of an R cell's sink, the
    background cell's peek buffer -- retains exactly the first `cap` units of
    what it was fed, says it cut exactly when more arrived, and does both the
    same way however the producer chunked its writes; the R sink's live text
    is the decoded head with no character split into two.

    Generalises: 1881eed3f, fd94a3355.
    """
    if channel == "r-sink":
        live: list[str] = []
        drain = _drain(cap, live.append)
        for piece in _chunked(stream, cuts):
            if piece:
                drain._absorb(piece)
        head = stream[:cap]
        assert bytes(drain._kept) == head
        assert (drain.seen, drain.retained, drain.dropped) == (
            len(stream),
            len(head),
            len(stream) - len(head),
        )
        decoder_tail = drain._decoder.decode(b"", final=True)
        assert "".join(live) + decoder_tail == head.decode("utf-8", "replace")
        finished = drain.finish(0.1)
        marker = sink_drain.truncation_marker(cap)
        expected = head.decode("utf-8", "replace") + (
            marker if len(stream) > cap else ""
        )
        assert finished == expected
        return

    text = stream.decode("utf-8", "replace")
    with mock.patch.object(background_mod, "MAX_PEEK_CHARS", cap):
        job = background_mod._BackgroundJob("exec-1", "print(1)")
        for piece in _chunked(text, cuts):
            job._on_chunk(piece)
        shown = job.stdout_so_far()
    marker = background_mod._TRUNCATION_MARKER
    if len(text) > cap:
        assert shown == text[:cap] + marker
    else:
        assert shown == text


# ---------------------------------------------------------------------------
# the fact that decided a step survives the Reviewer's bounded copy
# ---------------------------------------------------------------------------

#: What `review._bounded_packet` keeps of a step's stored output.
_REVIEW_HEAD = 1_600
_HOST_PATH = "/Users/someone/.openai4s/envs/py-hostonly"

_bulk = st.integers(min_value=0, max_value=60)
_names = st.text(
    alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")),
    min_size=1,
    max_size=12,
)


@st.composite
def _read_steps(draw):
    lines = draw(_bulk)
    result = {
        "path": "data/" + draw(_names) + ".csv",
        "content": "row,value\n" * lines * 20,
        "total_lines": lines,
    }
    if draw(st.booleans()):
        result.update(binary=True, size_bytes=draw(st.integers(0, 10**9)), content="")
        fact = "binary file"
    else:
        result.update(
            budget_truncated=True,
            scanned_bytes=draw(st.integers(0, 10**6)),
            size_bytes=draw(st.integers(0, 10**9)),
        )
        fact = "size budget"
    return ("read_file", "read", result, [fact])


@st.composite
def _file_steps(draw):
    rows = [
        {"path": f"src/{i}.py", "line": i, "text": "x" * 80}
        for i in range(draw(_bulk) * 3)
    ]
    result = {"matches": rows, "count": len(rows), "truncated": True}
    if draw(st.booleans()):
        searched = draw(st.integers(0, 4_999))
        result.update(files_searched=searched, files_seen=5_000)
        fact = f"from {searched:,} of 5,000 files searched"
    else:
        total = len(rows) + draw(st.integers(1, 9_999))
        result.update(total_count=total)
        fact = f"{len(rows):,} of {total:,} shown"
    return ("grep", "files", result, [fact])


@st.composite
def _fetch_steps(draw):
    document = "word " * draw(st.integers(0, 4_000))
    window = webtools.content_window(
        document,
        offset=draw(st.integers(0, 5_000)),
        max_chars=draw(st.integers(1, 12_000)),
    )
    result = {"url": "https://example.org/paper", **window}
    facts = [window["note"]] if window.get("note") else []
    return ("web_fetch", "fetch", result, facts)


@st.composite
def _fetch_many_steps(draw):
    levels = draw(
        st.lists(
            st.sampled_from(["full_text", "abstract", "page", "none"]), max_size=30
        )
    )
    rows = [
        {
            "doi": f"10.1000/{index}",
            "text_level": level,
            "title": "A long title " * 20,
            "chars": 0 if level == "none" else 90_000,
            "tried": ["europepmc", "unpaywall"] if level == "none" else [],
        }
        for index, level in enumerate(levels)
    ]
    blank = [row["doi"] for row in rows if row["text_level"] == "none"]
    facts = [f"{len(rows)} documents"] + blank[:8]
    return ("web_fetch_many", "fetch", {"results": rows}, facts)


@st.composite
def _search_steps(draw):
    rows = [
        {"title": f"hit {i}", "url": f"https://e.org/{i}", "snippet": "s" * 300}
        for i in range(draw(_bulk))
    ]
    note = draw(st.sampled_from([None, "only the first page of the hits"]))
    result = {"results": rows, "note": note}
    facts = [note] if note else []
    if draw(st.booleans()):
        result["next_cursor"] = "c2"
        facts.append('"more_results": true')
    return ("web_search", "search", result, facts)


@st.composite
def _delegate_steps(draw):
    statuses = draw(
        st.lists(
            st.sampled_from(["completed", "partial", "blocked", "failed"]), max_size=14
        )
    )
    children = [
        {
            "child_id": f"c{index}",
            "title": f"child-{index}",
            "task_status": status,
            "output": {"table": "v" * 400},
            "error": None if status == "completed" else f"why-{index}",
            "environment": {"python": _HOST_PATH + "/bin/python", "name": "py"},
            "artifact_refs": [
                {"filename": "fig.png", "durable_path": _HOST_PATH + "/fig.png"}
            ],
        }
        for index, status in enumerate(statuses)
    ]
    failed = [f"{c['title']}: " for c in children if c["task_status"] != "completed"]
    why = [c["error"] for c in children if c["task_status"] != "completed"]
    result = children[0] if len(children) == 1 and draw(st.booleans()) else children
    return ("delegate", "delegate", result, failed[:8] + why[:8])


@st.composite
def _question_steps(draw):
    answers, facts = [], []
    for i in range(1, draw(st.integers(1, 9)) + 1):
        question = f"Question {i}: " + "Which cut-off suits this cohort? " * draw(
            st.integers(0, 15)
        )
        answer = {"id": f"q{i}", "question": question, "choice": None, "text": None}
        if draw(st.booleans()):
            answer.update(choice=f"Option-{i}-" + draw(_names), decided_by="user")
            answer["text"] = draw(st.one_of(st.none(), _names))
            facts += [answer["choice"]] + ([answer["text"]] if answer["text"] else [])
        else:
            answer["decided_by"] = "agent"
            # Said either way: in one line of a note, or as the whole answer.
            facts.append(re.compile(rf"\bq{i}\b[^;{{}}]*agent"))
        answers.append(answer)
    return ("ask_user", "question", {"status": "answered", "answers": answers}, facts)


@st.composite
def _mcp_steps(draw):
    flag = draw(st.booleans())
    text = "API error 429: rate limit exceeded\n" if flag else "1380 activities\n"
    text += json.dumps({"trace": ["frame " * 20] * draw(st.integers(0, 40))})
    result = {
        "is_error": flag,
        "text": text,
        "raw": {"content": [{"type": "text", "text": text}], "isError": flag},
    }
    return ("mcp_call", "mcp", result, [f'"is_error": {json.dumps(flag)}'])


@st.composite
def _shell_steps(draw):
    status = draw(
        st.sampled_from(["completed", "timed_out", "launch_failed", "failed"])
    )
    exit_code = draw(st.sampled_from([0, 0, 1, 2, 137, -1]))
    stdout = "sample\tQC pass\n" * draw(st.integers(0, 300))
    error = f"Error in step {draw(st.integers(0, 999))}: {draw(_names)}"
    stderr = "Warning: built under R 4.3.2\n" * draw(st.integers(0, 30))
    stderr += error + "\n" if draw(st.booleans()) else ""
    claimed = draw(st.one_of(st.just(0), st.integers(10_000, 10**7)))
    created = [f"out/{draw(_names)}.tsv" for _ in range(draw(st.integers(0, 12)))]
    report = {
        "status": status,
        "exit_code": exit_code,
        "stdout": stdout,
        "stdout_seen_chars": claimed,
        "stderr": stderr,
        "workspace_diff": {"created": created},
    }
    facts = list(created[:8])
    if (status != "completed" or exit_code != 0) and error in stderr:
        facts.append(error)
    if claimed:
        # How much it printed, as a count in either spelling.
        facts.append(
            re.compile(
                rf"(?<![\d,]){claimed:,}(?![\d,])|(?<![\da-f]){claimed}(?![\da-f])"
            )
        )
    return ("bash", "shell", report, facts)


def _shell_step_output(report):
    """The card a ``host.bash`` command ends with, recorded the way the kernel
    reports it: authorised, attached to a step, consumed, then its result."""
    from openai4s.host.bash import BashAuthorizationService, command_digest

    ended = []
    with tempfile.TemporaryDirectory() as scratch:
        workspace = str(Path(scratch).resolve())
        service = BashAuthorizationService(
            workspace=lambda: workspace,
            frame_id=lambda: "frame-1",
            step_sink=lambda: ended.append,
            token_factory=lambda: "test-token-0123456789abcdef0123456789",
        )
        command = "Rscript de.R"
        proposal = {
            "command": command,
            "command_sha256": command_digest(command),
            "cwd": workspace,
            "workspace": workspace,
            "generation": "python:g-7",
            "challenge": "challenge-0123456789abcdef",
            "timeout": 30,
        }
        view = host_dispatch.step_view("authorize_bash", [proposal])
        capability = service.authorize(proposal)
        assert "token" in capability, capability
        assert service.attach_step(capability["token"], step_id="s-bash", view=view)
        binding = {
            key: capability[key]
            for key in ("token", "command_sha256", "cwd", "generation", "challenge")
        }
        assert service.consume(binding)["ok"] is True
        assert service.record_result({**binding, **report})["ok"] is True
    (end,) = ended
    return end["output"]


def _said(fact, head):
    return (
        fact.search(head) is not None if isinstance(fact, re.Pattern) else fact in head
    )


@given(
    step=st.one_of(
        _read_steps(),
        _file_steps(),
        _fetch_steps(),
        _fetch_many_steps(),
        _search_steps(),
        _delegate_steps(),
        _question_steps(),
        _mcp_steps(),
        _shell_steps(),
    )
)
def test_the_fact_that_decided_a_step_survives_the_reviewers_bounded_copy(step):
    """Whatever bulk a step returns, the fact that decides how to read it -- a
    binary or budget-cut read, the bound that stopped a file search, where a
    page was cut, which documents of a batch got no text, that a search was one
    page of the hits, which delegated children did not complete, every answer
    to a question and which were left to the agent, that a connector call
    errored, why a shell command failed, how much of its output was cut and
    which files it wrote -- sits in the first 1,600 characters of the stored
    output the Reviewer reads; and no host path of a child's environment or
    artifact store reaches the card at all.

    Generalises: 0fdd1ca35, 1cd517c7b, 6944b1492, 51a700f7e, ef8c70c9b, 7beff1489,
    d060dbb51, a407b367a, d896b9c86.
    """
    method, kind, result, facts = step
    if kind == "shell":
        output = _shell_step_output(result)
    else:
        output, _summary, _parts = host_dispatch._step_end_view(
            method, kind, result, True
        )
    stored = json.dumps(output, ensure_ascii=False, default=str)
    head = stored[:_REVIEW_HEAD]
    missing = [fact for fact in facts if not _said(fact, head)]
    assert not missing, (missing, head[:400])
    assert _HOST_PATH not in stored


# ---------------------------------------------------------------------------
# a delegation answer prints one row per child, one line per output shape
# ---------------------------------------------------------------------------

_keys = st.sampled_from(
    [f"k{i}" for i in range(16)] + ["Twentieth prime", "metrics", "x"]
)
_outputs = st.one_of(
    st.none(),
    st.text(max_size=20),
    st.dictionaries(
        _keys,
        st.one_of(st.integers(), st.dictionaries(_keys, st.integers(), max_size=3)),
        max_size=15,
    ),
)
_children = st.lists(
    st.one_of(
        st.fixed_dictionaries(
            {
                "child_id": st.text(min_size=1, max_size=6),
                "task_status": st.sampled_from(["completed", "partial", "failed"]),
                "output": _outputs,
            },
            optional={"title": st.text(max_size=30), "error": st.text(max_size=30)},
        ),
        st.integers(),
    ),
    max_size=8,
)


def _shape(output):
    """The keys an output holds, with those one level below: an empty dict
    adds none there, and neither does a scalar."""
    return tuple(
        (key, tuple(value) if isinstance(value, dict) else ())
        for key, value in output.items()
    )


_TWELVE = {f"k{i}": 1 for i in range(12)}


@given(children=_children)
@example(
    children=[
        {"child_id": "a", "task_status": "completed", "output": {**_TWELVE, "x": 1}},
        {
            "child_id": "b",
            "task_status": "completed",
            "output": {**_TWELVE, "metrics": 1},
        },
    ]
)
# The same keys at both levels, so one line; a key below one is another.
@example(
    children=[
        {"child_id": "a", "task_status": "completed", "output": {"x": 1}},
        {"child_id": "b", "task_status": "completed", "output": {"x": {}}},
        {"child_id": "c", "task_status": "completed", "output": {"x": {"k0": 1}}},
    ]
)
def test_a_delegation_answer_prints_one_row_per_child_and_one_line_per_output_shape(
    children,
):
    """A delegation answer stays the list and dicts it was (indexing, JSON,
    `.raw`), and prints as a table: one row per child envelope, and one
    "output keys" line per distinct set of output keys -- two outputs that
    differ anywhere in their keys, even past what a line can show, are never
    one line.

    Generalises: fcba7639d, 3be3f4432, 139430c56.
    """
    wrapped = sdk_delegation.wrap(children)
    assert json.dumps(wrapped) == json.dumps(children)
    assert wrapped.raw == children
    text = repr(wrapped)
    lines = text.splitlines()
    envelopes = [child for child in children if isinstance(child, dict)]
    assert lines[0].startswith(
        f"{len(envelopes)} sub-agent" + ("" if len(envelopes) == 1 else "s")
    )
    assert lines[1].startswith("name")
    assert lines[2 + len(envelopes)].startswith(("output keys", "(each row"))
    shapes = list(
        dict.fromkeys(
            _shape(child["output"])
            for child in envelopes
            if isinstance(child.get("output"), dict) and child["output"]
        )
    )
    keys_lines = [
        line
        for line in lines
        if line.startswith("output keys") and "more shapes" not in line
    ]
    assert len(keys_lines) == min(len(shapes), 4), text
    assert any("more shapes" in line for line in lines) == (len(shapes) > 4)
    texts = [line.split(": ", 1)[1] for line in keys_lines]
    for index, line_text in enumerate(texts):
        if line_text in texts[:index]:
            assert "differs from a line above" in line_text


# ---------------------------------------------------------------------------
# a cut text says exactly where it was cut
# ---------------------------------------------------------------------------

_CUT = re.compile(r"\[Text cut here: ([\d,]+) of ([\d,]+) characters returned")


@given(
    document=st.text(max_size=300),
    max_chars=st.integers(min_value=1, max_value=120),
    first_offset=st.integers(min_value=-5, max_value=400),
    arrived_cut=st.booleans(),
)
@example(document="x" * 50, max_chars=20, first_offset=0, arrived_cut=False)
def test_a_cut_text_says_exactly_where_it_was_cut(
    document, max_chars, first_offset, arrived_cut
):
    """A text handed back shorter than the document says so with the numbers
    that are true of it: reading on from the `next_offset` a fetched page names
    returns the rest with nothing lost or repeated, and a full text cut to
    `max_chars` ends with a sentence naming exactly the characters returned
    and the document's length.

    Generalises: 06ebb4564, 85f06f30f.
    """
    start = min(max(0, first_offset), len(document))
    collected, offset, calls = [], first_offset, 0
    while True:
        window = webtools.content_window(document, offset=offset, max_chars=max_chars)
        assert window["total_chars"] == len(document)
        assert len(window["content"]) <= max_chars
        collected.append(window["content"])
        calls += 1
        if not window["truncated"]:
            assert "next_offset" not in window
            break
        assert (
            f"truncated at {window['next_offset']} of {len(document)}" in window["note"]
        )
        assert window["next_offset"] > max(0, offset if isinstance(offset, int) else 0)
        offset = window["next_offset"]
        assert calls <= len(document) + 1
    assert "".join(collected) == document[start:]

    row = {"text": document, "text_level": "full_text"}
    if arrived_cut:
        row.update(truncated=True, total_chars=len(document) + 7)
    finished = fulltext._finish(row, [], False, max_chars)
    total = len(document) + (7 if arrived_cut else 0)
    returned = document[:max_chars]
    if len(returned) < total:
        assert finished["text"].startswith(returned)
        said = finished["text"][len(returned) :]
        match = _CUT.match(said.lstrip("\n"))
        assert match is not None, said
        assert int(match.group(1).replace(",", "")) == len(returned)
        assert int(match.group(2).replace(",", "")) == total
        assert ("cover only this part" in said) == arrived_cut
        assert finished["returned_chars"] == len(returned)
        assert finished["total_chars"] == total
    else:
        assert finished["text"] == document


@given(
    document=st.text(min_size=1, max_size=60),
    max_chars=st.integers(min_value=-5, max_value=0),
    first_offset=st.integers(min_value=-5, max_value=70),
)
@example(document="abc", max_chars=0, first_offset=0)
def test_reading_on_ends_whatever_the_page_size(document, max_chars, first_offset):
    """A page size of 0 or less reads one character a page rather than
    none: each `next_offset` moves on, so reading on from it ends with the
    whole rest of the document, instead of naming the same offset forever."""

    start = min(max(0, first_offset), len(document))
    collected, offset = [], first_offset
    for _ in range(len(document) + 1):
        window = webtools.content_window(document, offset=offset, max_chars=max_chars)
        collected.append(window["content"])
        if not window["truncated"]:
            break
        assert len(window["content"]) == 1
        assert window["next_offset"] == max(0, offset) + 1
        offset = window["next_offset"]
    else:
        raise AssertionError(f"still truncated after {len(document) + 1} pages")
    assert "".join(collected) == document[start:]
