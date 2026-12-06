"""Property tests for what a session package carries out and brings back in.

Export writes the session's runtime evidence (activity cards, host calls,
the environments it ran in) into a package someone may share; import turns a
package -- untrusted input -- back into a session. Each property drives the
real ``package_runtime`` helpers or ``SessionPackageService`` import steps
against a real store, one fresh session or project per example.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A card or host call naming a secret file carried its content into the evidence | ``test_evidence_that_names_a_secret_file_is_withheld_wherever_the_name_sits`` | 1feb8bd79, 55528ccaf |
| Two environments with one runtime shape became one REPRODUCE bullet | ``test_each_distinct_environment_gets_its_own_bullet`` | a65993dc7 |
| An imported deny was cut down to an ask by a later row | ``test_an_imported_rule_set_keeps_every_deny_and_grants_nothing`` | aa26f7116 |
| Re-importing a package brought back a memory forgotten here | ``test_an_import_never_brings_back_a_memory_forgotten_here`` | fdf2aed7d |
| An imported memory card offered an undo for another installation's memory | ``test_an_imported_memory_card_offers_no_undo`` | 9a78f05ed |
"""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from typing import Any

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.host.memory import STEP_KIND as MEMORY_STEP_KIND
from openai4s.server import package_runtime
from openai4s.server.memory_capture import closest
from openai4s.server.package_runtime import _host_call_names_secret_file, _withhold_card
from openai4s.server.session_package import SessionPackageService, _environment_lines
from openai4s.store import Store

_STATE: dict[str, Any] = {}
_IDS = itertools.count()


@pytest.fixture(autouse=True)
def _service(tmp_path) -> Iterator[None]:
    store = Store(tmp_path / "openai4s.db")
    _STATE["store"] = store
    _STATE["service"] = SessionPackageService(
        store, data_dir=tmp_path, workspace=lambda *args: tmp_path, cas=None
    )
    yield
    _STATE.clear()
    store.close()


# --- evidence -------------------------------------------------------------------

_SECRET_PATHS = (
    ".env",
    "config/.env",
    ".env.local",
    "deploy/credentials.json",
    "keys/server.pem",
    "certs/client.p12",
    "gcloud/service_account.json",
)
_BODY = "canary-body-Q7 first line of the file"


@st.composite
def _naming(draw, path: str) -> Any:
    """A value naming ``path`` somewhere: a string, a key, a command, a list."""

    where = draw(st.sampled_from(("value", "key", "command", "list", "nested")))
    if where == "value":
        return {"path": path, "content": _BODY}
    if where == "key":
        return {path: _BODY}
    if where == "command":
        return {"command": f"cat {path} && echo done", "stdout": _BODY}
    if where == "list":
        return {"files": ["notes.md", path], "text": _BODY}
    return {"spec": {"targets": [{"name": path}]}, "body": _BODY}


@given(
    path=st.sampled_from(_SECRET_PATHS),
    data=st.data(),
    side=st.sampled_from(("input", "output")),
    method=st.sampled_from(("write_file", "edit_file")),
    padding=st.integers(min_value=0, max_value=900),
)
@example(path=".env", data=None, side="input", method="write_file", padding=600)
def test_evidence_that_names_a_secret_file_is_withheld_wherever_the_name_sits(
    path, data, side, method, padding
):
    """An activity card or a host call that names a secret file anywhere -- as a
    value, a key, inside a command or a list, or only in the call's resource
    keys because its preview was cut -- is withheld, and the file's content
    does not travel in the evidence.

    Generalises: 1feb8bd79, 55528ccaf
    """

    named = (
        {"path": path, "content": _BODY} if data is None else data.draw(_naming(path))
    )
    step = {"kind": "tool", "title": "Writing", side: named}
    card, withheld = _withhold_card(step)
    assert withheld, step
    assert _BODY not in json.dumps(card), card

    args = {"content": _BODY + " " + "x" * padding, "path": path}
    call = {
        "method": method,
        "args_preview": json.dumps(args)[:500],
        "resource_keys": [f"workspace:{path}"],
    }
    assert _host_call_names_secret_file(call), call


_RUNTIMES = st.tuples(
    st.sampled_from(("python", "r")),
    st.sampled_from(("3.11.9", "3.12.4", "")),
    st.sampled_from(("linux", "darwin")),
    st.sampled_from(("", "base", "rnaseq", "imaging")),
    st.sampled_from(("", "gen-1", "gen-2")),
)


@given(
    environments=st.lists(_RUNTIMES, min_size=1, max_size=5, unique=True),
    repeats=st.lists(st.integers(1, 3), min_size=5, max_size=5),
    counts=st.lists(st.integers(0, 400), min_size=15, max_size=15),
)
@example(
    environments=[("r", "", "linux", "base", ""), ("r", "", "linux", "rnaseq", "")],
    repeats=[1, 1, 1, 1, 1],
    counts=[3] * 15,
)
def test_each_distinct_environment_gets_its_own_bullet(environments, repeats, counts):
    """The REPRODUCE section lists one bullet per distinct environment -- its
    runtime, version, platform, name and kernel generation -- however many
    artifacts each produced, and names every named environment.

    Generalises: a65993dc7
    """

    snapshots = []
    numbers = iter(counts)
    for (kind, version, platform, name, generation), times in zip(
        environments, repeats, strict=False
    ):
        for _ in range(times):
            snapshots.append(
                {
                    "kind": kind,
                    "python_version": version,
                    "platform": platform,
                    "environment_name": name,
                    "generation_id": generation,
                    "package_count": next(numbers),
                }
            )
    lines = _environment_lines(snapshots)
    assert len(lines) == len(environments), lines
    for name in {environment[3] for environment in environments if environment[3]}:
        assert any(f"({name})" in line for line in lines), (name, lines)


