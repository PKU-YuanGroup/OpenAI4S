"""H-104: a Word ``.docx`` opens as a read-only preview, not a download tile.

The server converts the file with the standard library only (``zipfile`` +
``ElementTree``) into escaped HTML -- paragraphs, headings, lists, tables and
inline pictures -- plus a word count and an excerpt. Every refusal the
converter owes an untrusted file is pinned here: zip bombs, DOCTYPEs, foreign
compression, legacy ``.doc``, and relationships that point outside the file.
"""

from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path

import pytest

from openai4s.server import docx_preview
from openai4s.server.docx_preview import DocxPreviewError, convert_docx, count_words
from openai4s.server.renderers import RendererRegistry
from tests.test_artifact_workbench import _call, _save_snapshot, _setup

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
DOC_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument"
)
IMAGE_TYPE = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
LINK_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink"
)
STYLES_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles"
)
NUMBERING_TYPE = (
    "http://schemas.openxmlformats.org/officeDocument/2006/relationships/numbering"
)

#: A 1x1 PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)

STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles xmlns:w="{W}">
  <w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/></w:style>
  <w:style w:type="paragraph" w:styleId="1"><w:name w:val="heading 1"/></w:style>
  <w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>
</w:styles>"""

NUMBERING = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:numbering xmlns:w="{W}">
  <w:abstractNum w:abstractNumId="0">
    <w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl>
    <w:lvl w:ilvl="1"><w:numFmt w:val="bullet"/></w:lvl>
  </w:abstractNum>
  <w:abstractNum w:abstractNumId="1">
    <w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl>
  </w:abstractNum>
  <w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>
  <w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num>
</w:numbering>"""


def _p(
    text: str,
    *,
    style: str = "",
    num: tuple[int, int] | None = None,
    run_props: str = "",
) -> str:
    ppr = ""
    if style or num:
        inner = f'<w:pStyle w:val="{style}"/>' if style else ""
        if num:
            inner += f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>'
        ppr = f"<w:pPr>{inner}</w:pPr>"
    rpr = f"<w:rPr>{run_props}</w:rPr>" if run_props else ""
    return f'<w:p>{ppr}<w:r>{rpr}<w:t xml:space="preserve">{text}</w:t></w:r></w:p>'


def _document(body: str) -> str:
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{W}" xmlns:r="{R}" '
        'xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
        f"<w:body>{body}<w:sectPr/></w:body></w:document>"
    )


def _drawing(rid: str, *, attr: str = "embed", alt: str = "a figure") -> str:
    return (
        "<w:r><w:drawing><wp:inline>"
        f'<wp:docPr id="1" name="Picture 1" descr="{alt}"/>'
        "<a:graphic><a:graphicData><a:blip "
        f'r:{attr}="{rid}"/></a:graphicData></a:graphic>'
        "</wp:inline></w:drawing></w:r>"
    )


