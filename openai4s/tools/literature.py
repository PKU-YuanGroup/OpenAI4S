"""Native literature tools: batch DOI verification and batch document reads."""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.taxonomy import resource_key


def _fixed_host_fetch(runtime: Any) -> Any:
    """The Host's guarded fetch, refusing a fixed host the user switched off.

    These tools choose their own destinations (Crossref, DataCite, doi.org,
    Europe PMC, bioRxiv), so they never raise the domain approval card. Under egress
    mode ``ask`` a host outside the enabled categories is therefore refused
    here, naming the setting, instead of being reached unasked.
    """

    from openai4s import egress

    def refusal(host: str) -> str:
        return (
            f"{host} is outside the network categories switched on "
            "in Settings -> Network (Literature & preprints); switch it on, "
            "or read the page with web_fetch, which can ask."
        )

    def refuse_hop(host: str) -> None:
        # R1-NET-3: a redirect to such a host is refused like a first request.
        raise egress.EgressBlocked(
            f"redirected to {host}, not followed: " + refusal(host)
        )

    def fetch(url: str, **options: Any) -> Any:
        # The answer web_fetch's approval card would ask about, for this URL.
        host = egress.ask_host_for_call("web_fetch", [{"url": url}])
        if host:
            return {"error": refusal(host)}
        with egress.redirect_hops_decided_by(refuse_hop):
            try:
                return runtime.fetch_web(url, **options)
            except egress.EgressBlocked as error:
                return {"error": str(error)}

    return fetch


