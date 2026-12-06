"""Property tests for the text a turn puts in front of the person and the model.

The live stream, the line after a Cell, the files a message references and
the seed a plan starts its run with are all text the server composes. Each
property states one rule a class of past fixes broke.

| Bug class | Property | Fixes |
| --- | --- | --- |
| Rows that are separate on reload ran together on the live stream | ``test_each_row_a_turn_stores_streams_as_its_own_paragraph`` | 301e80bca |
| The line after a bookkeeping Cell quoted its return value, an interpreter path included | ``test_a_bookkeeping_cell_is_narrated_without_its_return_value`` | 0572bc9cf |
| Referenced files together overran the prompt, or a cut file read as the whole file | ``test_referenced_files_stay_within_the_budget_and_every_cut_is_named`` | a13acce2c, b2c815a50 |
| A plan seed was written in another language than the plan, or read as the person's words | ``test_a_plan_seed_speaks_the_plans_language_and_reads_as_composed`` | c44d6abab, 5f281c5ae |
"""

from __future__ import annotations

import hashlib
import re
import shutil
import tempfile
import uuid
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.actions import CodeCell
from openai4s.agent.events import (
    ActionRouted,
    OutcomeProduced,
    ReplyReceived,
    TextDelta,
    TurnStarted,
)
from openai4s.agent.models import ExecutionOutcome, ModelReply
from openai4s.agent.runtime import format_observation
from openai4s.config import Config, LLMConfig
from openai4s.server import artifact_refs
from openai4s.server.agent_run import WebEventSink
from openai4s.server.completions import outcome_narration, response_language
from openai4s.server.message_origin import (
    PLAN_EXECUTION,
    PLAN_RESUME,
    composed_kind,
    person_text,
)
from openai4s.server.plans import PlanService, normalize_plan
from openai4s.store import get_store

# ---------------------------------------------------------------------------
# The live stream
# ---------------------------------------------------------------------------

_SENTENCES = (
    "I will load the plate reads",
    "The fit converged",
    "数据已经读入",
    "Next I check the controls:",
    "- one bullet",
    "**bold claim**",
)
_ENDINGS = ("", ".", ".\n", ".\n\n", "  ", "\n", ":\n- a\n- b")
_FENCE = "```python\nprint('cell')\n```\n"


@st.composite
def _turn(draw: st.DrawFn, index: int) -> tuple[str, list[int], bool]:
    """One reply: its text, where the stream cuts it, and whether it runs a Cell."""

    sentences = draw(st.lists(st.sampled_from(_SENTENCES), max_size=3))
    prose = (
        f"Turn {index}: " + " ".join(sentences) + draw(st.sampled_from(_ENDINGS))
        if sentences or draw(st.booleans())
        else ""
    )
    acts = draw(st.booleans())
    text = prose + ("\n" + _FENCE if acts and prose else _FENCE if acts else "")
    cuts = sorted(draw(st.lists(st.integers(0, max(len(text), 1)), max_size=4)))
    return text, cuts, acts


@st.composite
def _turns(draw: st.DrawFn) -> list[tuple[str, list[int], bool]]:
    count = draw(st.integers(1, 4))
    return [draw(_turn(index)) for index in range(count)]


