"""Property tests for the host-call audit row and the text Store writers keep.

| bug class | property | fixes |
|---|---|---|
| an audit write raised on a value it could not encode and lost the row | `test_every_host_call_leaves_one_audit_row_that_reads_back` | 1e10083ee, a7284d253 |
| a `host.judge` preview kept caller text, or redaction was not a fixed point | `test_a_judge_preview_keeps_no_caller_text_and_is_a_fixed_point` | 4469ff16a, aa4267a62, 24b36e8b6, d10c9f882 |
| a lone surrogate from a call reaches a Store writer that cannot encode it | `test_store_writers_keep_any_text_a_call_carries` (strict xfail, open) | 1e10083ee |
"""

from __future__ import annotations

import json
import sqlite3
import tempfile
from pathlib import Path

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from openai4s.judgment import registry
from openai4s.storage import metadata
from openai4s.store import Store

#: Text as a model's JSON can hand it over: any code point, a lone
#: surrogate (half an emoji) included.
_any_text = st.text(
    alphabet=st.characters(codec=None, exclude_categories=()), max_size=12
)

_json_leaf = st.one_of(
    st.none(), st.booleans(), st.integers(), _any_text, st.floats(allow_nan=False)
)
_json = st.recursive(
    _json_leaf,
    lambda inner: st.one_of(
        st.lists(inner, max_size=3),
        st.dictionaries(_any_text, inner, max_size=3),
    ),
    max_leaves=12,
)


def _nest(depth: int) -> list:
    value: list = []
    for _ in range(depth):
        value = [value]
    return value


def _store(tmp: str) -> Store:
    return Store(Path(tmp) / "openai4s.db")


def _rows(store: Store) -> list[sqlite3.Row]:
    with store._lock:
        return store._conn.execute(
            "SELECT method,args_preview,result_preview,result_digest FROM host_call_log"
        ).fetchall()


@given(
    args=st.lists(_json, max_size=3),
    result=_json,
    deep=st.sampled_from([None, "args", "result"]),
)
@example(args=["\ud83d"], result=None, deep=None)
@example(args=[], result=None, deep="args")
@example(args=[], result=None, deep="result")
def test_every_host_call_leaves_one_audit_row_that_reads_back(args, result, deep):
    """A host call's audit write never raises and leaves exactly one row; a
    preview that fits reads back as the arguments that were sent.

    Generalises: 1e10083ee, a7284d253.
    """

    if deep == "args":
        args = [_nest(200_000)]
    elif deep == "result":
        result = _nest(200_000)
    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.log_host_call(method="mcp_prompt_get", args=args, ok=True, result=result)
        (row,) = _rows(store)
        preview = row["args_preview"]
        if deep == "args":
            assert preview == "<unserializable>"
        elif len(preview) < 500:
            assert json.loads(preview) == args
        json.loads(row["result_preview"])
        store.close()


_registered = st.sampled_from([registry.PROBE_TEMPLATE_ID])
_secretish = st.text(alphabet="abcXYZ019-_:. \"'{}[],", min_size=1, max_size=10)


@st.composite
def _judge_args(draw):
    spec: dict = {}
    if draw(st.booleans()):
        spec["template"] = draw(st.one_of(_registered, _secretish, _json))
    spec["state"] = draw(st.one_of(_secretish, _json))
    if draw(st.booleans()):
        spec["params"] = draw(st.one_of(_secretish, _json))
    if draw(st.booleans()):
        spec[draw(_secretish)] = draw(_secretish)
    return draw(st.sampled_from([[spec], [spec, spec], spec, []]))


@st.composite
def _stored_preview(draw):
    """What a v32 row (or a hand-made one) may hold in args_preview."""

    marker = st.sampled_from(
        [
            metadata.REDACTED_JUDGE_STATE,
            metadata.REDACTED_JUDGE_PARAMS,
            "<unknown template>",
            "<invalid template>",
        ]
    )
    item = draw(
        st.dictionaries(
            st.sampled_from(["template", "state", "params", "other"]),
            st.one_of(marker, _registered, _secretish),
            max_size=4,
        )
    )
    keys = draw(st.permutations(sorted(item)))
    separators = draw(st.sampled_from([(", ", ": "), (",", ":")]))
    text = json.dumps([{k: item[k] for k in keys}], separators=separators)
    if draw(st.booleans()):
        # A duplicated key that hides a raw value behind a marker.
        text = (
            text.replace('"state"', '"state": "RAW-STATE", "state"', 1)
            if '"state"' in text
            else text
        )
    if draw(st.booleans()):
        text = text[: draw(st.integers(0, len(text)))]
    return text


