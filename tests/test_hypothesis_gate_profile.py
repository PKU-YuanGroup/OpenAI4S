"""The gate profile's examples are a function of the test alone.

Hypothesis mixes two things into what a strategy draws: its own random
choices, which the ``gate`` profile fixes with ``derandomize=True``, and
literals it collects from every local module the process has imported so
far. The second pool grows with whatever test files an xdist worker happened
to run first and with every literal anyone adds to the code base, so with it
a property could be green in one CI job and red in the next, or turn red
after an unrelated edit. ``tests/conftest.py`` keeps that pool empty under
the gate profile; these tests hold it to that.

The ``explore`` profile keeps the pool (it is there to search wider), so the
tests skip under it.
"""

from __future__ import annotations

import importlib
import os

import pytest
from hypothesis import given
from hypothesis import strategies as st

pytestmark = pytest.mark.skipif(
    os.environ.get("OPENAI4S_HYPOTHESIS_PROFILE", "gate") != "gate",
    reason="only the gate profile promises examples that do not move",
)

#: Enough string draws that some would come from the literal pool: Hypothesis
#: tries a literal on about one draw in twenty.
_TEXTS = st.lists(st.text(), min_size=4, max_size=8)


def _examples() -> list[list[str]]:
    seen: list[list[str]] = []

    @given(_TEXTS)
    def collect(value: list[str]) -> None:
        seen.append(value)

    collect()
    return seen


def test_examples_do_not_move_when_another_local_module_is_imported(
    tmp_path, monkeypatch
):
    before = _examples()

    literals = [f"gate-probe-literal-{index}" for index in range(400)]
    (tmp_path / "gate_probe_literals.py").write_text(
        f"NAMES = {literals!r}\nNUMBERS = {list(range(7_000_000, 7_000_400))!r}\n",
        encoding="utf-8",
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    importlib.import_module("gate_probe_literals")

    after = _examples()

    assert len(before) == len(after) > 0
    # Compared by repr: text may hold characters a failure report cannot carry.
    assert [repr(value) for value in before] == [repr(value) for value in after]
    drawn = {text for value in after for text in value}
    assert drawn.isdisjoint(literals)


def test_two_runs_of_one_property_draw_the_same_examples():
    assert [repr(value) for value in _examples()] == [
        repr(value) for value in _examples()
    ]


def test_the_literal_pool_is_empty_under_the_gate_profile():
    """The hook is private to Hypothesis: if an upgrade renames it, conftest
    raises at import and this says what the gate would lose."""

    from hypothesis.internal.conjecture import providers

    pool = providers._get_local_constants()
    assert not pool.integers and not pool.floats
    assert not pool.bytes and not pool.strings
