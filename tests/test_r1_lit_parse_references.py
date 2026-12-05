"""R1-LIT-18: a pasted reference list is checked in one call.

`verify_dois` compares a reference's title, first author and year with the
DOI's record (R1-LIT-16/17), but a scientist has a bibliography, not dicts,
and the literature skill had only `extract_dois`, which keeps the DOIs and
drops everything the comparison needs. `lr.parse_references(text)` reads
each entry into `{doi, title?, first_author?, year?, raw}`; a field it
cannot read with confidence is left out, so the check says "not compared"
for it instead of a false mismatch.
"""

from __future__ import annotations

import copy
import importlib.util
import urllib.parse
from pathlib import Path

import pytest

from openai4s.host.literature import verify_dois as host_verify_dois
from tests.literature_recorded import CROSSREF_BATCH, DOI_ORG_HEAD, not_found

pytestmark = pytest.mark.stubbed_backend

_KERNEL = Path(__file__).resolve().parents[1] / "skills/literature-review/kernel.py"


@pytest.fixture(scope="module")
def lr():
    spec = importlib.util.spec_from_file_location("lr_r1_lit_18", _KERNEL)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


VANCOUVER = """References
1. LeCun Y, Bengio Y, Hinton G. Deep learning. Nature. 2015;521(7553):436-44. doi:10.1038/nature14539
2. Wakefield AJ, Murch SH, Anthony A, et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. Lancet. 1998;351(9103):637-641. doi:10.1016/S0140-
6736(97)11096-0
3. Schmidhuber J. Deep learning in neural networks: an overview. Neural Netw. 2015;61:85-117. doi:10.1016/j.neunet.2014.09.003
4. The ENCODE Project Consortium. An integrated encyclopedia of DNA elements in the human genome. Nature. 2012;489(7414):57-74. doi:10.1038/nature11247
5. Watson JD, Crick FH. Molecular structure of nucleic acids; a structure for deoxyribose nucleic acid. Nature. 1953 Apr 25;171(4356):737-8. doi: 10.1038/171737a0.
6. Gordon DE, Jang GM, Bouhaddou M, et al. A SARS-CoV-2 protein interaction map reveals targets for drug repurposing. Nature. 2020;583(7816):459-468. doi:10.1038/s41586-020-2286-9. Preprint: bioRxiv. doi:10.1101/2020.03.22.002386
7. Taniguchi Y, Choi PJ, Li GW, et al. Quantifying E. coli proteome and transcriptome with single-molecule sensitivity in single cells. Science. 2010;329(5991):533-538. doi:10.1126/science.1188308
"""

APA = """LeCun, Y., Bengio, Y., & Hinton, G. (2015). Deep learning. Nature, 521(7553), 436–444. https://doi.org/10.1038/nature14539

Wakefield, A. J., Murch, S. H., Anthony, A., Linnell, J., Casson, D. M., Malik, M., Berelowitz, M., Dhillon, A. P., Thomson, M. A., Harvey, P., Valentine, A., Davies, S. E., & Walker-Smith, J. A. (1998). RETRACTED: Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. The Lancet, 351(9103), 637–641.
https://doi.org/10.1016/S0140-6736(97)11096-0

Ioannidis, J. P. A. (2005). Why most published research findings are false. PLOS Medicine, 2(8), e124. https://doi.org/10.1371/journal.pmed.0020124

Gordon, D. E., Jang, G. M., Bouhaddou, M., Xu, J., Obernier, K., O'Meara, M. J., Guo, J. Z., Swaney, D. L., Tummino, T. A., Huettenhain, R., et al. (2020). A SARS-CoV-2-human protein-protein interaction map reveals drug targets and potential drug-repurposing. bioRxiv. https://doi.org/10.1101/2020.03.22.002386 (published as https://doi.org/10.1038/s41586-020-2286-9)
"""

