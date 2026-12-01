"""G-29: example sessions from fields other than biology.

The bundled example was a single biology analysis. Five more -- chemistry,
clinical research, physics, social science, engineering -- are seeded on
demand, run real code in the session's kernel with no model call and no
network, produce one figure each when matplotlib is there and a table
either way, and are seeded at most once.
"""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from openai4s.config import Config, LLMConfig
from openai4s.server import example_disciplines
from openai4s.server import gateway as gateway_mod
from openai4s.server import local_auth
from openai4s.store import get_store


class _Hub:
    def __init__(self):
        self.events: list[dict] = []

    def emitter(self, root_frame_id):
        return self.events.append

    def broadcast(self, root_frame_id, event):
        return None


def _cfg(tmp_path):
    return Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )


def _run_cells(cells, cwd: Path, *, block_matplotlib: bool = False) -> str:
    """Run the cells in one fresh interpreter, as one kernel would."""
    prelude = "import sys\n"
    if block_matplotlib:
        prelude += "sys.modules['matplotlib'] = None\n"
    program = (
        prelude
        + "ns = {}\n"
        + "".join(
            f"exec(compile({code!r}, 'cell{index}', 'exec'), ns)\n"
            for index, code in enumerate(cells, start=1)
        )
    )
    done = subprocess.run(
        [sys.executable, "-I", "-c", program],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def _matplotlib_available() -> bool:
    try:
        import matplotlib  # noqa: F401
    except ImportError:
        return False
    return True


def test_there_are_at_least_four_examples_from_distinct_non_biology_fields():
    fields = [example.field for example in example_disciplines.EXAMPLES]
    assert len(example_disciplines.EXAMPLES) >= 4
    assert len(set(fields)) == len(fields)
    assert "biology" not in fields
    for example in example_disciplines.EXAMPLES:
        assert (
            set(example.name)
            == set(example.prompt)
            == set(example.closing)
            == {
                "en",
                "zh",
            }
        )


@pytest.mark.parametrize("example", example_disciplines.EXAMPLES, ids=lambda e: e.key)
def test_each_example_is_real_deterministic_code(example, tmp_path):
    first, second = tmp_path / "a", tmp_path / "b"
    first.mkdir()
    second.mkdir()
    out_a = _run_cells(example.cells, first)
    out_b = _run_cells(example.cells, second)
    # The same printed values and the same table bytes, run after run.
    assert out_a == out_b
    table_a = (first / example.table).read_bytes()
    assert (
        hashlib.sha256(table_a).digest()
        == hashlib.sha256((second / example.table).read_bytes()).digest()
    )
    assert len(table_a.splitlines()) > 5
    if _matplotlib_available():
        assert (first / example.figure).read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize("example", example_disciplines.EXAMPLES, ids=lambda e: e.key)
def test_without_matplotlib_the_table_still_stands(example, tmp_path):
    out = _run_cells(example.cells, tmp_path, block_matplotlib=True)
    assert "matplotlib is not installed" in out
    assert not (tmp_path / example.figure).exists()
    assert (tmp_path / example.table).exists()


def test_published_numbers_come_out_of_the_survival_example(tmp_path):
    example = next(e for e in example_disciplines.EXAMPLES if e.field == "clinical")
    out = _run_cells(example.cells[:1], tmp_path)
    # Freireich 1963 / Gehan 1965: the textbook medians and log-rank statistic.
    assert "6-MP     n=21 events=9 median remission=23 weeks" in out
    assert "placebo  n=21 events=21 median remission=8 weeks" in out
    assert "log-rank chi-square = 16.79" in out


def test_summary_lists_only_files_that_exist_and_says_why_a_figure_is_missing():
    example = example_disciplines.EXAMPLES[0]
    table = {"filename": example.table, "artifact_id": "a1", "version_id": "v1"}
    figure = {"filename": example.figure, "artifact_id": "a2", "version_id": "v2"}
    both = example_disciplines.summary_text(
        example, language="en", artifacts=[table, figure], cell_failures=[]
    )
    assert f"[{example.figure}](" in both
    assert f"[{example.table}](" in both
    assert "no model was called" in both
    text_only = example_disciplines.summary_text(
        example, language="zh", artifacts=[table], cell_failures=[]
    )
    assert "matplotlib" in text_only
    assert f"[{example.table}](" in text_only
    assert example.figure not in text_only


def test_seeding_runs_a_real_kernel_without_a_model_and_stops_it(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "openai4s.llm.chat",
        lambda *_a, **_k: (_ for _ in ()).throw(
            AssertionError("an example called a model")
        ),
    )
    cfg = _cfg(tmp_path)
    hub = _Hub()
    runner = gateway_mod.SessionRunner(cfg, hub, start_idle_sweeper=False)
    example = next(e for e in example_disciplines.EXAMPLES if e.field == "physics")
    try:
        result = example_disciplines.seed_one(example, runner, language="en")
        fid = result["frame_id"]
        assert result["status"] == "completed", result
        frame = runner.store.get_frame(fid)
        assert frame["project_id"] == example_disciplines.EXAMPLE_PROJECT
        assert frame["name"] == example.name["en"]
        assert runner.store.cell_count(fid) == len(example.cells)
        names = {
            row["filename"]
            for row in runner.store.list_artifacts({"root_frame_id": fid})
        }
        assert example.table in names
        if _matplotlib_available():
            assert example.figure in names
        messages = runner.store.list_messages(fid)
        assert [m["role"] for m in messages] == ["user", "assistant"]
        assert messages[0]["content"] == example.prompt["en"]
        assert f"[{example.table}](" in messages[-1]["content"]
        # The kernel is not left running behind the example.
        state = runner._sessions.get(fid)  # noqa: SLF001
        assert state is None or not state.kernels.status("python")["alive"]
    finally:
        runner.close()


@pytest.mark.stubbed_backend
def test_each_example_is_seeded_once_in_the_order_asked(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    ran: list[str] = []

    def _fake_run_repl(self, root_frame_id, project_id, code, *args, **kwargs):
        ran.append(root_frame_id)
        return {"status": "completed", "cell": {"error": None}}

    monkeypatch.setattr(gateway_mod.SessionRunner, "run_repl", _fake_run_repl)
    try:
        keys = [e.key for e in example_disciplines.EXAMPLES]
        first = example_disciplines.seed(
            runner, language="zh", order=["engineering_rc_filter", "nope"]
        )
        assert [row["key"] for row in first][0] == "engineering_rc_filter"
        assert sorted(row["key"] for row in first) == sorted(keys)
        assert example_disciplines.seed(runner, language="en") == []
        # A deleted example session is seeded again; the others are not.
        gone = first[0]["frame_id"]
        runner.delete_session(gone)
        again = example_disciplines.seed(runner, language="en")
        assert [row["key"] for row in again] == ["engineering_rc_filter"]
        listed = example_disciplines.catalog(get_store(cfg.db_path))
        assert all(row["frame_id"] for row in listed)
        zh = next(row for row in first if row["key"] == "chemistry_titration")
        assert (
            get_store(cfg.db_path).get_frame(zh["frame_id"])["name"]
            == "化学：酸碱滴定曲线"
        )
    finally:
        runner.close()


def _route(tmp_path):
    cfg = _cfg(tmp_path)
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    handler_class = gateway_mod.make_handler(cfg, _Hub(), runner)
    token = local_auth.read_token(tmp_path) or ""

    def call(method, path, body=None):
        handler = object.__new__(handler_class)
        handler._correlation_id = "req-1"
        sent: dict = {}
        handler._send = (
            lambda code, payload, ctype, extra=None, security=None: sent.update(
                code=code, body=json.loads(payload.decode("utf-8"))
            )
        )
        handler.command = method
        handler.path = f"/api/v1{path}"
        raw = json.dumps(body or {}).encode("utf-8")
        handler.headers = {
            "Content-Length": str(len(raw)) if body is not None else "0",
            "Content-Type": "application/json",
            local_auth.TOKEN_HEADER: token,
        }
        handler.rfile = io.BytesIO(raw if body is not None else b"")
        handler._route(method)
        return sent

    return runner, call


def test_the_route_lists_the_examples_and_wants_a_confirmation(tmp_path):
    runner, call = _route(tmp_path)
    try:
        listed = call("GET", "/example/disciplines")
        assert listed["code"] == 200
        rows = listed["body"]["examples"]
        assert [row["key"] for row in rows] == [
            e.key for e in example_disciplines.EXAMPLES
        ]
        assert all(row["frame_id"] is None and row["field"] for row in rows)
        assert listed["body"]["running"] is False
        refused = call("POST", "/example/disciplines", {})
        assert refused["code"] == 400
        assert refused["body"]["code"] == "confirmation_required"
        assert not runner.store.browse_frames(
            project_id=example_disciplines.EXAMPLE_PROJECT, roots_only=True
        )
    finally:
        runner.close()


def test_cells_print_nothing_machine_local():
    for example in example_disciplines.EXAMPLES:
        for code in example.cells:
            assert "/Users/" not in code and "/home/" not in code
            assert textwrap.dedent(code) == code
