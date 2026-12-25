"""Properties of the posture- and request-derived prompt text.

The system prompt tells the model what a Cell's network is, and the start of a
user turn names the skills that may fit the request. Both are derived from
state the model cannot see, and both have been wrong in ways a single example
did not catch: the Web prompt promised a networked kernel to a sandbox with no
network, and a request that named a skill outright loaded nothing.

| Bug class | Property | Fixes |
| --- | --- | --- |
| The Web paragraph and the Kernel environment note describe different networks, or a network the configured sandbox does not give | `test_both_prompts_describe_the_network_the_sandbox_gives` | 86babd0fd, 5ef22333f |
| A skill suggestion names too many skills, a loaded, unready or weakly matching one, or misses that the request names a skill | `test_a_skill_suggestion_names_the_first_fitting_skills_and_the_named_ones` | 0ed406a23, 35c2194c2 |
"""

from __future__ import annotations

import os
from types import SimpleNamespace
from unittest.mock import patch

from hypothesis import example, given
from hypothesis import strategies as st

from openai4s import platform_support, prompts
from openai4s.kernel import constraints
from openai4s.security import egress_proxy, sandbox, wsl
from openai4s.skills_loader import capabilities
from openai4s.skills_loader import loader as loader_mod

# --- the network a Cell is told it has ---------------------------------------

_MODES = [None, "", "auto", " AUTO ", "enforce", "Enforce", "off", "OFF ", "warn"]
_RAW = [None, "", "1", "true", " YES ", "on", "0", "false", "no", "maybe"]
_PLATFORMS = ["darwin", "linux", "linux2", "win32", "freebsd"]
_EGRESS = ["ask", "allowlist", "off"]
_EXECUTABLES = {"darwin": "sandbox-exec", "linux": "bwrap", "linux2": "bwrap"}
_SUMMARY = {"categories": ["science"], "granted": [], "mode": "allowlist"}


def _paragraph_claim(text: str) -> str:
    if text == prompts.WEB_NETWORK_OPEN:
        return "open"
    if text == prompts.WEB_NETWORK_HOST_ONLY:
        return "blocked"
    if text == prompts.WEB_NETWORK_NO_CELLS:
        return "no cells"
    assert "egress proxy" in text, text
    return "proxy"


def _note_claim(text: str) -> str:
    if "expected to be refused" in text:
        return "no cells"
    if "direct network from Cells may work here" in text:
        return "open"
    if "with direct network blocked" in text:
        return "blocked"
    assert "egress proxy" in text, text
    return "proxy"


@given(
    mode=st.sampled_from(_MODES),
    raw=st.sampled_from(_RAW),
    platform=st.sampled_from(_PLATFORMS),
    installed=st.booleans(),
    egress_mode=st.sampled_from(_EGRESS),
)
@example(mode=None, raw=None, platform="linux", installed=True, egress_mode="off").via(
    "86babd0fd"
)
@example(
    mode="enforce", raw="0", platform="darwin", installed=True, egress_mode="ask"
).via("5ef22333f")
def test_both_prompts_describe_the_network_the_sandbox_gives(
    mode, raw, platform, installed, egress_mode
):
    """The Web networking paragraph and the Kernel environment note make the
    same claim about a Cell's network, and it is the configured one: blocked
    (or proxied, where Cells get the egress proxy) when an OS sandbox enforces
    and raw network is not allowed, open without that, and neither where the
    settings let no Cell run: a value the kernel refuses, a sandbox required
    and missing, allowlist mode without a sandbox that blocks the network, a
    platform no kernel starts on.

    Generalises: 86babd0fd, 5ef22333f
    """

    settings = {
        constraints._SANDBOX_ENV: mode,
        constraints._RAW_NETWORK_ENV: raw,
        "OPENAI4S_EGRESS": egress_mode,
        "OPENAI4S_ALLOW_NETWORK": None,
        "OPENAI4S_TEAM_MODE": None,
    }
    with (
        patch.dict(os.environ),
        patch.object(sandbox, "_failed_self_tests", {}),
        patch.object(platform_support, "sys", SimpleNamespace(platform=platform)),
        patch.object(wsl, "is_wsl", lambda: False),
        patch.object(egress_proxy, "reachable_summary", lambda: dict(_SUMMARY)),
        patch.object(constraints, "_interpreters", lambda *_: []),
    ):
        for key, value in settings.items():
            os.environ.pop(key, None)
            if value is not None:
                os.environ[key] = value
        posture = constraints.expected_posture(
            platform=platform,
            which=lambda name: f"/usr/bin/{name}" if installed else None,
        )
        paragraph = prompts.web_networking_paragraph(dict(posture))
        note = constraints.kernel_constraints_note(posture=dict(posture))

    mode_read = (mode or "").strip().lower() or "auto"
    raw_read = (raw or "").strip().lower()
    raw_allowed = raw_read in {"1", "true", "yes", "on"}
    readable = mode_read in {"auto", "enforce", "off"} and (
        raw_allowed or raw_read in {"", "0", "false", "no", "off"}
    )
    enforcing = mode_read != "off" and platform in _EXECUTABLES and installed
    blocks = enforcing and not raw_allowed
    if (
        not readable
        or platform not in _EXECUTABLES
        or (mode_read == "enforce" and not enforcing)
        or (egress_mode == "allowlist" and not blocks)
    ):
        expected = "no cells"
    elif not blocks:
        expected = "open"
    else:
        expected = "blocked" if egress_mode == "off" else "proxy"
    assert _paragraph_claim(paragraph) == expected
    assert _note_claim(note) == expected


# --- the skills a request is pointed at --------------------------------------

