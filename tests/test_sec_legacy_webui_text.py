"""The legacy web UI keeps what it draws as text: Markdown attributes and keys.

Two rules of ``openai4s/server/webui/app.js`` (the UI served with
``OPENAI4S_WEBUI=legacy``), each run under node on the shipped functions:

| rule | functions | inputs |
|------|-----------|--------|
| a code span inside a link target or an image's alt text cannot end the attribute it is restored into, so every tag of the output is well formed and carries its element's own attributes and no other | ``mdInline`` | 3 forms (link target, image target, alt text) x 8 code-span bodies with quotes, angle brackets and event-handler text, x 3 surroundings |
| a provider-shaped key joined to a name by ``_`` is replaced by ``[redacted]``; a word that only ends in a key prefix is shown as written | ``publicText`` | 4 names x 2 synthetic key shapes x 2 cases; 9 words x 2 joints |

The keys are assembled at run time from repeated characters, so the file holds
no key-shaped literal.
"""

from __future__ import annotations

import json
import shutil
import string
import subprocess
import tempfile
from pathlib import Path

import pytest

APP_JS = (
    Path(__file__).resolve().parents[1] / "openai4s" / "server" / "webui" / "app.js"
).read_text(encoding="utf-8")


def _function(name: str) -> str:
    """The source of a top-level ``function name(...) { ... }`` of app.js."""
    start = APP_JS.index(f"\nfunction {name}(") + 1
    end = APP_JS.index("\n}\n", start) + len("\n}\n")
    return APP_JS[start:end]


def _line(prefix: str) -> str:
    """The one top-level line of app.js that starts with ``prefix``."""
    lines = [line for line in APP_JS.splitlines() if line.startswith(prefix)]
    assert len(lines) == 1, f"{prefix!r} matches {len(lines)} lines"
    return lines[0]


_HARNESS = "\n".join(
    [
        _line("const esc = "),
        _line("var MDC0 = "),
        _line("var _mdCodeRestore = "),
        _function("mdInline"),
        _function("publicText"),
        "const fs = require('fs');",
        "const cases = JSON.parse(fs.readFileSync(process.argv[1], 'utf8'));",
        "const out = cases.map(([fn, text]) =>"
        " fn === 'mdInline' ? mdInline(text) : publicText(text, 100000));",
        "process.stdout.write(JSON.stringify(out));",
    ]
)


def _run(cases: list[tuple[str, str]]) -> list[str]:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not available")
    with tempfile.TemporaryDirectory() as directory:
        harness = Path(directory) / "harness.js"
        harness.write_text(_HARNESS, encoding="utf-8")
        data = Path(directory) / "cases.json"
        data.write_text(json.dumps(cases), encoding="utf-8")
        result = subprocess.run(
            [node, "-e", f"require({json.dumps(str(harness))})", str(data)],
            capture_output=True,
            text=True,
            timeout=60,
        )
    assert result.returncode == 0, result.stderr
    return list(json.loads(result.stdout))


_LOWER = frozenset(string.ascii_lowercase)
_NAME_TAIL = _LOWER | frozenset(string.digits)
_ATTRIBUTE_NAME = _LOWER | {"-"}


def _read_tag(html: str, at: int) -> tuple[int, list[str]] | None:
    """The tag at ``html[at]``, read as one well-formed tag, and where it ends.

    A well-formed tag is ``<`` or ``</``, a name of lowercase letters and
    digits, then attributes, each a space, a name of lowercase letters and
    dashes and a double-quoted value, then ``>``. A value may hold the
    ``<code>`` the legacy renderer restores a span as, but never a quote.
    Returns the end and the attribute names, or None where the text does not
    read so. Read by hand, not with a tag-shaped regex, which code scanning
    takes for an HTML filter; this only checks what the renderer wrote.
    """
    i = at + 1
    if html[i : i + 1] == "/":
        i += 1
    if html[i : i + 1] not in _LOWER:
        return None
    while html[i : i + 1] in _NAME_TAIL:
        i += 1
    names: list[str] = []
    while html[i : i + 1] == " ":
        start = i = i + 1
        while html[i : i + 1] in _ATTRIBUTE_NAME:
            i += 1
        if i == start or html[i : i + 2] != '="':
            return None
        names.append(html[start:i])
        close = html.find('"', i + 2)
        if close < 0:
            return None
        i = close + 1
    return (i + 1, names) if html[i : i + 1] == ">" else None


_CODE_BODIES = [
    "c",
    '" onmouseover="alert(1)//',
    '" style="position:fixed;inset:0',
    "' onfocus='x",
    '"><b>',
    'x" autofocus onfocus="y',
    '"',
    '" "',
]
# Each form with the attributes its own element carries.
_FORMS = [
    ("[a](https://x.org/{span})", {"href", "target", "rel"}),
    ("![a](https://x.org/{span})", {"alt", "src"}),
    ("![a {span} b](https://x.org/i.png)", {"alt", "src"}),
]
_SURROUNDINGS = ["{body}", "see {body} now", "`z` and {body}, then `y`"]


def _attribute_names(html: str) -> list[str]:
    """The attribute names of every tag, failing on a tag that does not parse.

    Text is escaped, so outside a tag a raw ``<`` can only open one.
    """
    names: list[str] = []
    at = html.find("<")
    while at >= 0:
        tag = _read_tag(html, at)
        assert tag, f"a tag that does not parse at {html[at : at + 90]!r}"
        end, found = tag
        names += found
        at = html.find("<", end)
    return names


def test_a_code_span_in_a_link_or_image_attribute_cannot_end_it() -> None:
    cases = [
        (surrounding.format(body=form.format(span="`" + body + "`")), attributes)
        for form, attributes in _FORMS
        for body in _CODE_BODIES
        for surrounding in _SURROUNDINGS
    ]
    rendered = _run([("mdInline", text) for text, _attributes in cases])
    assert len(rendered) == len(_FORMS) * len(_CODE_BODIES) * len(_SURROUNDINGS)
    for (text, attributes), html in zip(cases, rendered, strict=True):
        # The link or the image is drawn, with its own attributes and no other.
        assert set(_attribute_names(html)) == attributes, (text, html)


def _keys() -> list[str]:
    ark = "ark-" + "-".join(["0f" * 4, "1d" * 2, "4b" * 2, "9c" * 2, "2e" * 6, "a1b2c"])
    sk = "sk-" + "Ab3d" * 12
    return [ark, sk, ark.upper(), "SK-" + "Ab3d" * 12]


def test_a_key_joined_to_a_name_by_an_underscore_is_redacted() -> None:
    names = ["KEY_", "TOKEN_", "x_", "creds_"]
    texts = [name + key for name in names for key in _keys()]
    shown = _run([("publicText", text) for text in texts])
    assert len(shown) == 16
    for name, out in zip([n for n in names for _ in _keys()], shown, strict=True):
        assert out == name + "[redacted]"
    # As its own token, and after other punctuation, as before.
    alone = _run(
        [
            ("publicText", lead + key)
            for lead in ("", "set ", "(", "=")
            for key in _keys()
        ]
    )
    assert all(
        out.endswith("[redacted]") and "0f0f" not in out and "Ab3d" not in out
        for out in alone
    )


def test_a_word_that_only_ends_in_a_key_prefix_is_shown_as_written() -> None:
    words = [
        "task",
        "dark",
        "disk",
        "mask",
        "benchmark",
        "landmark",
        "Spark",
        "9ark",
        "risk",
    ]
    texts = [
        word + joint + "management-usage-report" for word in words for joint in "-_"
    ]
    assert _run([("publicText", text) for text in texts]) == texts