def _docx(
    body: str,
    *,
    rels: list[tuple[str, str, str, bool]] = (),  # type: ignore[assignment]
    extra: dict[str, bytes] | None = None,
    document_compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    package_rels = (
        f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{PKG}">'
        f'<Relationship Id="rId1" Type="{DOC_TYPE}" Target="word/document.xml"/>'
        "</Relationships>"
    )
    entries = [
        ("rIdS", STYLES_TYPE, "styles.xml", False),
        ("rIdN", NUMBERING_TYPE, "numbering.xml", False),
        *rels,
    ]
    doc_rels = f'<?xml version="1.0" encoding="UTF-8"?><Relationships xmlns="{PKG}">'
    for rid, kind, target, external in entries:
        mode = ' TargetMode="External"' if external else ""
        doc_rels += f'<Relationship Id="{rid}" Type="{kind}" Target="{target}"{mode}/>'
    doc_rels += "</Relationships>"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("_rels/.rels", package_rels)
        archive.writestr("word/_rels/document.xml.rels", doc_rels)
        archive.writestr("word/styles.xml", STYLES)
        archive.writestr("word/numbering.xml", NUMBERING)
        archive.writestr(
            zipfile.ZipInfo("word/document.xml"),
            _document(body),
            compress_type=document_compression,
        )
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _write(tmp_path: Path, data: bytes, name: str = "brief.docx") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


BRIEF_BODY = (
    _p("Quarterly brief", style="Title")
    + _p("Findings", style="1")
    + '<w:p><w:r><w:t xml:space="preserve">Growth was </w:t></w:r>'
    + "<w:r><w:rPr><w:b/></w:rPr><w:t>strong</w:t></w:r>"
    + '<w:r><w:rPr><w:i/></w:rPr><w:t xml:space="preserve"> overall</w:t></w:r>'
    + '<w:hyperlink r:id="rIdL"><w:r><w:t xml:space="preserve"> see source</w:t></w:r></w:hyperlink></w:p>'
    + _p("first bullet", num=(1, 0))
    + _p("nested bullet", num=(1, 1))
    + _p("second bullet", num=(1, 0))
    + _p("step one", num=(2, 0))
    + _p("step two", num=(2, 0))
    + "<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/></w:tblGrid>"
    + '<w:tr><w:trPr><w:tblHeader/></w:trPr><w:tc><w:tcPr><w:gridSpan w:val="2"/></w:tcPr>'
    + _p("Metric header")
    + "</w:tc></w:tr><w:tr><w:tc>"
    + _p("yield")
    + "</w:tc><w:tc>"
    + _p("42")
    + "</w:tc></w:tr></w:tbl>"
    + "<w:p>"
    + _drawing("rIdImg")
    + "</w:p>"
    + "<w:p></w:p>"
    + "<w:p><w:del><w:r><w:delText>removed words</w:delText></w:r></w:del></w:p>"
    + _p("增长显著")
)


def _brief(tmp_path: Path) -> Path:
    return _write(
        tmp_path,
        _docx(
            BRIEF_BODY,
            rels=[
                ("rIdImg", IMAGE_TYPE, "media/image1.png", False),
                ("rIdL", LINK_TYPE, "https://example.invalid/secret-path", True),
            ],
            extra={"word/media/image1.png": PNG},
        ),
    )


# ---------------------------------------------------------------------------
# renderer selection
# ---------------------------------------------------------------------------


def test_a_docx_selects_the_word_renderer_by_name_type_and_container():
    registry = RendererRegistry(parquet_available=False)
    by_name = registry.select({"filename": "brief.docx"})
    assert by_name["renderer"]["renderer_id"] == "word"
    assert by_name["renderer"]["capabilities"] == ["view"] or by_name["renderer"][
        "capabilities"
    ] == ("view",)
    by_type = registry.select(
        {
            "filename": "brief",
            "content_type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        }
    )
    assert by_type["renderer"]["renderer_id"] == "word"
    # A tool that stamped the report kind on a Word file must not send its zip
    # bytes to the Markdown viewer: the extension of a container wins.
    stamped = registry.select({"filename": "brief.docx", "kind": "report"})
    assert stamped["renderer"]["renderer_id"] == "word"
    # Legacy binary Word has no parser and stays a download.
    assert (
        registry.select({"filename": "old.doc"})["renderer"]["renderer_id"]
        == "download"
    )


# ---------------------------------------------------------------------------
# conversion
# ---------------------------------------------------------------------------


def test_paragraphs_headings_lists_tables_and_pictures_become_html(tmp_path):
    result = convert_docx(_brief(tmp_path), filename="brief.docx")
    page = result["html"]
    assert page.startswith("<!doctype html>")
    assert "<h1>Quarterly brief</h1>" in page
    # A localized style id ("1") is a heading by its style name.
    assert "<h1>Findings</h1>" in page
    assert "<strong>strong</strong>" in page and "<em> overall</em>" in page
    assert (
        "<ul><li>first bullet<ul><li>nested bullet</li></ul></li><li>second bullet</li></ul>"
        in page
    )
    assert "<ol><li>step one</li><li>step two</li></ol>" in page
    assert '<th colspan="2"><p>Metric header</p></th>' in page
    assert "<td><p>yield</p></td><td><p>42</p></td>" in page
    assert '<img src="data:image/png;base64,' in page and 'alt="a figure"' in page
    assert "removed words" not in page
    assert result["paragraphs"] == 13
    assert result["tables"] == 1
    assert result["images"] == 1 and result["images_omitted"] == 0
    assert result["truncated"] is False
    # 2 + 1 + 6 + 2 + 2 + 2 + 2 + 2 + 2 + 1 + 1 latin words, 4 CJK characters.
    assert result["word_count"] == 23 + 4
    assert result["excerpt"].splitlines()[:3] == [
        "Quarterly brief",
        "Findings",
        "Growth was strong overall see source",
    ]


def test_summary_mode_reads_no_picture_and_returns_no_html(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):  # pragma: no cover - failing is the assertion
        raise AssertionError("a summary must not read pictures")

    monkeypatch.setattr(docx_preview._Images, "_source", refuse)
    result = convert_docx(_brief(tmp_path), filename="brief.docx", include_html=False)
    assert "html" not in result
    assert result["word_count"] == 27
    assert result["excerpt"].startswith("Quarterly brief")


def test_document_text_is_escaped_and_no_active_markup_survives(tmp_path):
    hostile = "&lt;script&gt;alert(1)&lt;/script&gt;&lt;img src=x onerror=alert(2)&gt;"
    body = (
        _p(hostile)
        + "<w:p>"
        + _drawing("rIdImg", alt="x&quot; onload=&quot;alert(3)")
        + "</w:p>"
    )
    path = _write(
        tmp_path,
        _docx(
            body,
            rels=[("rIdImg", IMAGE_TYPE, "media/image1.png", False)],
            extra={"word/media/image1.png": PNG},
        ),
    )
    page = convert_docx(path)["html"]
    # The file's text arrives as text: `<script>` and `<img onerror>` are shown,
    # never parsed as markup, and the description stays inside its attribute.
    assert "<script" not in page.lower()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "&lt;img src=x onerror=alert(2)&gt;" in page
    assert 'alt="x&quot; onload=&quot;alert(3)"' in page
    assert "<img src=x" not in page


def test_external_relationships_are_never_followed(tmp_path):
    body = (
        "<w:p>"
        + _drawing("rIdRemote", attr="link")
        + "</w:p><w:p>"
        + _drawing("rIdEscape")
        + "</w:p>"
        + '<w:p><w:hyperlink r:id="rIdL"><w:r><w:t>click</w:t></w:r></w:hyperlink></w:p>'
    )
    path = _write(
        tmp_path,
        _docx(
            body,
            rels=[
                ("rIdRemote", IMAGE_TYPE, "https://example.invalid/track.png", True),
                ("rIdEscape", IMAGE_TYPE, "../../../etc/passwd", False),
                ("rIdL", LINK_TYPE, "https://example.invalid/secret", True),
            ],
        ),
    )
    result = convert_docx(path)
    page = result["html"]
    assert "example.invalid" not in page and "passwd" not in page
    assert "href" not in page
    assert '<span class="docx-link">click</span>' in page
    assert result["images"] == 0 and result["images_omitted"] == 2
    assert page.count('class="docx-missing"') == 2


def test_a_picture_that_is_not_an_image_format_is_a_placeholder(tmp_path):
    body = "<w:p>" + _drawing("rIdImg") + "</w:p>"
    path = _write(
        tmp_path,
        _docx(
            body,
            rels=[("rIdImg", IMAGE_TYPE, "media/image1.png", False)],
            extra={"word/media/image1.png": b"<svg onload=alert(1)>"},
        ),
    )
    result = convert_docx(path)
    assert "data:" not in result["html"] and "svg" not in result["html"]
    assert result["images_omitted"] == 1


# ---------------------------------------------------------------------------
# refusals
# ---------------------------------------------------------------------------


def _refusal(path: Path) -> DocxPreviewError:
    with pytest.raises(DocxPreviewError) as caught:
        convert_docx(path)
    return caught.value


def test_a_document_part_past_its_cap_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(docx_preview, "MAX_DOCUMENT_XML_BYTES", 16 * 1024)
    path = _write(tmp_path, _docx(_p("a" * 64) * 2000))
    error = _refusal(path)
    assert error.status == 413 and error.code == "too_large_to_inspect"


def test_pictures_share_one_inflation_budget(tmp_path, monkeypatch):
    big = PNG + b"\x00" * (400 * 1024)
    monkeypatch.setattr(docx_preview, "MAX_INFLATED_BYTES", 1024 * 1024)
    body = "".join("<w:p>" + _drawing(f"rId{i}") + "</w:p>" for i in range(6))
    path = _write(
        tmp_path,
        _docx(
            body,
            rels=[
                (f"rId{i}", IMAGE_TYPE, f"media/image{i}.png", False) for i in range(6)
            ],
            extra={f"word/media/image{i}.png": big for i in range(6)},
        ),
    )
    error = _refusal(path)
    assert error.status == 413


def test_a_markup_cap_cuts_the_preview_and_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(docx_preview, "MAX_HTML_CHARS", 2_000)
    path = _write(
        tmp_path, _docx("".join(_p(f"paragraph {i} " + "x" * 40) for i in range(200)))
    )
    result = convert_docx(path)
    assert result["truncated"] is True
    assert "docx-cut" in result["html"]
    assert len(result["html"]) < 6_000
    # The count still covers the whole document.
    assert result["word_count"] == 600


def test_doctype_and_entities_are_refused(tmp_path):
    data = _docx(_p("hi"))
    buffer = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(buffer, "w") as out,
    ):
        for info in source.infolist():
            payload = source.read(info)
            if info.filename == "word/document.xml":
                payload = payload.replace(
                    b"<w:document",
                    b'<!DOCTYPE d [<!ENTITY x "boom">]><w:document',
                    1,
                )
            out.writestr(info.filename, payload)
    error = _refusal(_write(tmp_path, buffer.getvalue()))
    assert error.status == 422 and error.code == "invalid_file"


def test_foreign_compression_legacy_doc_and_other_containers_are_refused(tmp_path):
    bz = _write(
        tmp_path, _docx(_p("hi"), document_compression=zipfile.ZIP_BZIP2), "bz.docx"
    )
    assert _refusal(bz).code == "unsupported_format"
    legacy = _write(
        tmp_path, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 512, "old.docx"
    )
    assert _refusal(legacy).code == "unsupported_format"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("xl/workbook.xml", "<workbook/>")
    workbook = _write(tmp_path, buffer.getvalue(), "book.docx")
    error = _refusal(workbook)
    assert error.code == "unsupported_format" and "Excel" in error.message
    text = _write(tmp_path, b"just text", "notes.docx")
    assert _refusal(text).code == "invalid_file"


def test_word_count_counts_cjk_characters_and_skips_bare_punctuation():
    assert count_words("Hello, world — 你好世界 x2") == 7


# ---------------------------------------------------------------------------
# the routes, with the Stage 9 workbench flag OFF
# ---------------------------------------------------------------------------


def test_routes_answer_a_summary_and_an_inert_document(tmp_path):
    _cfg, runner, handler, fid = _setup(tmp_path, workbench=False)
    workspace = runner.workspace_for_branch(fid, fid)
    saved = _save_snapshot(
        runner,
        fid,
        workspace / "brief.docx",
        _brief(tmp_path).read_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    )
    base = f"/artifacts/{saved['artifact_id']}/word-preview"

    code, summary = _call(
        handler, "GET", base, query={"version_id": [saved["version_id"]]}
    )
    assert code == 200
    assert summary["word_count"] == 27 and summary["version_id"] == saved["version_id"]
    assert summary["filename"] == "brief.docx" and "html" not in summary

    replies: list[tuple] = []
    handler._query = lambda: {}
    handler._json = lambda value, code=200: replies.append((code, value, None))
    handler._send = lambda code, data, ctype, extra=None, security=None: replies.append(
        (code, data, ctype, security or {})
    )
    handler._api("GET", base + "/document")
    code, data, ctype, security = replies[-1]
    assert code == 200 and ctype.startswith("text/html")
    assert b"<h1>Quarterly brief</h1>" in data
    policy = security["Content-Security-Policy"]
    assert "script-src 'none'" in policy and "connect-src 'none'" in policy

    code, missing = _call(handler, "GET", "/artifacts/a-missing/word-preview")
    assert code == 404 and missing["code"] == "artifact_not_found"
    text = _save_snapshot(
        runner, fid, workspace / "notes.docx", b"plain", content_type="text/plain"
    )
    code, refused = _call(
        handler, "GET", f"/artifacts/{text['artifact_id']}/word-preview"
    )
    assert code == 422 and refused["code"] == "invalid_file"
    runner.close()
