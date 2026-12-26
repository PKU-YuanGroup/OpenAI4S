"""The standard-library book must describe the API that exists.

`scripts/build_std_book.py` reads every signature, description, tool schema
and command option of the book from the package, so those cannot go stale.
What can is the part written by hand in `docs/std/`: which group a `host`
function is listed under, the Chinese text of each item, and the examples.

The first test runs the script's own `--check` against the tree. The ones
after it hold `--check` itself to account: each takes a copy of `docs/std/`,
makes one of the mistakes the check exists for, and requires the check to name
it. A gate that is only ever seen passing has not been shown to work.

The last group builds the site and follows every link in it.
"""

from __future__ import annotations

import html
import importlib.util
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Iterator

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "build_std_book.py"
BOOK = ROOT / "docs" / "std"


def _run(
    *args: str, data_dir: Path, book: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run the script the way a person would, away from any real data dir."""
    env = dict(os.environ)
    env["OPENAI4S_DATA_DIR"] = str(data_dir)
    env["OPENAI4S_SKIP_DOTENV"] = "1"
    command = [sys.executable, str(SCRIPT), *args]
    if book is not None:
        command += ["--book", str(book)]
    return subprocess.run(
        command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=180
    )


@pytest.fixture()
def book_copy(tmp_path: Path) -> Path:
    copy = tmp_path / "std"
    shutil.copytree(BOOK, copy)
    return copy


def _problems(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [
        line.removeprefix("std book: ")
        for line in result.stderr.splitlines()
        if line.startswith("std book: ") and "problem(s)" not in line
    ]


# --------------------------------------------------------------------------
# The tree
# --------------------------------------------------------------------------


def test_the_book_matches_the_api(tmp_path: Path) -> None:
    result = _run("--check", data_dir=tmp_path / "data")
    assert result.returncode == 0, (
        "docs/std/ has fallen behind the API. Fix what is listed, then rerun "
        "`uv run python scripts/build_std_book.py --check`:\n" + result.stderr
    )


# --------------------------------------------------------------------------
# The check, made to fail
# --------------------------------------------------------------------------


def test_a_translation_written_against_older_english_is_named(
    tmp_path: Path, book_copy: Path
) -> None:
    zh = book_copy / "zh.md"
    text = zh.read_text(encoding="utf-8")
    stamped = re.sub(
        r"(## host\.llm\n<!-- en: )[0-9a-f]{10}( -->)", r"\g<1>0000000000\g<2>", text
    )
    assert stamped != text, "zh.md has no stamped `host.llm` section to age"
    zh.write_text(stamped, encoding="utf-8")

    result = _run("--check", data_dir=tmp_path / "data", book=book_copy)

    problems = _problems(result)
    assert result.returncode == 1
    assert len(problems) == 1, problems
    assert "`host.llm` was written against an English description" in problems[0]
    assert "--restamp host.llm" in problems[0]


def test_restamp_records_that_a_translation_is_current_again(
    tmp_path: Path, book_copy: Path
) -> None:
    zh = book_copy / "zh.md"
    text = zh.read_text(encoding="utf-8")
    zh.write_text(
        re.sub(
            r"(## host\.llm\n<!-- en: )[0-9a-f]{10}( -->)",
            r"\g<1>0000000000\g<2>",
            text,
        ),
        encoding="utf-8",
    )

    restamped = _run(
        "--restamp", "host.llm", data_dir=tmp_path / "data", book=book_copy
    )
    assert restamped.returncode == 0, restamped.stderr
    assert zh.read_text(encoding="utf-8") == text

    unknown = _run(
        "--restamp", "host.no_such", data_dir=tmp_path / "data", book=book_copy
    )
    assert unknown.returncode == 1
    assert "matches no item" in unknown.stderr


def test_an_item_without_chinese_text_is_named(tmp_path: Path, book_copy: Path) -> None:
    zh = book_copy / "zh.md"
    text = zh.read_text(encoding="utf-8")
    without = re.sub(r"(?ms)^## host\.judge\n.*?(?=^## )", "", text, count=1)
    assert without != text
    zh.write_text(without, encoding="utf-8")

    result = _run("--check", data_dir=tmp_path / "data", book=book_copy)

    assert result.returncode == 1
    assert _problems(result) == ["zh.md: no section for `host.judge`"]


def test_a_section_for_something_that_does_not_exist_is_named(
    tmp_path: Path, book_copy: Path
) -> None:
    zh = book_copy / "zh.md"
    zh.write_text(
        zh.read_text(encoding="utf-8")
        + "\n## host.retired_function\n<!-- en: 0123456789 -->\n\n已经不存在的函数。\n",
        encoding="utf-8",
    )

    result = _run("--check", data_dir=tmp_path / "data", book=book_copy)

    assert result.returncode == 1
    assert _problems(result) == [
        "zh.md: section `host.retired_function` matches no item"
    ]


def test_a_function_the_book_does_not_place_is_named(
    tmp_path: Path, book_copy: Path
) -> None:
    path = book_copy / "book.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    for group in book["host_groups"]:
        group["items"] = [name for name in group["items"] if name != "judge"]
    book["host_groups"][0]["items"].append("retired_function")
    path.write_text(json.dumps(book, ensure_ascii=False), encoding="utf-8")

    result = _run("--check", data_dir=tmp_path / "data", book=book_copy)

    problems = _problems(result)
    assert result.returncode == 1
    assert any(p.startswith("host.judge is not in any group") for p in problems)
    assert any(
        "lists host.retired_function, which the SDK no longer defines" in p
        for p in problems
    )


def test_an_example_that_no_longer_fits_its_signature_is_named(
    tmp_path: Path, book_copy: Path
) -> None:
    examples = book_copy / "examples.md"
    text = examples.read_text(encoding="utf-8")
    broken = re.sub(
        r"(?ms)^## host\.read_file\n.*?(?=^## )",
        "## host.read_file\n\n```python\n"
        'page = host.read_file("notes.md", lines=40)\n'
        'host.read_whole_file("notes.md")\n'
        "host.write_file()\n"
        "```\n\n",
        text,
        count=1,
    )
    assert broken != text
    examples.write_text(broken, encoding="utf-8")

    result = _run("--check", data_dir=tmp_path / "data", book=book_copy)

    problems = _problems(result)
    assert result.returncode == 1
    assert (
        "examples.md: `host.read_file`: host.read_file() has no parameter `lines`"
        in problems
    )
    assert (
        "examples.md: `host.read_file`: host.read_whole_file does not exist" in problems
    )
    assert (
        "examples.md: `host.read_file`: host.write_file() is missing required `path`"
        in problems
    )


def test_a_function_without_an_example_is_named(
    tmp_path: Path, book_copy: Path
) -> None:
    examples = book_copy / "examples.md"
    text = examples.read_text(encoding="utf-8")
    without = re.sub(r"(?ms)^## host\.glob\n.*?(?=^## )", "", text, count=1)
    assert without != text
    examples.write_text(without, encoding="utf-8")

    result = _run("--check", data_dir=tmp_path / "data", book=book_copy)

    assert result.returncode == 1
    assert _problems(result) == ["examples.md: no example for `host.glob`"]


# --------------------------------------------------------------------------
# The built site
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def site(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("std-book")
    out = base / "site"
    result = _run("--out", str(out), data_dir=base / "data")
    assert result.returncode == 0, result.stderr
    return out


def _pages(site: Path) -> dict[str, str]:
    return {
        path.relative_to(site).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(site.rglob("*.html"))
    }


def test_both_languages_have_the_same_pages(site: Path) -> None:
    pages = _pages(site)
    english = {name for name in pages if not name.startswith("zh/")}
    chinese = {name.removeprefix("zh/") for name in pages if name.startswith("zh/")}
    assert english == chinese
    assert {"index.html", "all.html", "host/index.html", "tools/index.html"} <= english
    assert 'lang="zh-CN"' in pages["zh/index.html"]
    assert 'lang="en"' in pages["index.html"]


def test_every_link_in_the_site_lands(site: Path) -> None:
    pages = _pages(site)
    ids = {
        name: set(re.findall(r'\bid="([^"]+)"', text)) for name, text in pages.items()
    }
    broken: list[str] = []
    for name, text in pages.items():
        for raw in re.findall(r'\b(?:href|src)="([^"]+)"', text):
            target = html.unescape(raw)
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            path, _, anchor = target.partition("#")
            path = path.partition("?")[0]
            resolved = (
                posixpath.normpath(posixpath.join(posixpath.dirname(name), path))
                if path
                else name
            )
            if not (site / resolved).is_file():
                broken.append(f"{name}: {target} -> no file {resolved}")
            elif anchor and resolved in ids and anchor not in ids[resolved]:
                broken.append(f"{name}: {target} -> no id {anchor!r} in {resolved}")
    assert not broken, "\n".join(broken[:40])


def test_search_finds_every_host_function_in_both_languages(site: Path) -> None:
    book = json.loads((BOOK / "book.json").read_text(encoding="utf-8"))
    functions = {
        f"host.{name}" for group in book["host_groups"] for name in group["items"]
    }
    for language in ("en", "zh"):
        text = (site / f"search-index.{language}.js").read_text(encoding="utf-8")
        entries = json.loads(
            text.removeprefix("window.STD_INDEX=").rstrip().rstrip(";")
        )
        names = {entry["n"] for entry in entries}
        assert functions <= names, sorted(functions - names)
        for entry in entries:
            page = entry["u"].partition("#")[0]
            prefix = "" if language == "en" else "zh/"
            assert (site / (prefix + page)).is_file(), entry


def _visible(page: str) -> str:
    """What a reader sees of a page, on one line."""
    shown = re.sub(r"(?s)<(script|style)\b.*?</\1>", "", page)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", "", shown)).split())


def test_the_collect_pages_tell_every_child_from_no_child(site: Path) -> None:
    pages = _pages(site)
    for name, every, none in (
        (
            "host/fn.collect.html",
            "Leave it out, or pass None, to collect every direct child: host.collect().",
            "An empty list collects none: it returns an empty result at once, "
            "without waiting.",
        ),
        (
            "zh/host/fn.collect.html",
            "省略它或传 None 时收集全部直接子智能体，即 host.collect()。",
            "传空列表时一个都不收集：立即返回空结果，不等待。",
        ),
        (
            "tools/tool.collect_children.html",
            "Omit child_ids to collect every direct child;",
            "an empty list collects none and returns at once.",
        ),
        (
            "zh/tools/tool.collect_children.html",
            "省略 child_ids 时收集全部直接子智能体；",
            "传空列表时一个都不收集，立即返回。",
        ),
    ):
        text = _visible(pages[name])
        assert every in text, name
        assert none in text, name


def test_a_rebuild_refuses_a_directory_it_did_not_write(tmp_path: Path) -> None:
    foreign = tmp_path / "webroot"
    foreign.mkdir()
    (foreign / "index.html").write_text("someone else's site", encoding="utf-8")

    result = _run("--out", str(foreign), data_dir=tmp_path / "data")

    assert result.returncode != 0
    assert "refusing to replace it" in result.stderr
    assert (foreign / "index.html").read_text(encoding="utf-8") == "someone else's site"


# --------------------------------------------------------------------------
# The pure helpers
# --------------------------------------------------------------------------


@pytest.fixture(scope="module")
def script() -> Iterator[ModuleType]:
    """The script as a module. Nothing here imports `openai4s` through it."""
    name = "_std_book_under_test"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve annotations through it
    try:
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.modules.pop(name, None)


def test_the_digest_ignores_rewrapping_and_nothing_else(script: ModuleType) -> None:
    assert script.digest("Read a file.\n\nReturns a dict.") == script.digest(
        "Read  a file. Returns\na dict."
    )
    assert script.digest("Read a file.") != script.digest("Read a file!")
    assert script.digest("limit is 20") != script.digest("limit is 200")


def test_internal_ticket_ids_are_not_shown(script: ModuleType) -> None:
    assert (
        script.public_text("One line on the file (G-105), shown beside it.")
        == "One line on the file, shown beside it."
    )
    assert script.public_text("R2-10: a model writes this.") == "A model writes this."
    assert script.public_text("inputs (H-77) names files") == "inputs names files"
    # Not everything in brackets or with a hyphen is a ticket.
    kept = "Returns (count, artifacts) for step-2 and UTF-8 text."
    assert script.public_text(kept) == kept


def test_the_summary_is_the_first_sentence(script: ModuleType) -> None:
    assert (
        script.summary_of("Read a workspace file. Returns {content,...}.")
        == "Read a workspace file."
    )
    assert (
        script.summary_of("Resolve `a.b` first, e.g. by id. Then the rest.")
        == "Resolve `a.b` first, e.g. by id."
    )
    assert (
        script.summary_of("读取工作区中的一个文件。返回一个字典。")
        == "读取工作区中的一个文件。"
    )
    assert script.summary_of("Three modes:\n\n- one") == "Three modes"


def test_a_heading_inside_a_code_fence_is_code(
    tmp_path: Path, script: ModuleType
) -> None:
    path = tmp_path / "examples.md"
    path.write_text(
        "# Title\n\n## host.a\n\n```python\n## not a section\nx = 1\n```\n\n## host.b\n\ntext\n",
        encoding="utf-8",
    )
    sections = script.read_sections(path)
    assert list(sections) == ["host.a", "host.b"]
    assert "## not a section" in sections["host.a"]
    assert script.read_examples(path)["host.a"] == [
        ("python", "## not a section\nx = 1")
    ]


@pytest.mark.stubbed_backend
def test_the_collect_examples_run_and_an_empty_filter_waits_for_nobody(
    tmp_path: Path, script: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`host.collect`'s two examples, run as Cells over real delegation.

    The first collects every child. The second passes on a filter that by then
    matches none, while children it did not ask for are unfinished.
    """
    import openai4s.agent.loop as loop_mod
    from openai4s.agent.delegation import DelegationRunner
    from openai4s.config import get_config
    from openai4s.kernel import Kernel
    from openai4s.store import get_store
    from tests.test_delegation_runtime import (
        _controlled_collect_children,
        _steered_dispatcher,
        _submitted,
        _WatchedFuture,
    )

    examples = script.read_examples(BOOK / "examples.md")["host.collect"]
    assert len(examples) == 2, "one example for every child, one for a filter"
    (_, every_child), (_, a_filter) = examples

    monkeypatch.setattr(loop_mod.Agent, "run", lambda self, task: _submitted())
    cfg = get_config()
    parent = get_store(cfg.db_path).new_frame(kind="turn", project_id="default")
    runner = DelegationRunner(cfg)
    dispatcher = _steered_dispatcher(runner, cfg, parent, tmp_path)
    others = []
    try:
        with Kernel(dispatcher=dispatcher, cwd=str(tmp_path)) as kernel:
            first = kernel.execute(every_child)
            assert first["error"] is None, first
            assert first["stdout"].startswith("3 sub-agents · 3 completed\n")

            others = _controlled_collect_children(runner, 2, _WatchedFuture)
            others[0].status = "pending"  # still waiting for a free slot
            second = kernel.execute(a_filter)
            assert second["error"] is None, second
            assert second["stdout"].startswith("0 sub-agents · 0 completed\n")
            assert [child.future.uses for child in others] == [[], []]

            # Once `results` holds those two, the same filter does name them.
            third = kernel.execute("results = host.collect(timeout=0)\n" + a_filter)
            assert third["error"] is None, third
            assert third["stdout"].startswith("2 sub-agents · 0 completed")
            assert all("result" in child.future.uses for child in others)
    finally:
        for child in others:
            child.future.set_result(None)
        runner.close()


def test_docstring_layout_is_kept(script: ModuleType) -> None:
    renderer = script.Markdown(lambda code, following: None, lambda key: None)
    rendered = renderer.render(
        "Prefer a structured probe::\n\n"
        '    {"kind": "path_exists"}\n\n'
        "Parameters:\n\n"
        "  intent — REQUIRED one-line title;\n"
        "    shown on the card.\n"
        "  command — the script.\n\n"
        "Pass **kwargs through.",
        mode="doc",
    )
    assert "<p>Prefer a structured probe:</p>" in rendered
    assert "{&quot;kind&quot;: &quot;path_exists&quot;}" in rendered
    assert "<dt><code>intent</code></dt>" in rendered
    assert "REQUIRED one-line title; shown on the card." in rendered
    assert "<dt><code>command</code></dt>" in rendered
    # A docstring's ** is Python, not emphasis.
    assert "Pass **kwargs through." in rendered
    assert "<strong>" not in rendered


def test_a_link_around_code_is_a_link_and_code_that_looks_like_one_is_not(
    script: ModuleType,
) -> None:
    renderer = script.Markdown(
        lambda code, following: None,
        lambda key: "host/index.html" if key == "host" else None,
    )
    assert (
        renderer.inline("See [`host`](std:host).", mode="md")
        == 'See <a href="host/index.html"><code>host</code></a>.'
    )
    assert (
        renderer.inline("Call `rows[0](x)` here.", mode="md")
        == "Call <code>rows[0](x)</code> here."
    )
    with pytest.raises(SystemExit, match="std:nowhere"):
        renderer.inline("[gone](std:nowhere)", mode="md")


@pytest.mark.parametrize(
    "code",
    [
        'answer = host.llm("Summarise", max_tokens=200)  # one call\n',
        'text = f"{len(rows)} rows"\nfor row in rows:\n    print(row["id"])',
        "def broken(:\n    pass",
        'x = """never closed',
    ],
)
def test_highlighting_changes_no_character_of_the_code(
    script: ModuleType, code: str
) -> None:
    highlighted = script.highlight_python(code)
    assert html.unescape(re.sub(r"<[^>]+>", "", highlighted)) == code
