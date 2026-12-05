"""Public progress and completion projections never depend on hidden reasoning."""

import re

from openai4s.agent.actions import CodeCell, NativeToolBatch, NativeToolCall
from openai4s.agent.loop import SYSTEM_PROMPT
from openai4s.agent.models import ExecutionOutcome
from openai4s.server.completions import (
    action_narration,
    bookkeeping_calls,
    cancellation_marker,
    completion_message,
    is_progress_narration,
    narration_paths,
    outcome_narration,
    response_language,
    unfinished_turns_since,
)
from openai4s.server.contract import API_ROOT
from openai4s.server.gateway import _GATEWAY_PROMPT_EXTRA


def _call(name: str) -> NativeToolCall:
    return NativeToolCall(
        id="call-1",
        wire_id="call-1",
        name=name,
        ordinal=0,
        raw_arguments='{"secret":"must-not-leak"}',
        arguments={"secret": "must-not-leak"},
    )


def test_action_narration_is_safe_localized_and_hides_raw_arguments():
    text = action_narration(NativeToolBatch((_call("web_search"),)), "zh")

    assert "检索" in text
    assert "must-not-leak" not in text
    assert "secret" not in text
    assert response_language("分析这个结果") == "zh"
    assert response_language("Analyze this result") == "en"


def test_completion_message_projects_summary_bullets_and_real_artifacts():
    text = completion_message(
        {
            "output": {"summary": "已完成真实数据分析。"},
            "completion_bullets": ["生成了结果表", "撰写了分析报告"],
        },
        [
            {"artifact_id": "a-1", "filename": "results.csv"},
            {"artifact_id": "a-2", "filename": "报告.md"},
        ],
        language="zh",
    )

    assert text.startswith("已完成真实数据分析。")
    assert "- 生成了结果表" in text
    assert f"[results.csv]({API_ROOT}/artifacts/a-1)" in text
    assert "%E6%8A%A5%E5%91%8A.md" not in text
    assert f"]({API_ROOT}/artifacts/a-2)" in text
    # Every link the projection emits lives under the versioned root: the
    # gateway answers any other `/api/...` path with a 404.
    targets = re.findall(r"\]\(([^)\s]+)\)", text)
    assert len(targets) == 2
    assert all(target.startswith(API_ROOT + "/") for target in targets), targets


def test_trusted_completion_links_exact_encoded_versions_and_skips_mutable_heads():
    text = completion_message(
        {"output": {"summary": "Delivered verified bytes."}},
        [
            {
                "artifact_id": "mutable-head",
                "latest_version_id": "version/报告 1?#",
                "filename": "报告 [final].csv",
            },
            {"artifact_id": "head-without-version", "filename": "unstable.csv"},
        ],
        trusted_delivery=True,
    )

    assert "/api/v1/artifacts/versions/version%2F%E6%8A%A5%E5%91%8A%201%3F%23" in text
    assert "mutable-head" not in text
    assert "unstable.csv" not in text
    assert "报告 \\[final\\].csv" in text


def test_default_completion_links_the_exact_version_whose_snapshot_was_saved():
    """P1-2: the default answer names the version its turn produced."""
    text = completion_message(
        {"output": {"summary": "Delivered."}},
        [
            {
                "artifact_id": "a/1",
                "latest_version_id": "version/报告 1?#",
                "filename": "报告 [final].csv",
                "snapshot_available": True,
            },
            {
                "artifact_id": "a-2",
                "version_id": "v-2",
                "latest_version_id": "v-ignored",
                "filename": "fig.png",
                "snapshot_available": True,
            },
        ],
    )

    assert (
        "[报告 \\[final\\].csv](/api/v1/artifacts/versions/"
        "version%2F%E6%8A%A5%E5%91%8A%201%3F%23)"
    ) in text
    # An explicit version_id is the one pinned, as under trusted delivery.
    assert "[fig.png](/api/v1/artifacts/versions/v-2)" in text
    assert f"({API_ROOT}/artifacts/a%2F1)" not in text
    assert "unavailable" not in text


def test_a_missing_snapshot_says_so_and_links_the_current_file_in_both_languages():
    rows = [
        {
            "artifact_id": "a-1",
            "latest_version_id": "v-1",
            "filename": "volcano.png",
            "snapshot_available": False,
        }
    ]
    zh = completion_message({"output": {"summary": "完成。"}}, rows, language="zh")
    en = completion_message({"output": {"summary": "Done."}}, rows, language="en")

    assert f"volcano.png（本轮快照不可用，[当前文件]({API_ROOT}/artifacts/a-1)）" in zh
    assert (
        f"volcano.png (this turn's snapshot is unavailable; "
        f"[current file]({API_ROOT}/artifacts/a-1))"
    ) in en
    for text in (zh, en):
        assert "/artifacts/versions/" not in text
        # The figure strip embeds a link whose label names an image; the
        # current file's bytes are not this answer's figure.
        labels = re.findall(r"\[([^\]]*)\]\(", text)
        assert labels and not any(label.endswith(".png") for label in labels)


def test_completion_rows_without_snapshot_state_keep_the_head_link():
    """Direct callers that say nothing about snapshots are unchanged."""
    text = completion_message(
        {"output": {"summary": "x"}},
        [{"artifact_id": "a-1", "latest_version_id": "v-1", "filename": "t.csv"}],
    )
    assert f"[t.csv]({API_ROOT}/artifacts/a-1)" in text
    assert "/artifacts/versions/" not in text


def test_a_version_id_no_url_can_carry_is_unavailable_not_an_error():
    for version_id in ("..", ".", "", None):
        text = completion_message(
            {"output": {"summary": "x"}},
            [
                {
                    "artifact_id": "a-1",
                    "version_id": version_id,
                    "filename": "t.csv",
                    "snapshot_available": True,
                }
            ],
        )
        assert "this turn's snapshot is unavailable" in text, version_id
        assert f"[current file]({API_ROOT}/artifacts/a-1)" in text


def test_trusted_completion_ignores_default_snapshot_state():
    text = completion_message(
        {"output": {"summary": "x"}},
        [
            {
                "artifact_id": "a-1",
                "latest_version_id": "v-1",
                "filename": "t.csv",
                "snapshot_available": False,
            }
        ],
        trusted_delivery=True,
    )
    assert "[t.csv](/api/v1/artifacts/versions/v-1)" in text
    assert "unavailable" not in text


