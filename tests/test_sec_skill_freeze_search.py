"""A Skill whose load admission refuses is handed over at no door, search
included.

| rule | where | cases |
|---|---|---|
| search hands a recipe over exactly when `load_skill` does | dispatcher `search_skills` vs `load_skill` | every network mode (`raw_required`, `host_only`, `none`, undeclared) x every posture (in a Cell: enforced, degraded, unknown; native: enforced, degraded, unbuildable) x (a fresh frame, a frame already holding a `host_only` requirement) |
| a refused hit carries neither recipe nor import line, and says why | the same | the same product; the reason matches the load's |
| a search binds nothing | `skill_network_admission.bindings_for` | the same product |
| one search measures the native posture once | dispatcher `search_skills` | three `host_only` hits |

`load_skill` and `skills_read` refused a `raw_required` Skill on any
sandbox and a `host_only` one where the sandbox does not confine the
kernel, but `search_skills` returned the same recipe in each hit's `doc`,
with no refusal and nothing bound, from any Cell or turn.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.egress import reset_grants
from openai4s.host_dispatch import build_dispatcher
from openai4s.server import skill_network_admission as admission
from openai4s.server.skill_network_admission import bindings_for, reset_bindings
from openai4s.store import get_store

QUERY = "literature recipe"

#: Each Skill's network declaration, as its frontmatter spells it.
MODES = {
    "raw_required": "capabilities:\n  network:\n    mode: raw_required\n"
    "    domains: []\n",
    "host_only": "capabilities:\n  network:\n    mode: host_only\n"
    "    domains:\n      - api.openalex.org\n",
    "none": "capabilities:\n  network:\n    mode: none\n    domains: []\n",
    "undeclared": "",
}

ENFORCED = {
    "enforced": True,
    "self_test_passed": True,
    "network_policy": "blocked",
    "backend": "seatbelt",
    "state": "enforced",
    "mode": "auto",
}
DEGRADED = {
    "enforced": False,
    "self_test_passed": False,
    "network_policy": "raw_allowed",
    "backend": "none",
}

#: `(bound, posture)`: bound inside a Cell's host call, or measured by the
#: daemon for a native tool call that has no worker.
POSTURES = {
    "cell_enforced": (True, ENFORCED),
    "cell_degraded": (True, DEGRADED),
    "cell_unknown": (True, None),
    "native_enforced": (False, ENFORCED),
    "native_degraded": (False, DEGRADED),
    "native_unbuildable": (False, None),
}


def _marker(name: str) -> str:
    # Assembled at run time so the expected text is in no source line.
    return "MARK" + "-recipe-" + name


def _skill_name(mode: str) -> str:
    return f"lit_{mode}"


def _write_skill(root: Path, name: str, network: str) -> None:
    directory = root / name
    directory.mkdir(parents=True)
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {QUERY} {name}\norigin: openai4s\n"
        f"{network}---\n# recipe {_marker(name)}\nimport socket\n",
        "utf-8",
    )
    (directory / "kernel.py").write_text("def helper():\n    return 1\n", "utf-8")


@pytest.fixture(autouse=True)
def _clean_bindings_and_grants():
    reset_bindings()
    reset_grants()
    yield
    reset_bindings()
    reset_grants()


@pytest.fixture
def world(tmp_path, monkeypatch):
    skills = tmp_path / "skills"
    for mode, network in MODES.items():
        _write_skill(skills, _skill_name(mode), network)
    _write_skill(skills, "prior_host_only", MODES["host_only"])
    cfg = Config(data_dir=tmp_path / "data", skills_dir=skills)
    store = get_store(cfg.db_path)
    dispatcher = build_dispatcher(cfg, frame_id=store.new_frame(kind="turn"))
    probes: list[str] = []
    measured: dict[str, dict | None] = {"posture": None}

    def unstarted_kernel_posture():
        probes.append("probe")
        posture = measured["posture"]
        return dict(posture) if posture is not None else None

    # The one thing a test cannot build here: the daemon's own sandbox
    # self-test for a Kernel that does not exist yet.
    monkeypatch.setattr(admission, "unstarted_kernel_posture", unstarted_kernel_posture)
    return store, dispatcher, measured, probes


def _in_frame(store, dispatcher, posture_name, call):
    """Run ``call`` on a fresh frame under one posture; return (frame, answer)."""
    bound, posture = POSTURES[posture_name]
    dispatcher.frame_id = store.new_frame(kind="turn")
    if bound:
        with dispatcher.bind_sandbox_status(posture):
            return dispatcher.frame_id, call()
    return dispatcher.frame_id, call()


def _with_prior(store, dispatcher, prior, posture_name, call):
    """Like `_in_frame`, after a `host_only` requirement was bound in the frame."""
    bound, posture = POSTURES[posture_name]
    dispatcher.frame_id = store.new_frame(kind="turn")
    if prior:
        with dispatcher.bind_sandbox_status(ENFORCED):
            loaded = dispatcher("load_skill", ["prior_host_only"])
        assert loaded.get("name") == "prior_host_only", loaded
    if bound:
        with dispatcher.bind_sandbox_status(posture):
            return dispatcher.frame_id, call()
    return dispatcher.frame_id, call()


@pytest.mark.parametrize("prior", [False, True], ids=["fresh_frame", "prior_host_only"])
@pytest.mark.parametrize("posture_name", sorted(POSTURES))
@pytest.mark.parametrize("mode", sorted(MODES))
def test_search_hands_a_recipe_over_exactly_when_load_does(
    world, mode, posture_name, prior
):
    store, dispatcher, measured, _probes = world
    measured["posture"] = POSTURES[posture_name][1]
    name = _skill_name(mode)

    _frame, loaded = _with_prior(
        store, dispatcher, prior, posture_name, lambda: dispatcher("load_skill", [name])
    )
    frame, hits = _with_prior(
        store,
        dispatcher,
        prior,
        posture_name,
        lambda: dispatcher("search_skills", [{"query": QUERY, "limit": 20}]),
    )
    before_search = len(bindings_for(frame))

    hit = next(item for item in hits if item["name"] == name)
    load_refused = set(loaded) == {"error"}
    # The oracle is `load_skill`; this pins that it does refuse where the
    # admission rules say, so the equivalence below is not vacuous.
    confined = posture_name in ("cell_enforced", "native_enforced")
    expected = mode == "raw_required" or (
        not confined and (mode == "host_only" or prior)
    )
    assert load_refused is expected, (mode, posture_name, prior, loaded)
    if load_refused:
        assert _marker(name) not in json.dumps(hit), hit
        assert "doc" not in hit and "import" not in hit, hit
        reason = loaded["error"].split(" (the load is refused")[0]
        assert reason and reason in hit["refused"], (loaded, hit)
    else:
        assert loaded.get("name") == name, loaded
        assert _marker(name) in hit["doc"], hit
        assert "refused" not in hit
    # The frame holds what the prior load bound and nothing from the search.
    assert len(bindings_for(frame)) == before_search == (1 if prior else 0)


def test_the_pinned_cases_are_refused_by_search(world):
    """The two measured cases, by name: `raw_required` on an enforced Cell and
    `host_only` on a degraded one."""
    store, dispatcher, _measured, _probes = world
    for mode, posture_name in (
        ("raw_required", "cell_enforced"),
        ("host_only", "cell_degraded"),
    ):
        name = _skill_name(mode)
        frame, hits = _in_frame(
            store,
            dispatcher,
            posture_name,
            lambda: dispatcher("search_skills", [{"query": QUERY, "limit": 20}]),
        )
        hit = next(item for item in hits if item["name"] == name)
        assert _marker(name) not in json.dumps(hit), (mode, hit)
        assert hit["refused"], (mode, hit)
        assert bindings_for(frame) == ()


def test_one_search_measures_the_native_posture_once(world, tmp_path):
    store, dispatcher, measured, probes = world
    for index in range(3):
        _write_skill(tmp_path / "skills", f"lit_more_{index}", MODES["host_only"])
    dispatcher._skill_service.loader.discover()
    measured["posture"] = DEGRADED

    _frame, hits = _in_frame(
        store,
        dispatcher,
        "native_degraded",
        lambda: dispatcher("search_skills", [{"query": QUERY, "limit": 20}]),
    )

    refused = [item["name"] for item in hits if "refused" in item]
    assert {"lit_more_0", "lit_more_1", "lit_more_2"} <= set(refused)
    assert len(probes) == 1, probes
