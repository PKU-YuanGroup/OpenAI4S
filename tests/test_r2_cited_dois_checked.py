"""R2-11: a completion that cites a DOI nothing checked is held to it, once.

In a real-model run of the literature task the answer cited eight DOIs and
had put five through ``verify_dois``; the other three came from the search
results while the answer was written, and the Reviewer passed it. The prompt
asks for every cited DOI to be checked, and nothing compared the answer with
what had been. The wrap-up step now does: once per run, beside the pipeline
script and the project facts, and the next completion is accepted.
"""

from __future__ import annotations

import json

from openai4s.config import Config, LLMConfig
from openai4s.server import cited_dois
from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store

_ANSWER = (
    "Two methods papers: [Stuart 2019](https://doi.org/10.1016/j.cell.2019.05.031) "
    "and Wolf et al. (doi: 10.1186/s13059-017-1382-0)."
)
_DONE = {"summary": _ANSWER, "completion_bullets": ["Named two papers"]}


def _session(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    root = store.new_frame(kind="turn", status="ready")
    return store, root


def _checked(store, frame, items, *, key="dois", status="done", kind="search"):
    step_id = f"s-{frame}-{store.step_count(frame)}"
    store.add_step(step_id=step_id, frame_id=frame, kind=kind, input={key: items})
    store.update_step(step_id, status=status, output={"results": []})


# --- what an answer cites ------------------------------------------------------


def test_a_doi_is_read_out_of_the_prose_and_markdown_around_it():
    text = (
        "See [Smith](https://doi.org/10.1038/s41586-019-1161-z), "
        "(doi: 10.1126/science.aav9973). Code `10.1016/S0092-8674(00)81683-9`\n"
        "| 10.1038/S41587-020-0414-6 | table |\n"
        "中文：10.1038/s41467-018-07322-7。（10.1126/sciadv.aax5717）"
        " **10.1016/j.cell.2018.02.033** "
        "https://onlinelibrary.wiley.com/doi/full/10.1002/anie.202000001?af=R "
        "p = 0.0010.1234/5 and 10.1000/abc: then"
    )
    completion = {
        "summary": text,
        "completion_bullets": ["again 10.1038/s41586-019-1161-z."],
        "main_table": {"rows": [["Nature", "10.1038/NATURE12373"]]},
    }

    assert cited_dois.cited_dois(completion) == [
        "10.1038/s41586-019-1161-z",
        "10.1126/science.aav9973",
        "10.1016/S0092-8674(00)81683-9",
        "10.1038/S41587-020-0414-6",
        "10.1038/s41467-018-07322-7",
        "10.1126/sciadv.aax5717",
        "10.1016/j.cell.2018.02.033",
        "10.1002/anie.202000001",
        "10.1000/abc",
        "10.1038/NATURE12373",
    ]
    assert cited_dois.cited_dois({"summary": "No reference here, p = 10.5/3"}) == []
    assert cited_dois.cited_dois("10.1038/x") == ["10.1038/x"]
    assert cited_dois.cited_dois(None) == []


# --- what was checked ----------------------------------------------------------


def test_checked_is_a_finished_verify_dois_step_of_the_session_or_a_child(tmp_path):
    store, root = _session(tmp_path)
    child = store.new_frame(parent_id=root, kind="delegate", depth=1, status="done")
    other = store.new_frame(kind="turn", status="ready")

    _checked(store, root, ["10.1038/A", "https://doi.org/10.1038/b", "not a doi"])
    _checked(store, root, [{"doi": "10.1126/C", "title": "T"}], key="references")
    _checked(store, child, ["doi:10.1016/d"])
    # None of these is a check of a DOI for this session:
    _checked(store, root, ["10.1038/failed"], status="error")
    _checked(store, root, ["10.1038/running"], status="running")
    _checked(store, root, ["10.1038/fetched"], kind="fetch")
    _checked(store, root, ["10.1038/query"], key="query")
    _checked(store, other, ["10.1038/elsewhere"])

    assert cited_dois.checked_dois(store, root) == {
        "10.1038/a",
        "10.1038/b",
        "10.1126/c",
        "10.1016/d",
    }


def test_case_and_a_character_prose_cannot_carry_do_not_make_a_doi_unchecked():
    checked = {"10.1038/nature12373", "10.1002/(sici)1097-4571<1::aid-asi1>3.0.co;2-x"}

    assert cited_dois.unchecked(["10.1038/NATURE12373"], checked) == []
    # Read from an answer, the SICI DOI ends at its "<".
    assert cited_dois.unchecked(["10.1002/(SICI)1097-4571"], checked) == []
    # A shorter DOI is another DOI: a book is not its chapter.
    checked = {"10.1007/978-3-030-58452-8_13"}
    assert cited_dois.unchecked(["10.1007/978-3-030-58452-8"], checked) == [
        "10.1007/978-3-030-58452-8"
    ]


# --- the wrap-up step ----------------------------------------------------------


def test_an_answer_citing_an_unchecked_doi_is_held_once_then_accepted(tmp_path):
    store, root = _session(tmp_path)
    _checked(store, root, ["10.1016/j.cell.2019.05.031"])
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    metadata: dict = {}

    note = wrapup.check(dict(_DONE), metadata)

    assert note is not None and "wrap-up step, asked once" in note
    assert "10.1186/s13059-017-1382-0" in note and "one DOI" in note
    assert "10.1016/j.cell.2019.05.031" not in note
    assert "`verify_dois`" in note and "not repeated" in note
    assert metadata[cited_dois.NUDGED_KEY] is True
    assert wrapup.check(dict(_DONE), metadata) is None


def test_an_answer_whose_dois_were_all_checked_is_not_held(tmp_path):
    store, root = _session(tmp_path)
    _checked(store, root, ["10.1016/J.CELL.2019.05.031", "10.1186/s13059-017-1382-0"])
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    metadata: dict = {}

    assert wrapup.check(dict(_DONE), metadata) is None
    assert cited_dois.NUDGED_KEY not in metadata
    # A submit_output record carries its text one level down.
    record = {"output": {"summary": _ANSWER}, "completion_bullets": []}
    assert wrapup.check(record, metadata) is None


def test_who_is_not_held(tmp_path):
    store, root = _session(tmp_path)
    held = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)

    assert held.check({"summary": "No reference."}, {}) is None
    assert held.check({**_DONE, "task_status": "partial"}, {}) is None
    blocked = {"output": {"summary": _ANSWER, "task_status": "blocked"}}
    assert held.check({**blocked, "completion_bullets": []}, {}) is None
    assert held.check("10.1038/x", {}) is None
    planning = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root, applies=False)
    assert planning.check(dict(_DONE), {}) is None

    class _Unreadable:
        def list_session_frames(self, root_frame_id):
            raise RuntimeError("store closed")

    broken = cited_dois.CitedDoiWrapup(store=_Unreadable(), root_frame_id=root)
    assert broken.check(dict(_DONE), {}) is None


