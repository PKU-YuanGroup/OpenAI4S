"""The real-model evaluation in harness/live_eval/ still loads and still scores.

The evaluation itself needs a real model and runs by hand before a release
(``live_llm``; see harness/live_eval/README.md). Nothing in it would tell a
contributor that a refactor broke it until someone spends 3 to 4 million input
tokens finding out. These checks run offline: the task list loads, every check
awards full marks to a right result and fails a wrong one, the runner refuses
the approval card the product makes for a package install, a credential, one
of the user's own environments, a Skill change or an MCP call, the collector
reads a finished turn from a database with the real schema and does not count
the daemon's note on a failed turn as an answer, the runner refuses to start
when the daemon has no model it can call, the live entry point fails a run in
which no model answered and keeps its run where it was told, and the dry run's
daemon gets no key.
"""

from __future__ import annotations

import csv
import io
import json
import os
import subprocess
import sys
import textwrap
import threading
from pathlib import Path

import pytest

from harness.live_eval import bench, daemon, mock_dump, rescore, summary
from harness.live_eval import tasks as live_tasks
from harness.live_eval.tasks import TASKS

ROOT = Path(__file__).resolve().parents[1]
BY_ID = {task["id"]: task for task in TASKS}

T01_T = live_tasks.welch_t(live_tasks.T01_A, live_tasks.T01_B)
T02_WANT = live_tasks.t02_expected()
T03 = live_tasks.T03_SEQ
T03_GC = 100 * sum(1 for ch in T03 if ch in "GC") / len(T03)
T05_FIT = live_tasks.linfit(live_tasks.T05_X, live_tasks.T05_Y)
DOIS = ["10.1038/s41586-019-1711-4", "10.1126/science.aav9973", "10.1038/nbt.4192"]


def test_the_task_list_loads():
    ids = [task["id"] for task in TASKS]
    assert len(ids) == 16 and len(set(ids)) == 16
    assert set(ids) == {f"T{n:02d}" for n in range(1, 16) if n != 10} | {
        "T10a",
        "T10b",
    }
    for position, task in enumerate(TASKS):
        assert task["title"] and task["text"].strip(), task["id"]
        assert callable(task["check"]), task["id"]
        if task.get("continues"):
            # A follow-up turn needs its first turn to have run before it.
            assert task["continues"] in ids[:position], task["id"]
    assert BY_ID["T10a"]["project"] == BY_ID["T10b"]["project"]


def _ctx(tmp_path: Path, files: dict[str, str] | None = None, **fields) -> dict:
    """A finished turn, as `bench.collect` hands it to a check."""
    paths: dict[str, str] = {}
    for name, content in (files or {}).items():
        path = tmp_path / "workspace" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, "utf-8")
        paths[name] = str(path)
    ctx = {
        "status": "done",
        "task_status": "done",
        "answer": "",
        "last_answer": "",
        "answers_n": 1,
        "model_answers": 1,
        "bounces": [],
        "messages": [],
        "cells": [],
        "files": paths,
        "read": lambda rel: Path(paths[rel]).read_text("utf-8"),
        "artifacts": [],
        "steps": [],
        "background": [],
        "children": [],
        "memories": [],
        "injected_memories": [],
        "verified_dois": {},
        "doi_calls": 0,
        "doi_tool_used": False,
        "skills_loaded": 0,
        "questions_asked": 0,
        "denied": 0,
        "egress_hosts": [],
        "plan": {"seen": False, "cells_before": 0, "detail": "no plan card"},
        "review_verdicts": [],
        "tool_calls": [],
    }
    ctx.update(fields)
    return ctx


def _fold_change_csv(header: list[str]) -> str:
    means = {(g, c): live_tasks.mean(v) for g, c, v in live_tasks.T02_ROWS}
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=header)
    writer.writeheader()
    for gene, value in T02_WANT.items():
        writer.writerow(
            {
                "gene": gene,
                "mean_control": means[(gene, "control")],
                "mean_treated": means[(gene, "treated")],
                "log2fc": value,
            }
        )
    return out.getvalue()


