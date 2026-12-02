"""Artifact kind → safe scientific renderer selection.

The registry contains metadata only; it does not import scientific libraries or
execute artifact content.  The static UI uses the returned renderer ID to pick
an already-vendored/view-only component.  Every projection retains immutable
artifact/version/provenance identifiers so a visualization cannot drift away
from the bytes it represents.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from pathlib import PurePosixPath
from typing import Any, Iterable, Mapping


@dataclass(frozen=True)
class Renderer:
    renderer_id: str
    label: str
    kinds: tuple[str, ...] = ()
    content_types: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    interactive: bool = False
    sandboxed: bool = True
    capabilities: tuple[str, ...] = ("view",)

    def public(self) -> dict[str, Any]:
        return asdict(self)


#: H-103: plain-text configuration and source files the workbench already shows
#: as text (its ``TEXT_EXT``). Without them a ``config.yaml`` fell through to
#: the download renderer, so the header said "No built-in preview" above the
#: text the client drew anyway. Formats with a viewer of their own (Markdown,
#: LaTeX, notebooks, sequences) are not listed here.
_TEXT_SOURCE_EXTENSIONS: tuple[str, ...] = (
    ".text",
    ".yaml",
    ".yml",
    ".toml",
    ".ini",
    ".cfg",
    ".conf",
    ".env",
    ".jl",
    ".js",
    ".ts",
    ".sh",
    ".bash",
    ".zsh",
    ".bib",
    ".xml",
    ".css",
    ".sql",
    ".c",
    ".cc",
    ".cpp",
    ".h",
    ".hpp",
    ".java",
    ".go",
    ".rs",
    ".rb",
    ".php",
    ".nwk",
    ".nb",
)

#: The types a tool may stamp on YAML/TOML; Python's ``mimetypes`` has none.
_TEXT_CONFIG_CONTENT_TYPES: tuple[str, ...] = (
    "application/yaml",
    "application/x-yaml",
    "text/yaml",
    "text/x-yaml",
    "application/toml",
)


#: A capability name here is a promise to whoever reads the artifact that the
#: viewer can do that thing with it.  ``compare_versions`` was declared on five
#: renderers while no version-comparison UI exists anywhere, so it is removed
#: rather than left standing as an aspiration: a wrong claim about scientific
#: output is worse than a missing one, because it is believed.
DEFAULT_RENDERERS: tuple[Renderer, ...] = (
    Renderer(
        "molecule-3d",
        "3D molecular structure",
        kinds=("molecule_3d", "protein_structure", "structure"),
        content_types=("chemical/x-pdb", "chemical/x-mmcif"),
        extensions=(".pdb", ".cif", ".mmcif", ".ent", ".xyz"),
        interactive=True,
        capabilities=("view", "rotate", "style", "annotate"),
    ),
    Renderer(
        "chemistry-2d",
        "2D chemistry",
        kinds=("molecule_2d", "chemical_structure"),
        content_types=(
            "chemical/x-mdl-sdfile",
            "chemical/x-mdl-molfile",
            "chemical/x-daylight-smiles",
        ),
        extensions=(".mol", ".mol2", ".sdf", ".smi", ".smiles"),
        interactive=True,
        capabilities=("view", "annotate"),
    ),
    Renderer(
        "genome-track",
        "Genome track",
        kinds=("genome_track", "genomics"),
        extensions=(".bed", ".bedgraph", ".gff", ".gff3", ".gtf", ".vcf"),
        interactive=True,
        capabilities=("view", "zoom", "annotate"),
    ),
    Renderer(
        "sequence",
        "Biological sequence",
        kinds=("sequence", "protein_sequence", "dna_sequence", "rna_sequence"),
        extensions=(".fa", ".fasta", ".faa", ".fna", ".fastq"),
        capabilities=("view", "copy", "annotate"),
    ),
    Renderer(
        "msa",
        "Multiple sequence alignment",
        kinds=("msa", "alignment"),
        extensions=(".aln", ".a2m", ".a3m", ".sto", ".stockholm"),
        interactive=True,
        capabilities=("view", "scroll", "color_scheme", "annotate"),
    ),
    Renderer(
        "table",
        "Data table",
        kinds=("table", "dataframe", "dataset"),
        content_types=("text/csv", "text/tab-separated-values"),
        # Delimited text only in the default (flag-off) catalog.  ``.parquet``
        # is added to this renderer only when the official workbench is on
        # *and* the optional Parquet engine is importable; otherwise it stays
        # on the download renderer.  ``sort``/``filter``/``profile``/``export``
        # follow the same gate: the flag-off viewer is still one static capped
        # table, so those names must not appear until the workbench is on.
        extensions=(".csv", ".tsv"),
        interactive=True,
        capabilities=("view",),
    ),
    # ART-11: both viewers show the first rows that ``preview-table`` returns
    # (sheet names too, for a workbook) and nothing more, hence only ``view``.
    # Legacy binary ``.xls`` has no parser and stays on the download renderer.
    Renderer(
        "spreadsheet",
        "Excel workbook",
        kinds=("spreadsheet", "workbook"),
        content_types=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        extensions=(".xlsx",),
        interactive=True,
        capabilities=("view",),
    ),
    # H-104: a read-only preview the server converts with the standard library
    # (``docx_preview``) into inert HTML. ``view`` only: nothing is editable.
    # Legacy binary ``.doc`` has no parser and stays on the download renderer.
    Renderer(
        "word",
        "Word document",
        kinds=("word", "docx"),
        content_types=(
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        extensions=(".docx",),
        interactive=False,
        capabilities=("view",),
    ),
    Renderer(
        "compressed",
        "Compressed file (gzip)",
        kinds=("compressed",),
        content_types=("application/gzip", "application/x-gzip"),
        extensions=(".gz",),
        interactive=True,
        capabilities=("view",),
    ),
    Renderer(
        "image",
        "Image",
        kinds=("image", "figure", "plot"),
        content_types=("image/png", "image/jpeg", "image/webp", "image/svg+xml"),
        extensions=(".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"),
        interactive=True,
        capabilities=("view", "zoom", "annotate"),
    ),
    # H-100: the browser's own <audio> player over the same-origin byte route.
    # ``view`` only: playback is the native control, nothing more is claimed.
    Renderer(
        "audio",
        "Audio",
        kinds=("audio", "sound"),
        content_types=(
            "audio/wav",
            "audio/x-wav",
            "audio/wave",
            "audio/vnd.wave",
            "audio/mpeg",
            "audio/mp3",
            "audio/ogg",
            "audio/opus",
            "audio/flac",
            "audio/x-flac",
            "audio/mp4",
            "audio/x-m4a",
            "audio/mp4a-latm",
            "audio/aac",
            "audio/x-aac",
            "audio/webm",
        ),
        extensions=(
            ".wav",
            ".mp3",
            ".ogg",
            ".oga",
            ".opus",
            ".flac",
            ".m4a",
            ".aac",
            ".weba",
        ),
        interactive=True,
        capabilities=("view",),
    ),
    Renderer(
        "pdf",
        "PDF document",
        # ``report`` also belongs to the markdown renderer; since ``kind`` wins
        # over content-type and pdf precedes markdown, keeping it here routed
        # every markdown/text report to the PDF viewer.  Real PDFs still match
        # via content-type/extension.
        kinds=("pdf", "paper"),
        content_types=("application/pdf",),
        extensions=(".pdf",),
        interactive=True,
        capabilities=("view", "search", "annotate"),
    ),
    Renderer(
        "html-preview",
        "Sandboxed HTML preview",
        kinds=("html", "web_page"),
        content_types=("text/html",),
        extensions=(".html", ".htm"),
        interactive=True,
        capabilities=("view",),
    ),
    Renderer(
        "latex",
        "LaTeX source",
        kinds=("latex", "equation"),
        content_types=("application/x-tex",),
        extensions=(".tex",),
        capabilities=("view", "copy"),
    ),
    Renderer(
        "markdown",
        "Markdown",
        kinds=("markdown", "report", "note"),
        content_types=("text/markdown",),
        extensions=(".md", ".markdown", ".rst"),
        capabilities=("view", "search", "copy"),
    ),
    Renderer(
        "notebook",
        "Jupyter notebook (read-only)",
        # A saved `.ipynb` is a container whose extension is authoritative.
        # ``_match`` checks that extension before the generic ``kind`` loop,
        # because a saved notebook captured by a tool that stamped kind
        # ``text``/``code`` (or content type ``application/json``) would
        # otherwise render as a source dump and never reach this preview.
        # Read-only by construction: the viewer renders saved sources/outputs
        # and never executes a cell, loads a widget/HTML/SVG output or requests
        # another resource; ``copy`` is the code-cell copy button.
        kinds=("notebook", "jupyter_notebook"),
        content_types=("application/x-ipynb+json",),
        extensions=(".ipynb",),
        interactive=False,
        capabilities=("view", "copy"),
    ),
    Renderer(
        "text",
        "Plain text",
        kinds=("text", "log", "code"),
        content_types=("text/plain", "application/json") + _TEXT_CONFIG_CONTENT_TYPES,
        extensions=(".txt", ".log", ".json", ".jsonl", ".py", ".r")
        + _TEXT_SOURCE_EXTENSIONS,
        capabilities=("view", "search", "copy"),
    ),
    Renderer(
        "download",
        "Binary artifact",
        kinds=("binary", "model", "checkpoint"),
        # Columnar binary formats live here, not on the table renderer: with no
        # parser in-tree the only true statement about them is "download".
        extensions=(
            ".pt",
            ".pth",
            ".ckpt",
            ".onnx",
            ".bin",
            ".npz",
            ".parquet",
            ".arrow",
            ".feather",
            ".xls",
        ),
        interactive=False,
        capabilities=("metadata", "versions", "provenance"),
    ),
)


#: Content types that name no format, only "text" or "bytes".
_GENERIC_CONTENT_TYPES = frozenset({"text/plain", "application/octet-stream"})


_WORKBENCH_TABLE_CAPABILITIES = (
    "view",
    "sort",
    "filter",
    "profile",
    "export",
)


def _catalog_renderers(
    *,
    workbench_enabled: bool,
    parquet_available: bool,
    renderers: Iterable[Renderer],
) -> tuple[Renderer, ...]:
    """Project the static catalog through the live workbench/Parquet posture.

    Under-claiming is the allowed direction: a missing engine or a flag-off
    process never advertises ``table``/``profile``/``parquet``. A present
    engine is still not advertised unless the workbench itself is on, because
    ``GET .../table`` answers 403 when the flag is off.
    """

    parquet_on_table = bool(workbench_enabled and parquet_available)
    projected: list[Renderer] = []
    for renderer in renderers:
        if renderer.renderer_id == "table":
            extensions = renderer.extensions
            if parquet_on_table and ".parquet" not in extensions:
                extensions = extensions + (".parquet",)
            extra = ("parquet",) if parquet_on_table else ()
            capabilities = (
                _WORKBENCH_TABLE_CAPABILITIES + extra
                if workbench_enabled
                else renderer.capabilities
            )
            projected.append(
                replace(renderer, extensions=extensions, capabilities=capabilities)
            )
            continue
        if renderer.renderer_id == "download":
            extensions = renderer.extensions
            if parquet_on_table:
                extensions = tuple(item for item in extensions if item != ".parquet")
            projected.append(replace(renderer, extensions=extensions))
            continue
        projected.append(renderer)
    return tuple(projected)


class RendererRegistry:
    def __init__(
        self,
        renderers: Iterable[Renderer] | None = None,
        *,
        workbench_enabled: bool = False,
        parquet_available: bool | None = None,
    ) -> None:
        from openai4s.server.table_profile import parquet_engine_available

        source = DEFAULT_RENDERERS if renderers is None else tuple(renderers)
        parquet_ok = (
            parquet_engine_available()
            if parquet_available is None
            else bool(parquet_available)
        )
        self._workbench_enabled = bool(workbench_enabled)
        self._parquet_available = parquet_ok
        # A caller-supplied catalog is taken as already honest; only the
        # default catalog is projected through the workbench/Parquet gate.
        self._renderers = (
            _catalog_renderers(
                workbench_enabled=self._workbench_enabled,
                parquet_available=self._parquet_available,
                renderers=source,
            )
            if renderers is None
            else source
        )
        ids = [item.renderer_id for item in self._renderers]
        if len(ids) != len(set(ids)):
            raise ValueError("renderer IDs must be unique")

    def select(self, artifact: Mapping[str, Any]) -> dict[str, Any]:
        """Return one renderer projection bound to an immutable version."""

        renderer, reason = self._match(artifact)
        return {
            "renderer": renderer.public(),
            "matched_by": reason,
            "artifact_id": artifact.get("artifact_id"),
            "version_id": artifact.get("version_id")
            or artifact.get("latest_version_id"),
            "filename": artifact.get("filename"),
            "content_type": artifact.get("content_type"),
            "provenance": {
                "producing_cell_id": artifact.get("producing_cell_id"),
                "lineage_available": bool(
                    artifact.get("lineage")
                    or artifact.get("lineage_edges")
                    or artifact.get("producing_cell_id")
                ),
            },
            "trusted_html": False,
        }

    def catalog(self) -> list[dict[str, Any]]:
        return [renderer.public() for renderer in self._renderers]

    def _match(self, artifact: Mapping[str, Any]) -> tuple[Renderer, str]:
        metadata = artifact.get("metadata")
        kind = str(
            artifact.get("kind")
            or (metadata.get("kind") if isinstance(metadata, Mapping) else "")
            or ""
        ).lower()
        content_type = str(artifact.get("content_type") or "").lower().split(";", 1)[0]
        extension = PurePosixPath(str(artifact.get("filename") or "")).suffix.lower()
        # A saved `.ipynb` is identified by its extension before the generic
        # ``kind`` loop: a capturing tool may have stamped kind ``text``/``code``
        # (or content type ``application/json``), which would otherwise route
        # the file to the plain-text renderer and never reach the notebook
        # preview. Only the notebook renderer declares ``.ipynb``, so this
        # narrow pre-pass cannot capture a non-notebook artifact. A `.gz` or
        # `.xlsx` is a container in the same sense (ART-11): an upload
        # registered before gzip typing stored `x.csv.gz` as ``text/csv``,
        # which sent gzip bytes to the table renderer. A `.docx` is a zip too
        # (H-104): a tool that stamped kind ``report`` on it would otherwise
        # hand its bytes to the Markdown viewer.
        for container_id in ("notebook", "compressed", "spreadsheet", "word"):
            container = next(
                (item for item in self._renderers if item.renderer_id == container_id),
                None,
            )
            if (
                container is not None
                and extension
                and extension in container.extensions
            ):
                return container, "extension"
        for renderer in self._renderers:
            if kind and kind in renderer.kinds:
                return renderer, "kind"
        # A generic type says "text" or "bytes", not which format; the
        # extension says more. `.fasta` is served as `text/plain`, and that
        # matched the plain-text renderer before the extension could pick the
        # sequence viewer (SCI-27). A specific type still wins as before.
        generic = content_type in _GENERIC_CONTENT_TYPES
        if not generic:
            for renderer in self._renderers:
                if content_type and content_type in renderer.content_types:
                    return renderer, "content_type"
        for renderer in self._renderers:
            if extension and extension in renderer.extensions:
                return renderer, "extension"
        if generic:
            for renderer in self._renderers:
                if content_type in renderer.content_types:
                    return renderer, "content_type"
        fallback = next(
            item for item in self._renderers if item.renderer_id == "download"
        )
        return fallback, "fallback"


__all__ = ["DEFAULT_RENDERERS", "Renderer", "RendererRegistry"]