NATURE = """LeCun, Y., Bengio, Y. & Hinton, G. Deep learning. Nature 521, 436–444 (2015).
Silver, D. et al. Mastering the game of Go with deep neural networks and tree search. Nature 529, 484–489 (2016).
The ENCODE Project Consortium. An integrated encyclopedia of DNA elements in the human genome. Nature 489, 57–74 (2012). https://doi.org/10.1038/
nature11247
"""

IEEE = """[1] Y. LeCun, Y. Bengio, and G. Hinton, “Deep learning,” Nature, vol. 521, no. 7553, pp. 436–444, 2015, doi: 10.1038/nature14539.
[2] D. Silver et al., “Mastering the game of Go without human knowledge,” Nature, vol. 550, pp. 354–359, 2017, doi: 10.1038/nature24270.
"""

BIBTEX = """@article{lecun2015deep,
  title = {Deep learning},
  author = {LeCun, Yann and Bengio, Yoshua and Hinton, Geoffrey},
  journal = {Nature},
  year = {2015},
  doi = {10.1038/nature14539}
}
@article{encode2012,
  title = {An integrated encyclopedia of {DNA} elements in the human genome},
  author = {{The ENCODE Project Consortium}},
  year = 2012,
  doi = {10.1038/nature11247}
}
"""

LECUN = {"title": "Deep learning", "year": 2015}
ENCODE = {
    "title": "An integrated encyclopedia of DNA elements in the human genome",
    "first_author": "The ENCODE Project Consortium",
    "year": 2012,
}
WAKEFIELD_TITLE = (
    "Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive "
    "developmental disorder in children"
)


def _fields(entry: dict) -> dict:
    return {key: value for key, value in entry.items() if key != "raw"}


@pytest.mark.parametrize(
    "text, expected",
    [
        (
            VANCOUVER,
            [
                {"doi": "10.1038/nature14539", "first_author": "LeCun Y", **LECUN},
                {
                    # The DOI was broken at a line end ("S0140-" / "6736(97)...").
                    "doi": "10.1016/S0140-6736(97)11096-0",
                    "title": WAKEFIELD_TITLE,
                    "first_author": "Wakefield AJ",  # "..., et al."
                    "year": 1998,
                },
                {
                    "doi": "10.1016/j.neunet.2014.09.003",
                    "title": "Deep learning in neural networks: an overview",
                    "first_author": "Schmidhuber J",
                    "year": 2015,
                },
                {"doi": "10.1038/nature11247", **ENCODE},
                {
                    "doi": "10.1038/171737a0",
                    "title": "Molecular structure of nucleic acids; a structure "
                    "for deoxyribose nucleic acid",
                    "first_author": "Watson JD",
                    "year": 1953,  # "1953 Apr 25;"
                },
                {
                    # A journal version and its preprint: both kept.
                    "doi": "10.1038/s41586-020-2286-9",
                    "other_dois": ["10.1101/2020.03.22.002386"],
                    "title": "A SARS-CoV-2 protein interaction map reveals "
                    "targets for drug repurposing",
                    "first_author": "Gordon DE",
                    "year": 2020,
                },
                {
                    # "E." inside a title does not end it.
                    "doi": "10.1126/science.1188308",
                    "title": "Quantifying E. coli proteome and transcriptome with "
                    "single-molecule sensitivity in single cells",
                    "first_author": "Taniguchi Y",
                    "year": 2010,
                },
            ],
        ),
        (
            APA,
            [
                {"doi": "10.1038/nature14539", "first_author": "LeCun, Y.", **LECUN},
                {
                    "doi": "10.1016/S0140-6736(97)11096-0",
                    "title": f"RETRACTED: {WAKEFIELD_TITLE}",
                    "first_author": "Wakefield, A. J.",
                    "year": 1998,
                },
                {
                    "doi": "10.1371/journal.pmed.0020124",
                    "title": "Why most published research findings are false",
                    "first_author": "Ioannidis, J. P. A.",
                    "year": 2005,
                },
                {
                    # The preprint first, as written; its journal version kept.
                    "doi": "10.1101/2020.03.22.002386",
                    "other_dois": ["10.1038/s41586-020-2286-9"],
                    # The title ends before a journal written in lower case.
                    "title": "A SARS-CoV-2-human protein-protein interaction map "
                    "reveals drug targets and potential drug-repurposing",
                    "first_author": "Gordon, D. E.",
                    "year": 2020,
                },
            ],
        ),
        (
            NATURE,
            [
                # No DOI in the entry: returned, with doi "", to be seen.
                {"doi": "", "first_author": "LeCun, Y.", **LECUN},
                {
                    "doi": "",
                    "title": "Mastering the game of Go with deep neural networks "
                    "and tree search",
                    "first_author": "Silver, D.",
                    "year": 2016,
                },
                {"doi": "10.1038/nature11247", **ENCODE},
            ],
        ),
        (
            IEEE,
            [
                {"doi": "10.1038/nature14539", "first_author": "Y. LeCun", **LECUN},
                {
                    "doi": "10.1038/nature24270",
                    "title": "Mastering the game of Go without human knowledge",
                    "first_author": "D. Silver",
                    "year": 2017,
                },
            ],
        ),
        (
            BIBTEX,
            [
                {"doi": "10.1038/nature14539", "first_author": "LeCun, Yann", **LECUN},
                {"doi": "10.1038/nature11247", **ENCODE},
            ],
        ),
    ],
    ids=["vancouver", "apa", "nature", "ieee", "bibtex"],
)
def test_each_style_is_read_entry_by_entry(lr, text, expected):
    entries = lr.parse_references(text)
    assert [_fields(entry) for entry in entries] == expected
    for entry in entries:
        assert entry["raw"] and entry["raw"] in text.replace("\r", "")


