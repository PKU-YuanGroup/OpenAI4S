"""Property tests for the kernel's provenance tagging, one per fixed bug class.

Each property states a rule a past fix established and searches it over
generated inputs; the fixes it generalises are named in its docstring.

| bug class | property | fixes |
|-----------|----------|-------|
| a read tags an object it does not own | `test_a_tracked_read_tags_only_objects_it_owns` | 58add3781, 88d1d8d37, 17ae5293f, 5c2843738 |
| a tagged scalar is not its plain value to the worker | `test_a_tagged_scalar_is_observed_as_its_plain_value` | f9dfda992, 88d1d8d37 |
| the host's version-id answer crashes the worker | `test_whatever_the_host_answers_a_tracked_read_still_returns` | 7cd00ce68 |
| a written file's logical name leaves the execution root | `test_a_files_logical_name_stays_inside_the_execution_root` | a903e1b1a |
"""

from __future__ import annotations

import copy
import json
import os
import pickle
from contextlib import contextmanager

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.kernel import provenance
from openai4s.kernel import worker as worker_mod

TAGS = frozenset({"ver-tracked"})


@contextmanager
def _clean_tags():
    """Provenance state is process-global: every example starts and ends empty."""
    provenance._side_tags.clear()
    provenance._side_tags_bytes[0] = 0
    try:
        yield
    finally:
        provenance._side_tags.clear()
        provenance._side_tags_bytes[0] = 0


@contextmanager
def _host_answering(answer):
    """`_host_call` stands in for the dispatcher's `prov_resolve_path`."""

    def host_call(method, args):
        if isinstance(answer, BaseException):
            raise answer
        return answer

    previous = provenance._host_call
    provenance._host_call = host_call
    try:
        yield
    finally:
        provenance._host_call = previous


def _nodes(value):
    """Every value reachable in a parsed JSON document, containers included."""
    stack = [value]
    out = []
    while stack:
        node = stack.pop()
        out.append(node)
        if isinstance(node, list):
            stack.extend(node)
        elif isinstance(node, dict):
            stack.extend(node.keys())
            stack.extend(node.values())
    return out


_json_atoms = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-10, max_value=300),  # the small-int cache and past it
    st.integers(),
    st.floats(allow_nan=True, allow_infinity=True),
    st.sampled_from(["", "x", "\n", "é", "control", "control group", "NaN"]),
    st.text(max_size=12),
)
json_documents = st.recursive(
    _json_atoms,
    lambda inner: st.one_of(
        st.lists(inner, max_size=4),
        st.dictionaries(st.text(max_size=6), inner, max_size=4),
    ),
    max_leaves=12,
)


# ---------------------------------------------------------------------------
# a read tags only the object it owns
# ---------------------------------------------------------------------------


@given(document=json_documents)
@example(document=False)
@example(document=None)
@example(document=1)
@example(document=float("nan"))
@example(document="control")
@example(document=[1, 2])
def test_a_tracked_read_tags_only_objects_it_owns(document):
    """A tracked read carries its lineage on an object the read owns, never on one
    other code holds: no value of an independent parse of the same bytes, no
    string a caller handed in, and no object built after the read's own was
    dropped ever reports the tracked file as its source -- while the read's own
    value still does.

    Generalises: 58add3781, 88d1d8d37, 17ae5293f, 5c2843738.
    """
    text = json.dumps(document)
    with _clean_tags(), _host_answering("ver-tracked"):
        held = provenance._real_json_loads(text)
        held_nodes = _nodes(held)
        shared_top = provenance._real_json_loads(text) is held

        # json.loads of a tracked file's text (the worker patches json.loads)
        got = provenance._prov_json_loads(provenance._tag_scalar(text, TAGS))
        # a reader that hands back the very string its caller holds
        reader = provenance._prov_wrap_reader(lambda path, value: value)
        for node in held_nodes:
            if type(node) is str:
                reader("tracked.json", node)

        tagged = [repr(n) for n in held_nodes if provenance.get_tags(n)]
        assert not tagged, f"objects other code holds were tagged: {tagged}"
        if not shared_top:
            # Not "tag nothing": a value the parser built for this read keeps
            # the file as its source.
            assert provenance.get_tags(got) == TAGS

        # Drop the read's own value; an object allocated after it (CPython
        # reuses the address at once) must not inherit its lineage.
        del got
        fresh = provenance._real_json_loads(text)
        inherited = [repr(n) for n in _nodes(fresh) if provenance.get_tags(n)]
        assert not inherited, f"a fresh object inherited lineage: {inherited}"


# ---------------------------------------------------------------------------
# a tagged scalar is observed as its plain value
# ---------------------------------------------------------------------------


