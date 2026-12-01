"""G-76: the security doc states the kernel-network decisions, not just the feature.

The platform and team-mode limits and the proxy's residual risks are claims an
operator acts on, so their wording is held here: a later edit that drops the
WSL or team-mode exclusion, how the Linux bridge was measured, or the
domain-fronting residual should fail a test, not pass review by omission.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "security.md"
HEADING = "### Kernel network through the egress proxy (G-76)"
ANCHOR = "kernel-network-through-the-egress-proxy-g-76"


def _section() -> str:
    text = DOC.read_text(encoding="utf-8")
    assert HEADING in text
    return text.split(HEADING, 1)[1].split("\n### ", 1)[0]


def _normalised(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_the_section_states_who_gets_the_proxy_and_who_does_not():
    section = _normalised(_section())
    for claim in (
        "Raw network stays denied",
        '(allow network-outbound (remote tcp "localhost:<port>"))',
        "**The sandbox side (Linux).**",
        "the argv keeps `--unshare-net`",
        "WSL is left without the bridge",
        "**How the Linux bridge was measured.**",
        "**Team mode is not supported, on purpose.**",
        "`harness.smoke.linux_sandbox` keeps its meaning",
        "never raises an approval card",
        "resolved once",
        "Redirects are not followed",
        "never a path, query, header, body or token",
        "pauses it",
    ):
        assert claim in section, f"the G-76 section lost {claim!r}"


def test_the_section_names_its_residuals():
    section = _normalised(_section())
    for residual in (
        "An allowlisted host is a channel",
        "Domain fronting inside TLS",
        "The token is in the worker's environment",
        "An open tunnel outlives a policy change",
        "The proxy dials directly",
        "On Linux the unix socket is a shared door",
        "One more process per Linux kernel",
    ):
        assert residual in section, f"the G-76 section dropped {residual!r}"


def test_links_to_the_section_resolve():
    text = DOC.read_text(encoding="utf-8")
    assert f"(#{ANCHOR})" in text
    for readme in ("README.md", "README_zh.md"):
        body = (ROOT / "openai4s" / "security" / readme).read_text(encoding="utf-8")
        assert f"docs/security.md#{ANCHOR}" in body
    # GitHub's slug for the heading: lowercase, punctuation dropped, spaces to -.
    slug = re.sub(r"[^a-z0-9 -]", "", HEADING.lstrip("# ").lower()).replace(" ", "-")
    assert slug == ANCHOR
