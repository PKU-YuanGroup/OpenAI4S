"""Item 15: an answer citing a DOI its check found does not exist is sent back.

R2-11 holds a completion once when it cites a DOI that no `verify_dois` step
of the session was given. It asked only whether a DOI was looked up, not what
the lookup found, so a DOI doi.org has no record of passed once it had been
looked up. Now a check's step lists the DOIs it found not registered, and a
cited DOI that every check of it found not registered is sent back the same
way, once per run, to be corrected or dropped.

A DOI that is registered but whose record differs from the reference given
is not held: in a real-model run the model corrected the authors itself and
said so, and that answer is right to pass. A DOI nobody looked up is asked
for as before.
"""

from __future__ import annotations

import json

import pytest

from openai4s import host_dispatch
from openai4s.config import Config, LLMConfig
from openai4s.server import cited_dois
from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store
from openai4s.tools.registry import get_tool
from tests.test_h70_verify_dois import _MADE_UP, _Recorded

# The DOI lookups answer from recorded Crossref / doi.org responses.
pytestmark = pytest.mark.stubbed_backend

#: Registered: LeCun, Bengio and Hinton, "Deep learning", Nature 2015.
_REAL = "10.1038/nature14539"
_UNCHECKED = "10.1186/s13059-017-1382-0"


def _session(tmp_path):
    store = get_store(Config(data_dir=tmp_path).db_path)
    return store, store.new_frame(kind="turn", status="ready")


def _checked(store, frame, *, dois=(), references=()):
    """A finished `verify_dois` step, recorded as the dispatcher records one:
    its input from the step view, its output from the real check's rows."""

    arguments: dict = {"dois": list(dois)}
    if references:
        arguments["references"] = list(references)
    kind, title, data = host_dispatch.step_view("verify_dois", [arguments])
    result = get_tool("verify_dois").execute(_Recorded(), arguments)
    output, summary = host_dispatch._step_end("verify_dois", kind, result, True)
    step_id = f"s-{frame}-{store.step_count(frame)}"
    store.add_step(step_id=step_id, frame_id=frame, kind=kind, title=title, input=data)
    store.update_step(step_id, status="done", output=output, summary=summary)
    return result


def _answer(text):
    return {"summary": text, "completion_bullets": ["Cited the papers"]}


def test_the_check_step_lists_every_doi_it_found_not_registered():
    tool = get_tool("verify_dois")
    made_up = [f"10.9999/made.up.{n}" for n in range(25)]

    result = tool.execute(_Recorded(), {"dois": [_REAL, *made_up]})
    output, _summary = host_dispatch._step_end("verify_dois", "search", result, True)

    # Beyond the twenty rows the card lists, and in the order asked.
    assert len(output["results"]) == 20
    assert output["not_registered"] == made_up
    registered = tool.execute(_Recorded(), {"dois": [_REAL]})
    output, _summary = host_dispatch._step_end(
        "verify_dois", "search", registered, True
    )
    assert "not_registered" not in output


def test_a_cited_doi_found_not_registered_is_sent_back_once(tmp_path):
    store, root = _session(tmp_path)
    result = _checked(store, root, dois=[_REAL, _MADE_UP])
    assert [row["registered"] for row in result["results"]] == [True, False]
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    answer = _answer(f"LeCun et al., Deep learning (doi:{_REAL}); also doi:{_MADE_UP}.")
    metadata: dict = {}

    note = wrapup.check(answer, metadata)

    assert note is not None and note.startswith("[Completion not accepted yet")
    assert f"verify_dois` found is not registered ({_MADE_UP})" in note
    assert "a typo or an invented DOI" in note
    assert _REAL not in note
    # It was looked up, so it is not asked to be looked up.
    assert "was given" not in note
    assert metadata[cited_dois.NUDGED_KEY] is True
    # Sent back once, as an unchecked DOI is: the next completion is accepted.
    assert wrapup.check(answer, metadata) is None


def test_a_cited_doi_found_and_matching_passes(tmp_path):
    store, root = _session(tmp_path)
    reference = {
        "doi": _REAL,
        "title": "Deep learning",
        "first_author": "LeCun",
        "year": 2015,
    }
    result = _checked(store, root, references=[reference])
    assert result["results"][0]["citation"] == "matches"
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    metadata: dict = {}

    assert wrapup.check(_answer(f"LeCun et al. 2015 (doi:{_REAL})."), metadata) is None
    assert cited_dois.NUDGED_KEY not in metadata


def test_a_cited_doi_found_but_differing_passes_when_the_answer_says_so(tmp_path):
    store, root = _session(tmp_path)
    result = _checked(
        store, root, references=[{"doi": _REAL, "first_author": "Hinton", "year": 2015}]
    )
    row = result["results"][0]
    assert row["registered"] is True and row["citation"] == "mismatch"
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    answer = _answer(
        f"Deep learning, Nature 2015 (doi:{_REAL}). The search result gave Hinton "
        "as first author; the registered record lists LeCun first, so it is cited "
        "as LeCun et al. 2015."
    )
    metadata: dict = {}

    assert wrapup.check(answer, metadata) is None
    assert cited_dois.NUDGED_KEY not in metadata


