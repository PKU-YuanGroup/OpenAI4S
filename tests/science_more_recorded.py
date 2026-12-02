"""Responses recorded from public science APIs on 2026-12-02 (H-58).

Read-only GET requests through the real ``science_search`` chain (or, for the
three Europe PMC answers, the same URLs by hand), sent without any contact
address. Metadata only; summaries, abstracts, author and sample lists are cut.
The H-58 tests serve these through a fake fetch so they run offline
(``stubbed_backend``). Not a test module.
"""

#: the request science_search sends for a keyword query
CROSSREF_QUERY_URL = "https://api.crossref.org/works?query.bibliographic=prime+editing+off-target&rows=3&offset=0&select=DOI%2Ctitle%2Ctype%2Cissued%2Cpublished%2Ccontainer-title%2Cauthor%2Cpublisher%2Cis-referenced-by-count%2Cupdated-by%2Cupdate-to"

#: GET CROSSREF_QUERY_URL (authors cut to three)
CROSSREF_QUERY = {
    "status": "ok",
    "message-type": "work-list",
    "message-version": "1.0.0",
    "message": {
        "facets": {},
        "total-results": 630773,
        "items": [
            {
                "publisher": "Springer US",
                "DOI": "10.1007/978-1-0716-5667-9_16",
                "type": "book-chapter",
                "is-referenced-by-count": 0,
                "title": [
                    "TAPE-seq: A Cell-Based Method for Genome-Wide "
                    "Off-Target Prediction in Prime Editing"
                ],
                "author": [
                    {
                        "given": "Rebecca Carissa",
                        "family": "Prajogo",
                        "sequence": "first",
                        "affiliation": [],
                        "role": [{"role": "author", "vocabulary": "crossref"}],
                    },
                    {
                        "given": "Matthias Lim Boon",
                        "family": "Han",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [{"role": "author", "vocabulary": "crossref"}],
                    },
                    {
                        "ORCID": "https://orcid.org/0000-0002-6798-1363",
                        "authenticated-orcid": False,
                        "given": "Jungjoon Kempthorne",
                        "family": "Lee",
                        "sequence": "additional",
                        "affiliation": [],
                        "role": [
                            {"role": "author", "vocabulary": "crossref"},
                            {"role": "corresponding-author", "vocabulary": "crossref"},
                        ],
                    },
                ],
                "container-title": ["Methods in Molecular Biology", "Prime Editing"],
                "issued": {"date-parts": [[2026, 11, 12]]},
                "published": {"date-parts": [[2026, 11, 12]]},
            },
            {
                "publisher": "MDPI AG",
                "DOI": "10.3390/cells15050438",
                "type": "journal-article",
                "is-referenced-by-count": 2,
                "title": [
                    "Prime Editing Exhibits Limited Genome-Wide "
                    "Off-Target Effects in Cellular and Embryonic Gene "
                    "Editing"
                ],
                "author": [
                    {
                        "ORCID": "https://orcid.org/0000-0003-4432-3306",
                        "authenticated-orcid": False,
                        "given": "Jitan",
                        "family": "Zheng",
                        "sequence": "first",
                        "affiliation": [
                            {
                                "name": "Guangxi Key Laboratory "
                                "of Animal Breeding, "
                                "Disease Control and "
                                "Prevention, College of "
                                "Animal Science and "
                                "Technology, Guangxi "
                                "University, Nanning "
                                "530004, China"
                            },
                            {
                                "name": "Shenzhen Branch, "
                                "Guangdong Laboratory for "
                                "Lingnan Modern "
                                "Agriculture, State Key "
                                "Laboratory of Genome and "
                                "Multi-Omics "
                                "Technologies, "
                                "Agricultural Genomics "
                                "Institute at Shenzhen, "
                                "Chinese Academy of "
                                "Agricultural Sciences, "
                                "Shenzhen 518000, China"
                            },
                        ],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "Mingdi",
                        "family": "Wu",
                        "sequence": "additional",
                        "affiliation": [
                            {
                                "name": "Guangxi Key Laboratory "
                                "of Animal Breeding, "
                                "Disease Control and "
                                "Prevention, College of "
                                "Animal Science and "
                                "Technology, Guangxi "
                                "University, Nanning "
                                "530004, China"
                            },
                            {
                                "name": "Shenzhen Branch, "
                                "Guangdong Laboratory for "
                                "Lingnan Modern "
                                "Agriculture, State Key "
                                "Laboratory of Genome and "
                                "Multi-Omics "
                                "Technologies, "
                                "Agricultural Genomics "
                                "Institute at Shenzhen, "
                                "Chinese Academy of "
                                "Agricultural Sciences, "
                                "Shenzhen 518000, China"
                            },
                        ],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                    {
                        "given": "Xueyan",
                        "family": "Wang",
                        "sequence": "additional",
                        "affiliation": [
                            {
                                "name": "Shenzhen Branch, "
                                "Guangdong Laboratory for "
                                "Lingnan Modern "
                                "Agriculture, State Key "
                                "Laboratory of Genome and "
                                "Multi-Omics "
                                "Technologies, "
                                "Agricultural Genomics "
                                "Institute at Shenzhen, "
                                "Chinese Academy of "
                                "Agricultural Sciences, "
                                "Shenzhen 518000, China"
                            },
                            {
                                "name": "College of Life Science "
                                "and Technology, Huazhong "
                                "Agricultural University, "
                                "Wuhan 430070, China"
                            },
                        ],
                        "role": [{"vocabulary": "crossref", "role": "author"}],
                    },
                ],
                "container-title": ["Cells"],
                "issued": {"date-parts": [[2026, 2, 28]]},
                "published": {"date-parts": [[2026, 2, 28]]},
            },
            {
                "DOI": "10.7554/elife.48904.004",
                "title": [
                    "Figure 1—figure supplement 1. Sequencing of the "
                    "five most probable off-target sequences, revealing "
                    "no off-target genome editing."
                ],
                "type": "component",
                "issued": {"date-parts": [[None]]},
                "publisher": "eLife Sciences Publications, Ltd",
                "is-referenced-by-count": 0,
                "author": [],
            },
        ],
        "items-per-page": 3,
        "query": {"start-index": 0, "search-terms": None},
    },
}

#: GET https://api.crossref.org/works/10.1038/s41586-019-1711-4 (only the fields the adapter reads; authors cut to three)
CROSSREF_WORK = {
    "status": "ok",
    "message-type": "work",
    "message-version": "1.0.0",
    "message": {
        "publisher": "Springer Science and Business Media LLC",
        "DOI": "10.1038/s41586-019-1711-4",
        "type": "journal-article",
        "is-referenced-by-count": 4883,
        "title": [
            "Search-and-replace genome editing without double-strand breaks "
            "or donor DNA"
        ],
        "author": [
            {
                "given": "Andrew V.",
                "family": "Anzalone",
                "sequence": "first",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "Peyton B.",
                "family": "Randolph",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
            {
                "given": "Jessie R.",
                "family": "Davis",
                "sequence": "additional",
                "affiliation": [],
                "role": [{"vocabulary": "crossref", "role": "author"}],
            },
        ],
        "container-title": ["Nature"],
        "issued": {"date-parts": [[2019, 10, 21]]},
        "published": {"date-parts": [[2019, 10, 21]]},
    },
}

#: the esearch science_search sends for a keyword query
GEO_SEARCH_URL = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esearch.fcgi?db=gds&term=pancreatic+cancer+single+cell&retmax=3&retstart=0&retmode=json"

#: GET GEO_SEARCH_URL
GEO_SEARCH = {
    "header": {"type": "esearch", "version": "0.3"},
    "esearchresult": {
        "count": "976",
        "retmax": "3",
        "retstart": "0",
        "idlist": ["200311616", "200310925", "200350430"],
        "translationset": [
            {"from": "cell", "to": '"cells"[MeSH Terms] OR cell[All Fields]'},
            {
                "from": "pancreatic cancer",
                "to": '"pancreatic neoplasms"[MeSH Terms] OR '
                "pancreatic cancer[All Fields]",
            },
            {
                "from": "single",
                "to": '"single person"[MeSH Terms] OR ' "single[All Fields]",
            },
        ],
        "translationstack": [
            {
                "term": '"pancreatic neoplasms"[MeSH Terms]',
                "field": "MeSH Terms",
                "count": "22830",
                "explode": "Y",
            },
            {
                "term": "pancreatic cancer[All Fields]",
                "field": "All Fields",
                "count": "16172",
                "explode": "N",
            },
            "OR",
            "GROUP",
            {
                "term": '"single person"[MeSH Terms]',
                "field": "MeSH Terms",
                "count": "763297",
                "explode": "Y",
            },
            {
                "term": "single[All Fields]",
                "field": "All Fields",
                "count": "766966",
                "explode": "N",
            },
            "OR",
            "GROUP",
            "AND",
            {
                "term": '"cells"[MeSH Terms]',
                "field": "MeSH Terms",
                "count": "5091270",
                "explode": "Y",
            },
            {
                "term": "cell[All Fields]",
                "field": "All Fields",
                "count": "4115906",
                "explode": "N",
            },
            "OR",
            "GROUP",
            "AND",
            "GROUP",
        ],
        "querytranslation": '("pancreatic neoplasms"[MeSH Terms] OR '
        'pancreatic cancer[All Fields]) AND ("single '
        'person"[MeSH Terms] OR single[All Fields]) AND '
        '("cells"[MeSH Terms] OR cell[All Fields])',
    },
}

#: GET esummary for GEO_SEARCH's ids (summaries and sample lists cut)
GEO_SUMMARY = {
    "header": {"type": "esummary", "version": "0.3"},
    "result": {
        "uids": ["200311616", "200310925", "200350430"],
        "200311616": {
            "uid": "200311616",
            "accession": "GSE311616",
            "gds": "",
            "title": "Tumor-associated tissue-resident macropahges drive "
            "pancreatic cancer progression through IGF1-IGF1R "
            "signaling",
            "summary": "The specific contribution of tissue-resident "
            "macrophages (TRMs) to pancreatic ductal "
            "adenocarcinoma (PDAC) progression remains poorly "
            "understood. Here, we first ...",
            "gpl": "24676",
            "gse": "311616",
            "taxon": "Homo sapiens",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/11/30",
            "suppfile": "MTX, TSV",
            "samples": [
                {"accession": "GSM9328140", "title": "iMac-FPCO Day14"},
                {"accession": "GSM9328139", "title": "iMac-FPCO Day7"},
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 2,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE311nnn/GSE311616/",
            "geo2r": "no",
            "bioproject": "PRJNA1370019",
        },
        "200310925": {
            "uid": "200310925",
            "accession": "GSE310925",
            "gds": "",
            "title": "Tumor heterogeneity in pancreatic cancer "
            "patient-derived xenografts (PDXs)",
            "summary": "We pooled four PDX tumors after their growth in "
            "mice into a single sample, prepared a "
            "single-cell suspension, and performed 10x "
            "Genomics scRNA-seq to assess tra ...",
            "gpl": "18573",
            "gse": "310925",
            "taxon": "Homo sapiens",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/11/30",
            "suppfile": "MTX, TSV",
            "samples": [
                {
                    "accession": "GSM9312333",
                    "title": "Patient-derived xenografts (PDXs)",
                }
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 1,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE310nnn/GSE310925/",
            "geo2r": "no",
            "bioproject": "PRJNA1367542",
        },
        "200350430": {
            "uid": "200350430",
            "accession": "GSE350430",
            "gds": "",
            "title": "Comparison of Enzymatic Dissociation Protocols for "
            "Single-Cell RNA-seq of Pancreatic Neuroendocrine "
            "Tumors and Benchmarking Against Single-Nucleus "
            "RNA-seq",
            "summary": "Pancreatic neuroendocrine tumors (PanNETs) "
            "represent a challenging material for single-cell "
            "transcriptomic analysis due to their complex "
            "tissue composition and ...",
            "gpl": "37354",
            "gse": "350430",
            "taxon": "Homo sapiens",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/11/21",
            "suppfile": "MTX, TSV",
            "samples": [
                {"accession": "GSM10114198", "title": "PanNET, single-cell RNA-seq"},
                {"accession": "GSM10114200", "title": "DNET, single-cell RNA-seq"},
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 4,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE350nnn/GSE350430/",
            "geo2r": "no",
            "bioproject": "PRJNA1542643",
        },
    },
}

#: GET esearch term=GSE311616[ACCN]: the series and three linked records
GEO_ACCESSION_SEARCH = {
    "header": {"type": "esearch", "version": "0.3"},
    "esearchresult": {
        "count": "4",
        "retmax": "4",
        "retstart": "0",
        "idlist": ["200311616", "100024676", "309328140", "309328139"],
        "translationset": [],
        "translationstack": [
            {"term": "GSE311616[ACCN]", "field": "ACCN", "count": "4", "explode": "N"},
            "GROUP",
        ],
        "querytranslation": "GSE311616[ACCN]",
    },
}

#: GET esummary for those four ids (summaries, sample and the platform's series lists cut)
GEO_ACCESSION_SUMMARY = {
    "header": {"type": "esummary", "version": "0.3"},
    "result": {
        "uids": ["200311616", "100024676", "309328140", "309328139"],
        "200311616": {
            "uid": "200311616",
            "accession": "GSE311616",
            "gds": "",
            "title": "Tumor-associated tissue-resident macropahges drive "
            "pancreatic cancer progression through IGF1-IGF1R "
            "signaling",
            "summary": "The specific contribution of tissue-resident "
            "macrophages (TRMs) to pancreatic ductal "
            "adenocarcinoma (PDAC) progression remains poorly "
            "understood. Here, we first ...",
            "gpl": "24676",
            "gse": "311616",
            "taxon": "Homo sapiens",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/11/30",
            "suppfile": "MTX, TSV",
            "samples": [
                {"accession": "GSM9328140", "title": "iMac-FPCO Day14"},
                {"accession": "GSM9328139", "title": "iMac-FPCO Day7"},
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 2,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE311nnn/GSE311616/",
            "geo2r": "no",
            "bioproject": "PRJNA1370019",
        },
        "100024676": {
            "uid": "100024676",
            "accession": "GPL24676",
            "gds": "",
            "title": "Illumina NovaSeq 6000 (Homo sapiens)",
            "summary": "",
            "gpl": "24676",
            "gse": "200276;216011;178570;178487;269390;18433 ...",
            "taxon": "Homo sapiens",
            "entrytype": "GPL",
            "gdstype": "",
            "ptechtype": "high-throughput sequencing",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2018/03/02",
            "suppfile": "",
            "samples": [],
            "relations": [],
            "extrelations": [],
            "n_samples": 1185493,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/platforms/GPL24nnn/GPL24676/",
            "geo2r": "",
            "bioproject": "",
        },
        "309328140": {
            "uid": "309328140",
            "accession": "GSM9328140",
            "gds": "",
            "title": "iMac-FPCO Day14",
            "summary": "Multicellular organoid derived PDAC cells, "
            "hiPSC-endothelial cells, hiPSC-mesenchymal cells "
            "and hiPSC-macrophages",
            "gpl": "24676",
            "gse": "311616",
            "taxon": "Homo sapiens",
            "entrytype": "GSM",
            "gdstype": "",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/11/30",
            "suppfile": "MTX, TSV",
            "samples": [],
            "relations": [],
            "extrelations": [
                {
                    "relationtype": "SRA",
                    "targetobject": "SRX31257244",
                    "targetftplink": "ftp://ftp-trace.ncbi.nlm.nih.gov/sra/sra-instant/reads/ByExp/sra/SRX/SRX312/SRX31257244/",
                }
            ],
            "n_samples": "",
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM9328nnn/GSM9328140/",
            "geo2r": "",
            "bioproject": "",
        },
        "309328139": {
            "uid": "309328139",
            "accession": "GSM9328139",
            "gds": "",
            "title": "iMac-FPCO Day7",
            "summary": "Multicellular organoid derived PDAC cells, "
            "hiPSC-endothelial cells, hiPSC-mesenchymal cells "
            "and hiPSC-macrophages",
            "gpl": "24676",
            "gse": "311616",
            "taxon": "Homo sapiens",
            "entrytype": "GSM",
            "gdstype": "",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/11/30",
            "suppfile": "MTX, TSV",
            "samples": [],
            "relations": [],
            "extrelations": [
                {
                    "relationtype": "SRA",
                    "targetobject": "SRX31257245",
                    "targetftplink": "ftp://ftp-trace.ncbi.nlm.nih.gov/sra/sra-instant/reads/ByExp/sra/SRX/SRX312/SRX31257245/",
                }
            ],
            "n_samples": "",
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/samples/GSM9328nnn/GSM9328139/",
            "geo2r": "",
            "bioproject": "",
        },
    },
}

#: GET esearch term=GSE999999999[ACCN] (a made-up accession)
GEO_NO_ACCESSION = {
    "header": {"type": "esearch", "version": "0.3"},
    "esearchresult": {
        "count": "0",
        "retmax": "0",
        "retstart": "0",
        "idlist": [],
        "translationset": [],
        "querytranslation": "(GSE999999999[ACCN])",
        "errorlist": {"phrasesnotfound": ["GSE999999999[ACCN]"], "fieldsnotfound": []},
        "warninglist": {
            "phrasesignored": [],
            "quotedphrasesnotfound": [],
            "outputmessages": ["No items found."],
        },
    },
}

#: GET esearch term=pancreatic zqxwvmadeupterm: NCBI searched without the made-up term
GEO_UNKNOWN_TERM_SEARCH = {
    "header": {"type": "esearch", "version": "0.3"},
    "esearchresult": {
        "count": "127222",
        "retmax": "3",
        "retstart": "0",
        "idlist": ["200338653", "200320487", "200313531"],
        "translationset": [
            {
                "from": "pancreatic",
                "to": '"pancreas"[MeSH Terms] OR pancreatic[All ' "Fields]",
            }
        ],
        "translationstack": [
            {
                "term": '"pancreas"[MeSH Terms]',
                "field": "MeSH Terms",
                "count": "127222",
                "explode": "Y",
            },
            {
                "term": "pancreatic[All Fields]",
                "field": "All Fields",
                "count": "92884",
                "explode": "N",
            },
            "OR",
            "GROUP",
        ],
        "querytranslation": '"pancreas"[MeSH Terms] OR pancreatic[All ' "Fields]",
        "errorlist": {"phrasesnotfound": ["zqxwvmadeupterm"], "fieldsnotfound": []},
    },
}

#: GET esummary for those ids (summaries and sample lists cut)
GEO_UNKNOWN_TERM_SUMMARY = {
    "header": {"type": "esummary", "version": "0.3"},
    "result": {
        "uids": ["200338653", "200320487", "200313531"],
        "200338653": {
            "uid": "200338653",
            "accession": "GSE338653",
            "gds": "",
            "title": "Designing tumor landscape-modifying vaccine with "
            "unique TLR2/6 agonist for refractory pancreatic "
            "cancer",
            "summary": "Cancer vaccine failures in clinical trials have "
            "been linked to poor preclinical translatability, "
            "immunosuppressive tumor microenvironments (TME), "
            "suboptimal ant ...",
            "gpl": "19057",
            "gse": "338653",
            "taxon": "Mus musculus",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/12/01",
            "suppfile": "TXT",
            "samples": [
                {
                    "accession": "GSM9879140",
                    "title": "Orthotopic KPC pancreatic cancer " "tumor, PBS",
                },
                {
                    "accession": "GSM9879141",
                    "title": "Orthotopic KPC pancreatic cancer " "tumor, KC-VAX",
                },
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 2,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE338nnn/GSE338653/",
            "geo2r": "no",
            "bioproject": "PRJNA1495334",
        },
        "200320487": {
            "uid": "200320487",
            "accession": "GSE320487",
            "gds": "",
            "title": "An age-appropriate model of metastatic "
            "dissemination uncovers host control of pancreatic "
            "cancer progression",
            "summary": "Pancreatic ductal adenocarcinoma (PDAC) arises "
            "primarily in an aged host, yet current "
            "preclinical models largely depend on young "
            "animals, creating a critical ga ...",
            "gpl": "34290",
            "gse": "320487",
            "taxon": "Mus musculus",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/12/01",
            "suppfile": "TXT",
            "samples": [
                {"accession": "GSM9544291", "title": "Mouse 3017 Moribund AGED Tum"},
                {"accession": "GSM9544271", "title": "Mouse 209 D33 Young Liver"},
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 40,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE320nnn/GSE320487/",
            "geo2r": "no",
            "bioproject": "PRJNA1428302",
        },
        "200313531": {
            "uid": "200313531",
            "accession": "GSE313531",
            "gds": "",
            "title": "Effect of GSK461364 on gene expression in "
            "pancreatic cancer cells",
            "summary": "While chemotherapy is the standard-of-care for "
            "pancreatic ductal adenocarcinoma (PDAC), studies "
            "show that precision oncology approaches to "
            "targeted therapy achi ...",
            "gpl": "30173",
            "gse": "313531",
            "taxon": "Homo sapiens",
            "entrytype": "GSE",
            "gdstype": "Expression profiling by high throughput " "sequencing",
            "ptechtype": "",
            "valtype": "",
            "ssinfo": "",
            "subsetinfo": "",
            "pdat": "2026/12/01",
            "suppfile": "CSV",
            "samples": [
                {"accession": "GSM9369748", "title": "PDXcells, DMSO, sample1, Rep1"},
                {
                    "accession": "GSM9369751",
                    "title": "PDXcells,GSK461364, sample2, Rep1",
                },
            ],
            "relations": [],
            "extrelations": [],
            "n_samples": 12,
            "seriestitle": "",
            "platformtitle": "",
            "platformtaxa": "",
            "samplestaxa": "",
            "pubmedids": [],
            "projects": [],
            "ftplink": "ftp://ftp.ncbi.nlm.nih.gov/geo/series/GSE313nnn/GSE313531/",
            "geo2r": "no",
            "bioproject": "PRJNA1380128",
        },
    },
}

#: GET https://api.biorxiv.org/details/biorxiv/10.64898/2026.10.28.762453 (abstract cut)
BIORXIV_NEW_PREFIX = {
    "messages": [{"status": "ok", "category": "all"}],
    "collection": [
        {
            "title": "Scalable variant-to-function screens using prime editing "
            "perturb-seq",
            "authors": "De Jonghe, J.; Armas Reyes, M.; Jamieson, C.; "
            "Christensen, J. B.; Opzoomer, J. W.; Taylor-King, J. P.",
            "author_corresponding": "Jake P Taylor-King",
            "author_corresponding_institution": "Relation Therapeutics",
            "doi": "10.64898/2026.10.28.762453",
            "date": "2026-10-28",
            "version": "1",
            "type": "new results",
            "license": "cc_by_nc_nd",
            "category": "genomics",
            "jatsxml": "https://www.biorxiv.org/content/early/2026/10/28/2026.10.28.762453.source.xml",
            "abstract": "Linking genetic variants to their functional "
            "consequences at scale remains a major challenge in human "
            "genetics. Perturb-seq is limited in the variants it can "
            "in ...",
            "published": "NA",
            "server": "bioRxiv",
        }
    ],
}

#: GET https://api.biorxiv.org/details/medrxiv/10.1101/2020.04.14.20062463 (abstracts and authors cut)
MEDRXIV_DETAILS = {
    "messages": [{"status": "ok", "category": "all"}],
    "collection": [
        {
            "title": "COVID-19 Antibody Seroprevalence in Santa Clara County, "
            "California",
            "authors": "Bendavid, E.; Mulaney, B.; Sood, N.; Shah, S.; Ling, E.; "
            "Bromley-Dulfano, R.; La ...",
            "author_corresponding": "Eran Bendavid",
            "author_corresponding_institution": "Stanford University",
            "doi": "10.1101/2020.04.14.20062463",
            "date": "2020-04-17",
            "version": "1",
            "type": "PUBLISHAHEADOFPRINT",
            "license": "cc_by_nc_nd",
            "category": "epidemiology",
            "jatsxml": "https://www.medrxiv.org/content/early/2020/04/17/2020.04.14.20062463.source.xml",
            "abstract": "BackgroundAddressing COVID-19 is a pressing health and "
            "social concern. To date, many epidemic projections and "
            "policies addressing COVID-19 have been designed wi ...",
            "published": "10.1093/ije/dyab010",
            "server": "medRxiv",
        },
        {
            "title": "COVID-19 Antibody Seroprevalence in Santa Clara County, "
            "California",
            "authors": "Bendavid, E.; Mulaney, B.; Sood, N.; Shah, S.; Ling, E.; "
            "Bromley-Dulfano, R.; La ...",
            "author_corresponding": "Eran Bendavid",
            "author_corresponding_institution": "Stanford University",
            "doi": "10.1101/2020.04.14.20062463",
            "date": "2020-04-30",
            "version": "2",
            "type": "PUBLISHAHEADOFPRINT",
            "license": "cc_by_nc_nd",
            "category": "epidemiology",
            "jatsxml": "https://www.medrxiv.org/content/early/2020/04/30/2020.04.14.20062463.source.xml",
            "abstract": "BackgroundAddressing COVID-19 is a pressing health and "
            "social concern. To date, many epidemic projections and "
            "policies addressing COVID-19 have been designed wi ...",
            "published": "10.1093/ije/dyab010",
            "server": "medRxiv",
        },
    ],
}

#: GET https://api.biorxiv.org/details/medrxiv/10.1101/2099.01.01.999999 (a made-up DOI)
MEDRXIV_NOT_FOUND = {"messages": [{"status": "no posts found"}], "collection": []}

#: GET .../europepmc/webservices/rest/search?query=prime editing off-target&format=json&resultType=lite&pageSize=3&cursorMark=*
EUROPEPMC_QUERY = {
    "version": "6.9",
    "hitCount": 28674,
    "nextCursorMark": "AoIIQLFhMyg1NjkwMTkwNg==",
    "nextPageUrl": "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=prime+editing+off-target&cursorMark=AoIIQLFhMyg1NjkwMTkwNg%3D%3D&resultType=lite&pageSize=3&format=json",
    "request": {
        "queryString": "prime editing off-target",
        "resultType": "lite",
        "cursorMark": "*",
        "pageSize": 3,
        "sort": "",
        "synonym": False,
    },
    "resultList": {
        "result": [
            {
                "id": "43015552",
                "source": "MED",
                "pmid": "43015552",
                "doi": "10.1007/978-1-0716-5667-9_16",
                "title": "TAPE-seq: A Cell-Based Method for Genome-Wide "
                "Off-Target Prediction in Prime Editing.",
                "authorString": "Prajogo RC, Han MLB, Lee JK.",
                "journalTitle": "Methods Mol Biol",
                "journalVolume": "3099",
                "pubYear": "2027",
                "journalIssn": "1064-3745; 1940-6029; ",
                "pageInfo": "213-225",
                "pubType": "journal article",
                "isOpenAccess": "N",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 0,
                "hasReferences": "Y",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "N",
                "hasLabsLinks": "N",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2027-01-01",
                "firstIndexDate": "2026-11-12",
            },
            {
                "id": "43015539",
                "source": "MED",
                "pmid": "43015539",
                "doi": "10.1007/978-1-0716-5667-9_3",
                "title": "Design of Highly Efficient pegRNAs with "
                "Minimized Off-Target Effects Using DeepPrime.",
                "authorString": "Lee G, Kim HK.",
                "journalTitle": "Methods Mol Biol",
                "journalVolume": "3099",
                "pubYear": "2027",
                "journalIssn": "1064-3745; 1940-6029; ",
                "pageInfo": "31-40",
                "pubType": "journal article",
                "isOpenAccess": "N",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 0,
                "hasReferences": "Y",
                "hasTextMinedTerms": "N",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "N",
                "hasLabsLinks": "N",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2027-01-01",
                "firstIndexDate": "2026-11-12",
            },
            {
                "id": "43015546",
                "source": "MED",
                "pmid": "43015546",
                "doi": "10.1007/978-1-0716-5667-9_10",
                "title": "All-in-One Prime Editing System for Efficient "
                "Generation and Isolation of Single Edited hiPSC "
                "Clones.",
                "authorString": "Theodore K, Tahir S, Costa BLD, Quinn " "PMJ.",
                "journalTitle": "Methods Mol Biol",
                "journalVolume": "3099",
                "pubYear": "2027",
                "journalIssn": "1064-3745; 1940-6029; ",
                "pageInfo": "133-143",
                "pubType": "journal article",
                "isOpenAccess": "N",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 0,
                "hasReferences": "Y",
                "hasTextMinedTerms": "N",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "N",
                "hasLabsLinks": "N",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2027-01-01",
                "firstIndexDate": "2026-11-12",
            },
        ]
    },
}

#: GET .../search?query=(prime editing) AND SRC:PPR AND PUBLISHER:"bioRxiv"&format=json&resultType=lite&pageSize=3&cursorMark=*
EUROPEPMC_BIORXIV = {
    "version": "6.9",
    "hitCount": 937,
    "nextCursorMark": "AoIIQbn41Cg1NjU2ODgzMw==",
    "nextPageUrl": "https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=%28prime+editing%29+AND+SRC%3APPR+AND+PUBLISHER%3A%22bioRxiv%22&cursorMark=AoIIQbn41Cg1NjU2ODgzMw%3D%3D&resultType=lite&pageSize=3&format=json",
    "request": {
        "queryString": '(prime editing) AND SRC:PPR AND PUBLISHER:"bioRxiv"',
        "resultType": "lite",
        "cursorMark": "*",
        "pageSize": 3,
        "sort": "",
        "synonym": False,
    },
    "resultList": {
        "result": [
            {
                "id": "PPR1353439",
                "source": "PPR",
                "doi": "10.64898/2026.10.28.762453",
                "title": "Scalable variant-to-function screens using prime "
                "editing perturb-seq",
                "authorString": "De Jonghe J, Armas Reyes M, Jamieson C, "
                "Christensen JB, Opzoomer JW, Taylor-King "
                "JP.",
                "pubYear": "2026",
                "pubType": "preprint",
                "bookOrReportDetails": {
                    "publisher": "bioRxiv",
                    "yearOfPublication": 2026,
                },
                "isOpenAccess": "N",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 0,
                "hasReferences": "Y",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "N",
                "hasLabsLinks": "Y",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2026-10-28",
                "firstIndexDate": "2026-10-30",
            },
            {
                "id": "PPR1296332",
                "source": "PPR",
                "fullTextIdList": {"fullTextId": ["PPR1296332"]},
                "doi": "10.64898/2026.08.07.743462",
                "title": "Prime-Editing in  <i>Marchantia paleacea</i>  : "
                "Expanding the Genome-Editing Toolbox in "
                "Bryophytes",
                "authorString": "Danilo B, Quillien A, Rojas-Latorre C, "
                "Nibani Z, Mestre C, Delaux P, "
                "Lauressergues D, Neveu J.",
                "pubYear": "2026",
                "pubType": "preprint",
                "bookOrReportDetails": {
                    "publisher": "bioRxiv",
                    "yearOfPublication": 2026,
                },
                "isOpenAccess": "Y",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 0,
                "hasReferences": "Y",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "Y",
                "hasLabsLinks": "Y",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2026-08-11",
                "firstIndexDate": "2026-08-12",
            },
            {
                "id": "PPR1337988",
                "source": "PPR",
                "doi": "10.64898/2026.10.08.756856",
                "title": "Systematic mapping of enhancers, silencers, and "
                "topological elements with prime editing deletion "
                "screens",
                "authorString": "Cai XS, Montgomery MT, Nagano M, Nisal A, "
                "Gu Z, Chen Z, Obbad K, Rastogi R, Tan Y, "
                "Zeng T, Sheth MU, Xia C, Chiang S, "
                "Kundaje A, Hansen AS, Bintu L, Engreitz "
                "JM.",
                "pubYear": "2026",
                "pubType": "preprint",
                "bookOrReportDetails": {
                    "publisher": "bioRxiv",
                    "yearOfPublication": 2026,
                },
                "isOpenAccess": "N",
                "inEPMC": "N",
                "inPMC": "N",
                "citedByCount": 0,
                "hasReferences": "N",
                "hasTextMinedTerms": "Y",
                "hasDbCrossReferences": "N",
                "hasPDF": "N",
                "hasBook": "N",
                "hasSuppl": "N",
                "hasLabsLinks": "N",
                "hasTMAccessionNumbers": "N",
                "firstPublicationDate": "2026-10-09",
                "firstIndexDate": "2026-10-10",
            },
        ]
    },
}

#: GET .../search?query=DOI:"10.99999/zz-not-a-real-doi-0001"&... (a made-up DOI; pageSize 5 in the recording)
EUROPEPMC_NO_DOI = {
    "version": "6.9",
    "hitCount": 0,
    "request": {
        "queryString": 'DOI:"10.99999/zz-not-a-real-doi-0001"',
        "resultType": "lite",
        "cursorMark": "*",
        "pageSize": 5,
        "sort": "",
        "synonym": False,
    },
    "resultList": {"result": []},
}
