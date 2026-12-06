"""Property tests for the artifact and lineage reads a kernel cell can make.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring. The
sessions, artifacts, versions and lineage edges are real Store rows and the
reads go through a real ``HostDataService``, the object ``host.lineage_get``,
``host.artifact_path`` and the rest dispatch to.

| bug class | property | fixes |
|-----------|----------|-------|
| a read keyed by an artifact or version id answered for another session, or refused it differently from a missing one | `test_an_id_keyed_read_answers_only_inside_the_callers_session` | 3301579f4 |
| a lineage walk ran past the caps it was given or defaulted to none, or stopped early without saying so | `test_a_lineage_walk_stays_inside_its_caps_and_says_when_it_stopped` | 7a2145946 |
"""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.host import data as host_data
from openai4s.host.data import HostDataService
from openai4s.store import Store


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    base = tmp_path_factory.mktemp("lineage")
    cfg = Config(
        data_dir=base / "data",
        llm=LLMConfig(provider="deepseek", api_key="test-key"),
    )
    store = Store(base / "lineage.db")
    workspace = base / "ws"
    workspace.mkdir()
    try:
        yield cfg, store, workspace
    finally:
        store.close()


def _service(cfg, store, workspace, frame):
    def resolve(path, must_exist=False):
        target = (workspace / path).resolve()
        if must_exist and not target.exists():
            raise FileNotFoundError(target)
        return target

    return HostDataService(
        store=store, config=cfg, frame_id=lambda: frame[0], resolve_path=resolve
    )


def _save(store, workspace, frame_id, name):
    path = workspace / f"{uuid.uuid4().hex[:8]}-{name}"
    path.write_text(name, encoding="utf-8")
    return store.save_artifact(
        path=str(path),
        filename=name,
        content_type="text/csv",
        size_bytes=path.stat().st_size,
        checksum=uuid.uuid4().hex * 2,
        frame_id=frame_id,
    )


#: Each read a cell can key on an id, and how to call it with one.
_READS = {
    "lineage_get": lambda s, saved, ident: s.lineage_get(ident(saved["version_id"])),
    "lineage_graph": lambda s, saved, ident: s.lineage_graph(
        {"version_id": ident(saved["version_id"])}
    ),
    "artifact_path": lambda s, saved, ident: s.artifact_path(
        ident(saved["version_id"])
    ),
    "artifact_snapshot_path": lambda s, saved, ident: s.artifact_snapshot_path(
        ident(saved["version_id"])
    ),
    "view_image": lambda s, saved, ident: s.view_image(
        {"version_id": ident(saved["version_id"])}
    ),
    "artifact_metadata": lambda s, saved, ident: s.artifact_metadata(
        {"artifact_id": ident(saved["artifact_id"])}
    ),
    "artifact_versions": lambda s, saved, ident: s.artifact_versions(
        {"artifact_id": ident(saved["artifact_id"])}
    ),
}


def _outcome(call):
    try:
        return "ok", call()
    except Exception as error:  # noqa: BLE001 - the refusal is the observation
        return "refused", error


@given(
    read=st.sampled_from(sorted(_READS)),
    owner=st.sampled_from(["root", "child", "sibling_session", "other_project"]),
    caller=st.sampled_from(["root", "child", "none"]),
)
@example(read="lineage_get", owner="other_project", caller="root")
@example(read="lineage_graph", owner="sibling_session", caller="child")
def test_an_id_keyed_read_answers_only_inside_the_callers_session(
    world, read, owner, caller
):
    """A read keyed by an artifact or version id answers only when the
    artifact belongs to the calling session's root and project; for any other
    -- a sibling session of the same project, another project, or a caller
    with no frame -- it fails exactly as it does for an id that names nothing,
    and says nothing about the artifact.

    Generalises: 3301579f4.
    """
    cfg, store, workspace = world
    project = f"p-{uuid.uuid4().hex[:8]}"
    root = store.new_frame(kind="turn", project_id=project)
    frames = {
        "root": root,
        "child": store.new_frame(parent_id=root, kind="delegate", depth=1),
        "sibling_session": store.new_frame(kind="turn", project_id=project),
        "other_project": store.new_frame(kind="turn", project_id=project + "-b"),
        "none": None,
    }
    name = f"secret-{uuid.uuid4().hex[:6]}.csv"
    saved = _save(store, workspace, frames[owner], name)
    frame = [frames[caller]]
    service = _service(cfg, store, workspace, frame)

    kind, answer = _outcome(lambda: _READS[read](service, saved, lambda ident: ident))
    inside = caller != "none" and owner in ("root", "child")
    if inside:
        if kind == "refused":
            # An in-scope version may lack a snapshot or be no image; that is
            # a finding about the file, never a scope refusal.
            assert not isinstance(answer, KeyError), (read, owner, caller, answer)
        return
    missing = {"artifact_id": f"a-{uuid.uuid4().hex[:12]}"}
    missing["version_id"] = f"v-{uuid.uuid4().hex[:12]}"
    absent_kind, absent = _outcome(
        lambda: _READS[read](service, missing, lambda ident: ident)
    )
    said = (read, owner, caller, answer)
    assert kind == "refused", said
    assert absent_kind == "refused", (read, absent)
    assert type(answer) is type(absent), (said, absent)
    foreign_ids = (saved["artifact_id"], saved["version_id"])
    text = str(answer)
    for ident in foreign_ids:
        text = text.replace(ident, "<id>")
    absent_text = str(absent)
    for ident in (missing["artifact_id"], missing["version_id"]):
        absent_text = absent_text.replace(ident, "<id>")
    assert text == absent_text, (said, absent)
    assert name not in text, said


