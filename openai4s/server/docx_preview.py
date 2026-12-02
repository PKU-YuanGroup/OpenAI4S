"""Read-only preview of a Word ``.docx`` file, standard library only (H-104).

A Word brief had no preview at all: the viewer offered a download and nothing
else. This module turns one ``.docx`` into a small, self-contained HTML
document (paragraphs, headings, bulleted and numbered lists, tables, inline
images) plus the numbers the viewer's header and the answer card need (a word
count and a text excerpt).

The file is untrusted, so every step is bounded and nothing in it is acted on:

* the archive is opened with ``zipfile`` only after a size check; it may hold
  at most ``MAX_MEMBERS`` members, each read through a counter that stops at its
  own cap and at a shared inflation budget (a zip bomb stops at the cap, not at
  what the header claims); only stored and deflate members are read;
* XML is fed to ``ElementTree`` in chunks through a target that refuses a
  DOCTYPE, after a byte screen that refuses ``<!DOCTYPE``/``<!ENTITY`` outright;
* relationships whose ``TargetMode`` is ``External`` are never followed: a
  hyperlink keeps its text and loses its address, a linked picture becomes a
  placeholder, and a target that leaves the package is ignored;
* macros, OLE objects, fields, embedded fonts and anything else executable are
  not read; the output has a fixed tag set, every piece of document text is
  escaped, the only attribute values taken from the file are an escaped image
  description and a bounded integer column span, and pictures are inlined as
  ``data:`` URIs only when their magic bytes say PNG, JPEG, GIF, WebP or BMP.

The HTML is served with the inert Artifact policy (no script, no fetches) and
shown in the viewer's empty-sandbox frame.
"""

from __future__ import annotations

import base64
import codecs
import html
import posixpath
import re
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from openai4s.server.artifact_workbench import WorkbenchError

#: The ``.docx`` file itself.
MAX_DOCX_BYTES = 64 << 20
#: Members in the zip directory.
MAX_MEMBERS = 10_000
#: The main document part, inflated.
MAX_DOCUMENT_XML_BYTES = 48 << 20
#: Relationships, styles and numbering, inflated, each.
MAX_PART_XML_BYTES = 8 << 20
#: Everything one preview inflates, all parts and pictures together.
MAX_INFLATED_BYTES = 128 << 20
#: One inlined picture, and all of them together.
MAX_IMAGE_BYTES = 5 << 20
MAX_IMAGE_TOTAL_BYTES = 16 << 20
MAX_IMAGES = 100
#: Markup characters the preview keeps (pictures not counted), and blocks.
MAX_HTML_CHARS = 4 << 20
MAX_BLOCKS = 20_000
#: Nesting the XML may reach before it is refused.
MAX_XML_DEPTH = 256
#: Characters of the excerpt an answer card shows.
EXCERPT_CHARS = 600
#: The widest column span a table cell may claim.
MAX_COLUMN_SPAN = 64

_CHUNK = 64 * 1024
_ZIP_MAGIC = b"PK\x03\x04"
_CENTRAL_ENTRY = b"PK\x01\x02"
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_FORBIDDEN_XML = re.compile(rb"<!(?:DOCTYPE|ENTITY)")
_XML_ENCODING = re.compile(
    rb"\s*(?:\xef\xbb\xbf)?<\?xml[^>]*?encoding\s*=\s*[\"']([A-Za-z0-9._-]+)[\"']"
)

_W_NS = frozenset(
    {
        "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "http://purl.oclc.org/ooxml/wordprocessingml/main",
    }
)
_R_NS = frozenset(
    {
        "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "http://purl.oclc.org/ooxml/officeDocument/relationships",
    }
)
_A_NS = frozenset(
    {
        "http://schemas.openxmlformats.org/drawingml/2006/main",
        "http://purl.oclc.org/ooxml/drawingml/main",
    }
)
_WP_NS = frozenset(
    {
        "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
        "http://purl.oclc.org/ooxml/drawingml/wordprocessingDrawing",
    }
)
_MC_NS = "http://schemas.openxmlformats.org/markup-compatibility/2006"
_V_NS = "urn:schemas-microsoft-com:vml"

