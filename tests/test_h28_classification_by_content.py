"""H-28: artifacts were classified by extension only.

`figure.pdf` and an empty `empty.txt` were filed as reports; `script.py`,
`analysis.R`, `notebook.ipynb` and `run.log` were working files dropped from
the answer although the user had asked for every file; the PowerPoint the user
asked for was "other". A file the answer cites or the user asks for is now a
deliverable whatever its name, a PDF is a figure or a document by its content
(standard library only: page count and text layer), a PowerPoint is a report,
and an empty file is not a report.
"""

from __future__ import annotations

import hashlib
import zlib
from pathlib import Path

import pytest

from openai4s.config import Config
from openai4s.server.artifact_index import session_file_rows
from openai4s.server.artifact_notes import annotate_completion_rows
from openai4s.server.completions import completion_message
from openai4s.storage.artifacts import file_kind, pdf_is_figure
from openai4s.store import get_store


def _pdf(pages: list[bytes], *, compress: bool = False, producer: str = "") -> bytes:
    """A minimal PDF with one content stream per page."""

    objects = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(len(pages)))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode())
    for i, content in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /Contents {4 + 2 * i} 0 R >>".encode()
        )
        body = zlib.compress(content) if compress else content
        flate = b" /Filter /FlateDecode" if compress else b""
        objects.append(
            b"<< /Length %d%s >>\nstream\n" % (len(body), flate) + body + b"\nendstream"
        )
    if producer:
        objects.append(f"<< /Producer ({producer}) >>".encode())
    out = b"%PDF-1.4\n"
    for number, obj in enumerate(objects, 1):
        out += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    return out + b"trailer << /Root 1 0 R >>\n%%EOF\n"


TEXT = b"BT /F1 12 Tf 72 712 Td (Results of the screen) Tj ET"
DRAWING = b"0 0 m 100 100 l S"


@pytest.mark.parametrize(
    ("pages", "compress", "producer", "figure"),
    [
        ([DRAWING], False, "", True),
        ([DRAWING], True, "", True),
        ([TEXT], False, "", False),
        ([TEXT], True, "", False),
        ([DRAWING, DRAWING], False, "", False),
        ([TEXT], True, "Matplotlib pdf backend v3.9.0", True),
        ([TEXT], False, "R 4.4.1", True),
    ],
)
def test_a_pdf_is_a_figure_or_a_document_by_its_content(
    tmp_path, pages, compress, producer, figure
):
    path = tmp_path / "out.pdf"
    path.write_bytes(_pdf(pages, compress=compress, producer=producer))
    assert pdf_is_figure(path) is figure
    assert file_kind("out.pdf", path=path) == ("image" if figure else "report")


def test_a_matplotlib_pdf_is_a_figure(tmp_path):
    matplotlib = pytest.importorskip("matplotlib")
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    fig = plt.figure()
    plt.plot([1, 2, 3])
    plt.title("Growth")
    fig.savefig(tmp_path / "figure.pdf")
    plt.close(fig)
    assert file_kind("figure.pdf", path=tmp_path / "figure.pdf") == "image"


def test_kinds_by_name_and_emptiness():
    assert file_kind("deck.pptx") == "report"
    assert file_kind("slides.ppt") == "report"
    assert file_kind("empty.txt", size_bytes=0) == "other"
    assert file_kind("notes.txt", size_bytes=12) == "report"
    # Not a PDF after all: the name decides.
    assert file_kind("x.pdf", path="/nonexistent/x.pdf") == "report"


def _rows(store, frame, workspace: Path, files: dict[str, bytes]) -> list[dict]:
    rows = []
    for name, payload in files.items():
        path = workspace / name
        path.write_bytes(payload)
        saved = store.save_artifact(
            path=str(path),
            filename=name,
            content_type="application/octet-stream",
            size_bytes=len(payload),
            checksum=hashlib.sha256(payload).hexdigest(),
            root_frame_id=frame,
            project_id="default",
        )
        rows.append(
            {
                "artifact_id": saved["artifact_id"],
                "version_id": saved["version_id"],
                "filename": name,
                "size_bytes": len(payload),
            }
        )
    return rows


