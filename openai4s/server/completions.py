"""User-visible projections for control actions and structured completion."""

from __future__ import annotations

import ast
import csv
import io
import json
import os
import posixpath
import re
import stat
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from openai4s.agent.actions import (
    Action,
    CodeCell,
    NativeToolBatch,
    is_completion_only_cell,
)
from openai4s.artifact_paths import artifact_role
from openai4s.server.pipeline_wrapup import PIPELINE_KEY, declared_script
from openai4s.server.project_facts import FACTS_KEY
from openai4s.server.urls import artifact_version_url, completion_artifact_url
from openai4s.storage.artifacts import ARTIFACT_KIND_NAMES, kind_by_name

_CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
_SUMMARY_KEYS = (
    "summary",
    "answer",
    "conclusion",
    "message",
    "result",
    "摘要",
    "结论",
    "回答",
)
_FINDING_KEYS = ("findings", "key_findings", "发现", "关键发现")
_METRIC_KEYS = ("metrics", "measurements", "指标", "测量结果")
_LIMITATION_KEYS = ("limitations", "caveats", "限制", "局限性")
_ARTIFACT_KEYS = {"artifact", "artifacts", "report_file", "file", "files"}
#: H-18: the table the user asked for, shown in the answer body.
_MAIN_TABLE_KEY = "main_table"
#: Reads a delimited table by workspace path: ``(rows, cut)``, where ``rows``
#: starts with the header and ``cut`` says the file was longer than was read.
TableReader = Callable[[str], "tuple[list[list[str]], bool] | None"]
_STRUCTURED_KEYS = set(
    (
        *_SUMMARY_KEYS,
        *_FINDING_KEYS,
        *_METRIC_KEYS,
        *_LIMITATION_KEYS,
        _MAIN_TABLE_KEY,
        PIPELINE_KEY,
        # H-46: saved as memories and shown as `memory` steps, not here.
        FACTS_KEY,
    )
)
_ERROR_SECTION = re.compile(
    r"(?:^|\n)ERROR(?P<annotated> \(cell line \d+\))?:\n"
    r"(?P<body>.*?)(?=\n\[system\]|\n\[usage|\Z)",
    re.DOTALL,
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|token|secret|password|authorization)\b"
    r"(\s*[:=]\s*)([^\s,;]+)"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]+")


def response_language(text: Any) -> str:
    """Choose the deterministic fallback language from the user's text."""
    return "zh" if _CJK.search(str(text or "")) else "en"


#: Why a turn ended ``cancelled``. ``user`` covers an explicit Stop over REST
#: or the socket; ``auto_budget`` is an Auto Mode budget denial, which ends the
#: turn through the same cancel signal but was nobody's Stop.
CANCEL_REASONS = ("user", "auto_budget")


def cancellation_marker(reason: str, language: str = "en") -> str:
    """The durable, user-visible line that closes a cancelled turn.

    A turn stopped mid-Cell otherwise reopens with nothing after the
    in-progress narration ("... am running it now"), which is a claim that
    the stopped cell is still running.
    """
    zh = language == "zh"
    if reason == "auto_budget":
        return (
            "_已停止：已达到自动模式预算。_"
            if zh
            else "_Stopped: the Auto Mode budget was reached._"
        )
    return "_已由用户停止。_" if zh else "_Stopped by user._"


def llm_retry_notice(error: Any, attempt: int, language: str = "en") -> str:
    """The live line shown while a failed model request is being sent again.

    Without it a retry is indistinguishable from a hang: the turn just sits
    there for the backoff and the second attempt. Built from the error's
    class and status only, never from its text.
    """
    from openai4s.llm.models import ResponseHeaderTimeoutError, llm_failure_code

    zh = language == "zh"
    count = max(2, int(attempt))
    if llm_failure_code(error) == "llm_stream_timeout":
        return (
            f"_模型长时间没有返回数据，正在重新请求（第 {count} 次）…_"
            if zh
            else f"_The model sent nothing for too long; asking again (attempt {count})…_"
        )
    if isinstance(error, ResponseHeaderTimeoutError):
        # Sent again once only: the provider may already be working on the
        # first request, which is why this is not retried like a busy service.
        return (
            f"_模型服务收到请求后长时间没有响应，正在重新发送一次（第 {count} 次）…_"
            if zh
            else "_The model service has not answered the request for too long; "
            f"sending it once more (attempt {count})…_"
        )
    if getattr(error, "status", None) is not None:
        return (
            f"_模型服务暂时繁忙，正在重试（第 {count} 次）…_"
            if zh
            else f"_The model service is busy; retrying (attempt {count})…_"
        )
    return (
        f"_与模型服务的连接中断，正在重试（第 {count} 次）…_"
        if zh
        else f"_The connection to the model was interrupted; retrying (attempt {count})…_"
    )


def action_narration(
    action: Action | None, language: str = "en", *, opening: bool = True
) -> str:
    """Describe an action without inventing reasoning or scientific results.

    ``opening`` is whether this is the first action of the run. "I am ...
    first, then ..." only reads right there; repeated mid-task it looked as
    if the analysis had started over (CHAT-4).
    """
    zh = language == "zh"
    if isinstance(action, CodeCell):
        # This is explicitly an in-progress status, never a result claim.  It
        # prevents long scientific cells from leaving the conversation blank
        # while the replace-in-place Notebook draft and kernel execution run.
        # A protocol-only submit cell stays silent because its structured
        # completion projection is the user-facing result.
        if is_completion_only_cell(action):
            return ""
        label = "R" if action.language == "r" else "Python"
        # SCI-35: "an R cell", not "a R cell".
        article = "an" if label == "R" else "a"
        return (
            f"我已经准备好一个 {label} 单元，正在执行；真实输出会持续记录到 Notebook。"
            if zh
            else f"I have prepared {article} {label} cell and am running it now; its actual output will be recorded in the Notebook."
        )
    if not isinstance(action, NativeToolBatch) or not action.calls:
        return ""

    names = {call.name for call in action.calls}
    if len(action.calls) > 1:
        return (
            f"我正在执行 {len(action.calls)} 个相关步骤，并会根据返回结果继续分析。"
            if zh
            else f"I am running {len(action.calls)} related steps and will continue from their returned results."
        )
    name = action.calls[0].name
    if name == "web_search":
        if not opening:
            return "我正在检索相关来源。" if zh else "I am searching relevant sources."
        return (
            "我先检索相关来源，随后会说明检索结果如何影响下一步分析。"
            if zh
            else "I am searching relevant sources first, then I will explain how the results affect the next analysis step."
        )
    if name == "web_fetch":
        return (
            "我正在读取并核对这个来源中的关键证据。"
            if zh
            else "I am reading this source and checking its key evidence."
        )
    if names & {"write_file", "edit_file"}:
        return (
            "我正在保存阶段性结果，写出的文件会加入 Artifacts。"
            if zh
            else "I am saving the current results; written files will be added to Artifacts."
        )
    if names & {"read_text_file", "list_dir", "glob_files", "content_search"}:
        if not opening:
            return (
                "我正在查看相关文件和数据。"
                if zh
                else "I am looking at the relevant files and data."
            )
        return (
            "我先检查相关文件和数据，再根据实际内容继续分析。"
            if zh
            else "I am inspecting the relevant files and data before continuing from their actual contents."
        )
    if names & {"write_todos", "update_plan_step"}:
        return "我正在更新计划。" if zh else "I am updating the plan."
    if names & {"env_list", "env_use", "env_create"}:
        return (
            "我正在准备适合这一步分析的运行环境。"
            if zh
            else "I am preparing the appropriate runtime environment for this analysis step."
        )
    return (
        "我正在执行下一步，并会把关键结果反馈在对话中。"
        if zh
        else "I am running the next step and will report its key result in the conversation."
    )


def narration_paths(workspace: Any, data_dir: Any) -> tuple[tuple[str, str], ...]:
    """The session workspace (shown as ``.``) and the data directory (shown
    as ``<data_dir>``), in each spelling a cell may print, longest first.

    The labels are the session package's own (`_redact_local_paths`).
    """
    pairs: list[tuple[str, str]] = []
    for root, label in ((workspace, "."), (data_dir, "<data_dir>")):
        if not root:
            continue
        path = Path(root).expanduser()
        for spelling in {str(path), str(path.resolve())}:
            if len(Path(spelling).parts) > 1:
                pairs.append((spelling, label))
    return tuple(sorted(pairs, key=lambda pair: len(pair[0]), reverse=True))


def _relabel_local_paths(text: str, local_paths: Iterable[tuple[str, str]]) -> str:
    labels = dict(local_paths)
    if not labels or not text:
        return text
    pattern = re.compile(
        r"(?<![\w.-])(?:"
        + "|".join(re.escape(prefix) for prefix in labels)
        + r")(?=[/\\\s\"'),;:\]}]|$)"
    )
    return pattern.sub(lambda match: labels[match.group(0)], text)