def test_with_snapshot_state_annotates_copies_from_version_rows():
    from openai4s.server.completions import with_snapshot_state

    versions = {
        "v-ok": {"version_id": "v-ok", "artifact_id": "a-1", "snapshot_path": "s"},
        "v-gone": {"version_id": "v-gone", "artifact_id": "a-2", "snapshot_path": "s"},
        "v-foreign": {"version_id": "v-foreign", "artifact_id": "a-other"},
    }

    def version_meta(version_id):
        if version_id == "v-broken":
            raise RuntimeError("row could not be read")
        return versions.get(version_id)

    checked = []

    def present(meta):
        checked.append(meta["version_id"])
        return meta["version_id"] != "v-gone"

    rows = [
        {"artifact_id": "a-1", "latest_version_id": "v-ok"},
        {"artifact_id": "a-2", "version_id": "v-gone"},
        {"artifact_id": "a-3", "latest_version_id": "v-foreign"},
        {"artifact_id": "a-4", "latest_version_id": "v-broken"},
        {"artifact_id": "a-5", "latest_version_id": "v-unknown"},
        {"artifact_id": "a-6"},
        "not-a-row",
    ]
    annotated = with_snapshot_state(rows, version_meta, present)

    assert [row.get("snapshot_available") for row in annotated] == [
        True,
        False,
        False,
        False,
        False,
        False,
    ]
    # A version of another Artifact is never pinned, and never even checked.
    assert checked == ["v-ok", "v-gone"]
    assert "snapshot_available" not in rows[0]


def test_completion_message_deduplicates_existing_closing_prose():
    text = completion_message(
        {
            "output": {"answer": "The answer is 42."},
            "completion_bullets": ["Computed the answer"],
        },
        previous_text="The answer is 42.\n\nComputed the answer",
        require_fallback=False,
    )

    assert text == ""


#: CHAT-1, as recorded: the greeting's reply carried an 819-character answer
#: and a `finalize_response` whose summary paraphrased it in the third person.
_GREETING_REPLY = (
    "你好！我是 **openai4s**，一个自主科学研究助手。我能帮你查资料、跑分析、"
    "出图表、写报告。\n\n你现在手头有什么任务或数据？告诉我就可以直接开始。"
)
_GREETING_COMPLETION = {
    "output": {
        "summary": (
            "向用户介绍了 openai4s 自主科学研究助手的身份与核心能力（生物信息、"
            "结构生物学、单细胞分析、机器学习、文献检索、化学信息学等），并说明"
            "使用方式：直接提供任务、数据文件或 accession 编号即可开始真实分析。"
        )
    },
    "completion_bullets": [
        "介绍了助手身份与运行环境",
        "梳理了可提供的科研能力范围",
        "说明了发起任务的方式并邀请用户提出具体需求",
    ],
}


def test_a_reply_that_answered_is_not_followed_by_its_recap():
    text = completion_message(
        _GREETING_COMPLETION,
        previous_text=_GREETING_REPLY,
        language="zh",
        require_fallback=False,
        answered_in_reply=True,
    )

    assert text == ""
    # Without the flag the paraphrase slips past the substring dedupe; this is
    # the second message the review saw.
    assert completion_message(
        _GREETING_COMPLETION,
        previous_text=_GREETING_REPLY,
        language="zh",
        require_fallback=False,
    ).startswith("向用户介绍了")


def test_an_answered_reply_still_gets_its_findings_and_artifacts():
    with_findings = completion_message(
        {**_GREETING_COMPLETION, "output": {"summary": "s", "findings": ["F1 holds"]}},
        previous_text=_GREETING_REPLY,
        language="zh",
        answered_in_reply=True,
    )
    assert "关键发现：\n- F1 holds" in with_findings

    with_files = completion_message(
        _GREETING_COMPLETION,
        [{"artifact_id": "a-1", "filename": "results.csv"}],
        previous_text=_GREETING_REPLY,
        language="zh",
        answered_in_reply=True,
    )
    assert f"[results.csv]({API_ROOT}/artifacts/a-1)" in with_files


def test_without_removed_files_judges_only_this_workspace(tmp_path):
    from openai4s.server.completions import without_removed_files

    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "kept.csv").write_text("x", encoding="utf-8")
    paths = {
        "v-kept": str(workspace / "kept.csv"),
        "v-deleted": str(workspace / "deleted.csv"),
        "v-elsewhere": str(tmp_path / "other" / "gone.csv"),
    }
    artifacts = [
        {"artifact_id": "a-1", "latest_version_id": "v-kept"},
        {"artifact_id": "a-2", "latest_version_id": "v-deleted"},
        {"artifact_id": "a-3", "version_id": "v-elsewhere"},
        {"artifact_id": "a-4", "latest_version_id": "v-unknown"},
        {"artifact_id": "a-5"},
    ]

    kept = without_removed_files(artifacts, workspace, paths.get)
    assert [a["artifact_id"] for a in kept] == ["a-1", "a-3", "a-4", "a-5"]

    # A workspace this machine does not have (a remote workload) is not judged.
    remote = without_removed_files(artifacts, tmp_path / "remote", paths.get)
    assert remote == artifacts


def test_completion_message_has_bounded_json_fallback_and_completion_fallback():
    rendered = completion_message(
        {"output": {"metrics": {"accuracy": 0.93}}}, language="en"
    )
    # G-104: metrics are a two-column table.
    assert (
        "Metrics:\n\n| Metric | Value |\n| --- | --- |\n| accuracy | 0.93 |" in rendered
    )

    assert (
        completion_message(None, language="zh", require_fallback=True) == "任务已完成。"
    )
    assert completion_message(None, require_fallback=False) == ""


def test_completion_message_renders_scientific_public_fields_as_sections():
    rendered = completion_message(
        {
            "output": {
                "summary": "Compared the measured variants.",
                "findings": ["Variant A scored highest", "Variant C was unstable"],
                "metrics": {"accuracy": 0.93, "n": 120},
                "limitations": ["Single assay batch"],
            },
            "completion_bullets": ["Compared all measured variants"],
        }
    )

    assert rendered.startswith("Compared the measured variants.")
    assert "Key findings:\n- Variant A scored highest" in rendered
    assert "| accuracy | 0.93 |\n| n | 120 |" in rendered
    assert "Limitations:\n- Single assay batch" in rendered
    assert '"findings"' not in rendered


