"""Property tests for what the chat says about a Cell and a completion.

| Bug class | Property | Fixes |
| --- | --- | --- |
| The line after a Cell misreported it: a caret line as the error, a preview's line count as the output's size | ``test_the_line_after_a_cell_names_its_exception_and_its_real_output_size`` | ae8ab4226, ac3230a68, 6f898ad85 |
| A metric read differently from what the agent submitted | ``test_a_metric_reads_as_submitted_with_its_unit_set_apart`` | dad84b604, 713586d6f |
"""

from __future__ import annotations

import math

from hypothesis import given
from hypothesis import strategies as st

from openai4s.agent.actions import CodeCell
from openai4s.agent.models import ExecutionOutcome
from openai4s.agent.runtime import OBSERVATION_SECTION_BUDGET, format_observation
from openai4s.server import completions
from openai4s.server.completions import outcome_narration

# ---------------------------------------------------------------------------
# The line after a Cell
# ---------------------------------------------------------------------------

_FRAME = '  File "<kernel:3>", line {n}, in <module>\n    model = fit(data)\n'
_MARKS = ("            ^^^^^^^^", "    ~~~~~~^^^^^", "        ^")
_NAMES = ("ValueError", "patsy.PatsyError", "pandas.errors.ParserError", "KeyError")
_MESSAGES = (
    "Error evaluating factor: TypeError: 'Series' object is not callable",
    "could not convert string to float: 'n/a'",
    "'cohort'",
    "Expected 3 fields in line 12, saw 4",
)
#: What a multi-line exception message prints under its header: the formula
#: or code it is about, and a caret or underline line pointing into it.
_DETAILS = ("    lag_h ~ C(rpoS) * C(relA)", "            ^^^^^^^", "    ~~~~^^", "")


@st.composite
def _error(draw: st.DrawFn) -> tuple[str, str]:
    """A failed Cell's error text and the exception header it must be named by."""

    name = draw(st.sampled_from(_NAMES))
    header = (
        f"{name}: {draw(st.sampled_from(_MESSAGES))}" if draw(st.booleans()) else name
    )
    frames = "".join(
        _FRAME.format(n=n)
        + (draw(st.sampled_from(_MARKS)) + "\n" if draw(st.booleans()) else "")
        for n in range(1, draw(st.integers(1, 3)) + 1)
    )
    chained = ""
    if draw(st.booleans()):
        chained = (
            "Traceback (most recent call last):\n"
            + _FRAME.format(n=9)
            + "TypeError: 'Series' object is not callable\n\n"
            "The above exception was the direct cause of the following exception:\n\n"
        )
    details = draw(st.lists(st.sampled_from(_DETAILS), max_size=3))
    text = chained + "Traceback (most recent call last):\n" + frames + header
    text += "".join("\n" + line for line in details)
    return text, header


@st.composite
def _stdout(draw: st.DrawFn) -> str:
    """A Cell's printout: none, a few lines, or more than one section holds."""

    count = draw(
        st.one_of(
            st.integers(0, 10),
            st.integers(
                OBSERVATION_SECTION_BUDGET // 60, OBSERVATION_SECTION_BUDGET // 20
            ),
        )
    )
    width = draw(st.integers(5, 50))
    return "\n".join(f"row {index} " + "x" * width for index in range(count))


@given(
    st.one_of(st.none(), _error()),
    _stdout(),
    st.integers(0, 3),
    st.sampled_from(["en", "zh"]),
)
def test_the_line_after_a_cell_names_its_exception_and_its_real_output_size(
    error: tuple[str, str] | None, stdout: str, stderr_lines: int, language: str
) -> None:
    """The line the chat shows after a Cell names a failed Cell by its
    exception header -- not a caret, underline or detail line printed under
    it -- and for a finished Cell never presents a cut preview as the whole
    output: it gives the real size, in characters when the model saw a cut
    and in lines when only the chat's own preview is shorter.

    Generalises: ae8ab4226, ac3230a68, 6f898ad85
    """
    observation = format_observation(
        {
            "stdout": stdout,
            "stderr": "\n".join(f"warning {i}" for i in range(stderr_lines)),
            "error": error[0] if error else None,
            "trace": {"error_lineno": 7},
            "cwd": None,
        }
    )
    line = outcome_narration(
        CodeCell("python", "model = fit(data)"),
        ExecutionOutcome(observation=observation),
        language,
    )

    if error:
        header = error[1]
        assert line == (
            f"这个单元运行出错：`{header}`。"
            if language == "zh"
            else f"This cell failed: `{header}`."
        )
        return
    lines = stdout.count("\n") + 1 if stdout else 0
    cut = len(stdout) > OBSERVATION_SECTION_BUDGET
    whole = (
        "（输出很长，共 {:,} 个字符"
        if language == "zh"
        else "(The output is long: {:,} characters in total"
    ).format(len(stdout))
    counted = ("（共 {} 行" if language == "zh" else "({} lines in total").format(lines)
    assert (whole in line) is cut
    assert (counted in line) is (not cut and lines > 6)
    shows_all = "输出：" if language == "zh" else "Output:"
    assert (shows_all in line) is (0 < lines <= 6 and not cut)


# ---------------------------------------------------------------------------
# A metric
# ---------------------------------------------------------------------------

_WORDS = ("peptide", "avg", "MW", "tumor", "volume", "signal", "growth", "IL6")
_UNITS = sorted(completions._KEY_UNITS)


@given(
    st.lists(st.sampled_from(_WORDS), min_size=1, max_size=3),
    st.one_of(st.none(), st.sampled_from(_UNITS)),
    st.one_of(
        st.floats(allow_nan=False, allow_infinity=False),
        st.decimals(min_value=-10_000, max_value=10_000, places=4).map(float),
        st.integers(-(10**9), 10**9),
    ),
)
def test_a_metric_reads_as_submitted_with_its_unit_set_apart(
    words: list[str], unit: str | None, value: float | int
) -> None:
    """A submitted metric's row reads its snake_case key as words with a
    trailing unit set apart in brackets, and its value as the agent wrote it:
    every digit of a number with up to six decimals, and a longer one to
    within its sixth decimal.

    Generalises: dad84b604, 713586d6f
    """
    key = "_".join(words + ([unit] if unit else []))

    table = completions._metrics_table({key: value}, zh=False)

    label = " ".join(words)
    if unit:
        label += f" ({completions._KEY_UNITS[unit]})"
    elif len(words) == 1:
        label = key
    head, rule, row = table.split("\n")
    assert (head, rule) == ("| Metric | Value |", "| --- | --- |")
    shown_label, shown_value = row.strip("| ").split(" | ")
    assert shown_label == label
    if isinstance(value, int):
        assert shown_value == str(value)
        return
    text = repr(value)
    if "e" in text or len(text.partition(".")[2]) <= 6:
        assert shown_value == text
    else:
        assert math.isclose(float(shown_value), value, rel_tol=1e-5, abs_tol=1e-6)
