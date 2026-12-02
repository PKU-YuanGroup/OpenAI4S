"""Responses recorded from the public literature APIs on 2026-12-02.

Read-only GET/HEAD requests, sent without any contact address. Bibliographic
metadata only (Crossref metadata is CC0); abstracts are cut to a stub. Tests
serve these through a fake fetch so they run offline (``stubbed_backend``).
"""

import urllib.error


def not_found(url: str) -> urllib.error.HTTPError:
    """What the Host fetch raises for an HTTP 404 (DataCite, Crossref by DOI).

    Found against a loopback server (R1-LIT-23): urllib's ``HTTPError`` with
    ``code`` 404, whose text reads "HTTP Error 404: Not Found".
    """

    return urllib.error.HTTPError(url, 404, "Not Found", {}, None)  # type: ignore[arg-type]


#: GET https://api.crossref.org/works/10.1016/S0140-6736(97)11096-0
CROSSREF_WORK = {
    "status": "ok",
    "message-type": "work",
    "message-version": "1.0.0",
    "message": {
        "indexed": {
            "date-parts": [[2026, 11, 29]],
            "date-time": "2026-11-29T00:26:08Z",
            "timestamp": 1795911968819,
            "version": "4.11.3",
        },
        "reference-count": 26,
        "publisher": "Elsevier BV",
        "issue": "9103",
        "license": [
            {
                "start": {
                    "date-parts": [[1998, 2, 1]],
                    "date-time": "1998-02-01T00:00:00Z",
                    "timestamp": 886291200000,
                },
                "content-version": "tdm",
                "delay-in-days": 0,
                "URL": "https://www.elsevier.com/tdm/userlicense/1.0/",
            }
        ],
        "content-domain": {"domain": [], "crossmark-restriction": False},
        "short-container-title": ["The Lancet"],
        "published-print": {"date-parts": [[1998, 2]]},
        "DOI": "10.1016/s0140-6736(97)11096-0",
        "type": "journal-article",
        "created": {
            "date-parts": [[2002, 7, 25]],
            "date-time": "2002-07-25T12:19:56Z",
            "timestamp": 1027599596000,
        },
        "page": "637-641",
        "source": "Crossref",
        "is-referenced-by-count": 2055,
        "title": [
            "RETRACTED: Ileal-lymphoid-nodular hyperplasia, "
            "non-specific colitis, and pervasive developmental disorder "
            "in children"
        ],
        "prefix": "10.1016",
        "volume": "351",
        "author": [
            {
                "given": "AJ",
                "family": "Wakefield",
                "sequence": "first",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "SH",
                "family": "Murch",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "A",
                "family": "Anthony",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "J",
                "family": "Linnell",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "DM",
                "family": "Casson",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "M",
                "family": "Malik",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "M",
                "family": "Berelowitz",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "AP",
                "family": "Dhillon",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "MA",
                "family": "Thomson",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "P",
                "family": "Harvey",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "A",
                "family": "Valentine",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "SE",
                "family": "Davies",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "JA",
                "family": "Walker-Smith",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
        ],
        "member": "78",
        "reference": [
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib1",
                "series-title": "Diagnostic and Statistical Manual of "
                "Mental Disorders (DSM-IV)",
                "year": "1994",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib2",
                "doi-asserted-by": "crossref",
                "first-page": "311",
                "DOI": "10.1016/0009-8981(82)90018-3",
                "article-title": "A sensitive micromethod for the "
                "routine estimations of methylmalonic "
                "acid in body fluids and tissues "
                "using thin-layer chromatography.",
                "volume": "118",
                "author": "Bhatt",
                "year": "1982",
                "journal-title": "Clin Chem Acta",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib3",
                "doi-asserted-by": "crossref",
                "first-page": "724",
                "DOI": "10.1136/gut.38.5.724",
                "article-title": "Pathogenesis of aphthoid ulcers in "
                "Crohn's disease: correlative "
                "findings by magnifying colonoscopy, "
                "electromicroscopy, and "
                "immunohistochemistry.",
                "volume": "38",
                "author": "Fujimura",
                "year": "1996",
                "journal-title": "Gut",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib4",
                "first-page": "146",
                "article-title": "Die Psychopathologie des " "coeliakakranken kindes.",
                "volume": "197",
                "author": "Asperger",
                "year": "1961",
                "journal-title": "Ann Paediatr",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib5",
                "doi-asserted-by": "crossref",
                "first-page": "883",
                "DOI": "10.1016/S0140-6736(72)92258-1",
                "article-title": "Alpha-1 antitrypsin, autism and " "coeliac disease.",
                "volume": "ii",
                "author": "Walker-Smith",
                "year": "1972",
                "journal-title": "Lancet",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib6",
                "doi-asserted-by": "crossref",
                "first-page": "1076",
                "DOI": "10.1111/j.1651-2227.1996.tb14220.x",
                "article-title": "Abnormal intestinal permeability in "
                "children with autism.",
                "volume": "85",
                "author": "D'Eufemia",
                "year": "1996",
                "journal-title": "Acta Paediatrica",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib7",
                "doi-asserted-by": "crossref",
                "first-page": "174",
                "DOI": "10.1016/0166-2236(79)90071-7",
                "article-title": "A neurochemical theory of autism.",
                "volume": "2",
                "author": "Panksepp",
                "year": "1979",
                "journal-title": "Trends Neurosci",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib8",
                "first-page": "627",
                "article-title": "Biologically active "
                "peptide-containing fractions in "
                "schizophrenia and childhood autism.",
                "volume": "28",
                "author": "Reichelt",
                "year": "1993",
                "journal-title": "Adv Biochem Psychopharmacol",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib9",
                "first-page": "328",
                "article-title": "Role of neuropeptides in autism and "
                "their relationships with classical "
                "neurotransmitters.",
                "volume": "3",
                "author": "Shattock",
                "year": "1991",
                "journal-title": "Brain Dysfunction",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib10",
                "unstructured": "Waring RH, Ngong JM. Sulphate "
                "metabolism in allergy induced autism: "
                "relevance to disease aetiology, "
                "conference proceedings, biological "
                "perspectives in autism, University of "
                "Durham, NAS 35–44.",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib11",
                "doi-asserted-by": "crossref",
                "first-page": "711",
                "DOI": "10.1016/0140-6736(93)90485-Y",
                "article-title": "Disruption of sulphated "
                "glycosaminoglycans in intestinal "
                "inflammation.",
                "volume": "341",
                "author": "Murch",
                "year": "1993",
                "journal-title": "Lancet",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib12",
                "doi-asserted-by": "crossref",
                "first-page": "72",
                "DOI": "10.1159/000119295",
                "article-title": "Elevated serotonin levels in autism: "
                "association with the major "
                "histocompatibility complex.",
                "volume": "34",
                "author": "Warren",
                "year": "1996",
                "journal-title": "Neuropsychobiology",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib13",
                "first-page": "137",
                "article-title": "Food allergy and infantile autism.",
                "volume": "37",
                "author": "Lucarelli",
                "year": "1995",
                "journal-title": "Panminerva Med",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib14",
                "unstructured": "Rutter M, Taylor E, Hersor L. In: "
                "Child and adolescent psychiatry. 3rd "
                "edn. London: Blackwells Scientific "
                "Publications: 581–82.",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib15",
                "series-title": "The Autistic Spectrum.",
                "first-page": "68",
                "author": "Wing",
                "year": "1996",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib16",
                "doi-asserted-by": "crossref",
                "first-page": "13",
                "DOI": "10.1007/BF02628672",
                "article-title": "Dialysable lymphocyte extract (DLyE) "
                "in infantile onset autism: a pilot "
                "study.",
                "volume": "9",
                "author": "Fudenberg",
                "year": "1996",
                "journal-title": "Biotherapy",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib17",
                "first-page": "455",
                "article-title": "Immunology and immunologic treatment " "of autism",
                "author": "Gupta",
                "year": "1996",
                "journal-title": "Proc Natl Autism Assn Chicago",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib18",
                "doi-asserted-by": "crossref",
                "first-page": "28",
                "DOI": "10.1007/BF01211371",
                "article-title": "Detection of immunoreactive antigen "
                "with monoclonal antibody tomeasles "
                "virus in tissue from patients with "
                "Crohn's disease.",
                "volume": "30",
                "author": "Miyamoto",
                "year": "1995",
                "journal-title": "J Gastroenterol",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib19",
                "doi-asserted-by": "crossref",
                "first-page": "508",
                "DOI": "10.1016/S0140-6736(94)91898-8",
                "article-title": "Crohn's disease following early " "measles exposure.",
                "volume": "344",
                "author": "Ekbom",
                "year": "1994",
                "journal-title": "Lancet",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib20",
                "doi-asserted-by": "crossref",
                "first-page": "1071",
                "DOI": "10.1016/S0140-6736(95)90816-1",
                "article-title": "Is measles vaccination a risk factor "
                "for inflammatory bowel diseases?",
                "volume": "345",
                "author": "Thompson",
                "year": "1995",
                "journal-title": "Lancet",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib21",
                "doi-asserted-by": "crossref",
                "first-page": "877",
                "DOI": "10.1007/BF01718162",
                "article-title": "Polymerase chain reaction detection "
                "of the haemagglutinin gene from an "
                "attenuated measles vaccines strain "
                "in the peripheral mononuclear cells "
                "of children with autoimmune "
                "hepatitis.",
                "volume": "141",
                "author": "Kawashima",
                "year": "1996",
                "journal-title": "Arch Virol",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib22",
                "doi-asserted-by": "crossref",
                "first-page": "327",
                "DOI": "10.1136/bmj.312.7027.327",
                "article-title": "Autism spectrum disorders: no "
                "evidence for or against an increase "
                "in prevalence.",
                "volume": "312",
                "author": "Wing",
                "year": "1996",
                "journal-title": "BMJ",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib23",
                "doi-asserted-by": "crossref",
                "first-page": "730",
                "DOI": "10.1016/S0140-6736(05)60171-7",
                "article-title": "Measles vaccination and neurological " "events.",
                "volume": "349",
                "author": "Miller",
                "year": "1997",
                "journal-title": "Lancet",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib24",
                "doi-asserted-by": "crossref",
                "first-page": "438",
                "DOI": "10.1111/j.1365-2249.1991.tb05657.x",
                "article-title": "Increased frequency of the null "
                "allele at the complement C4B locus "
                "in autism.",
                "volume": "83",
                "author": "Warren",
                "year": "1991",
                "journal-title": "Clin Exp Immunol",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib25",
                "doi-asserted-by": "crossref",
                "first-page": "1072",
                "DOI": "10.1016/S0140-6736(80)92287-4",
                "article-title": "Problems with the serum vitamin B12 " "assay.",
                "volume": "ii",
                "author": "England",
                "year": "1980",
                "journal-title": "Lancet",
            },
            {
                "key": "10.1016/S0140-6736(97)11096-0_bib26",
                "first-page": "43",
                "article-title": "Mental retardation, megaloblastic "
                "anaemic, homocysteine metabolism due "
                "to an error in B12 metabolism.",
                "volume": "47",
                "author": "Dillon",
                "year": "1974",
                "journal-title": "Clin Sci Mol Med",
            },
        ],
        "updated-by": [
            {
                "DOI": "10.1016/s0140-6736(04)15715-2",
                "type": "correction",
                "label": "Correction",
                "source": "retraction-watch",
                "updated": {
                    "date-parts": [[2004, 3, 6]],
                    "date-time": "2004-03-06T00:00:00Z",
                    "timestamp": 1078531200000,
                },
                "record-id": "17269",
            },
            {
                "DOI": "10.1016/s0140-6736(10)60175-4",
                "type": "retraction",
                "label": "Retraction",
                "source": "retraction-watch",
                "updated": {
                    "date-parts": [[2010, 2, 6]],
                    "date-time": "2010-02-06T00:00:00Z",
                    "timestamp": 1265414400000,
                },
                "record-id": "4036",
            },
        ],
        "container-title": ["The Lancet"],
        "original-title": [],
        "language": "en",
        "link": [
            {
                "URL": "https://api.elsevier.com/content/article/PII:S0140673697110960?httpAccept=text/xml",
                "content-type": "text/xml",
                "content-version": "vor",
                "intended-application": "text-mining",
            },
            {
                "URL": "https://api.elsevier.com/content/article/PII:S0140673697110960?httpAccept=text/plain",
                "content-type": "text/plain",
                "content-version": "vor",
                "intended-application": "text-mining",
            },
        ],
        "deposited": {
            "date-parts": [[2019, 5, 1]],
            "date-time": "2019-05-01T12:43:25Z",
            "timestamp": 1556714605000,
        },
        "score": 1,
        "resource": {
            "primary": {
                "URL": "https://linkinghub.elsevier.com/retrieve/pii/S0140673697110960"
            }
        },
        "subtitle": [],
        "short-title": [],
        "issued": {"date-parts": [[1998, 2]]},
        "references-count": 26,
        "journal-issue": {
            "issue": "9103",
            "published-print": {"date-parts": [[1998, 2]]},
        },
        "alternative-id": ["S0140673697110960"],
        "URL": "https://doi.org/10.1016/s0140-6736(97)11096-0",
        "relation": {},
        "ISSN": ["0140-6736"],
        "issn-type": [{"value": "0140-6736", "type": "print"}],
        "subject": [],
        "published": {"date-parts": [[1998, 2]]},
    },
}

