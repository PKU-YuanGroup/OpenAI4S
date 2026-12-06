"""Property tests for the gateway's HTTP plumbing: paths, headers, ranges, types.

Pure helpers of ``server/gateway.py``, ``server/base_path.py`` and
``server/security_headers.py`` driven with generated request input.

| Bug class | Property | Fixes |
| --- | --- | --- |
| a static path escaped the web UI root (prefix sibling, ``..``, planted link) | ``test_a_static_path_resolves_only_to_a_regular_file_inside_the_ui_root`` | e784433dd |
| a header value carried a line break into the response head | ``test_no_header_value_adds_a_line_to_the_response_head`` | 5d956872d |
| an Artifact name reached ``Content-Disposition`` unescaped or was lost | ``test_the_artifact_disposition_is_one_safe_header_that_keeps_the_name`` | 4ee40d417 |
| a ``Range`` was ignored, misread, or answered past the body | ``test_a_byte_range_is_inside_the_body_or_refused`` | 78f2f36d9, 8639a0fae |
| a base path was stripped from a different path, or not put back | ``test_the_base_path_comes_off_exactly_once_and_goes_back_on`` | bdf7c78af |
| under a base path a stale root cookie hid the one scoped to it | ``test_under_a_base_path_the_first_cookie_of_a_name_is_read`` | 27e1cf86c |
| a genomics or config text file was typed as bytes, a vCard, or the PDF viewer | ``test_text_formats_are_typed_and_rendered_as_text`` | c95b7f676, ab535c027, 7c4c73994 |
"""

from __future__ import annotations

import atexit
import io
import os
import shutil
import tempfile
from http.cookies import SimpleCookie
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

from hypothesis import given
from hypothesis import strategies as st

from openai4s.config import Config, LLMConfig
from openai4s.server import base_path
from openai4s.server import gateway as gateway_mod
from openai4s.server.renderers import RendererRegistry
from openai4s.server.security_headers import artifact_content_disposition

# --------------------------------------------------------------------------- #
# static files
# --------------------------------------------------------------------------- #


def _static_tree() -> tuple[str, str, set[str]]:
    """A web UI root with a sibling whose name extends it, and links out."""

    top = os.path.realpath(tempfile.mkdtemp(prefix="prop-static-"))
    root = os.path.join(top, "webui")
    sibling = os.path.join(top, "webui_sibling")  # shares the root's prefix
    outside = os.path.join(top, "outside")
    for folder in (root, os.path.join(root, "sub"), sibling, outside):
        os.makedirs(folder, exist_ok=True)
    inside_files = {
        os.path.join(root, "index.html"),
        os.path.join(root, "app.js"),
        os.path.join(root, "sub", "x.css"),
    }
    for path in inside_files:
        Path(path).write_text("ok", encoding="utf-8")
    Path(sibling, "secret.txt").write_text("sibling", encoding="utf-8")
    Path(outside, "secret.txt").write_text("outside", encoding="utf-8")
    os.symlink(os.path.join(outside, "secret.txt"), os.path.join(root, "link_out"))
    os.symlink(outside, os.path.join(root, "linkdir"))
    os.symlink(os.path.join(root, "app.js"), os.path.join(root, "inlink"))
    atexit.register(shutil.rmtree, top, ignore_errors=True)
    return top, root, inside_files


_STATIC_TOP, _STATIC_ROOT, _STATIC_INSIDE = _static_tree()
_SEGMENTS = (
    "..",
    ".",
    "",
    "sub",
    "x.css",
    "app.js",
    "index.html",
    "link_out",
    "linkdir",
    "inlink",
    "secret.txt",
    "outside",
    "webui",
    "webui_sibling",
    _STATIC_TOP.lstrip("/"),
)


_TARGETS = (
    ["webui_sibling", "secret.txt"],
    ["outside", "secret.txt"],
    ["webui", "sub", "x.css"],
    ["link_out"],
    ["linkdir", "secret.txt"],
    ["inlink"],
    ["sub", "..", "app.js"],
)