@given(_turns(), st.sampled_from(("en", "zh")))
@example(
    [
        ("Turn 0: I will load the plate reads", [], False),
        ("Turn 1: The fit converged", [], False),
    ],
    "en",
)
@example([("Turn 0: The fit converged", [10], True)], "en")
def test_each_row_a_turn_stores_streams_as_its_own_paragraph(
    turns: list[tuple[str, list[int], bool]], language: str
) -> None:
    """Concatenated as a client appends them, the text chunks of a run show
    every row the turn stores -- the model's prose and each status line --
    with a blank line before the next one, never run on into it.

    Generalises: 301e80bca
    """
    sent: list[dict] = []
    visible: list[dict] = []
    sink = WebEventSink(
        send=sent.append,
        root_frame_id="frame-prop",
        assistant_visible=visible,
        add_usage=lambda usage: None,
        language=language,
    )
    for turn, (text, cuts, acts) in enumerate(turns):
        sink.emit(TurnStarted(turn=turn))
        start = 0
        for cut in [*cuts, len(text)]:
            if cut > start:
                sink.emit(TextDelta(text=text[start:cut], turn=turn))
                start = cut
        sink.emit(ReplyReceived(reply=ModelReply(content=text), turn=turn))
        if acts:
            cell = CodeCell("python", "print('cell')")
            sink.emit(ActionRouted(action=cell, turn=turn))
            observation = format_observation(
                {"stdout": "cell\n", "stderr": "", "error": None, "cwd": None}
            )
            sink.emit(
                OutcomeProduced(
                    outcome=ExecutionOutcome(observation=observation), turn=turn
                )
            )

    stream = "".join(
        str(event.get("chunk") or "")
        for event in sent
        if event.get("type") == "text_chunk" and event.get("block_type") == "text"
    )
    rows = [str(row["text"]) for row in visible]
    at = 0
    for index, row in enumerate(rows):
        found = stream.find(row, at)
        assert found >= 0, f"row {index} {row!r} is not on the stream {stream!r}"
        if index:
            between = stream[at:found]
            assert re.search(r"\n[ \t]*\n", between), (
                f"row {index - 1} ran into row {index}: "
                f"{stream[max(0, at - 30) : found + 30]!r}"
            )
        at = found + len(row)


# ---------------------------------------------------------------------------
# The line after a bookkeeping Cell
# ---------------------------------------------------------------------------

#: This machine's paths, as a bookkeeping call's result carries them.
_PATHS = (
    "/Users/alice/.openai4s/envs/sci/bin/python3",
    "/home/bob/miniconda3/envs/x/bin/python",
    "C:\\Users\\carol\\AppData\\Local\\python.exe",
    "/private/var/folders/ab/T/tmp1/out.csv",
    "/opt/openai4s/data/agent-workspaces/root1/fig 1.png",
)
_CALLS = (
    "host.todo_write([{'content': 'fit', 'status': 'completed'}])",
    "host.todo_read()",
    "host.plan_update('s1', 'completed')",
    "host.plan_read()",
    "host.env.list()",
    "host.env.list_dependencies()",
    "host.env.use('sci')",
    "host.env.create(packages=['numpy'])",
    "host.save_artifact('out.csv')",
)


@st.composite
def _bookkeeping_cell(draw: st.DrawFn) -> tuple[str, str]:
    """A Cell made only of bookkeeping calls, and the result it echoed."""

    calls = draw(st.lists(st.sampled_from(_CALLS), min_size=1, max_size=3))
    statements = []
    for index, call in enumerate(calls):
        form = draw(st.sampled_from(("bare", "print", "held")))
        if form == "held":
            statements.append(f"r{index} = {call}")
            statements.append(f"r{index}")
        elif form == "print":
            statements.append(f"print({call})")
        else:
            statements.append(call)
    path = draw(st.sampled_from(_PATHS))
    other = draw(st.sampled_from(_PATHS))
    result: dict[str, Any] = {
        "ok": draw(st.booleans()),
        "interpreter": path,
        "path": other,
        "env": {"name": draw(st.sampled_from(("sci", path))), "python": path},
        "environments": [{"name": "sci", "prefix": other}],
        "log": f"Using Python at {path}\n + numpy==1.26.4\n",
        "installed": draw(st.sampled_from((["numpy"], [path], []))),
        "failed": draw(st.sampled_from(([], [other]))),
        "filename": draw(st.sampled_from(("out.csv", other, "../out.csv"))),
        "todos": [{"content": path, "status": "completed"}],
    }
    keys = draw(
        st.lists(st.sampled_from(sorted(result)), min_size=1, max_size=6, unique=True)
    )
    return "\n".join(statements), repr({key: result[key] for key in keys})