#: Word elements whose whole subtree is left out: deleted text, field codes,
#: text boxes (their paragraphs cannot nest inside a paragraph), section
#: properties, and the "before" side of tracked formatting changes.
_SKIPPED = frozenset(
    {
        "del",
        "moveFrom",
        "delText",
        "instrText",
        "delInstrText",
        "txbxContent",
        "sectPr",
        "sdtPr",
        "sdtEndPr",
        "customXmlPr",
        "rPrChange",
        "pPrChange",
        "tcPrChange",
        "trPrChange",
        "tblPrChange",
        "tblPrExChange",
        "sectPrChange",
        "numberingChange",
        "footnoteReference",
        "endnoteReference",
        "commentReference",
        "annotationRef",
        "tblGrid",
    }
)
#: Run properties the preview shows; everything else (fonts, colours, sizes)
#: is the stylesheet's business, not the file's.
_RUN_FLAGS = frozenset({"b", "i", "u", "strike", "dstrike"})
_CJK = "぀-ヿ㐀-䶿一-鿿豈-﫿가-힯" "\U00020000-\U0002fa1f"
_WORDS = re.compile(rf"[{_CJK}]|[^\s{_CJK}]+")
_HAS_WORD = re.compile(r"\w")
_NON_SPACE = re.compile(r"\S+")

#: Text the preview itself writes into the document, in both UI languages:
#: the HTML is built once per version and read by either.
_MISSING_IMAGE = "[image not shown · 图片未显示]"
_PREVIEW_CUT = "Preview ends here; download the file for the rest. · 预览到此为止，其余内容请下载原文件。"

_STYLE = """
:root{color-scheme:light}
html{background:#fff}
body{margin:0;padding:28px 32px 48px;color:#1f2328;background:#fff;
font:15px/1.6 system-ui,-apple-system,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif}
article{max-width:860px;margin:0 auto;overflow-wrap:anywhere}
h1,h2,h3,h4,h5,h6{line-height:1.3;margin:1.2em 0 .5em}
h1{font-size:1.7em}h2{font-size:1.4em}h3{font-size:1.2em}h4,h5,h6{font-size:1.05em}
p{margin:.45em 0}
p,li,td,th,h1,h2,h3,h4,h5,h6{white-space:pre-wrap;tab-size:4}
ul,ol{margin:.4em 0;padding-left:1.6em}
table{border-collapse:collapse;margin:.8em 0;max-width:100%;display:block;overflow-x:auto}
td,th{border:1px solid #c9ced6;padding:4px 8px;vertical-align:top;text-align:left}
th{background:#f3f4f6}
td p,th p{margin:.15em 0}
img{max-width:100%;height:auto;vertical-align:middle}
.docx-link{color:#0b57d0;text-decoration:underline}
.docx-missing,.docx-cut{color:#6b7280;font-size:.9em}
.docx-cut{border-top:1px dashed #c9ced6;margin-top:1.5em;padding-top:.6em}
"""


class DocxPreviewError(WorkbenchError):
    """A refusal with a stable code, answered as JSON by the route."""


def _too_large(message: str) -> DocxPreviewError:
    return DocxPreviewError(413, message, "too_large_to_inspect")


def _unsupported(message: str) -> DocxPreviewError:
    return DocxPreviewError(415, message, "unsupported_format")


def _invalid(message: str) -> DocxPreviewError:
    return DocxPreviewError(422, message, "invalid_file")


def _split(tag: str) -> tuple[str, str]:
    if tag.startswith("{"):
        namespace, _, local = tag[1:].partition("}")
        return namespace, local
    return "", tag


def _attr(attrib: dict[str, str], local: str, namespaces: frozenset[str]) -> str | None:
    for key, value in attrib.items():
        namespace, name = _split(key)
        if name == local and namespace in namespaces:
            return value
    return None


def _on(value: str | None) -> bool:
    """A Word on/off property: present without a value, or a true spelling."""

    return value is None or value.strip().lower() not in ("0", "false", "off", "none")


def _small_int(value: str | None, default: int, low: int, high: int) -> int:
    text = (value or "").strip()
    if not text.isdigit() or len(text) > 6:
        return default
    return max(low, min(high, int(text)))


def count_words(text: str) -> int:
    """Words as Word counts them: CJK characters one each, other runs by spaces.

    R1-ART-3: matched one at a time, never collected into a list -- one
    paragraph of a 66 KB file can hold millions of words."""

    return sum(1 for token in _WORDS.finditer(text) if _HAS_WORD.search(token.group()))


def _squeezed_head(text: str, size: int) -> str:
    """``" ".join(text.split())[:size]``, reading only the words it keeps."""

    words: list[str] = []
    length = 0
    for match in _NON_SPACE.finditer(text):
        words.append(match.group())
        length += len(words[-1]) + 1
        if length > size:
            break
    return " ".join(words)[:size]


def _image_type(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:2] == b"BM" and len(data) > 26:
        return "image/bmp"
    return None


def _resolve_part(directory: str, target: str) -> str | None:
    """A relationship target as a member name; None when it leaves the package."""

    if not target or "\\" in target or "://" in target or target.startswith("//"):
        return None
    joined = (
        target.lstrip("/")
        if target.startswith("/")
        else posixpath.join(directory, target)
    )
    normal = posixpath.normpath(joined)
    if normal in (".", "..") or normal.startswith(("../", "/")):
        return None
    return normal


