"""G-10 (client half): the pages the daemon serves carry the base path.

With ``OPENAI4S_BASE_PATH`` unset every page is the committed file, byte for
byte. Set, the workbench shell (and every deep link), the login, replay,
sign-in and Ketcher pages name the base in ``<meta name="openai4s-base">``
and every path-absolute ``src`` / ``href`` / ``action`` in them carries it;
the security headers are the same as without the base. The classic
satellite scripts read that meta with the same rule as
``frontend/src/base-path.ts`` and build no root-absolute URL of their own.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

from openai4s.config import Config, RoadmapFeatureFlags
from openai4s.server import base_path
from openai4s.server import gateway as gateway_mod
from openai4s.server.artifact_workbench import ketcher_document
from tests.test_base_path import _handler_factory

_ROOT = Path(__file__).resolve().parents[1]
_WEBUI = Path(gateway_mod.WEBUI_DIR)
_SHELL = _WEBUI / "dist" / "index.html"


class _Urls(HTMLParser):
    """Every src / href / action value, and the base meta, via the real parser."""

    def __init__(self) -> None:
        super().__init__()
        self.urls: list[str] = []
        self.base: list[str] = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == "meta" and values.get("name") == base_path.META_NAME:
            self.base.append(values.get("content") or "")
        for name in ("src", "href", "action"):
            if values.get(name):
                self.urls.append(values[name])


def _inventory(body: bytes) -> _Urls:
    parser = _Urls()
    parser.feed(body.decode("utf-8"))
    parser.close()
    return parser


def _path_absolute(urls: list[str]) -> list[str]:
    return [u for u in urls if u.startswith("/") and not u.startswith("//")]


# --------------------------------------------------------------- unit level


def test_page_changes_nothing_when_unset():
    body = _SHELL.read_bytes()
    assert base_path.page(body, "") is body


def test_page_names_the_base_and_prefixes_path_absolute_urls():
    body = (
        b'<!doctype html><html><head><meta charset="utf-8">'
        b'<link rel="stylesheet" href="/static/style.css">'
        b"<script src='/static/a.js'></script>"
        b'<a href="//evil.example/x">n</a><a href="/\\evil.example">n</a>'
        b'<a href="https://example.org/x">e</a><a href="rel/x">r</a>'
        b'<a href="#top">t</a><form method=post action=/signin></form>'
        b"</head></html>"
    )
    out = base_path.page(body, "/bio/")
    found = _inventory(out)
    assert found.base == ["/bio"]
    assert out.index(b'<meta name="openai4s-base"') == out.index(b"<head>") + len(
        b"<head>"
    )
    assert found.urls == [
        "/bio/static/style.css",
        "/bio/static/a.js",
        "//evil.example/x",
        "/\\evil.example",
        "https://example.org/x",
        "rel/x",
        "#top",
        "/bio/signin",
    ]


def test_page_without_a_head_keeps_its_doctype_first():
    bare = b"<!doctype html><html lang=en><meta charset=utf-8><p>x</p>"
    out = base_path.page(bare, "/lab/openai4s")
    assert out.startswith(b"<!doctype html><html lang=en><meta name=")
    assert _inventory(out).base == ["/lab/openai4s"]
    assert base_path.page(b"<!doctype html><p>x</p>", "/bio").startswith(
        b'<!doctype html><meta name="openai4s-base" content="/bio">'
    )


def test_page_refuses_a_base_that_is_not_plain_segments():
    with pytest.raises(ValueError):
        base_path.page(b"<html></html>", "/bio/../x")


def test_the_ketcher_page_carries_the_base():
    document = ketcher_document(
        Config(roadmap_features=RoadmapFeatureFlags(stage9_artifact_workbench=True)),
        {"artifact_id": ["art-1"]},
    )
    found = _inventory(base_path.page(document, "/bio"))
    assert found.base == ["/bio"]
    assert "/bio/static/vendor/ketcher/index.html" in found.urls
    assert "/bio/static/ketcher-page.js" in found.urls


# ------------------------------------------------------------ through the gateway


_PAGES = {
    "/": _SHELL,
    "/projects/p/frames/f": _SHELL,
    "/login": _WEBUI / "login.html",
    "/replay": _WEBUI / "replay.html",
}

#: Response headers that legitimately differ between the two serving paths
#: (the default shell is ETag-cached; the based one is rewritten per request).
_TRANSPORT = {"etag", "vary", "content-length", "x-request-id"}


@pytest.fixture
def default_call(tmp_path, monkeypatch):
    call, runner, _token = _handler_factory(tmp_path, monkeypatch, None)
    yield call
    runner.close()


@pytest.fixture
def bio_call(tmp_path, monkeypatch):
    call, runner, _token = _handler_factory(tmp_path, monkeypatch, "/bio")
    yield call
    runner.close()


@pytest.mark.parametrize("path", sorted(_PAGES))
def test_unset_serves_every_page_byte_for_byte(default_call, path):
    sent = default_call("GET", path)
    assert sent["code"] == 200, path
    assert sent["body"] == _PAGES[path].read_bytes()


@pytest.mark.parametrize("path", sorted(_PAGES))
def test_under_the_base_every_page_names_it_and_carries_it(bio_call, path):
    sent = bio_call("GET", "/bio" + path)
    assert sent["code"] == 200, path
    found = _inventory(sent["body"])
    assert found.base == ["/bio"], path
    absolute = _path_absolute(found.urls)
    assert absolute, path
    assert all(u.startswith("/bio/") for u in absolute), absolute
    # The page is the committed file plus the meta and the prefixes, nothing else.
    assert base_path.page(_PAGES[path].read_bytes(), "/bio") == sent["body"]


def test_the_shell_loads_its_bundle_and_stylesheets_under_the_base(bio_call):
    found = _inventory(bio_call("GET", "/bio/")["body"])
    assert "/bio/static/style.css" in found.urls
    assert "/bio/static/theme-bootstrap.js" in found.urls
    assert any(
        re.fullmatch(r"/bio/static/dist/assets/index-[\w-]+\.js", u) for u in found.urls
    )


def test_the_base_loosens_no_security_header(default_call, bio_call):
    for path in _PAGES:
        plain = default_call("GET", path)["h"]
        based = bio_call("GET", "/bio" + path)["h"]
        assert {k: v for k, v in based.items() if k not in _TRANSPORT} == {
            k: v for k, v in plain.items() if k not in _TRANSPORT
        }, path
        assert "content-security-policy" in based, path


def test_the_sign_in_form_posts_under_the_base(default_call, bio_call):
    code = "A" * 43
    plain = default_call("GET", f"/signin?code={code}", auth=False)
    assert plain["code"] == 200
    assert b"<form method=post action=/signin>" in plain["body"]
    assert b"openai4s-base" not in plain["body"]
    based = bio_call("GET", f"/bio/signin?code={code}", auth=False)
    assert based["code"] == 200
    found = _inventory(based["body"])
    assert found.base == ["/bio"]
    assert "/bio/signin" in found.urls


def test_a_static_page_is_not_rewritten(bio_call):
    """Only our own pages: a file under /static/ is served as it is."""
    sent = bio_call("GET", "/bio/static/login.html")
    assert sent["code"] == 200
    assert sent["body"] == (_WEBUI / "login.html").read_bytes()


# ------------------------------------------------------- the classic scripts


#: The rule `frontend/src/base-path.ts` applies, as the scripts must spell it.
_RULE = r"/^(?:\/[A-Za-z0-9_~-][A-Za-z0-9._~-]*)+$/"
_SATELLITES = ("login.js", "replay.js", "ketcher-page.js", "favicon.js")
#: A string literal that is a root-absolute app URL.
_ROOT_LITERAL = re.compile(
    r"""["'`]/(?:api|static|login|replay|ketcher|preview|signin|health)\b"""
)