def test_a_direct_answer_is_one_paragraph_not_a_report():
    """CHAT-5: "just tell me whether F and p agree" came back as five headed
    sections. A summary with nothing structured and no files is the answer;
    a "Completed work" list under it only restates it."""
    answer = "交互项 F=50.29、p=0.000103，与手工计算完全一致。"
    spec = {
        "output": {"summary": answer},
        "completion_bullets": ["用 statsmodels 复核了交互项"],
    }
    assert completion_message(spec, language="zh") == answer
    english = {
        "output": {"summary": "Yes: F and p agree with the manual ANOVA."},
        "completion_bullets": ["Answered the question"],
    }
    assert completion_message(english) == "Yes: F and p agree with the manual ANOVA."

    # A list that says more than the paragraph is not dropped.
    terse = completion_message(
        {
            "output": {"summary": "Done."},
            "completion_bullets": ["Recomputed the ANOVA with statsmodels"],
        }
    )
    assert terse == "Done.\n\nCompleted work:\n- Recomputed the ANOVA with statsmodels"

    # Files or structured sections make it a report again, in the same order.
    with_file = completion_message(
        spec, [{"artifact_id": "a-1", "filename": "fig3.png"}], language="zh"
    )
    assert with_file.index("完成内容：") < with_file.index("产物：")
    with_findings = completion_message(
        {**spec, "output": {"summary": answer, "findings": ["两种算法一致"]}},
        language="zh",
    )
    assert with_findings.index("关键发现：") < with_findings.index("完成内容：")

    # The model is told the same thing, and to label metrics for a reader.
    from openai4s.agent.finalize import finalize_response_tool_spec

    assert "answer it directly in `summary`" in _GATEWAY_PROMPT_EXTRA
    assert "would only repeat that answer" in _GATEWAY_PROMPT_EXTRA
    assert "plain-language labels" in _GATEWAY_PROMPT_EXTRA
    assert "plain-language labels" in str(finalize_response_tool_spec())


def test_the_web_prompt_says_to_run_code_as_a_cell_not_a_scratch_script():
    # M-15: qc_run_cell.py (`exec(open(...).read())`), qc_audit2.py, qc_audit.py
    # and qc_deep.py were written one by one, each became a project file, and
    # the Notebook stayed empty for four minutes.
    # NB-1: the rule lives in the shared prompt, so the CLI says it too.
    web = SYSTEM_PROMPT + _GATEWAY_PROMPT_EXTRA
    for prompt in (SYSTEM_PROMPT, web):
        assert "Run analysis code AS a cell." in prompt
        assert (
            "Do not write a .py / .R file in order to exec(), runpy or source() it "
            "from a later cell" in prompt
        )
        assert "the Notebook records only the code a cell contains" in prompt
    assert web.count("Run analysis code AS a cell.") == 1


def test_the_web_prompt_says_to_run_a_users_cell_as_written():
    # SYNC-15: "Immediately run exactly this one Python cell" was refused as
    # "no deliverable" and the model went back to reading a CSV.
    assert "THE USER'S OWN CODE" in _GATEWAY_PROMPT_EXTRA
    assert "runs exactly that code, unchanged, as its only action" in (
        _GATEWAY_PROMPT_EXTRA
    )
    assert "a deliverable (they may be testing the workbench)" in _GATEWAY_PROMPT_EXTRA
    assert "say why instead of doing something else" in _GATEWAY_PROMPT_EXTRA


def test_a_cell_that_lacks_a_package_says_what_to_install_and_how():
    """SCI-32: `No module named 'Bio'` and R's `there is no package called
    'Seurat'` were shown with no next step, and nothing said that Bio is
    installed as biopython."""

    def failed(language, error):
        return outcome_narration(
            CodeCell(language, "x"),
            ExecutionOutcome(
                observation=f"[Observation]\nERROR (cell line 1):\nTraceback...\n{error}"
            ),
            "en",
        ), outcome_narration(
            CodeCell(language, "x"),
            ExecutionOutcome(
                observation=f"[Observation]\nERROR (cell line 1):\nTraceback...\n{error}"
            ),
            "zh",
        )

    en, zh = failed("python", "ModuleNotFoundError: No module named 'Bio.SeqUtils'")
    assert "`Bio` is installed as the `biopython` package" in en
    assert "The agent asks before installing it" in en
    assert "Settings → Compute" in en
    assert "will correct it from this error" not in en
    assert "`Bio` 由 `biopython` 包提供" in zh and "设置 → 计算" in zh

    en, _ = failed("python", "ModuleNotFoundError: No module named 'statsmodels'")
    assert "This environment does not have the `statsmodels` package." in en

    en, zh = failed(
        "r", "Error in library(Seurat) : there is no package called \u2018Seurat\u2019"
    )
    # G-20: which package, whether the managed R environment has it, and how
    # to get it. Seurat is not in it; there is still no R package installer.
    assert "This R environment does not have the `Seurat` package" in en
    assert "the managed R environment does not include it either" in en
    assert "not installed from a session" in en
    assert "Build managed R environment" not in en
    assert "当前 R 环境没有 `Seurat` 包" in zh
    en, zh = failed(
        "r", "Error in library(ggplot2) : there is no package called ‘ggplot2’"
    )
    assert "The managed R environment includes it" in en
    assert "“Build managed R environment” in Settings → Compute" in en
    assert "托管的 R 环境自带它" in zh and "构建托管的 R 环境" in zh

    # H-29: an ordinary failure states the fact; it promises no retry.
    other, _ = failed("python", "ValueError: bad input")
    assert other == "This cell failed: `ValueError: bad input`."


def test_code_outcome_narration_uses_real_error_and_redacts_secrets():
    action = CodeCell("python", "raise RuntimeError('hidden source')")
    failed = ExecutionOutcome(
        observation=(
            "[Observation]\nERROR (cell line 1):\nTraceback...\n"
            "RuntimeError: api_key=very-secret-value"
        )
    )

    text = outcome_narration(action, failed, "en", had_public_prose=True)

    assert "This cell failed" in text
    assert "RuntimeError" in text
    assert "very-secret-value" not in text
    assert "hidden source" not in text


