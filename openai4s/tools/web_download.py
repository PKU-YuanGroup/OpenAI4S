"""Fetch a URL straight into the session workspace, bounded and confined.

`web_fetch` decodes a response to text, so it is the wrong shape for a ZIP, a
tarball or a coordinate file. Without this, a bundled skill that needed one
reached for raw ``urllib`` -- and a request made that way is subject to neither
the egress allowlist nor the SSRF guard that every hop of ``webtools._http_get``
applies. The point of this tool is not convenience; it is that the bytes come
through the same door as everything else.

Two guards meet here and neither is optional. The URL side is `web_fetch`'s:
network must be enabled, the domain allowlist is checked per redirect hop, and
a hop that resolves to a private or metadata address is refused. The path side
is `write_file`'s: the destination resolves against the session workspace and a
parent-directory, absolute-path or symlink escape is rejected. A capability
that writes wherever it is told is a capability that writes outside the
session, so `webtools.web_download` deliberately does no confinement of its own
and this tool does it before calling.
"""

from __future__ import annotations

from typing import Any

from openai4s.tools.base import Tool
from openai4s.tools.contexts import WorkspaceToolContext

#: Default ceiling on one download. Comfortably above a real spectra archive or
#: structure bundle, and far below "whatever the server decides to send". A
#: caller may lower it; `webtools` enforces whatever it is given while reading,
#: because a cap applied after the fact describes an allocation rather than
#: bounding one.
DEFAULT_MAX_BYTES = 64 * 1024 * 1024


class WebDownloadTool(Tool):
    """Download one URL into the session workspace."""

    name = "web_download"
    host_method = "web_download"
    description = (
        "Download a URL to a file in the workspace. Use for binary or archive "
        "content that web_fetch cannot represent as text."
    )
    parameters = {
        "properties": {
            "url": {
                "type": "string",
                "minLength": 1,
                "description": "URL to download.",
            },
            "path": {
                "type": "string",
                "minLength": 1,
                "description": "Workspace-relative destination file.",
            },
            "max_bytes": {
                "type": "integer",
                "description": (
                    f"Refuse a body larger than this (default {DEFAULT_MAX_BYTES})."
                ),
            },
            "timeout": {
                "type": "number",
                "description": "Seconds to wait before giving up (default 60).",
            },
            "user_agent": {
                "type": "string",
                "description": (
                    "Override the User-Agent. Some scholarly APIs serve their "
                    "polite pool only to callers that send a contactable one."
                ),
            },
        },
        "required": ["url", "path"],
    }
    read_only = False
    writes_files = True
    needs_network = True
    # Required of every network tool, and not a formality here even though the
    # downloaded bytes never reach the model. What does reach it is the final
    # URL after redirects and the server's `Content-Type` -- both chosen by the
    # remote host, both able to carry an injection payload into the context.
    screen_untrusted_output = True
    # The permission the user is asked for is the network one: the interesting
    # question is which host this contacts, not which local filename it picks.
    # The workspace write is already fenced by `resolve` below, and cannot
    # leave the session whatever the answer.
    permission_target_key = "url"
    # Orthogonal to the permission target above, and the reason that comment is
    # not the whole story. `secret_path_key` is not about *asking*; it is the
    # hard refusal that stops any tool overwriting a credential file, and
    # `write_file` and `edit_file` both declare it while this one -- the third
    # tool in the codebase with `writes_files = True` -- did not. So
    # `write_file(".env", ...)` was refused outright and
    # `web_download(url, ".env")` was not, on the same workspace. Under the CLI
    # that workspace is the user's cwd, so it overwrote a real project `.env`;
    # and the written file is then invisible to `glob`/`grep`, which filter
    # secret basenames, so nothing afterwards shows what happened.
    secret_path_key = "path"
    side_effect_class = "workspace_write"
    resource_key_prefix = "network"
    resource_target_key = "url"

    def permission_target(self, arguments: Any) -> str:
        if not isinstance(arguments, dict):
            return ""
        from openai4s import webtools

        # R9-RULE-1: the host the request goes to, not the URL as typed.
        return webtools.rule_target(str(arguments.get("url") or ""))

    def execute(self, workspace: WorkspaceToolContext, arguments: dict) -> dict:
        from openai4s import egress, webtools
        from openai4s.host.download import download_into_workspace

        # The owning execution's Stop, when the context carries one; the
        # WorkspaceFileService compatibility path does not.
        cancellation = getattr(workspace, "download_cancellation", None)
        url = str(arguments.get("url") or "")
        # G-95: a key saved for exactly this API host travels with the request
        # (and with no other hop), as it does for `web_fetch`. Without it a
        # publisher API that answers with a PDF refused the download.
        lookup = getattr(workspace, "bound_headers_for", None)
        bound = lookup(url) if callable(lookup) else None
        try:
            with webtools.bound_headers(bound):
                return download_into_workspace(
                    workspace,
                    url,
                    arguments.get("path", ""),
                    timeout=float(arguments.get("timeout") or 60),
                    max_bytes=int(arguments.get("max_bytes") or DEFAULT_MAX_BYTES),
                    user_agent=arguments.get("user_agent") or None,
                    cancelled=cancellation() if callable(cancellation) else None,
                )
        except (
            webtools.NetworkDisabled,
            webtools.SSRFBlocked,
            webtools.ResponseTooLarge,
            egress.EgressBlocked,
        ) as error:
            return {"error": str(error)}
        except Exception as error:  # noqa: BLE001
            return {"error": f"web_download: {error}"}


__all__ = ["WebDownloadTool", "DEFAULT_MAX_BYTES"]
