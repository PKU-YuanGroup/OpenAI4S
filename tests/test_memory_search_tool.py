"""G-126: the agent reads memory by topic, and the prompt says when to read
and when to remember."""

from __future__ import annotations

from openai4s.config import Config, LLMConfig
from openai4s.host import memory as memory_service
from openai4s.host_dispatch import build_dispatcher
from openai4s.server import gateway as gateway_mod
from openai4s.store import get_store
from openai4s.tools import execute_tool_call
from openai4s.tools.registry import TOOL_TYPES


def _session(tmp_path):
    cfg = Config(data_dir=tmp_path)
    store = get_store(cfg.db_path)
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    frame = store.new_frame(kind="turn", project_id=alpha, status="ready")
    return cfg, store, alpha, frame


def _search(dispatcher, arguments):
    import json

    text, ok = execute_tool_call(
        dispatcher,
        {"name": "memory_search", "arguments": arguments},
        dispatcher.tool_catalog(),
    )
    # The observation is "[Tool: memory_search]" and then the JSON result.
    return (json.loads(text.split("\n", 1)[1]) if ok else text), ok


def test_the_tool_is_native_read_only_and_needs_no_approval():
    tool = next(cls() for cls in TOOL_TYPES if cls.name == "memory_search")
    assert tool.host_method == "memory_search"
    assert tool.requires_approval is False
    assert tool.read_only is True
    assert tool.parameters["required"] == ["query"]


def test_it_finds_this_projects_and_global_memories_by_topic(tmp_path):
    cfg, store, alpha, frame = _session(tmp_path)
    store.add_memory(content="Survival plots use Kaplan-Meier", project_id=alpha)
    # Another block, so the project's own `general` entries do not override it.
    store.add_memory(
        content="Prefers English axis labels", block="preference", project_id="global"
    )
    store.add_memory(content="Survival analysis in another project", project_id="beta")
    dispatcher = build_dispatcher(cfg, frame_id=frame, workspace=tmp_path / "ws")

    found, ok = _search(dispatcher, {"query": "survival"})
    assert ok is True
    assert [row["content"] for row in found["memories"]] == [
        "Survival plots use Kaplan-Meier"
    ]  # never another project's
    labels, _ = _search(dispatcher, {"query": "axis labels"})
    assert labels["memories"][0]["scope"] == "global"
    assert labels["memories"][0]["source"] == "user"


def test_results_are_capped_and_trimmed(tmp_path):
    cfg, store, alpha, frame = _session(tmp_path)
    for index in range(15):
        store.add_memory(content=f"assay note {index}", project_id=alpha)
    store.add_memory(content="assay " + "x" * 900, project_id=alpha)
    dispatcher = build_dispatcher(cfg, frame_id=frame, workspace=tmp_path / "ws")
    found, _ = _search(dispatcher, {"query": "assay", "limit": 10})
    assert found["count"] == memory_service.MAX_RESULTS
    # The schema refuses asking for more than the cap.
    refused, ok = _search(dispatcher, {"query": "assay", "limit": 50})
    assert ok is False and "<= 10" in refused
    long_hits = memory_service.search(store, frame, "xxxx")["memories"]
    assert long_hits[0]["content"].endswith("…[truncated]")
    assert len(long_hits[0]["content"]) < 700


def test_nothing_is_read_while_memory_is_off(tmp_path):
    cfg, store, alpha, frame = _session(tmp_path)
    store.add_memory(content="Survival plots use Kaplan-Meier", project_id=alpha)
    store.set_setting("memory_enabled", "0")
    result = memory_service.search(store, frame, "survival")
    assert result["memories"] == [] and "turned off" in result["note"]


class _Hub:
    def emitter(self, root_frame_id):
        return lambda event: None

    def broadcast(self, root_frame_id, event):
        return None


def test_the_prompt_says_when_to_search_and_when_to_remember(tmp_path):
    cfg = Config(
        data_dir=tmp_path,
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
        max_turns=1,
    )
    runner = gateway_mod.SessionRunner(cfg, _Hub())
    store = runner.store
    store.create_project(name="alpha", description="", context="")
    alpha = {p["name"]: p["project_id"] for p in store.list_projects()}["alpha"]
    state = runner._state(runner.create_session(alpha), alpha)
    runner._seed_messages(state)
    system = str(next(m for m in state.messages if m["role"] == "system")["content"])
    assert "`memory_search`" in system
    assert "host.remember(" in system
    assert "Never store secrets" in system