def test_a_cited_doi_nobody_looked_up_is_asked_for_as_before(tmp_path):
    store, root = _session(tmp_path)
    _checked(store, root, dois=[_REAL])
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)

    note = wrapup.check(_answer(f"doi:{_REAL} and doi:{_UNCHECKED}."), {})

    assert note is not None
    assert "the one DOI the answer cites that no `verify_dois` call" in note
    assert f"({_UNCHECKED})" in note and _REAL not in note
    assert "not registered" not in note


def test_both_asks_ride_one_reminder(tmp_path):
    store, root = _session(tmp_path)
    _checked(store, root, dois=[_MADE_UP])
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)

    note = wrapup.check(_answer(f"doi:{_UNCHECKED}; doi:{_MADE_UP}"), {})

    assert note is not None and note.count("wrap-up step, asked once") == 1
    unchecked, unregistered = note.split("; and ")
    assert _UNCHECKED in unchecked and _MADE_UP not in unchecked
    assert _MADE_UP in unregistered and "not registered" in unregistered


def test_one_check_that_did_not_find_it_unregistered_is_enough(tmp_path):
    """A DOI is sent back only when every check of it found no such DOI. A
    step recorded before steps listed `not_registered` says nothing either
    way, so it does not count against the DOI."""

    store, root = _session(tmp_path)
    _checked(store, root, dois=[_MADE_UP])
    step_id = f"s-{root}-old"
    store.add_step(
        step_id=step_id, frame_id=root, kind="search", input={"dois": [_MADE_UP]}
    )
    store.update_step(step_id, status="done", output={"results": []})

    checked, unregistered = cited_dois.check_outcomes(store, root)

    assert _MADE_UP in checked and unregistered == set()
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    assert wrapup.check(_answer(f"doi:{_MADE_UP}"), {}) is None


def test_a_later_check_that_lists_it_does_not_outweigh_an_earlier_one(tmp_path):
    """Every check counts, not the last one: the older step that says nothing
    comes first here, and the check that lists the DOI after it."""

    store, root = _session(tmp_path)
    step_id = f"s-{root}-old"
    store.add_step(
        step_id=step_id, frame_id=root, kind="search", input={"dois": [_MADE_UP]}
    )
    store.update_step(step_id, status="done", output={"results": []})
    _checked(store, root, dois=[_MADE_UP])

    checked, unregistered = cited_dois.check_outcomes(store, root)

    assert _MADE_UP in checked and unregistered == set()
    wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)
    assert wrapup.check(_answer(f"doi:{_MADE_UP}"), {}) is None


def test_a_sub_agents_check_counts_and_the_cited_spelling_need_not_match(tmp_path):
    store, root = _session(tmp_path)
    child = store.new_frame(parent_id=root, kind="delegate", depth=1, status="done")
    _checked(store, child, dois=[_MADE_UP.upper()])

    checked, unregistered = cited_dois.check_outcomes(store, root)

    assert unregistered == {_MADE_UP}
    cited = ["10.9999/MADE.up.doi.12345", _REAL]
    assert cited_dois.not_registered(cited, checked, unregistered) == [cited[0]]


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


def test_a_web_turn_citing_a_doi_its_check_found_unregistered_is_sent_back(
    monkeypatch, tmp_path
):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=4,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        _sent_back_once(monkeypatch, runner)
    finally:
        runner.close()


def _sent_back_once(monkeypatch, runner):
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame_id = runner.create_session(alpha)
    _checked(store, frame_id, dois=[_REAL, _MADE_UP])
    dispatcher = type("D", (), {"last_output": None, "__call__": lambda *a: {}})()

    def ensure_runtime(state):
        dispatcher.on_step = runner._make_step_sink(state)
        state.dispatcher = dispatcher
        return dispatcher

    done = _answer(f"Two papers: doi:{_REAL} and doi:{_MADE_UP}.")
    seen: list[str] = []

    def chat(messages, cfg, on_delta=None, **kwargs):
        seen.append(json.dumps(messages, ensure_ascii=False, default=str))
        return _finalize(dict(done), f"finalize-{len(seen)}")

    monkeypatch.setattr(runner, "_ensure_runtime", ensure_runtime)
    monkeypatch.setattr(runner, "_spawn_title_summary", lambda *a, **k: None)
    monkeypatch.setattr(runner.memory_capture, "after_turn", lambda *a, **k: None)
    monkeypatch.setattr(gateway_mod, "chat", chat)

    result = runner.run_message(frame_id, alpha, "Which two papers should I cite?")

    assert result["status"] == "completed", result.get("error")
    assert len(seen) == 2
    assert "wrap-up step, asked once" not in seen[0]
    assert "wrap-up step, asked once" in seen[1]
    assert f"found is not registered ({_MADE_UP})" in seen[1]