def test_the_ask_rides_on_the_other_steps_reminder_and_names_at_most_ten(tmp_path):
    store, root = _session(tmp_path)
    inner_calls: list = []

    def inner(payload, metadata):
        inner_calls.append(payload)
        return "[Completion not accepted yet: wrap-up step, asked once] Write it."

    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root, inner=inner)
    many = {"summary": " ".join(f"10.1000/p{n}" for n in range(13))}
    metadata: dict = {}

    note = wrapup.check(many, metadata)

    assert note is not None and note.startswith("[Completion not accepted yet")
    assert note.count("wrap-up step, asked once") == 1
    assert "Write it. Also check the 13 DOIs" in note
    assert "10.1000/p9" in note and "10.1000/p10" not in note
    assert "and 3 more" in note
    assert metadata[cited_dois.NUDGED_KEY] is True
    # Asked once: afterwards nothing is held, not even by the other steps
    # (R3-CMP-1: their reminder too said it would not be repeated).
    assert wrapup.check(many, metadata) is None
    assert len(inner_calls) == 1


# --- a Web turn ----------------------------------------------------------------


def _finalize(arguments, call_id):
    call = {
        "id": call_id,
        "wire_id": call_id,
        "name": "finalize_response",
        "ordinal": 0,
        "raw_arguments": json.dumps(arguments),
        "arguments": arguments,
        "parse_error": None,
        "provider_meta": {"provider": "test"},
    }
    return {
        "content": "",
        "usage": {},
        "tool_calls": [call],
        "assistant_message": {"role": "assistant", "content": "", "tool_calls": [call]},
    }


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        pass


def _web_turn(monkeypatch, tmp_path, *, prepare=None):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=4,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame_id = runner.create_session(alpha)
    if prepare is not None:
        prepare(store, frame_id)
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        dispatcher.on_step = runner._make_step_sink(state)
        state.dispatcher = dispatcher
        return dispatcher

    seen: list[str] = []

    def chat(messages, cfg, on_delta=None, **kwargs):
        seen.append(json.dumps(messages, ensure_ascii=False, default=str))
        return _finalize(dict(_DONE), f"finalize-{len(seen)}")

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(runner.memory_capture, "after_turn", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)

    result = runner.run_message(frame_id, alpha, "Which two papers should I cite?")
    assert result["status"] == "completed", result.get("error")
    return seen


def test_a_web_turn_is_sent_back_once_for_the_doi_it_did_not_check(
    monkeypatch, tmp_path
):
    seen = _web_turn(monkeypatch, tmp_path)

    assert len(seen) == 2
    assert "wrap-up step, asked once" not in seen[0]
    assert "wrap-up step, asked once" in seen[1]
    assert "10.1016/j.cell.2019.05.031, 10.1186/s13059-017-1382-0" in seen[1]


def test_a_web_turn_that_checked_what_it_cites_finishes_at_once(monkeypatch, tmp_path):
    def prepare(store, frame_id):
        _checked(
            store,
            frame_id,
            ["10.1016/j.cell.2019.05.031", "10.1186/s13059-017-1382-0"],
        )

    seen = _web_turn(monkeypatch, tmp_path, prepare=prepare)

    assert len(seen) == 1