def test_the_failure_headline_is_the_exception_line_not_the_last_line():
    """CHAT-3: the chat said "这个 Cell 执行失败：`^^^^^^^`" because a patsy
    error ends with the formula and a caret line under its exception header."""
    action = CodeCell("python", "smf.ols('lag_h ~ C(rpoS) * C(relA)', data=params)")
    patsy = (
        "Traceback (most recent call last):\n"
        '  File "site-packages/patsy/compat.py", line 40, in call_and_wrap_exc\n'
        "    return f(*args, **kwargs)\n"
        '  File "<string>", line 1, in <module>\n'
        "TypeError: 'Series' object is not callable\n"
        "\n"
        "The above exception was the direct cause of the following exception:\n"
        "\n"
        "Traceback (most recent call last):\n"
        '  File "<kernel:47>", line 7, in <module>\n'
        '    model = smf.ols("lag_h ~ C(rpoS) * C(relA)", data=sub).fit()\n'
        "            ~~~~~~~^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^\n"
        '  File "site-packages/patsy/compat.py", line 43, in call_and_wrap_exc\n'
        "    raise new_exc from e\n"
        "patsy.PatsyError: Error evaluating factor: TypeError: 'Series' object "
        "is not callable\n"
        "    lag_h ~ C(rpoS) * C(relA)\n"
        "            ^^^^^^^"
    )

    def narrate(error: str, language: str = "zh") -> str:
        outcome = ExecutionOutcome(
            observation=f"[Observation]\nERROR (cell line 7):\n{error}\n"
            "[system] The cell stopped at the first exception."
        )
        return outcome_narration(action, outcome, language)

    zh = narrate(patsy)
    assert "^^^" not in zh and "lag_h ~" not in zh
    assert (
        "`patsy.PatsyError: Error evaluating factor: TypeError: 'Series' object "
        "is not callable`" in zh
    )
    assert "`patsy.PatsyError: Error evaluating factor" in narrate(patsy, "en")

    # No traceback header (a compile error): the last ``Name: message`` line.
    syntax = '  File "<kernel:3>", line 1\n    x = = 1\n        ^\nSyntaxError: invalid syntax'
    assert "`SyntaxError: invalid syntax`" in narrate(syntax)
    # An exception with no message is still the headline.
    bare = (
        "Traceback (most recent call last):\n"
        '  File "<kernel:3>", line 1, in <module>\n    assert ok\n           ^^\n'
        "AssertionError"
    )
    assert "`AssertionError`" in narrate(bare)
    # Nothing recognisable: the last line that is not a caret/underline line.
    r_error = (
        "Error in library(ggplot2) :\n  there is no package called 'ggplot2'\n  ^~~~"
    )
    assert "there is no package called" in narrate(r_error)
    assert "^~~~" not in narrate(r_error)


def test_a_refused_host_call_is_narrated_as_a_refusal_not_a_failure():
    # A denial used to read "这个 Cell 执行失败：RuntimeError: bash: host
    # authorization unavailable; command was not executed": the user's own
    # "no" as a crash, in English internals.
    action = CodeCell("python", "host.bash('ls')")

    def outcome(last_line: str) -> ExecutionOutcome:
        return ExecutionOutcome(
            observation=(
                "[Observation]\nERROR (cell line 1):\nTraceback (most recent call last):\n"
                f'  File "<kernel:3>", line 1, in <module>\n{last_line}'
            )
        )

    declined = outcome(
        "RuntimeError: bash: Permission denied: 不需要定义工具; command was not executed"
    )
    zh = outcome_narration(action, declined, "zh")
    assert "运行出错" not in zh and "RuntimeError" not in zh
    assert "未获批准" in zh and "不需要定义工具" in zh
    en = outcome_narration(action, declined, "en")
    assert "failed" not in en.lower() and "Permission denied" not in en
    assert "not approved" in en and "不需要定义工具" in en

    no_reason = outcome(
        "RuntimeError: host.web_fetch error: Permission denied: denied by user"
    )
    assert "被你拒绝了" in outcome_narration(action, no_reason, "zh")
    assert "declined by you" in outcome_narration(action, no_reason, "en")

    stopped = outcome(
        "RuntimeError: bash: Permission denied: turn cancelled; command was not executed"
    )
    assert outcome_narration(action, stopped, "zh") == ""

    timed_out = outcome(
        "RuntimeError: host.mcp_call error: Permission denied: approval timed out"
    )
    assert "超时" in outcome_narration(action, timed_out, "zh")

    # An OS PermissionError is a real failure and is still narrated as one.
    os_error = outcome("PermissionError: [Errno 13] Permission denied: '/etc/shadow'")
    assert "运行出错" in outcome_narration(action, os_error, "zh")

    for line in (
        outcome_narration(action, declined, "zh"),
        outcome_narration(action, declined, "en"),
        outcome_narration(action, no_reason, "zh"),
        outcome_narration(action, timed_out, "en"),
    ):
        assert is_progress_narration(line), line


def test_code_only_success_has_honest_running_and_actual_output_status():
    action = CodeCell("python", "print('a')\nprint('b')")
    outcome = ExecutionOutcome(
        observation="[Observation]\nstdout:\na\nb\n[usage wall=0.1s cpu=0.1s rss=1kb]"
    )

    running = action_narration(action)
    assert "running it now" in running
    assert "actual output" in running
    assert "print('a')" not in running
    text = outcome_narration(action, outcome, "en", had_public_prose=False)
    assert text == "The cell finished. Output:\n```text\na\nb\n```"
    assert "running this analysis stage" not in text
    # Pre-action prose describes intent, not the execution result, so it must
    # not suppress the short post-Cell status.
    assert "```text\na\nb\n```" in outcome_narration(
        action, outcome, had_public_prose=True
    )


def test_post_cell_status_shows_output_and_never_calls_a_cell_successful():
    """RUN-1: the status said "completed successfully with N stdout line(s);
    the actual output is recorded in the Notebook" 40+ times a session --
    including for a cell whose pip subprocess exited 1. It now shows the first
    lines the cell printed, says the cell *finished*, and flags stderr."""
    action = CodeCell("python", "run()")
    many = "\n".join(f"row {i}" for i in range(1, 11))
    outcome = ExecutionOutcome(
        observation=(
            "[Observation]\nstdout:\n" + many + "\nstderr:\nWARNING: pip exited 1\n"
            "[system] This looks like blocked network access.\n"
            "[usage wall=1s cpu=1s rss=1kb]"
        )
    )
    en = outcome_narration(action, outcome, "en")
    assert "successfully" not in en
    assert en.startswith("The cell finished. First lines of its output:")
    assert "row 6" in en and "row 7" not in en
    assert "(10 lines in total; the full output is in the Notebook.)" in en
    assert "1 stderr line(s), which may contain warnings or errors" in en
    assert "blocked network" not in en  # a [system] hint is not stdout

    zh = outcome_narration(action, outcome, "zh")
    assert "成功" not in zh
    assert zh.startswith("单元已运行结束，输出的前几行：")
    assert "（共 10 行，完整输出在 Notebook。）" in zh
    assert "另有 stderr 1 行" in zh

    quiet = ExecutionOutcome(observation="[Observation]\n(no output)")
    assert outcome_narration(action, quiet, "zh") == "单元已运行结束，没有输出。"

    secret = ExecutionOutcome(
        observation="[Observation]\nstdout:\napi_key=sk-live-123\nok ``` fence"
    )
    shown = outcome_narration(action, secret, "en")
    assert "sk-live-123" not in shown and "api_key=<redacted>" in shown
    assert shown.count("```") == 2  # the output's own fence cannot close ours