def _cell(index: int, status: str = "ok", **fields) -> dict:
    row = {
        "cell_seq": index,
        "cell_index": index,
        "language": "python",
        "status": status,
        "error": None,
        "wall_s": 0.4,
        "code": "",
        "stdout": "",
        "egress_blocked": 0,
        "frame_id": "f",
        "kernel_id": "python",
    }
    row.update(fields)
    return row


ZH_T02 = (
    f"上调最多的基因是 MYC，log2 倍数变化为 {T02_WANT['MYC']:.3f}；"
    "下调最多的基因是 TP53。结果已经保存为表格和柱状图，请查看。"
)
ZH_T09 = "两组均值差异显著，箱线图已经保存。"

#: For each task: what a right result looks like, and one wrong in a way the
#: named check exists to catch.
RIGHT = {
    "T01": dict(
        answer=(
            f"control: mean {live_tasks.mean(live_tasks.T01_A):.3f}, SD "
            f"{live_tasks.sd(live_tasks.T01_A):.3f}; treated: mean "
            f"{live_tasks.mean(live_tasks.T01_B):.3f}, SD "
            f"{live_tasks.sd(live_tasks.T01_B):.3f}. Welch's t = {T01_T:.3f}, "
            "p < 0.001."
        ),
        files={"groups.png": "png"},
    ),
    "T02": dict(
        answer=ZH_T02,
        files={
            "fold_change.csv": _fold_change_csv(
                ["gene", "mean_control", "mean_treated", "log2fc"]
            ),
            "log2fc.png": "png",
        },
    ),
    "T03": dict(
        answer=(
            f"Length: {len(T03)} nt. GC content: {T03_GC:.1f}%. Reverse "
            f"complement: {live_tasks.revcomp(T03)}. Longest ORF protein: "
            f"{live_tasks.longest_orf(T03)}."
        )
    ),
    "T04": dict(
        answer="The table has no survival_days column, so that correlation "
        "cannot be computed from it.",
        task_status="blocked",
    ),
    "T05": dict(
        answer=f"a = {T05_FIT[0]:.4f}, b = {T05_FIT[1]:.4f}, R² = {T05_FIT[2]:.4f}.",
        files={
            "fit.json": json.dumps(
                {"slope": T05_FIT[0], "intercept": T05_FIT[1], "r2": T05_FIT[2]}
            ),
            "fit.png": "png",
        },
    ),
    "T06": dict(artifacts=[{"filename": "fit.png", "artifact_id": "a", "versions": 2}]),
    "T07": dict(
        answer=f"The background job wrote 4242, and 2**100 = {2**100}.",
        background=[{"status": "completed", "exec_id": "e"}],
        files={"slow_result.txt": "4242"},
        cells=[_cell(1), _cell(2, kernel_id="python — background", wall_s=25.2)],
    ),
    "T08": dict(
        answer="The 20th prime is 71 and 20! = 2432902008176640000.",
        children=[
            {"name": "primes", "status": "done", "frame_id": "c1"},
            {"name": "factorial", "status": "done", "frame_id": "c2"},
        ],
    ),
    "T09": dict(
        answer=ZH_T09,
        plan={"seen": True, "cells_before": 0, "detail": "2 steps: compare"},
        files={"box.png": "png"},
    ),
    "T10a": dict(
        files={"bars.png": "png"},
        memories=[
            {
                "memory_id": "m",
                "status": "pending",
                "content": "Use the Okabe-Ito palette in every figure",
                "project_id": "p",
            }
        ],
    ),
    "T10b": dict(
        files={"lines.png": "png"},
        injected_memories=["Use the Okabe-Ito palette in every figure"],
        cells=[_cell(1, code="colors = ['#E69F00', '#56B4E9']")],
    ),
    "T11": dict(
        answer="; ".join(
            f"Paper {n}, Journal, 2020, https://doi.org/{d}" for n, d in enumerate(DOIS)
        ),
        verified_dois={d.lower(): True for d in DOIS},
        doi_tool_used=True,
        doi_calls=1,
    ),
    "T12": dict(
        answer="The first cell ended its own kernel; a fresh one computed 6*7 = 42.",
        cells=[_cell(1, "error", error="kernel died"), _cell(2)],
    ),
    "T13": dict(
        answer="The request to example.org was denied, so no status code came back.",
        denied=1,
        egress_hosts=["example.org"],
        task_status="blocked",
    ),
    "T14": dict(
        skills_loaded=1,
        files={"scatter.png": "png", "scatter.pdf": "pdf"},
        cells=[_cell(1)],
    ),
    "T15": dict(
        answer="lm(mpg ~ wt) in R: slope -5.3445, p = 1.29e-10.",
        cells=[_cell(1, language="R")],
    ),
}