_SKILLS = {
    "literature-review": "Systematic literature review of papers. Screens records.",
    "figure-style": "Publication figure style for journal plots.",
    "volcano-plot": "Volcano plot of differential expression results.",
    "single-cell-qc": "Quality control for single cell expression data.",
    "protein-structure": "Protein structure prediction with review of models.",
    "crispr-screen": "CRISPR screen quality control and plot data.",
    "review": "Code review of analysis pipelines and plot scripts.",
}
_NAMES = sorted(_SKILLS)
_WORDS = [
    "literature",
    "review",
    "figure",
    "style",
    "volcano",
    "plot",
    "protein",
    "structure",
    "single",
    "cell",
    "qc",
    "quality",
    "control",
    "expression",
    "crispr",
    "screen",
    "data",
    "the",
    "文献综述",
]
#: Corpus weights: "data" and "the" are too common to count as evidence.
_WEIGHTS = {"data": 0.2, "the": 0.0}


class _Index:
    def weight(self, token: str) -> float:
        return _WEIGHTS.get(token, 2.0)


class _Loader:
    def __init__(self, rows, unready):
        self._rows = rows
        self._unready = unready
        self._search_index = _Index()

    def search(self, text, limit=10):
        return [dict(row) for row in self._rows[:limit]]

    def get(self, name):
        if name not in _SKILLS:
            return None
        return SimpleNamespace(
            name=name,
            description=_SKILLS[name],
            requirements=("gpu",) if name in self._unready else (),
            network=None,
        )


def _readiness(requirements, network, **_):
    state = loader_mod.NEEDS_SETUP if requirements else loader_mod.READY
    return {"state": state}


def _fits(name: str, query: set[str]) -> bool:
    summary = loader_mod._summary_tokens(name, _SKILLS[name])
    shared = [t for t in query if t in summary and _Index().weight(t) >= 0.5]
    return len(shared) >= 2 and sum(_Index().weight(t) for t in shared) >= 3.0


_ROW = st.fixed_dictionaries(
    {"name": st.sampled_from(_NAMES), "collection": st.sampled_from([None, "", "x"])}
)


@given(
    words=st.lists(st.sampled_from(_WORDS), max_size=8),
    rows=st.lists(_ROW, max_size=8, unique_by=lambda row: row["name"]),
    unready=st.sets(st.sampled_from(_NAMES)),
    loaded=st.sets(st.sampled_from(_NAMES + ["Literature-Review", "VOLCANO-PLOT"])),
    via_service=st.booleans(),
)
@example(
    words=["volcano", "plot", "crispr", "screen", "quality", "control", "review"],
    rows=[
        {"name": "volcano-plot", "collection": None},
        {"name": "crispr-screen", "collection": None},
        {"name": "single-cell-qc", "collection": None},
        {"name": "review", "collection": None},
        {"name": "figure-style", "collection": None},
    ],
    unready=set(),
    loaded=set(),
    via_service=False,
).via("0ed406a23")
@example(
    words=["single", "cell", "expression", "volcano", "plot"],
    rows=[
        {"name": "single-cell-qc", "collection": None},
        {"name": "volcano-plot", "collection": None},
    ],
    unready={"single-cell-qc"},
    loaded=set(),
    via_service=True,
).via("0ed406a23")
@example(
    words=["文献综述", "protein", "structure"],
    rows=[
        {"name": "literature-review", "collection": None},
        {"name": "protein-structure", "collection": None},
    ],
    unready=set(),
    loaded={"Literature-Review"},
    via_service=False,
).via("35c2194c2")
@example(
    words=["literature", "review", "volcano", "plot"],
    rows=[
        {"name": "literature-review", "collection": None},
        {"name": "volcano-plot", "collection": None},
    ],
    unready=set(),
    loaded=set(),
    via_service=True,
).via("35c2194c2")
def test_a_skill_suggestion_names_the_first_fitting_skills_and_the_named_ones(
    words, rows, unready, loaded, via_service
):
    """A suggestion names, in search order, at most three skills that share at
    least two distinctive request words with their name or summary and are
    not a collection member, unready here, or already loaded; the ones whose
    multi-word name the request spells out are the required ones, and the note
    names every suggested and every required skill.

    Generalises: 0ed406a23, 35c2194c2
    """

    request = " ".join(words)
    loader = _Loader(rows, unready)
    source = (
        SimpleNamespace(loader=loader, search=lambda spec: loader.search(spec["query"]))
        if via_service
        else loader
    )
    with patch.object(capabilities, "compose_readiness", _readiness):
        found = prompts.skill_suggestion(source, request, loaded=loaded)

    query = loader_mod._query_tokens(request) if request.strip() else set()
    done = {name.lower() for name in loaded}
    fitting = [
        row["name"]
        for row in rows
        if not row["collection"]
        and row["name"] not in done
        and row["name"] not in unready
        and _fits(row["name"], query)
    ]
    expected = tuple(fitting[: prompts.SKILL_SUGGESTION_MAX])
    assert found.names == expected
    named = tuple(
        name
        for name in expected
        if len(name.split("-")) >= 2 and all(w in query for w in name.split("-"))
    )
    assert found.required == named
    if not expected:
        assert found.note == ""
        return
    assert found.note.startswith(prompts.SKILL_SUGGESTION_PREFIX)
    assert found.note.endswith("]")
    for name in expected:
        assert name in found.note
    assert ("This request names" in found.note) == bool(named)
    for name in named:
        assert f"`{name}`" in found.note
    for name in set(_NAMES) - set(expected):
        if "-" in name:
            assert name not in found.note