def outcome_narration(
    action: Action | None,
    outcome: Any,
    language: str = "en",
    *,
    had_public_prose: bool = False,
    local_paths: Iterable[tuple[str, str]] = (),
) -> str:
    """Project a real execution outcome without exposing code or reasoning.

    Error text is reduced to one bounded, redacted exception headline.  A
    successful code turn always gets a short deterministic post-execution
    notice unless that Cell itself completed the task.  Pre-action model prose
    can only describe intent; it is never evidence that the Cell succeeded.

    ``local_paths`` (from `narration_paths`) shortens this machine's absolute
    paths before anything is cut or quoted; the Notebook keeps the real output.
    """
    if not isinstance(action, CodeCell):
        return ""
    if getattr(outcome, "stop_reason", None) == "cancelled":
        return ""

    observation = _relabel_local_paths(
        str(getattr(outcome, "observation", "") or ""), local_paths
    )
    error = _error_headline(observation)
    zh = language == "zh"
    refusal = _host_refusal(error) if error else None
    if refusal is not None:
        return _refusal_narration(refusal, zh)
    if error:
        missing = _missing_package_hint(error, zh)
        if missing:
            return (
                f"这个单元运行出错：`{error}`。{missing}"
                if zh
                else f"This cell failed: `{error}`. {missing}"
            )
        # H-29: the fact only. Whether the agent tries again is for the
        # narration after it to say; an intended error is not retried.
        return (
            f"这个单元运行出错：`{error}`。" if zh else f"This cell failed: `{error}`."
        )
    if getattr(outcome, "completion", None) is not None:
        return ""

    # A cell that only keeps the session's books (plan, task list, runtime
    # environment) or registers a file it wrote used to be narrated as
    # "output:" plus its raw return dict, an absolute path included. One plain
    # line says what it did (CHAT-4).
    bookkeeping = (
        _only_host_calls(action.code, _NARRATED_CALLS)
        if action.language == "python"
        else ()
    )
    if bookkeeping:
        return _bookkeeping_narration(
            bookkeeping, _section_body(observation, "stdout:"), zh
        )

    # "No exception" is not "success": a cell whose subprocess exited 1 used
    # to be narrated as "completed successfully", and the narration carried
    # no output, so every result had to be dug out of the Notebook. Say the
    # cell finished, show the first lines it printed, and flag stderr.
    stdout = _section_body(observation, "stdout:")
    # A long stdout reaches the model as a head, an omission marker and a
    # tail; counting that preview's lines reported "160 lines" for 3001. Show
    # only the head, and give the real size the marker states.
    omitted = _OMITTED_MARKER.search(stdout)
    total_chars = omitted.group(1) if omitted else None
    if omitted:
        stdout = stdout[: omitted.start()].rstrip()
    stderr_lines = _line_count(_section_body(observation, "stderr:"))
    stdout_lines = _line_count(stdout)
    parts: list[str] = []
    if stdout_lines:
        shown = min(stdout_lines, _PREVIEW_LINES)
        if total_chars:
            shown = -1  # never "the whole output" when the model saw a cut
        if zh:
            parts.append(
                "单元已运行结束，输出："
                if shown == stdout_lines
                else "单元已运行结束，输出的前几行："
            )
        else:
            parts.append(
                "The cell finished. Output:"
                if shown == stdout_lines
                else "The cell finished. First lines of its output:"
            )
        parts.append("```text\n" + _output_preview(stdout) + "\n```")
        if total_chars:
            parts.append(
                f"（输出很长，共 {total_chars} 个字符，完整输出在 Notebook。）"
                if zh
                else f"(The output is long: {total_chars} characters in total; the "
                "full output is in the Notebook.)"
            )
        elif shown < stdout_lines:
            parts.append(
                f"（共 {stdout_lines} 行，完整输出在 Notebook。）"
                if zh
                else f"({stdout_lines} lines in total; the full output is in the Notebook.)"
            )
    elif stderr_lines:
        parts.append("单元已运行结束。" if zh else "The cell finished.")
    else:
        parts.append(
            "单元已运行结束，没有输出。" if zh else "The cell finished with no output."
        )
    if stderr_lines:
        parts.append(
            f"另有 stderr {stderr_lines} 行，可能包含警告或错误，请在 Notebook 查看。"
            if zh
            else f"It also wrote {stderr_lines} stderr line(s), which may contain "
            "warnings or errors; see the Notebook."
        )
    return "\n".join(parts)


_MISSING_MODULE = re.compile(r"No module named '(?P<module>[A-Za-z_][\w.]*)'")
_MISSING_R_PACKAGE = re.compile(
    r"there is no package called [‘'`\"](?P<package>[A-Za-z][\w.]*)[’'`\"]"
)
#: Import names whose package is called something else ("Bio" is installed as
#: biopython): a newcomer cannot guess these from the error.
_PACKAGE_OF_MODULE = {
    "Bio": "biopython",
    "sklearn": "scikit-learn",
    "skimage": "scikit-image",
    "PIL": "pillow",
    "cv2": "opencv-python",
    "yaml": "pyyaml",
    "bs4": "beautifulsoup4",
    "dateutil": "python-dateutil",
    "Crypto": "pycryptodome",
    "docx": "python-docx",
    "pptx": "python-pptx",
}


def _missing_package_hint(error: str, zh: bool) -> str:
    """The next step for a cell that failed on a package it does not have.

    SCI-32: ``No module named 'Bio'`` and R's ``there is no package called
    'Seurat'`` were shown with no way forward, and nothing said that ``Bio``
    is installed as ``biopython``. Installing stays the agent's to ask for
    (owner decision 1); R has no installer in a session (decision 12).
    """
    match = _MISSING_MODULE.search(error)
    if match:
        module = match.group("module").split(".")[0]
        package = _PACKAGE_OF_MODULE.get(module, module)
        if zh:
            what = (
                f"`{module}` 由 `{package}` 包提供，当前环境没有安装。"
                if package != module
                else f"当前环境没有安装 `{package}` 包。"
            )
            return what + "智能体安装前会先询问你；也可以在 设置 → 计算 里安装。"
        what = (
            f"`{module}` is installed as the `{package}` package, which this "
            "environment does not have."
            if package != module
            else f"This environment does not have the `{package}` package."
        )
        return (
            what + " The agent asks before installing it; you can also install it "
            "in Settings → Compute."
        )
    match = _MISSING_R_PACKAGE.search(error)
    if match:
        package = match.group("package")
        # G-20: say whether the managed R environment would have it, and how
        # to build that (G-25: one button in Settings → Compute).
        from openai4s.kernel.environments import managed_r_provides

        if managed_r_provides(package):
            return (
                f"当前 R 环境没有 `{package}` 包。托管的 R 环境自带它：在 设置 → 计算 里点"
                "「构建托管的 R 环境」（会话里不安装 R 包）。"
                if zh
                else f"This R environment does not have the `{package}` package. The "
                "managed R environment includes it: build it with “Build managed R "
                "environment” in Settings → Compute (R packages are not installed from "
                "a session)."
            )
        return (
            f"当前 R 环境没有 `{package}` 包，托管的 R 环境里也没有它。会话里不安装 R 包："
            "在本机 R 里安装后，在会话选项的「运行环境」里选用那个 R。"
            if zh
            else f"This R environment does not have the `{package}` package, and the "
            "managed R environment does not include it either. R packages are not "
            "installed from a session: install it in your own R and select that R "
            "under Runtime environment in the session options."
        )
    return ""


#: The omission marker ``agent.runtime._budgeted`` puts into a long section.
_OMITTED_MARKER = re.compile(
    r"\n*\[\.\.\. [\d,]+ characters omitted \u2014 full ([\d,]+) chars[^\n]*"
)


#: A Cell that raised because a Host call in it was refused: the user denied
#: it, a rule or policy refused it, or the turn was stopped while it waited.
#: (`sdk/bash.py` words a bash refusal; the worker words every other Host one.)
_HOST_REFUSAL = re.compile(
    r"^(?:RuntimeError:\s*)?(?:bash:\s*|host\.[\w.]+ error:\s*)Permission denied:\s*"
    r"(?P<reason>.*?)(?:;\s*command was not executed)?\s*$"
)
_REFUSAL_PREFIXES = (
    "这个单元里需要批准的操作",
    "An action in this cell that needed approval",
)


def _host_refusal(headline: str) -> str | None:
    """The refusal's reason when ``headline`` is a Host refusal, else None."""

    match = _HOST_REFUSAL.match(headline or "")
    return match.group("reason").strip() if match else None


def _refusal_narration(reason: str, zh: bool) -> str:
    """A refusal is not a failure: no "this cell failed", no raw RuntimeError."""

    if reason == "turn cancelled":
        # The turn's own stop marker says what happened.
        return ""
    if reason == "approval timed out":
        return (
            "这个单元里需要批准的操作等待批准超时，没有执行。"
            if zh
            else "An action in this cell that needed approval timed out waiting for it and did not run."
        )
    if not reason or reason == "denied by user":
        return (
            "这个单元里需要批准的操作被你拒绝了，没有执行。智能体会据此调整下一步。"
            if zh
            else "An action in this cell that needed approval was declined by you and did not run. "
            "The agent will adjust its next step."
        )
    return (
        f"这个单元里需要批准的操作未获批准，没有执行（原因：{reason}）。智能体会据此调整下一步。"
        if zh
        else f"An action in this cell that needed approval was not approved and did not run "
        f"(reason: {reason}). The agent will adjust its next step."
    )