def test_agent_prompt_documents_the_delegation_task_status_contract():
    """D5 parent-side guidance: the prompt tells the parent to read the
    machine-readable task_status instead of parsing child prose — additive
    fragment, the pinned literals around it survive verbatim."""
    assert "`task_status` (completed | partial | blocked | failed)" in SYSTEM_PROMPT
    assert "parse the child's prose" in SYSTEM_PROMPT
    assert "anything other than `completed`" in SYSTEM_PROMPT
    assert 'task_status="partial"' in SYSTEM_PROMPT


def test_agent_prompt_never_claims_post_fence_prose_runs_after_submit():
    assert "After it succeeds you may add" not in SYSTEM_PROMPT
    assert "Only prose BEFORE the action fence is user-visible" in SYSTEM_PROMPT
    assert "`import host` returns the same object" in SYSTEM_PROMPT
    assert "NEVER `import host`" not in SYSTEM_PROMPT
    assert "A foreground Cell is not a native tool call" in SYSTEM_PROMPT
    assert "`run_python_cell`" in SYSTEM_PROMPT
    assert "exact name present in the current tool declarations" in SYSTEM_PROMPT
    assert "must never replace an ordinary foreground Cell" in SYSTEM_PROMPT
    assert "exact native `list_skills`" in SYSTEM_PROMPT
    assert "zero-argument overview returns the exact total count" in SYSTEM_PROMPT
    assert "`collection` id and `offset=0`" in SYSTEM_PROMPT
    assert "returned `next_offset`" in SYSTEM_PROMPT
    assert "`list_dir` lists workspace files only" in SYSTEM_PROMPT
    assert "`host.skills.list()` only inside" in SYSTEM_PROMPT
    assert "1-4 completed" in SYSTEM_PROMPT
    assert "complete repair cell" in SYSTEM_PROMPT
    assert "only the tail" in SYSTEM_PROMPT
    assert "probes local hardware first" in SYSTEM_PROMPT
    assert "ask whether they already have it locally" in SYSTEM_PROMPT
    assert "download weights while that question is unanswered" in SYSTEM_PROMPT
    assert "A staged model asset is not admitted" in SYSTEM_PROMPT
    assert "terminal record succeeds" in SYSTEM_PROMPT
    assert "Missing code or weights is a bring-up condition" in SYSTEM_PROMPT
    assert all(
        key in SYSTEM_PROMPT
        for key in ("summary", "findings", "metrics", "limitations")
    )


def test_gateway_prompt_keeps_native_cells_and_host_rpcs_distinct():
    assert "exact declared native JSON tool" in _GATEWAY_PROMPT_EXTRA
    assert "`host.*` syntax is Python source" in _GATEWAY_PROMPT_EXTRA
    assert "a foreground Cell has no runner function" in _GATEWAY_PROMPT_EXTRA
    assert "exact native `list_skills`" in _GATEWAY_PROMPT_EXTRA
    assert "overview gives the exact total, curated names" in _GATEWAY_PROMPT_EXTRA
    assert "returned `next_offset`" in _GATEWAY_PROMPT_EXTRA
    assert "Only inside a fenced Python Cell use `host.skills.list()`" in (
        _GATEWAY_PROMPT_EXTRA
    )
    assert "do not use `list_dir` or `write_file`" in _GATEWAY_PROMPT_EXTRA
    assert "fall back to `exec_background`" in _GATEWAY_PROMPT_EXTRA


def test_completion_action_narration_does_not_expose_submit_source():
    text = action_narration(
        CodeCell("python", "host.submit_output({'ok': True}, ['Completed it'])")
    )

    assert text == ""
    assert "submit_output" not in text


def test_every_progress_line_this_module_writes_is_recognised():
    """The clean notebook export (NB-1) drops progress lines and keeps the
    model's narration. Recognition lives next to the templates; this walks
    every template so a reworded line cannot silently leak into exports."""
    actions = [
        CodeCell("python", "print(1)"),
        CodeCell("r", "print(1)"),
        NativeToolBatch(calls=(_call("web_search"), _call("web_fetch"))),
        *(
            NativeToolBatch(calls=(_call(name),))
            for name in (
                "web_search",
                "web_fetch",
                "write_file",
                "read_text_file",
                "env_use",
                "something_else",
            )
        ),
    ]
    outcomes = [
        ExecutionOutcome(observation="[Observation]\nstdout:\nok"),
        ExecutionOutcome(observation="[Observation]\n(no output)"),
        ExecutionOutcome(observation="[Observation]\nstderr:\nwarn"),
        ExecutionOutcome(
            observation="[Observation]\nERROR (cell line 1):\nTraceback\nValueError: x"
        ),
    ]
    bookkeeping = [
        ("host.todo_write([])", "{'ok': True, 'count': 0, 'todos': []}"),
        ("host.todo_write([])", "not a literal"),
        ("host.plan_update('s1', 'completed')", "{'ok': True}"),
        ("host.plan_read()", "{'plan': None}"),
        ("host.env.list()", "{'environments': [{'name': 'base'}]}"),
        ("host.env.list()", ""),
        ("host.env.use('lab_env')", "{'ok': True, 'env': {'name': 'lab_env'}}"),
        ("host.env.use('lab_env')", ""),
        (
            "host.env.create('work', ['statsmodels', 'nope'])",
            "{'ok': False, 'installed': ['statsmodels'], 'failed': ['nope'], "
            "'log': ' + statsmodels==0.15.0'}",
        ),
        ("host.env.create('work', ['x'])", "{'ok': False, 'installed': []}"),
        ("host.env.create('work', [])", "{'ok': True, 'installed': []}"),
        ("host.todo_write([])\nhost.env.list()", "{'environments': []}"),
    ]
    for language in ("en", "zh"):
        lines = [action_narration(action, language) for action in actions]
        lines += [
            action_narration(action, language, opening=False) for action in actions
        ]
        lines.append(
            action_narration(NativeToolBatch(calls=(_call("write_todos"),)), language)
        )
        lines += [
            outcome_narration(CodeCell("python", "x"), outcome, language)
            for outcome in outcomes
        ]
        lines += [
            outcome_narration(
                CodeCell("python", code),
                ExecutionOutcome(observation=f"[Observation]\nstdout:\n{echo}"),
                language,
            )
            for code, echo in bookkeeping
        ]
        lines += [cancellation_marker(r, language) for r in ("user", "auto_budget")]
        for line in lines:
            assert line and is_progress_narration(line), line
    for prose in (
        "Ages are right-skewed (median 61).",
        "I am running a sensitivity analysis next because the effect is small.",
        "我先看一下缺失值的分布。",
        "更新了计划：先做 QC，再拟合生长模型。",
        "Installed packages are enough; the fit converged for every well.",
    ):
        assert not is_progress_narration(prose), prose
    # Lines earlier versions wrote are still in stored sessions.
    for stored in (
        "Cell 已运行结束，没有输出。",
        "这个 Cell 执行失败：`ValueError: x`。下一轮会依据真实 traceback 修复。",
        "这个 Cell 里需要批准的操作被你拒绝了，没有执行。智能体会据此调整下一步。",
        "我已经准备好一个 Python Cell，正在执行；真实输出会持续记录到 Notebook。",
    ):
        assert is_progress_narration(stored), stored


