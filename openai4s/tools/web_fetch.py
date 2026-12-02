"""Single-URL web-fetch control tool."""

from __future__ import annotations

import re
from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.taxonomy import resource_key

#: H-69: a JSON answer at most this long is shown as it is; a longer one is
#: shown as its outline unless `fields`, `offset` or a text view was asked for.
_JSON_OUTLINE_MIN_CHARS = 4000


#: H-69: how much of a JSON answer the native ``web_fetch`` shows by default.
#: Eighteen Crossref reads came back as ~20,000 characters of raw JSON each
#: (over 300,000 in one task) when the model wanted three fields of each.
JSON_OUTLINE_ITEMS = 3
JSON_OUTLINE_KEYS = 40
JSON_OUTLINE_DEPTH = 4
JSON_OUTLINE_STRING = 160


def json_outline(value: Any, *, depth: int = 0) -> Any:
    """The shape of a parsed JSON value: every key, the first few list items.

    A list keeps its first ``JSON_OUTLINE_ITEMS`` items and says how many it
    has; a long string is cut; past ``JSON_OUTLINE_DEPTH`` a container is
    summarized as ``"{N keys}"`` / ``"[N items]"``. The result is itself JSON
    and reads as a sample of the document, not as the document.
    """

    if isinstance(value, dict):
        if depth >= JSON_OUTLINE_DEPTH:
            return f"{{{len(value)} keys}}"
        out: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index == JSON_OUTLINE_KEYS:
                out["…"] = f"{len(value) - JSON_OUTLINE_KEYS} more keys"
                break
            out[str(key)] = json_outline(item, depth=depth + 1)
        return out
    if isinstance(value, list):
        if depth >= JSON_OUTLINE_DEPTH:
            return f"[{len(value)} items]"
        head = [
            json_outline(item, depth=depth + 1) for item in value[:JSON_OUTLINE_ITEMS]
        ]
        if len(value) > JSON_OUTLINE_ITEMS:
            head.append(
                f"… {len(value) - JSON_OUTLINE_ITEMS} more of {len(value)} items"
            )
        return head
    if isinstance(value, str) and len(value) > JSON_OUTLINE_STRING:
        return value[: JSON_OUTLINE_STRING - 1] + f"… ({len(value)} chars)"
    return value


_FIELD_STEP = re.compile(r"([^.\[\]]+)|\[(\d*|\*)\]|\.")


def _field_steps(path: str) -> list[str | int | None]:
    """``message.items[].title`` -> ["message", "items", None, "title"].

    ``None`` maps over a list (``[]``, ``[*]`` or a bare ``*`` segment); an
    integer indexes it. Keys are split on dots only, so ``container-title``
    and ``date-parts`` work as written.
    """

    steps: list[str | int | None] = []
    for match in _FIELD_STEP.finditer(str(path or "").strip()):
        key, index = match.group(1), match.group(2)
        if key is not None:
            steps.append(None if key == "*" else key)
        elif index is not None:
            steps.append(None if index in ("", "*") else int(index))
    return steps


def _select(value: Any, steps: list[str | int | None]) -> Any:
    if not steps:
        return value
    step, rest = steps[0], steps[1:]
    if step is None:
        if isinstance(value, dict):
            items: list[Any] = list(value.values())
        elif isinstance(value, list):
            items = value
        else:
            raise KeyError("[] needs a list")
        out = []
        for item in items:
            try:
                out.append(_select(item, rest))
            except (KeyError, IndexError):
                out.append(None)
        return out
    if isinstance(step, int):
        if not isinstance(value, list):
            raise KeyError(f"[{step}] needs a list")
        return _select(value[step], rest)
    if not isinstance(value, dict):
        raise KeyError(f"{step!r} needs an object")
    if step not in value:
        keys = ", ".join(str(key) for key in list(value)[:JSON_OUTLINE_KEYS])
        raise KeyError(f"no key {step!r} (keys here: {keys})")
    return _select(value[step], rest)


def select_json_fields(value: Any, paths: list[str]) -> dict[str, Any]:
    """``{path: value}`` for each field path into a parsed JSON value (H-69).

    A path is dot-separated keys with ``[]`` to take every item of a list and
    ``[n]`` to take one, e.g. ``message.items[].DOI``. A path that does not
    match is ``{"error": why}`` with the keys that do exist at that point, so
    the next call can be right; one bad path never hides the others.
    """

    selected: dict[str, Any] = {}
    for path in paths:
        steps = _field_steps(path)
        try:
            selected[path] = _select(value, steps)
        except (KeyError, IndexError, TypeError) as error:
            reason = error.args[0] if error.args else type(error).__name__
            selected[path] = {"error": f"{path}: {reason}"}
    return selected