#: ``host`` calls that keep the session's books -- the task list, the plan,
#: the runtime environment -- rather than analyse anything.
_BOOKKEEPING_CALLS = frozenset(
    {
        "todo_write",
        "todo_read",
        "plan_update",
        "plan_read",
        "env.list",
        "env.list_dependencies",
        "env.use",
        "env.create",
    }
)
#: ``host`` calls that register a file the cell already wrote. Narrated like
#: bookkeeping; not bookkeeping for the notebook export, which keeps the cell.
_ARTIFACT_CALLS = frozenset({"save_artifact"})
_NARRATED_CALLS = _BOOKKEEPING_CALLS | _ARTIFACT_CALLS


def _host_call(node: ast.AST) -> str | None:
    """``env.list`` for ``host.env.list(...)``; None for anything else."""

    if not isinstance(node, ast.Call):
        return None
    parts: list[str] = []
    target = node.func
    while isinstance(target, ast.Attribute):
        parts.append(target.attr)
        target = target.value
    if isinstance(target, ast.Name) and target.id == "host" and parts:
        return ".".join(reversed(parts))
    return None


def bookkeeping_calls(code: str) -> tuple[str, ...]:
    """The bookkeeping ``host`` calls of a Python cell that does nothing else.

    Empty as soon as the cell computes or prints anything of its own: a cell
    is bookkeeping only when every statement is one of these calls, bare,
    printed, or assigned to a name that is then echoed.
    """

    return _only_host_calls(code, _BOOKKEEPING_CALLS)


def _only_host_calls(code: str, allowed: frozenset[str]) -> tuple[str, ...]:
    try:
        tree = ast.parse(code)
    except (SyntaxError, ValueError, TypeError, MemoryError, RecursionError):
        return ()  # R3-RUN-5: too deep to read is unparsed, not a crash
    calls: list[str] = []
    held: set[str] = set()
    for statement in tree.body:
        if (
            isinstance(statement, ast.Assign)
            and len(statement.targets) == 1
            and isinstance(statement.targets[0], ast.Name)
            and _host_call(statement.value) in allowed
        ):
            held.add(statement.targets[0].id)
            calls.append(str(_host_call(statement.value)))
            continue
        if not isinstance(statement, ast.Expr):
            return ()
        value = statement.value
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id == "print"
            and len(value.args) == 1
            and not value.keywords
        ):
            value = value.args[0]
        if isinstance(value, ast.Name) and value.id in held:
            continue
        name = _host_call(value)
        if name not in allowed:
            return ()
        calls.append(str(name))
    return tuple(calls)


_PACKAGE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_MAX_NAMED_PACKAGES = 6


def _echoed_result(stdout: str) -> dict:
    """The dict a bookkeeping call returned, when the cell echoed exactly it."""

    try:
        value = ast.literal_eval(stdout.strip())
    except (ValueError, SyntaxError, MemoryError, RecursionError):
        return {}
    return value if isinstance(value, dict) else {}


def _package_labels(names: Any, log: str) -> str:
    """``statsmodels 0.15.0, patsy`` -- names, with the version the log shows."""

    labels: list[str] = []
    for item in names if isinstance(names, list) else []:
        name = str(item.get("name") if isinstance(item, dict) else item)
        if not _PACKAGE_NAME.fullmatch(name):
            continue
        version = re.search(
            rf"(?im)^\s*\+ {re.escape(name)}==([0-9][\w.+!-]*)$"
            rf"|\b{re.escape(name)}-([0-9][\w.+!]*)",
            log,
        )
        found = (version.group(1) or version.group(2)) if version else ""
        labels.append(f"{name} {found}".strip())
    shown = labels[:_MAX_NAMED_PACKAGES]
    if len(labels) > len(shown):
        shown.append(f"+{len(labels) - len(shown)}")
    return ", ".join(shown)


#: A file name the chat repeats: one path segment, no markup.
_SHOWN_FILENAME = re.compile(r"[\w() +-][\w.() +-]{0,119}")


def _bookkeeping_line(name: str, result: dict, zh: bool) -> str:
    if name == "save_artifact":
        # Only the name: the result's `path` is this machine's snapshot.
        filename = str(result.get("filename") or "")
        if _SHOWN_FILENAME.fullmatch(filename):
            return (
                f"已登记产物 {filename}。"
                if zh
                else f"Registered the artifact {filename}."
            )
        return "已登记产物。" if zh else "Registered an artifact."
    if name == "todo_write":
        todos = result.get("todos")
        if isinstance(todos, list):
            done = sum(
                1
                for todo in todos
                if isinstance(todo, dict) and todo.get("status") == "completed"
            )
            return (
                f"更新了计划（{len(todos)} 步，完成 {done} 步）。"
                if zh
                else f"Updated the plan ({len(todos)} steps, {done} done)."
            )
        return "更新了计划。" if zh else "Updated the plan."
    if name == "plan_update":
        return "更新了计划进度。" if zh else "Updated the plan's progress."
    if name in {"todo_read", "plan_read"}:
        return "查看了当前计划。" if zh else "Checked the current plan."
    if name in {"env.list", "env.list_dependencies"}:
        environments = result.get("environments")
        if isinstance(environments, list):
            return (
                f"列出了 {len(environments)} 个环境。"
                if zh
                else f"Listed {len(environments)} environments."
            )
        return "列出了可用环境。" if zh else "Listed the available environments."
    if name == "env.use":
        env = result.get("env")
        label = str(env.get("name") or "") if isinstance(env, dict) else ""
        if _PACKAGE_NAME.fullmatch(label):
            return (
                f"已切换到 {label} 环境，下一个单元起生效。"
                if zh
                else f"Switched to the {label} environment, from the next cell on."
            )
        return "已切换运行环境。" if zh else "Switched the runtime environment."
    # env.create: an install into the kernel's environment. Only names and
    # versions are repeated; the result's log and interpreter path are not.
    log = str(result.get("log") or "")
    installed = _package_labels(result.get("installed"), log)
    failed = _package_labels(result.get("failed"), "")
    parts: list[str] = []
    if installed:
        parts.append(f"已安装 {installed}。" if zh else f"Installed {installed}.")
    if failed:
        parts.append(f"未能安装 {failed}。" if zh else f"Could not install {failed}.")
    if parts:
        return ("" if zh else " ").join(parts)
    if result.get("ok") is False:
        return (
            "安装没有完成，详情见 Notebook。"
            if zh
            else "The install did not complete; see the Notebook for details."
        )
    return "安装步骤已结束。" if zh else "The install step finished."


def _bookkeeping_narration(calls: tuple[str, ...], stdout: str, zh: bool) -> str:
    # Only the last value is echoed, so a result is matched to a call by its
    # own keys and every other call gets its plain line.
    result = _echoed_result(stdout)
    lines: list[str] = []
    for name in calls:
        line = _bookkeeping_line(name, result, zh)
        if line not in lines:
            lines.append(line)
    return ("" if zh else " ").join(lines)


_BOOKKEEPING_SENTENCE = (
    r"(?:更新了计划(?:（\d+ 步，完成 \d+ 步）)?。|更新了计划进度。|查看了当前计划。"
    r"|列出了 \d+ 个环境。|列出了可用环境。|已切换到 \S+ 环境，下一个单元起生效。"
    r"|已切换运行环境。|已安装 [A-Za-z0-9_.+, -]+。|未能安装 [A-Za-z0-9_.+, -]+。|安装步骤已结束。"
    r"|安装没有完成，详情见 Notebook。|已登记产物(?: [\w() +-][\w.() +-]*)?。"
    r"|Registered the artifact [\w() +-][\w.() +-]*\.|Registered an artifact\."
    r"|Updated the plan(?: \(\d+ steps, \d+ done\))?\.|Updated the plan's progress\."
    r"|Checked the current plan\.|Listed \d+ environments\."
    r"|Listed the available environments\."
    r"|Switched to the \S+ environment, from the next cell on\."
    r"|Switched the runtime environment\.|Installed [A-Za-z0-9_.+, -]+\."
    r"|Could not install [A-Za-z0-9_.+, -]+\.|The install step finished\."
    r"|The install did not complete; see the Notebook for details\.)"
)
_BOOKKEEPING_NARRATION = re.compile(
    rf"{_BOOKKEEPING_SENTENCE}(?: ?{_BOOKKEEPING_SENTENCE})*"
)


#: How much of a cell's stdout the chat repeats after it runs.
_PREVIEW_LINES = 6
_PREVIEW_LINE_CHARS = 200
_FENCE = "`" * 3


def _output_preview(stdout: str) -> str:
    lines = []
    for line in stdout.splitlines()[:_PREVIEW_LINES]:
        line = _BEARER.sub("Bearer <redacted>", line)
        line = _SECRET_ASSIGNMENT.sub(r"\1\2<redacted>", line)
        if len(line) > _PREVIEW_LINE_CHARS:
            line = line[: _PREVIEW_LINE_CHARS - 1] + "…"
        # A fence inside the output would close the block early.
        lines.append(line.replace(_FENCE, "'" * 3))
    return "\n".join(lines)