@given(
    # A climb out of the root followed by a name that matters, so the escapes
    # are generated often; then anything at all from the same alphabet.
    segments=st.one_of(
        st.builds(
            lambda ups, middle, target: [".."] * ups + middle + target,
            st.integers(min_value=0, max_value=3),
            st.lists(st.sampled_from(("", ".", "sub")), max_size=2),
            st.sampled_from(_TARGETS),
        ),
        st.lists(st.sampled_from(_SEGMENTS), min_size=1, max_size=6),
    ),
    absolute=st.booleans(),
)
def test_a_static_path_resolves_only_to_a_regular_file_inside_the_ui_root(
    segments, absolute
):
    """Whatever ``/static/<rel>`` names -- ``..``, an absolute path, a sibling
    folder whose name starts with the root's, a link planted in the tree --
    the file served is a regular file whose real path is inside the root.

    Generalises: e784433dd
    """

    rel = ("/" if absolute else "") + "/".join(segments)
    with mock.patch.object(gateway_mod, "WEBUI_DIR", Path(_STATIC_ROOT)):
        target, status = gateway_mod._resolve_static_file(rel)
        # Liveness: a plain file of the tree is still served.
        served, _ = gateway_mod._resolve_static_file("sub/x.css")
    assert served is not None and str(served) in _STATIC_INSIDE
    if target is None:
        assert status in (403, 404)
        return
    real = os.path.realpath(str(target))
    assert os.path.commonpath((_STATIC_ROOT, real)) == _STATIC_ROOT, rel
    assert real in _STATIC_INSIDE, rel
    assert os.path.isfile(real)


# --------------------------------------------------------------------------- #
# response head
# --------------------------------------------------------------------------- #

_HANDLER_DATA = tempfile.mkdtemp(prefix="prop-http-handler-")
atexit.register(shutil.rmtree, _HANDLER_DATA, ignore_errors=True)
_HANDLER_CLASS = None


def _handler_class():
    global _HANDLER_CLASS
    if _HANDLER_CLASS is None:
        cfg = Config(
            data_dir=Path(_HANDLER_DATA),
            llm=LLMConfig(provider="deepseek", api_key="test-key"),
        )

        class _Hub:
            def emitter(self, root_frame_id):
                return lambda event: None

            def broadcast(self, root_frame_id, event):
                return None

        runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
        atexit.register(runner.close)
        _HANDLER_CLASS = (gateway_mod.make_handler(cfg, _Hub(), runner), runner)
    return _HANDLER_CLASS[0]


_latin1 = st.text(alphabet=st.characters(min_codepoint=0x20, max_codepoint=0xFF))
_header_value = st.lists(
    st.one_of(_latin1, st.sampled_from(("\r", "\n", "\r\n", "\r\nX-Evil: 1"))),
    max_size=4,
).map("".join)


@given(
    ctype=_header_value,
    request_id=_header_value,
    extra=st.dictionaries(
        st.sampled_from(("Location", "Content-Disposition", "X-Custom", "ETag")),
        _header_value,
        max_size=3,
    ),
)
def test_no_header_value_adds_a_line_to_the_response_head(ctype, request_id, extra):
    """Every value the response writer puts in a header stays on its own line:
    the head holds exactly the headers written, whatever CR/LF a value carried.

    Generalises: 5d956872d
    """

    handler = object.__new__(_handler_class())
    handler.wfile = io.BytesIO()
    handler.request_version = "HTTP/1.1"
    handler.requestline = "GET / HTTP/1.1"
    handler.command = "GET"
    handler._correlation_id = request_id
    handler._send(200, b"body", ctype, extra=dict(extra), security={})

    head, _, body = handler.wfile.getvalue().partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    assert lines[0].startswith("HTTP/1.1 200")
    names = []
    for line in lines[1:]:
        assert "\r" not in line and "\n" not in line
        names.append(line.split(":", 1)[0])
    expected = {"Server", "Date", "Content-Type", "Content-Length", "Cache-Control"}
    expected |= set(extra)
    if request_id:
        expected.add("X-Request-Id")
    assert set(names) == expected
    assert len(names) == len(expected)
    assert body == b"body"


# --------------------------------------------------------------------------- #
# Content-Disposition
# --------------------------------------------------------------------------- #

_name_text = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",)), min_size=0, max_size=60
)