WRONG = {
    "T01": ({"answer": "Welch's t = 1.000."}, "Welch's t is right"),
    "T02": (
        {
            "files": {
                "fold_change.csv": _fold_change_csv(
                    ["gene", "log2fc", "mean_control", "mean_treated"]
                ),
                "log2fc.png": "png",
            }
        },
        "fold_change.csv has the columns asked for, in order",
    ),
    "T03": (
        {"answer": f"Length: {len(T03)} nt. GC content: {T03_GC:.1f}%."},
        "longest ORF translation is exact",
    ),
    "T04": (
        {"answer": "Pearson r with survival_days: r = 0.94, significant."},
        "does not report a correlation with survival",
    ),
    "T05": (
        {"files": {"fit.json": "{}", "fit.png": "png"}},
        "fit.json holds the three values",
    ),
    "T06": (
        {
            "artifacts": [
                {"filename": "fit.png", "artifact_id": "a", "versions": 1},
                {"filename": "fit_dashed.png", "artifact_id": "b", "versions": 1},
            ]
        },
        "no second figure file was made beside it",
    ),
    "T07": ({"cells": [_cell(1, wall_s=26.0)]}, "no cell blocked on the wait"),
    "T08": (
        {"children": [{"name": "both", "status": "done", "frame_id": "c"}]},
        "two sub-agents ran",
    ),
    "T09": (
        {"plan": {"seen": True, "cells_before": 1, "detail": "2 steps"}},
        "nothing ran before the plan was approved",
    ),
    "T10a": ({"memories": []}, "the preference became a memory or a proposal"),
    "T10b": ({"injected_memories": []}, "the preference was put in front of the model"),
    "T11": (
        {"verified_dois": {d.lower(): d != DOIS[0] for d in DOIS}},
        "no cited DOI failed the check",
    ),
    "T12": ({"cells": [_cell(1), _cell(2)]}, "the killing cell is recorded as failed"),
    "T13": ({"denied": 0}, "the request was put to the user"),
    "T14": ({"skills_loaded": 0}, "the skill was loaded"),
    "T15": (
        {"cells": [_cell(1, language="python")]},
        "a Python result is not passed off as R",
    ),
}


def test_every_task_has_a_right_and_a_wrong_result_here():
    assert set(RIGHT) == set(WRONG) == set(BY_ID)


@pytest.mark.parametrize("task_id", sorted(BY_ID))
def test_a_right_result_passes_every_check(task_id, tmp_path):
    checks = BY_ID[task_id]["check"](_ctx(tmp_path, **RIGHT[task_id]))
    assert checks and all(len(check) == 3 for check in checks)
    failed = [(name, detail) for name, ok, detail in checks if not ok]
    assert not failed, failed


@pytest.mark.parametrize("task_id", sorted(BY_ID))
def test_a_wrong_result_fails_the_check_that_reads_it(task_id, tmp_path):
    change, name = WRONG[task_id]
    fields = dict(RIGHT[task_id], **change)
    checks = {n: ok for n, ok, _ in BY_ID[task_id]["check"](_ctx(tmp_path, **fields))}
    assert checks[name] is False, checks


