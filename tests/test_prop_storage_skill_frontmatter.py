"""Property tests for what the Skill loader reads out of a Skill's own files.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
frontmatter is rendered in each scalar style the bundled Skills use, and the
import hint is compiled and read back as Python.

| bug class | property | fixes |
|-----------|----------|-------|
| a folded, literal or quoted description read as its marker, or a nested key overrode a top-level one | `test_a_description_reads_as_written_in_every_scalar_style` | 24675a399 |
| a Skill's import hint was not Python, or named another module | `test_a_skills_import_hint_is_python_that_imports_its_own_sidecar` | 24675a399 |
| the same, for a directory named like a Python keyword (open) | `test_a_keyword_directorys_import_hint_is_python_too` | rule of 24675a399 |
"""

from __future__ import annotations

import ast
import keyword
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.skills_loader.loader import Skill, _parse_frontmatter

_WORDS = st.lists(
    st.one_of(
        st.from_regex(r"[a-z][a-z0-9]{0,7}", fullmatch=True),
        st.sampled_from(["(RNA-seq)", "x:y", "e.g.", "10%", "3'-end", "a/b"]),
    ),
    min_size=1,
    max_size=12,
)
_STYLES = ("plain", "single", "double", ">", ">-", ">+", "|", "|-", "|+")


def _render(words, style, *, indent, width):
    text = " ".join(words)
    if style == "plain":
        return f"description: {text}"
    if style == "single":
        return "description: '" + text.replace("'", "''") + " # kept'"
    if style == "double":
        return f'description: "{text} # kept"'
    lines = [words[i : i + width] for i in range(0, len(words), width)]
    body = "\n".join(" " * indent + " ".join(line) for line in lines)
    return f"description: {style}\n{body}"


def _expected(words, style):
    text = " ".join(words)
    if style in ("single", "double"):
        return text + " # kept"
    return text


@given(
    words=_WORDS,
    style=st.sampled_from(_STYLES),
    indent=st.sampled_from([1, 2, 4]),
    width=st.integers(1, 5),
    nested=st.sampled_from(["none", "before", "after"]),
    comment=st.booleans(),
)
@example(
    words=["Read", "a", "PDF"],
    style=">",
    indent=2,
    width=2,
    nested="none",
    comment=False,
)
@example(
    words=["Plot", "it"], style="|-", indent=2, width=1, nested="after", comment=True
)
def test_a_description_reads_as_written_in_every_scalar_style(
    words, style, indent, width, nested, comment
):
    """Whatever scalar style a Skill writes its description in -- plain,
    quoted, folded or literal, with any chomping indicator -- the catalogue
    reads the words it wrote, the name beside it stays its own, and a key of
    the same name inside a nested mapping changes neither.

    Generalises: 24675a399.
    """
    plain_words = [w for w in words if not w.startswith("'")] or ["skill"]
    if style == "plain":
        words = plain_words
    elif style == "single":
        words = [w.replace("'", "") or "q" for w in words]
    block = [
        "metadata:",
        "  name: not-this-one",
        "  description: >",
        "    nor this one",
    ]
    lines = ["name: my-skill"]
    if nested == "before":
        lines += block
    if comment:
        lines.append("# a comment: not a key")
    lines.append(_render(words, style, indent=indent, width=width))
    if nested == "after":
        lines += block
    lines.append("version: 1.0.0")
    text = "---\n" + "\n".join(lines) + "\n---\n# Body\n"
    meta, body = _parse_frontmatter(text)
    said = (text, meta)
    assert " ".join(str(meta.get("description", "")).split()) == _expected(
        words, style
    ), said
    assert meta.get("name") == "my-skill", said
    assert meta.get("version") == "1.0.0", said
    assert body == "# Body\n", said


_DIRECTORIES = st.one_of(
    st.from_regex(r"[a-z][a-z0-9_]{0,10}", fullmatch=True),
    st.from_regex(r"[a-z0-9][a-z0-9_-]{0,10}", fullmatch=True),
    st.sampled_from(["pdf-explore", "3d-plot", "example_stats", "_private"]),
).filter(lambda name: not keyword.iskeyword(name))


def _imported_module(hint: str) -> str:
    tree = ast.parse(hint)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            return str(node.module)
        if (
            isinstance(node, ast.Call)
            and getattr(node.func, "attr", "") == "import_module"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            return str(node.args[0].value)
    raise AssertionError(f"the hint imports nothing: {hint!r}")


def _hint(directory: str) -> str | None:
    skill = Skill(
        name="declared-name", root=Path("/skills") / directory, doc="", has_kernel=True
    )
    return skill.import_hint


@given(directory=_DIRECTORIES)
@example(directory="pdf-explore")
@example(directory="3d-plot")
def test_a_skills_import_hint_is_python_that_imports_its_own_sidecar(directory):
    """A Skill with a sidecar is handed an import hint that is valid Python
    and imports ``<directory>.kernel`` -- the module the bootstrap binds --
    whatever its directory is called and whatever its frontmatter declares.

    Generalises: 24675a399.
    """
    hint = _hint(directory)
    assert hint is not None
    compile(hint, "<import hint>", "exec")
    assert _imported_module(hint) == f"{directory}.kernel", hint


@pytest.mark.xfail(
    strict=True,
    reason=(
        "open: a Skill directory named like a Python keyword (`lambda`, "
        "`import`, `class`) is an identifier, so the hint is "
        "`from lambda.kernel import *`, a SyntaxError"
    ),
)
@given(directory=st.sampled_from(sorted(keyword.kwlist)))
@example(directory="lambda")
def test_a_keyword_directorys_import_hint_is_python_too(directory):
    """The same rule for a directory whose name is a Python keyword.

    Open on today's code; the rule of 24675a399.
    """
    hint = _hint(directory)
    assert hint is not None
    compile(hint, "<import hint>", "exec")
    assert _imported_module(hint) == f"{directory}.kernel", hint