@pytest.mark.parametrize(
    "text, left_out",
    [
        # No author in front: the first segment is a title, not a name.
        ("Deep learning. Nature 521, 436–444 (2015).", {"first_author"}),
        # A straight-quoted title can hold an apostrophe: not read.
        (
            "Silver, D. et al. (2016) 'Mastering the game of Go with deep "
            "neural networks and tree search', Nature, 529(7587), pp. 484–489.",
            {"title"},
        ),
        # No title written: what follows the authors ends the entry.
        ("LeCun, Y., Bengio, Y. & Hinton, G. Nature 521, 436–444 (2015).", {"title"}),
        # No title written: what follows the authors is the journal and year.
        (
            "LeCun Y, Bengio Y, Hinton G. Nature. 2015;521(7553):436-44. "
            "doi:10.1038/nature14539",
            {"title"},
        ),
        # Two years and no structure that says which is the publication's.
        (
            "Report on influenza seasons 2009 and 2010, Geneva.",
            {"first_author", "title", "year"},
        ),
    ],
)
def test_what_cannot_be_read_with_confidence_is_left_out(lr, text, left_out):
    (entry,) = lr.parse_references(text)
    assert not left_out & set(entry), entry


def test_an_abbreviation_before_a_capital_does_not_end_a_title(lr):
    # A constructed entry: "St." and "U.S." are followed by capitals.
    (entry,) = lr.parse_references(
        "Smith J, Jones K. Lead in tap water of St. Louis homes and U.S. Army "
        "bases. Environ Res. 2019;170:1-9."
    )
    assert entry["title"] == "Lead in tap water of St. Louis homes and U.S. Army bases"


def test_a_long_entry_without_structure_is_read_quickly(lr):
    import time

    started = time.monotonic()
    lr.parse_references("Smith J, " * 400 + "x")
    lr.parse_references("LeCun, Y., " * 300 + "(2015). x")
    assert time.monotonic() - started < 2