# ---------------------------------------------------------------------------
# The package: bounded member reads and screened XML
# ---------------------------------------------------------------------------


class _Target:
    """An ``ElementTree.XMLParser`` target that refuses any DOCTYPE."""

    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise _invalid("the document XML declares a DOCTYPE; refused")

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        return None

    def end(self, tag: str) -> None:
        return None

    def data(self, text: str) -> None:
        return None

    def close(self) -> None:
        return None


class _Package:
    def __init__(self, archive: zipfile.ZipFile) -> None:
        self.archive = archive
        infos = archive.infolist()
        if len(infos) > MAX_MEMBERS:
            raise _too_large("the zip archive has too many members to inspect")
        self.members: dict[str, zipfile.ZipInfo] = {}
        for info in infos:
            if info.filename in self.members:
                raise _invalid("the zip archive repeats a member name")
            self.members[info.filename] = info
        self.inflated = 0

    def _open(self, name: str, limit: int) -> Any:
        info = self.members[name]
        if info.flag_bits & 0x1:
            raise _unsupported("encrypted Word documents are not previewed")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            # bzip2/lzma members decompress without an output bound per call,
            # which is exactly what a zip bomb wants.
            raise _unsupported("document parts must be stored or deflate-compressed")
        if info.file_size > limit:
            # The header can only make the refusal earlier; the counted read
            # below decides when it lies.
            raise _too_large(f"the part {name} is too large to preview")
        return self.archive.open(info)

    def _count(self, size: int, total: int, limit: int, name: str) -> None:
        self.inflated += size
        if total > limit:
            raise _too_large(f"the part {name} is too large to preview")
        if self.inflated > MAX_INFLATED_BYTES:
            raise _too_large("the document inflates past the preview budget")

    def read(self, name: str, limit: int) -> bytes:
        chunks: list[bytes] = []
        total = 0
        with self._open(name, limit) as stream:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                self._count(len(chunk), total, limit, name)
                chunks.append(chunk)
        return b"".join(chunks)

    def parse(self, name: str, target: _Target, limit: int) -> None:
        parser = ElementTree.XMLParser(target=target)  # type: ignore[arg-type]
        total = 0
        tail = b""
        first = True
        with self._open(name, limit) as stream:
            while True:
                chunk = stream.read(_CHUNK)
                if not chunk:
                    break
                total += len(chunk)
                self._count(len(chunk), total, limit, name)
                if first:
                    first = False
                    if chunk.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) or (
                        b"\x00" in chunk[:4]
                    ):
                        raise _invalid("the document XML must be UTF-8")
                    declared = _XML_ENCODING.match(chunk)
                    if declared and declared.group(1).lower() not in (
                        b"utf-8",
                        b"utf8",
                    ):
                        raise _invalid("the document XML must be UTF-8")
                window = tail + chunk
                if _FORBIDDEN_XML.search(window):
                    raise _invalid(
                        "the document XML declares a DOCTYPE or ENTITY; refused"
                    )
                tail = window[-16:]
                parser.feed(chunk)
        parser.close()


class _Relationships(_Target):
    def __init__(self) -> None:
        self.items: list[tuple[str, str, str, bool]] = []

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        if _split(tag)[1] == "Relationship" and len(self.items) < MAX_MEMBERS:
            self.items.append(
                (
                    attrib.get("Id") or "",
                    attrib.get("Type") or "",
                    attrib.get("Target") or "",
                    (attrib.get("TargetMode") or "").lower() == "external",
                )
            )


@dataclass
class _Rels:
    #: rId -> (relationship type, member name) for targets inside the package.
    internal: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: rIds whose target is external (never followed).
    external: set[str] = field(default_factory=set)

    def of_type(self, suffix: str) -> str | None:
        return next(
            (name for kind, name in self.internal.values() if kind.endswith(suffix)),
            None,
        )


def _relationships(package: _Package, part: str) -> _Rels:
    directory, base = posixpath.split(part)
    rels_name = posixpath.join(directory, "_rels", base + ".rels")
    rels = _Rels()
    if rels_name not in package.members:
        return rels
    target = _Relationships()
    package.parse(rels_name, target, MAX_PART_XML_BYTES)
    for rid, kind, raw, external in target.items:
        if not rid:
            continue
        name = None if external else _resolve_part(directory, raw)
        if name is None:
            rels.external.add(rid)
        else:
            rels.internal[rid] = (kind, name)
    return rels


@dataclass
class _Style:
    name: str = ""
    outline: int | None = None
    num_id: str | None = None
    ilvl: int | None = None