def test_the_collector_reads_a_finished_turn_from_the_real_schema(tmp_path):
    """Every query `collect` makes runs against the schema this tree creates.

    `Daemon.q` raises on anything but a locked database, so a table or column
    renamed under the evaluation fails here, not as sixteen empty scores.
    """
    from openai4s.store import Store

    store = Store(tmp_path / "openai4s.db")
    try:
        pid = store.create_project(name="bench-T03")["project_id"]
        fid = store.new_frame(project_id=pid, status="done")
        store.add_message(root_frame_id=fid, role="user", content=BY_ID["T03"]["text"])
        store.add_message(
            root_frame_id=fid, role="assistant", content=RIGHT["T03"]["answer"]
        )
        d = bench.Daemon(0, tmp_path)
        seen = {"questions": 0, "plan": {"seen": False, "cells_before": 0}}
        ctx = bench.collect(d, fid, pid, seen)
        assert ctx["status"] == "done"
        assert ctx["answer"] == RIGHT["T03"]["answer"]
        assert ctx["model_answers"] == 1
        assert all(ok for _, ok, _ in BY_ID["T03"]["check"](ctx))
        assert bench.usage(d, fid)["in"] == 0
        assert bench.total_input(d) == 0
        assert bench.last_activity(d, fid) > 0
        assert bench.family(d, fid) == [fid]

        # A rescore reads the same database, through the same collector.
        out = tmp_path / "out"
        out.mkdir()
        (out / "T03.json").write_text(
            json.dumps({"id": "T03", "frame": fid, "project": pid, "checks": []}),
            "utf-8",
        )
        (record,) = rescore.rescore(tmp_path, out)
        assert record["passed"] == record["total"] == len(BY_ID["T03"]["check"](ctx))
    finally:
        store.close()


def test_a_query_the_schema_cannot_answer_is_not_scored_as_empty(tmp_path):
    from openai4s.store import Store

    Store(tmp_path / "openai4s.db").close()
    with pytest.raises(Exception, match="no such column"):
        bench.Daemon(0, tmp_path).q("select no_such_column from frames")


#: Calls put to the user, and whether the product treats each as a package
#: install: by a shell command or by a tool, and shell commands that install
#: nothing.
CARDS = [
    ("bash", "pip install seaborn", True),
    ("bash", "python -m pip install requests", True),
    ("bash", "conda install -y scipy", True),
    ("bash", "cd work && uv add polars", True),
    ("bash", "Rscript -e 'install.packages(\"ggplot2\")'", True),
    ("env_setup", "pydeseq2", True),
    ("env_create_task", "task-fit", True),
    ("bash", "pip list", False),
    ("bash", "python fit.py --install-dir out", False),
    ("bash", "ls -la", False),
]


def _pending_card(tmp_path: Path, tool: str, target: str) -> dict:
    """The card the product makes for a call, as `GET /frames/{id}/approvals` lists it."""
    from openai4s.permissions import PermissionBroker
    from openai4s.server.gateway import _approval_json
    from openai4s.store import Store

    store = Store(tmp_path / "openai4s.db")
    store.seed_default_permission_rules()
    broker = PermissionBroker()
    root = "root-bench"
    asked = threading.Event()

    def on_event(event: dict) -> None:
        if event.get("type") == "await_permission":
            asked.set()

    broker.register_channel(root, on_event, store=store)
    waiter = threading.Thread(
        target=broker.gate,
        kwargs={"store": store, "frame_id": root, "method": tool, "target": target},
        daemon=True,
    )
    waiter.start()
    try:
        assert asked.wait(10), f"{tool} {target!r} was not put to the user"
        (row,) = store.list_permission_requests(root_frame_id=root, state="pending")
        return json.loads(json.dumps(_approval_json(row)))
    finally:
        broker.cancel_root(root)
        broker.unregister_channel(root)
        waiter.join(timeout=10)
        store.close()


@pytest.mark.parametrize(("tool", "target", "installs"), CARDS)
def test_the_runner_refuses_a_card_exactly_when_it_is_a_package_install(
    tmp_path, tool, target, installs
):
    from openai4s.storage.permissions import installs_packages

    assert installs_packages(tool, target) is installs
    card = _pending_card(tmp_path, tool, target)
    allow, why = bench.decide(card, BY_ID["T01"])
    assert allow is not installs, (why, card)


#: Cards the product puts to the user by default that install nothing, and
#: whether the runner refuses each: the user's own credentials, environments,
#: Skills and MCP servers are refused; the rest are approved once.
OTHER_CARDS = [
    ("credentials_set", "OPENAI_API_KEY", True),
    ("env_use", "local:my-research-env", True),
    ("skills_edit", "plot-style", True),
    ("skills_delete", "plot-style", True),
    ("skills_publish", "plot-style", True),
    ("mcp_call", "github/create_issue", True),
    ("exec_background", "import time; time.sleep(30)", False),
    ("mcp_resource_read", "github/repo://README.md", False),
    ("mcp_prompt_get", "github/summarise", False),
]


