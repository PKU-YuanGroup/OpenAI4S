"""Progressive-disclosure Skill control tools."""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.contexts import ControlToolContext
from openai4s.tools.taxonomy import RUNTIME_MUTATION, resource_key


class ListSkillsTool(Tool):
    """List the complete Skill catalog visible to the current agent."""

    name = "list_skills"
    # Keep the native projection separate from the SDK's ``skills_list``
    # method: host.skills.list() returns full metadata and is a public Cell
    # contract, while this control-plane view is deliberately compact.
    host_method = "list_skills"
    description = (
        "Return an overview with the exact total count, curated Skill names, and "
        "one id/size summary per bundled collection. To enumerate a collection, "
        "call again with collection=<id> and offset=0; call load_skill for each "
        "returned name, then continue at every returned next_offset while that "
        "field is present. "
        "Do not use workspace file tools."
    )
    parameters = {
        "properties": {
            "collection": {
                "type": "string",
                "description": "Enumerate this collection's Skill names instead.",
            },
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": "Start index when paging a collection listing.",
            },
        },
        "required": [],
    }
    requires_approval = False
    #: Names per page when enumerating one collection. Chosen so a full page
    #: stays inside `output_limit` with room for the wrapper.
    page_size = 150
    output_limit = 10_000
    resource_key_prefix = "skill"
    resource_target_default = "catalog"

    def execute(self, runtime: ControlToolContext, arguments: dict) -> dict:
        # The Host catalog also carries descriptions, readiness, content
        # digests, and version ids for UI reconciliation. The full catalog JSON
        # exceeds the bounded model-observation window and is archived to an
        # internal blob; Ark then mistook that archive hint for a workspace
        # path. Native enumeration needs only stable names. Full metadata stays
        # available through host.skills.list() inside a foreground Cell.
        #
        # A bundled collection is ONE entry here, the same way it is one line
        # in the system prompt. Listing its members as peers of `alphafold2`
        # was what forced the truncation ceiling up in the first place: the
        # catalog the rest of the system treats as ~41 curated recipes is not
        # the same object as a pinned 561-recipe import.
        spec = arguments if isinstance(arguments, dict) else {}
        rows = runtime.invoke(self.host_method)
        wanted = str(spec.get("collection") or "").strip()
        if wanted:
            names = [
                str(row.get("name") or "")
                for row in rows
                if str(row.get("collection") or "") == wanted
            ]
            names = [name for name in names if name]
            try:
                offset = max(0, int(spec.get("offset") or 0))
            except (TypeError, ValueError):
                offset = 0
            page = names[offset : offset + self.page_size]
            result: dict[str, Any] = {
                "collection": wanted,
                "count": len(names),
                "offset": offset,
                "names": page,
            }
            if offset + len(page) < len(names):
                result["next_offset"] = offset + len(page)
            return result

        curated = [
            str(row.get("name") or "") for row in rows if not row.get("collection")
        ]
        curated = [name for name in curated if name]
        counts: dict[str, int] = {}
        for row in rows:
            identifier = str(row.get("collection") or "")
            if identifier:
                counts[identifier] = counts.get(identifier, 0) + 1
        collections = [
            {"id": identifier, "count": counts[identifier]}
            for identifier in sorted(counts)
        ]
        return {
            "count": len(curated) + sum(counts.values()),
            "names": curated,
            "collections": collections,
        }