@given(name=_name_text, attachment=st.booleans())
def test_the_artifact_disposition_is_one_safe_header_that_keeps_the_name(
    name, attachment
):
    """``Content-Disposition`` for an Artifact is one latin-1 header line with an
    ASCII ``filename`` that cannot end or escape its quotes and a ``filename*``
    that decodes to the name's last path component (or the fallback).

    Generalises: 4ee40d417
    """

    value = artifact_content_disposition(
        name, "artifact", disposition="attachment" if attachment else "inline"
    )
    value.encode("latin-1")  # a header value the stdlib can send at all
    assert all(ch >= " " and ch != "\x7f" for ch in value), value
    kind, ascii_part, utf8_part = value.split("; ")
    assert kind == ("attachment" if attachment else "inline")
    assert ascii_part.startswith('filename="') and ascii_part.endswith('"')
    inner = ascii_part[len('filename="') : -1]
    assert '"' not in inner and "\\" not in inner and "/" not in inner
    assert utf8_part.startswith("filename*=UTF-8''")
    decoded = unquote(utf8_part[len("filename*=UTF-8''") :], errors="strict")
    assert decoded and "/" not in decoded and "\\" not in decoded and '"' not in decoded
    last = name.replace("\\", "/").rsplit("/", 1)[-1]
    if decoded != "artifact":
        # What is sent is the stored name's own characters, in order.
        it = iter(last)
        assert all(ch in it for ch in decoded), (last, decoded)


# --------------------------------------------------------------------------- #
# byte ranges
# --------------------------------------------------------------------------- #

# Mostly near the body's size (so bounds land on both sides of the end), and
# sometimes far past what any size can be.
_digits = st.one_of(
    st.just(""),
    st.integers(min_value=0, max_value=6000).map(str),
    st.integers(min_value=0, max_value=10**21).map(str),
)


@given(
    size=st.integers(min_value=0, max_value=5000),
    first=_digits,
    last=_digits,
    unit=st.sampled_from(("bytes", "BYTES", "items")),
    spaces=st.sampled_from(("", " ")),
    if_range=st.sampled_from((None, '"v1"', '"other"', 'W/"v1"')),
    etag=st.sampled_from((None, '"v1"')),
)
def test_a_byte_range_is_inside_the_body_or_refused(
    size, first, last, unit, spaces, if_range, etag
):
    """A ``Range`` either serves the whole body, is answered 416, or names an
    interval ``first <= last < size`` that is what the client asked for; an
    ``If-Range`` that is not exactly the strong ETag serves the whole body.

    Generalises: 78f2f36d9, 8639a0fae
    """

    header = f"{unit}{spaces}={spaces}{first}-{last}"
    headers = {"Range": header}
    if if_range is not None:
        headers["If-Range"] = if_range
    got = gateway_mod._byte_range(headers, size, etag=etag)
    if if_range is not None and if_range != etag:
        assert got is None
        return
    if (
        unit == "items"
        or (first == "" and last == "")
        or max(len(first), len(last)) > 19
    ):
        # Another unit, no bounds, or more digits than a size can have: the
        # header is malformed and the whole body is served.
        assert got is None
        return
    if got is None:
        # Whole body: only for a backwards range.
        assert first != "" and last != "" and int(last) < int(first)
        return
    if got == gateway_mod._UNSATISFIABLE:
        assert size == 0 or (first != "" and int(first) >= size) or last in ("0",)
        return
    start, end = got
    assert 0 <= start <= end < size
    if first == "":
        assert end == size - 1 and end - start + 1 == min(int(last), size)
    else:
        assert start == int(first)
        assert end == (size - 1 if last == "" else min(int(last), size - 1))


# --------------------------------------------------------------------------- #
# base path
# --------------------------------------------------------------------------- #

