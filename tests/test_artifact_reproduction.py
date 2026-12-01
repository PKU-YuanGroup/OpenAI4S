"""G-108: a standalone reproduction script for one Artifact version, on demand."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s import llm
from openai4s.config import Config, LLMConfig
from openai4s.server import artifact_reproduction as repro
from openai4s.server import gateway as gateway_mod
from openai4s.server.errors import GatewayError
from openai4s.store import get_store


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
    assert body["script"] is None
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