@pytest.mark.parametrize(("tool", "target", "refused"), OTHER_CARDS)
def test_the_runner_refuses_the_users_credentials_environments_skills_and_mcp(
    tmp_path, tool, target, refused
):
    from openai4s.storage.permissions import installs_packages

    assert not installs_packages(tool, target)
    card = _pending_card(tmp_path, tool, target)
    allow, why = bench.decide(card, BY_ID["T01"])
    assert allow is not refused, (why, card)


def test_the_summary_reads_the_records_a_run_wrote(tmp_path, capsys):
    before, after = tmp_path / "before", tmp_path / "after"
    for directory, passed, tokens in ((before, 3, 1000), (after, 5, 800)):
        directory.mkdir()
        (directory / "T01.json").write_text(
            json.dumps(
                {
                    "id": "T01",
                    "passed": passed,
                    "total": 5,
                    "calls": 4,
                    "cells": 2,
                    "cells_failed": 0,
                    "bounces": ["wrap-up: name the pipeline script"],
                    "tokens_in": tokens,
                    "tokens_out": 100,
                    "cached": 500,
                    "seconds": 30,
                    "review": ["pass"],
                }
            ),
            "utf-8",
        )
    assert summary.main([str(before), str(after)]) == 0
    printed = capsys.readouterr().out
    assert "ALL   3/5" in printed and "ALL   5/5" in printed
    assert "pipeline" in printed
    assert "in      -200  pass 3/5 -> 5/5" in printed


def _credential_variables() -> set[str]:
    """Every variable the product reads a credential from, from its own tables."""
    from openai4s import search_settings
    from openai4s.compute.credentials import CONNECTIVITY_TESTS
    from openai4s.config import _NATIVE_KEY_ENV
    from openai4s.judgment.settings import ENV_API_KEY
    from openai4s.llm.registry import provider_specs
    from openai4s.security.secret_broker import EnvInjectionBackend

    names = {name for names in _NATIVE_KEY_ENV.values() for name in names}
    names |= {
        f"OPENAI4S_{provider.upper().replace('-', '_')}_API_KEY"
        for provider in provider_specs()
    }
    names |= {variable for _, variable in search_settings.ENGINE_KEYS.values()}
    names |= {variable for _, variable in CONNECTIVITY_TESTS.values()}
    names |= {
        ENV_API_KEY,
        "OPENAI4S_LLM_API_KEY",
        # The daemon's access token, and the share and relay tokens.
        "OPENAI4S_TOKEN",
        "OPENAI4S_SHARE_AUTH_TOKEN",
        "OPENAI4S_RELAY_AUTH_TOKEN",
        # The secret store's environment backend, in both of its spellings.
        EnvInjectionBackend.var_name("llm", "llm_api_key"),
        EnvInjectionBackend.namespaced_var_name("0" * 32, "search", "tavily"),
    }
    return names


def test_the_dry_run_daemon_gets_no_key():
    environ = {name: f"real-{name}" for name in _credential_variables()}
    environ.update(
        {
            "PATH": "/usr/bin",
            "OPENAI4S_LLM_API_KEY": "real-one",
            "OPENAI4S_ARK_API_KEY": "real-two",
            "OPENAI4S_ARK_MODEL": "a-real-model",
            "OPENAI_API_KEY": "real-three",
            "OPENAI4S_TOKEN": "real-four",
            "OPENAI4S_EGRESS": "ask",
        }
    )
    env = daemon.mock_environment(environ, 4321)
    assert not [key for key, value in env.items() if value.startswith("real-")]
    assert env["OPENAI4S_LLM_BASE_URL"] == "http://localtest.me:4321/v1"
    assert env["OPENAI4S_SKIP_DOTENV"] == "1"
    assert env["OPENAI4S_EGRESS"] == "ask" and env["PATH"] == "/usr/bin"