def redirect_access(result: dict) -> dict[str, str]:
    """H-65: where a redirect a HEAD did not follow points, and whether it may go.

    ``https://doi.org/<doi>`` answers a registered DOI with a redirect to the
    publisher. Followed through the egress boundary, that redirect fails when
    the publisher's host is outside the allowlist, and the failure read as
    "this DOI does not resolve". Naming the target and this session's access
    to it keeps the two questions apart.
    """

    from urllib.parse import urljoin

    from openai4s import egress

    location = urljoin(str(result.get("url") or ""), str(result.get("location")))
    host = egress.domain_of(location)
    if not host:
        return {}
    if egress.ask_host_for_call("web_fetch", [{"url": location}]):
        access = "needs approval"
    elif egress.domain_allowed(location):
        access = "allowed"
    else:
        access = "blocked"
    out = {"location": location, "location_host": host, "location_access": access}
    if access != "allowed":
        why = (
            "reaching it needs the user's approval"
            if access == "needs approval"
            else "it is outside the network allowlist (Settings -> Network)"
        )
        out["note"] = (
            f"The redirect to {host} was not followed, and {why}. That says "
            "nothing about whether the requested URL is valid: its own answer "
            f"was HTTP {result.get('status')}."
        )
    return out


class WebFetchTool(Tool):
    """Normalize fetch arguments and preserve the host soft-fail contract."""

    name = "web_fetch"
    host_method = "web_fetch"
    description = (
        "Fetch a URL and return its content as markdown/text/html/json. A JSON "
        "answer shows its structure and first items; pass `fields` to get values."
    )
    parameters = {
        "properties": {
            "url": {
                "type": "string",
                "minLength": 1,
                "description": "URL to fetch.",
            },
            "fields": {
                "type": "array",
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
                "minItems": 1,
                "maxItems": 30,
                "description": (
                    "For a JSON answer: the field paths to return, e.g. "
                    '["message.items[].DOI", "message.items[].title"] '
                    "([] = every item of a list, [0] = one item). Without it "
                    "a JSON answer shows only its structure and first items."
                ),
            },
            "format": {
                "type": "string",
                "enum": ["markdown", "text", "html", "json"],
                "description": "One of markdown|text|html|json (default markdown).",
            },
            "max_chars": {
                "type": "integer",
                "minimum": 1,
                "maximum": 1000000,
                "description": "Truncate the returned content to this many characters.",
            },
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": (
                    "Start this many characters into the document, to read on "
                    "from a truncated result's next_offset."
                ),
            },
            "timeout": {
                "type": "number",
                "minimum": 1,
                "maximum": 120,
                "description": "Seconds to wait before giving up (default 30).",
            },
            "method": {
                "type": "string",
                "enum": ["GET", "HEAD"],
                "description": (
                    "HEAD asks only whether the resource exists, without "
                    "downloading it."
                ),
            },
            "user_agent": {
                "type": "string",
                "description": (
                    "Override the User-Agent. Some scholarly APIs serve their "
                    "polite pool only to callers that send a contactable one."
                ),
            },
        },
        "required": ["url"],
    }
    needs_network = True
    screen_untrusted_output = True

    def permission_target(self, arguments: Any) -> str:
        if not isinstance(arguments, dict):
            return ""
        url = str(arguments.get("url") or "")
        return re.sub(r"^https?://(www\.)?", "", url).split("/")[0]

    def resource_keys(self, arguments: Any) -> tuple[str, ...]:
        return (resource_key("network", self.permission_target(arguments)),)

    def render_observation(self, result: Any) -> str | None:
        """Say how to get the rest of a page the tool result cannot hold.

        A tool result holds at most ``output_limit`` characters whatever
        ``max_chars`` asks for, and the shared renderer cut a long page with a
        bare marker. Kimi K3.1 Pro then repeated the identical call, asking for
        a million characters each time, until the progress circuit stopped the
        turn. The note names the character the shown text stops at, of how
        many, and the ``offset`` that reads on (CLI-3); a Python cell's
        ``host.web_fetch`` can also take the whole content at once.
        """
        if not isinstance(result, dict):
            return None
        json_view = self._json_view(result)
        if json_view is not None:
            return json_view
        if not isinstance(result.get("content"), str):
            return None
        content_type = str(result.get("content_type") or "").lower()
        if content_type.startswith("application/pdf") or result["content"].startswith(
            "%PDF-"
        ):
            # The raw PDF stream, cut at the tool limit, was all the model got:
            # it spent turns trying to rebuild the file from the first 20 KB of
            # a 1.6 MB response, and went looking for another place to get it.
            size = result.get("raw_bytes")
            how = f"{size:,} bytes" if isinstance(size, int) else "binary"
            return (
                f"[PDF, {how}] web_fetch cannot read a PDF as text; what it "
                "returned is the raw file, not words. To read it, save it with "
                "web_download (needs approval) and extract the text with pypdf "
                "in a ```python cell. Otherwise look for an HTML or abstract "
                "page of the same paper."
            )
        from openai4s.tools.registry import _render_result_body

        header = len(f"[Tool: {self.name}]\n")
        body = _render_result_body(result)
        if header + len(body) <= self.output_limit and not result.get("truncated"):
            # G-77: a JSON body that could not be returned parsed says why,
            # in the text the model reads, not only in a dict key.
            json_error = result.get("json_error")
            if isinstance(json_error, str) and json_error:
                note = f"\n[json_error] {json_error}"
                if header + len(body) + len(note) <= self.output_limit:
                    return body + note
            return None
        content = result["content"]
        start = int(result.get("offset") or 0)
        total = result.get("total_chars")
        size = result.get("raw_bytes")
        # G-77: a JSON body arrives parsed in a cell; say so instead of
        # suggesting the model parse a page of text it cannot see the end of.
        if "json" in result:
            whole_doc = (
                "To use the whole JSON at once, call host.web_fetch(url) in a "
                '```python cell: it is already parsed under result["json"].'
            )
        elif isinstance(result.get("json_error"), str):
            whole_doc = f"Not parsed as JSON: {result['json_error']}"
        else:
            whole_doc = (
                "To use the whole document at once, call host.web_fetch(url, "
                "format=..., max_chars=...) in a ```python cell and parse it "
                "there."
            )

        def note_for(shown: int) -> str:
            # CLI-3: where the text the model actually sees stops, of how
            # much, and the offset that reads on from there.
            end = start + shown
            of = f" of {total}" if isinstance(total, int) else ""
            whole = f" The response is {size:,} bytes." if isinstance(size, int) else ""
            return (
                f"\n… [truncated at {end}{of} chars.{whole} Call web_fetch again "
                f"with offset={end} to read on; a tool result holds at most "
                f"{self.output_limit:,} characters whatever max_chars asks. "
                f"{whole_doc}]"
            )

        keep = len(content)
        overflow = header + len(body) + len(note_for(keep)) - self.output_limit
        if overflow > 0:
            keep = max(0, len(content) - overflow)
            # The note can only grow by a digit or two as `keep` shrinks.
            while keep and (
                header
                + len(_render_result_body({**result, "content": content[:keep]}))
                + len(note_for(keep))
                > self.output_limit
            ):
                keep -= 1
            body = _render_result_body({**result, "content": content[:keep]})
        return body + note_for(keep)

    def _json_view(self, result: dict) -> str | None:
        """H-69: the selected fields, or the outline, of a parsed JSON answer.

        Only a result `execute` marked (``fields`` asked for, or ``outline``
        computed because nothing narrower was asked) is shown this way; any
        other result keeps the page view above.
        """

        if "fields" in result:
            view, label = result["fields"], "fields"
        elif "outline" in result:
            view, label = result["outline"], "structure"
        else:
            return None
        import json as _json

        size = result.get("raw_bytes")
        how = f"{size:,} bytes" if isinstance(size, int) else "JSON"
        header = f"[JSON {label} of {result.get('url') or 'the response'} ({how})]"
        if label == "structure":
            header += (
                "\nOnly the shape and first items are shown. Call web_fetch "
                'again with fields=["path.to[].value", ...] for the values you '
                "need, or format=text to page through the raw body."
            )
        text = _json.dumps(view, ensure_ascii=False, indent=1, default=str)
        budget = self.output_limit - len(f"[Tool: {self.name}]\n") - len(header) - 80
        if len(text) > budget:
            text = (
                text[:budget] + "\n… [cut; ask for fewer or narrower fields, "
                "e.g. message.items[0].title]"
            )
        return header + "\n" + text

    def execute(self, runtime: Any, arguments: dict) -> dict:
        from openai4s import egress, webtools

        fmt = arguments.get("format", "markdown")
        offset = int(arguments.get("offset") or 0)
        try:
            result = runtime.fetch_web(
                arguments.get("url", ""),
                fmt=fmt,
                timeout=float(arguments.get("timeout") or 30),
                max_chars=int(arguments.get("max_chars") or 20000),
                method=arguments.get("method") or "GET",
                user_agent=arguments.get("user_agent") or None,
                offset=offset,
            )
            # H-69: a parsed JSON answer is narrowed here, so the model reads
            # the fields it asked for (or the document's shape) instead of a
            # 20,000-character window of raw text. Paging (`offset`) and an
            # explicit text/html view keep the raw body.
            fields = arguments.get("fields")
            if isinstance(result, dict) and result.get("location"):
                result = {**result, **redirect_access(result)}
            if isinstance(result, dict) and "json" in result:
                if fields:
                    result = {
                        **result,
                        "fields": select_json_fields(
                            result["json"], [str(path) for path in fields]
                        ),
                    }
                elif (
                    not offset
                    and fmt not in ("text", "html")
                    and int(result.get("total_chars") or 0) > _JSON_OUTLINE_MIN_CHARS
                ):
                    result = {
                        **result,
                        "outline": json_outline(result["json"]),
                    }
            return result
        except (
            webtools.NetworkDisabled,
            webtools.SSRFBlocked,
            webtools.ResponseTooLarge,
            egress.EgressBlocked,
        ) as error:
            return {"error": str(error)}
        except Exception as error:  # noqa: BLE001
            return {"error": f"web_fetch: {error}"}


__all__ = ["WebFetchTool"]