@given(
    value=st.one_of(
        st.text(max_size=300),
        st.binary(max_size=120),
        st.sampled_from(["", "x", "science", "a" * 70_000]),
    )
)
def test_a_tagged_scalar_is_observed_as_its_plain_value(value):
    """A value read from a tracked file is a tagged `str`/`bytes` copy; everything
    the worker shows or records about it (inspector token and preview, container
    summary, pickle, copy, JSON) is what it shows for the plain value, and the
    string operations keep the tag.

    Generalises: f9dfda992, 88d1d8d37.
    """
    plain_type = type(value)
    tagged = provenance._tag_scalar(value, TAGS)
    assert type(tagged) is not plain_type and tagged == value

    previous = list(worker_mod._PROVENANCE_TAGGED)
    worker_mod._PROVENANCE_TAGGED[:] = provenance.TAGGED_TYPES
    try:
        assert worker_mod._primitive_token(tagged) == worker_mod._primitive_token(value)
        assert worker_mod._primitive_token(tagged) is not None
        assert worker_mod._primitive_preview(tagged) == worker_mod._primitive_preview(
            value
        )
        assert worker_mod._safe_container_summary(
            [tagged, value]
        ) == worker_mod._safe_container_summary([value, value])
    finally:
        worker_mod._PROVENANCE_TAGGED[:] = previous

    restored = pickle.loads(pickle.dumps(tagged))
    assert restored == value and type(restored) is plain_type
    assert copy.copy(tagged) == value and copy.deepcopy(tagged) == value
    if plain_type is str:
        assert json.dumps(tagged) == json.dumps(value)
        upper = tagged.upper()
        assert upper == value.upper() and provenance.get_tags(upper) == TAGS


# ---------------------------------------------------------------------------
# the version-id resolver is total over what the host answers
# ---------------------------------------------------------------------------

_host_answers = st.one_of(
    st.none(),
    st.text(max_size=20),
    st.integers(),
    st.floats(allow_nan=True),
    st.booleans(),
    st.lists(st.integers(), max_size=3),
    st.dictionaries(st.text(max_size=5), st.integers(), max_size=3),
    st.sampled_from(
        [
            {"error": "not tracked"},
            ["ver-1"],
            RuntimeError("host unavailable"),
            KeyError("prov_resolve_path"),
        ]
    ),
)


@given(answer=_host_answers)
@example(answer={"error": "not tracked"})
def test_whatever_the_host_answers_a_tracked_read_still_returns(
    tmp_path_factory, answer
):
    """Whatever `prov_resolve_path` answers -- a string, nothing, a metadata dict,
    a list, a number, or a raise -- a read through the provenance wrappers
    returns the read's value, and a non-empty string answer is the only one
    that tags it.

    Generalises: 7cd00ce68.
    """
    root = tmp_path_factory.mktemp("prov-answer")
    target = root / "data.txt"
    target.write_text("payload", encoding="utf-8")
    with _clean_tags(), _host_answering(answer):
        version = provenance._resolve_version(str(target))
        assert version is None or isinstance(version, str)

        value = provenance._prov_wrap_reader(lambda path: ["payload"])(str(target))
        assert value == ["payload"]
        handle = provenance._prov_open(str(target), "r", encoding="utf-8")
        try:
            assert handle.read() == "payload"
        finally:
            handle.close()

        expected = (
            frozenset({answer}) if isinstance(answer, str) and answer else frozenset()
        )
        assert provenance.get_tags(value) == expected


# ---------------------------------------------------------------------------
# a written file's logical name stays inside the execution root
# ---------------------------------------------------------------------------

_segments = st.lists(
    st.sampled_from(["..", ".", "data", "out", "x.csv", "", "a b", "é"]),
    min_size=1,
    max_size=6,
)


@given(segments=_segments, absolute=st.booleans())
@example(segments=["..", "x.csv"], absolute=False)
@example(segments=["."], absolute=False)
def test_a_files_logical_name_stays_inside_the_execution_root(
    tmp_path_factory, segments, absolute
):
    """Every path a Cell writes resolves to an absolute identity and a logical
    name relative to the kernel's execution root: the name is never absolute,
    never climbs out with `..`, and is never `.` -- a file outside the root is
    named by its basename.

    Generalises: a903e1b1a.
    """
    root = tmp_path_factory.mktemp("exec-root")
    (root / "data").mkdir(exist_ok=True)
    raw = os.path.join(*segments)
    if absolute:
        raw = os.path.join(str(root), raw)
    previous_root = provenance._execution_root[0]
    previous_cwd = os.getcwd()
    provenance._execution_root[0] = str(root)
    os.chdir(root)
    try:
        location = provenance._canonical_path(raw)
    finally:
        os.chdir(previous_cwd)
        provenance._execution_root[0] = previous_root
    if location is None:
        return
    identity, name = location
    assert os.path.isabs(identity)
    assert identity == os.path.realpath(os.path.join(str(root), raw))
    assert name and not os.path.isabs(name)
    parts = name.split(os.sep)
    assert ".." not in parts and name != ".", name


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