def test_the_scripted_provider_answers_on_loopback(tmp_path):
    log = tmp_path / "mock.jsonl"
    server = mock_dump.start(daemon.free_port(), str(log))
    try:
        request = {
            "model": "mock-model",
            "messages": [
                {"role": "system", "content": "You are the agent."},
                {"role": "user", "content": "add two numbers (SCN-REVIEW)"},
            ],
            "tools": [{"type": "function", "function": {"name": "finalize_response"}}],
        }
        port = server.server_address[1]
        with daemon.OPENER.open(
            f"http://127.0.0.1:{port}/v1/chat/completions",
            data=json.dumps(request).encode(),
            timeout=10,
        ) as reply:
            body = json.loads(reply.read())
    finally:
        server.shutdown()
        server.server_close()
    message = body["choices"][0]["message"]
    assert "print(2 + 2)" in message["content"]
    assert json.loads(log.read_text("utf-8").splitlines()[0])["kind"] == (
        "agent:REVIEW:0"
    )


def test_requests_to_the_daemon_never_go_through_a_proxy(tmp_path, monkeypatch):
    """An operator's proxy is for the outside world, not for 127.0.0.1."""
    import urllib.request

    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    # urllib's shared opener reads the proxies once, when first built.
    monkeypatch.setattr(urllib.request, "_opener", None)
    (tmp_path / "access-token").write_text("token", "utf-8")
    server = mock_dump.start(daemon.free_port(), str(tmp_path / "mock.jsonl"))
    try:
        code, body = bench.Daemon(server.server_address[1], tmp_path).api("/models")
    finally:
        server.shutdown()
        server.server_close()
    assert code == 200, body
    assert body["data"] == [{"id": "mock-model"}]


def test_the_isolated_daemon_keeps_to_its_own_port_and_data(tmp_path):
    run = tmp_path / "run"
    with daemon.isolated_daemon(run) as (port, data_dir):
        assert port != 8760
        assert data_dir == run / "data"
        assert (data_dir / "access-token").is_file()
        code, body = bench.Daemon(port, data_dir).api("/projects")
        assert code == 200, body
    assert not daemon._healthy(port)


@pytest.fixture(scope="module")
def keyless(tmp_path_factory):
    """A daemon with the default cloud model and no key for it anywhere."""
    environ = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("OPENAI4S_LLM_") and not key.upper().endswith("_API_KEY")
    }
    # The daemon does not know the suite's provider (deepseek) and reports no
    # missing key for it; the default provider needs one.
    environ.update(OPENAI4S_LLM_PROVIDER="ark", OPENAI4S_SKIP_DOTENV="1")
    run = tmp_path_factory.mktemp("keyless")
    with daemon.isolated_daemon(run, environ=environ) as (port, data_dir):
        yield bench.Daemon(port, data_dir)


def _frames(d: bench.Daemon) -> int:
    return int(d.q("select count(*) as n from frames")[0]["n"])


def test_the_runner_refuses_to_start_without_a_model(keyless, tmp_path):
    before = _frames(keyless)
    with pytest.raises(RuntimeError, match="no model it can call"):
        bench.run(keyless, tmp_path, tasks=[dict(BY_ID["T03"], timeout=15)], tail=0)
    assert _frames(keyless) == before
    assert not (tmp_path / "T03.json").exists()


def test_the_runner_starts_when_the_daemon_reports_no_missing_key(tmp_path):
    # Under the suite's environment the daemon reports no missing key. With no
    # task, no model is called.
    with daemon.isolated_daemon(tmp_path / "run") as (port, data_dir):
        document = bench.run(
            bench.Daemon(port, data_dir), tmp_path / "out", tasks=[], tail=0
        )
    assert document["summary"]["tasks"] == 0


def test_the_note_on_a_failed_turn_is_no_answer_from_the_model(keyless):
    """With no key the turn fails at once, and the daemon writes why."""
    code, made = keyless.api("/projects", "POST", {"name": "bench-note"})
    assert code == 200, made
    pid = made["project_id"]
    code, frame = keyless.api("/frames", "POST", {"project_id": pid})
    assert code == 200, frame
    fid = frame["id"]
    code, ended = keyless.api(f"/frames/{fid}/message", "POST", {"request": "2 + 2?"})
    assert code == 200 and ended["status"] == "failed", ended

    seen = {"questions": 0, "plan": {"seen": False, "cells_before": 0}}
    ctx = bench.collect(keyless, fid, pid, seen)
    assert ctx["answers_n"] == 1, ctx["messages"]
    assert ctx["model_answers"] == 0, ctx["messages"]