FILES = {
    "figure.pdf": _pdf([DRAWING]),
    "report.pdf": _pdf([TEXT, TEXT]),
    "deck.pptx": b"PK\x03\x04 slides",
    "empty.txt": b"",
    "analysis.py": b"print(1)\n",
    "notebook.ipynb": b"{}",
    "run.log": b"ok\n",
}


def _answer(tmp_path, request: str, completion: dict, files=FILES) -> str:
    store = get_store(Config(data_dir=tmp_path / "data").db_path)
    frame = store.new_frame(kind="turn", project_id="default", status="ready")
    workspace = tmp_path / "ws"
    workspace.mkdir()
    rows = _rows(store, frame, workspace, files)
    annotated = annotate_completion_rows(store, completion, rows, request_text=request)
    marks = store.artifact_role_marks(row["artifact_id"] for row in rows)
    return completion_message(completion, annotated, role_marks=marks)


def _group(text: str, heading: str) -> str:
    after = text.split("- " + heading + "\n", 1)[1]
    return after.split("\n- ", 1)[0]


def test_cited_and_requested_files_are_deliverables_grouped_by_content(tmp_path):
    completion = {
        "output": {
            "summary": "The screen is summarised in report.pdf; analysis.py reruns it.",
            "deliverables": [{"path": "deck.pptx"}],
        }
    }
    text = _answer(tmp_path, "Make a PowerPoint and give me the notebook.", completion)

    assert "deck.pptx" in _group(text, "Reports")
    assert "notebook.ipynb" in _group(text, "Reports")
    assert "report.pdf" in _group(text, "Reports")
    assert "figure.pdf" in _group(text, "Figures")
    assert "empty.txt" not in _group(text, "Reports")
    # The cited script is listed with the deliverables (G-106 folds the
    # ones past the first five); the log nobody asked for is a working file.
    deliverables, working = text.split("Working files", 1)
    assert "analysis.py" in deliverables and "analysis.py" not in working
    assert "run.log" in working


def test_a_cited_script_gets_the_code_group_and_an_empty_file_is_other(tmp_path):
    files = {name: FILES[name] for name in ("deck.pptx", "analysis.py", "empty.txt")}
    completion = {"output": {"summary": "analysis.py builds deck.pptx."}}
    text = _answer(tmp_path, "Summarise the screen.", completion, files)
    assert "deck.pptx" in _group(text, "Reports")
    assert "analysis.py" in _group(text, "Code")
    assert "empty.txt" in _group(text, "Other")
    assert "Working files" not in text


def test_a_request_for_every_file_makes_every_file_a_deliverable(tmp_path):
    text = _answer(tmp_path, "List all the files you wrote, one by one.", {})
    assert "Working files" not in text
    for name in FILES:
        assert name in text


def test_the_session_listing_says_what_the_content_decided(tmp_path):
    figure = tmp_path / "figure.pdf"
    figure.write_bytes(_pdf([DRAWING]))
    rows = [
        {"artifact_id": "a1", "version_id": "v1", "filename": "figure.pdf"},
        {
            "artifact_id": "a2",
            "version_id": "v2",
            "filename": "empty.txt",
            "size_bytes": 0,
        },
        {
            "artifact_id": "a3",
            "version_id": "v3",
            "filename": "table.csv",
            "size_bytes": 4,
        },
    ]
    versions = {
        "a1": [{"version_id": "v1", "snapshot_path": str(figure), "path": str(figure)}],
        "a2": [{"version_id": "v2"}],
        "a3": [{"version_id": "v3"}],
    }
    listed = {r["filename"]: r for r in session_file_rows(rows, versions, None)}
    assert listed["figure.pdf"]["kind"] == "image"
    assert listed["empty.txt"]["kind"] == "other"
    assert "kind" not in listed["table.csv"]
