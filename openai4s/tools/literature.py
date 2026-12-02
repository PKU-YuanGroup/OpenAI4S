"""Native literature tools: batch DOI verification with retraction status."""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.taxonomy import resource_key


def _fixed_host_fetch(runtime: Any) -> Any:
    """The Host's guarded fetch, refusing a fixed host the user switched off.

    These tools choose their own destinations (Crossref, doi.org, Europe
    PMC, bioRxiv), so they never raise the domain approval card. Under egress
    mode ``ask`` a host outside the enabled categories is therefore refused
    here, naming the setting, instead of being reached unasked.
    """

    from openai4s import egress

    def fetch(url: str, **options: Any) -> Any:
        # The answer web_fetch's approval card would ask about, for this URL.
        host = egress.ask_host_for_call("web_fetch", [{"url": url}])
        if host:
            return {
                "error": f"{host} is outside the network categories switched on "
                "in Settings -> Network (Literature & preprints); switch it on, "
                "or read the page with web_fetch, which can ask."
            }
        return runtime.fetch_web(url, **options)

    return fetch


class VerifyDoisTool(Tool):
    """H-68 / H-70: every DOI of a reference list checked in one call."""

    name = "verify_dois"
    host_method = "verify_dois"
    description = (
        "Check up to 100 DOIs in one call against their registration records "
        "(Crossref, then doi.org): per DOI whether it is registered, its title, "
        "year, journal and type, and whether it was retracted, corrected or "
        "has an expression of concern."
    )
    parameters = {
        "properties": {
            "dois": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 300},
                "minItems": 1,
                "maxItems": 100,
                "description": "DOIs, bare or as doi.org links.",
            },
            "timeout": {
                "type": "number",
                "minimum": 1,
                "maximum": 120,
                "description": "Seconds per request (default 30).",
            },
        },
        "required": ["dois"],
    }
    needs_network = True
    screen_untrusted_output = True
    # Fixed destinations (Crossref's REST API and the doi.org resolver), read
    # only, like `science_search`; every request still passes the egress
    # allowlist and the SSRF guard in the Host's fetch.
    requires_approval = False
    output_limit = 30_000
    permission_target_default = "api.crossref.org"

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        return (
            resource_key("network", "api.crossref.org"),
            resource_key("network", "doi.org"),
        )

    def execute(self, runtime: Any, arguments: dict) -> dict:
        from openai4s.host.literature import verify_dois

        try:
            return verify_dois(
                arguments.get("dois") or [],
                fetch=_fixed_host_fetch(runtime),
                timeout=float(arguments.get("timeout") or 30),
            )
        except Exception as error:  # noqa: BLE001 - the soft-fail contract
            return {"error": f"verify_dois: {error}"}

    def render_observation(self, result: Any) -> str | None:
        """One table row per DOI, with the retraction / correction column."""

        if not isinstance(result, dict) or not isinstance(result.get("results"), list):
            return None
        from openai4s.host.literature import status_cell

        lines = [
            f"{result.get('count', 0)} DOIs: {result.get('registered', 0)} "
            f"registered, {result.get('not_registered', 0)} not registered, "
            f"{result.get('unverified', 0)} could not be checked; "
            f"{result.get('retracted', 0)} retracted or withdrawn, "
            f"{result.get('concern_or_corrected', 0)} corrected or under an "
            "expression of concern.",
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
            title = str(row.get("title") or "")
            if len(title) > 90:
                title = title[:89] + "…"
            how = row.get("verified_by") or ""
            if row.get("error"):
                how = f"{how}: {row['error']}" if how else str(row["error"])
            elif row.get("note"):
                how = f"{how}: {row['note']}"
            if row.get("notice_for"):
                notice = row["notice_for"][0]
                how += (
                    f" (this is a {notice.get('type')} notice for {notice.get('doi')})"
                )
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


__all__ = ["VerifyDoisTool"]