@given(_bookkeeping_cell(), st.sampled_from(("en", "zh")))
@example(
    (
        "host.env.list()",
        repr({"environments": [], "interpreter": _PATHS[0]}),
    ),
    "en",
)
def test_a_bookkeeping_cell_is_narrated_without_its_return_value(
    cell: tuple[str, str], language: str
) -> None:
    """The line after a Cell that only keeps the session's books (plan, task
    list, environments, a registered file) says what it did and quotes none
    of what the call returned: no interpreter, workspace or temp path of
    this machine reaches the chat.

    Generalises: 0572bc9cf
    """
    code, stdout = cell
    observation = format_observation(
        {"stdout": stdout, "stderr": "", "error": None, "cwd": None}
    )
    line = outcome_narration(
        CodeCell("python", code),
        ExecutionOutcome(observation=observation),
        language,
    )
    assert line
    leaked = [path for path in _PATHS if path in line]
    for path in _PATHS:
        leaked.extend(
            segment
            for segment in re.split(r"[\\/]", path)
            if len(segment) > 3 and segment in line and segment not in code
        )
    assert not leaked, f"{line!r} quotes {leaked!r}"


# ---------------------------------------------------------------------------
# Referenced files
# ---------------------------------------------------------------------------

#: Scaled down so an example writes kilobytes, not megabytes: the rule is
#: about the ratio of the two bounds, not their size.
_PER_FILE = 1_000
_TOTAL = 2_500
_SIZES = (0, 1, 400, 999, 1_000, 1_001, 2_400, 3_000)


def _seed(cfg: Config, store: Any, root: str, filename: str, payload: bytes) -> dict:
    versions = Path(cfg.data_dir) / "artifact-versions"
    versions.mkdir(parents=True, exist_ok=True)
    workspace = Path(cfg.data_dir) / "agent-workspaces" / root
    workspace.mkdir(parents=True, exist_ok=True)
    version_id = f"v-{uuid.uuid4().hex[:12]}"
    snapshot = versions / f"{version_id}__{filename}"
    snapshot.write_bytes(payload)
    live = workspace / filename
    live.write_bytes(payload)
    return dict(
        store.record_cell_artifact(
            path=str(live),
            filename=filename,
            content_type="text/csv",
            size_bytes=len(payload),
            checksum=hashlib.sha256(payload).hexdigest(),
            producing_cell_id=None,
            frame_id=root,
            root_frame_id=root,
            project_id="p",
            snapshot_path=str(snapshot),
        )
    )


class _Refs:
    """One store over a scratch data dir, shared by a test's examples; each
    example references files of its own fresh Session."""

    def __init__(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="prop-refs-")
        self.cfg = Config(
            data_dir=Path(self.dir),
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )
        self.store = get_store(self.cfg.db_path)

    def close(self) -> None:
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)


_REFS: _Refs | None = None


@pytest.fixture
def refs():
    global _REFS
    _REFS = _Refs()
    try:
        yield
    finally:
        _REFS.close()
        _REFS = None


@pytest.mark.usefixtures("refs")
@given(st.lists(st.sampled_from(_SIZES), min_size=1, max_size=8))
@example([1_001])
@example([2_400, 2_400])
@example([999, 999, 999])
def test_referenced_files_stay_within_the_budget_and_every_cut_is_named(
    sizes: list[int],
) -> None:
    """Whatever the referenced files weigh, what they add to the prompt
    together stays within the turn's budget; every reference is either sent
    and recorded or named in a problem; and one sent only in part is recorded
    as cut and named as cut, never passed off as the whole file.

    Generalises: a13acce2c, b2c815a50
    """
    assert _REFS is not None
    cfg, store = _REFS.cfg, _REFS.store
    root = store.new_frame(kind="turn", project_id="p")
    tokens: dict[str, int] = {}
    for index, size in enumerate(sizes):
        name = f"f{index}.csv"
        seeded = _seed(cfg, store, root, name, b"x" * size)
        tokens[f"{name}#{seeded['version_id']}"] = size
    text = "compare " + " ".join(f"@{token}" for token in tokens)
    recorded: list[dict] = []
    with (
        mock.patch.object(artifact_refs, "MAX_REF_BYTES", _PER_FILE),
        mock.patch.object(artifact_refs, "MAX_TOTAL_REF_BYTES", _TOTAL, create=True),
    ):
        resolved, problems = artifact_refs.resolve_message_refs(
            text,
            store=store,
            root_frame_id=root,
            project_id="p",
            on_resolved=recorded.append,
        )

    assert resolved.startswith(text)
    added = len(resolved) - len(text)
    # The blocks and their separators, after one fixed header.
    header = len("\n\n---\n(附:被引用的文件内容 / referenced files)\n\n")
    assert added <= header + _TOTAL + 2 * len(
        tokens
    ), f"{added:,} characters of references for a {_TOTAL:,} budget"
    named: dict[str, set[str]] = {}
    for problem in problems:
        named.setdefault(str(problem["ref"]), set()).add(str(problem["code"]))
    for token, size in tokens.items():
        ref = next(
            (r for r in recorded if token.endswith("#" + str(r.get("version_id")))),
            None,
        )
        codes = named.get(token, set())
        assert ref is not None or codes, f"{token} ({size} bytes) vanished"
        if ref is None:
            continue
        assert "ref_budget_exhausted" not in codes
        cut = size > _PER_FILE
        assert bool(ref.get("truncated")) is cut, (token, size, dict(ref))
        assert ("ref_truncated" in codes) is cut, (token, size, codes)


