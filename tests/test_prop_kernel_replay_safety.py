"""Property tests for the static replay classification of a recorded Cell.

``kernel.recovery.replay_safety_error`` decides whether kernel recovery may
replay a Cell, and the follow-up guard uses it to decide that a recorded Cell
is destructive and never runs again. A Cell it calls safe is run a second
time without anyone asking.

| bug class | property | fixes |
|-----------|----------|-------|
| a side-effect import or R write slipped past the replay gate by its spelling | `test_a_cell_that_imports_or_calls_a_side_effect_is_never_replay_safe` | 4f6627023 |
| a Cell that writes, deletes or sends through a door the deny list does not name is called replay-safe (open) | `test_a_cell_that_writes_deletes_or_sends_is_never_replay_safe` | (open) |
"""

from __future__ import annotations

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.kernel.recovery import replay_safety_error

#: Modules whose import gives a Cell the process, the file system or the
#: network directly.
_SIDE_EFFECT_MODULES = (
    "os",
    "pathlib",
    "shutil",
    "subprocess",
    "socket",
    "urllib",
    "http",
    "ftplib",
    "smtplib",
    "ctypes",
    "tempfile",
    "ssl",
    "webbrowser",
    "pty",
)
#: Every way a Python Cell can spell an import of ``{m}``.
_IMPORT_FORMS = (
    "import {m}",
    "import {m} as handle",
    "import math, {m}",
    "import {m}.sub",
    "from {m} import {name}",
    "from {m} import {name} as handle",
    "from {m}.sub import {name}",
    "def helper():\n    from {m} import {name}\n    return {name}",
    "try:\n    import {m}\nexcept ImportError:\n    pass",
)
#: R calls that write, delete, download or run a process.
_R_SIDE_EFFECTS = (
    'write.csv(df, "out.csv")',
    'write.table(df, "out.tsv", sep = "\\t")',
    'writeLines(lines, "notes.txt")',
    'saveRDS(fit, "fit.rds")',
    'ggsave("figure.png", plot = p)',
    'file.copy("a.csv", "b.csv")',
    'file.remove("old.csv")',
    'file.rename("a.csv", "b.csv")',
    'unlink("scratch", recursive = TRUE)',
    'download.file(url, "data.zip")',
    'con <- pipe("ls")',
)
_R_CONTEXT = ("", "x <- 1\n", "fit <- lm(y ~ x)\n")


@st.composite
def _cell(draw) -> tuple[str, str]:
    if draw(st.booleans()):
        form = draw(st.sampled_from(_IMPORT_FORMS))
        module = draw(st.sampled_from(_SIDE_EFFECT_MODULES))
        name = draw(st.sampled_from(("rmtree", "run", "copy", "Path", "CDLL")))
        before = draw(st.sampled_from(("", "x = 1\n", "import math\n")))
        return "python", before + form.format(m=module, name=name) + "\n"
    context = draw(st.sampled_from(_R_CONTEXT))
    return "r", context + draw(st.sampled_from(_R_SIDE_EFFECTS)) + "\n"


@given(cell=_cell())
@example(cell=("python", "from shutil import rmtree\nrmtree('results')\n"))
@example(cell=("python", "import smtplib\n"))
@example(cell=("r", 'unlink("scratch", recursive = TRUE)\n'))
def test_a_cell_that_imports_or_calls_a_side_effect_is_never_replay_safe(cell):
    """A Python Cell that imports a module reaching the process, the file
    system or the network -- in any import form, at any depth -- and an R Cell
    that writes, deletes or downloads a file or opens a process is never
    replay-safe; a Cell doing only arithmetic is.

    Generalises: 4f6627023.
    """

    language, code = cell
    assert replay_safety_error(code, language=language) is not None, code
    pure = (
        "import math\nx = math.sqrt(2)\n" if language == "python" else "x <- sqrt(2)\n"
    )
    assert replay_safety_error(pure, language=language) is None


#: Cells that write, delete or send through a door the deny list does not
#: name. Each one changes something outside the kernel when run a second time.
_UNNAMED_SIDE_EFFECTS = (
    ("python", 'import importlib\nimportlib.import_module("shutil").rmtree("data")\n'),
    (
        "python",
        'import sqlite3\nsqlite3.connect("runs.db").execute("DELETE FROM runs")\n',
    ),
    ("python", 'import zipfile\nzipfile.ZipFile("out.zip", "w").close()\n'),
    ("python", 'import tarfile\ntarfile.open("out.tar", "w").close()\n'),
    ("r", 'unlink ("scratch", recursive = TRUE)\n'),
    ("r", 'save(fit, file = "fit.RData")\n'),
    ("r", 'dir.create("out")\n'),
    ("r", 'file.create("done.flag")\n'),
    ("r", 'cat("x", file = "log.txt")\n'),
    ("r", 'readr::write_csv(df, "out.csv")\n'),
    ("r", 'data.table::fwrite(df, "out.csv")\n'),
    ("r", 'sink("log.txt")\n'),
)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Open on today's code: the replay gate is a deny list, and a Cell that "
        "deletes through importlib or writes with R's save()/dir.create()/"
        "readr::write_csv -- or calls unlink with a space before the "
        "parenthesis -- is classified replay-safe."
    ),
)
@given(cell=st.sampled_from(_UNNAMED_SIDE_EFFECTS))
@example(cell=("r", 'unlink ("scratch", recursive = TRUE)\n'))
@example(
    cell=(
        "python",
        'import importlib\nimportlib.import_module("shutil").rmtree("data")\n',
    )
)
def test_a_cell_that_writes_deletes_or_sends_is_never_replay_safe(cell):
    """A Cell that writes, deletes or sends -- through whichever module,
    package or spelling -- is never replay-safe.

    Generalises: (open; the rule 4f6627023 applied to the names it listed).
    """

    language, code = cell
    assert replay_safety_error(code, language=language) is not None, code