def test_bookkeeping_cells_get_one_plain_line_not_their_raw_return_value():
    """CHAT-4: plan updates, environment listings and installs were narrated as
    "Cell 已运行结束，输出：" plus the call's raw return dict -- for an install,
    the interpreter's absolute path included."""

    def narrate(code: str, echo: str, language: str = "zh") -> str:
        outcome = ExecutionOutcome(
            observation=f"[Observation]\nstdout:\n{echo}\n[usage wall=0.1s cpu=0.1s rss=1kb]"
        )
        return outcome_narration(CodeCell("python", code), outcome, language)

    todos = (
        "{'ok': True, 'count': 3, 'todos': ["
        "{'id': 't1', 'content': 'QC', 'status': 'completed', 'priority': 'high'}, "
        "{'id': 't2', 'content': 'fit', 'status': 'completed', 'priority': 'high'}, "
        "{'id': 't3', 'content': 'report', 'status': 'in_progress', 'priority': 'low'}]}"
    )
    plan = 'host.todo_write([{"content": "QC", "status": "completed"}])'
    assert narrate(plan, todos) == "更新了计划（3 步，完成 2 步）。"
    assert narrate(plan, todos, "en") == "Updated the plan (3 steps, 2 done)."

    listing = (
        "{'environments': [{'name': 'base', 'current': True}, {'name': 'lab_env'}, "
        "{'name': 'struct'}, {'name': 'r'}], 'current': 'base', 'recommend': None}"
    )
    assert narrate('host.env.list(["openpyxl"])', listing) == "列出了 4 个环境。"
    assert narrate("print(host.env.list())", listing, "en") == "Listed 4 environments."

    install = (
        "{'ok': True, 'installed': ['statsmodels'], 'failed': [], 'log': 'Using "
        "Python 3.13 environment at: /home/someone/work/.venv\\nInstalled 2 "
        "packages in 54ms\\n + patsy==1.0.3\\n + statsmodels==0.15.0\\n', "
        "'interpreter': '/home/someone/work/.venv/bin/python', 'name': 'base'}"
    )
    for language, expected in (
        ("zh", "已安装 statsmodels 0.15.0。"),
        ("en", "Installed statsmodels 0.15.0."),
    ):
        text = narrate('host.env.create("base", ["statsmodels"])', install, language)
        assert text == expected
        assert "/home/someone" not in text and "interpreter" not in text

    # An echo that cannot be read back (cut by the output budget) still gets
    # a plain line, never the raw text.
    cut = "{'ok': True, 'count': 6, 'todos': [{'id': 't1', 'content': '…"
    assert narrate(plan, cut) == "更新了计划。"
    # Assigned and echoed is the same cell; anything else is real output.
    assert bookkeeping_calls("r = host.env.list()\nr") == ("env.list",)
    assert bookkeeping_calls("r = host.env.list()\nprint(r)") == ("env.list",)
    assert bookkeeping_calls("host.todo_write(todos)\nprint(df.head())") == ()
    assert bookkeeping_calls("host.web_fetch('https://example.org')") == ()
    assert bookkeeping_calls("not python (") == ()
    mixed = narrate("host.todo_write(todos)\nprint(len(df))", "48")
    assert mixed == "单元已运行结束，输出：\n```text\n48\n```"
    # A bookkeeping call that raised is still a failure, said as one.
    failed = ExecutionOutcome(
        observation="[Observation]\nERROR (cell line 1):\nTraceback (most recent call "
        "last):\nRuntimeError: host.plan_update error: no active plan for this session"
    )
    assert "运行出错" in outcome_narration(CodeCell("python", plan), failed, "zh")


def test_a_cell_that_only_registers_an_artifact_gets_one_line_not_its_path():
    """CHAT-4 follow-up: `print(host.save_artifact(...))` was narrated as
    "单元已运行结束，输出：" plus the returned dict, whose `path` is the
    snapshot's absolute location in this machine's data directory."""

    def narrate(code: str, echo: str, language: str = "zh") -> str:
        outcome = ExecutionOutcome(observation=f"[Observation]\nstdout:\n{echo}")
        return outcome_narration(CodeCell("python", code), outcome, language)

    saved = (
        "{'artifact_id': 'a-3d114679ee0d', 'version_id': 'v-4e29182b8516', "
        "'filename': 'fig_growth.png', 'path': "
        "'/home/someone/.openai4s/artifacts/v-e5d72409264e__fig_growth.png', "
        "'content_type': None, 'size_bytes': 472632, 'created_at': 1795167627993}"
    )
    code = 'art = host.save_artifact("fig_growth.png", "fig_growth.png")\nprint(art)'
    assert narrate(code, saved) == "已登记产物 fig_growth.png。"
    assert narrate(code, saved, "en") == "Registered the artifact fig_growth.png."
    assert narrate('host.save_artifact("demo.csv")', "") == "已登记产物。"
    assert narrate('host.save_artifact("demo.csv")', "", "en") == (
        "Registered an artifact."
    )
    # A name that is not one plain path segment is not repeated.
    odd = saved.replace("'fig_growth.png', 'path'", "'../x`y.png', 'path'")
    assert narrate(code, odd) == "已登记产物。"
    for language in ("zh", "en"):
        assert is_progress_narration(narrate(code, saved, language))
        assert is_progress_narration(narrate('host.save_artifact("a")', "", language))
    # The cleaned notebook export still keeps the cell that registered it.
    assert bookkeeping_calls(code) == ()