class _Styles(_Target):
    """``styleId`` -> name, outline level and list numbering, from styles.xml."""

    def __init__(self) -> None:
        self.styles: dict[str, _Style] = {}
        self._current: _Style | None = None
        self._in_ppr = False

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        namespace, local = _split(tag)
        if namespace not in _W_NS:
            return
        if local == "style":
            style_id = _attr(attrib, "styleId", _W_NS) or ""
            self._current = _Style()
            if style_id and len(self.styles) < 20_000:
                self.styles[style_id] = self._current
        elif self._current is None:
            return
        elif local == "name":
            self._current.name = (_attr(attrib, "val", _W_NS) or "")[:120]
        elif local == "pPr":
            self._in_ppr = True
        elif self._in_ppr and local == "outlineLvl":
            self._current.outline = _small_int(_attr(attrib, "val", _W_NS), 9, 0, 9)
        elif self._in_ppr and local == "numId":
            self._current.num_id = (_attr(attrib, "val", _W_NS) or "")[:16]
        elif self._in_ppr and local == "ilvl":
            self._current.ilvl = _small_int(_attr(attrib, "val", _W_NS), 0, 0, 8)

    def end(self, tag: str) -> None:
        namespace, local = _split(tag)
        if namespace not in _W_NS:
            return
        if local == "style":
            self._current = None
            self._in_ppr = False
        elif local == "pPr":
            self._in_ppr = False


class _Numbering(_Target):
    """Which list levels are bullets, from numbering.xml."""

    def __init__(self) -> None:
        self.abstract_of: dict[str, str] = {}
        self.formats: dict[tuple[str, int], str] = {}
        self._abstract: str | None = None
        self._num: str | None = None
        self._level: int | None = None

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        namespace, local = _split(tag)
        if namespace not in _W_NS:
            return
        if local == "abstractNum":
            self._abstract = (_attr(attrib, "abstractNumId", _W_NS) or "")[:16]
        elif local == "num":
            self._num = (_attr(attrib, "numId", _W_NS) or "")[:16]
        elif local == "abstractNumId" and self._num is not None:
            if len(self.abstract_of) < 20_000:
                self.abstract_of[self._num] = (_attr(attrib, "val", _W_NS) or "")[:16]
        elif local == "lvl" and self._abstract is not None:
            self._level = _small_int(_attr(attrib, "ilvl", _W_NS), 0, 0, 8)
        elif (
            local == "numFmt"
            and self._abstract is not None
            and self._level is not None
            and len(self.formats) < 200_000
        ):
            self.formats[(self._abstract, self._level)] = (
                _attr(attrib, "val", _W_NS) or ""
            )[:32]

    def end(self, tag: str) -> None:
        namespace, local = _split(tag)
        if namespace not in _W_NS:
            return
        if local == "abstractNum":
            self._abstract = None
        elif local == "num":
            self._num = None
        elif local == "lvl":
            self._level = None

    def ordered(self, num_id: str, level: int) -> bool:
        fmt = self.formats.get((self.abstract_of.get(num_id, ""), level), "")
        return fmt not in ("", "bullet", "none")


# ---------------------------------------------------------------------------
# The main document: a streaming converter
# ---------------------------------------------------------------------------


@dataclass
class _Run:
    flags: set[str] = field(default_factory=set)
    vert: str = ""
    text: list[str] = field(default_factory=list)


@dataclass
class _Para:
    style: str = ""
    num_id: str | None = None
    ilvl: int | None = None
    outline: int | None = None
    parts: list[str] = field(default_factory=list)
    plain: list[str] = field(default_factory=list)
    visible: bool = False


@dataclass
class _Container:
    """The body, or one table cell: blocks plus the lists still open in it."""

    out: list[str] = field(default_factory=list)
    lists: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class _Row:
    cells: list[str] = field(default_factory=list)
    header: bool = False


@dataclass
class _Cell:
    container: _Container = field(default_factory=_Container)
    span: int = 1
    merged: bool = False


@dataclass
class _Table:
    rows: list[str] = field(default_factory=list)
    row: _Row | None = None
    cell: _Cell | None = None