def completion_message(
    completion: Any,
    artifacts: Iterable[dict] = (),
    *,
    previous_text: str = "",
    language: str = "en",
    require_fallback: bool = True,
    trusted_delivery: bool = False,
    role_marks: Mapping[str, str] | None = None,
    answered_in_reply: bool = False,
    read_table: TableReader | None = None,
    review_findings: Iterable[Mapping[str, Any]] | None = None,
    ran_nothing: bool = False,
) -> str:
    """Render a submitted result into a durable, human-facing final message.

    ``role_marks`` is `Store.artifact_role_marks` for ``artifacts``: a role the
    server recorded wins over the filename (a plan's JSON is a process file).

    ``answered_in_reply`` says the reply that completed (a ``finalize_response``
    call) already streamed its own user-visible answer. Its summary and bullets
    can then only restate that answer, so nothing is rendered unless the
    completion carries findings, metrics, limitations or artifacts.

    ``read_table`` (`workspace_table_reader`) reads the CSV/TSV a
    ``main_table`` names by ``path``; without it only inline rows are shown.

    ``review_findings`` are the findings a review follow-up turn answers
    (``id``/``title``); such a turn ends with a correction note instead of
    the layout. ``ran_nothing`` (`turn_ran_nothing`) says the turn executed
    no cell and wrote no file: only its summary and main table are shown.
    """
    spec = completion if isinstance(completion, dict) else {}
    output = spec.get("output", completion)
    bullets = spec.get("completion_bullets") or []
    zh = language == "zh"
    previous = _normalized(previous_text)
    parts: list[str] = []

    summary = _summary_text(output)
    if summary and not _summary_already_visible(output, summary, previous):
        parts.append(summary)

    # H-18: the table the user asked for is the body of the answer, right
    # under its conclusion; the sections below only supplement it.
    table = _main_table(
        output.get(_MAIN_TABLE_KEY) if isinstance(output, dict) else None,
        read_table,
        zh,
    )
    if table and _normalized(table) not in previous:
        parts.append(table)

    findings_answered = [f for f in review_findings or () if isinstance(f, Mapping)]
    if findings_answered or ran_nothing:
        # H-20: a review follow-up said what changed with a second complete
        # "findings / metrics / limitations / completed / artifacts" layout,
        # and a plan or a formula answer -- nothing run, no file -- got a
        # completion summary appended under it. The former ends with a
        # correction note; the latter is its own reply, plus summary and
        # table when the reply had no text of its own.
        kept = [] if answered_in_reply else parts[: 1 if summary in parts else 0]
        if findings_answered:
            lines = _artifact_lines(
                artifacts,
                trusted_delivery=trusted_delivery,
                role_marks=role_marks,
                zh=zh,
            )
            kept.append(_correction_note(output, findings_answered, lines, zh))
        elif table and table in parts:
            kept.append(table)
        if kept:
            return "\n\n".join(kept)
        if previous or not require_fallback:
            return ""
        return "任务已完成。" if zh else "The task is complete."

    # G-104: an answer the model organised itself (paragraphs, headings, a
    # table) is the answer; the structured fields only add what it left out.
    organised = has_markdown_structure(summary) or bool(table)
    summary_said = _content_tokens(summary) if organised else set()
    structured = bool(table)
    for heading_en, heading_zh, keys in (
        ("Key findings:", "关键发现：", _FINDING_KEYS),
        ("Metrics:", "指标：", _METRIC_KEYS),
        ("Limitations:", "限制与局限：", _LIMITATION_KEYS),
    ):
        value = _first_value(output, keys)
        if organised and isinstance(value, (list, tuple)):
            value = [
                item
                for item in value
                if not _already_said(_compact_value(item), summary_said)
            ]
        # G-104: metrics are a table (never folded, owner rule).
        as_table = keys is _METRIC_KEYS and isinstance(value, dict)
        body = _metrics_table(value, zh) if as_table else _structured_body(value)
        structured = structured or bool(body)
        if body and _normalized(body) not in previous:
            heading = heading_zh if zh else heading_en
            parts.append(heading + ("\n\n" if as_table else "\n") + body)

    if not parts:
        fallback = _fallback_output_text(output)
        if fallback and _normalized(fallback) not in previous:
            parts.append(fallback)

    # SCI-15: "Completed work" was the third telling of the same identifiers,
    # after the summary and the findings. A bullet whose words those already
    # carry is left out; one that says something new stays.
    said = _content_tokens(" ".join([previous_text, *parts]))
    fresh_bullets = [
        str(item).strip()
        for item in bullets
        if str(item).strip()
        and _normalized(str(item)) not in previous
        and not _already_said(str(item), said)
    ]
    bullets_at = len(parts)  # the list goes here, once the artifacts are known

    # H-22: the script that reruns the whole analysis gets a line of its own
    # instead of sitting among the working files.
    artifacts = [item for item in artifacts if isinstance(item, dict)]
    script = declared_script(output)
    script_name = posixpath.basename(script.replace("\\", "/")) if script else ""
    is_pipeline = [
        bool(script_name)
        and posixpath.basename(str(item.get("filename") or "").replace("\\", "/"))
        == script_name
        for item in artifacts
    ]
    pipeline_lines = _artifact_lines(
        [item for item, hit in zip(artifacts, is_pipeline) if hit],
        trusted_delivery=trusted_delivery,
        role_marks=role_marks,
        zh=zh,
    )[:1]
    artifacts = [item for item, hit in zip(artifacts, is_pipeline) if not hit]
    artifact_lines = _artifact_lines(
        artifacts, trusted_delivery=trusted_delivery, role_marks=role_marks, zh=zh
    )
    if answered_in_reply and not structured and not artifact_lines + pipeline_lines:
        # CHAT-1: "你好，你是谁？" was answered in 819 characters and then
        # followed by a second message, "向用户介绍了 openai4s ...": the
        # summary paraphrased the reply in the third person, so no substring
        # check could catch it. The structured completion stays for audit.
        return ""
    # ART-8: scripts, logs and copies of inputs are how the result was made,
    # not the result; listing them with the figures and tables buried the
    # deliverables. They stay linked, on one line after the deliverables.
    deliverables = [item for item in artifact_lines if item[0] != "process"]
    process = [line for kind, line in artifact_lines if kind == "process"]
    # G-106: twelve files, ten of them CSVs, were listed flat. The primary
    # deliverables stay in the list; the rest fold under "Other files (n)".
    deliverables, others = _primary_split(deliverables, artifacts)
    if deliverables:
        heading = "产物：" if zh else "Artifacts:"
        # ART-1: the list was flat and newest-first, so the report sat among
        # twenty figures. Grouped once there is more than one kind to tell apart.
        groups = [
            (
                zh_label if zh else en_label,
                [ln for kind, ln in deliverables if kind == key],
            )
            for key, en_label, zh_label in _DELIVERABLE_GROUPS
        ]
        groups = [(label, links) for label, links in groups if links]
        if len(groups) > 1:
            body = "\n".join(
                f"- {label}\n" + "\n".join(f"  - {link}" for link in links)
                for label, links in groups
            )
        else:
            body = "\n".join(f"- {link}" for _kind, link in deliverables)
        parts.append(heading + "\n" + body)
    for _kind, line in pipeline_lines:
        parts.append(
            (
                "流程脚本（可整套重跑）："
                if zh
                else "Pipeline script (reruns the whole analysis): "
            )
            + line
        )
    if others:
        heading = (
            f"其他文件（{len(others)} 个）：" if zh else f"Other files ({len(others)}):"
        )
        parts.append(heading + "\n" + "\n".join(f"- {link}" for _k, link in others))
    if process:
        heading = (
            f"过程文件（脚本、日志、输入副本，{len(process)} 个）："
            if zh
            else f"Working files (scripts, logs, input copies; {len(process)}):"
        )
        parts.append(heading + " " + ("、" if zh else ", ").join(process))
    if others or process:
        # H-27: 33 files were written and no number on the screen was 33.
        # The rows above add up to this total.
        parts.append(
            _files_total(
                len(deliverables) + len(pipeline_lines), len(others), len(process), zh
            )
        )

    # CHAT-5: a direct answer -- one paragraph, nothing structured, no files --
    # is not followed by a "Completed work" list that only restates it. The
    # list stays whenever it says more than the paragraph does.
    direct = (
        bool(summary)
        and not structured
        and not artifact_lines + pipeline_lines
        and sum(len(item) for item in fresh_bullets) <= len(summary)
    ) or organised
    if fresh_bullets and not direct:
        heading = "完成内容：" if zh else "Completed work:"
        parts.insert(
            bullets_at,
            heading + "\n" + "\n".join(f"- {item}" for item in fresh_bullets),
        )

    if not parts and previous:
        return ""
    if not parts and require_fallback:
        return "任务已完成。" if zh else "The task is complete."
    return "\n\n".join(parts)


_WORD = re.compile(r"[a-z0-9][a-z0-9._'-]*")
_CJK_RUN = re.compile(r"[㐀-䶿一-鿿]+")
_FILLER_WORDS = frozenset(
    "the and with from into for its their this that was were are has have had "
    "via all each both".split()
)
#: The share of a bullet's words the message must already carry to drop it.
_ALREADY_SAID = 0.7