def _host(fetch_calls: list[str]):
    def fetch(url: str, **options):
        fetch_calls.append(url)
        if options.get("method") == "HEAD":
            doi = url.removeprefix("https://doi.org/").replace("%28", "(")
            doi = doi.replace("%29", ")")
            return {
                "url": url,
                **DOI_ORG_HEAD.get(doi, {"status": 302, "location": ""}),
            }
        if url.startswith("https://api.crossref.org/works?filter="):
            return {"url": url, "json": copy.deepcopy(CROSSREF_BATCH)}
        if url.startswith("https://api.datacite.org/dois/"):
            raise not_found(url)  # DataCite holds none of these DOIs
        raise AssertionError(f"unexpected request {url}")

    class _Host:
        def __init__(self) -> None:
            self.asked: list[list] = []

        def verify_dois(self, dois):
            self.asked.append(list(dois))
            return host_verify_dois(dois, fetch=fetch)

    return _Host()


CHECKED = """1. LeCun Y, Bengio Y, Hinton G. Deep learning. Nature. 2015;521(7553):436-44. doi:10.1038/nature14539
2. Wakefield AJ, Murch SH, Anthony A, et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. Lancet. 1998;351(9103):637-41. doi:10.1016/S0140-6736(97)11096-0
3. Wakefield AJ, Murch SH, Anthony A, et al. Ileal-lymphoid-nodular hyperplasia, non-specific colitis, and pervasive developmental disorder in children. Lancet. 1998;351(9103):637-41. doi:10.1016/S0140-6736(10)60175-4
4. Smith J, Doe A. A study that was never published. J Imaginary Res. 2021;1:1-10. doi:10.9999/made.up.doi.12345
5. LeCun Y, Bengio Y, Hinton G. Deep learning. Nature. 2015;521(7553):436-44.
"""


def test_a_pasted_list_is_checked_end_to_end_by_the_skill(lr):
    calls: list[str] = []
    host = _host(calls)
    lr.lr_sdk = lambda: host
    out = lr.verify_dois(lr.parse_references(CHECKED))

    assert len(host.asked) == 1  # one built-in call for the list
    hosts = [(urllib.parse.urlsplit(url).hostname, url) for url in calls]
    assert sum(name == "api.crossref.org" for name, _url in hosts) == 1
    # Only the DOI Crossref did not return goes on to DataCite, then doi.org.
    made_up = "10.9999/made.up.doi.12345"
    assert [url for name, url in hosts if name == "api.datacite.org"] == [
        "https://api.datacite.org/dois/" + made_up
    ]
    # What reaches the Host is the compared keys, not each entry's raw text.
    assert all(
        set(item) <= {"doi", "title", "first_author", "year"} for item in host.asked[0]
    )

    lecun = out["10.1038/nature14539"]
    assert lecun["ok"] is True and lecun["citation"] == "matches"
    wakefield = out["10.1016/S0140-6736(97)11096-0"]
    assert wakefield["citation"] == "matches" and wakefield["retracted"] is True
    # The retraction notice's DOI cited for the paper: another author and year.
    notice = out["10.1016/S0140-6736(10)60175-4"]
    assert notice["citation"] == "mismatch" and notice["notice"] == "retraction"
    assert [m["field"] for m in notice["citation_mismatch"]] == ["first_author", "year"]
    assert out["10.9999/made.up.doi.12345"]["ok"] is False
    assert out[""]["ok"] is None  # the entry with no DOI, not checked


def test_the_host_check_keeps_one_row_per_entry_in_order(lr):
    references = lr.parse_references(CHECKED)
    result = _host([]).verify_dois(
        [
            {k: r[k] for k in ("doi", "title", "first_author", "year") if k in r}
            for r in references
        ]
    )
    assert [row.get("citation") for row in result["results"]] == [
        "matches",
        "matches",
        "mismatch",
        "not compared",  # no Crossref record: registered nowhere, nothing to compare
        "not compared",  # no DOI
    ]
    assert result["mismatched"] == 1
    # The made-up DOI took the real path: DataCite's 404, then doi.org's.
    made_up = result["results"][3]
    assert made_up["registered"] is False and "datacite_error" not in made_up
