"""Property tests for memory search in the Store.

| bug class | property | fixes |
|---|---|---|
| a search missed a memory written in the other spelling of its word | `test_memory_search_joins_spellings_both_ways_and_only_those` | 54af608e7 |
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from openai4s.store import Store

#: British and American spellings of one word, by the rule each pair needs.
_PAIRS = (
    ("normalise", "normalize"),
    ("normalisation", "normalization"),
    ("optimised", "optimized"),
    ("visualising", "visualizing"),
    ("analyse", "analyze"),
    ("catalysed", "catalyzed"),
    ("colour", "color"),
    ("flavours", "flavors"),
    ("behaviour", "behavior"),
    ("quantification", "quantify"),
    ("purification", "purify"),
    ("copies", "copy"),
)
#: Short words the spelling rules must keep apart.
_APART = (("four", "for"), ("scour", "score"), ("hour", "hor"), ("ties", "tys"))
_POOL = tuple(word for pair in _PAIRS + _APART for word in pair) + (
    "normal",
    "analysis",
    "colours",
    "quantified",
)


@given(
    pairs=st.lists(st.sampled_from(_PAIRS), min_size=1, max_size=3, unique=True),
    apart=st.sampled_from(_APART),
    left=st.sampled_from(_POOL),
    right=st.sampled_from(_POOL),
)
def test_memory_search_joins_spellings_both_ways_and_only_those(
    pairs, apart, left, right
):
    """A memory is found by the other spelling of a word it holds, in either
    direction; finding is symmetric between any two words; and short words the
    spelling rules keep apart are not joined.

    Generalises: 54af608e7.
    """

    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "openai4s.db")
        store.create_project(project_id="p", name="P")

        def remember(word: str) -> str:
            return store.add_memory(content=f"keep {word}", project_id="p")["memory_id"]

        def found(memory_id: str, query: str) -> bool:
            hits = store.search_memories("p", query, limit=20)
            return memory_id in {hit["memory_id"] for hit in hits}

        for british, american in pairs:
            british_id, american_id = remember(british), remember(american)
            assert found(british_id, american) and found(american_id, british)
            assert found(british_id, british) and found(american_id, american)
        left_id, right_id = remember(left), remember(right)
        assert found(left_id, right) == found(right_id, left)
        far_id, near_id = remember(apart[0]), remember(apart[1])
        assert not found(far_id, apart[1]) and not found(near_id, apart[0])
        store.close()
