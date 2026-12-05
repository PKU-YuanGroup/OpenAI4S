"""H-44: a new session loads the saved memories related to its topic, not all.

Every effective memory used to be injected into a new session, newest first,
up to 50 items / 16,000 characters; "12 saved memories applied" on every new
session while ``memory_search`` was never called. Now each tier -- the
project's own memories and the global ones -- keeps its few most relevant to
the session's first message (words and CJK bigrams, recency on ties), counted
against separate budgets, and the prompt says how many more there are and how
to search them.
"""

from __future__ import annotations

from openai4s import memory_budget
from openai4s.config import Config, LLMConfig
from openai4s.server import gateway as gateway_mod


def _row(index, content, scope="proj_a", block="project"):
    return {
        "memory_id": f"m{index}",
        "project_id": scope,
        "block": block,
        "content": content,
        "created_at": None,
    }


def test_chinese_and_english_topics_meet_by_words_and_bigrams():
    assert "偏好" in memory_budget.topic_tokens("按模拟偏好检索")
    assert memory_budget.relevance("按模拟偏好检索", "用户的模拟偏好：步长 2 fs") >= 2
    assert (
        memory_budget.relevance("survival analysis plots", "Kaplan-Meier survival") == 1
    )
    # Stopwords and one-letter words say nothing about the topic.
    assert memory_budget.relevance("the a of to", "the cat of a hat") == 0


def test_each_tier_keeps_its_most_relevant_under_its_own_budget():
    # Newest first, as the store returns them: the qPCR fact is the oldest.
    own = [_row(i, f"simulation note {i}") for i in range(30)]
    own.append(_row(99, "qPCR primers are stored in primers.csv"))
    shared = [
        _row(200 + i, f"preference {i}", scope="global", block="preference")
        for i in range(15)
    ]
    kept_rows, kept, dropped, not_loaded = memory_budget.choose_for_session(
        own + shared, "redo the qPCR normalisation with the stored primers"
    )
    ids = [row["memory_id"] for row in kept_rows]
    assert ids[0] == "m99"  # the oldest, but the one this task is about
    own_kept = [row for row in kept_rows if row["project_id"] == "proj_a"]
    global_kept = [row for row in kept_rows if row["project_id"] == "global"]
    assert len(own_kept) == memory_budget.MAX_PROJECT_MEMORIES
    # A project full of facts does not crowd out the person's preferences.
    assert len(global_kept) == memory_budget.MAX_GLOBAL_MEMORIES
    assert len(not_loaded) == (31 - 12) + (15 - 8)
    assert {item["reason"] for item in not_loaded} == {"too_many"}
    assert all(item["searchable"] for item in not_loaded)
    assert dropped == []
    assert len(kept) == len(kept_rows)


def test_ties_fall_back_to_recency():
    rows = [_row(i, f"note {i}") for i in range(20)]
    kept_rows, _kept, _dropped, not_loaded = memory_budget.choose_for_session(
        rows, "unrelated words entirely"
    )
    assert [row["memory_id"] for row in kept_rows] == [f"m{i}" for i in range(12)]
    assert len(not_loaded) == 8


def test_the_prompt_says_how_many_were_not_loaded_and_how_to_search():
    text = memory_budget.render(["one"], [], 7)
    assert "7 more saved memories were not loaded" in text
    assert "`memory_search`" in text
    assert "1 more saved memory was not loaded" in memory_budget.render([], [], 1)
    assert memory_budget.render([], [], 0) == ""


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def _runner(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    return runner, store, alpha


def test_a_new_session_prompt_carries_the_related_memories_not_all(tmp_path):
    runner, store, alpha = _runner(tmp_path)
    store.add_memory(content="qPCR primers are stored in primers.csv", project_id=alpha)
    for index in range(25):
        store.add_memory(content=f"Simulation step note {index}", project_id=alpha)
    store.add_memory(
        content="Prefers figures with English axis labels",
        block="preference",
        project_id="global",
    )
    state = runner._state(runner.create_session(alpha), alpha)
    state.memory_query = "重新做 qPCR 归一化 with the stored primers"
    runner._seed_messages(state)
    system = str(next(m for m in state.messages if m["role"] == "system")["content"])
    # The oldest project memory, but the one this session is about.
    assert "qPCR primers are stored in primers.csv" in system
    # The global preference is counted against its own budget.
    assert "English axis labels" in system
    assert "Simulation step note 24" in system  # newest, fills the budget
    assert "Simulation step note 0\n" not in system and not system.endswith(
        "Simulation step note 0"
    )
    applied = state.memories_applied
    assert len(applied) == memory_budget.MAX_PROJECT_MEMORIES + 1
    assert "14 more saved memories were not loaded" in system


def test_the_first_person_message_is_the_session_topic(tmp_path):
    runner, store, alpha = _runner(tmp_path)
    root = runner.create_session(alpha)
    from openai4s.server import session_memory

    assert session_memory.session_query(store, root, "fallback text") == "fallback text"
    store.add_message(
        root_frame_id=root, role="user", content="Analyse the zebrafish RNA-seq"
    )
    store.add_message(root_frame_id=root, role="user", content="now plot it")
    assert session_memory.session_query(store, root, "x") == (
        "Analyse the zebrafish RNA-seq"
    )
