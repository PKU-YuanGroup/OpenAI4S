"""R1-ART-10: genomics text formats are typed as text, binary data formats as bytes.

`_guess_ctype` is the one type table for captured and served Artifacts. It
fell through to `mimetypes` for the genomics formats, which typed `.vcf` as a
vCard (`text/x-vcard`: Safari offers to import a variant call file into
Contacts), let the host's `mime.types` type `.bed` as a RealVNC file, and
typed `.sam`, `.gff`, `.gtf` and `.fastq` as `application/octet-stream`, so a
link downloaded them and `.sam`/`.fq` got the "no preview" renderer. Binary
formats stay `application/octet-stream` whatever the host's `mime.types` says.
"""

from __future__ import annotations

import mimetypes

import pytest

from openai4s.server.gateway import _declare_text_charset, _guess_ctype
from openai4s.server.renderers import RendererRegistry

_TEXT = "text/plain; charset=utf-8"


@pytest.mark.parametrize(
    "name,renderer",
    [
        ("calls.vcf", "genome-track"),
        ("peaks.bed", "genome-track"),
        ("signal.bedgraph", "genome-track"),
        ("genes.gff", "genome-track"),
        ("genes.gff3", "genome-track"),
        ("genes.gtf", "genome-track"),
        ("reads.fastq", "sequence"),
        ("proteins.faa", "sequence"),
        ("genome.fna", "sequence"),
        ("reads.fq", "text"),
        ("aligned.sam", "text"),
        ("CALLS.VCF", "genome-track"),
    ],
)
def test_genomics_text_formats_are_text(name, renderer):
    ctype = _guess_ctype(name)
    assert ctype == _TEXT
    assert _declare_text_charset(ctype) == _TEXT
    chosen = RendererRegistry().select({"filename": name, "content_type": ctype})
    assert chosen["renderer"]["renderer_id"] == renderer


@pytest.mark.parametrize(
    "name",
    [
        "reads.bam",
        "reads.bam.bai",
        "reads.cram",
        "adata.h5ad",
        "fit.rds",
        "session.RData",
        "objects.rda",
        "table.parquet",
    ],
)
def test_binary_data_formats_are_bytes_whatever_the_host_says(name, monkeypatch):
    # A host mime.types may map any extension; the table must not depend on it.
    suffix = "." + name.rsplit(".", 1)[1].lower()
    monkeypatch.setitem(mimetypes.types_map, suffix, "text/html")
    assert mimetypes.guess_type(name)[0] == "text/html"

    assert _guess_ctype(name) == "application/octet-stream"
    chosen = RendererRegistry().select(
        {"filename": name, "content_type": _guess_ctype(name)}
    )
    assert chosen["renderer"]["renderer_id"] == "download"


def test_a_host_mapping_does_not_retype_a_genomics_text_format(monkeypatch):
    monkeypatch.setitem(mimetypes.types_map, ".bed", "application/vnd.realvnc.bed")
    assert _guess_ctype("peaks.bed") == _TEXT