class _Images:
    def __init__(self, package: _Package, rels: _Rels, *, enabled: bool) -> None:
        self._package = package
        self._rels = rels
        self._enabled = enabled
        self._cache: dict[str, str | None] = {}
        self.shown = 0
        self.omitted = 0
        self._bytes = 0

    def tag(self, rid: str | None, linked: bool, alt: str) -> str:
        """The ``<img>`` for one picture, or the placeholder that replaces it."""

        source = None
        if rid and not linked and self._enabled:
            source = self._source(rid)
        if source is None:
            self.omitted += 1
            return f'<span class="docx-missing">{html.escape(_MISSING_IMAGE)}</span>'
        self.shown += 1
        label = html.escape(alt[:300], quote=True)
        return f'<img src="{source}" alt="{label}">'

    def _source(self, rid: str) -> str | None:
        if rid in self._cache:
            return self._cache[rid]
        source = None
        target = self._rels.internal.get(rid)
        if (
            self._enabled
            and target is not None
            and target[0].endswith("/image")
            and target[1] in self._package.members
            and len(self._cache) < MAX_IMAGES
        ):
            info = self._package.members[target[1]]
            if (
                info.file_size <= MAX_IMAGE_BYTES
                and self._bytes + info.file_size <= MAX_IMAGE_TOTAL_BYTES
            ):
                try:
                    data = self._package.read(target[1], MAX_IMAGE_BYTES)
                except (DocxPreviewError, zipfile.BadZipFile, zlib.error, EOFError):
                    # One unreadable picture is a placeholder, not a failed
                    # preview; the shared inflation budget still ends it all.
                    if self._package.inflated > MAX_INFLATED_BYTES:
                        raise
                    data = b""
                kind = _image_type(data)
                if kind and self._bytes + len(data) <= MAX_IMAGE_TOTAL_BYTES:
                    self._bytes += len(data)
                    encoded = base64.b64encode(data).decode("ascii")
                    source = f"data:{kind};base64,{encoded}"
        self._cache[rid] = source
        return source