@st.composite
def _graphs(draw):
    size = draw(st.integers(1, 7))
    edges = draw(
        st.lists(
            st.tuples(st.integers(0, size - 1), st.integers(0, size - 1)),
            max_size=12,
        )
    )
    caps = {}
    if draw(st.booleans()):
        caps["max_depth"] = draw(st.integers(0, 4))
    if draw(st.booleans()):
        caps["max_nodes"] = draw(st.integers(1, 6))
    return size, edges, caps


def _reachable(start, edges, depth_cap=None):
    """Every node reachable from ``start`` over ``edges``, and each one's depth."""
    depth = {start: 0}
    frontier = [start]
    while frontier:
        node = frontier.pop(0)
        if depth_cap is not None and depth[node] >= depth_cap:
            continue
        for source, target in edges:
            if source == node and target not in depth:
                depth[target] = depth[node] + 1
                frontier.append(target)
    return depth


@given(case=_graphs(), direction=st.sampled_from(["up", "down"]))
@example(
    # A chain deeper than the default depth, walked with no caps given.
    case=(host_data._DEFAULT_LINEAGE_DEPTH + 4, [(i, i + 1) for i in range(35)], {}),
    direction="down",
)
@example(case=(3, [(0, 1), (1, 2)], {"max_nodes": 2}), direction="down")
@example(case=(3, [(0, 1), (1, 2)], {"max_depth": 1}), direction="down")
def test_a_lineage_walk_stays_inside_its_caps_and_says_when_it_stopped(
    world, case, direction
):
    """A lineage walk returns at most ``max_nodes`` nodes, none further than
    ``max_depth`` from where it started -- bounded by defaults when the caller
    names neither -- every one of them reachable from the start; and when it
    does not say ``truncated`` it has returned everything reachable.

    Generalises: 7a2145946.
    """
    cfg, store, workspace = world
    size, pairs, caps = case
    root = store.new_frame(kind="turn", project_id=f"p-{uuid.uuid4().hex[:8]}")
    versions = [
        _save(store, workspace, root, f"v{i}.csv")["version_id"] for i in range(size)
    ]
    # "down" follows input -> output; "up" walks the same edges backwards.
    for source, target in pairs:
        if direction == "down":
            store.add_lineage_edge(
                input_version_id=versions[source], output_version_id=versions[target]
            )
        else:
            store.add_lineage_edge(
                input_version_id=versions[target], output_version_id=versions[source]
            )
    service = _service(cfg, store, workspace, [root])
    result = service.lineage_graph(
        {"version_id": versions[0], "direction": direction, **caps}
    )
    index = {version: i for i, version in enumerate(versions)}
    nodes = {index[node] for node in result["nodes"]}
    max_depth = caps.get("max_depth", host_data._DEFAULT_LINEAGE_DEPTH)
    max_nodes = caps.get("max_nodes", host_data._DEFAULT_LINEAGE_NODES)
    everything = _reachable(0, pairs)
    within = _reachable(0, pairs, depth_cap=max_depth)
    said = (case, direction, sorted(nodes), result.get("truncated"))
    assert len(nodes) <= max_nodes, said
    assert nodes <= set(within), said
    if not result.get("truncated"):
        assert nodes == set(everything), said