def _content_tokens(text: str) -> set[str]:
    """Words of three or more characters, and Chinese character pairs."""
    lowered = str(text or "").lower()
    tokens = {
        word.strip("._'-")
        for word in _WORD.findall(lowered)
        if len(word.strip("._'-")) >= 3 and word.strip("._'-") not in _FILLER_WORDS
    }
    for run in _CJK_RUN.findall(lowered):
        tokens.update(run[index : index + 2] for index in range(max(1, len(run) - 1)))
    return tokens


def _already_said(bullet: str, said: set[str]) -> bool:
    tokens = _content_tokens(bullet)
    return bool(tokens) and len(tokens & said) >= _ALREADY_SAID * len(tokens)


def unfinished_turns_since(messages: Iterable[dict]) -> int | None:
    """When the trailing run of turns that did not finish began, else ``None``.

    ``messages`` are a session's stored rows from before the current turn's
    user message. A turn is a user row and the assistant rows after it; it did
    not finish when one of them carries ``failure``, ``cancelled`` or
    ``interrupted`` metadata (R2-21: the closing line of a turn the daemon's
    restart ended), or when nothing answered it at all. The answer is the
    ``created_at`` of the first user row of the trailing unfinished turns.

    M-59: a task cut into three turns by two failures ended with a summary
    whose artifact list held only the third turn's files; the survival curve
    the user had asked for came from the second. The completion's artifact
    delta starts there instead.
    """
    rows = sorted(
        (row for row in messages if isinstance(row, dict)),
        key=lambda row: int(row.get("seq") or 0),
    )
    turns: list[list[Any]] = []  # [user created_at, answered, unfinished]
    for row in rows:
        if row.get("role") == "user":
            turns.append([row.get("created_at"), False, False])
            continue
        if not turns or row.get("role") != "assistant":
            continue
        turns[-1][1] = True
        metadata = row.get("metadata")
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except ValueError:
                metadata = None
        if isinstance(metadata, dict) and (
            metadata.get("failure")
            or metadata.get("cancelled")
            or metadata.get("interrupted")
        ):
            turns[-1][2] = True
    since: int | None = None
    for created_at, answered, unfinished in reversed(turns):
        if answered and not unfinished:
            break
        if isinstance(created_at, (int, float)) and not isinstance(created_at, bool):
            since = int(created_at)
    return since


def _summary_text(output: Any) -> str:
    if isinstance(output, str):
        return output.strip()
    if not isinstance(output, dict):
        if output is None:
            return ""
        return str(output).strip()
    for key in _SUMMARY_KEYS:
        value = output.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:4000]
        if isinstance(value, (int, float, bool)):
            return f"{key}: {value}"
    return ""


def _fallback_output_text(output: Any) -> str:
    """Keep legacy arbitrary outputs visible when no public fields exist."""
    if not isinstance(output, dict):
        return ""
    visible = {
        str(key): value
        for key, value in output.items()
        if key not in _ARTIFACT_KEYS and key not in _STRUCTURED_KEYS
    }
    if not visible or set(visible) <= {"ok", "status"}:
        return ""
    rendered = json.dumps(visible, ensure_ascii=False, indent=2, default=str)
    return f"```json\n{rendered[:4000]}\n```"


def _first_value(output: Any, keys: tuple[str, ...]) -> Any:
    if not isinstance(output, dict):
        return None
    for key in keys:
        value = output.get(key)
        if value not in (None, "", [], {}):
            return value
    return None


_MARKDOWN_BLOCK = re.compile(r"^\s*(?:#{1,6}\s|\|.*\||[-*+]\s|\d+[.)]\s|>\s)", re.M)


def has_markdown_structure(text: str) -> bool:
    """Whether ``text`` is organised Markdown: headings, lists, a table, a
    quote or more than one paragraph -- not one block of prose."""

    value = str(text or "").strip()
    return bool(value) and ("\n\n" in value or bool(_MARKDOWN_BLOCK.search(value)))


#: H-18: rows of a main table shown by default, and at most.
_MAIN_TABLE_ROWS = 20
_MAIN_TABLE_MAX_ROWS = 50
_MAIN_TABLE_MAX_COLUMNS = 12
_MAIN_TABLE_CELL_CHARS = 300
#: How much of a table file is read to project its first rows.
_TABLE_READ_BYTES = 1 << 20
_TABLE_DELIMITERS = {".csv": ",", ".tsv": "\t", ".tab": "\t"}


def _table_cell(value: Any) -> str:
    text = value if isinstance(value, str) else _compact_value(value)
    text = " ".join(str(text).split()).replace("|", "/")
    return text[:_MAIN_TABLE_CELL_CHARS] or " "


def _main_table(value: Any, read_table: TableReader | None, zh: bool) -> str:
    """H-18: ``main_table`` as a Markdown table, or "" when there is none.

    Inline ``columns`` + ``rows`` are shown as given (at most 50 rows); a
    ``path`` alone is read through ``read_table`` and its first ``max_rows``
    rows (default 20) are shown, with a line saying how many there are and
    where the rest is.
    """
    if not isinstance(value, Mapping):
        return ""
    limit = value.get("max_rows")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
        limit = _MAIN_TABLE_ROWS
    limit = min(limit, _MAIN_TABLE_MAX_ROWS)
    path = value.get("path")
    path = path.strip() if isinstance(path, str) and path.strip() else ""
    name = "`" + path.replace("`", "'")[:200] + "`" if path else ""
    columns = value.get("columns")
    header = (
        [_table_cell(item) for item in columns]
        if isinstance(columns, list) and columns
        else []
    )
    rows = [row for row in value.get("rows") or [] if isinstance(row, list)]
    total: int | None = None
    cut = False
    if rows:
        limit = _MAIN_TABLE_MAX_ROWS
        total = len(rows)
    elif path and read_table is not None:
        try:
            read = read_table(path)
        except Exception:  # noqa: BLE001 - an unreadable file shows its name
            read = None
        if read and read[0]:
            table_rows, cut = read
            header = header or [_table_cell(item) for item in table_rows[0]]
            rows = table_rows[1:]
            total = len(rows)
    if not header and rows:
        header, rows = [_table_cell(item) for item in rows[0]], rows[1:]
        total = len(rows)
    if not header or not rows:
        if not path:
            return ""
        return f"表格见 {name}。" if zh else f"The table is in {name}."
    header = header[:_MAIN_TABLE_MAX_COLUMNS]
    width = len(header)
    lines: list[str] = []
    title = value.get("title")
    if isinstance(title, str) and title.strip():
        lines.append("**" + " ".join(title.split()).replace("*", "")[:200] + "**\n")
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + " --- |" * width)
    shown = rows[:limit]
    for row in shown:
        cells = [_table_cell(item) for item in row[:width]]
        cells += ["—"] * (width - len(cells))
        lines.append("| " + " | ".join(cells) + " |")
    note = ""
    if cut and name:
        note = (
            f"（这里显示前 {len(shown)} 行，完整表格见 {name}。）"
            if zh
            else f"(The first {len(shown)} rows; the full table is in {name}.)"
        )
    elif total is not None and len(shown) < total:
        where = (
            (f"，完整表格见 {name}" if zh else f"; the full table is in {name}")
            if name
            else ""
        )
        note = (
            f"（共 {total} 行，这里显示前 {len(shown)} 行{where}。）"
            if zh
            else f"({total} rows; the first {len(shown)} are shown{where}.)"
        )
    elif name and value.get("rows"):
        note = f"（完整表格见 {name}。）" if zh else f"(The full table is in {name}.)"
    text = "\n".join(lines)
    return text + ("\n\n" + note if note else "")


#: H-20: how a review follow-up reports each finding, by ``review_outcomes``.
_OUTCOME_LABELS = {
    "fixed": ("fixed", "已修正"),
    "not_reproduced": ("did not reproduce", "未能复现"),
    "unresolved": ("unresolved", "未解决"),
}


def _correction_note(
    output: Any,
    findings: list[Mapping[str, Any]],
    artifact_lines: list[tuple[str, str]],
    zh: bool,
) -> str:
    """H-20: finding -> what was done -> files changed, nothing else."""

    reported: dict[int, Mapping[str, Any]] = {}
    raw = output.get("review_outcomes") if isinstance(output, Mapping) else None
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, Mapping) and isinstance(item.get("finding"), int):
            reported.setdefault(item["finding"], item)
    lines = ["对上一个回答的更正：" if zh else "Corrections to the previous answer:"]
    for finding in findings:
        number = finding.get("id")
        title = " ".join(str(finding.get("title") or "").split())[:200]
        given = reported.get(number) if isinstance(number, int) else None
        outcome = str((given or {}).get("outcome") or "").strip().lower()
        label = _OUTCOME_LABELS.get(outcome)
        what = (
            (label[1] if zh else label[0])
            if label
            else ("没有报告处理结果" if zh else "no outcome reported")
        )
        note = " ".join(str((given or {}).get("note") or "").split())[:500]
        if zh:
            head = f"- 发现 {number}" + (f"（{title}）" if title else "")
            lines.append(f"{head}：{what}" + (f"——{note}" if note else ""))
        else:
            head = f"- Finding {number}" + (f" ({title})" if title else "")
            lines.append(f"{head}: {what}" + (f" — {note}" if note else ""))
    files = [line for _kind, line in artifact_lines]
    if files:
        lines.append("")
        lines.append("改动的文件：" if zh else "Files changed:")
        lines.extend(f"- {line}" for line in files)
    else:
        lines.append("")
        lines.append("没有改动文件。" if zh else "No file was changed.")
    return "\n".join(lines)