def test_cell_output_narration_shows_workspace_and_data_dir_paths_relative(
    tmp_path,
):
    """CHAT-4 follow-up: whatever a cell printed, the chat never repeats an
    absolute path under the session workspace or the data directory -- even
    when the line is long enough that the preview cuts it."""
    data_dir = tmp_path / "data"
    workspace = data_dir / "agent-workspaces" / "f-1"
    workspace.mkdir(parents=True)
    paths = narration_paths(workspace, data_dir)
    snapshot = f"{data_dir}/artifacts/v-e5d72409264e__fig_growth.png"
    printed = (
        f"{{'artifact_id': 'a-1', 'filename': 'fig_growth.png', "
        f"'path': '{snapshot}', 'content_type': None, 'size_bytes': 472632}}"
        + " " * 200
        + f"\nwrote {workspace}/fig_growth.png\ncwd {workspace}\n"
        f"{tmp_path}/datafile\n{data_dir}-other/x"
    )
    code = 'art = host.save_artifact("fig_growth.png")\nprint(art)\nshow(art)'
    outcome = ExecutionOutcome(observation=f"[Observation]\nstdout:\n{printed}")

    text = outcome_narration(CodeCell("python", code), outcome, "zh", local_paths=paths)

    assert str(data_dir) + "/" not in text and str(workspace) not in text
    assert "'path': '<data_dir>/artifacts/v-e5d72409264e__fig_growth.png'" in text
    assert "wrote ./fig_growth.png" in text
    assert "cwd .\n" in text
    # Only those two roots: a sibling or a longer name is left alone.
    assert f"{tmp_path}/datafile" in text and f"{data_dir}-other/x" in text

    failed = ExecutionOutcome(
        observation="[Observation]\nERROR (cell line 1):\nTraceback (most recent "
        "call last):\nFileNotFoundError: [Errno 2] No such file or directory: "
        f"'{workspace}/demo.csv'"
    )
    error = outcome_narration(CodeCell("python", "x"), failed, "en", local_paths=paths)
    assert "No such file or directory: './demo.csv'" in error
    assert str(workspace) not in error


def test_mid_task_narration_does_not_read_like_starting_over():
    """CHAT-4: "我先检查相关文件和数据，再…" reappeared mid-task as if the
    analysis had started again, and a failure promised a fix "from the real
    traceback"."""
    read = NativeToolBatch((_call("read_text_file"),))
    search = NativeToolBatch((_call("web_search"),))
    for language, first in (("zh", "先"), ("en", "first")):
        assert first in action_narration(search, language)
        assert first not in action_narration(search, language, opening=False)
    assert "先" in action_narration(read, "zh")
    assert action_narration(read, "zh", opening=False) == "我正在查看相关文件和数据。"
    assert (
        action_narration(read, "en", opening=False)
        == "I am looking at the relevant files and data."
    )

    failed = ExecutionOutcome(
        observation="[Observation]\nERROR (cell line 1):\nTraceback\nValueError: x"
    )
    for language in ("zh", "en"):
        text = outcome_narration(CodeCell("python", "x"), failed, language)
        assert "traceback" not in text.lower() and "下一轮" not in text
        assert "`ValueError: x`" in text


def test_a_truncated_output_reports_its_real_size_not_the_preview_lines():
    """A long stdout reaches the model as head + omission marker + tail; the
    status counted that preview ("160 stdout line(s)" for 3001 lines)."""
    from openai4s.agent.runtime import format_observation

    out = "\n".join(f"row {i} " + "x" * 40 for i in range(3001))
    observation = format_observation(
        {"stdout": out, "stderr": "", "error": None, "cwd": None}
    )
    outcome = ExecutionOutcome(observation=observation)
    en = outcome_narration(CodeCell("python", "x"), outcome, "en")
    assert en.startswith("The cell finished. First lines of its output:")
    assert f"{len(out):,} characters in total" in en
    assert "lines in total" not in en and "omitted" not in en
    zh = outcome_narration(CodeCell("python", "x"), outcome, "zh")
    assert f"共 {len(out):,} 个字符" in zh


def test_the_summary_separates_deliverables_and_reads_metrics_plainly():
    """ART-8: 14 "artifacts" mixed figures and tables with helper scripts and
    copies of inputs, and metrics read as raw keys (cox_tmb_HR_low: 0.42712)."""
    artifacts = [
        {"artifact_id": "a1", "filename": "fig1_survival.png", "version_id": "v-1"},
        {"artifact_id": "a2", "filename": "cox_results.csv", "version_id": "v-2"},
        {"artifact_id": "a3", "filename": "survival_lib.py", "version_id": "v-3"},
        {
            "artifact_id": "a4",
            "filename": "project-inputs/cohort.csv",
            "version_id": "v-4",
        },
    ]
    text = completion_message(
        {
            "output": {
                "summary": "Done.",
                "metrics": {"cox_tmb_HR_low": 0.427123, "n": 120},
            }
        },
        artifacts,
        language="en",
    )
    deliverables = text.split("Artifacts:\n", 1)[1].split("\n\n", 1)[0]
    assert "fig1_survival.png" in deliverables and "cox_results.csv" in deliverables
    assert "survival_lib.py" not in deliverables
    assert "Working files (scripts, logs, input copies; 2):" in text
    assert "[survival_lib.py](" in text and "[project-inputs/cohort.csv](" in text
    # G-104: read plainly, in a two-column table.
    assert "| cox tmb HR low | 0.427123 |" in text
    assert "| n | 120 |" in text

    zh = completion_message(
        {"output": {"summary": "完成"}}, artifacts[2:], language="zh"
    )
    assert "产物：" not in zh
    assert "过程文件（脚本、日志、输入副本，2 个）：" in zh


def test_metrics_show_the_values_the_agent_submitted():
    """SCI-24: four significant figures turned 1019.14 Da into 1019 beside a
    findings line that said 1019.14, and t = -4.6602 into -4.66."""
    metrics = {
        "peptide_avg_MW_Da": 1019.14,
        "welch_t": -4.6602,
        "welch_df": 7.6113,
        "ci95_low": -1.8591,
        "p_value": 0.001853,
        "tiny": 1.853e-07,
        # Float noise and an unrounded statistic lose only the tail.
        "noise": 0.30000000000000004,
        "unrounded": -4.660219384712,
        "n": 9,
    }
    text = completion_message(
        {"output": {"summary": "Done.", "metrics": metrics}}, language="en"
    )
    body = text.split("Metrics:\n", 1)[1]

    # G-104: one table row per metric.
    for shown in (
        # The unit is set apart from the name.
        "| peptide avg MW (Da) | 1019.14 |",
        "| welch t | -4.6602 |",
        "| welch df | 7.6113 |",
        "| ci95 low | -1.8591 |",
        "| p value | 0.001853 |",
        "| tiny | 1.853e-07 |",
        "| noise | 0.3 |",
        "| unrounded | -4.660219 |",
        "| n | 9 |",
    ):
        assert shown in body, shown
    readable = completion_message(
        {
            "output": {
                "summary": "Done.",
                "metrics": {"dose_uM": 5, "width_um": 2, "yield_pct": 41.5},
            }
        }
    )
    assert "| dose (µM) | 5 |" in readable
    assert "| width (µm) | 2 |" in readable
    assert "| yield (%) | 41.5 |" in readable


