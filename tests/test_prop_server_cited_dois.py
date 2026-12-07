"""Property tests for the wrap-up step that holds an answer to the DOIs it cites.

| Bug class | Property | Fixes |
| --- | --- | --- |
| A cited DOI was held as unchecked, or let through, by how the answer wrote it | ``test_a_cited_doi_is_held_exactly_when_no_check_was_given_it`` | 0d743a297, b2f13f4b6 |
| A run's completion was sent back more than once | ``test_a_run_sends_its_completion_back_at_most_once`` | e041c9010 |
"""

from __future__ import annotations

from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from openai4s.server import pipeline_wrapup
from openai4s.server.cited_dois import CitedDoiWrapup, cited_dois, unchecked

_REGISTRANTS = st.sampled_from(["1038", "1101", "1016", "1371", "12345", "1093"])
_SUFFIX = st.from_regex(
    r"[A-Za-z][A-Za-z0-9]{0,5}(\.[A-Za-z0-9]{1,6}){0,3}(-[0-9]{1,3})?", fullmatch=True
)


@st.composite
def _dois(draw: st.DrawFn) -> list[str]:
    """Distinct DOIs, none the start of another (so each citation reads as one)."""

    dois: list[str] = []
    for _ in range(draw(st.integers(1, 4))):
        doi = f"10.{draw(_REGISTRANTS)}/{draw(_SUFFIX)}"
        low = doi.lower()
        if not any(
            low.startswith(o.lower()) or o.lower().startswith(low) for o in dois
        ):
            dois.append(doi)
    return dois


#: How prose and Markdown write a DOI, ``{d}`` the DOI: bare with sentence
#: punctuation, in brackets, code or emphasis marks, a table cell, a doi.org
#: link, and a landing page's link with its version, format or view.
_FORMS = (
    "{d}",
    "See {d}.",
    "doi:{d};",
    "({d})",
    "({d}).",
    "[{d}]",
    "`{d}`",
    "**{d}**",
    "| {d} |",
    "{d}。",
    "[paper](https://doi.org/{d})",
    "<https://doi.org/{d}>",
    "https://www.biorxiv.org/content/{d}v2",
    "https://www.biorxiv.org/content/{d}v3.full.pdf",
    "https://doi.org/{d}/full",
    "https://doi.org/{d}/abstract",
)


@given(_dois(), st.data())
def test_a_cited_doi_is_held_exactly_when_no_check_was_given_it(
    dois: list[str], data: st.DataObject
) -> None:
    """An answer's cited DOI is held as unchecked exactly when no
    ``verify_dois`` call was given it, however the answer writes it: bare,
    punctuated, bracketed, marked up, linked, or linked through its landing
    page with a version, format or view after it, in any letter case.

    Generalises: 0d743a297, b2f13f4b6
    """
    checked = {d.lower() for d in dois if data.draw(st.booleans())}
    citations = [
        data.draw(st.sampled_from(_FORMS)).format(
            d=data.draw(st.sampled_from([d, d.upper(), d.lower()]))
        )
        for d in dois
        for _ in range(data.draw(st.integers(1, 2)))
    ]
    answer = {
        "summary": data.draw(st.sampled_from([" ", "\n", "; "])).join(citations),
        "references": citations[::-1],
    }

    held = unchecked(cited_dois(answer), checked)

    def which(cited: str) -> str:
        low = cited.lower()
        return next(d for d in dois if low == d.lower() or low.startswith(d.lower()))

    assert {which(c) for c in held} == {d for d in dois if d.lower() not in checked}


class _Steps:
    """A session whose finished ``verify_dois`` steps were given ``checked``."""

    def __init__(self, checked: list[str]) -> None:
        self.checked = checked

    def list_session_frames(self, root_frame_id: str) -> list[dict[str, Any]]:
        return [{"frame_id": root_frame_id}]

    def list_steps(
        self, frame_id: str, *, start: int, limit: int
    ) -> list[dict[str, Any]]:
        if start:
            return []
        return [
            {
                "kind": "search",
                "status": "done",
                "input": {"dois": self.checked},
                "output": {},
            }
        ]


def _pipeline_step(payload: Any, metadata: dict[str, Any]) -> str | None:
    """The wrap-up steps inside the DOI step: each holds once, by its own flag."""

    if payload.get("needs_pipeline") and not metadata.get(pipeline_wrapup.NUDGED_KEY):
        metadata[pipeline_wrapup.NUDGED_KEY] = True
        return (
            "[Completion not accepted yet: wrap-up step, asked once] write a pipeline"
        )
    return None


@given(
    st.lists(
        st.fixed_dictionaries(
            {
                "needs_pipeline": st.booleans(),
                "summary": st.sampled_from(
                    ["Done.", "See 10.1038/checked1.", "See 10.1038/never2."]
                ),
            }
        ),
        min_size=1,
        max_size=5,
    )
)
def test_a_run_sends_its_completion_back_at_most_once(
    completions: list[dict[str, Any]],
) -> None:
    """Over a run's completions, the wrap-up steps together send back at most
    one -- whichever step holds it -- and every completion after it is
    accepted, as the reminder promised.

    Generalises: e041c9010
    """
    step = CitedDoiWrapup(
        store=_Steps(["10.1038/checked1"]), root_frame_id="root", inner=_pipeline_step
    )
    metadata: dict[str, Any] = {}

    held = [step.check(payload, metadata) is not None for payload in completions]

    assert sum(held) <= 1
    first_holder = next(
        (
            i
            for i, payload in enumerate(completions)
            if payload["needs_pipeline"] or "never2" in payload["summary"]
        ),
        None,
    )
    assert held == [i == first_holder for i in range(len(completions))]
