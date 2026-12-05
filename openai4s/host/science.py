"""Schema-normalized access to public scientific databases.

The connectors are deliberately thin: they construct fixed, allowlisted API
URLs, use the existing :mod:`openai4s.webtools` fetch path, and normalize a
small useful subset of each upstream schema.  They do not replace code cells;
their stable records are designed to be looped over and joined inside the
persistent Python kernel.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any, Callable, Mapping


class ScienceConnectorError(RuntimeError):
    """A public API failed or returned a schema the connector cannot trust."""


@dataclass(frozen=True, slots=True)
class ScienceDatabase:
    id: str
    label: str
    description: str
    domains: tuple[str, ...]
    record_type: str
    query_hint: str
    filters: tuple[str, ...] = ()

    def public(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "description": self.description,
            "domains": list(self.domains),
            "record_type": self.record_type,
            "query_hint": self.query_hint,
            "filters": list(self.filters),
        }


DATABASES: tuple[ScienceDatabase, ...] = (
    ScienceDatabase(
        "zenodo",
        "Zenodo datasets",
        "Published dataset records with version DOIs and declared file metadata; "
        "no file download.",
        ("biology", "chemistry", "literature", "ml", "physics"),
        "dataset",
        "Dataset search text or Zenodo query syntax; limit 1-25. "
        "Keep the same query and limit when paging.",
    ),
    ScienceDatabase(
        "uniprot",
        "UniProtKB",
        "Curated and unreviewed protein sequence and function records.",
        ("biology",),
        "protein",
        "UniProt query syntax, accession, gene, protein, or free text.",
        ("organism_id",),
    ),
    ScienceDatabase(
        "pdb",
        "RCSB Protein Data Bank",
        "Experimentally determined biomolecular structure entries.",
        ("biology", "chemistry"),
        "structure",
        "Full-text structure, macromolecule, ligand, or method query.",
    ),
    ScienceDatabase(
        "ensembl",
        "Ensembl",
        "Genome annotations and stable gene/transcript/protein identifiers.",
        ("biology",),
        "genomic_feature",
        "Exact gene symbol; species defaults to homo_sapiens.",
        ("species",),
    ),
    ScienceDatabase(
        "chembl",
        "ChEMBL",
        "Bioactive molecules, drug-like properties, and development phase.",
        ("chemistry", "biology"),
        "molecule",
        "Compound name, ChEMBL id, synonym, or chemical search text.",
    ),
    ScienceDatabase(
        "pubchem",
        "PubChem",
        "Compound identities and computed physicochemical properties.",
        ("chemistry",),
        "compound",
        "Compound name or synonym; exact PUG REST name lookup.",
    ),
    ScienceDatabase(
        "arxiv",
        "arXiv",
        "Open preprints across ML, physics, mathematics, and related fields.",
        ("literature", "ml", "physics"),
        "preprint",
        "arXiv API expression or free text searched across all fields.",
    ),
    ScienceDatabase(
        "openalex",
        "OpenAlex",
        "Scholarly works, authors, concepts, venues, citations, and open access.",
        ("literature", "ml", "physics", "biology", "chemistry"),
        "work",
        "Title, abstract, author, concept, DOI, or general scholarly text.",
        ("year_from", "year_to", "work_type"),
    ),
    ScienceDatabase(
        "string",
        "STRING",
        "Protein-protein interactions, functional associations, and confidence scores.",
        ("biology",),
        "interaction",
        "Protein symbols or identifiers, one per line (e.g. TP53); returns interaction partners.",
        ("species", "required_score", "network_type"),
    ),
    ScienceDatabase(
        "bindingdb",
        "BindingDB",
        "Experimental drug-target binding affinities (Ki, Kd, IC50, EC50) and ligand structures.",
        ("biology", "chemistry"),
        "bioactivity",
        "UniProt accession (e.g. P11802) or PDB ID (e.g. 1T46); returns binding ligands.",
        ("cutoff", "affinity_type"),
    ),
)

_DOMAINS = frozenset({"all", "biology", "chemistry", "literature", "ml", "physics"})
_FILTERS = frozenset(
    {
        "organism_id",
        "species",
        "year_from",
        "year_to",
        "work_type",
        "required_score",
        "network_type",
        "cutoff",
        "affinity_type",
    }
)
_SPECIES = re.compile(r"^[A-Za-z0-9_.-]{1,80}$")
_MAX_RESPONSE_CHARS = 5_000_000

#: Bumped whenever the shape a record is normalized into changes. Two results
#: with the same upstream bytes but different normalization versions are not
#: the same evidence, and without this a reader has no way to tell.
NORMALIZATION_VERSION = 1


class ScienceConnectorService:
    """Query fixed public APIs and return one stable cross-database envelope."""

    def __init__(
        self,
        # A fetch may answer with the content alone, or with a mapping that
        # also describes the raw response bytes. See _retrieve.
        fetch: Callable[[str, str, float, int], str | Mapping[str, Any]] | None = None,
        *,
        stage10: bool = False,
        extra_sources: bool | None = None,
        disabled: frozenset[str] | None = None,
    ) -> None:
        self._fetch = fetch or self._default_fetch
        # Upstream responses observed during the call in flight. Reset per
        # search so one query never inherits another's provenance.
        self._responses: list[dict[str, Any]] = []
        # H-58: what a search left out or could not find, said in the result.
        self._notes: list[str] = []
        # G-116: PubMed, ClinVar and ClinicalTrials.gov are offered unless
        # `OPENAI4S_STAGE10_SCIENTIFIC_CONNECTORS` turns them off; the Stage
        # 10 flag (`stage10`, Artifact recording) still implies them.
        if extra_sources is None:
            from openai4s.host.science_sources import extra_sources_enabled

            extra_sources = extra_sources_enabled()
        self._stage10 = bool(stage10) or bool(extra_sources)
        # G-115: sources a person switched off on the Connectors page are not
        # offered to the agent and are refused when named anyway.
        if disabled is None:
            from openai4s.host.science_sources import disabled_sources

            disabled = disabled_sources()
        self._disabled = frozenset(disabled)

    def _catalog(self) -> tuple[ScienceDatabase, ...]:
        # H-58: Crossref, Europe PMC, bioRxiv, medRxiv and GEO, always offered.
        from openai4s.host.science_more import MORE_DATABASES

        if not self._stage10:
            catalog = DATABASES + MORE_DATABASES
        else:
            from openai4s.host.stage10_science import STAGE10_DATABASES

            catalog = DATABASES + MORE_DATABASES + STAGE10_DATABASES
        return tuple(item for item in catalog if item.id not in self._disabled)

    def note(self, text: str) -> None:
        """Say in this search's result what it left out or could not find."""
        line = _string(text, 500)
        if line and line not in self._notes:
            self._notes.append(line)

    def list_databases(self, domain: str = "all") -> dict[str, Any]:
        selected = str(domain or "all").strip().lower()
        if selected not in _DOMAINS:
            raise ScienceConnectorError(
                f"unknown science domain {selected!r}; choose one of: "
                + ", ".join(sorted(_DOMAINS))
            )
        databases = [
            database.public()
            for database in self._catalog()
            if selected == "all" or selected in database.domains
        ]
        return {
            "domain": selected,
            "count": len(databases),
            "databases": databases,
            "result_schema": {
                "id": "stable source identifier",
                "title": "human-readable record title",
                "url": "canonical public record URL",
                "type": "normalized record kind",
                "attributes": "source-specific typed fields",
            },
        }

    def search(
        self,
        database: str,
        query: str,
        *,
        limit: int = 10,
        cursor: str | None = None,
        filters: Mapping[str, Any] | None = None,
        timeout: float = 30.0,
    ) -> dict[str, Any]:
        database_id = str(database or "").strip().lower()
        if database_id in self._disabled:
            raise ScienceConnectorError(
                f"scientific database {database_id!r} is switched off in "
                "Settings -> Connectors; ask the user to switch it on, or use "
                "another source"
            )
        metadata = {item.id: item for item in self._catalog()}.get(database_id)
        if metadata is None:
            known = ", ".join(item.id for item in self._catalog())
            raise ScienceConnectorError(
                f"unknown scientific database {database_id!r}; choose one of: " + known
            )
        raw_query = str(query or "")
        if database_id == "string":
            # STRING uses line breaks as identifier separators. The prose
            # normalization used by other sources would merge a protein set
            # into one unresolved identifier before the adapter saw it.
            normalized_query = "\n".join(
                " ".join(line.split())
                for line in raw_query.splitlines()
                if line.strip()
            )
        else:
            normalized_query = " ".join(raw_query.split())
        if not normalized_query:
            raise ScienceConnectorError("science query must not be empty")
        if len(normalized_query) > 500:
            raise ScienceConnectorError("science query is limited to 500 characters")
        requested_limit = int(limit)
        if not 1 <= requested_limit <= 50:
            raise ScienceConnectorError("science result limit must be between 1 and 50")
        requested_timeout = float(timeout)
        if not 1 <= requested_timeout <= 120:
            raise ScienceConnectorError(
                "science timeout must be between 1 and 120 seconds"
            )
        clean_filters = self._filters(filters)
        active_filters = {
            key: value
            for key, value in clean_filters.items()
            if value not in (None, "")
        }
        unsupported_filters = sorted(set(active_filters) - set(metadata.filters))
        if unsupported_filters:
            raise ScienceConnectorError(
                f"{metadata.label} does not support filter(s): "
                + ", ".join(unsupported_filters)
            )

        adapter = getattr(self, f"_search_{database_id}", None)
        if adapter is None:
            from openai4s.host.science_more import MORE_SEARCHERS

            more = MORE_SEARCHERS.get(database_id)
            if more is not None:

                def adapter(*args, _search=more):
                    return _search(self, *args)

        if adapter is None and self._stage10:
            from openai4s.host.stage10_science import SEARCHERS

            searcher = SEARCHERS.get(database_id)
            if searcher is not None:

                def adapter(*args, _search=searcher):
                    return _search(self, *args)

        if adapter is None:
            raise ScienceConnectorError(f"unknown scientific database {database_id!r}")
        self._responses = []
        self._notes = []
        retrieved_at = int(time.time() * 1000)
        try:
            results, next_cursor, request_url = adapter(
                normalized_query,
                requested_limit,
                str(cursor or ""),
                active_filters,
                requested_timeout,
            )
        except ScienceConnectorError:
            raise
        except Exception as exc:  # noqa: BLE001 - normalize public API failures
            raise ScienceConnectorError(
                f"{metadata.label} request failed: {type(exc).__name__}: {exc}"
            ) from exc
        responses = list(self._responses)
        self._responses = []
        notes, self._notes = list(self._notes), []
        return {
            "database": database_id,
            "source": metadata.label,
            "query": normalized_query,
            "count": len(results),
            "results": results[:requested_limit],
            "next_cursor": next_cursor or None,
            "request_url": request_url,
            # H-58: what the search left out or could not find, in one line the
            # model and the step card read; absent when there is nothing.
            **({"note": "; ".join(notes)} if notes else {}),
            # The provenance envelope. Without it a retrieved record cannot
            # answer the two questions that decide whether it is evidence:
            # when was this true, and was it the same bytes I am looking at?
            "provenance": {
                "database": database_id,
                "source": metadata.label,
                "retrieved_at": retrieved_at,
                "request_url": request_url,
                "query": normalized_query,
                "filters": dict(active_filters),
                "normalization_version": NORMALIZATION_VERSION,
                "responses": responses,
                "response_sha256": _combined_digest(responses),
            },
        }

    @staticmethod
    def _filters(filters: Mapping[str, Any] | None) -> dict[str, Any]:
        values = dict(filters or {})
        unknown = sorted(set(values) - _FILTERS)
        if unknown:
            raise ScienceConnectorError(
                "unknown science filters: " + ", ".join(unknown)
            )
        for key in ("year_from", "year_to"):
            if key in values and values[key] not in (None, ""):
                try:
                    values[key] = int(values[key])
                except (TypeError, ValueError) as exc:
                    raise ScienceConnectorError(f"{key} must be an integer") from exc
                if not 1000 <= values[key] <= 3000:
                    raise ScienceConnectorError(f"{key} must be between 1000 and 3000")
        if values.get("year_from") and values.get("year_to"):
            if values["year_from"] > values["year_to"]:
                raise ScienceConnectorError("year_from must not exceed year_to")
        if "required_score" in values and values["required_score"] not in (None, ""):
            score = values["required_score"]
            if isinstance(score, bool) or not isinstance(score, (int, str)):
                raise ScienceConnectorError("required_score must be an integer")
            try:
                values["required_score"] = int(score)
            except (TypeError, ValueError) as exc:
                raise ScienceConnectorError(
                    "required_score must be an integer"
                ) from exc
            if not 0 <= values["required_score"] <= 1000:
                raise ScienceConnectorError("required_score must be between 0 and 1000")
        if values.get("network_type") not in (None, "", "functional", "physical"):
            raise ScienceConnectorError("network_type must be functional or physical")
        return values

    @staticmethod
    def _default_fetch(
        url: str, fmt: str, timeout: float, max_chars: int
    ) -> dict[str, Any]:
        from openai4s import webtools

        response = webtools.web_fetch(
            url,
            fmt=fmt,
            timeout=timeout,
            max_chars=max_chars,
        )
        if response.get("truncated"):
            raise ScienceConnectorError("scientific database response exceeded 5 MB")
        return {
            "content": str(response.get("content") or ""),
            "raw_sha256": response.get("raw_sha256"),
            "raw_bytes": response.get("raw_bytes"),
        }

    def _retrieve(
        self, url: str, fmt: str, timeout: float, max_chars: int
    ) -> tuple[str, dict[str, Any] | None]:
        """Fetch, keeping whatever the transport can say about the raw bytes.

        The injectable ``fetch`` may still return a bare string — a caller
        supplying pre-fetched content has no wire bytes to describe — so both
        shapes are accepted and the difference is recorded rather than papered
        over.
        """
        payload = self._fetch(url, fmt, timeout, max_chars)
        if isinstance(payload, Mapping):
            return str(payload.get("content") or ""), dict(payload)
        return str(payload or ""), None

    def _json(
        self,
        url: str,
        timeout: float,
        *,
        allow_empty: bool = False,
        empty_value: Any = None,
    ) -> Any:
        raw, observed = self._retrieve(url, "json", timeout, _MAX_RESPONSE_CHARS)
        self._observe(url, raw, observed)
        if allow_empty and not raw.strip():
            return empty_value
        try:
            return json.loads(raw)
        except (TypeError, ValueError) as exc:
            raise ScienceConnectorError(
                "scientific database returned invalid JSON"
            ) from exc

    def read_json(self, url: str, timeout: float) -> tuple[Any, list[dict[str, Any]]]:
        """Read one fixed JSON endpoint with only its own response receipts.

        For callers outside `search` (a dataset import resolving its exact
        record) that still need the same transport, byte hashing and
        per-operation provenance scope.
        """
        self._responses = []
        try:
            value = self._json(url, timeout)
            return value, list(self._responses)
        finally:
            self._responses = []

    def _text(self, url: str, timeout: float) -> str:
        raw, observed = self._retrieve(url, "text", timeout, _MAX_RESPONSE_CHARS)
        self._observe(url, raw, observed)
        return raw

    def _observe(
        self, url: str, raw: str, observed: Mapping[str, Any] | None = None
    ) -> None:
        """Note what came back, before anything interprets it.

        Every adapter reaches upstream through `_json`/`_text`, so hashing here
        covers all seven sources without one of them having to remember to.

        The hash is of the **response body as received**, which is not what the
        string reaching this function contains. `web_fetch` decodes with
        ``errors="replace"`` — every invalid byte sequence collapses onto the
        same U+FFFD — and for JSON re-serialises through a load/dump round trip
        that discards the original whitespace entirely. Hashing the string
        therefore answered "do these normalise the same", not "are these the
        same bytes we received", and the recorded length was the normalised
        length rather than what arrived. Evidence provenance promises the
        latter.

        When the transport cannot describe the raw bytes — an injected fetch
        that returns a string — the record says so via ``hashed`` instead of
        quietly presenting a content hash as a response hash.

        A search may make several requests (a query then a detail fetch). All
        of them are kept, in order, because a result assembled from two
        responses is only reproducible if both are named.
        """
        payload = raw if isinstance(raw, str) else ""
        digest = str((observed or {}).get("raw_sha256") or "")
        size = (observed or {}).get("raw_bytes")
        if digest and isinstance(size, int):
            entry = {
                "url": _string(url, 4000),
                "sha256": digest,
                "bytes": int(size),
                "hashed": "response_bytes",
            }
        else:
            encoded = payload.encode("utf-8")
            entry = {
                "url": _string(url, 4000),
                "sha256": hashlib.sha256(encoded).hexdigest(),
                "bytes": len(encoded),
                "hashed": "decoded_content",
            }
        self._responses.append(entry)

    def _search_zenodo(self, query, limit, cursor, filters, timeout):
        from openai4s.host.zenodo import search

        return search(self._json, query, limit, cursor, timeout)

    def _search_uniprot(self, query, limit, cursor, filters, timeout):
        del cursor
        expression = query
        organism_id = str(filters.get("organism_id") or "").strip()
        if organism_id:
            if not organism_id.isdigit():
                raise ScienceConnectorError("organism_id must contain digits only")
            expression = f"({query}) AND (organism_id:{organism_id})"
        params = urllib.parse.urlencode(
            {
                "query": expression,
                "format": "json",
                "size": limit,
                "fields": (
                    "accession,id,protein_name,gene_names,organism_name,"
                    "organism_id,length,reviewed"
                ),
            }
        )
        url = f"https://rest.uniprot.org/uniprotkb/search?{params}"
        payload = self._json(url, timeout)
        rows = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ScienceConnectorError("UniProt returned an unexpected result schema")
        results = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            accession = _string(row.get("primaryAccession"))
            if not accession:
                continue
            protein = row.get("proteinDescription") or {}
            recommended = protein.get("recommendedName") or {}
            full_name = recommended.get("fullName") or {}
            title = _string(full_name.get("value")) or _string(row.get("uniProtkbId"))
            genes = []
            for gene in row.get("genes") or []:
                value = _nested(gene, "geneName", "value")
                if value:
                    genes.append(_string(value))
            organism = row.get("organism") or {}
            results.append(
                _record(
                    accession,
                    title or accession,
                    f"https://www.uniprot.org/uniprotkb/{urllib.parse.quote(accession)}",
                    "protein",
                    {
                        "entry_name": _string(row.get("uniProtkbId")),
                        "gene_names": genes[:10],
                        "organism": _string(organism.get("scientificName")),
                        "taxon_id": organism.get("taxonId"),
                        "length": _nested(row, "sequence", "length"),
                        "entry_type": _string(row.get("entryType")),
                    },
                )
            )
        return results, "", url

    def _search_pdb(self, query, limit, cursor, filters, timeout):
        del cursor, filters
        request = {
            "query": {
                "type": "terminal",
                "service": "full_text",
                "parameters": {"value": query},
            },
            "return_type": "entry",
            "request_options": {"paginate": {"start": 0, "rows": limit}},
        }
        encoded = urllib.parse.quote(json.dumps(request, separators=(",", ":")))
        url = f"https://search.rcsb.org/rcsbsearch/v2/query?json={encoded}"
        payload = self._json(url, timeout, allow_empty=True)
        if payload is None:
            return [], "", url
        rows = payload.get("result_set") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ScienceConnectorError("RCSB PDB returned an unexpected result schema")
        results = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            identifier = _string(row.get("identifier")).upper()
            if not identifier:
                continue
            results.append(
                _record(
                    identifier,
                    f"PDB {identifier}",
                    f"https://www.rcsb.org/structure/{urllib.parse.quote(identifier)}",
                    "structure",
                    {"score": row.get("score")},
                )
            )
        return results, "", url

    def _search_ensembl(self, query, limit, cursor, filters, timeout):
        del cursor
        species = str(filters.get("species") or "homo_sapiens").strip().lower()
        if not _SPECIES.fullmatch(species):
            raise ScienceConnectorError("species must be an Ensembl species slug")
        url = (
            "https://rest.ensembl.org/xrefs/symbol/"
            f"{urllib.parse.quote(species)}/{urllib.parse.quote(query, safe='')}"
            "?content-type=application/json"
        )
        rows = self._json(url, timeout)
        if not isinstance(rows, list):
            raise ScienceConnectorError("Ensembl returned an unexpected result schema")
        results = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            identifier = _string(row.get("id"))
            if not identifier:
                continue
            results.append(
                _record(
                    identifier,
                    query,
                    f"https://www.ensembl.org/id/{urllib.parse.quote(identifier)}",
                    "genomic_feature",
                    {
                        "species": species,
                        "feature_type": _string(row.get("type")),
                    },
                )
            )
        return results, "", url

    def _search_chembl(self, query, limit, cursor, filters, timeout):
        del cursor, filters
        params = urllib.parse.urlencode({"q": query, "limit": limit})
        url = f"https://www.ebi.ac.uk/chembl/api/data/molecule/search.json?{params}"
        payload = self._json(url, timeout)
        rows = payload.get("molecules") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ScienceConnectorError("ChEMBL returned an unexpected result schema")
        results = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            identifier = _string(row.get("molecule_chembl_id"))
            if not identifier:
                continue
            properties = row.get("molecule_properties") or {}
            structures = row.get("molecule_structures") or {}
            results.append(
                _record(
                    identifier,
                    _string(row.get("pref_name")) or identifier,
                    f"https://www.ebi.ac.uk/chembl/explore/compound/{urllib.parse.quote(identifier)}",
                    "molecule",
                    {
                        "molecule_type": _string(row.get("molecule_type")),
                        "max_phase": row.get("max_phase"),
                        "molecular_formula": _string(properties.get("full_molformula")),
                        "molecular_weight": _number(properties.get("full_mwt")),
                        "alogp": _number(properties.get("alogp")),
                        "canonical_smiles": _string(
                            structures.get("canonical_smiles"), 2000
                        ),
                    },
                )
            )
        return results, "", url

    def _search_pubchem(self, query, limit, cursor, filters, timeout):
        del cursor, filters
        properties = (
            "Title,MolecularFormula,MolecularWeight,ConnectivitySMILES,"
            "SMILES,InChIKey,XLogP,HBondDonorCount,HBondAcceptorCount"
        )
        url = (
            "https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/"
            f"{urllib.parse.quote(query, safe='')}/property/{properties}/JSON"
        )
        payload = self._json(url, timeout)
        table = payload.get("PropertyTable") if isinstance(payload, dict) else None
        rows = table.get("Properties") if isinstance(table, dict) else None
        if not isinstance(rows, list):
            raise ScienceConnectorError("PubChem returned an unexpected result schema")
        results = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            identifier = str(row.get("CID") or "").strip()
            if not identifier:
                continue
            results.append(
                _record(
                    identifier,
                    _string(row.get("Title")) or f"PubChem CID {identifier}",
                    f"https://pubchem.ncbi.nlm.nih.gov/compound/{identifier}",
                    "compound",
                    {
                        "molecular_formula": _string(row.get("MolecularFormula")),
                        "molecular_weight": _number(row.get("MolecularWeight")),
                        "canonical_smiles": _string(row.get("ConnectivitySMILES")),
                        "isomeric_smiles": _string(row.get("SMILES")),
                        "inchikey": _string(row.get("InChIKey")),
                        "xlogp": _number(row.get("XLogP")),
                        "h_bond_donors": row.get("HBondDonorCount"),
                        "h_bond_acceptors": row.get("HBondAcceptorCount"),
                    },
                )
            )
        return results, "", url

    def _search_arxiv(self, query, limit, cursor, filters, timeout):
        del filters
        start = 0
        if cursor:
            try:
                start = max(0, int(cursor))
            except ValueError as exc:
                raise ScienceConnectorError(
                    "arXiv cursor must be a non-negative integer"
                ) from exc
        expression = (
            query
            if re.search(r"\b(?:all|ti|au|abs|cat|id):", query)
            else f"all:{query}"
        )
        params = urllib.parse.urlencode(
            {
                "search_query": expression,
                "start": start,
                "max_results": limit,
                "sortBy": "relevance",
            }
        )
        url = f"https://export.arxiv.org/api/query?{params}"
        raw = self._text(url, timeout)
        try:
            root = ET.fromstring(raw)
        except ET.ParseError as exc:
            raise ScienceConnectorError("arXiv returned invalid Atom XML") from exc
        atom = "{http://www.w3.org/2005/Atom}"
        arxiv = "{http://arxiv.org/schemas/atom}"
        results = []
        for entry in root.findall(f"{atom}entry")[:limit]:
            record_url = _element_text(entry, f"{atom}id")
            identifier = record_url.rsplit("/", 1)[-1]
            if not identifier:
                continue
            authors = [
                _element_text(author, f"{atom}name")
                for author in entry.findall(f"{atom}author")
            ]
            categories = [
                _string(category.attrib.get("term"))
                for category in entry.findall(f"{atom}category")
                if category.attrib.get("term")
            ]
            results.append(
                _record(
                    identifier,
                    _element_text(entry, f"{atom}title") or identifier,
                    record_url or f"https://arxiv.org/abs/{identifier}",
                    "preprint",
                    {
                        "authors": authors[:50],
                        "published": _element_text(entry, f"{atom}published"),
                        "updated": _element_text(entry, f"{atom}updated"),
                        "categories": categories,
                        "doi": _element_text(entry, f"{arxiv}doi"),
                        "abstract": _element_text(entry, f"{atom}summary", 4000),
                    },
                )
            )
        next_cursor = str(start + len(results)) if len(results) == limit else ""
        return results, next_cursor, url

    def _search_openalex(self, query, limit, cursor, filters, timeout):
        params: dict[str, Any] = {
            "search": query,
            "per-page": limit,
            "cursor": cursor or "*",
        }
        clauses = []
        if filters.get("year_from"):
            clauses.append(f"from_publication_date:{filters['year_from']}-01-01")
        if filters.get("year_to"):
            clauses.append(f"to_publication_date:{filters['year_to']}-12-31")
        work_type = str(filters.get("work_type") or "").strip()
        if work_type:
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,50}", work_type):
                raise ScienceConnectorError("work_type contains unsupported characters")
            clauses.append(f"type:{work_type}")
        if clauses:
            params["filter"] = ",".join(clauses)
        url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
        payload = self._json(url, timeout)
        rows = payload.get("results") if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ScienceConnectorError("OpenAlex returned an unexpected result schema")
        results = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            identifier_url = _string(row.get("id"))
            identifier = identifier_url.rsplit("/", 1)[-1]
            if not identifier:
                continue
            authors = []
            for authorship in row.get("authorships") or []:
                name = _nested(authorship, "author", "display_name")
                if name:
                    authors.append(_string(name))
            concepts = [
                _string(concept.get("display_name"))
                for concept in (row.get("concepts") or [])[:10]
                if isinstance(concept, dict) and concept.get("display_name")
            ]
            doi = _string(row.get("doi"))
            results.append(
                _record(
                    identifier,
                    _string(row.get("display_name")) or identifier,
                    doi or identifier_url,
                    "work",
                    {
                        "doi": doi,
                        "publication_year": row.get("publication_year"),
                        "work_type": _string(row.get("type")),
                        "authors": authors[:50],
                        "concepts": concepts,
                        "cited_by_count": row.get("cited_by_count"),
                        "is_open_access": _nested(row, "open_access", "is_oa"),
                        "language": _string(row.get("language")),
                    },
                )
            )
        meta = payload.get("meta") or {}
        next_cursor = _string(meta.get("next_cursor"), 2000)
        return results, next_cursor, url

    def _search_string(self, query, limit, cursor, filters, timeout):
        del cursor
        species_raw = str(filters.get("species", "9606")).strip().lower()
        species_map = {
            "homo_sapiens": "9606",
            "human": "9606",
            "mus_musculus": "10090",
            "mouse": "10090",
            "rattus_norvegicus": "10116",
            "rat": "10116",
            "danio_rerio": "7955",
            "zebrafish": "7955",
            "drosophila_melanogaster": "7227",
            "fruitfly": "7227",
            "caenorhabditis_elegans": "6239",
            "worm": "6239",
            "saccharomyces_cerevisiae": "4932",
            "yeast": "4932",
        }
        species_id = species_map.get(species_raw, species_raw)
        if not re.fullmatch(r"[1-9][0-9]{0,79}", species_id):
            raise ScienceConnectorError(
                f"species {species_raw!r} is not a valid NCBI taxonomy id or known species slug"
            )

        network_type = filters.get("network_type") or "functional"
        params: dict[str, Any] = {
            "identifiers": query,
            "species": species_id,
            "limit": limit,
            "network_type": network_type,
            "caller_identity": "OpenAI4S",
        }
        if "required_score" in filters and filters["required_score"] not in (None, ""):
            params["required_score"] = filters["required_score"]

        encoded = urllib.parse.urlencode(params)
        url = f"https://string-db.org/api/json/interaction_partners?{encoded}"
        payload = self._json(url, timeout)
        if not isinstance(payload, list):
            raise ScienceConnectorError("STRING returned an unexpected result schema")

        results = []
        for row in payload[:limit]:
            if not isinstance(row, dict):
                continue
            string_id_a = _string(row.get("stringId_A"))
            string_id_b = _string(row.get("stringId_B"))
            if not string_id_a or not string_id_b:
                continue
            partner = _string(row.get("preferredName_B"))
            # An undirected interaction is identified by both stable STRING
            # endpoints, independently of labels or query orientation.
            identifier = "--".join(sorted((string_id_a, string_id_b)))
            source_name = _string(row.get("preferredName_A")) or string_id_a
            score = _string_score(row, "score")
            score_str = f" (score: {score:.3f})" if score is not None else ""
            title = f"Interaction: {source_name} - {partner or string_id_b}{score_str}"
            canonical_url = f"https://string-db.org/network/{urllib.parse.quote(string_id_a, safe='')}"
            if network_type == "physical":
                canonical_url += "?network_type=physical"
            results.append(
                _record(
                    identifier,
                    title,
                    canonical_url,
                    "interaction",
                    {
                        "source_protein": source_name,
                        "partner_protein": partner or None,
                        "partner_string_id": string_id_b,
                        "source_string_id": string_id_a,
                        "network_type": network_type,
                        "score": score,
                        "experimental_score": _string_score(row, "escore"),
                        "database_score": _string_score(row, "dscore"),
                        "textmining_score": _string_score(row, "tscore"),
                        "coexpression_score": _string_score(row, "ascore"),
                        "neighborhood_score": _string_score(row, "nscore"),
                        "fusion_score": _string_score(row, "fscore"),
                        "phylogenetic_score": _string_score(row, "pscore"),
                        "taxon_id": row.get("ncbiTaxonId"),
                    },
                )
            )
        return results, "", url

    def _search_bindingdb(self, query, limit, cursor, filters, timeout):
        del cursor
        cutoff_raw = filters.get("cutoff")
        cutoff: int | float = 100
        if cutoff_raw not in (None, ""):
            try:
                if isinstance(cutoff_raw, bool):
                    raise ValueError
                cutoff_val = float(cutoff_raw)
                if cutoff_val <= 0 or not math.isfinite(cutoff_val):
                    raise ValueError
                cutoff = int(cutoff_val) if cutoff_val.is_integer() else cutoff_val
            except (TypeError, ValueError, OverflowError):
                raise ScienceConnectorError("cutoff must be a positive number in nM")

        affinity_type_filter = str(filters.get("affinity_type", "")).strip().upper()
        if affinity_type_filter and affinity_type_filter not in {
            "KI",
            "IC50",
            "KD",
            "EC50",
        }:
            raise ScienceConnectorError(
                "affinity_type must be one of: Ki, IC50, Kd, EC50"
            )

        clean_query = query.strip()
        is_pdb = bool(re.fullmatch(r"[0-9][A-Za-z0-9]{3}", clean_query))
        if is_pdb:
            params = urllib.parse.urlencode(
                {
                    "pdb": clean_query.upper(),
                    "cutoff": cutoff,
                    "identity": 100,
                    "response": "application/json",
                }
            )
            url = f"https://www.bindingdb.org/rest/getLigandsByPDBs?{params}"
            container_key = "getLindsByPDBsResponse"
        else:
            params = urllib.parse.urlencode(
                {
                    "uniprot": clean_query,
                    "cutoff": cutoff,
                    "response": "application/json",
                }
            )
            url = f"https://www.bindingdb.org/rest/getLigandsByUniprots?{params}"
            container_key = "getLindsByUniprotsResponse"

        # BindingDB documents a blank body for no matches. Keep it distinct
        # from JSON null or a broken envelope, and retain the response digest.
        payload = self._json(
            url,
            timeout,
            allow_empty=True,
            empty_value={container_key: {"affinities": []}},
        )
        if not isinstance(payload, dict):
            raise ScienceConnectorError(
                "BindingDB returned an unexpected result schema"
            )

        resp_obj = payload.get(container_key)
        if not isinstance(resp_obj, dict):
            raise ScienceConnectorError(
                "BindingDB returned an unexpected result schema"
            )

        affinities = resp_obj.get("affinities")
        if isinstance(affinities, dict):
            affinities = [affinities]
        elif not isinstance(affinities, list):
            raise ScienceConnectorError(
                "BindingDB returned an unexpected result schema"
            )

        results = []
        for row in affinities:
            if len(results) >= limit:
                break
            if not isinstance(row, dict):
                raise ScienceConnectorError(
                    "BindingDB returned an unexpected result schema"
                )
            monomer_id = _string(row.get("monomerid"))
            if not monomer_id:
                continue
            aff_type = _string(row.get("affinity_type"))
            if affinity_type_filter and aff_type.upper() != affinity_type_filter:
                continue

            target_name = _string(row.get("query"))
            # A SMILES string is a chemical identity, so the prose helper's
            # 500-character truncation would silently change the molecule.
            smile = row.get("smile")
            if smile is not None and not isinstance(smile, str):
                raise ScienceConnectorError(
                    "BindingDB returned an unexpected SMILES schema"
                )
            aff_raw, aff_val = _bindingdb_affinity(row.get("affinity"))
            pmid = _string(row.get("pmid"))
            doi = _string(row.get("doi"))

            aff_desc = f" ({aff_type}: {aff_raw} nM)" if aff_type and aff_raw else ""
            title = f"BindingDB {monomer_id}{aff_desc} - {target_name or query}"
            canonical_url = (
                f"https://www.bindingdb.org/bind/chemsearch/marvin/MolStructure.jsp?monomerid="
                f"{urllib.parse.quote(monomer_id)}"
            )

            results.append(
                _record(
                    monomer_id,
                    title,
                    canonical_url,
                    "bioactivity",
                    {
                        "target_name": target_name,
                        "monomer_id": monomer_id,
                        "smiles": smile,
                        "affinity_type": aff_type,
                        "affinity_value": aff_val,
                        "affinity_raw": aff_raw,
                        "pmid": pmid,
                        "doi": doi,
                    },
                )
            )
        return results, "", url