class VerifyDoisTool(Tool):
    """H-68 / H-70: every DOI of a reference list checked in one call."""

    name = "verify_dois"
    host_method = "verify_dois"
    description = (
        "Check up to 100 DOIs in one call against their registration records "
        "(Crossref, then DataCite, then doi.org): per DOI whether it is "
        "registered, its title, "
        "year, journal and type, and whether it was retracted, corrected or "
        "has an expression of concern. When you check a reference someone "
        "cited, put it in `references` as {doi, title, first_author, year} "
        "instead of in `dois`, so a DOI whose record has another title, first "
        "author or year is reported as MISMATCH. Rows come back in order: "
        "`dois` first, then `references`."
    )
    parameters = {
        "properties": {
            "dois": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 300},
                "maxItems": 100,
                "description": "DOIs, bare or as doi.org links.",
            },
            # R1-LIT-22: cited references in their own typed array. R1-LIT-17
            # put them in `dois` through an untyped item node (DOI or
            # object), which no provider had been sent before.
            "references": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "doi": {"type": "string", "minLength": 1, "maxLength": 300},
                        "title": {"type": "string", "maxLength": 1000},
                        "first_author": {"type": "string", "maxLength": 300},
                        "year": {"type": "integer", "minimum": 1500, "maximum": 2100},
                    },
                    "required": ["doi"],
                    "additionalProperties": False,
                },
                "maxItems": 100,
                "description": "Cited references to compare with each DOI's "
                "record: {doi, title, first_author, year}.",
            },
            "timeout": {
                "type": "number",
                "minimum": 1,
                "maximum": 120,
                "description": "Seconds per request (default 30).",
            },
        },
        "required": [],
    }
    needs_network = True
    screen_untrusted_output = True
    # Fixed destinations (Crossref's and DataCite's REST APIs and the doi.org
    # resolver), read only, like `science_search`; every request still passes
    # the egress allowlist and the SSRF guard in the Host's fetch.
    requires_approval = False
    output_limit = 30_000
    permission_target_default = "api.crossref.org"

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        return (
            resource_key("network", "api.crossref.org"),
            resource_key("network", "api.datacite.org"),
            resource_key("network", "doi.org"),
        )

    def validation_error(self, arguments: Any) -> str | None:
        error = super().validation_error(arguments)
        if error is not None or not isinstance(arguments, dict):
            return error
        count = len(arguments.get("dois") or []) + len(
            arguments.get("references") or []
        )
        if not count:
            return "invalid arguments: give at least one DOI in `dois` or `references`"
        if count > 100:
            return (
                f"invalid arguments: at most 100 DOIs and references together; "
                f"got {count}"
            )
        return None

    def execute(self, runtime: Any, arguments: dict) -> dict:
        from openai4s.host.literature import verify_dois

        try:
            # `dois` may also hold reference objects when a Cell calls
            # `host.verify_dois` (the facade sends one mixed list there).
            return verify_dois(
                [*(arguments.get("dois") or []), *(arguments.get("references") or [])],
                fetch=_fixed_host_fetch(runtime),
                timeout=float(arguments.get("timeout") or 30),
            )
        except Exception as error:  # noqa: BLE001 - the soft-fail contract
            return {"error": f"verify_dois: {error}"}

    def render_observation(self, result: Any) -> str | None:
        """One table row per DOI, with the retraction / correction column."""

        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            return None
        from openai4s.host.literature import (
            citation_line,
            notice_line,
            published_line,
            status_cell,
        )

        mismatched = int(result.get("mismatched") or 0)
        notices = sum(
            1 for row in result["results"] if isinstance(row, dict) and notice_line(row)
        )
        unread = sum(
            1
            for row in result["results"]
            if isinstance(row, dict)
            and row.get("registered") is True
            and row.get("retraction") == "unknown"
        )
        count = int(result.get("count") or 0)
        lines = [
            f"{count} DOI{'' if count == 1 else 's'}: {result.get('registered', 0)} "
            f"registered, {result.get('not_registered', 0)} not registered, "
            f"{result.get('unverified', 0)} could not be checked; "
            f"{result.get('retracted', 0)} retracted or withdrawn, "
            f"{result.get('concern_or_corrected', 0)} corrected or under an "
            "expression of concern"
            + (
                f"; the retraction status of {unread} registered DOI(s) was "
                "not read (see the column)"
                if unread
                else ""
            )
            + (
                f"; {mismatched} not matching the reference given: the DOI's "
                "record has a different title, first author or year (MISMATCH; "
                "see the last column)"
                if mismatched
                else ""
            )
            + (
                f"; {notices} DOI(s) are notices (a retraction, a correction) "
                "for another work, not the work itself (see the last column)."
                if notices
                else "."
            ),
            "",
            "| DOI | registered | year | journal | title | first author | "
            "retraction / correction | verified by |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for row in result["results"]:
            if not isinstance(row, dict):
                continue
            registered = {True: "yes", False: "NO", None: "?"}.get(
                row.get("registered"), "?"
            )
            if row.get("citation") == "mismatch":
                registered = "MISMATCH"
            title = str(row.get("title") or "")
            if len(title) > 90:
                title = title[:89] + "…"
            how = row.get("verified_by") or ""
            if row.get("error"):
                how = f"{how}: {row['error']}" if how else str(row["error"])
            elif row.get("note"):
                how = f"{how}: {row['note']}"
            if notice_line(row):
                how += f" (this is a {notice_line(row)})"
            if published_line(row):
                how += f" ({published_line(row)})"
            if row.get("citation") == "mismatch":
                how += f" (MISMATCH with the reference: {citation_line(row)})"
            elif row.get("citation"):
                how += f" (citation {row['citation']})"
            cells = [
                str(row.get("doi") or ""),
                registered,
                str(row.get("year") or ""),
                str(row.get("journal") or ""),
                title,
                str(row.get("first_author") or ""),
                status_cell(row),
                how,
            ]
            lines.append("| " + " | ".join(c.replace("|", "/") for c in cells) + " |")
        return "\n".join(lines)


def _cell(value: Any, width: int = 80) -> str:
    text = " ".join(str(value or "").split()).replace("|", "/")
    return text if len(text) <= width else text[: width - 1] + "…"


class WebFetchManyTool(Tool):
    """H-68 / H-72: many documents in one call, one summary row each."""

    name = "web_fetch_many"
    host_method = "web_fetch_many"
    description = (
        "Read up to 20 papers or pages in one call and get one row per "
        "document. `dois`: the open-access full text (Europe PMC, PMC, "
        "bioRxiv/medRxiv), else the abstract, with section headings. `urls`: "
        "each page through web_fetch. `find`: terms to count and quote in "
        "each text, to compare papers (e.g. which methods each used)."
    )
    parameters = {
        "properties": {
            "dois": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 300},
                "minItems": 1,
                "maxItems": 20,
                "description": "Papers by DOI; the open-access text is found for you.",
            },
            "urls": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 2000},
                "minItems": 1,
                "maxItems": 20,
                "description": "Pages or API URLs, each read like web_fetch.",
            },
            "find": {
                "type": "array",
                "items": {"type": "string", "minLength": 2, "maxLength": 100},
                "minItems": 1,
                "maxItems": 10,
                "description": (
                    "Terms to look for in every text: each row gets the count "
                    "and a few short quotes per term."
                ),
            },
            "summary": {
                "type": "boolean",
                "description": (
                    "true (default): one row per document. false: also the "
                    "text, up to max_chars each."
                ),
            },
            "max_chars": {
                "type": "integer",
                "minimum": 200,
                "maximum": 400000,
                "description": "With summary=false, text kept per document.",
            },
            "timeout": {
                "type": "number",
                "minimum": 1,
                "maximum": 120,
                "description": "Seconds per request (default 30).",
            },
        },
        "required": [],
    }
    needs_network = True
    screen_untrusted_output = True
    # The DOI form reads fixed open-access hosts (Europe PMC, NCBI, bioRxiv),
    # like verify_dois. The URL form calls web_fetch once per URL through the
    # Host envelope, so each URL gets web_fetch's own permission and egress
    # decision (and approval card) -- this tool adds no way around them.
    requires_approval = False
    output_limit = 30_000
    permission_target_default = "www.ebi.ac.uk"

    def validation_error(self, arguments: Any) -> str | None:
        error = super().validation_error(arguments)
        if error is not None:
            return error
        if not isinstance(arguments, dict):
            return "invalid arguments"
        if not (arguments.get("dois") or arguments.get("urls")):
            return "give `dois` or `urls` (or both)"
        return None

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        keys = [
            resource_key("network", "www.ebi.ac.uk"),
            resource_key("network", "eutils.ncbi.nlm.nih.gov"),
            resource_key("network", "api.biorxiv.org"),
        ]
        if isinstance(arguments, dict):
            from openai4s import webtools

            for url in arguments.get("urls") or []:
                # The host, as web_fetch names it for the same URL (R9-RULE-1).
                host = webtools.rule_target(str(url))
                keys.append(resource_key("network", host))
        return tuple(dict.fromkeys(keys))

    def execute(self, runtime: Any, arguments: dict) -> dict:
        from openai4s.host import fulltext

        find = [str(t) for t in arguments.get("find") or []]
        summary = arguments.get("summary") is not False
        max_chars = int(arguments.get("max_chars") or 20_000)
        timeout = float(arguments.get("timeout") or 30)
        try:
            result: dict[str, Any] = {"results": []}
            if arguments.get("dois"):
                result = fulltext.fetch_documents(
                    arguments["dois"],
                    fetch=_fixed_host_fetch(runtime),
                    find=find,
                    summary=summary,
                    max_chars=max_chars,
                    timeout=timeout,
                )
                if "error" in result:
                    return result
            urls = list(arguments.get("urls") or [])
            if len(urls) > fulltext.MAX_DOCUMENTS:
                return {"error": f"at most {fulltext.MAX_DOCUMENTS} URLs per call"}
            rows = list(result.get("results") or [])
            # One at a time: each nested web_fetch is its own envelope (and
            # possibly its own approval card), and the envelope's action
            # context is per thread.
            for url in urls:
                try:
                    answer = runtime.call_host(
                        "web_fetch",
                        {
                            "url": url,
                            "format": "markdown",
                            "max_chars": fulltext.MAX_TEXT_CHARS,
                            "timeout": timeout,
                        },
                    )
                except Exception as error:  # noqa: BLE001 - one URL's answer
                    answer = {"error": str(error)}
                rows.append(
                    fulltext.url_row(
                        url, answer, find=find, summary=summary, max_chars=max_chars
                    )
                )
            return fulltext.summarize(rows, find)
        except Exception as error:  # noqa: BLE001 - the soft-fail contract
            return {"error": f"web_fetch_many: {error}"}

    def render_observation(self, result: Any) -> str | None:
        """One row per document; quotes for the `find` terms; texts if asked."""

        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            return None
        from openai4s.host.literature import published_line

        rows = [r for r in result["results"] if isinstance(r, dict)]
        terms = [str(t) for t in result.get("find") or []]
        cut = sum(1 for r in rows if r.get("truncated"))
        pages = int(result.get("pages") or 0)
        lines = [
            f"{len(rows)} document{'' if len(rows) == 1 else 's'}: "
            f"{result.get('full_text', 0)} full text, "
            f"{result.get('abstract_only', 0)} abstract only, "
            f"{pages} web page{'' if pages == 1 else 's'}, {result.get('none', 0)} "
            "with no text"
            + (f"; {cut} text(s) cut (see the text column)." if cut else "."),
            "",
            "| # | document | text | source | year | journal | title | sections"
            + "".join(f" | {_cell(t, 30)}" for t in terms)
            + " |",
            "|---" * (8 + len(terms)) + "|",
        ]
        for index, row in enumerate(rows, 1):
            level = str(row.get("text_level") or "none")
            if row.get("chars"):
                level += f" ({row['chars']:,} chars)"
            if row.get("truncated"):
                # R1-LIT-15: where the text this row holds stops, of how much.
                total = int(row.get("total_chars") or 0)
                if "returned_chars" in row:
                    level += (
                        f"; text cut at {int(row['returned_chars']):,} of "
                        f"{total:,} chars"
                    )
                if "read_chars" in row:
                    level += (
                        f"; `find` read {int(row['read_chars']):,} of {total:,} chars"
                    )
            if row.get("error"):
                level += f": {row['error']}"
            elif row.get("text_level") != "full_text" and row.get("tried"):
                level += "; tried " + "; ".join(row["tried"][:3])
            if published_line(row):
                # R1-LIT-14: the journal version, without replacing the row.
                level = f"{published_line(row)}; {level}"
            cells = [
                str(index),
                _cell(row.get("doi") or row.get("url"), 60),
                _cell(level, 160),
                _cell(row.get("source")),
                _cell(row.get("year")),
                _cell(row.get("journal"), 40),
                _cell(row.get("title"), 80),
                _cell("; ".join(row.get("sections") or []), 120),
            ]
            for term in terms:
                hit = (row.get("matches") or {}).get(term) or {}
                cells.append(str(hit.get("count", "")))
            lines.append("| " + " | ".join(cells) + " |")

        budget = self.output_limit - 200
        quotes: list[str] = []
        for index, row in enumerate(rows, 1):
            for term in terms:
                hit = (row.get("matches") or {}).get(term) or {}
                for snippet in hit.get("snippets") or []:
                    quotes.append(f"[{index}] {term}: …{_cell(snippet, 260)}…")
        if quotes:
            lines += ["", "Quotes (document number, term):"]
            lines += quotes
        text = "\n".join(lines)
        texts = [r for r in rows if isinstance(r.get("text"), str) and r["text"]]
        if texts and len(text) < budget:
            share = max(400, (budget - len(text)) // len(texts))
            parts = []
            for index, row in enumerate(rows, 1):
                body = row.get("text")
                if not isinstance(body, str) or not body:
                    continue
                shown = body[:share]
                whole = max(int(row.get("total_chars") or 0), len(body))
                more = (
                    f"\n… [shown {share:,} of {whole:,} chars; a ```python cell "
                    "gets more from host.fetch_fulltext(dois, summary=False, "
                    "max_chars=...)]"
                    if len(body) > share
                    else ""
                )
                parts.append(
                    f"\n### [{index}] {_cell(row.get('title'), 120)}\n{shown}{more}"
                )
            text += "\n" + "".join(parts)
        if len(text) > self.output_limit - 40:
            text = text[: self.output_limit - 60] + "\n… [cut at the tool limit]"
        return text


__all__ = ["VerifyDoisTool", "WebFetchManyTool"]
