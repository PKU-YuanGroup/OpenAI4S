"""G-108: a standalone reproduction script for one Artifact version, on demand.

A variable that a Cell read has the value that its own kernel held at that moment.
The Cells of a session do not all share one: each branch goes on from the state of
its checkpoint, a revert goes back to an earlier one, and a background Cell has a
kernel of its own. The tests about that use a real session with a worker that runs
nothing. They name the Cells by their numbers.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s import llm
from openai4s.config import Config, LLMConfig
from openai4s.execution.dependencies import analyze_code
from openai4s.server import artifact_reproduction as repro
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.storage.branch_projection import project_branch_records
from openai4s.store import get_store
from tests import test_cell_numbers
from tests.test_background_cell_branch import _fork, _open


class _Hub:
    def emitter(self, root_frame_id: str):
        return lambda event: None

    def broadcast(self, root_frame_id: str, event: dict) -> None:
        return None


def _context(tmp_path: Path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key", model="worker-model"),
        max_turns=3,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = get_store(cfg.db_path)
    fid = store.new_frame(kind="turn", project_id="default", status="ready")
    st = gateway_mod.SessionState(fid, "default", runner.workspace_for(fid))
    st.dispatcher = SimpleNamespace(last_output=None)
    return cfg, runner, store, fid, st


def _handler(cfg, runner, query: dict):
    handler = object.__new__(gateway_mod.make_handler(cfg, _Hub(), runner))
    replies: list[tuple[int, dict]] = []
    handler._query = lambda: query
    handler._body = lambda: {}
    handler._json = lambda obj, code=200: replies.append((code, obj))
    return handler, replies


def _log(store, fid, cell_id, index, code, **extra):
    return store.log_cell(
        frame_id=fid,
        root_frame_id=fid,
        project_id="default",
        cell_index=index,
        code=code,
        result={
            "id": cell_id,
            "stdout": "",
            "stderr": "",
            "error": extra.pop("error", None),
        },
        **extra,
    )


#: A session with branches, checkpoints and background jobs.
notebook = test_cell_numbers.session


def _made_by(notebook, number, name="out.csv", inputs=()):
    """The version of a file that this Cell of the open branch wrote.

    ``inputs`` are the versions that the Cell read.
    """

    rows = notebook.runner.store.list_cells(notebook.frame_id)
    [cell] = [row for row in rows if row["state_revision"] == number]
    path = notebook.state.workspace / name
    path.write_text(f"by Cell {number}\n", encoding="utf-8")
    return notebook.runner.artifacts.register_file(
        notebook.state,
        path,
        cell["producing_cell_id"],
        lambda _event: None,
        input_version_ids=[version["version_id"] for version in inputs],
    )


def _picked(notebook, version):
    """The numbers of the Cells that a script for this version is made from."""

    store = notebook.runner.store
    plan = repro.plan(store, version["artifact_id"], version["version_id"])
    return [cell["state_revision"] for cell in plan.cells]


# Built at run time so no credential-shaped literal sits in the source.
SECRET_KEY = "sk-" + "test" + "0123456789abcdefghij" * 2
ROW = "PATIENT-0042-PRIVATE-ROW"


@pytest.fixture
def session(tmp_path):
    cfg, runner, store, fid, st = _context(tmp_path)
    (st.workspace / "input.csv").write_text(f"id,value\n{ROW},1\n", encoding="utf-8")
    _log(
        store,
        fid,
        "cell-1",
        1,
        "import pandas as pd\n"
        f"api_key = '{SECRET_KEY}'\n"
        "raw = pd.read_csv('input.csv')\n",
        files_read=["input.csv"],
    )
    _log(store, fid, "cell-2", 2, "print('just looking')\nunused = 3\n")
    _log(
        store,
        fid,
        "cell-3",
        3,
        "clean = raw.dropna()\nclean.to_csv('clean.csv')\n",
        files_written=["clean.csv"],
    )
    path = st.workspace / "clean.csv"
    path.write_text(f"id,value\n{ROW},1\n", encoding="utf-8")
    made = runner._register_file(st, path, "cell-3", lambda _e: None)
    assert made
    return cfg, runner, store, fid, st, made


@pytest.mark.stubbed_backend
def test_one_click_builds_a_cached_standalone_script_from_the_lineage_cells(
    monkeypatch, session
):
    cfg, runner, store, fid, st, made = session
    calls: list[list[dict]] = []

    def fake_chat(messages, llm_cfg, **kwargs):
        calls.append(messages)
        assert kwargs["max_tokens"] == repro.MAX_TOKENS
        return {
            "content": "Here it is:\n```python\n# Recreates clean.csv\nimport pandas as pd\n"
            "raw = pd.read_csv('input.csv')\nraw.dropna().to_csv('clean.csv')\n```",
            "finish_reason": "stop",
            "model": "worker-model",
            "usage": llm.normalize_usage(
                {"prompt_tokens": 120, "completion_tokens": 40}, "chatgpt"
            ),
        }

    monkeypatch.setattr(llm, "chat", fake_chat)
    query = {"version": [made["version_id"]]}

    # Reading the state makes no model call.
    handler, replies = _handler(cfg, runner, query)
    handler._api("GET", f"/artifacts/{made['artifact_id']}/reproduction")
    code, body = replies[-1]
    assert code == 200
    assert body["available"] is True and body["reason"] is None
    assert [c["producing_cell_id"] for c in body["cells"]] == ["cell-1", "cell-3"]
    assert body["input_files"] == ["input.csv"]
    assert body["script"] is None and body["script_outdated"] is False
    assert calls == []

    handler._api("POST", f"/artifacts/{made['artifact_id']}/reproduction")
    code, body = replies[-1]
    assert code == 200
    script = body["script"]
    assert script["generated"] is True
    assert script["code"].startswith("# Recreates clean.csv")
    assert "```" not in script["code"]
    assert script["filename"] == "reproduce_clean.py"
    assert script["model"] == "worker-model"
    assert script["cell_indices"] == [1, 3]
    assert len(calls) == 1

    # Only the lineage-selected code and file names reach the model.
    sent = json.dumps(calls[0])
    assert "raw.dropna()" in sent and "pd.read_csv" in sent
    assert "just looking" not in sent
    assert ROW not in sent
    assert SECRET_KEY not in sent and "<redacted>" in sent
    assert "input.csv" in sent and "clean.csv" in sent

    # The call is metered against the session.
    frame = store.get_frame(fid)
    assert frame["input_tokens"] == 120 and frame["output_tokens"] == 40

    # Cached per version: a later read serves it without another call.
    handler._api("GET", f"/artifacts/{made['artifact_id']}/reproduction")
    assert replies[-1][1]["script"]["code"] == script["code"]
    assert len(calls) == 1


@pytest.mark.stubbed_backend
def test_no_model_and_no_cell_are_refused_with_a_reason(monkeypatch, session):
    cfg, runner, store, fid, st, made = session
    monkeypatch.setattr(
        llm, "chat", lambda *a, **k: pytest.fail("no model call expected")
    )
    query = {"version": [made["version_id"]]}

    monkeypatch.setattr(runner, "llm_credential_missing", lambda: True)
    handler, replies = _handler(cfg, runner, query)
    handler._api("GET", f"/artifacts/{made['artifact_id']}/reproduction")
    assert replies[-1][1]["available"] is False
    assert replies[-1][1]["reason"] == "no_model"

    keyless = LLMConfig(provider="chatgpt", api_key="", model="worker-model")
    keyless.api_key = ""
    monkeypatch.setattr(runner, "_llm_cfg", lambda *a, **k: keyless)
    with pytest.raises(GatewayError) as refused:
        handler._api("POST", f"/artifacts/{made['artifact_id']}/reproduction")
    assert (refused.value.code, refused.value.error_code) == (
        409,
        "reproduction_no_model",
    )

    # An uploaded file has no producing Cell: nothing to rebuild a script from.
    upload = runner._register_file(
        st, _write(st.workspace / "notes.txt"), "", lambda _e: None
    )
    handler, replies = _handler(cfg, runner, {})
    handler._api("GET", f"/artifacts/{upload['artifact_id']}/reproduction")
    assert replies[-1][1]["reason"] == "no_cell"
    with pytest.raises(GatewayError) as refused:
        handler._api("POST", f"/artifacts/{upload['artifact_id']}/reproduction")
    assert refused.value.error_code == "reproduction_unavailable"

    # A version of another artifact is not this one's.
    handler, _replies = _handler(cfg, runner, {"version": [upload["version_id"]]})
    with pytest.raises(GatewayError) as refused:
        handler._api("GET", f"/artifacts/{made['artifact_id']}/reproduction")
    assert refused.value.code == 404


@pytest.mark.stubbed_backend
def test_a_model_failure_is_reported_and_caches_nothing(monkeypatch, session):
    cfg, runner, store, fid, st, made = session

    def broken(*_a, **_k):
        raise llm.LLMError("upstream said no")

    monkeypatch.setattr(llm, "chat", broken)
    handler, replies = _handler(cfg, runner, {"version": [made["version_id"]]})
    with pytest.raises(GatewayError) as refused:
        handler._api("POST", f"/artifacts/{made['artifact_id']}/reproduction")
    assert (refused.value.code, refused.value.error_code) == (
        502,
        "reproduction_model_error",
    )
    handler._api("GET", f"/artifacts/{made['artifact_id']}/reproduction")
    assert replies[-1][1]["script"] is None
    assert replies[-1][1]["in_progress"] is False


def _write(path: Path) -> Path:
    path.write_text("hello\n", encoding="utf-8")
    return path


def test_selection_follows_variables_and_lineage_and_skips_failures():
    cells = [
        {
            "producing_cell_id": "a",
            "cell_index": 1,
            "language": "python",
            "variable_writes": ["x"],
            "variable_reads": [],
        },
        {
            "producing_cell_id": "b",
            "cell_index": 2,
            "language": "python",
            "variable_writes": ["x"],
            "variable_reads": [],
            "status": "error",
        },
        {
            "producing_cell_id": "c",
            "cell_index": 3,
            "language": "r",
            "variable_writes": ["y"],
            "variable_reads": [],
        },
        {
            "producing_cell_id": "d",
            "cell_index": 4,
            "language": "python",
            "variable_writes": ["z"],
            "variable_reads": [],
        },
        {
            "producing_cell_id": "e",
            "cell_index": 5,
            "language": "python",
            "variable_writes": ["w"],
            "variable_reads": ["x", "y"],
        },
        {
            "producing_cell_id": "f",
            "cell_index": 6,
            "language": "python",
            "variable_writes": [],
            "variable_reads": ["w"],
        },
    ]
    picked, truncated = repro.select_cells(cells, "f", producers={"d"})
    # f reads w (e), e reads x (a; the failed b is skipped) and y (an R Cell: other language).
    assert [c["producing_cell_id"] for c in picked] == ["a", "d", "e", "f"]
    assert truncated is False
    assert repro.select_cells(cells, "missing") == ([], False)

    many = [
        {
            "producing_cell_id": f"c{i}",
            "cell_index": i,
            "language": "python",
            "variable_writes": [f"v{i}"],
            "variable_reads": [f"v{i - 1}"] if i else [],
        }
        for i in range(30)
    ]
    picked, truncated = repro.select_cells(many, "c29")
    assert truncated is True
    assert len(picked) == repro.MAX_CELLS
    assert picked[-1]["producing_cell_id"] == "c29"


def test_selection_goes_on_past_a_cell_that_may_not_have_given_the_name():
    """The `case` did not match, and the script ended with a NameError."""

    codes = (
        "angle = 30",
        "cmd = ['go']",
        "match cmd:\n    case ['turn', angle]:\n        pass",
        "save(angle)",
    )
    cells = [
        {
            "producing_cell_id": f"c{number}",
            "language": "python",
            "code": code,
            **analyze_code(code).as_record(),
        }
        for number, code in enumerate(codes, 1)
    ]

    picked, _truncated = repro.select_cells(cells, "c4")
    assert [cell["producing_cell_id"] for cell in picked] == ["c1", "c2", "c3", "c4"]


def test_scrubbing_keeps_code_and_drops_credentials():
    code = "\n".join(
        [
            "tokenizer = 'bert-base-uncased'",
            f"API_KEY = '{SECRET_KEY}'",
            "headers = {'Authorization': 'Bearer abcdef012345'}",
            "url = 'https://api.example.org/v1/records?api_key=0123456789abcdef0123&q=nif3'",
            "data = open('/Users/someone/data/input.csv').read()",
            "title = 'Growth curve of strain A'",
        ]
    )
    out = repro.scrub_code(code)
    assert "'bert-base-uncased'" in out
    assert SECRET_KEY not in out and "API_KEY = '<redacted>'" in out
    assert "Bearer abcdef012345" not in out
    assert "0123456789abcdef0123" not in out and "q=nif3" in out
    assert "/Users/someone" not in out and "input.csv" in out
    assert "'Growth curve of strain A'" in out


def test_the_prompt_says_generated_names_files_and_carries_only_code():
    cells = [{"cell_index": 4, "code": "x = 1\n"}]
    messages = repro.build_messages(
        "r", "fit.csv", ["counts.tsv"], cells, truncated=True
    )
    assert (
        messages[0]["role"] == "system"
        and "standalone R script" in messages[0]["content"]
    )
    user = messages[1]["content"]
    assert "Target file: fit.csv" in user
    assert "counts.tsv" in user
    assert "Cell 4:\n```r\nx = 1" in user
    assert "Only the 1 cells nearest the target" in user
    assert repro.extract_script("no fence at all") == "no fence at all\n"
    assert repro.extract_script("```\n\n```") == ""


# --- which kernel a variable was in


def test_a_variable_comes_from_a_cell_of_the_same_branch(notebook):
    main = notebook.frame_id
    notebook.run("x = 1")
    second, _ = _fork(notebook, "second")
    _open(notebook, second)
    notebook.run("x = 5")
    _open(notebook, main)
    notebook.job("x = 7")()
    notebook.run("print(x)")
    on_main = _made_by(notebook, 4)

    assert _picked(notebook, on_main) == [1, 4]

    # It is the branch that the Cell ran on, not the open one.
    _open(notebook, second)
    notebook.run("print(x)")
    assert _picked(notebook, on_main) == [1, 4]
    assert _picked(notebook, _made_by(notebook, 5)) == [2, 5]


def test_a_branch_has_the_variables_of_the_checkpoint_it_began_at(notebook):
    main = notebook.frame_id
    notebook.run("x = 1")
    notebook.run("print(x)")
    inherited = _made_by(notebook, 2)
    second, _ = _fork(notebook, "second")
    notebook.run("x = 3")
    _open(notebook, second)
    notebook.run("print(x)")
    on_second = _made_by(notebook, 4)

    assert _picked(notebook, on_second) == [1, 4]
    assert _picked(notebook, inherited) == [1, 2]

    # Deleting the branch keeps its Cells and the versions they wrote.
    _open(notebook, main)
    notebook.runner.session_domain.delete_branch(main, branch_id=second)
    assert _picked(notebook, on_second) == [1, 4]


def test_a_background_cell_gives_its_variables_to_no_other_cell(notebook):
    notebook.run("x = 1")
    notebook.job("x = 2")()
    notebook.run("print(x)")
    assert _picked(notebook, _made_by(notebook, 3)) == [1, 3]


def test_a_background_cell_has_none_of_the_session_variables(notebook):
    notebook.run("path = 'a.csv'")
    # The analysis takes the name in the function for one that the Cell reads.
    notebook.job("def load():\n    return open(path)\npath = 'b.csv'\nload()")()
    assert _picked(notebook, _made_by(notebook, 2)) == [2]


def test_a_background_cell_that_wrote_an_input_is_still_in_the_script(notebook):
    notebook.run("x = 1")
    notebook.job("x = 2\nopen('rows.csv', 'w')")()
    rows = _made_by(notebook, 2, "rows.csv")
    notebook.run("print(x, open('rows.csv'))")
    assert _picked(notebook, _made_by(notebook, 3, inputs=[rows])) == [1, 2, 3]


def test_the_cell_behind_an_input_has_the_variables_of_its_own_branch(notebook):
    main = notebook.frame_id
    notebook.run("x = 1")
    second, _ = _fork(notebook, "second")
    _open(notebook, second)
    notebook.run("x = 2")
    _open(notebook, main)
    notebook.run("x = 3")
    _open(notebook, second)
    notebook.run("open('rows.csv', 'w').write(str(x))")
    rows = _made_by(notebook, 4, "rows.csv")
    _open(notebook, main)
    notebook.run("print(open('rows.csv'))")
    assert _picked(notebook, _made_by(notebook, 5, inputs=[rows])) == [2, 4, 5]


def test_a_revert_and_its_undo_change_nothing_about_an_earlier_cell(notebook):
    domain, main = notebook.runner.session_domain, notebook.frame_id
    notebook.run("x = 1")
    kept = domain.create_checkpoint(main)
    notebook.run("x = 2")
    notebook.run("print(x)")
    before = _made_by(notebook, 3)

    reverted = domain.revert_apply(main, target_checkpoint_id=kept["checkpoint_id"])
    notebook.run("print(x)")
    back = _made_by(notebook, 4)
    assert _picked(notebook, back) == [1, 4]
    assert _picked(notebook, before) == [2, 3]  # not in the Notebook now

    notebook.run("x = 5")
    domain.revert_undo(
        main, revert_checkpoint_id=reverted["checkpoint"]["checkpoint_id"]
    )
    notebook.run("print(x)")
    assert _picked(notebook, _made_by(notebook, 6)) == [2, 6]
    assert _picked(notebook, back) == [1, 4]  # nor is this one
    assert _picked(notebook, before) == [2, 3]


def test_the_history_that_a_row_was_added_to_ends_with_it():
    """``as_of`` of the projection alone. Each branch counts its rows from 1 here."""

    begins = {"root_frame_id": "main", "metadata": {}}
    reverted = {"base_checkpoint_id": "two", "resume_cursors": {"at": 3}}
    checkpoints = {
        "none": {**begins, "branch_id": "main"},
        "two": {**begins, "branch_id": "main", "parent_checkpoint_id": "none", "at": 2},
        "three": {
            **begins,
            "branch_id": "main",
            "parent_checkpoint_id": "two",
            "at": 3,
        },
        "back": {
            **begins,
            "branch_id": "main",
            "parent_checkpoint_id": "three",
            "metadata": {"history_projection": reverted},
        },
        "side": {**begins, "branch_id": "side", "parent_checkpoint_id": "two", "at": 1},
    }
    heads = {"main": "back", "side": "side", "bare": None}

    def history(branch, number):
        rows = project_branch_records(
            SimpleNamespace(
                get_session_branch=lambda name: {
                    "root_frame_id": "main",
                    "head_checkpoint_id": heads[name],
                },
                get_session_checkpoint=checkpoints.get,
            ),
            "main",
            branch,
            list_local=lambda name: [(name, n) for n in range(1, 6)],
            record_position=lambda row: row[1],
            cursor_key="at",
            as_of=number,
        )
        return " ".join(f"{name}{number}" for name, number in rows)

    assert history("main", 1) == "main1"
    assert history("main", 2) == "main1 main2"
    # The revert dropped the third row. It is not in the history of the fourth.
    assert history("main", 3) == "main1 main2 main3"
    assert history("main", 4) == "main1 main2 main4"
    assert history("side", 1) == "main1 main2 side1"
    assert history("side", 2) == "main1 main2 side1 side2"
    assert history("bare", 2) == "bare1 bare2"


def _said(notebook, version):
    """What the prompt for this version says about names of more than one Cell."""

    store = notebook.runner.store
    plan = repro.plan(store, version["artifact_id"], version["version_id"])
    prompt = repro.build_messages(
        plan.language,
        plan.filename,
        plan.inputs,
        plan.cells,
        plan.truncated,
        plan.notes,
    )[1]["content"]
    said = [line[2:] for line in prompt.splitlines() if line.startswith("- Cell ")]
    assert ("did not all run in one kernel" in prompt) is bool(said)
    return said


def test_the_prompt_says_where_a_name_is_from_if_the_order_does_not(notebook):
    main = notebook.frame_id
    notebook.run("x = y = 1")
    notebook.job("def f():\n    return x\nx = y = 2\nopen('rows.csv', 'w')")()
    rows = _made_by(notebook, 2, "rows.csv")
    notebook.run("print(x, y, open('rows.csv'))")
    assert _said(notebook, _made_by(notebook, 3, inputs=[rows])) == [
        "Cell 2 does not use `x` from Cell 1.",
        "Cell 3 uses `x`, `y` from Cell 1, not from Cell 2.",
    ]

    second, _ = _fork(notebook, "second")
    notebook.run("x = 4")
    _open(notebook, second)
    notebook.run("open('more.csv', 'w').write(str(x))")
    more = _made_by(notebook, 5, "more.csv")
    _open(notebook, main)
    notebook.run("print(x, open('more.csv'))")
    assert _said(notebook, _made_by(notebook, 6, inputs=[more])) == [
        "Cell 5 uses `x` from Cell 1, not from Cell 4."
    ]


def test_the_prompt_of_cells_that_shared_a_kernel_says_nothing_about_it(notebook):
    notebook.run("x = 1")
    notebook.run("x = x + 1\nopen('rows.csv', 'w')")
    rows = _made_by(notebook, 2, "rows.csv")
    notebook.run("print(x, open('rows.csv'))")
    assert _said(notebook, _made_by(notebook, 3, inputs=[rows])) == []


@pytest.mark.stubbed_backend
@pytest.mark.parametrize(
    "job, reader, made_from, outdated",
    [
        # What 1.0.4 took for this file: the last Cell of the session that wrote x.
        ("x = 2", "print(x)", [2, 3], True),
        ("z = 2", "print(x)", [1, 3], False),
        # The right one was there for y, and the other one came after it.
        ("x = 2", "print(x, y)", [1, 2, 3], True),
        # The right Cells, but the prompt did not say whose x it is.
        ("x = 2\nopen('rows.csv', 'w')", "print(x)", [1, 2, 3], True),
        ("z = 2\nopen('rows.csv', 'w')", "print(x)", [1, 2, 3], False),
    ],
)
def test_a_stored_script_from_the_wrong_cells_is_kept_and_marked(
    monkeypatch, notebook, job, reader, made_from, outdated
):
    runner = notebook.runner
    notebook.run("x = y = 1")
    notebook.job(job)()
    inputs = [_made_by(notebook, 2, "rows.csv")] if "rows.csv" in job else []
    notebook.run(reader)
    made = _made_by(notebook, 3, inputs=inputs)
    stored = {"code": "print(2)\n", "cell_indices": made_from, "prompt_version": 1}
    runner.store.set_setting(repro.KEY_PREFIX + made["version_id"], json.dumps(stored))
    handler, replies = _handler(runner.cfg, runner, {"version": [made["version_id"]]})
    route = f"/artifacts/{made['artifact_id']}/reproduction"

    handler._api("GET", route)
    body = replies[-1][1]
    assert body["script"] == stored
    assert body["script_outdated"] is outdated

    sent = []
    monkeypatch.setattr(
        llm, "chat", lambda said, *_, **__: sent.append(said) or {"content": "print(1)"}
    )
    handler._api("POST", route)
    body = replies[-1][1]
    assert body["script"]["code"] == "print(1)\n"
    assert body["script_outdated"] is False
    whose = "- Cell 3 uses `x` from Cell 1, not from Cell 2."
    assert (whose in sent[0][1]["content"]) is (bool(inputs) and outdated)


def _marked(notebook, version, made_from, prompt_version):
    """Whether a stored script from these Cells is said to be a wrong one."""

    store = notebook.runner.store
    stored = {"code": "", "cell_indices": made_from, "prompt_version": prompt_version}
    store.set_setting(repro.KEY_PREFIX + version["version_id"], json.dumps(stored))
    plan = repro.plan(store, version["artifact_id"], version["version_id"])
    return repro.view(store, plan, model_ready=True)["script_outdated"]


@pytest.mark.parametrize("prompt_version", [1, repro.PROMPT_VERSION])
def test_a_right_script_is_not_marked_when_an_input_is_deleted(
    notebook, prompt_version
):
    notebook.run("x = 1")
    notebook.run("open('rows.csv', 'w')")
    rows = _made_by(notebook, 2, "rows.csv")
    notebook.run("print(x, open('rows.csv'))")
    made = _made_by(notebook, 3, inputs=[rows])
    assert _picked(notebook, made) == [1, 2, 3]

    # What the Cell read goes with the file. A new script would be the worse one.
    notebook.runner.store.delete_artifact(rows["artifact_id"])
    assert _picked(notebook, made) == [1, 3]
    assert _marked(notebook, made, [1, 2, 3], prompt_version) is False


def test_a_right_script_of_the_nearest_cells_only_is_not_marked(notebook):
    notebook.run("v0 = 0")
    last = repro.MAX_CELLS + 2
    for number in range(2, last + 1):
        notebook.run(f"v{number - 1} = v{number - 2}")
    made = _made_by(notebook, last)
    nearest = list(range(3, last + 1))
    assert _picked(notebook, made) == nearest
    assert _marked(notebook, made, nearest, 1) is False
    assert _marked(notebook, made, [1, *nearest[1:]], 1) is True


def _lose(store, checkpoint):
    """Take a checkpoint out of the database. The app itself never does that."""

    store._conn.execute("PRAGMA foreign_keys=OFF")
    store._conn.execute(
        "DELETE FROM session_checkpoints WHERE checkpoint_id=?",
        (checkpoint["checkpoint_id"],),
    )
    store._conn.commit()
    store._conn.execute("PRAGMA foreign_keys=ON")


@pytest.mark.stubbed_backend
def test_damaged_branch_records_are_named_and_the_stored_script_stays(
    monkeypatch, notebook
):
    """No Cells are better than wrong ones, and a script that is there is shown."""

    monkeypatch.setattr(
        llm, "chat", lambda *a, **k: pytest.fail("no model call expected")
    )
    runner = notebook.runner
    notebook.run("x = 1")
    _, start = _fork(notebook, "second")
    notebook.run("print(x)")
    made = _made_by(notebook, 2)
    stored = {"code": "print(1)\n", "cell_indices": [1, 2], "prompt_version": 1}
    runner.store.set_setting(repro.KEY_PREFIX + made["version_id"], json.dumps(stored))
    _lose(runner.store, start)
    handler, replies = _handler(runner.cfg, runner, {"version": [made["version_id"]]})
    route = f"/artifacts/{made['artifact_id']}/reproduction"

    handler._api("GET", route)
    status, body = replies[-1]
    assert (status, body["reason"]) == (200, "history_damaged")
    assert (body["available"], body["cells"]) == (False, [])
    assert (body["script"], body["script_outdated"]) == (stored, False)

    with pytest.raises(GatewayError) as refused:
        handler._api("POST", route)
    assert (refused.value.code, refused.value.error_code) == (
        409,
        "reproduction_history_damaged",
    )


def test_a_background_cell_needs_no_branch_records(notebook):
    """Its file has its Cell still. A script from other Cells cannot be judged."""

    notebook.run("x = 1")
    _, start = _fork(notebook, "second")
    notebook.job("x = 7\nprint(x)")()
    made = _made_by(notebook, 2)
    _lose(notebook.runner.store, start)
    assert _picked(notebook, made) == [2]
    assert _marked(notebook, made, [2], 1) is False
    assert _marked(notebook, made, [1, 2], 1) is True