class _Document(_Target):
    """``word/document.xml`` streamed into bounded, escaped HTML."""

    def __init__(
        self,
        *,
        styles: dict[str, _Style],
        numbering: _Numbering,
        images: _Images,
        keep_html: bool,
    ) -> None:
        self._styles = styles
        self._numbering = numbering
        self._images = images
        self._keep_html = keep_html
        self._depth = 0
        self._skip_from = 0
        self._body = _Container()
        self._containers: list[_Container] = [self._body]
        self._tables: list[_Table] = []
        self._para: _Para | None = None
        self._run: _Run | None = None
        self._in_ppr = False
        self._in_rpr = False
        self._in_tcpr = False
        self._in_trpr = False
        self._in_text = False
        self._image: dict[str, Any] | None = None
        self._chars = 0
        self.blocks = 0
        self.truncated = False
        self.words = 0
        self.paragraphs = 0
        self.tables = 0
        self.excerpt: list[str] = []
        self._excerpt_chars = 0

    # -- output budget -------------------------------------------------------

    def _room(self, size: int) -> bool:
        """Charge ``size`` markup characters; False once the preview is full.

        Every character is charged once, when it is first produced (a run's
        text, a tag around a block); assembling blocks from charged pieces is
        free. Once full, the preview stays full: nothing after the cut is kept,
        so no block is shown half.
        """

        if not self._keep_html or self.truncated:
            return False
        if self._chars + size > MAX_HTML_CHARS or self.blocks >= MAX_BLOCKS:
            self.truncated = True
            return False
        self._chars += size
        return True

    def _emit(self, piece: str, cost: int) -> None:
        if self._room(cost):
            self._containers[-1].out.append(piece)
            self.blocks += 1

    def _close_lists(self, container: _Container) -> None:
        # Closing tags are always written, so markup stays balanced at a cut.
        while container.lists:
            tag, _level = container.lists.pop()
            if self._keep_html:
                container.out.append(f"</li></{tag}>")

    # -- parser target -------------------------------------------------------

    def start(self, tag: str, attrib: dict[str, str]) -> None:
        self._depth += 1
        if self._depth > MAX_XML_DEPTH:
            raise _invalid("the document XML is nested too deeply")
        if self._skip_from:
            return
        namespace, local = _split(tag)
        if namespace == _MC_NS and local == "Fallback":
            self._skip_from = self._depth
            return
        if namespace in _W_NS:
            self._word_start(local, attrib)
        elif self._image is not None:
            if namespace in _WP_NS and local == "docPr":
                self._image["alt"] = (
                    attrib.get("descr") or attrib.get("title") or self._image["alt"]
                )
            elif namespace in _A_NS and local == "blip":
                embed = _attr(attrib, "embed", _R_NS)
                link = _attr(attrib, "link", _R_NS)
                self._image["rid"] = embed or link
                self._image["linked"] = bool(link and not embed)
            elif namespace == _V_NS and local == "imagedata":
                self._image["rid"] = _attr(attrib, "id", _R_NS)
                self._image["alt"] = attrib.get(
                    "{urn:schemas-microsoft-com:office:office}title", self._image["alt"]
                )

    def _word_start(self, local: str, attrib: dict[str, str]) -> None:
        if local in _SKIPPED or (local == "rPr" and self._in_ppr):
            self._skip_from = self._depth
            return
        val = _attr(attrib, "val", _W_NS)
        if local == "p":
            self._para = _Para()
        elif local == "pPr":
            self._in_ppr = True
        elif local == "rPr":
            self._in_rpr = True
        elif local == "trPr":
            self._in_trpr = True
        elif local == "tcPr":
            self._in_tcpr = True
        elif self._in_ppr and self._para is not None:
            if local == "pStyle":
                self._para.style = (val or "")[:120]
            elif local == "numId":
                self._para.num_id = (val or "")[:16]
            elif local == "ilvl":
                self._para.ilvl = _small_int(val, 0, 0, 8)
            elif local == "outlineLvl":
                self._para.outline = _small_int(val, 9, 0, 9)
        elif self._in_rpr and self._run is not None:
            if local in _RUN_FLAGS and _on(val):
                self._run.flags.add("strike" if local == "dstrike" else local)
            elif local == "vertAlign":
                self._run.vert = (val or "").lower()
        elif self._in_trpr:
            if local == "tblHeader" and _on(val) and self._tables:
                row = self._tables[-1].row
                if row is not None:
                    row.header = True
        elif self._in_tcpr:
            cell = self._tables[-1].cell if self._tables else None
            if cell is not None:
                if local == "gridSpan":
                    cell.span = _small_int(val, 1, 1, MAX_COLUMN_SPAN)
                elif local == "vMerge":
                    cell.merged = (val or "continue").lower() != "restart"
        elif local == "r":
            self._run = _Run()
        elif local == "t":
            self._in_text = True
        elif local == "tab" and self._run is not None:
            self._run.text.append("\t")
        elif local in ("br", "cr") and self._run is not None:
            kind = (_attr(attrib, "type", _W_NS) or "textWrapping").lower()
            if kind == "textwrapping":
                self._flush_run_text()
                self._add_part("<br>", "\n")
        elif local == "noBreakHyphen" and self._run is not None:
            self._run.text.append("‑")
        elif local == "hyperlink":
            self._add_part('<span class="docx-link">', "")
        elif local in ("drawing", "pict", "object"):
            self._image = {"rid": None, "linked": False, "alt": "", "kind": local}
        elif local == "tbl":
            self._start_table()
        elif local == "tr" and self._tables:
            self._tables[-1].row = _Row()
        elif local == "tc" and self._tables:
            cell = _Cell()
            self._tables[-1].cell = cell
            self._containers.append(cell.container)

    def data(self, text: str) -> None:
        if self._skip_from or not self._in_text or self._run is None:
            return
        self._run.text.append(text)

    def end(self, tag: str) -> None:
        depth = self._depth
        self._depth -= 1
        if self._skip_from:
            if depth == self._skip_from:
                self._skip_from = 0
            return
        namespace, local = _split(tag)
        if namespace not in _W_NS:
            return
        if local == "t":
            self._in_text = False
        elif local == "pPr":
            self._in_ppr = False
        elif local == "rPr":
            self._in_rpr = False
        elif local == "trPr":
            self._in_trpr = False
        elif local == "tcPr":
            self._in_tcpr = False
        elif local == "r":
            self._flush_run_text()
            self._run = None
        elif local == "hyperlink":
            self._add_part("</span>", "")
        elif local in ("drawing", "pict", "object"):
            self._end_image()
        elif local == "p":
            self._end_paragraph()
        elif local == "tc" and self._tables:
            self._end_cell()
        elif local == "tr" and self._tables:
            self._end_row()
        elif local == "tbl" and self._tables:
            self._end_table()

    # -- runs and paragraphs -------------------------------------------------

    def _add_part(self, markup: str, plain: str) -> None:
        para = self._para
        if para is None:
            return
        if plain:
            para.plain.append(plain)
        if markup and self._room(len(markup)):
            para.parts.append(markup)

    def _flush_run_text(self) -> None:
        run = self._run
        if run is None or not run.text:
            return
        text = "".join(run.text)
        run.text = []
        markup = html.escape(text, quote=False)
        if run.vert == "superscript":
            markup = f"<sup>{markup}</sup>"
        elif run.vert == "subscript":
            markup = f"<sub>{markup}</sub>"
        for flag, element in (
            ("strike", "s"),
            ("u", "u"),
            ("i", "em"),
            ("b", "strong"),
        ):
            if flag in run.flags:
                markup = f"<{element}>{markup}</{element}>"
        if text.strip() and self._para is not None:
            self._para.visible = True
        self._add_part(markup, text)

    def _end_image(self) -> None:
        image = self._image
        self._image = None
        if image is None or self._para is None:
            return
        self._flush_run_text()
        if not image["rid"] and image["kind"] != "drawing":
            # A VML text box or an OLE object without a preview picture.
            return
        # A DrawingML object with no picture is a chart, SmartArt or a shape:
        # not drawn, but said, so a reader knows something is missing there.
        markup = self._images.tag(
            image["rid"], image["linked"], str(image["alt"] or "")
        )
        self._para.visible = True
        self._add_part(markup, "")

    def _heading(self, para: _Para) -> int | None:
        if para.outline is not None and para.outline < 6:
            return para.outline + 1
        style = self._styles.get(para.style)
        names = [para.style.lower()]
        if style is not None:
            names.insert(0, style.name.lower())
        for name in names:
            match = re.fullmatch(r"heading\s*([1-6])", name)
            if match:
                return int(match.group(1))
            if name == "title":
                return 1
        if style is not None and style.outline is not None and style.outline < 6:
            return style.outline + 1
        return None

    def _list(self, para: _Para) -> tuple[str, int] | None:
        style = self._styles.get(para.style)
        num_id = para.num_id if para.num_id is not None else (style and style.num_id)
        if not num_id or num_id == "0":
            return None
        level = para.ilvl
        if level is None:
            level = style.ilvl if style is not None and style.ilvl is not None else 0
        return ("ol" if self._numbering.ordered(num_id, level) else "ul"), level

    def _end_paragraph(self) -> None:
        para = self._para
        self._para = None
        self._run = None
        if para is None:
            return
        text = "".join(para.plain)
        self.words += count_words(text)
        if not para.visible:
            return
        self.paragraphs += 1
        if self._excerpt_chars < EXCERPT_CHARS and text.strip():
            piece = _squeezed_head(text, EXCERPT_CHARS - self._excerpt_chars)
            self.excerpt.append(piece)
            self._excerpt_chars += len(piece) + 1
        content = "".join(para.parts)
        container = self._containers[-1]
        listed = self._list(para)
        if listed is None:
            self._close_lists(container)
            level = self._heading(para)
            tag = f"h{level}" if level else "p"
            self._emit(f"<{tag}>{content}</{tag}>", 2 * len(tag) + 5)
            return
        tag, level = listed
        opened = ""
        while container.lists and container.lists[-1][1] > level:
            closing, _ = container.lists.pop()
            opened += f"</li></{closing}>"
        if container.lists and container.lists[-1][1] == level:
            if container.lists[-1][0] == tag:
                opened += "</li><li>"
            else:
                closing, _ = container.lists.pop()
                opened += f"</li></{closing}><{tag}><li>"
                container.lists.append((tag, level))
        else:
            opened += f"<{tag}><li>"
            container.lists.append((tag, level))
        self._emit(opened + content, len(opened))

    # -- tables --------------------------------------------------------------

    def _start_table(self) -> None:
        if self._para is not None:
            # A table cannot sit inside a paragraph; Word never writes one.
            self._end_paragraph()
        self._close_lists(self._containers[-1])
        self._tables.append(_Table())

    def _end_cell(self) -> None:
        table = self._tables[-1]
        cell = table.cell
        table.cell = None
        if cell is None:
            return
        if self._containers and self._containers[-1] is cell.container:
            self._containers.pop()
        self._close_lists(cell.container)
        if table.row is None:
            return
        tag = "th" if table.row.header else "td"
        span = f' colspan="{cell.span}"' if cell.span > 1 else ""
        content = "" if cell.merged else "".join(cell.container.out)
        markup = f"<{tag}{span}>{content}</{tag}>"
        if self._room(len(tag) * 2 + len(span) + 5):
            table.row.cells.append(markup)

    def _end_row(self) -> None:
        table = self._tables[-1]
        row = table.row
        table.row = None
        if row is not None and row.cells and self._room(9):
            table.rows.append("<tr>" + "".join(row.cells) + "</tr>")

    def _end_table(self) -> None:
        table = self._tables.pop()
        self.tables += 1
        if table.rows and self._keep_html:
            # The rows were charged as they were built; the rows kept before a
            # cut are shown rather than dropped with the rest of the table.
            self._containers[-1].out.append(
                "<table><tbody>" + "".join(table.rows) + "</tbody></table>"
            )
            self.blocks += 1

    def close(self) -> None:
        while self._tables:
            self._end_table()
        self._close_lists(self._body)

    def body_html(self) -> str:
        return "".join(self._body.out)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _main_part(package: _Package) -> str:
    package_rels = _relationships(package, "")
    main = package_rels.of_type("/officeDocument") or "word/document.xml"
    if main not in package.members:
        if "xl/workbook.xml" in package.members:
            raise _unsupported(
                "this zip archive is an Excel workbook, not a Word document"
            )
        if "ppt/presentation.xml" in package.members:
            raise _unsupported(
                "this zip archive is a PowerPoint deck, not a Word document"
            )
        raise _unsupported("this zip archive is not a Word .docx document")
    return main