def _bindingdb_affinity(value: Any) -> tuple[str, float | int | None]:
    """Keep qualified measurements as raw evidence, never exact numbers."""
    if value in (None, ""):
        return "", None
    error = "BindingDB affinity must be a finite nonnegative measurement in nM"
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ScienceConnectorError(error)
    raw = str(value).strip()
    match = re.fullmatch(
        r"([<>]=?|[=~≤≥≈])?\s*([+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)",
        raw,
    )
    if match is None:
        raise ScienceConnectorError(error)
    number = float(match[2])
    if not math.isfinite(number) or number < 0:
        raise ScienceConnectorError(error)
    if match[1] and match[1] != "=":
        return raw, None
    return raw, int(number) if number.is_integer() else number


def _string_score(row: Mapping[str, Any], field: str) -> float | int | None:
    """Validate STRING confidence without turning missing evidence into zero."""
    value = row.get(field)
    if value in (None, ""):
        return None
    error = f"STRING {field} must be a finite confidence score between 0 and 1"
    if isinstance(value, bool):
        raise ScienceConnectorError(error)
    try:
        score = float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ScienceConnectorError(error) from exc
    # The closed interval also excludes NaN and infinities, which Python's
    # permissive JSON encoder would otherwise publish as invalid JSON tokens.
    if not 0 <= score <= 1:
        raise ScienceConnectorError(error)
    return int(score) if score.is_integer() else score