def test_unfinished_turns_are_counted_back_to_the_last_finished_one():
    def row(seq, role, at, metadata=None):
        return {"seq": seq, "role": role, "created_at": at, "metadata": metadata}

    failed = '{"failure": {"code": "max_turns"}}'
    stopped = {"cancelled": {"reason": "user"}}
    rows = [
        row(0, "user", 100),
        row(1, "assistant", 110),  # finished
        row(2, "user", 200),
        row(3, "assistant", 210, failed),
        row(4, "user", 300),
        row(5, "assistant", 305),
        row(6, "assistant", 310, stopped),
    ]
    assert unfinished_turns_since(rows) == 200
    # Newest-first input, as the gateway reads it, gives the same answer.
    assert unfinished_turns_since(list(reversed(rows))) == 200
    # The last turn finished: nothing carries over.
    assert unfinished_turns_since(rows[:2]) is None
    # A turn nothing answered (the daemon died in it) did not finish either.
    assert unfinished_turns_since([*rows[:2], row(2, "user", 200)]) == 200
    assert unfinished_turns_since([]) is None


def test_completed_work_leaves_out_what_the_summary_and_findings_said():
    """SCI-15: "Keep it short" came back as a summary, five findings and a
    "Completed work" list that named the same identifiers a third time."""
    output = {
        "summary": (
            "Loaded the literature-review skill and grounded every identifier in "
            "live database records. Crambin: UniProt accession P01542; one PDB "
            "ID: 1CRN, verified in NCBI's structure database. Two real crambin "
            "crystal-structure papers, each with PMID and DOI verified in PubMed. "
            "Sequence length re-confirmed as 46 amino acids."
        ),
        "findings": [
            "UniProt: P01542 - Crambin, entry name CRAM_CRAAB, length 46 aa.",
            "Length re-check: the NCBI protein record for UniProt P01542 states "
            "46 aa, matching the UniProt search result.",
        ],
    }
    bullets = [
        "Verified UniProt P01542 (crambin, 46 aa) and PDB entry 1CRN from live "
        "database records",
        "Verified two crambin crystal-structure papers with PMID and DOI",
        "Re-confirmed the 46-aa sequence length via the NCBI record of the "
        "UniProt entry",
        # Something the message has not said yet stays.
        "Used the skill's retrieve-first approach for every identifier",
    ]
    text = completion_message(
        {"output": output, "completion_bullets": bullets}, language="en"
    )

    done = text.split("Completed work:\n", 1)[1]
    assert done.strip() == (
        "- Used the skill's retrieve-first approach for every identifier"
    )

    # Nothing left to add: no heading at all.
    covered = completion_message(
        {"output": output, "completion_bullets": bullets[:3]}, language="en"
    )
    assert "Completed work:" not in covered

    # Chinese bullets are compared by character pairs.
    zh = completion_message(
        {
            "output": {
                "summary": "已核实 UniProt 编号 P01542 与 PDB 结构 1CRN。",
                "findings": ["两条记录的序列长度一致"],
            },
            "completion_bullets": [
                "核实了 UniProt 编号 P01542 与 PDB 结构 1CRN",
                "导出了比对表",
            ],
        },
        language="zh",
    )
    assert "完成内容：\n- 导出了比对表" in zh
    assert "- 核实了" not in zh


def test_the_summary_groups_deliverables_by_kind():
    """ART-1: 26 links in one flat newest-first list; the report was item 3."""
    artifacts = [
        {"artifact_id": f"a{n}", "filename": name, "version_id": f"v-{n}"}
        for n, name in enumerate(
            (
                "Fig2_parameters.svg",
                "qc_log.csv",
                "growth_report.md",
                "Fig1_curves.png",
                "model.pt",
                "scratch_inspect.py",
            )
        )
    ]
    text = completion_message({"output": {"summary": "完成"}}, artifacts, language="zh")
    block = text.split("产物：\n", 1)[1].split("\n\n", 1)[0].splitlines()
    assert [line for line in block if not line.startswith("  ")] == [
        "- 报告",
        "- 图",
        "- 表与数据",
        "- 其他",
    ]
    assert block[1].startswith("  - [growth_report.md](")
    # Within a group the order the caller gave is kept.
    assert [line.split("]")[0] for line in block[3:5]] == [
        "  - [Fig2_parameters.svg",
        "  - [Fig1_curves.png",
    ]
    assert "scratch_inspect.py" not in "\n".join(block)
    assert "过程文件（脚本、日志、输入副本，1 个）：" in text

    # One kind only: nothing to tell apart, so no group line.
    flat = completion_message(
        {"output": {"summary": "Done."}}, artifacts[:1] + artifacts[3:4], language="en"
    )
    assert "Artifacts:\n- [Fig2_parameters.svg](" in flat
    assert "- Figures" not in flat


def test_the_summary_never_links_the_platforms_own_spill_files():
    """ART-4: a context-output-*.json spill is the platform's bookkeeping. It is
    stored hidden, but a row that reaches the summary anyway (un-hidden, or an
    older caller) must not be offered as a result or as a working file."""
    text = completion_message(
        {"output": {"summary": "Done."}},
        [
            {"artifact_id": "a1", "filename": "fit.csv", "version_id": "v-1"},
            {
                "artifact_id": "a2",
                "filename": "context-output-0123456789abcdef.json",
                "version_id": "v-2",
            },
        ],
        language="en",
    )
    assert "[fit.csv](" in text
    assert "context-output" not in text
    assert "Working files" not in text


def test_an_r_cell_takes_its_article_and_old_rows_are_still_recognised():
    """SCI-35: the English progress line said "I have prepared a R cell"."""
    text = action_narration(CodeCell("r", "print(1)"), "en")
    assert text.startswith("I have prepared an R cell")
    assert action_narration(CodeCell("python", "print(1)"), "en").startswith(
        "I have prepared a Python cell"
    )
    assert is_progress_narration(text)
    # Rows stored before the fix still leave the clean notebook export.
    assert is_progress_narration(text.replace("an R cell", "a R cell"))