def test_the_client_helper_and_the_satellite_scripts_share_one_rule():
    helper = (_ROOT / "frontend" / "src" / "base-path.ts").read_text(encoding="utf-8")
    assert f"const PLAIN_SEGMENTS = {_RULE};" in helper
    assert f'"{base_path.META_NAME}"' in helper
    for name in _SATELLITES:
        source = (_WEBUI / name).read_text(encoding="utf-8")
        assert f'meta[name="{base_path.META_NAME}"]' in source, name
        assert _RULE + ".test(value)" in source, name


@pytest.mark.parametrize("name", _SATELLITES)
def test_a_satellite_script_builds_every_app_url_from_its_base(name):
    """A root-absolute literal is either built on `BASE` or compared against
    an app path (login.js checks `next` that way); never requested as is."""
    source = (_WEBUI / name).read_text(encoding="utf-8")
    code = "\n".join(
        line
        for line in source.splitlines()
        if not line.lstrip().startswith(("//", "*", "/*"))
    )
    seen = 0
    for match in _ROOT_LITERAL.finditer(code):
        before = code[max(0, match.start() - 12) : match.start()].rstrip()
        if before.endswith(("BASE +", "===", "!==", "indexOf(")):
            seen += before.endswith("BASE +")
            continue
        # Otherwise only the tail of a URL whose head was already built,
        # e.g. `API + "/sessions/" + id + "/replay"`.
        assert before.endswith("+") and not before.endswith("(+"), (
            name,
            code[match.start() : match.start() + 40],
        )
    assert seen, name


def test_the_shared_stylesheet_names_its_fonts_relative_to_itself():
    css = (_WEBUI / "style.css").read_text(encoding="utf-8")
    assert 'url("/' not in css and "url(/" not in css and "url('/" not in css
    assert 'src:url("vendor/fonts/AnthropicSans-Roman-Variable-CFxw3nG7.woff2")' in css