class SearchSkillsTool(Tool):
    """Retrieve full recipes only when a task needs them."""

    name = "search_skills"
    host_method = "search_skills"
    description = "Find relevant Skills and load their full recipes on demand."
    parameters = {
        "properties": {
            "query": {
                "type": "string",
                "minLength": 1,
                "description": "Keywords describing the needed method or workflow.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 20,
                "description": "Maximum matching recipes to return (default 5).",
            },
        },
        "required": ["query"],
    }
    requires_approval = False
    # Each hit carries a full recipe, and the imported collection's documents
    # are ~3x the curated median (18k vs 5k chars), so the inherited 20k
    # default cut a default `limit=5` search from 101,701 chars down to a
    # single visible hit -- on the very path the collection's prompt line
    # makes primary.
    output_limit = 50_000
    #: Ceiling on the recipe text one result set may carry.
    doc_budget = 44_000
    #: Reserved per hit for everything that is not `doc` -- name, description,
    #: import hint, score, sidecar gate, JSON punctuation. `limit` reaches 20,
    #: so at the wide end this reserve is what keeps the whole set inside
    #: `output_limit`.
    row_overhead = 700
    #: Preferred floor per hit; a stub too small to judge relevance by is the
    #: same as a dropped hit. Lowered automatically when the budget cannot pay
    #: for it, because a short hit still beats an invisible one.
    min_doc_chars = 2_000
    resource_key_prefix = "skill"
    resource_target_key = "query"

    def execute(self, runtime: ControlToolContext, arguments: dict) -> Any:
        spec = {
            "query": arguments.get("query", ""),
            "limit": int(arguments.get("limit") or 5),
        }
        rows = runtime.invoke(self.host_method, spec)
        semantic = runtime.call_host("suggest_skills", {"query": spec["query"]})
        if not isinstance(semantic, dict) or "error" in semantic:
            return self.fit_to_budget(rows)
        status = semantic.get("semantic_status")
        if status == "disabled":
            return self.fit_to_budget(rows)
        suggestions = list(semantic.get("semantic_suggestions") or [])
        reserve = self._semantic_reserve(status, suggestions)
        lexical_budget = max(0, self.output_limit - reserve)
        fitted = self.fit_to_budget(rows, budget=lexical_budget)
        payload = {
            "results": fitted,
            "semantic_status": status,
            "semantic_suggestions": suggestions,
        }
        return self._fit_semantic(payload)

    def _tool_rendered_size(self, value: Any) -> int:
        import json

        prefix_size = len(f"[Tool: {self.name}]\n")
        try:
            body = json.dumps(value, ensure_ascii=False, indent=2, default=str)
        except (TypeError, ValueError):
            body = str(value)
        return prefix_size + len(body)

    def _semantic_reserve(self, status: Any, suggestions: list[Any]) -> int:
        """Chars held back for the semantic envelope before fitting hits.

        Suggestions plus ``reason_fields`` are a few hundred characters --
        ``reason_fields`` names the fields that were read, not their contents,
        and the template caps the list at three. Lexical recipes are the side
        that shortens on demand, so they fit into the remainder.

        ``output_limit // 8`` is a floor, not a ceiling: with suggestions
        present the reserve is ``max(needed, cap)``, so the envelope wins if
        it ever needs more than an eighth. At the real 50,000-char limit that
        is 6,250 reserved against an envelope of a few hundred, and the
        distinction only shows up at absurdly small limits, where the result
        list degrades to its identity rows. Without suggestions the reserve is
        the smaller of the two, since there is nothing to protect.
        """

        envelope = {
            "results": [],
            "semantic_status": status,
            "semantic_suggestions": suggestions,
            "semantic_truncated": False,
        }
        needed = self._tool_rendered_size(envelope)
        cap = self.output_limit // 8
        if cap < 1:
            return min(needed, self.output_limit)
        if not suggestions:
            return min(needed, cap)
        return min(self.output_limit, max(needed, cap))

    def _mark_semantic_truncated(
        self, payload: dict[str, Any], suggestions: list[Any]
    ) -> dict[str, Any]:
        candidate = {
            **payload,
            "semantic_suggestions": suggestions,
            "semantic_truncated": True,
        }
        if not suggestions and candidate.get("semantic_status") == "ok":
            candidate["semantic_status"] = "uncertain"
        return candidate

    def _fit_semantic(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Keep the wrapped search_skills dict inside ``output_limit``.

        Lexical ``results`` are budgeted against the remainder after the
        semantic envelope's reserve. When the envelope still overflows, drop
        ``reason_fields`` first, then trailing suggestions. If that removes
        every suggestion, the status must not stay ``ok``.
        """

        if self._tool_rendered_size(payload) <= self.output_limit:
            return payload
        original = list(payload.get("semantic_suggestions") or [])
        suggestions = [
            dict(item) if isinstance(item, dict) else item for item in original
        ]
        for index in range(len(suggestions) - 1, -1, -1):
            item = suggestions[index]
            if isinstance(item, dict) and item.get("reason_fields"):
                trimmed = dict(item)
                trimmed["reason_fields"] = []
                suggestions[index] = trimmed
                candidate = {**payload, "semantic_suggestions": suggestions}
                if self._tool_rendered_size(candidate) <= self.output_limit:
                    return candidate
        while suggestions:
            suggestions.pop()
            candidate = self._mark_semantic_truncated(payload, suggestions)
            if self._tool_rendered_size(candidate) <= self.output_limit:
                return candidate
        return self._mark_semantic_truncated(payload, [])

    def fit_to_budget(self, rows: Any, budget: int | None = None) -> Any:
        """Shorten the longest recipes instead of losing the last hits.

        ``format_tool_result`` truncates the rendered result from the tail, so
        an oversized result set does not degrade -- it deletes hits, names and
        all, mid-JSON. Ranking them and then letting the transport decide which
        survive is the worst of both. Small docs are handed back whole and only
        the long ones are shortened, each with an explicit pointer at
        `load_skill`, which returns the complete document.
        """

        import json

        if not isinstance(rows, list):
            return rows

        if budget is None:
            limit = self.output_limit
        else:
            limit = min(self.output_limit, max(0, int(budget)))

        prefix_size = len(f"[Tool: {self.name}]\n")

        def rendered_size(value: Any) -> int:
            try:
                body = json.dumps(value, ensure_ascii=False, indent=2, default=str)
            except (TypeError, ValueError):
                body = str(value)
            return prefix_size + len(body)

        if rendered_size(rows) <= limit:
            return rows
        if any(not isinstance(row, dict) for row in rows):
            return {
                "error": "search_skills returned an oversized non-standard "
                "result; retry with a smaller limit"
            }

        indexed = list(enumerate(rows))

        documents = {index: str(row.get("doc") or "") for index, row in indexed}

        def load_pointer(name: str, *, omitted: int | None = None) -> str:
            literal = json.dumps(name, ensure_ascii=False)
            amount = f"{omitted} more characters. " if omitted is not None else ""
            return (
                f"… [{amount}This recipe was shortened to fit the result set; "
                f"call load_skill({literal}) for the complete document.]"
            )

        def with_cap(cap: int, *, markers: bool = True) -> list[Any]:
            out = list(rows)
            for index, row in indexed:
                doc = documents[index]
                if len(doc) <= cap:
                    continue
                if not markers:
                    replacement = ""
                else:
                    name = str(row.get("name") or "")
                    replacement = (
                        doc[:cap] + "\n\n" + load_pointer(name, omitted=len(doc) - cap)
                    )
                out[index] = {**row, "doc": replacement}
            return out

        def identity_rows(*, descriptions: bool) -> list[dict[str, Any]]:
            compact: list[dict[str, Any]] = []
            for _index, row in indexed:
                name = str(row.get("name") or "")
                item: dict[str, Any] = {"name": name}
                description = str(row.get("description") or "")
                if descriptions and description:
                    item["description"] = description
                item["doc"] = load_pointer(name)
                compact.append(item)
            return compact

        # Find the largest common raw prefix whose *actual JSON rendering*
        # fits. JSON escaping can turn one source character into two (or more),
        # so character-count estimates cannot protect the later formatter.
        shortest = with_cap(0)
        if rendered_size(shortest) > limit:
            # Marker prose is expendable; names are not. This rare fallback
            # preserves every result row when metadata plus the pointers fit
            # but repeating the per-row explanation does not.
            shortest = with_cap(0, markers=False)
        if rendered_size(shortest) > limit:
            # Search has a maximum of 20 standard rows. If optional metadata is
            # unexpectedly enormous, preserve the ranked identities and an
            # injection-safe load pointer for every hit instead of returning a
            # value the generic formatter will silently cut from the tail.
            for compact in (
                identity_rows(descriptions=True),
                identity_rows(descriptions=False),
            ):
                if rendered_size(compact) <= limit:
                    return compact
            return {
                "error": f"search_skills returned {len(rows)} hit identities "
                "whose metadata exceeds the output limit; retry with a "
                "smaller limit"
            }
        best = shortest
        best_retained = 0
        lengths = [len(doc) for doc in documents.values()]
        maximum = max(lengths)

        # Rendering is monotone only while the set of shortened rows stays the
        # same. At ``cap == len(doc)`` that row becomes whole and its load
        # pointer disappears, so the rendered result can suddenly get smaller.
        # One binary search over ``0..maximum`` can therefore reject an early
        # oversized midpoint and never reach a later, legal discontinuity.
        # Search each interval between document-length breakpoints separately,
        # then keep the legal candidate containing the most original body text.
        starts = sorted({0, *lengths})
        for position, start in enumerate(starts):
            end = starts[position + 1] - 1 if position + 1 < len(starts) else maximum
            if start > end:
                continue
            low = start
            high = end
            segment_best: tuple[int, list[Any]] | None = None
            while low <= high:
                cap = (low + high) // 2
                candidate = with_cap(cap)
                if rendered_size(candidate) <= limit:
                    segment_best = (cap, candidate)
                    low = cap + 1
                else:
                    high = cap - 1
            if segment_best is None:
                continue
            cap, candidate = segment_best
            retained = sum(min(length, cap) for length in lengths)
            if retained > best_retained:
                best = candidate
                best_retained = retained
        return best


class LoadSkillTool(Tool):
    """Load one exact/fuzzy Skill document through the scoped loader."""

    name = "load_skill"
    host_method = "load_skill"
    description = "Load one Skill's complete SKILL.md guidance by name."
    parameters = {
        "properties": {
            "name": {
                "type": "string",
                "minLength": 1,
                "description": "Skill name from the available-skill catalog.",
            }
        },
        "required": ["name"],
    }
    requires_approval = False
    # This tool's whole promise is "complete SKILL.md guidance". Under the
    # inherited 20k default, 210 bundled documents came back ending
    # in a truncation marker -- the largest is 42,452 chars -- so the agent
    # read a protocol's setup and lost its validation and caveat tail while
    # believing it had the whole recipe. 50k covers every bundled document.
    output_limit = 50_000
    resource_key_prefix = "skill"
    resource_target_key = "name"

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        name = (
            arguments if isinstance(arguments, str) else (arguments or {}).get("name")
        )
        return (resource_key("skill", name or "*"),)

    def execute(
        self,
        runtime: ControlToolContext,
        arguments: dict | str,
    ) -> dict:
        name = (
            arguments
            if isinstance(arguments, str)
            else str((arguments or {}).get("name") or "")
        )
        return runtime.invoke(self.host_method, name)

    def render_observation(self, result: Any) -> str | None:
        """Lead with what the load changed outside the recipe text.

        The default view of a load is the SKILL.md body alone, so a load that
        limited the Skill's helpers' network said nothing about it, and the
        model learned of the limit one refused request at a time -- then took
        it for a limit on its own requests too.
        """

        if not isinstance(result, dict) or not isinstance(result.get("content"), str):
            return None
        notes = load_notes(result)
        if not notes:
            return None
        from openai4s.tools.registry import _render_result_body

        return "\n".join(notes) + "\n\n" + _render_result_body(result)


#: R2-4: how many helper signatures a load's note lists.
HELPERS_SHOWN = 40


def load_notes(result: Any) -> list[str]:
    """Model-facing lines a Skill load result carries beside its recipe."""

    if not isinstance(result, dict):
        return []
    notes: list[str] = []
    session_network = result.get("session_network")
    domains = (
        session_network.get("domains") if isinstance(session_network, dict) else None
    )
    if isinstance(domains, list) and domains:
        notes.append(
            "[network] This Skill's own helpers (the functions in its kernel.py) "
            "may only reach these domains: "
            + ", ".join(str(item) for item in domains)
            + ". A helper's request to any other host is refused before it is "
            "sent, and approving it cannot widen that limit. The rest of this "
            "session's network is unchanged: your own cell code and the tools "
            "(web_fetch, web_search, science_search, web_download, host.bash) "
            "can still reach any host the session's policy allows."
        )
    import_hint = result.get("import")
    if isinstance(import_hint, str) and import_hint.strip():
        # The loader's hint ends in a "# why" comment; the statement is what
        # the model runs.
        statement = import_hint.split(" # ", 1)[0].strip()
        note = (
            "[helpers] This Skill's helper functions live in its kernel.py and "
            "are not in the kernel until you import them. In a ```python cell, "
            f"run: {statement} -- then use its functions. Do not read or exec "
            "kernel.py by hand."
        )
        helpers = result.get("helpers")
        if isinstance(helpers, list) and helpers:
            # R2-4: the signatures as written, so a call is not a guess.
            shown = [str(line) for line in helpers[:HELPERS_SHOWN]]
            note += (
                " Call them with the arguments written here (signature -- "
                "what it does):\n" + "\n".join("  " + line for line in shown)
            )
            if len(helpers) > len(shown):
                note += (
                    f"\n  (+{len(helpers) - len(shown)} more: read_skill_file "
                    "with path kernel.py shows them)"
                )
        notes.append(note)
    return notes


class ReadSkillFileTool(Tool):
    """Read one file inside a Skill directory — a reference, not the recipe.

    `load_skill` returns a Skill's whole SKILL.md; a recipe that says "read
    `references/data_contracts.md` before running the pipeline" needs the file
    itself. The only route to one was `host.skills.read(...)` from inside a
    Python cell, so an agent working in the tool plane — a delegated child that
    never runs a cell, most of all — structurally could not follow that
    instruction, and its natural fallback (`read_text_file`) failed with a
    workspace-escape error that reads exactly like "the file is not there".

    Nothing about the safety envelope changes: this maps to the existing
    `skills_read` host method, so the Skill allowlist, the capability-state
    check and the loader's own containment guard (a path that resolves outside
    the Skill directory, symlinks included, is refused) all apply unchanged.
    """

    name = "read_skill_file"
    host_method = "skills_read"
    description = (
        "Read one file inside a Skill's directory by relative path (e.g. "
        "references/data_contracts.md, examples/config.yaml). Use this for the "
        "reference documents a loaded SKILL.md tells you to read; use "
        "load_skill for the SKILL.md recipe itself. Do not use workspace file "
        "tools — a Skill directory is not in the workspace."
    )
    parameters = {
        "properties": {
            "name": {
                "type": "string",
                "minLength": 1,
                "description": "Skill name from the available-skill catalog.",
            },
            "path": {
                "type": "string",
                "minLength": 1,
                "maxLength": 500,
                "description": (
                    "Path relative to the Skill directory. Defaults to "
                    "SKILL.md; must stay inside the Skill directory."
                ),
            },
        },
        "required": ["name"],
    }
    requires_approval = False
    # Matches LoadSkillTool: the bundled documents run to tens of thousands of
    # characters, and a reference truncated mid-table is a data contract the
    # agent half-read while believing it had all of it. Anything longer than
    # this is bounded with an explicit truncation marker by the registry.
    output_limit = 50_000
    resource_key_prefix = "skill"
    resource_target_key = "name"

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        arguments = arguments if isinstance(arguments, dict) else {}
        return (resource_key("skill", arguments.get("name") or "*"),)

    def execute(self, runtime: ControlToolContext, arguments: dict) -> str:
        arguments = arguments if isinstance(arguments, dict) else {}
        return runtime.invoke(
            self.host_method,
            {
                "name": str(arguments.get("name") or ""),
                "path": str(arguments.get("path") or "SKILL.md"),
            },
        )


class SkillStatusTool(Tool):
    """Inspect one exact personal/project Skill activation without reading bytes."""

    name = "skill_status"
    host_method = "skills_status"
    description = "Inspect the active version and safe manifest for one Skill scope."
    parameters = {
        "properties": {
            "name": {
                "type": "string",
                "minLength": 1,
                "description": "Exact declared Skill name.",
            },
            "scope": {
                "type": "string",
                "enum": ["personal", "project"],
                "description": "Personal library or the current project overlay.",
            },
        },
        "required": ["name", "scope"],
    }
    requires_approval = False
    resource_key_prefix = "skill"
    resource_target_key = "name"

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        arguments = arguments if isinstance(arguments, dict) else {}
        target = (
            f"{arguments.get('scope') or 'personal'}/{arguments.get('name') or '*'}"
        )
        return (resource_key("skill", target),)

    def execute(self, runtime: ControlToolContext, arguments: dict) -> dict:
        return runtime.invoke(
            self.host_method,
            {
                "name": str(arguments.get("name") or ""),
                "scope": str(arguments.get("scope") or ""),
            },
        )


class SkillHistoryTool(SkillStatusTool):
    """List immutable Skill versions and lifecycle events without source bytes."""

    name = "skill_history"
    host_method = "skills_history"
    description = "List immutable versions and install/publish/rollback events."
    parameters = {
        "properties": {
            **SkillStatusTool.parameters["properties"],
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": 200,
                "description": "Maximum lifecycle events to return (default 50).",
            },
        },
        "required": ["name", "scope"],
    }
    provider_strict = False

    def execute(self, runtime: ControlToolContext, arguments: dict) -> dict:
        return runtime.invoke(
            self.host_method,
            {
                "name": str(arguments.get("name") or ""),
                "scope": str(arguments.get("scope") or ""),
                "limit": int(arguments.get("limit") or 50),
            },
        )


class RollbackSkillVersionTool(SkillStatusTool):
    """Human-approved pointer change to a retained immutable Skill version."""

    name = "rollback_skill_version"
    host_method = "skills_rollback"
    description = (
        "Roll back a writable personal/project Skill to a retained version. "
        "Bundled Skills are immutable."
    )
    parameters = {
        "properties": {
            **SkillStatusTool.parameters["properties"],
            "version_id": {
                "type": "string",
                "minLength": 71,
                "maxLength": 71,
                "description": "Exact version_id returned by skill_history.",
            },
        },
        "required": ["name", "scope", "version_id"],
    }
    read_only = False
    requires_approval = True
    side_effect_class = RUNTIME_MUTATION

    def permission_target(self, arguments: Any) -> str:
        arguments = arguments if isinstance(arguments, dict) else {}
        return (
            f"{arguments.get('scope') or 'personal'}/"
            f"{arguments.get('name') or '*'}/"
            f"{arguments.get('version_id') or '*'}"
        )

    def native_precheck(self, arguments: dict) -> str | None:
        version_id = str(arguments.get("version_id") or "")
        digest = version_id.removeprefix("skillv-")
        if (
            not version_id.startswith("skillv-")
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            return "version_id must be 'skillv-' followed by 64 lowercase hex digits"
        return None

    def execute(self, runtime: ControlToolContext, arguments: dict) -> dict:
        return runtime.invoke(
            self.host_method,
            {
                "name": str(arguments.get("name") or ""),
                "scope": str(arguments.get("scope") or ""),
                "version_id": str(arguments.get("version_id") or ""),
            },
        )


__all__ = [
    "ListSkillsTool",
    "LoadSkillTool",
    "RollbackSkillVersionTool",
    "SearchSkillsTool",
    "SkillHistoryTool",
    "SkillStatusTool",
]
