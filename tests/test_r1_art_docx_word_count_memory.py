"""R1-ART-3: a Word preview must not hold one string per word of a paragraph.

H-104 counted a paragraph's words with `re.findall` and built the card's
excerpt with `" ".join(text.split())` -- two lists of every word, although
the excerpt keeps 600 characters. One paragraph of 9 million words is a
66 KB `.docx` (it compresses ~700x), well inside the 48 MB inflation budget,
yet the summary read -- which an answer card makes by itself for any `.docx`
it links -- peaked at about 800 MB of daemon memory.
"""

from __future__ import annotations

import tracemalloc
import zipfile

from openai4s.server.docx_preview import EXCERPT_CHARS, convert_docx, count_words

_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_WORDS = 1_000_000


def _docx(path, *paragraphs: str) -> None:
    body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
    xml = (
        f'<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{_W}">'
        f"<w:body>{body}</w:body></w:document>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", xml)


def test_one_huge_paragraph_is_read_without_a_list_of_its_words(tmp_path):
    text = "word " * _WORDS
    target = tmp_path / "long.docx"
    _docx(target, text)

    tracemalloc.start()
    try:
        result = convert_docx(target, include_html=False)
        _current, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert result["word_count"] == _WORDS
    assert result["excerpt"] == ("word " * (EXCERPT_CHARS // 5 + 1))[:EXCERPT_CHARS]
    # The 5 MB text is held about twice (the run and the joined paragraph);
    # each list of a million words was ~55 MB more (61 MB peak at 29715e10).
    assert peak < 4 * len(text), f"peak {peak / 2**20:.1f} MB"


def test_the_count_and_the_excerpt_are_unchanged(tmp_path):
    assert count_words("") == 0
    assert count_words("one two  three\tfour\nfive") == 5
    assert count_words("模型 训练") == 4
    assert count_words("RNA-seq — 3 samples, n=3 ...") == 4
    assert count_words("한국어 text") == 4

    paragraphs = ["  Results\t\tsummary  ", "x" * 700, "never reached"]
    target = tmp_path / "short.docx"
    _docx(target, *paragraphs)
    result = convert_docx(target, include_html=False)
    # What `" ".join(text.split())` cut to the room left gave.
    first = " ".join(paragraphs[0].split())
    assert result["excerpt"] == first + "\n" + "x" * (EXCERPT_CHARS - len(first) - 1)