def _document_html(title: str, body: str, truncated: bool) -> str:
    cut = (
        f'<p class="docx-cut">{html.escape(_PREVIEW_CUT, quote=False)}</p>'
        if truncated
        else ""
    )
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        f"<title>{html.escape(title, quote=False)}</title>"
        f"<style>{_STYLE}</style></head>"
        f"<body><article>{body}{cut}</article></body></html>"
    )


def central_entries(handle: Any) -> int:
    """An upper bound on the zip's central directory entries, before parsing.

    R1-ART-4: ``zipfile.ZipFile`` builds one ``ZipInfo`` per entry before
    ``MAX_MEMBERS`` can be checked, and an entry is 47 bytes: a file under
    the size cap listed 1.4 million (550 MB, 2 s). Every entry starts with
    the uncompressed signature counted here, so the count bounds them.
    R1-ART-8: the spreadsheet preview counts with it too.
    """

    handle.seek(0)
    count = 0
    tail = b""
    while True:
        chunk = handle.read(1 << 20)
        if not chunk:
            return count
        window = tail + chunk
        count += window.count(_CENTRAL_ENTRY)
        tail = window[-(len(_CENTRAL_ENTRY) - 1) :]


def convert_docx(
    path: Path | str, *, filename: str = "", include_html: bool = True
) -> dict[str, Any]:
    """Convert one ``.docx`` snapshot; ``html`` is present only with ``include_html``."""

    source = Path(path)
    try:
        size = source.stat().st_size
    except OSError as error:
        raise _invalid("the document could not be read") from error
    if size > MAX_DOCX_BYTES:
        raise _too_large(
            f"Word documents larger than {MAX_DOCX_BYTES} bytes are not opened for preview"
        )
    with source.open("rb") as handle:
        magic = handle.read(8)
        if magic.startswith(_OLE2_MAGIC):
            raise _unsupported(
                "legacy binary .doc files (and password-protected documents) are not previewed"
            )
        if not magic.startswith(_ZIP_MAGIC):
            raise _invalid("the file is not a readable .docx (zip) archive")
        if central_entries(handle) > MAX_MEMBERS:
            raise _too_large("the zip archive has too many members to inspect")
        handle.seek(0)
        try:
            archive = zipfile.ZipFile(handle)
        except (
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
            OSError,
            EOFError,
            ValueError,
            NotImplementedError,
        ) as error:
            raise _invalid("the file is not a readable .docx (zip) archive") from error
        try:
            return _convert(archive, filename=filename, include_html=include_html)
        except DocxPreviewError:
            raise
        except (
            zipfile.BadZipFile,
            zipfile.LargeZipFile,
            ElementTree.ParseError,
            OSError,
            EOFError,
            ValueError,
            RuntimeError,
            NotImplementedError,
            zlib.error,
        ) as error:
            raise _invalid(
                "the document is damaged or is not a valid .docx file"
            ) from error
        finally:
            archive.close()