def _combined_digest(responses: list[dict[str, Any]]) -> str | None:
    """One hash over every upstream response a search consumed.

    A single value the caller can carry on a derived artifact, in the order the
    requests were made -- reordering them would be a different retrieval and
    must not hash the same.
    """
    if not responses:
        return None
    if len(responses) == 1:
        return str(responses[0].get("sha256") or "") or None
    joined = "|".join(str(item.get("sha256") or "") for item in responses)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def _record(
    identifier: str,
    title: str,
    url: str,
    record_type: str,
    attributes: Mapping[str, Any],
) -> dict[str, Any]:
    return {
        "id": _string(identifier, 500),
        "title": _string(title, 1000),
        "url": _string(url, 4000),
        "type": record_type,
        "attributes": {
            key: value
            for key, value in attributes.items()
            if value not in (None, "", [], {})
        },
    }


def _string(value: Any, limit: int = 500) -> str:
    return " ".join(str(value or "").split())[:limit]


def _number(value: Any) -> float | int | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return int(number) if number.is_integer() else number


def _nested(value: Any, *keys: str) -> Any:
    current = value
    for key in keys:
        if not isinstance(current, Mapping):
            return None
        current = current.get(key)
    return current


def _element_text(parent: ET.Element, path: str, limit: int = 1000) -> str:
    element = parent.find(path)
    return _string(element.text if element is not None else "", limit)


__all__ = [
    "DATABASES",
    "ScienceConnectorError",
    "ScienceConnectorService",
    "ScienceDatabase",
]
