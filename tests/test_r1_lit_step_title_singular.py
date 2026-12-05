"""R1-LIT-9: the DOI and document step cards count one in the singular.

The step card of a one-DOI ``verify_dois`` call read "Checking 1 DOIs" and a
one-paper ``web_fetch_many`` call "Reading 1 documents" (found by lane UIC).
The Chinese UI translates these titles by pattern
(``frontend/src/features/send/step-title.ts``), so its patterns accept the
singular too; its Vitest case covers that side.
"""

from __future__ import annotations

import pytest

from openai4s.host_dispatch import step_view


@pytest.mark.parametrize(
    "method, args, title",
    [
        ("verify_dois", {"dois": ["10.1038/nature14539"]}, "Checking 1 DOI"),
        ("verify_dois", {"dois": ["10.1/a", "10.1/b"]}, "Checking 2 DOIs"),
        ("web_fetch_many", {"dois": ["10.1038/nature14539"]}, "Reading 1 document"),
        ("web_fetch_many", {"urls": ["https://example.org/"]}, "Reading 1 document"),
        (
            "web_fetch_many",
            {"dois": ["10.1/a"], "urls": ["https://example.org/"]},
            "Reading 2 documents",
        ),
    ],
)
def test_the_step_title_counts_in_the_singular_and_the_plural(method, args, title):
    view = step_view(method, [args])
    assert view is not None
    assert view[1] == title