#: GET https://api.crossref.org/works?filter=doi:<4 DOIs>&rows=20&select=... (one made-up DOI, absent from the answer)
CROSSREF_BATCH = {
    "status": "ok",
    "message-type": "work-list",
    "message-version": "1.0.0",
    "message": {
        "facets": {},
        "total-results": 3,
        "items": [
            {
                "publisher": "Springer Science and Business Media LLC",
                "DOI": "10.1038/nature14539",
                "type": "journal-article",
                "title": ["Deep learning"],
                "author": [
                    {
                        "given": "Yann",
                        "family": "LeCun",
                        "sequence": "first",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "Yoshua",
                        "family": "Bengio",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "Geoffrey",
                        "family": "Hinton",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                ],
                "container-title": ["Nature"],
                "issued": {"date-parts": [[2015, 5, 27]]},
                "relation": {
                    "has-review": [
                        {
                            "id-type": "doi",
                            "id": "10.3410/f.725516248.793534414",
                            "asserted-by": "object",
                        }
                    ]
                },
                "published": {"date-parts": [[2015, 5, 27]]},
            },
            {
                "update-to": [
                    {
                        "DOI": "10.1016/s0140-6736(97)11096-0",
                        "type": "retraction",
                        "label": "Retraction",
                        "source": "retraction-watch",
                        "updated": {
                            "date-parts": [[2010, 2, 6]],
                            "date-time": "2010-02-06T00:00:00Z",
                            "timestamp": 1265414400000,
                        },
                        "record-id": "4036",
                    }
                ],
                "publisher": "Elsevier BV",
                "DOI": "10.1016/s0140-6736(10)60175-4",
                "type": "journal-article",
                "title": [
                    "Retraction—Ileal-lymphoid-nodular hyperplasia, "
                    "non-specific colitis, and pervasive "
                    "developmental disorder in children"
                ],
                "author": [
                    {
                        "family": "The Editors of The Lancet",
                        "sequence": "first",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    }
                ],
                "container-title": ["The Lancet"],
                "issued": {"date-parts": [[2010, 2]]},
                "published": {"date-parts": [[2010, 2]]},
            },
            {
                "publisher": "Elsevier BV",
                "DOI": "10.1016/s0140-6736(97)11096-0",
                "type": "journal-article",
                "title": [
                    "RETRACTED: Ileal-lymphoid-nodular hyperplasia, "
                    "non-specific colitis, and pervasive "
                    "developmental disorder in children"
                ],
                "author": [
                    {
                        "given": "AJ",
                        "family": "Wakefield",
                        "sequence": "first",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "SH",
                        "family": "Murch",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "A",
                        "family": "Anthony",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "J",
                        "family": "Linnell",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "DM",
                        "family": "Casson",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "M",
                        "family": "Malik",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "M",
                        "family": "Berelowitz",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "AP",
                        "family": "Dhillon",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "MA",
                        "family": "Thomson",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "P",
                        "family": "Harvey",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "A",
                        "family": "Valentine",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "SE",
                        "family": "Davies",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "JA",
                        "family": "Walker-Smith",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                ],
                "updated-by": [
                    {
                        "DOI": "10.1016/s0140-6736(04)15715-2",
                        "type": "correction",
                        "label": "Correction",
                        "source": "retraction-watch",
                        "updated": {
                            "date-parts": [[2004, 3, 6]],
                            "date-time": "2004-03-06T00:00:00Z",
                            "timestamp": 1078531200000,
                        },
                        "record-id": "17269",
                    },
                    {
                        "DOI": "10.1016/s0140-6736(10)60175-4",
                        "type": "retraction",
                        "label": "Retraction",
                        "source": "retraction-watch",
                        "updated": {
                            "date-parts": [[2010, 2, 6]],
                            "date-time": "2010-02-06T00:00:00Z",
                            "timestamp": 1265414400000,
                        },
                        "record-id": "4036",
                    },
                ],
                "container-title": ["The Lancet"],
                "issued": {"date-parts": [[1998, 2]]},
                "published": {"date-parts": [[1998, 2]]},
            },
        ],
        "items-per-page": 20,
        "query": {"start-index": 0, "search-terms": None},
    },
}

#: GET https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=DOI:"..." OR ... (4 DOIs)&format=json&resultType=lite&pageSize=100
EUROPEPMC_SEARCH = {
    "version": "6.9",
    "hitCount": 3,
    "request": {
        "queryString": 'DOI:"10.1038/s41586-020-2012-7" OR '
        'DOI:"10.1101/2020.03.22.002386" OR '
        'DOI:"10.1038/nature14539" OR '
        'DOI:"10.9999/made.up.doi.12345"',
        "resultType": "lite",
        "cursorMark": "*",
        "pageSize": 100,
        "sort": "",
        "synonym": False,
    },
    "resultList": {
        "result": [
            {
                "id": "PPR118574",
                "source": "PPR",
                "fullTextIdList": {"fullTextId": ["PPR118574"]},
                "doi": "10.1101/2020.03.22.002386",
                "title": "A SARS-CoV-2-Human Protein-Protein "
                "Interaction Map Reveals Drug Targets and "
                "Potential Drug-Repurposing",
                "authorString": "Gordon DE, Jang GM, Bouhaddou M, Xu "
                "J, Obernier K, O’Meara MJ, Guo JZ, "
                "Swaney DL, Tummino TA, Huettenhain R, "
                "Kaake RM, Richards AL, Tutuncuoglu B, "
                "Foussard H, Batra J, Haas K, Modak M, "
                "Kim M, Haas P, Polacco BJ, Braberg H, "
                "Fabius JM, Eckhardt M, Soucheray M, "
                "Bennett MJ, Cakir M, McGregor MJ, Li "
                "Q, Naing ZZC, Zhou Y, Peng S, Kirby "
                "IT, Melnyk JE, Chorba JS, Lou K, Dai "
                "SA, Shen W, Shi Y, Zhang Z, "
                "Barrio-Hernandez I, Memon D, "
                "Hernandez-Armenta C, Mathy CJ, Perica "
                "T, Pilla KB, Ganesan SJ, Saltzberg "
                "DJ, Ramachandran R, Liu X, Rosenthal "
                "SB, Calviello L, Venkataramanan S, "
                "Liboy-Lugo J, Lin Y, Wankowicz SA, "
                "Bohn M, Sharp PP, Trenker R, Young "
                "JM, Cavero DA, Hiatt J, Roth TL, "
                "Rathore U, Subramanian A, Noack J, "
                "Hubert M, Roesch F, Vallet T, Meyer "
                "B, White KM, Miorin L, Rosenberg OS, "
                "Verba KA, Agard D, Ott M, Emerman M, "
                "Ruggero D, García-Sastre A, Jura N, "
                "von Zastrow M, Taunton J, Ashworth A, "
                "Schwartz O, Vignuzzi M, d’Enfert C, "
                "Mukherjee S, Jacobson M, Malik HS, "
                "Fujimori DG, Ideker T, Craik CS, "
                "Floor S, Fraser JS, Gross J, Sali A, "
                "Kortemme T, Beltrao P, Shokat K, "
                "Shoichet BK, Krogan NJ.",
                "pubYear": "2020",
                "pubType": "preprint",
                "bookOrReportDetails": {
                    "publisher": "bioRxiv",
                    "yearOfPublication": 2020,
                },
                "isOpenAccess": "Y",
                "inEPMC": "Y",
                "inPMC": "N",
                "citedByCount": 5,
                "hasReferences": "N",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "N",
                "hasPDF": "Y",
                "hasBook": "N",
                "hasSuppl": "Y",
                "hasLabsLinks": "Y",
                "hasTMAccessionNumbers": "Y",
                "tmAccessionTypeList": {"accessionType": ["gen", "pxd", "pdb", "doi"]},
                "firstPublicationDate": "2020-03-22",
                "firstIndexDate": "2020-03-25",
            },
            {
                "id": "32015507",
                "source": "MED",
                "pmid": "32015507",
                "pmcid": "PMC7095418",
                "fullTextIdList": {"fullTextId": ["PMC7095418"]},
                "doi": "10.1038/s41586-020-2012-7",
                "title": "A pneumonia outbreak associated with a new "
                "coronavirus of probable bat origin.",
                "authorString": "Zhou P, Yang XL, Wang XG, Hu B, Zhang "
                "L, Zhang W, Si HR, Zhu Y, Li B, Huang "
                "CL, Chen HD, Chen J, Luo Y, Guo H, "
                "Jiang RD, Liu MQ, Chen Y, Shen XR, "
                "Wang X, Zheng XS, Zhao K, Chen QJ, "
                "Deng F, Liu LL, Yan B, Zhan FX, Wang "
                "YY, Xiao GF, Shi ZL.",
                "journalTitle": "Nature",
                "issue": "7798",
                "journalVolume": "579",
                "pubYear": "2020",
                "journalIssn": "0028-0836; 1476-4687; ",
                "pageInfo": "270-273",
                "pubType": "research-article; journal article",
                "isOpenAccess": "Y",
                "inEPMC": "Y",
                "inPMC": "Y",
                "citedByCount": 15033,
                "hasReferences": "Y",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "Y",
                "dbCrossReferenceList": {"dbName": ["EMBL"]},
                "hasPDF": "Y",
                "hasBook": "N",
                "hasSuppl": "Y",
                "hasLabsLinks": "Y",
                "hasTMAccessionNumbers": "Y",
                "tmAccessionTypeList": {"accessionType": ["gen", "gisaid"]},
                "firstPublicationDate": "2020-02-03",
                "firstIndexDate": "2020-02-07",
            },
            {
                "id": "26017442",
                "source": "MED",
                "pmid": "26017442",
                "doi": "10.1038/nature14539",
                "title": "Deep learning.",
                "authorString": "LeCun Y, Bengio Y, Hinton G.",
                "journalTitle": "Nature",
                "issue": "7553",
                "journalVolume": "521",
                "pubYear": "2015",
                "journalIssn": "0028-0836; 1476-4687; ",
                "pageInfo": "436-444",
                "pubType": "research support, non-u.s. gov't; review; "
                "research support, u.s. gov't, non-p.h.s.; "
                "journal article",
                "isOpenAccess": "N",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 19644,
                "hasReferences": "Y",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "N",
                "hasLabsLinks": "Y",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2015-05-01",
                "firstIndexDate": "2015-05-29",
            },
        ]
    },
}

#: GET https://api.biorxiv.org/details/biorxiv/10.1101/2020.03.22.002386 (abstracts cut)
BIORXIV_DETAILS = {
    "messages": [{"status": "ok", "category": "all"}],
    "collection": [
        {
            "title": "A SARS-CoV-2-Human Protein-Protein Interaction Map "
            "Reveals Drug Targets and Potential Drug-Repurposing",
            "authors": "Gordon, D. E.; Jang, G. M.; Bouhaddou, M.; Xu, J.; "
            "Obernier, K.; O'Meara, M. J.; Guo, J. Z.; Swaney, D. "
            "L.; Tummino, T. A.; Huttenhain, R.; Kaake, R.; "
            "Richards, A. L.; Tutuncuoglu, B.; Foussard, H.; "
            "Batra, J.; Haas, K.; Modak, M.; Kim, M.; Haas, P.; "
            "Polacco, B. J.; Braberg, H.; Fabius, J. M.; Eckhardt, "
            "M.; Soucheray, M.; Brewer, M.; Cakir, M.; McGregor, "
            "M. J.; Li, Q.; Naing, Z. Z. C.; Zhou, Y.; Peng, S.; "
            "Kirby, I. T.; Melnyk, J. E.; Chorba, J. S.; Lou, K.; "
            "Dai, S. A.; Shen, W.; Shi, Y.; Zhang, Z.; "
            "Barrio-Hernandez, I.; Memon, D.; Hernandez-Armenta, "
            "C.; Mathy, C. J. P.; Perica, T.; Pilla, K. B.",
            "author_corresponding": "Nevan J. Krogan",
            "author_corresponding_institution": "QBI COVID-19 Research Group "
            "(QCRG), San Francisco, CA, "
            "94158, USA; University of "
            "California San Francisco, "
            "Quantitative Biosciences "
            "Institute (QBI), San Francis",
            "doi": "10.1101/2020.03.22.002386",
            "date": "2020-03-22",
            "version": "1",
            "type": "new results",
            "license": "cc_by",
            "category": "systems biology",
            "jatsxml": "https://www.biorxiv.org/content/early/2020/03/22/2020.03.22.002386.source.xml",
            "abstract": "An outbreak of the novel coronavirus SARS-CoV-2, the "
            "causative agent of COVID-19 respiratory disease, has "
            "infected over ...",
            "published": "10.1038/s41586-020-2286-9",
            "server": "bioRxiv",
        },
        {
            "title": "A SARS-CoV-2-Human Protein-Protein Interaction Map "
            "Reveals Drug Targets and Potential Drug-Repurposing",
            "authors": "Gordon, D. E.; Jang, G. M.; Bouhaddou, M.; Xu, J.; "
            "Obernier, K.; O'Meara, M. J.; Guo, J. Z.; Swaney, D. "
            "L.; Tummino, T. A.; Huttenhain, R.; Kaake, R.; "
            "Richards, A. L.; Tutuncuoglu, B.; Foussard, H.; "
            "Batra, J.; Haas, K.; Modak, M.; Kim, M.; Haas, P.; "
            "Polacco, B. J.; Braberg, H.; Fabius, J. M.; Eckhardt, "
            "M.; Soucheray, M.; Brewer, M.; Cakir, M.; McGregor, "
            "M. J.; Li, Q.; Naing, Z. Z. C.; Zhou, Y.; Peng, S.; "
            "Kirby, I. T.; Melnyk, J. E.; Chorba, J. S.; Lou, K.; "
            "Dai, S. A.; Shen, W.; Shi, Y.; Zhang, Z.; "
            "Barrio-Hernandez, I.; Memon, D.; Hernandez-Armenta, "
            "C.; Mathy, C. J. P.; Perica, T.; Pilla, K. B.",
            "author_corresponding": "Nevan J. Krogan",
            "author_corresponding_institution": "QBI COVID-19 Research Group "
            "(QCRG), San Francisco, CA, "
            "94158, USA; University of "
            "California San Francisco, "
            "Quantitative Biosciences "
            "Institute (QBI), San Francis",
            "doi": "10.1101/2020.03.22.002386",
            "date": "2020-03-23",
            "version": "2",
            "type": "new results",
            "license": "cc_by",
            "category": "systems biology",
            "jatsxml": "https://www.biorxiv.org/content/early/2020/03/23/2020.03.22.002386.source.xml",
            "abstract": "An outbreak of the novel coronavirus SARS-CoV-2, the "
            "causative agent of COVID-19 respiratory disease, has "
            "infected over ...",
            "published": "10.1038/s41586-020-2286-9",
            "server": "bioRxiv",
        },
        {
            "title": "A SARS-CoV-2-Human Protein-Protein Interaction Map "
            "Reveals Drug Targets and Potential Drug-Repurposing",
            "authors": "Gordon, D. E.; Jang, G. M.; Bouhaddou, M.; Xu, J.; "
            "Obernier, K.; O'Meara, M. J.; Guo, J. Z.; Swaney, D. "
            "L.; Tummino, T. A.; Huttenhain, R.; Kaake, R. M.; "
            "Richards, A. L.; Tutuncuoglu, B.; Foussard, H.; "
            "Batra, J.; Haas, K.; Modak, M.; Kim, M.; Haas, P.; "
            "Polacco, B. J.; Braberg, H.; Fabius, J. M.; Eckhardt, "
            "M.; Soucheray, M.; Bennett, M. J.; Cakir, M.; "
            "McGregor, M. J.; Li, Q.; Naing, Z. Z. C.; Zhou, Y.; "
            "Peng, S.; Kirby, I. T.; Melnyk, J. E.; Chorba, J. S.; "
            "Lou, K.; Dai, S. A.; Shen, W.; Shi, Y.; Zhang, Z.; "
            "Barrio-Hernandez, I.; Memon, D.; Hernandez-Armenta, "
            "C.; Mathy, C. J. P.; Perica, T.; Pilla",
            "author_corresponding": "Nevan J. Krogan",
            "author_corresponding_institution": "QBI COVID-19 Research Group "
            "(QCRG), San Francisco, CA, "
            "94158, USA; University of "
            "California San Francisco, "
            "Quantitative Biosciences "
            "Institute (QBI), San Francis",
            "doi": "10.1101/2020.03.22.002386",
            "date": "2020-03-27",
            "version": "3",
            "type": "new results",
            "license": "cc_by",
            "category": "systems biology",
            "jatsxml": "https://www.biorxiv.org/content/early/2020/03/27/2020.03.22.002386.source.xml",
            "abstract": "An outbreak of the novel coronavirus SARS-CoV-2, the "
            "causative agent of COVID-19 respiratory disease, has "
            "infected over ...",
            "published": "10.1038/s41586-020-2286-9",
            "server": "bioRxiv",
        },
    ],
}

#: GET https://api.biorxiv.org/details/biorxiv/10.1101/9999.99.99.999999
BIORXIV_NOT_FOUND = {"messages": [{"status": "no posts found"}], "collection": []}

#: HEAD https://doi.org/<doi>, redirects not followed: status and Location
DOI_ORG_HEAD = {
    "10.1038/nature14539": {
        "status": 302,
        "location": "https://www.nature.com/articles/nature14539",
    },
    "10.9999/made.up.doi.12345": {"status": 404, "location": ""},
    "10.5281/zenodo.1234567": {"status": 404, "location": ""},
    "10.1101/2020.03.22.002386": {
        "status": 302,
        "location": "http://biorxiv.org/lookup/doi/10.1101/2020.03.22.002386",
    },
}

#: GET https://api.datacite.org/dois/10.5281/zenodo.3242074 (recorded
#: 2026-12-02 with curl's default client identity; DataCite metadata is CC0)
DATACITE_ZENODO = {
    "data": {
        "id": "10.5281/zenodo.3242074",
        "type": "dois",
        "attributes": {
            "doi": "10.5281/zenodo.3242074",
            "prefix": "10.5281",
            "suffix": "zenodo.3242074",
            "identifiers": [],
            "alternateIdentifiers": [],
            "creators": [
                {
                    "name": "Binder, Project",
                    "givenName": "Project",
                    "familyName": "Binder",
                    "affiliation": ["Project Jupyter"],
                    "nameIdentifiers": [],
                }
            ],
            "titles": [
                {"title": "Simple requirements.txt based " "example for repo2docker"}
            ],
            "publisher": "Zenodo",
            "container": {},
            "publicationYear": 2019,
            "subjects": [],
            "contributors": [],
            "dates": [{"date": "2019-06-09", "dateType": "Issued"}],
            "language": None,
            "types": {
                "ris": "COMP",
                "bibtex": "misc",
                "citeproc": "article",
                "schemaOrg": "SoftwareSourceCode",
                "resourceTypeGeneral": "Software",
            },
            "relatedIdentifiers": [
                {
                    "relationType": "IsSourceOf",
                    "relatedIdentifier": "https://mybinder.org/v2/zenodo/10.5281/zenodo.3242074",
                    "relatedIdentifierType": "URL",
                },
                {
                    "relationType": "IsVersionOf",
                    "relatedIdentifier": "10.5281/zenodo.3242073",
                    "relatedIdentifierType": "DOI",
                },
            ],
            "relatedItems": [],
            "sizes": [],
            "formats": [],
            "version": None,
            "rightsList": [
                {
                    "rights": 'BSD 3-Clause "New" or ' '"Revised" License',
                    "rightsUri": "http://www.opensource.org/licenses/BSD-3-Clause",
                },
                {
                    "rights": "Open Access",
                    "rightsUri": "info:eu-repo/semantics/openAccess",
                },
            ],
            "descriptions": [
                {
                    "description": "Simple requirements.txt " "based example",
                    "descriptionType": "Abstract",
                }
            ],
            "geoLocations": [],
            "fundingReferences": [],
            "xml": "PD94bWwgdmVyc2lvbj0iMS4wIiBlbmNvZGluZz0idXRmLTgiPz4KPHJlc291cmNlIHhtbG5zOnhzaT0iaHR0cDovL3d3dy53My5vcmcvMjAwMS9YTUxTY2hlbWEtaW5zdGFuY2UiIHhtbG5zPSJodHRwOi8vZGF0YWNpdGUub3JnL3NjaGVtYS9rZXJuZWwtNCIgeHNpOnNjaGVtYUxvY2F0aW9uPSJodHRwOi8vZGF0YWNpdGUub3JnL3NjaGVtYS9rZXJuZWwtNCBodHRwOi8vc2NoZW1hLmRhdGFjaXRlLm9yZy9tZXRhL2tlcm5lbC00LjEvbWV0YWRhdGEueHNkIj4KICA8aWRlbnRpZmllciBpZGVudGlmaWVyVHlwZT0iRE9JIj4xMC41MjgxL1pFTk9ETy4zMjQyMDc0PC9pZGVudGlmaWVyPgogIDxjcmVhdG9ycz4KICAgIDxjcmVhdG9yPgogICAgICA8Y3JlYXRvck5hbWU+QmluZGVyLCBQcm9qZWN0PC9jcmVhdG9yTmFtZT4KICAgICAgPGdpdmVuTmFtZT5Qcm9qZWN0PC9naXZlbk5hbWU+CiAgICAgIDxmYW1pbHlOYW1lPkJpbmRlcjwvZmFtaWx5TmFtZT4KICAgICAgPGFmZmlsaWF0aW9uPlByb2plY3QgSnVweXRlcjwvYWZmaWxpYXRpb24+CiAgICA8L2NyZWF0b3I+CiAgPC9jcmVhdG9ycz4KICA8dGl0bGVzPgogICAgPHRpdGxlPlNpbXBsZSByZXF1aXJlbWVudHMudHh0IGJhc2VkIGV4YW1wbGUgZm9yIHJlcG8yZG9ja2VyPC90aXRsZT4KICA8L3RpdGxlcz4KICA8cHVibGlzaGVyPlplbm9kbzwvcHVibGlzaGVyPgogIDxwdWJsaWNhdGlvblllYXI+MjAxOTwvcHVibGljYXRpb25ZZWFyPgogIDxkYXRlcz4KICAgIDxkYXRlIGRhdGVUeXBlPSJJc3N1ZWQiPjIwMTktMDYtMDk8L2RhdGU+CiAgPC9kYXRlcz4KICA8cmVzb3VyY2VUeXBlIHJlc291cmNlVHlwZUdlbmVyYWw9IlNvZnR3YXJlIi8+CiAgPGFsdGVybmF0ZUlkZW50aWZpZXJzPgogICAgPGFsdGVybmF0ZUlkZW50aWZpZXIgYWx0ZXJuYXRlSWRlbnRpZmllclR5cGU9InVybCI+aHR0cHM6Ly96ZW5vZG8ub3JnL3JlY29yZC8zMjQyMDc0PC9hbHRlcm5hdGVJZGVudGlmaWVyPgogIDwvYWx0ZXJuYXRlSWRlbnRpZmllcnM+CiAgPHJlbGF0ZWRJZGVudGlmaWVycz4KICAgIDxyZWxhdGVkSWRlbnRpZmllciByZWxhdGVkSWRlbnRpZmllclR5cGU9IlVSTCIgcmVsYXRpb25UeXBlPSJJc1NvdXJjZU9mIj5odHRwczovL215YmluZGVyLm9yZy92Mi96ZW5vZG8vMTAuNTI4MS96ZW5vZG8uMzI0MjA3NDwvcmVsYXRlZElkZW50aWZpZXI+CiAgICA8cmVsYXRlZElkZW50aWZpZXIgcmVsYXRlZElkZW50aWZpZXJUeXBlPSJET0kiIHJlbGF0aW9uVHlwZT0iSXNWZXJzaW9uT2YiPjEwLjUyODEvemVub2RvLjMyNDIwNzM8L3JlbGF0ZWRJZGVudGlmaWVyPgogIDwvcmVsYXRlZElkZW50aWZpZXJzPgogIDxyaWdodHNMaXN0PgogICAgPHJpZ2h0cyByaWdodHNVUkk9Imh0dHA6Ly93d3cub3BlbnNvdXJjZS5vcmcvbGljZW5zZXMvQlNELTMtQ2xhdXNlIj5CU0QgMy1DbGF1c2UgIk5ldyIgb3IgIlJldmlzZWQiIExpY2Vuc2U8L3JpZ2h0cz4KICAgIDxyaWdodHMgcmlnaHRzVVJJPSJpbmZvOmV1LXJlcG8vc2VtYW50aWNzL29wZW5BY2Nlc3MiPk9wZW4gQWNjZXNzPC9yaWdodHM+CiAgPC9yaWdodHNMaXN0PgogIDxkZXNjcmlwdGlvbnM+CiAgICA8ZGVzY3JpcHRpb24gZGVzY3JpcHRpb25UeXBlPSJBYnN0cmFjdCI+Jmx0O3AmZ3Q7U2ltcGxlIHJlcXVpcmVtZW50cy50eHQgYmFzZWQgZXhhbXBsZSZsdDsvcCZndDs8L2Rlc2NyaXB0aW9uPgogIDwvZGVzY3JpcHRpb25zPgo8L3Jlc291cmNlPg==",
            "url": "https://zenodo.org/record/3242074",
            "contentUrl": None,
            "metadataVersion": 1,
            "schemaVersion": "http://datacite.org/schema/kernel-4",
            "source": "mds",
            "isActive": True,
            "state": "findable",
            "reason": None,
            "viewCount": 131,
            "viewsOverTime": [{"yearMonth": "2020-06", "total": 131}],
            "downloadCount": 0,
            "downloadsOverTime": [{"yearMonth": "2020-06", "total": 0}],
            "referenceCount": 0,
            "citationCount": 0,
            "citationsOverTime": [],
            "partCount": 0,
            "partOfCount": 0,
            "versionCount": 0,
            "versionOfCount": 0,
            "created": "2019-06-09T16:03:24.000Z",
            "registered": "2019-06-09T16:03:25.000Z",
            "published": "2019",
            "updated": "2020-06-17T20:21:14.000Z",
        },
        "relationships": {
            "client": {"data": {"id": "cern.zenodo", "type": "clients"}},
            "provider": {"data": {"id": "cern", "type": "providers"}},
            "media": {"data": {"id": "10.5281/zenodo.3242074", "type": "media"}},
            "references": {"data": []},
            "citations": {"data": []},
            "parts": {"data": []},
            "partOf": {"data": []},
            "versions": {"data": []},
            "versionOf": {"data": []},
        },
    }
}
