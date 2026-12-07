"""Property tests for how a reply is routed and what the Engine tells it.

Every property here starts from fixes: the rule each fix established for one
input, stated for all of them.

| bug class | property | fixes |
| --- | --- | --- |
| a ``run_cell`` reply that ran nothing, ran half a batch, or lost its title | ``test_a_run_cell_reply_runs_one_cell_or_nothing`` | 9c90cdfec, 38cd01731, 12b4cd637 |
| a promise of code missed, or a later step of a plan read as one | ``test_a_cell_is_promised_by_a_clause_about_now_and_only_then`` | e65d86cf6, fc7bda88f, a47563dbd, 4de7a6ec5 |
| the same for a later step spelled with a two-character verb (使用, 利用, 编写, 重写) | ``test_a_later_step_spelled_with_a_two_character_verb_is_no_promise`` | fc7bda88f, and the fix that reads the verb from its first character |
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.agent.actions import (
    ANNOUNCED_CELL_NOTE,
    CELL_DESCRIPTION_MAX_CHARS,
    RUN_CELL_NAME,
    CodeCell,
    FinalizeAction,
    NativeToolBatch,
    NativeToolCall,
    announced_cell_note,
    route_action,
    unexecuted_cell_note,
)

# --- run_cell ----------------------------------------------------------------

_ABSENT = object()

#: What a model has put in ``language``: the two kernels in any case and
#: padding, nothing at all, and things that are not a kernel.
_LANGUAGES = [
    _ABSENT,
    None,
    "python",
    "Python",
    " PYTHON ",
    "r",
    "R",
    " r\n",
    "",
    "  ",
    "julia",
    "py",
    "rust",
    3,
    ["python"],
]
_CODES = [
    _ABSENT,
    None,
    "",
    "   \n",
    "print(1)",
    "x <- 1\nprint(x)",
    "\n\nimport pandas as pd\n",
    "# Fit a curve\nprint(2)",
    "s = 'é ✓ 中文'\nprint(s)",
    7,
]
_DESCRIPTIONS = [
    _ABSENT,
    None,
    "",
    "   ",
    "#",
    "## ",
    "Fit a curve",
    "# Fit a curve",
    "  Fit\na\tdose-response   curve  ",
    "拟合剂量反应曲线",
    "x" * 300,
    ("word " * 60).strip(),
    7,
    ["Fit a curve"],
]


def _arguments(draw: Any) -> Any:
    shape = draw(st.sampled_from(["object", "object", "object", "list", "none"]))
    if shape == "list":
        return ["python", "print(1)"]
    if shape == "none":
        return None
    arguments: dict[str, Any] = {}
    for key, pool in (
        ("language", _LANGUAGES),
        ("code", _CODES),
        ("description", _DESCRIPTIONS),
    ):
        value = draw(st.sampled_from(pool))
        if value is not _ABSENT:
            arguments[key] = value
    if draw(st.booleans()):
        arguments["timeout"] = 30
    return arguments


@st.composite
def _calls(draw: Any) -> list[NativeToolCall]:
    calls = []
    for ordinal in range(draw(st.integers(1, 3))):
        kind = draw(st.sampled_from(["run_cell", "run_cell", "list_dir", "finalize"]))
        if kind == "run_cell":
            arguments = _arguments(draw)
            parse_error = draw(st.sampled_from([None, None, None, "invalid JSON"]))
            if parse_error is not None:
                arguments = None
            calls.append(
                NativeToolCall(
                    id=f"call_{ordinal}",
                    wire_id=f"call_{ordinal}",
                    name=RUN_CELL_NAME,
                    ordinal=ordinal,
                    raw_arguments=(
                        "{bad" if parse_error else json.dumps(arguments, default=str)
                    ),
                    arguments=arguments,
                    parse_error=parse_error,
                )
            )
        else:
            name = "list_dir" if kind == "list_dir" else "finalize_response"
            arguments = {"path": "."} if kind == "list_dir" else {"summary": "Done."}
            calls.append(
                NativeToolCall(
                    id=f"call_{ordinal}",
                    wire_id=f"call_{ordinal}",
                    name=name,
                    ordinal=ordinal,
                    raw_arguments=json.dumps(arguments),
                    arguments=arguments,
                )
            )
    return calls


def _kernel(arguments: Any) -> str | None:
    """The kernel a valid ``run_cell`` call runs in, else ``None``."""

    if not isinstance(arguments, dict):
        return None
    language = arguments.get("language", None)
    if language is None:
        return "python"
    if isinstance(language, str) and language.strip().lower() in ("python", "r"):
        return language.strip().lower()
    return None


def _words(text: str) -> list[str]:
    return " ".join(text.split()).lstrip("#").split()


def _run(language: str, code: str, description: Any = _ABSENT) -> NativeToolCall:
    arguments: dict[str, Any] = {"code": code}
    if language is not None:
        arguments["language"] = language
    if description is not _ABSENT:
        arguments["description"] = description
    return NativeToolCall(
        id="call_0",
        wire_id="call_0",
        name=RUN_CELL_NAME,
        ordinal=0,
        raw_arguments=json.dumps(arguments),
        arguments=arguments,
    )


_LIST = NativeToolCall(
    id="call_1",
    wire_id="call_1",
    name="list_dir",
    ordinal=1,
    raw_arguments='{"path": "."}',
    arguments={"path": "."},
)


@given(calls=_calls(), offered=st.booleans(), prose=st.sampled_from(["", "On it."]))
@example(calls=[_run(None, "print(1)")], offered=True, prose="").via("9c90cdfec")
@example(calls=[_run("python", "print(1)")], offered=True, prose="").via("38cd01731")
@example(calls=[_run("python", "print(1)"), _LIST], offered=True, prose="").via(
    "38cd01731"
)
@example(
    calls=[_run("r", "x <- 1", "Fit a dose-response curve")], offered=True, prose=""
).via("12b4cd637")
def test_a_run_cell_reply_runs_one_cell_or_nothing(calls, offered, prose):
    """A reply holding ``run_cell`` runs exactly one cell, or nothing at all.

    For any batch of native calls with any ``run_cell`` arguments (a kernel
    in any case or padding, none, or none that exists; code empty, blank or
    not a string; any description; parse errors, extra keys, other calls
    beside it), routed on a call that offered ``run_cell`` or not:

    - offered, and the batch is one call whose code is a non-empty string
      and whose language is python, r or absent: it is the cell a fence
      would run, in that kernel (python when none was named), with the
      code unchanged below at most one ``#`` title line made of the
      description's own words, at most 120 characters;
    - otherwise no call of the batch runs: each ``run_cell`` call, and on an
      offered call every call beside it, carries an error instead.

    Generalises: 9c90cdfec, 38cd01731, 12b4cd637.
    """

    action = route_action(prose, calls, run_cell_offered=offered)
    holds_run_cell = any(call.name == RUN_CELL_NAME for call in calls)
    if not holds_run_cell:
        assert not isinstance(action, CodeCell)
        return
    only = calls[0] if len(calls) == 1 else None
    kernel = (
        _kernel(only.arguments)
        if only is not None and only.parse_error is None
        else None
    )
    code = only.arguments.get("code") if kernel is not None else None
    runs = offered and kernel is not None and isinstance(code, str) and code.strip()
    if not runs:
        assert isinstance(action, NativeToolBatch), action
        for call in action.calls:
            if offered or call.name == RUN_CELL_NAME:
                assert call.parse_error, call
        return
    assert isinstance(action, CodeCell), action
    assert action.language == kernel
    assert action.tool_call is not None and action.tool_call.id == only.id
    description = only.arguments.get("description")
    if action.code == code:
        # Untitled: no usable description, or the code already opens with it.
        if isinstance(description, str) and _words(description):
            first = next(line for line in code.splitlines() if line.strip())
            assert (
                _words(first.lstrip("#")) == _words(description)[: len(_words(first))]
            )
        return
    title, _, rest = action.code.partition("\n")
    assert rest == code, "the code below the title changed"
    assert title.startswith("# ") and len(title) - 2 <= CELL_DESCRIPTION_MAX_CHARS
    assert isinstance(description, str) and _words(description)
    shown = _words(title[2:].rstrip("…"))
    expected = _words(description)
    assert shown[:-1] == expected[: len(shown) - 1]
    assert expected[len(shown) - 1].startswith(shown[-1])


# --- the announced-cell note -------------------------------------------------

#: Text around the clause that promises nothing.
_FILLERS = [
    "",
    "先检索文献，",
    "我会先读文献。",
    "查看表格的列名。",
    "文献里提到了这个结果。",
    "数据来自 GEO。",
    "Looking at the table. ",
    "The table has 12 rows. ",
    "First I search the literature; ",
]
#: What a reply says just before the verb when it means this reply.
_NOW = ["", "现在", "我先", "接下来", "下面", "马上"]
#: A later item of a stated plan, or work already done: not this reply.
_NOT_NOW = [
    *["再", "、", "然后", "最后", "之后", "随后", "稍后"],
    *["已", "已经", "曾", "刚才", "之前", "上次"],
]
#: A verb of running, using or writing next to Python, R, code or a cell.
_ZH_PROMISES = [
    "运行代码",
    "运行 Python 读取表格",
    "执行 R 脚本",
    "跑一下脚本",
    "用 Python 读取 Excel",
    "用代码加载并检查数据",
    "在一个单元里跑完整流程",
    "把脚本跑一下",
    "写一段代码检查数据",
    "在 R 中画图",
]
_EN_PROMISES = [
    "Running the complete pipeline now in a single cell.",
    "I will do it all in one cell.",
    "Next I compute this in a new cell.",
    "I put everything in the same cell.",
    "Now I will download the PDF in the kernel.",
    "Let me run Python to parse it.",
    "Executing this in the Python runtime.",
]
#: A cell that is biology, or a run that is finished.
_NOT_PROMISES = [
    "We focus on a single cell type.",
    "This is single-cell data.",
    "Each T cell was counted.",
    "They grew in a single cell suspension.",
    "It differs in one cell line.",
    "Seen in a new cell population.",
    "Count cells in a single cell state.",
    "运行完毕",
    "运行结果显示差异",
    "运行时间很长",
    "在一个单元格里填数",
]

_CLAUSES = st.one_of(
    st.tuples(st.sampled_from(_NOW), st.sampled_from(_ZH_PROMISES)).map(
        lambda pair: (pair[0] + pair[1], True)
    ),
    st.tuples(st.sampled_from(_NOT_NOW), st.sampled_from(_ZH_PROMISES)).map(
        lambda pair: (pair[0] + pair[1], False)
    ),
    st.sampled_from(_EN_PROMISES).map(lambda text: (text, True)),
    st.sampled_from(_NOT_PROMISES).map(lambda text: (text, False)),
)


def _batch(*names: str) -> NativeToolBatch:
    return NativeToolBatch(
        tuple(
            NativeToolCall(
                id=f"call_{index}",
                wire_id=f"call_{index}",
                name=name,
                ordinal=index,
                raw_arguments="{}",
                arguments={},
            )
            for index, name in enumerate(names)
        )
    )


@given(
    before=st.sampled_from(_FILLERS),
    clause=_CLAUSES,
    after=st.sampled_from(_FILLERS),
    tools=st.lists(
        st.sampled_from(["web_search", "list_dir", "write_todos", "glob_files"]),
        min_size=1,
        max_size=3,
    ),
    streak=st.integers(0, 3),
    on_offer=st.booleans(),
)
@example(
    before="",
    clause=("Running the complete pipeline now in a single cell.", True),
    after="",
    tools=["read_text_file"],
    streak=0,
    on_offer=False,
).via("e65d86cf6")
@example(
    before="先检索文献，",
    clause=("然后在一个单元里跑完整流程", False),
    after="",
    tools=["web_search"],
    streak=0,
    on_offer=False,
).via("e65d86cf6")
@example(
    before="先检索文献，",
    clause=("再用 Python 读取 Excel", False),
    after="",
    tools=["web_search"],
    streak=0,
    on_offer=False,
).via("fc7bda88f")
@example(
    before="",
    clause=("现在用代码加载并检查数据", True),
    after="",
    tools=["write_todos"],
    streak=0,
    on_offer=False,
).via("a47563dbd")
@example(
    before="",
    clause=("Now I will download the PDF in the kernel.", True),
    after="",
    tools=["web_search"],
    streak=0,
    on_offer=False,
).via("4de7a6ec5")
def test_a_cell_is_promised_by_a_clause_about_now_and_only_then(
    before, clause, after, tools, streak, on_offer
):
    """A reply draws the no-code note exactly when it promises a cell now.

    For any reply built of neutral text around one clause, beside a batch of
    native calls that run no code, the announced-cell note is attached iff
    the clause promises code for this reply: a verb of running, using or
    writing next to Python, R, code or a cell, in English or Chinese, with
    nothing before the verb or a word for now; a cell named by its count
    ("in a single cell"). A later item of a stated plan (再, 、, 然后, 最后,
    之后, 随后, 稍后), work already done (已, 已经, 曾, 刚才, 之前, 上次), a
    finished run (运行完毕, 运行结果) and a biological or spreadsheet cell
    draw nothing. The same reply beside ``exec_background`` (which does run
    code), carrying a complete cell (the other note then fires, never both),
    or ending in a finalize draws no announced-cell note.

    Generalises: e65d86cf6, fc7bda88f, a47563dbd, 4de7a6ec5.
    """

    text, promised = clause
    content = before + text + (" " if after and text[-1:].isascii() else "") + after
    action = _batch(*tools)
    note = announced_cell_note(content, action, streak, run_cell_on_offer=on_offer)
    assert bool(note) == promised, (content, note[:40])
    if promised:
        assert note.startswith(ANNOUNCED_CELL_NOTE)
    assert announced_cell_note(content, _batch(*tools, "exec_background"), streak) == ""
    finalize = FinalizeAction(_batch("finalize_response").calls[0])
    assert announced_cell_note(content, finalize, streak) == ""
    with_cell = content + "\n```python\nprint(1)\n```\n"
    assert announced_cell_note(with_cell, action, streak) == ""
    assert unexecuted_cell_note(with_cell, action) != ""


@given(
    marker=st.sampled_from(_NOT_NOW),
    clause=st.sampled_from(
        [
            "使用 Python 画图",
            "使用代码检查数据",
            "编写代码检查数据",
            "利用 Python 画图",
            "调用 R 做检验",
            "采用代码检查数据",
            "使用一个单元跑完整流程",
            "重写代码检查数据",
            "改写一段代码",
        ]
    ),
)
@example(marker="然后", clause="使用 Python 画图").via("fc7bda88f")
@example(marker="之后", clause="编写代码检查数据").via("fc7bda88f")
def test_a_later_step_spelled_with_a_two_character_verb_is_no_promise(marker, clause):
    """A later step or done work spelled with a two-character verb promises nothing.

    The rule of fc7bda88f, for the two-character verbs the pattern also
    accepts: "先检索文献，然后使用 Python 画图" promises a search now. The same
    clause said for now is still a promise.

    Generalises: fc7bda88f.
    """

    content = "先检索文献，" + marker + clause
    assert announced_cell_note(content, _batch("web_search")) == ""
    assert announced_cell_note("现在" + clause, _batch("web_search")) != ""
