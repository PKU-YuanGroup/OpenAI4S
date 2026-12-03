"""R3-CMP-5: a checked DOI linked through its landing page is not held as unchecked.

R2-11 holds a completion that cites a DOI no ``verify_dois`` call was given.
It reads the DOI out of the answer's text up to a character a DOI cannot be
told from in prose. A landing-page link carries more than the DOI after it:
bioRxiv's ``https://www.biorxiv.org/content/10.1101/2020.03.22.002386v1``
(the page's version, and ``.full.pdf`` for the PDF), Wiley's
``.../doi/10.1002/anie.202000001/full``. So an answer whose every DOI had
been checked was held, named "10.1101/2020.03.22.002386v1" as unchecked, and
asked the model to verify or drop it -- a DOI that, with the version on it,
is not the one the preprint server registered.
"""

from __future__ import annotations

import pytest

from openai4s.config import Config
from openai4s.server import cited_dois
from openai4s.store import get_store

_CHECKED = ["10.1101/2020.03.22.002386", "10.1002/anie.202000001"]


@pytest.mark.parametrize(
    "link",
    [
        "https://www.biorxiv.org/content/10.1101/2020.03.22.002386v1",
        "https://www.biorxiv.org/content/10.1101/2020.03.22.002386v2.full.pdf",
        "https://www.medrxiv.org/content/10.1101/2020.03.22.002386v3.full",
        "https://onlinelibrary.wiley.com/doi/10.1002/anie.202000001/full",
        "https://onlinelibrary.wiley.com/doi/epdf/10.1002/anie.202000001/abstract",
    ],
)
def test_a_landing_page_of_a_checked_doi_is_that_doi(tmp_path, link):
    store = get_store(Config(data_dir=tmp_path).db_path)
    try:
        root = store.new_frame(kind="turn", status="ready")
        step_id = f"s-{root}-0"
        store.add_step(
            step_id=step_id, frame_id=root, kind="search", input={"dois": _CHECKED}
        )
        store.update_step(step_id, status="done", output={"results": []})
        wrapup = cited_dois.CitedDoiWrapup(store=store, root_frame_id=root)

        answer = {"summary": f"See [the paper]({link}).", "completion_bullets": ["X"]}

        assert wrapup.check(answer, {}) is None
    finally:
        store.close()


@pytest.mark.parametrize(
    "cited",
    [
        # Another DOI that only starts like a checked one stays unchecked:
        "10.1101/2020.03.22.002386.g001",  # a figure's own DOI
        "10.1101/2020.03.22.002386_13",
        "10.1101/2020.03.22.0023861",
    ],
)
def test_another_doi_that_starts_like_a_checked_one_is_still_unchecked(cited):
    assert cited_dois.unchecked([cited], {doi.lower() for doi in _CHECKED}) == [cited]