# ---------------------------------------------------------------------------
# Plan seeds
# ---------------------------------------------------------------------------

_TEXTS = (
    "Fit the dose-response curve",
    "拟合剂量反应曲线",
    'Compare "treated" vs control',
    "Summarise 「结果」 for the PI",
    "Write report.docx",
    "",
    "Plot IC50 (µM) per line",
)


@st.composite
def _plan(draw: st.DrawFn) -> dict[str, Any]:
    steps = [
        {
            "id": f"s{index + 1}",
            "title": draw(st.sampled_from(_TEXTS)) or f"Step {index + 1}",
            "detail": draw(st.sampled_from(_TEXTS)),
            "deliverables": draw(
                st.lists(st.sampled_from(("fit.csv", "图1.png", "report.docx")))
            ),
        }
        for index in range(draw(st.integers(1, 3)))
    ]
    raw = {
        "title": draw(st.sampled_from(_TEXTS)),
        "rationale": draw(st.sampled_from(_TEXTS)),
        "steps": steps,
    }
    return normalize_plan(raw, "", draw(st.sampled_from(_TEXTS)))


def _plan_texts(plan: dict[str, Any]) -> str:
    parts = [str(plan.get("title") or ""), str(plan.get("rationale") or "")]
    for step in plan.get("steps") or []:
        parts.append(str(step.get("title") or ""))
        parts.append(str(step.get("detail") or ""))
        parts.extend(str(item) for item in step.get("deliverables") or [])
    for key in ("scope", "risks", "decisions"):
        value = plan.get(key)
        parts.extend(value if isinstance(value, list) else [str(value or "")])
    return "\n".join(parts)


@given(_plan())
@example(
    normalize_plan({"title": "Fit the curve", "steps": [{"title": "Fit"}]}, "", "")
)
@example(normalize_plan({"title": "拟合曲线", "steps": [{"title": "拟合"}]}, "", ""))
def test_a_plan_seed_speaks_the_plans_language_and_reads_as_composed(
    plan: dict[str, Any],
) -> None:
    """The message that starts or resumes a plan's run is written in the
    language of the plan it carries -- Chinese when the plan has any Chinese,
    English otherwise, so re-detecting the seed agrees with it -- and it is
    recognised as a message the harness composed, never as the person's words.

    Generalises: c44d6abab, 5f281c5ae
    """
    service = PlanService(
        store=None,  # type: ignore[arg-type]
        emitter_for=lambda root: (lambda event: None),
        run_message=lambda *args, **kwargs: {},
    )
    language = response_language(_plan_texts(plan))
    execution = service.execution_seed(plan)
    resume = service.resume_seed(plan, list(plan.get("steps") or []))
    for seed, kind in ((execution, PLAN_EXECUTION), (resume, PLAN_RESUME)):
        assert response_language(seed) == language, (language, seed[:120])
        assert composed_kind(seed) == kind, seed[:120]
        assert person_text({"role": "user", "content": seed}) == ""