def _convert(
    archive: zipfile.ZipFile, *, filename: str, include_html: bool
) -> dict[str, Any]:
    package = _Package(archive)
    main = _main_part(package)
    rels = _relationships(package, main)
    styles = _Styles()
    styles_part = rels.of_type("/styles")
    if styles_part and styles_part in package.members:
        package.parse(styles_part, styles, MAX_PART_XML_BYTES)
    numbering = _Numbering()
    numbering_part = rels.of_type("/numbering")
    if numbering_part and numbering_part in package.members:
        package.parse(numbering_part, numbering, MAX_PART_XML_BYTES)
    images = _Images(package, rels, enabled=include_html)
    document = _Document(
        styles=styles.styles,
        numbering=numbering,
        images=images,
        keep_html=include_html,
    )
    package.parse(main, document, MAX_DOCUMENT_XML_BYTES)
    result: dict[str, Any] = {
        "kind": "word",
        "format": "docx",
        "word_count": document.words,
        "paragraphs": document.paragraphs,
        "tables": document.tables,
        "images": images.shown if include_html else None,
        "images_omitted": images.omitted if include_html else None,
        "excerpt": "\n".join(document.excerpt),
        "truncated": document.truncated,
    }
    if include_html:
        result["html"] = _document_html(
            filename or "document.docx", document.body_html(), document.truncated
        )
    return result


__all__ = [
    "DocxPreviewError",
    "MAX_DOCX_BYTES",
    "MAX_IMAGE_BYTES",
    "MAX_INFLATED_BYTES",
    "central_entries",
    "convert_docx",
    "count_words",
]