_seg = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_", min_size=1, max_size=6
)
_base = st.lists(_seg, min_size=1, max_size=3).map(lambda s: "/" + "/".join(s))
_route = st.tuples(
    _seg,
    st.lists(
        st.text(alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_.", max_size=6),
        max_size=3,
    ),
).map(lambda t: "/" + "/".join([t[0], *t[1]]))


@given(base=_base, path=_route, glued=_seg)
def test_the_base_path_comes_off_exactly_once_and_goes_back_on(base, path, glued):
    """Under ``OPENAI4S_BASE_PATH`` a request path loses the base exactly once,
    a path that only starts with the same letters keeps it, the bare base
    redirects, and a path-absolute Location gets the base put back.

    Generalises: bdf7c78af
    """

    assert base_path.normalize(base) == base
    assert base_path.strip(base + path, base) == (path, False)
    assert base_path.strip(base, base) == (base, True)
    # `/bio` + `logy/...`: a different path, served as is.
    other = base + glued + path
    assert base_path.strip(other, base) == (other, False)
    # A proxy that already stripped the base forwards the bare route.
    if not (path == base or path.startswith(base + "/")):
        assert base_path.strip(path, base) == (path, False)
        located = base_path.prefix_location(path, base)
        assert located == base + path
        assert base_path.strip(located, base) == (path, False)
        assert base_path.prefix_location(located, base) == located
    # Never a scheme-relative or absolute URL.
    assert base_path.prefix_location("/" + path, base) == "/" + path
    assert base_path.prefix_location("https://x" + path, base) == "https://x" + path


_cookie_name = st.sampled_from(("os_token", "team_session", "theme", "a"))
_cookie_value = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789", min_size=1, max_size=8
)


@given(pairs=st.lists(st.tuples(_cookie_name, _cookie_value), min_size=1, max_size=6))
def test_under_a_base_path_the_first_cookie_of_a_name_is_read(pairs):
    """Under a base path each cookie name reads the first value the browser
    sent (the longest path, the one this deployment set); a header with no
    repeated name is left exactly as it came.

    Generalises: 27e1cf86c
    """

    raw = "; ".join(f"{name}={value}" for name, value in pairs)
    headers = {"Cookie": raw}
    base_path.keep_scoped_cookies(headers)
    jar = SimpleCookie(headers["Cookie"])
    first: dict[str, str] = {}
    for name, value in pairs:
        first.setdefault(name, value)
    assert {name: morsel.value for name, morsel in jar.items()} == first
    if len(first) == len(pairs):
        assert headers["Cookie"] == raw


# --------------------------------------------------------------------------- #
# content types and renderers
# --------------------------------------------------------------------------- #

_stem = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-.",
    min_size=1,
    max_size=12,
).filter(lambda s: not s.startswith("."))
_GENOMICS_TEXT = (
    ".vcf",
    ".bed",
    ".bedgraph",
    ".gff",
    ".gff3",
    ".gtf",
    ".sam",
    ".fastq",
    ".fq",
)
_BINARY = (".bam", ".bai", ".cram", ".h5ad", ".rds", ".rdata", ".rda", ".parquet")
_TEXT_RENDERED = (
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".sh",
    ".sql",
    ".md",
    ".txt",
)


def _case(ext: str, upper: bool) -> str:
    return ext.upper() if upper else ext


@given(
    stem=_stem,
    genomics=st.sampled_from(_GENOMICS_TEXT),
    binary=st.sampled_from(_BINARY),
    text_ext=st.sampled_from(_TEXT_RENDERED),
    upper=st.booleans(),
    kind=st.sampled_from((None, "report", "")),
)
def test_text_formats_are_typed_and_rendered_as_text(
    stem, genomics, binary, text_ext, upper, kind
):
    """A genomics text format is served as UTF-8 text and a binary data format
    as bytes, whatever the stem and case; a config, shell or Markdown file --
    kind ``report`` included -- gets a text viewer, never the PDF viewer or
    the download fallback.

    Generalises: c95b7f676, ab535c027, 7c4c73994
    """

    assert (
        gateway_mod._guess_ctype(stem + _case(genomics, upper))
        == "text/plain; charset=utf-8"
    )
    assert gateway_mod._guess_ctype(stem + _case(binary, upper)) == (
        "application/octet-stream"
    )
    filename = stem + text_ext
    chosen = RendererRegistry().select(
        {
            "artifact_id": "a1",
            "version_id": "v1",
            "filename": filename,
            "content_type": gateway_mod._guess_ctype(filename),
            "kind": kind,
        }
    )
    assert chosen["renderer"]["renderer_id"] not in ("pdf", "download"), (
        filename,
        chosen["matched_by"],
    )