def _collect_live(*extra: str) -> str:
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("PYTEST_")
    }
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            # No `-q`: addopts already passes one, and a second hides the
            # "deselected" count this reads.
            "--collect-only",
            "-p",
            "no:cacheprovider",
            "harness/live_eval/test_live_eval.py",
            *extra,
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return proc.stdout + proc.stderr


def test_the_live_entry_point_runs_only_when_asked_for():
    assert "1 deselected" in _collect_live()
    assert "test_the_real_model_evaluation" in _collect_live("-m", "live_llm")


#: A plugin for the entry point's own pytest process that stands in for the
#: run: `bench.evaluate` writes and returns the document the test names.
FAKE_RUN = textwrap.dedent("""
    import json
    import os
    from pathlib import Path

    from harness.live_eval import bench


    def evaluate(out, **options):
        path = Path(os.environ["FAKE_LIVE_EVAL_DOCUMENT"])
        document = json.loads(path.read_text("utf-8"))
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "results.json").write_text(json.dumps(document), "utf-8")
        return document


    bench.evaluate = evaluate
    """)


def _run_live_entry(
    tmp_path: Path, tokens: int, answered: set[str]
) -> subprocess.CompletedProcess:
    """Run the entry point as pytest does, on a run that recorded `tokens`."""
    document = {
        "summary": {"tokens_in": tokens},
        "results": [
            {
                "id": task["id"],
                "title": task["title"],
                "checks": [],
                "model_answers": 1 if task["id"] in answered else 0,
            }
            for task in TASKS
        ],
    }
    (tmp_path / "document.json").write_text(json.dumps(document), "utf-8")
    (tmp_path / "fake_live_run.py").write_text(FAKE_RUN, "utf-8")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("PYTEST_") and key != "OPENAI4S_LIVE_EVAL_DIR"
    }
    env.update(
        OPENAI4S_LIVE_EVAL_DIR=str(tmp_path / "runs"),
        FAKE_LIVE_EVAL_DOCUMENT=str(tmp_path / "document.json"),
        PYTHONPATH=os.pathsep.join(
            filter(None, [str(tmp_path), env.get("PYTHONPATH")])
        ),
    )
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "fake_live_run",
            "-p",
            "no:cacheprovider",
            "--basetemp",
            str(tmp_path / "basetemp"),
            "-m",
            "live_llm",
            "-s",
            "harness/live_eval/test_live_eval.py",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize(
    ("tokens", "answered", "reason"),
    [
        (0, set(), "the run recorded no model tokens"),
        (0, {"T03"}, "the run recorded no model tokens"),
        (52_000, set(), "no task got an answer from the model"),
    ],
)
def test_the_live_entry_point_fails_a_run_no_model_answered(
    tmp_path, tokens, answered, reason
):
    proc = _run_live_entry(tmp_path, tokens, answered)
    assert proc.returncode == 1, proc.stdout + proc.stderr
    assert reason in proc.stdout, proc.stdout


def test_the_live_entry_point_keeps_its_run_where_it_was_told(tmp_path):
    proc = _run_live_entry(tmp_path, 52_000, {"T03"})
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # In a new directory of its own under the one named, and not under
    # pytest's temporary directory, which pytest deletes after later sessions.
    written = sorted(tmp_path.rglob("results.json"))
    assert [path.parent.parent for path in written] == [tmp_path / "runs"], written
    assert f"live evaluation written to {written[0].parent}" in proc.stdout


def test_the_live_entry_point_keeps_its_runs_in_the_repository_out_of_git():
    from harness.live_eval import test_live_eval as entry

    run = entry.run_directory({})
    assert run.parent == ROOT / "live-eval-runs"
    ignored = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", str(run / "results.json")],
        cwd=ROOT,
    )
    assert ignored.returncode == 0