def turn_ran_nothing(evidence: Any, produced_artifacts: Iterable[Any]) -> bool:
    """H-20: the turn executed no code cell and wrote no file.

    ``evidence`` is the run's execution ledger
    (`openai4s.agent.finalize.execution_evidence`); without one nothing is
    assumed. Native tool calls (a search, a read) are not code.
    """

    if not isinstance(evidence, Mapping):
        return False
    cells = evidence.get("cells")
    return not (isinstance(cells, int) and cells > 0) and not any(
        True for _ in produced_artifacts
    )


def workspace_table_reader(workspace: str | Path | None) -> TableReader:
    """Read a CSV/TSV inside ``workspace`` for a ``main_table`` (H-18).

    Only a regular file under the workspace, by a ``.csv``/``.tsv``/``.tab``
    name, and only its first MiB; anything else reads as ``None``.
    """

    def read(path: str) -> tuple[list[list[str]], bool] | None:
        if not workspace:
            return None
        try:
            root = Path(workspace).expanduser().resolve()
            candidate = Path(path).expanduser()
            target = (
                candidate if candidate.is_absolute() else root / candidate
            ).resolve()
            delimiter = _TABLE_DELIMITERS.get(target.suffix.lower())
            if delimiter is None or not target.is_relative_to(root):
                return None
            # Non-blocking, then fstat: a FIFO named like a table must not hang
            # the final answer, and only a regular file is read.
            fd = os.open(target, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
            with os.fdopen(fd, "rb") as handle:
                if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                    return None
                raw = handle.read(_TABLE_READ_BYTES + 1)
        except (OSError, ValueError):
            return None
        cut = len(raw) > _TABLE_READ_BYTES
        text = raw[:_TABLE_READ_BYTES].decode("utf-8-sig", errors="replace")
        if cut:
            text = text[: text.rfind("\n")] if "\n" in text else ""
        try:
            rows = [
                row
                for row in csv.reader(io.StringIO(text), delimiter=delimiter)
                if any(cell.strip() for cell in row)
            ]
        except csv.Error:
            return None
        return (rows, cut) if rows else None

    return read


def _metrics_table(value: dict, zh: bool) -> str:
    """G-104: metrics as a two-column Markdown table, values as submitted."""

    def cell(text: str) -> str:
        return " ".join(str(text).split()).replace("|", "/")

    # H-19: counts of the work's own bookkeeping ("papers included: 11",
    # "DOIs verified: 11", "year covered from: 2019") are not metrics; a
    # table of nothing else is not shown at all.
    items = [
        (_readable_key(str(key))[:120], item)
        for key, item in list(value.items())[:40]
        if not _bookkeeping_metric(_readable_key(str(key)), item)
    ][:20]
    if not items:
        return ""
    # H-19: several quantities of one object (IL6 FC, IL6 CI low, IL6 CI
    # high, IL6 p) are one row with a column per quantity.
    pivot, items = _metric_pivot(items)
    tables: list[str] = []
    if pivot is not None:
        columns, rows = pivot
        first = "对象" if zh else "Item"
        tables.append(
            "\n".join(
                [
                    "| " + " | ".join(cell(c) for c in (first, *columns)) + " |",
                    "|" + " --- |" * (len(columns) + 1),
                    *(
                        "| " + " | ".join(cell(item) for item in row) + " |"
                        for row in rows
                    ),
                ]
            )
        )
    rows_2 = [
        f"| {cell(label)} | {cell(_compact_value(item))} |"
        for label, item in _merged_ranges(items)
    ]
    if rows_2:
        head = "| 指标 | 数值 |" if zh else "| Metric | Value |"
        tables.append("\n".join([head, "| --- | --- |", *rows_2]))
    return "\n\n".join(tables)[:4000]


#: H-19: what the work itself counted -- papers, DOIs, files, sources, checks.
_BOOKKEEPING_NOUN = re.compile(
    r"(?i)\b(?:papers?|articles?|studies|publications?|references?|citations?"
    r"|dois?|records?|files?|figures?|tables?|sources?|urls?|links?|queries"
    r"|searches|checks?|verified|unverified|checked)\b"
    r"|论文|文献|文章|篇|引用|参考|核实|核验|验证通过|文件|条目|检索|来源"
)
_YEAR_WORD = re.compile(r"(?i)\byears?\b|年份")


def _bookkeeping_metric(label: str, value: Any) -> bool:
    """A whole-number count of the work's own bookkeeping, or a year bound."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, float) and not value.is_integer():
        return False
    if _BOOKKEEPING_NOUN.search(label):
        return True
    return bool(_YEAR_WORD.search(label)) and 1800 <= value <= 2200


#: The two ends of a range, as a metric label's last word (H-19).
_RANGE_ENDS = (
    ("low", "high"),
    ("lower", "upper"),
    ("lo", "hi"),
    ("下限", "上限"),
)


def _range_pairs(labels: Iterable[str]) -> dict[str, tuple[str, str]]:
    """``{"CI": ("CI low", "CI high")}`` for each label pair that is a range."""

    present = list(dict.fromkeys(labels))
    pairs: dict[str, tuple[str, str]] = {}
    for low, high in _RANGE_ENDS:
        for label in present:
            words = label.split()
            if not words or words[-1].casefold() != low:
                continue
            stem = " ".join(words[:-1])
            partner = next(
                (
                    other
                    for other in present
                    if other.split()
                    and other.split()[-1].casefold() == high
                    and " ".join(other.split()[:-1]) == stem
                ),
                None,
            )
            if partner is not None and stem not in present:
                pairs[stem or ("区间" if _CJK.search(low) else "range")] = (
                    label,
                    partner,
                )
    return pairs


def _range_text(low: Any, high: Any) -> str:
    def end(value: Any) -> str:
        return "—" if value is None else _compact_value(value)

    return f"[{end(low)}, {end(high)}]"


def _merged_ranges(items: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """``CI low`` and ``CI high`` as one ``CI`` row reading ``[low, high]``."""

    values = dict(items)
    pairs = _range_pairs(label for label, _ in items)
    ends = {label: stem for stem, both in pairs.items() for label in both}
    merged: list[tuple[str, Any]] = []
    for label, item in items:
        stem = ends.get(label)
        if stem is None:
            merged.append((label, item))
        elif label == pairs[stem][0]:
            low, high = pairs[stem]
            merged.append((stem, _range_text(values[low], values[high])))
    return merged


def _metric_pivot(
    items: list[tuple[str, Any]],
) -> tuple[tuple[list[str], list[list[Any]]] | None, list[tuple[str, Any]]]:
    """``((columns, rows), rest)`` when objects share quantities, else ``(None, items)``.

    A label's first word is the object, the rest the quantity (``IL6 CI
    low``). Quantities two or more objects share become columns; an object
    with two or more of them becomes a row. It takes two such objects, so one
    object's few metrics stay a two-column table. A value that is itself a
    mapping (``{"IL6": {"FC": 2.1, "p": 0.003}}``) is a row as it stands.
    """

    nested = [
        (label, item)
        for label, item in items
        if isinstance(item, Mapping)
        and item
        and all(not isinstance(v, (Mapping, list)) for v in item.values())
    ]
    by_object: dict[str, dict[str, Any]] = {}
    origin: dict[str, list[str]] = {}
    for label, item in nested:
        by_object[label] = {_readable_key(str(k))[:120]: v for k, v in item.items()}
        origin[label] = [label]
    if not nested:
        candidates: dict[str, dict[str, Any]] = {}
        sources: dict[str, list[str]] = {}
        for label, item in items:
            words = label.split()
            if len(words) < 2 or isinstance(item, (Mapping, list)):
                continue
            candidates.setdefault(words[0], {})[" ".join(words[1:])] = item
            sources.setdefault(words[0], []).append(label)
        counts: dict[str, int] = {}
        for quantities in candidates.values():
            for quantity in quantities:
                counts[quantity] = counts.get(quantity, 0) + 1
        for subject, quantities in candidates.items():
            shared = {q: v for q, v in quantities.items() if counts[q] >= 2}
            if len(shared) >= 2:
                by_object[subject] = shared
                origin[subject] = [
                    label
                    for label in sources[subject]
                    if " ".join(label.split()[1:]) in shared
                ]
        if len(by_object) < 2:
            return None, items
    columns = list(
        dict.fromkeys(q for quantities in by_object.values() for q in quantities)
    )
    pairs = _range_pairs(columns)
    ends = {label: stem for stem, both in pairs.items() for label in both}
    shown: list[str] = []
    for column in columns:
        stem = ends.get(column)
        if stem is None:
            shown.append(column)
        elif column == pairs[stem][0]:
            shown.append(stem)
    rows: list[list[Any]] = []
    for subject, quantities in by_object.items():
        row: list[Any] = [subject]
        for column in shown:
            if column in pairs:
                low, high = pairs[column]
                if low in quantities or high in quantities:
                    row.append(_range_text(quantities.get(low), quantities.get(high)))
                else:
                    row.append("—")
            elif column in quantities:
                row.append(_compact_value(quantities[column]))
            else:
                row.append("—")
        rows.append(row)
    used = {label for labels in origin.values() for label in labels}
    return (shown, rows), [(label, item) for label, item in items if label not in used]


def _structured_body(value: Any) -> str:
    if value in (None, "", [], {}):
        return ""
    if isinstance(value, dict):
        items = [
            f"- {_readable_key(str(key))[:120]}: {_compact_value(item)}"
            for key, item in list(value.items())[:20]
        ]
        return "\n".join(items)[:4000]
    if isinstance(value, (list, tuple)):
        items = [f"- {_compact_value(item)}" for item in list(value)[:20]]
        return "\n".join(items)[:4000]
    return str(value).strip()[:4000]


_SNAKE_KEY = re.compile(r"[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+")


#: A unit a snake_case metric key ends in, as written there (case matters:
#: ``uM`` is a concentration, ``um`` a length) -> as a reader writes it.
#: Single letters are left out: ``_s``, ``_h`` or ``_C`` name groups as often.
_KEY_UNITS = {
    "Da": "Da",
    "kDa": "kDa",
    "bp": "bp",
    "kb": "kb",
    "Mb": "Mb",
    "nm": "nm",
    "um": "µm",
    "mm": "mm",
    "cm": "cm",
    "ms": "ms",
    "sec": "s",
    "min": "min",
    "days": "days",
    "mg": "mg",
    "ug": "µg",
    "ng": "ng",
    "kg": "kg",
    "mL": "mL",
    "ml": "mL",
    "uL": "µL",
    "ul": "µL",
    "nM": "nM",
    "uM": "µM",
    "mM": "mM",
    "pM": "pM",
    "degC": "°C",
    "Hz": "Hz",
    "kHz": "kHz",
    "ppm": "ppm",
    "pct": "%",
    "percent": "%",
    "rpm": "rpm",
}


def _readable_key(key: str) -> str:
    """``cox_tmb_HR_low`` reads as "cox tmb HR low" (ART-8); prose keys stay.

    A trailing unit is set apart (SCI-24): ``peptide_avg_MW_Da`` reads as
    "peptide avg MW (Da)", not as if Da were part of the name.
    """

    if not _SNAKE_KEY.fullmatch(key):
        return key
    head, _, last = key.rpartition("_")
    unit = _KEY_UNITS.get(last)
    if unit:
        return f"{head.replace('_', ' ')} ({unit})"
    return key.replace("_", " ")


def _compact_value(value: Any) -> str:
    if isinstance(value, float) and not isinstance(value, bool):
        # SCI-24: the value as the agent submitted it. Four significant figures
        # turned 1019.14 Da into 1019 beside prose that said 1019.14. Only a
        # tail past six decimals (float noise such as 0.30000000000000004, or
        # an unrounded statistic) is cut; exponent forms stay as repr.
        text = repr(value)
        if "e" in text or "n" in text:  # 1e-07, inf, nan
            return text
        if len(text.partition(".")[2]) <= 6:
            return text
        if abs(value) >= 1:
            return f"{value:.6f}".rstrip("0").rstrip(".")
        return format(value, ".6g")
    if isinstance(value, str):
        return value.strip()[:500]
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)[:500]
    return str(value)[:500]


def _error_headline(observation: str) -> str:
    match = _ERROR_SECTION.search(observation)
    if not match:
        return ""
    # ``format_observation`` only emits a real ERROR section when the cell
    # actually raised, and it is always either annotated with a cell line or
    # immediately followed by the "[system] The cell stopped" block.  A
    # *successful* cell that merely prints an "ERROR:" line to stdout has
    # neither, and must not be narrated as a failure.
    if not match.group("annotated") and not observation[match.end() :].startswith(
        "\n[system]"
    ):
        return ""
    headline = _exception_line(match.group("body"))
    if not headline:
        return "execution error"
    headline = _BEARER.sub("Bearer <redacted>", headline)
    headline = _SECRET_ASSIGNMENT.sub(r"\1\2<redacted>", headline)
    headline = headline.replace("`", "'")
    return headline[:240]


#: ``Name`` or ``Name: message`` at column 0, dotted names included
#: (``patsy.PatsyError: ...``, ``KeyboardInterrupt``).
_EXCEPTION_HEADER = re.compile(r"(?:[A-Za-z_]\w*\.)*[A-Za-z_]\w*(?::(?:\s.*)?)?")
#: A traceback's caret/underline line, which points at code and says nothing.
_MARKER_LINE = re.compile(r"[\s^~]+")
_TRACEBACK_START = "Traceback (most recent call last):"


def _exception_line(body: str) -> str:
    """The line that names the exception, not whatever line came last.

    A multi-line exception message ends with its own detail -- patsy prints
    the formula and a caret line under ``PatsyError: ...`` -- so the last line
    of a traceback can be ``^^^^^^^`` (CHAT-3). Python prints the exception
    header as the first unindented line after the last traceback's frames;
    without a traceback (a SyntaxError, an R error) it is the last unindented
    ``Name: message`` line, and failing that the last line that is not a marker.
    """
    lines = [line.rstrip() for line in body.splitlines() if line.strip()]
    start = max(
        (index for index, line in enumerate(lines) if line == _TRACEBACK_START),
        default=-1,
    )
    if start >= 0:
        for line in lines[start + 1 :]:
            if line[0].isspace():
                continue
            if _EXCEPTION_HEADER.fullmatch(line):
                return line
            break
    for line in reversed(lines):
        if not line[0].isspace() and ":" in line and _EXCEPTION_HEADER.fullmatch(line):
            return line
    for line in reversed(lines):
        if not _MARKER_LINE.fullmatch(line):
            return line.strip()
    return ""


def _section_body(observation: str, marker: str) -> str:
    needle = "\n" + marker + "\n"
    start = observation.find(needle)
    if start < 0:
        return ""
    body = observation[start + len(needle) :]
    stops = [
        index
        for boundary in ("\nstderr:", "\nERROR", "\n[system]", "\n[usage")
        if (index := body.find(boundary)) >= 0
    ]
    if stops:
        body = body[: min(stops)]
    return body.rstrip()


def _line_count(body: str) -> int:
    return len(body.splitlines()) if body else 0


def _summary_already_visible(output: Any, summary: str, previous: str) -> bool:
    if _normalized(summary) in previous:
        return True
    if not isinstance(output, dict):
        return False
    for key in _SUMMARY_KEYS:
        value = output.get(key)
        normalized = _normalized(str(value)) if value is not None else ""
        if normalized and normalized in previous:
            return True
    return False


#: The answer's deliverable groups, in reading order: (kind, English, Chinese).
_DELIVERABLE_GROUPS = (
    ("report", "Reports", "报告"),
    ("image", "Figures", "图"),
    ("table", "Tables and data", "表与数据"),
    # H-28: a script or notebook the answer cites or the user asked for.
    ("code", "Code", "代码"),
    ("other", "Other", "其他"),
)


def _files_total(listed: int, other: int, working: int, zh: bool) -> str:
    """H-27: the answer's file count, split into the rows it shows."""

    total = listed + other + working
    if zh:
        pieces = [
            f"{label} {count} 个"
            for label, count in (
                ("结果", listed),
                ("其他文件", other),
                ("过程文件", working),
            )
            if count
        ]
        return f"共 {total} 个文件：" + "、".join(pieces) + "。"
    pieces = [
        f"{count} {label}"
        for label, count in (
            ("listed above", listed),
            ("other", other),
            ("working", working),
        )
        if count
    ]
    return f"{total} files in all: " + ", ".join(pieces) + "."