def _is_projection(text: str) -> bool:
    return metadata._is_projected_judge_preview(text)


_FIXED = (
    '"template"',
    '"state"',
    '"params"',
    f'"{metadata.REDACTED_JUDGE_STATE}"',
    f'"{metadata.REDACTED_JUDGE_PARAMS}"',
    '"<unknown template>"',
    '"<invalid template>"',
    f'"{registry.PROBE_TEMPLATE_ID}"',
)


def _caller_text(text: str) -> str:
    """What is left of a preview once its fixed words and punctuation go."""

    for word in _FIXED:
        text = text.replace(word, "")
    return text.strip("[]{}:, ")


@given(args=_judge_args(), stored=_stored_preview())
@example(
    args=[{"template": "x", "state": "MRN-1", "params": {"k": 1}}],
    stored='[{"state": "<redacted judge state>", "template": "MRN-1"}]',
)
@example(
    args=[{"state": "MRN-1"}],
    stored='[{"state": "RAW", "state": "<redacted judge state>"}]',
)
def test_a_judge_preview_keeps_no_caller_text_and_is_a_fixed_point(args, stored):
    """A `host.judge` audit preview, written new or rewritten from a stored
    row, is exactly the projection's own text (a registered template id and
    fixed markers, nothing the caller wrote), and rewriting it again changes
    nothing.

    Generalises: 4469ff16a, aa4267a62, 24b36e8b6, d10c9f882.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.log_host_call(method="judge", args=args, ok=True)
        (row,) = _rows(store)
        written = row["args_preview"]
        store.close()
    assert written == metadata._bounded_audit_json(metadata.judge_audit_args(args))
    rewritten = metadata.redact_stored_judge_args_preview(stored)
    for text in (written, rewritten):
        assert _is_projection(text), text
        assert metadata.redact_stored_judge_args_preview(text) == text
        assert _caller_text(text) == "", text


#: Store writers whose text comes from a model's call: (name, call).
_WRITERS = {
    "add_step.title": lambda s, r, t: s.add_step(
        step_id="s-1", frame_id=r, kind="tool", title=t
    ),
    "add_message.content": lambda s, r, t: s.add_message(
        root_frame_id=r, role="assistant", content=t
    ),
    "log_cell.stdout": lambda s, r, t: s.log_cell(
        frame_id=r, root_frame_id=r, project_id="p", code="x = 1", result={"stdout": t}
    ),
    "create_plan.title": lambda s, r, t: s.create_plan(
        frame_id=r,
        project_id="p",
        title=t,
        rationale="why",
        confidence="high",
        steps=[{"title": "load"}],
    ),
    "add_memory.content": lambda s, r, t: s.add_memory(
        content=t + " fact", project_id="p", source="auto", status="pending"
    ),
}


@pytest.mark.xfail(
    strict=True,
    reason="open: only host_call_log escapes a lone surrogate (R9-LOG-1); "
    "every other writer of call text raises UnicodeEncodeError",
)
@given(writer=st.sampled_from(sorted(_WRITERS)), text=_any_text)
@example(writer="add_step.title", text="half \ud83d")
def test_store_writers_keep_any_text_a_call_carries(writer, text):
    """Every Store writer of text a call carries stores any Python string --
    a lone surrogate from a model's JSON included -- as the audit row does,
    rather than raising out of the call that wrote it.

    Generalises: 1e10083ee.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = _store(tmp)
        store.create_project(project_id="p", name="P")
        root = store.new_frame(project_id="p")
        try:
            _WRITERS[writer](store, root, text)
        except UnicodeEncodeError as error:
            # Reported by reason and position only: the character itself
            # cannot cross an xdist worker's channel.
            raise AssertionError(f"{writer}: {error.reason} at {error.start}") from None
        finally:
            store.close()