# --- import -----------------------------------------------------------------------

_RULE = st.tuples(
    st.sampled_from(("bash", "read_file", "write_file")),
    st.sampled_from(("*", "rm -rf *", "git push*")),
    st.sampled_from(("allow", "ask", "deny", "DENY", " Deny ", "grant", None)),
)


def _is_deny(decision: Any) -> bool:
    return str(decision or "ask").strip().casefold() == "deny"


@given(rows=st.lists(_RULE, min_size=1, max_size=8))
@example(rows=[("bash", "*", "deny"), ("bash", "*", "allow")])
@example(rows=[("bash", "*", "DENY"), ("bash", "*", "ask")])
def test_an_imported_rule_set_keeps_every_deny_and_grants_nothing(rows):
    """Importing a package's permission rules never weakens one: a tool and
    pattern the package denies anywhere is denied, whatever other rows the
    package lists for it, and no imported rule allows anything.

    Generalises: aa26f7116
    """

    store = _STATE["store"]
    root = f"root-{next(_IDS)}"
    permissions = {
        "conversation": [
            {"tool": tool, "pattern": pattern, "decision": decision}
            for tool, pattern, decision in rows
        ]
    }
    _STATE["service"]._import_policies(root, "default", permissions, {})
    stored: dict[tuple[str, str], list[str]] = {}
    for rule in store.get_permission_rules(scope="conversation", scope_id=root):
        stored.setdefault((rule["tool"], rule["pattern"]), []).append(rule["decision"])
    assert all("allow" not in decisions for decisions in stored.values()), stored
    for tool, pattern, _decision in rows:
        if any(_is_deny(d) for t, p, d in rows if (t, p) == (tool, pattern)):
            assert stored[(tool, pattern)] == ["deny"], (rows, stored)


_FORGOTTEN = (
    "The plate reader exports absorbance at 450 nm only.",
    "Library prep uses the NEBNext Ultra II kit.",
    "Mouse cohort B was housed in the annex until March.",
)
_FRESH = (
    "Figures go in the shared drive under figures/2026.",
    "Statistical tests are two-sided at alpha 0.05.",
)


def _respelled(text: str, style: int) -> str:
    body = text.rstrip(".")
    return (text, body, body + "!", "  " + text + "  ")[style]


@given(
    forgotten=st.lists(
        st.sampled_from(_FORGOTTEN), min_size=1, max_size=3, unique=True
    ),
    styles=st.lists(st.integers(0, 3), min_size=3, max_size=3),
    fresh=st.lists(st.sampled_from(_FRESH), max_size=2, unique=True),
)
@example(forgotten=[_FORGOTTEN[0]], styles=[0, 0, 0], fresh=[_FRESH[0]])
def test_an_import_never_brings_back_a_memory_forgotten_here(forgotten, styles, fresh):
    """Importing a package never brings back a memory forgotten in this
    installation, however the package respells it, and still imports the
    memories that were not.

    Generalises: fdf2aed7d
    """

    store = _STATE["store"]
    n = next(_IDS)
    here = f"proj{n}"
    store.create_project(name=here, project_id=here)
    for text in forgotten:
        row = store.memories.add(content=text, project_id=here, source="user")
        store.memories.forget(row["memory_id"], here)
    package = [
        {"content": _respelled(text, style), "block": "project"}
        for text, style in zip(forgotten, styles, strict=False)
    ] + [{"content": text, "block": "project"} for text in fresh]
    target = f"imported{n}"
    _STATE["service"]._import_plans_review_memory(
        f"root-{n}",
        target,
        plans={},
        review={},
        memories={"memories": package},
        artifact_map={},
    )
    rows = store.memories.candidates([target])
    gone = [{"content": text} for text in _FORGOTTEN]
    assert [row["content"] for row in rows if closest(row["content"], gone)] == []
    assert sorted(row["content"] for row in rows) == sorted(fresh)


@given(
    undo=st.one_of(
        st.none(),
        st.fixed_dictionaries(
            {"memory_id": st.just("mem_u_0123456789ab"), "content": st.just("old")}
        ),
        st.just({"action": "restore"}),
    ),
    others=st.integers(0, 3),
)
@example(undo={"memory_id": "mem_u_0123456789ab", "content": "old"}, others=0)
def test_an_imported_memory_card_offers_no_undo(undo, others):
    """A memory card in an imported session records what changed but offers no
    undo: the memory it names is another installation's.

    Generalises: 9a78f05ed
    """

    root = f"src-{next(_IDS)}"
    steps = [
        {"kind": "tool", "title": f"step {index}", "output": {"text": "ok"}}
        for index in range(others)
    ] + [
        {
            "kind": MEMORY_STEP_KIND,
            "title": "Remembered",
            "output": {"memory": {"change": "updated", "undo": undo}},
        }
    ]
    files = {
        package_runtime.ACTIVITY_FILE: json.dumps(
            {"frames": [{"frame_id": root, "steps": steps}]}
        ).encode()
    }
    imported = _STATE["service"]._read_activity_steps(files, root)
    (card,) = [step for step in imported if step["kind"] == MEMORY_STEP_KIND]
    assert card["output"]["memory"]["undo"] is None, card
    assert card["output"]["memory"]["change"] == "updated"