#: G-106: with at most this many deliverables nothing is folded away.
_FOLD_ABOVE = 5


def _primary_split(
    deliverables: list[tuple[str, str]], artifacts: Iterable[dict]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """``(primary, other)``: the files the answer leads with, and the rest.

    Primary is what the model marked (``deliverables[].primary``, carried on
    the rows as ``primary``), else the reports and figures. Nothing is folded
    when that leaves no primary, no other, or at most :data:`_FOLD_ABOVE`
    files in all.
    """

    if len(deliverables) <= _FOLD_ABOVE:
        return deliverables, []
    marks: dict[str, bool] = {}
    for artifact in artifacts:
        if isinstance(artifact, dict) and isinstance(artifact.get("primary"), bool):
            label = str(artifact.get("filename") or "artifact")
            marks[label.replace("[", "\\[").replace("]", "\\]")] = artifact["primary"]

    def named(line: str) -> str:
        return (
            line[1 : line.index("]")] if line.startswith("[") and "]" in line else line
        )

    if any(marks.values()):
        primary = [item for item in deliverables if marks.get(named(item[1])) is True]
    else:
        primary = [item for item in deliverables if item[0] in {"report", "image"}]
    other = [item for item in deliverables if item not in primary]
    if not primary or not other:
        return deliverables, []
    return primary, other


def _deliverable_group(name: str, kind: Any = None) -> str:
    """The Files panel's own category for this filename (``ARTIFACT_KINDS``).

    H-28: ``kind`` is the category decided from the file's content
    (`storage.artifacts.file_kind`: a one-page plot PDF is a figure, an empty
    file is not a report) and wins over the name.
    """
    if kind not in ARTIFACT_KIND_NAMES:
        kind = kind_by_name(name)
    return kind if kind in {"report", "image", "table", "code"} else "other"


def without_removed_files(
    artifacts: Iterable[dict],
    workspace: str | Path,
    version_path: Callable[[str], str | None],
) -> list[dict]:
    """Leave out artifacts whose workspace file is gone at completion time.

    NB-6: the agent said it was cleaning up intermediate scripts and tables,
    deleted them, and the completion still listed them as this turn's files.
    ``version_path`` maps a version id to the path it was captured from. Only
    a path inside ``workspace`` is judged, and only when that workspace is on
    this machine; an unknown path, or one elsewhere, keeps its artifact.
    """

    root = Path(workspace).resolve()
    local = root.is_dir()
    kept: list[dict] = []
    for artifact in artifacts:
        version_id = artifact.get("version_id") or artifact.get("latest_version_id")
        path = None
        if local and version_id:
            try:
                path = version_path(str(version_id))
            except Exception:  # noqa: BLE001 - an unreadable row keeps its artifact
                path = None
        if path:
            captured = Path(path).resolve()
            if captured.is_relative_to(root) and not captured.exists():
                continue
        kept.append(artifact)
    return kept


def with_snapshot_state(
    artifacts: Iterable[dict],
    version_meta: Callable[[str], dict | None],
    snapshot_present: Callable[[Mapping[str, Any] | None], bool],
) -> list[dict]:
    """Copy each produced row with ``snapshot_available``: can its version be read?

    P1-2: a default completion links the exact version the turn produced, so
    an answer keeps pointing at its own result after a later turn rewrites
    the file -- but only a version whose snapshot is there to serve.
    ``snapshot_present`` is the stat-only check (presence and size; nothing
    is hashed, so the final message is not held up by large outputs). The
    exact read still verifies the bytes, so a copy that is present here but
    corrupt is refused when it is opened. A row with no version, or whose
    version row cannot be read or belongs to another Artifact, is
    unavailable. The input rows are not modified.
    """
    rows: list[dict] = []
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        version_id = artifact.get("version_id") or artifact.get("latest_version_id")
        ident = artifact.get("artifact_id") or artifact.get("id")
        available = False
        if isinstance(version_id, str) and version_id:
            try:
                meta = version_meta(version_id)
                available = (
                    isinstance(meta, dict)
                    and meta.get("version_id") == version_id
                    and (not ident or meta.get("artifact_id") == ident)
                    and snapshot_present(meta)
                )
            except Exception:  # noqa: BLE001 - an unreadable row is unavailable
                available = False
        rows.append({**artifact, "snapshot_available": bool(available)})
    return rows


def _exact_version_link(version_id: object) -> str | None:
    """The exact-version URL, or None for an id no path segment can carry."""
    if not isinstance(version_id, str) or not version_id:
        return None
    try:
        return artifact_version_url(version_id)
    except ValueError:  # a dot-only imported id: never a URL for another route
        return None


def _artifact_lines(
    artifacts: Iterable[dict],
    *,
    trusted_delivery: bool = False,
    role_marks: Mapping[str, str] | None = None,
    zh: bool = False,
) -> list[tuple[str, str]]:
    """``(kind, markdown line)`` per artifact: ``process`` or a deliverable group.

    Flag-off rows are rendered in one of three states, by ``snapshot_available``
    (:func:`with_snapshot_state`). Absent -- a caller that says nothing about
    snapshots -- keeps the pre-P1-2 mutable head link. True links the exact
    version. False says the turn's snapshot is unavailable and links the
    current file instead, under a label that is not the filename: a figure's
    image name is what makes the message embed it inline, and the current
    bytes are not the figure this answer described.
    """
    lines: list[tuple[str, str]] = []
    seen: set[tuple[str, ...]] = set()
    for artifact in artifacts:
        if not isinstance(artifact, dict):
            continue
        name = str(artifact.get("filename") or "artifact")
        ident = str(artifact.get("artifact_id") or artifact.get("id") or "")
        role = artifact_role(name, (role_marks or {}).get(ident))
        if role == "internal":
            continue
        version_id = artifact.get("version_id") or artifact.get("latest_version_id")
        label = name.replace("[", "\\[").replace("]", "\\]")
        key: tuple[str, ...]
        if trusted_delivery:
            target = completion_artifact_url(
                artifact_id=ident,
                filename=name,
                version_id=version_id,
                trusted_delivery=True,
            )
            # Under trusted delivery a missing version id cannot degrade to
            # the mutable Artifact head.
            if target is None:
                continue
            key = (str(version_id), name)
            line = f"[{label}]({target})"
        else:
            snapshot = artifact.get("snapshot_available")
            exact = _exact_version_link(version_id) if snapshot is True else None
            current = completion_artifact_url(artifact_id=ident, filename=name)
            if snapshot is None:
                key, line = (ident, name), f"[{label}]({current})"
            elif exact is not None:
                key, line = ("version", str(version_id), name), f"[{label}]({exact})"
            else:
                key = (ident, name)
                line = (
                    f"{label}（本轮快照不可用，[当前文件]({current})）"
                    if zh
                    else f"{label} (this turn's snapshot is unavailable; "
                    f"[current file]({current}))"
                )
        if key in seen:
            continue
        seen.add(key)
        note = artifact.get("description")
        if isinstance(note, str) and note.strip() and role != "process":
            # G-105: what the file holds, in the model's own words.
            line += " — " + " ".join(note.split())[:200]
        kind = (
            role
            if role == "process"
            else _deliverable_group(name, artifact.get("kind"))
        )
        lines.append((kind, line))
    return lines


def _normalized(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip().casefold()


#: The status lines this module writes around actions. A notebook export and
#: anything else that wants only the model's own narration filters these out;
#: ``tests/test_server_completions.py`` checks every template is recognised so
#: the two cannot drift apart. The workbench says these lines again in the UI
#: language from its own copy of every template
#: (``frontend/src/features/messages/progress.ts``); rewording one here means
#: rewording it there, which ``tests/test_progress_copy_parity.py`` enforces.
_PROGRESS_PATTERNS = tuple(
    re.compile(pattern)
    for pattern in (
        r"我已经准备好一个 (?:R|Python) (?:单元|Cell)，正在执行；真实输出会持续记录到 Notebook。",
        # "a R" is what rows stored before SCI-35 say.
        r"I have prepared an? (?:R|Python) cell and am running it now; its actual "
        r"output will be recorded in the Notebook\.",
        r"我正在执行 \d+ 个相关步骤，并会根据返回结果继续分析。",
        r"I am running \d+ related steps and will continue from their returned "
        r"results\.",
        r"我先检索相关来源，随后会说明检索结果如何影响下一步分析。",
        r"我正在检索相关来源。",
        r"I am searching relevant sources\.",
        r"I am searching relevant sources first, then I will explain how the "
        r"results affect the next analysis step\.",
        r"我正在读取并核对这个来源中的关键证据。",
        r"I am reading this source and checking its key evidence\.",
        r"我正在保存阶段性结果，写出的文件会加入 Artifacts。",
        r"I am saving the current results; written files will be added to "
        r"Artifacts\.",
        r"我先检查相关文件和数据，再根据实际内容继续分析。",
        r"我正在查看相关文件和数据。",
        r"I am looking at the relevant files and data\.",
        r"我正在更新计划。",
        r"I am updating the plan\.",
        r"I am inspecting the relevant files and data before continuing from "
        r"their actual contents\.",
        r"我正在准备适合这一步分析的运行环境。",
        r"I am preparing the appropriate runtime environment for this analysis "
        r"step\.",
        r"我正在执行下一步，并会把关键结果反馈在对话中。",
        r"I am running the next step and will report its key result in the "
        r"conversation\.",
        r"_(?:已停止：已达到自动模式预算。|已由用户停止。|Stopped: the Auto Mode "
        r"budget was reached\.|Stopped by user\.)_",
    )
)
_PROGRESS_PREFIXES = (
    "The cell finished",
    "单元已运行结束",
    "This cell failed: `",
    "这个单元运行出错：`",
    *_REFUSAL_PREFIXES,
    # Written by earlier versions; still in stored sessions.
    "This cell completed successfully",
    "这个 Cell 已成功完成",
    "Cell 已运行结束",
    "这个 Cell 执行失败：`",
    "这个 Cell 里需要批准的操作",
)


def is_progress_narration(text: Any) -> bool:
    """Whether ``text`` is a status line written here, not the model's prose."""

    value = str(text or "").strip()
    if not value:
        return False
    if value.startswith(_PROGRESS_PREFIXES):
        return True
    if _BOOKKEEPING_NARRATION.fullmatch(value):
        return True
    return any(pattern.fullmatch(value) for pattern in _PROGRESS_PATTERNS)


__all__ = [
    "CANCEL_REASONS",
    "action_narration",
    "bookkeeping_calls",
    "cancellation_marker",
    "completion_message",
    "is_progress_narration",
    "llm_retry_notice",
    "narration_paths",
    "outcome_narration",
    "response_language",
    "turn_ran_nothing",
    "workspace_table_reader",
]
