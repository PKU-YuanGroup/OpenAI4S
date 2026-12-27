from __future__ import annotations

import base64
import hashlib
import io
import itertools
import json
import zipfile
from collections import Counter
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import pytest

from openai4s.artifact_restore import snapshot_file_name
from openai4s.server.notebook_export import NotebookExportService


class _Store:
    def list_branch_messages(self, root_frame_id, *, branch_id=None, limit=None):
        # A session with cells and no conversation. Present rather than absent
        # because the export's port requires it: a store that cannot answer
        # this cannot be exported, and discovering that at runtime behind a
        # `getattr` fallback is how the Inputs section came to render nothing
        # in production while its tests were green.
        assert limit is None, "the export took the store's paging default"
        return []

    def list_cells(self, root_frame_id):
        assert root_frame_id == "root-1"
        return [
            {
                "producing_cell_id": "cell-python",
                "cell_index": 1,
                "state_revision": 11,
                "generation_id": "generation-python-1",
                "kernel_id": "python:gen-1",
                "language": "python",
                "status": "ok",
                "origin": "agent",
                "code": "value = 21 * 2\nprint(value)\n",
                "stdout": "42\n",
                "stderr": "",
                "error": None,
                "figures": ["plot.png"],
                "files_read": ["input.csv"],
                "files_written": ["plot.png"],
                "created_at": 1000,
            },
            {
                "producing_cell_id": "cell-r",
                "cell_index": 2,
                "state_revision": 12,
                "generation_id": "generation-r-1",
                "kernel_id": "r:gen-1",
                "language": "r",
                "status": "error",
                "origin": "user",
                "code": "stop('boom')\n",
                "stdout": "",
                "stderr": "warning\n",
                "error": "Error: boom\ntrace line\n",
                "figures": [],
                "files_read": [],
                "files_written": [],
                "created_at": 2000,
            },
        ]


def test_python_and_r_exports_are_separate_read_only_notebooks():
    service = NotebookExportService(_Store())
    python = service.notebook("root-1", "python")
    r = service.notebook("root-1", "r")

    assert python["nbformat"] == 4
    assert python["metadata"]["kernelspec"]["name"] == "python3"
    assert r["metadata"]["kernelspec"]["name"] == "ir"
    assert len(python["cells"]) == len(r["cells"]) == 1
    py_cell = python["cells"][0]
    assert py_cell["id"] == "cell-python"
    assert py_cell["metadata"]["openai4s"]["history_is_read_only"] is True
    assert py_cell["metadata"]["openai4s"]["state_revision"] == 11
    assert py_cell["metadata"]["openai4s"]["generation_id"] == "generation-python-1"
    assert r["cells"][0]["metadata"]["openai4s"]["state_revision"] == 12
    assert r["cells"][0]["metadata"]["openai4s"]["generation_id"] == "generation-r-1"
    assert py_cell["outputs"][0] == {
        "name": "stdout",
        "output_type": "stream",
        "text": ["42\n"],
    }
    assert "plot.png" in py_cell["outputs"][1]["text"][0]
    r_outputs = r["cells"][0]["outputs"]
    assert [output["output_type"] for output in r_outputs] == ["stream", "error"]
    assert r_outputs[1]["ename"] == "OpenAI4SCellError"
    assert r_outputs[1]["traceback"] == ["Error: boom\n", "trace line\n"]


def test_export_bundle_is_deterministic_and_manifest_checksums_match():
    service = NotebookExportService(_Store())
    first = service.bundle("root-1")
    second = service.bundle("root-1")
    assert first == second

    with zipfile.ZipFile(io.BytesIO(first)) as archive:
        names = sorted(archive.namelist())
        assert names == [
            "manifest.json",
            "root-1.python.ipynb",
            "root-1.r.ipynb",
        ]
        manifest = json.loads(archive.read("manifest.json"))
        for item in manifest["files"]:
            data = archive.read(item["name"])
            assert item["size"] == len(data)
            assert item["sha256"] == hashlib.sha256(data).hexdigest()


def test_unknown_notebook_language_is_rejected():
    with pytest.raises(ValueError, match="python or r"):
        NotebookExportService(_Store()).notebook("root-1", "julia")


# -- the reading form ---------------------------------------------------------


def test_markdown_keeps_both_languages_in_execution_order():
    """The bundle already splits them; splitting is what this must not do.

    A session's record is the interleaving -- which R cell answered which
    Python cell -- and two files cannot carry it. The heading of every cell
    names its index, language and state revision so a reader can cite one.
    """
    service = NotebookExportService(_Store())

    text = service.markdown("root-1").decode("utf-8")

    assert text.index("value = 21 * 2") < text.index("stop('boom')")
    assert "## Cell 1 — python (state revision 11)" in text
    assert "## Cell 2 — r (state revision 12)" in text
    assert "```python" in text and "```r" in text
    assert "42" in text


def test_markdown_calls_a_cell_by_its_number_in_the_notebook():
    """The numbers have gaps on a branch, whose Notebook lacks the other one's Cells."""

    store = _Store()
    first, second = store.list_cells("root-1")
    store.list_cells = lambda _root: [first, {**second, "cell_index": 5}]

    text = NotebookExportService(store).markdown("root-1").decode("utf-8")

    assert "## Cell 1 — python (state revision 11)" in text
    assert "## Cell 5 — r (state revision 12)" in text


def test_markdown_keeps_a_failed_cell_and_says_it_failed():
    """Dropping it would make the document describe a run that went smoothly."""
    service = NotebookExportService(_Store())

    text = service.markdown("root-1").decode("utf-8")

    assert "Error:" in text
    assert "Error: boom" in text
    assert "Stderr:" in text and "warning" in text
    assert "Artifacts: `plot.png`" in text


def test_the_export_descriptor_names_markdown_as_markdown():
    """A `.md` served as `application/zip` is a download nothing will open."""
    service = NotebookExportService(_Store())

    exported = service.export("root-1", language="markdown")

    assert exported["filename"].endswith(".md")
    assert exported["content_type"].startswith("text/markdown")
    assert exported["immutable"] is True
    assert exported["data"] == service.markdown("root-1")


def test_every_export_form_is_named_after_the_session():
    """CLI-2: the clean notebook was "RNA-seq质控与差异分析.ipynb" and the
    Markdown form of the same session "f-7f16ab70f984.md"."""
    service = NotebookExportService(_Store())
    title = "RNA-seq 质控/差异分析"
    names = {
        "markdown": service.export("root-1", language="markdown", title=title),
        "bundle": service.export("root-1", language="bundle", title=title),
        "python": service.export("root-1", language="python", title=title),
        "r": service.export("root-1", language="r", title=title),
    }
    assert {key: value["filename"] for key, value in names.items()} == {
        "markdown": "RNA-seq 质控_差异分析.md",
        "bundle": "RNA-seq 质控_差异分析.notebooks.zip",
        "python": "RNA-seq 质控_差异分析.python.ipynb",
        "r": "RNA-seq 质控_差异分析.r.ipynb",
    }
    # Without a title the frame id still names it, as before.
    assert service.export("root-1", language="markdown")["filename"] == "root-1.md"
    assert service.export("root-1", language="r", title="  ")["filename"] == (
        "root-1.r.ipynb"
    )


# --------------------------------------------------------------------------
# the Inputs section, driven through the REAL Store
# --------------------------------------------------------------------------
#
# The first version of these tests used a hand-written stub exposing
# `artifact_refs` at the top level of a message row. The product does not
# produce that shape: `gateway.update_message_metadata` writes the refs into
# `metadata`, and `list_messages` hands `metadata` back as a JSON *string*. So
# the stub asserted a shape this repository never emits, the export rendered
# nothing at all in production, and the tests were green. A stub's shape is one
# the test author chose; only the real Store's is evidence.


def _real_store(tmp_path):
    from openai4s.config import Config
    from openai4s.store import get_store

    config = Config(data_dir=tmp_path / "data")
    config.ensure_dirs()
    return config, get_store(config.db_path)


def _turn_with_refs(store, root, text, refs):
    """A user message carrying refs exactly as the gateway writes them."""
    message = store.add_message(root_frame_id=root, role="user", content=text)
    message_id = message["message_id"] if isinstance(message, dict) else message
    store.update_message_metadata(message_id, {"artifact_refs": list(refs)})
    return message_id


def _ref(name, version, **extra):
    return {"display_name": name, "version_id": version, **extra}


def test_cell_metadata_lists_bound_read_versions_and_unlinked_reads(tmp_path):
    """P0-3 D7: a Python and an R export say which reads were bound.

    ``files_read`` stays the observed set. ``read_versions`` is what the
    Cell's own edges bind; ``unlinked_reads`` is the rest. An edge another
    Cell recorded onto the same output is not this Cell's evidence.
    """

    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")

    def version(name, payload, cell, inputs=None):
        live = config.data_dir / name
        live.write_bytes(payload)
        return store.record_cell_artifact(
            path=str(live),
            filename=name,
            content_type="text/csv",
            size_bytes=len(payload),
            checksum=hashlib.sha256(payload).hexdigest(),
            producing_cell_id=cell,
            frame_id=root,
            input_version_ids=inputs,
        )["version_id"]

    table = version("table.csv", b"v\n1\n", "cell-r")
    derived = version("table.json", b"{}", "cell-py", inputs=[table])
    store.add_lineage_edge(
        input_version_id=version("other.csv", b"o\n", "cell-other"),
        output_version_id=derived,
        producing_cell_id="cell-other",
        frame_id=root,
    )
    for index, (cell, language, reads, writes) in enumerate(
        (
            ("cell-r", "r", ["in.csv"], ["table.csv"]),
            ("cell-py", "python", ["table.csv", "notes.txt"], ["table.json"]),
        ),
        1,
    ):
        store.log_cell(
            frame_id=root,
            root_frame_id=root,
            code=f"step_{index}()",
            result={"id": cell, "stdout": "", "stderr": "", "error": None},
            cell_index=index,
            kernel_id=language,
            language=language,
            files_read=reads,
            files_written=writes,
        )

    service = NotebookExportService(store)
    python = service.notebook(root, "python")["cells"][0]["metadata"]["openai4s"]
    r_cell = service.notebook(root, "r")["cells"][0]["metadata"]["openai4s"]
    store.close()

    assert python["files_read"] == ["table.csv", "notes.txt"]
    assert python["read_versions"] == [{"version_id": table, "filename": "table.csv"}]
    assert python["unlinked_reads"] == ["notes.txt"]
    assert r_cell["files_read"] == ["in.csv"]
    assert r_cell["read_versions"] == []
    assert r_cell["unlinked_reads"] == ["in.csv"]


def test_markdown_names_the_versions_the_real_store_recorded(tmp_path):
    """The production row shape, not a shape this test invented."""
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    _turn_with_refs(
        store,
        root,
        "compare @cohort.csv#v-aaa111222333 against last week",
        [_ref("cohort.csv", "v-aaa111222333", sha256="f" * 64)],
    )
    _turn_with_refs(
        store, root, "now add @notes.md", [_ref("notes.md", "v-bbb444555666")]
    )

    text = NotebookExportService(store).markdown(root).decode("utf-8")

    assert "## Inputs" in text
    assert "cohort.csv" in text and "v-aaa111222333" in text
    assert "notes.md" in text and "v-bbb444555666" in text


def test_markdown_does_not_export_the_turn_text(tmp_path):
    """Only the provenance. The message body is the researcher's unpublished
    thinking and a different decision from naming the file it pointed at."""
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    _turn_with_refs(
        store, root, "compare against last week", [_ref("cohort.csv", "v-aaa111222333")]
    )

    text = NotebookExportService(store).markdown(root).decode("utf-8")
    assert "against last week" not in text
    assert "cohort.csv" in text


def test_markdown_reads_past_the_stores_default_message_page(tmp_path):
    """`list_branch_messages` defaults to `limit=300`.

    Taking that default drops the inputs of every turn before the last three
    hundred, and a provenance list that is quietly partial is worse than
    absent: a reader cannot tell it is looking at a subset.
    """
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    # The filler comes FIRST. The default page is the *oldest* 300, so a
    # reference in an early turn would survive it and prove nothing -- the
    # reference has to sit past the page boundary for the limit to matter.
    for index in range(320):
        store.add_message(root_frame_id=root, role="user", content=f"filler {index}")
    _turn_with_refs(store, root, "the last turn", [_ref("latest.csv", "v-late000001")])

    text = NotebookExportService(store).markdown(root).decode("utf-8")
    assert "latest.csv" in text
    assert "v-late000001" in text


def test_markdown_deduplicates_by_version_not_by_name(tmp_path):
    """Two turns citing one pinned version are one input, and the same version
    referenced under an alias is still one input -- but two *different*
    versions of one file are two, which is the whole point of pinning."""
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    _turn_with_refs(store, root, "one", [_ref("cohort.csv", "v-same00000001")])
    _turn_with_refs(store, root, "two", [_ref("cohort.csv", "v-same00000001")])
    _turn_with_refs(store, root, "alias", [_ref("cohort-copy.csv", "v-same00000001")])
    _turn_with_refs(store, root, "later", [_ref("cohort.csv", "v-later0000002")])

    text = NotebookExportService(store).markdown(root).decode("utf-8")
    assert text.count("v-same00000001") == 1
    assert text.count("v-later0000002") == 1


def test_markdown_says_nothing_about_inputs_when_there_were_none(tmp_path):
    """An empty section is a claim too -- that the question was asked and the
    answer was none."""
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    store.add_message(root_frame_id=root, role="user", content="no references here")

    text = NotebookExportService(store).markdown(root).decode("utf-8")
    assert "Inputs" not in text


def test_markdown_ignores_metadata_that_is_not_the_expected_shape(tmp_path):
    """Metadata is free-form JSON. A strict parse is what keeps the Inputs
    section a statement about references rather than about whatever else a
    future writer puts in there."""
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    message = store.add_message(root_frame_id=root, role="user", content="x")
    message_id = message["message_id"] if isinstance(message, dict) else message
    store.update_message_metadata(
        message_id,
        {"artifact_refs": ["not-a-dict", {"version_id": "v-noname00001"}, {}]},
    )

    text = NotebookExportService(store).markdown(root).decode("utf-8")
    assert "Inputs" not in text


def test_markdown_says_exactly_how_many_inputs_it_did_not_list(tmp_path):
    """A bounded list that does not admit the bound reads as complete, and a
    remainder that is off by one is a different kind of lie."""
    from openai4s.server import notebook_export

    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    cap = notebook_export._MAX_RENDERED_INPUTS
    refs = [_ref(f"file-{n}.csv", f"v-{n:012d}") for n in range(cap + 7)]
    _turn_with_refs(store, root, "many", refs)

    text = NotebookExportService(store).markdown(root).decode("utf-8")
    assert "and 7 more" in text
    assert "v-000000000000" in text
    # The 201st and everything after it is genuinely absent, not merely
    # uncounted.
    assert f"v-{cap:012d}" not in text


def _fork(store, root, *, branch_id, message_cursor=None):
    checkpoint = store.create_session_checkpoint(
        root_frame_id=root,
        branch_id=root,
        reason="fork base",
        workspace_tree_id="a" * 64,
        action_cursor=0,
        message_cursor=message_cursor,
    )
    store.fork_session_branch(
        root_frame_id=root,
        from_checkpoint_id=checkpoint["checkpoint_id"],
        branch_id=branch_id,
    )
    return branch_id


def test_a_fork_inherits_the_inputs_its_parent_was_given(tmp_path):
    """`list_messages` returns the frame's rows; the branch projector returns
    the branch's. Reading the frame meant a fork's export claimed inputs from
    turns that are not on it, and -- worse -- missed the ones it inherited."""
    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    _turn_with_refs(store, root, "before the fork", [_ref("base.csv", "v-base0000001")])

    # The fork point is a real position in the conversation. Without a
    # `message_cursor` the checkpoint has no position, so the projector cannot
    # tell "before the fork" from "after it" -- every message lands on every
    # branch, inheritance passes for the wrong reason, and isolation is never
    # exercised at all.
    before = store.list_messages(root, limit=None)
    branch = _fork(store, root, branch_id="branch-alt", message_cursor=len(before))

    # One turn on each side of the fork.
    _turn_with_refs(
        store, root, "only on the parent", [_ref("parent.csv", "v-parent00001")]
    )
    child = store.add_message(
        root_frame_id=root,
        role="user",
        content="only on the child",
        branch_id=branch,
    )
    child_id = child["message_id"] if isinstance(child, dict) else child
    store.update_message_metadata(
        child_id, {"artifact_refs": [_ref("child.csv", "v-child000001")]}
    )

    service = NotebookExportService(store)
    inherited = {
        item["version_id"] for item in service._referenced_artifacts(root, branch)
    }
    parent_side = {
        item["version_id"] for item in service._referenced_artifacts(root, root)
    }

    assert "v-base0000001" in inherited, inherited
    assert "v-child000001" in inherited, inherited
    # Isolation, in both directions -- the half a cursorless fork cannot test.
    assert "v-parent00001" not in inherited, inherited
    assert "v-child000001" not in parent_side, parent_side


def test_the_export_asks_for_the_active_branch(tmp_path):
    """End to end through the service the route calls, so the branch actually
    reaches the projector rather than being defaulted away."""
    from openai4s.server.session_domain import SessionDomainService

    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    _turn_with_refs(store, root, "use it", [_ref("cohort.csv", "v-e2e00000001")])

    asked: list = []
    real = store.list_branch_messages

    def spy(root_frame_id, *, branch_id=None, limit=300):
        asked.append((root_frame_id, branch_id, limit))
        return real(root_frame_id, branch_id=branch_id, limit=limit)

    store.list_branch_messages = spy  # type: ignore[method-assign]
    try:
        text = NotebookExportService(store).markdown(root).decode("utf-8")
    finally:
        store.list_branch_messages = real  # type: ignore[method-assign]

    assert asked, "the export never asked the branch projector"
    assert asked[0][1] == root
    assert asked[0][2] is None
    assert "v-e2e00000001" in text
    assert SessionDomainService is not None


def test_the_gateway_markdown_export_carries_the_inputs(tmp_path):
    """Through `SessionDomainService.notebook_export`, which is what the route
    calls -- including its `active_session_branch` lookup.

    The earlier "E2E" spied on the store from a directly-constructed
    `NotebookExportService`. That proves the service passes what it is given
    and says nothing about whether the layer above passes the right branch, or
    calls it at all.
    """
    from openai4s.server.session_domain import SessionDomainService

    _config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="p")
    _turn_with_refs(
        store,
        root,
        "use @cohort.csv#v-gw0000000001",
        [_ref("cohort.csv", "v-gw0000000001")],
    )

    domain = SessionDomainService.__new__(SessionDomainService)
    domain.store = store
    domain.notebooks = NotebookExportService(store)
    exported = domain.notebook_export(root, language="markdown")

    payload = exported.get("data") if isinstance(exported, dict) else exported
    text = payload.decode("utf-8") if isinstance(payload, bytes) else str(payload)
    assert "## Inputs" in text, text[:400]
    assert "cohort.csv" in text
    assert "v-gw0000000001" in text


def test_a_reader_error_is_not_swallowed_into_the_paged_default(tmp_path):
    """The deleted `except TypeError` would have caught this.

    It was written to tolerate a store that will not take `branch_id`. It would
    equally have caught a `TypeError` raised *inside* the reader and fallen
    back to the paged default -- the same silent-partial failure the Inputs
    section exists to avoid, in a shape that is harder to see. A reader that
    breaks must break loudly.
    """

    class _Broken(_Store):
        def list_branch_messages(self, root_frame_id, *, branch_id=None, limit=None):
            raise TypeError("something inside the reader is wrong")

    with pytest.raises(TypeError, match="inside the reader"):
        NotebookExportService(_Broken()).markdown("root-1")


class _CleanStore:
    """One session as a researcher saw it: analysis, a failed attempt, an
    environment probe, the completion RPC, narration and progress lines."""

    def __init__(self) -> None:
        self.cells = [
            {
                "producing_cell_id": "c-plot",
                "cell_index": 4,
                "state_revision": 4,
                "language": "python",
                "status": "ok",
                "visibility": "scientific",
                "code": "ax = df.age.hist()\nplt.savefig('plot.png')\n",
                "stdout": "plotted 120 ages\n",
                "stderr": "",
                "error": None,
                "figures": ["plot.png"],
                "created_at": 1000,
            },
            {
                "producing_cell_id": "c-failed",
                "cell_index": 5,
                "language": "python",
                "status": "error",
                "visibility": "scientific",
                "code": "df.agee.mean()\n",
                "error": "AttributeError: 'DataFrame' object has no attribute 'agee'",
                "created_at": 2000,
            },
            {
                "producing_cell_id": "c-probe",
                "cell_index": 6,
                "language": "python",
                "status": "ok",
                "visibility": "scientific",
                "code": "import sklearn\nprint(sklearn.__version__)\n",
                "stdout": "1.5.0\n",
                "created_at": 2500,
            },
            {
                "producing_cell_id": "c-fetch",
                "cell_index": 7,
                "language": "python",
                "status": "ok",
                "visibility": "scientific",
                "code": "page = host.web_fetch('https://example.org')\n",
                "created_at": 3000,
            },
            {
                "producing_cell_id": "c-scratch",
                "cell_index": 8,
                "language": "python",
                "status": "ok",
                "visibility": "scratch",
                "code": "x = 1\n",
                "created_at": 3500,
            },
            {
                "producing_cell_id": "c-submit",
                "cell_index": 9,
                "language": "python",
                "status": "ok",
                "visibility": "scientific",
                "code": "host.submit_output({'summary': 'done'})\n",
                "created_at": 4000,
            },
            {
                "producing_cell_id": "c-r",
                "cell_index": 10,
                "language": "r",
                "status": "ok",
                "visibility": "scientific",
                "code": "summary(cars)\n",
                "created_at": 4500,
            },
        ]

    def list_cells(self, root_frame_id, *, branch_id=None):
        return list(self.cells)

    def list_branch_messages(self, root_frame_id, *, branch_id=None, limit=None):
        return [
            {
                "message_id": "m-user",
                "role": "user",
                "content": "plot ages",
                "created_at": 500,
            },
            {
                "message_id": "m-plan",
                "role": "assistant",
                "content": "First I plot the age distribution.",
                "created_at": 999,
            },
            {
                "message_id": "m-progress",
                "role": "assistant",
                "content": "I have prepared a Python cell and am running it now; "
                "its actual output will be recorded in the Notebook.",
                "created_at": 998,
            },
            {
                "message_id": "m-status",
                "role": "assistant",
                "content": "The cell finished. Output:\n```text\nplotted\n```",
                "created_at": 1001,
            },
            {
                "message_id": "m-final",
                "role": "assistant",
                "content": "Ages are right-skewed; see [plot.png](/api/artifacts/a1).",
                "created_at": 5000,
            },
        ]

    def list_artifacts(self, query):
        return [
            {"artifact_id": "a1", "root_frame_id": "root-1", "filename": "plot.png"}
        ]

    def list_versions(self, artifact_id):
        return [
            {
                "version_id": "v-plot",
                "producing_cell_id": "c-plot",
                "filename": "plot.png",
                "created_at": 1000,
                "ordinal": 1,
            }
        ]

    def get_frame(self, frame_id):
        return {"frame_id": frame_id, "root_frame_id": frame_id}


_PNG = b"\x89PNG\r\n\x1a\n" + b"pixels"


def test_the_clean_notebook_is_one_a_person_can_read_and_rerun():
    """NB-1: the export was the raw execution log -- failed cells, probes, the
    completion RPC, no figures, no narration. The clean form keeps the analysis
    that ran, embeds its figures, interleaves the agent's narration as
    Markdown, and says what it left out."""
    reads: list[str] = []

    def read(version_id):
        reads.append(version_id)
        return _PNG

    service = NotebookExportService(_CleanStore(), read_version_bytes=read)
    exported = service.export(
        "root-1", language="python", variant="clean", title="Age QC / 年龄"
    )
    document = json.loads(exported["data"])

    assert exported["filename"] == "Age QC _ 年龄.ipynb"
    assert exported["content_type"] == "application/x-ipynb+json"
    kinds = [cell["cell_type"] for cell in document["cells"]]
    assert kinds == ["markdown", "code", "markdown", "code", "code", "markdown"]
    header, stub, plan, plot, fetch, final = document["cells"]
    assert "1 failed and 2 diagnostic" in "".join(header["source"])
    assert stub["metadata"]["openai4s"] == {"stub": "host"}
    assert "".join(plan["source"]).startswith("First I plot")
    # Progress lines and the user's own words are not narration.
    text = json.dumps(document)
    assert "I have prepared a Python cell" not in text
    assert "The cell finished" not in text
    assert "plot ages" not in text
    # Renumbered, figure embedded, links into the daemon flattened.
    assert [plot["execution_count"], fetch["execution_count"]] == [1, 2]
    images = [o for o in plot["outputs"] if o["output_type"] == "display_data"]
    assert images and images[0]["data"]["image/png"] == base64.b64encode(_PNG).decode()
    assert reads == ["v-plot"]
    assert "".join(fetch["source"]).startswith(
        "# Needs an OpenAI4S kernel: host.web_fetch"
    )
    assert "".join(final["source"]).strip() == "Ages are right-skewed; see plot.png."
    cells_text = json.dumps(document["cells"])
    for gone in ("agee", "sklearn", "submit_output", "x = 1", "summary(cars)"):
        assert gone not in cells_text
    assert document["metadata"]["openai4s"]["left_out"] == {
        "failed_cells": 1,
        "diagnostic_cells": 2,
    }


def test_the_clean_notebook_leaves_out_cells_that_only_keep_the_books():
    """NB-4: the cleaned export kept ``host.env.list`` / ``host.todo_write``
    cells while its header said "0 diagnostic cells". A cell that only keeps
    the session's books is diagnostic; one that also analyses stays."""

    def cell(cell_id: str, index: int, code: str) -> dict:
        return {
            "producing_cell_id": cell_id,
            "cell_index": index,
            "language": "python",
            "status": "ok",
            "visibility": "scientific",
            "code": code,
            "stdout": "{'ok': True}\n",
            "created_at": 3000 + index,
        }

    store = _CleanStore()
    store.cells += [
        cell("c-envs", 20, 'host.env.list(["openpyxl", "scipy"])\n'),
        cell("c-todos", 21, 'host.todo_write([{"content": "QC"}])\n'),
        cell("c-install", 22, 'host.env.create("work", ["statsmodels"])\n'),
        cell(
            "c-step",
            23,
            'import sys\nprint(sys.version)\nhost.plan_update("s1", "completed")\n',
        ),
        cell("c-mixed", 24, "host.todo_write(todos)\nprint(df.describe())\n"),
    ]
    service = NotebookExportService(store, read_version_bytes=lambda _v: None)
    document = service.clean_notebook("root-1", title="QC")

    kept = [
        cell["metadata"]["openai4s"]["producing_cell_id"]
        for cell in document["cells"]
        # M-61's `host` stub cell leads the code cells; it was produced by no cell.
        if cell["cell_type"] == "code"
        and "producing_cell_id" in cell["metadata"]["openai4s"]
    ]
    assert kept == ["c-plot", "c-fetch", "c-mixed"]
    assert document["metadata"]["openai4s"]["left_out"] == {
        "failed_cells": 1,
        "diagnostic_cells": 6,
    }
    assert "1 failed and 6 diagnostic" in "".join(document["cells"][0]["source"])
    text = json.dumps(document["cells"])
    for gone in ("host.env.list", "host.env.create", "plan_update"):
        assert gone not in text

    # The raw execution log is the record and still has every cell.
    raw = json.loads(service.export("root-1", language="python")["data"])
    raw_ids = {c["metadata"]["openai4s"]["producing_cell_id"] for c in raw["cells"]}
    assert {"c-envs", "c-todos", "c-install", "c-step", "c-mixed"} <= raw_ids


def test_the_clean_notebook_lists_a_figure_it_cannot_embed():
    service = NotebookExportService(_CleanStore(), read_version_bytes=lambda _v: None)
    document = service.clean_notebook("root-1")
    plot = next(
        c
        for c in document["cells"]
        if c["cell_type"] == "code" and "stub" not in c["metadata"]["openai4s"]
    )
    assert not [o for o in plot["outputs"] if o["output_type"] == "display_data"]
    assert "[OpenAI4S artifacts] plot.png" in json.dumps(plot["outputs"])


def test_raw_exports_are_unchanged_by_the_clean_variant():
    store = _CleanStore()
    raw = json.loads(
        NotebookExportService(store).export("root-1", language="python")["data"]
    )
    assert len(raw["cells"]) == 6  # every python cell, including the failed one
    assert "variant" not in raw["metadata"]["openai4s"]


def test_the_default_download_is_one_ipynb_unless_both_languages_remain():
    """M-61: the default download was a zip with an empty r.ipynb. One
    language gives one .ipynb; a zip only when Python and R cells both
    remain after cleaning."""
    store = _CleanStore()
    both = NotebookExportService(store).export(
        "root-1", variant="clean", title="Age QC"
    )
    assert both["filename"] == "Age QC.notebooks.zip"
    assert both["content_type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(both["data"])) as archive:
        assert sorted(archive.namelist()) == [
            "Age QC.python.ipynb",
            "Age QC.r.ipynb",
            "manifest.json",
        ]
        r_doc = json.loads(archive.read("Age QC.r.ipynb"))
        assert "summary(cars)" in json.dumps(r_doc["cells"])

    store.cells = [cell for cell in store.cells if cell["language"] == "python"]
    single = NotebookExportService(store).export(
        "root-1", variant="clean", title="Age QC"
    )
    assert single["filename"] == "Age QC.ipynb"
    assert json.loads(single["data"])["metadata"]["openai4s"]["language"] == "python"

    # An R cell that failed leaves nothing to re-run: no R notebook either.
    store.cells.append(
        {
            "producing_cell_id": "c-r-failed",
            "cell_index": 11,
            "language": "r",
            "status": "error",
            "code": "stop('x')\n",
            "error": "Error: x",
            "created_at": 4600,
        }
    )
    assert (
        NotebookExportService(store)
        .export("root-1", variant="clean")["filename"]
        .endswith(".ipynb")
    )


def test_the_raw_bundle_has_no_empty_r_notebook():
    store = _CleanStore()
    store.cells = [cell for cell in store.cells if cell["language"] == "python"]
    with zipfile.ZipFile(
        io.BytesIO(NotebookExportService(store).bundle("root-1"))
    ) as archive:
        assert sorted(archive.namelist()) == ["manifest.json", "root-1.python.ipynb"]


def test_the_clean_notebook_runs_outside_openai4s():
    """M-61: the first cell calling host.* stopped the notebook with a
    NameError outside OpenAI4S. The stub cell turns those calls into no-ops,
    and leaves a real `host` alone."""
    store = _CleanStore()
    store.cells = [
        cell for cell in store.cells if cell["producing_cell_id"] == "c-fetch"
    ] + [
        {
            "producing_cell_id": "c-env",
            "cell_index": 12,
            "language": "python",
            "status": "ok",
            # Uses what it read, so NB-4 keeps it (a bare listing is left out).
            "code": "envs = host.env.list(kind='python')\n"
            "names = [e for e in (envs or [])]\nprint(len(names))\n",
            "created_at": 3100,
        }
    ]
    document = NotebookExportService(store).clean_notebook("root-1", "python")
    namespace: dict = {}
    for cell in document["cells"]:
        if cell["cell_type"] == "code":
            exec("".join(cell["source"]), namespace)  # noqa: S102 - our own export
    assert namespace["page"] is None and namespace["envs"] is None

    real = object()
    kept = {"host": real}
    exec("".join(document["cells"][1]["source"]), kept)  # noqa: S102
    assert kept["host"] is real


def test_a_background_cell_is_marked_in_the_clean_notebook():
    store = _CleanStore()
    store.cells = [
        {
            "producing_cell_id": "exec-a1e3fc96632d",
            "cell_index": 3,
            "language": "python",
            "kernel_id": "python — background",
            "status": "ok",
            "code": "print('fit done')\n",
            "stdout": "fit done\n",
            "created_at": 900,
        }
    ]
    document = NotebookExportService(store).clean_notebook("root-1", "python")
    code = next(c for c in document["cells"] if c["cell_type"] == "code")
    assert "".join(code["source"]).startswith("# Ran as a background task")


def test_the_route_serves_the_clean_notebook_under_the_session_title(tmp_path):
    """Through the real route: `variant=clean` reaches the service, the saved
    name is the session title (RFC 5987, so a Chinese title survives), and an
    unknown variant or a clean bundle is refused rather than guessed."""
    import uuid

    from openai4s.config import Config, LLMConfig
    from openai4s.server import gateway as gateway_mod
    from openai4s.server.contract import API_ROOT

    class _Hub:
        def emitter(self, root_frame_id):
            return lambda event: None

        def broadcast(self, root_frame_id, event):
            return None

    cfg = Config(
        data_dir=tmp_path / "data", llm=LLMConfig(provider="deepseek", api_key="k")
    )
    cfg.ensure_dirs()
    token = "tok-03-" + uuid.uuid4().hex
    (cfg.data_dir / "access-token").write_text(token, encoding="utf-8")
    runner = gateway_mod.SessionRunner(cfg, _Hub(), start_idle_sweeper=False)
    try:
        handler_cls = gateway_mod.make_handler(cfg, _Hub(), runner)
        root = runner.store.new_frame(kind="turn", project_id="default", status="done")
        runner.store.update_frame(root, name="年龄 QC")
        sent: list[tuple] = []

        def get(query):
            handler = object.__new__(handler_cls)
            handler.headers = {gateway_mod._TOKEN_HEADER: token, "Content-Length": "0"}
            handler.path = f"{API_ROOT}/frames/{root}/notebook/export?{query}"
            handler.command = "GET"
            handler.close_connection = False
            handler._correlation_id = "req-nb1"
            handler._send = lambda code, body, ctype, extra=None: sent.append(
                (code, body, ctype, extra or {})
            )
            handler._json = lambda obj, code=200: sent.append((code, obj, "json", {}))
            handler._route("GET")
            return sent[-1]

        code, body, ctype, extra = get("variant=clean")
        assert code == 200 and ctype == "application/x-ipynb+json"
        assert (
            "filename*=UTF-8''%E5%B9%B4%E9%BE%84%20QC.ipynb"
            in extra["Content-Disposition"]
        )
        assert json.loads(body)["metadata"]["openai4s"]["variant"] == "clean"
        assert get("variant=bogus")[0] == 400
        assert get("variant=clean&language=bundle")[0] == 400
        raw_code, raw_body, _ctype, _extra = get("language=python")
        assert raw_code == 200
        assert "variant" not in json.loads(raw_body)["metadata"]["openai4s"]

        # A session nobody renamed is shown by its summary; so is its file.
        runner.store.update_frame(root, name="", task_summary="Cohort QC")
        _code, _body, _ctype, extra = get("variant=clean")
        assert 'filename="Cohort QC.ipynb"' in extra["Content-Disposition"]
    finally:
        runner.close()


# --------------------------------------------------------------------------
# the output list: which version of which file each Cell left behind
# --------------------------------------------------------------------------
#
# Through the real Store wherever the join is what is tested, for the reason
# given at the Inputs section: a stub's rows are the ones its author chose.


def _saved(config, store, frame, cell, name, payload, **fields):
    """A file a Cell wrote, recorded and frozen; returns the row to expect."""
    checksum = hashlib.sha256(payload).hexdigest()
    # Named after the file, as every capture names its copy.
    frozen = config.data_dir / "frozen" / snapshot_file_name(checksum[:12], name)
    frozen.parent.mkdir(exist_ok=True)
    frozen.write_bytes(payload)
    saved = store.record_cell_artifact(
        path=str(config.data_dir / "work" / name),
        filename=name,
        content_type=None,
        size_bytes=len(payload),
        checksum=checksum,
        producing_cell_id=cell,
        frame_id=frame,
        snapshot_path=str(frozen),
        **fields,
    )
    return {key: saved[key] for key in ("filename", "artifact_id", "version_id")}


def _ran(store, root, cell, index, *, language="python", **fields):
    result = {"id": cell, "stdout": "", "stderr": "", "error": None}
    result.update(fields.pop("result", {}))
    store.log_cell(
        frame_id=root,
        root_frame_id=root,
        code=f"step_{index}()",
        result=result,
        cell_index=index,
        kernel_id=language,
        language=language,
        **fields,
    )


def _listed(document):
    """Cell id -> its output list, for the Cells of a notebook that ran."""
    ran = [
        cell["metadata"]["openai4s"]
        for cell in document["cells"]
        if "producing_cell_id" in cell["metadata"].get("openai4s", {})
    ]
    return {cell["producing_cell_id"]: cell["output_versions"] for cell in ran}


def _logged(store, frame):
    """The same, as the execution log the Workbench shows has it."""
    from openai4s.server.execution_views import ExecutionViewService

    view = ExecutionViewService(store=store, format_timestamp=str)
    return {
        entry["producing_cell_id"]: [
            {key: row[key] for key in ("filename", "artifact_id", "version_id")}
            for row in entry["output_artifacts"]
        ]
        for entry in view.execution_log(frame)["entries"]
    }


def _domain(config, store):
    from openai4s.server.session_domain import SessionDomainService

    def workspace(_root, branch):
        path = config.data_dir / "workspaces" / branch
        path.mkdir(parents=True, exist_ok=True)
        return path

    return SessionDomainService(store, data_dir=config.data_dir, workspace=workspace)


def _downloads(domain, root, language="python"):
    """The raw and the clean notebook, as the export route serves them."""
    return [
        json.loads(
            domain.notebook_export(root, language=language, variant=variant)["data"]
        )
        for variant in (None, "clean")
    ]


def test_both_exports_list_the_versions_each_cell_left_behind(tmp_path):
    """Two Cells that wrote one file name each list their own version, and a
    Cell that wrote it twice lists the file it left behind. The raw and the
    clean notebook agree with each other and with the execution log."""
    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    save = partial(_saved, config, store, root)
    first = save("py-1", "table.csv", b"dose\n1\n")
    figure = save("py-1", "figures/dose.png", _PNG)
    second = save("py-2", "table.csv", b"dose\n2\n")
    draft = save("py-3", "fit.csv", b"draft\n")
    final = save("py-3", "fit.csv", b"final\n")
    # The same bytes again: no new version, but this Cell wrote the file too.
    again = save("py-4", "fit.csv", b"final\n", reuse_matching_head=True)
    from_r = save("r-1", "counts.csv", b"gene\nTP53\n")
    for index, cell in enumerate(("py-1", "r-1", "py-2", "py-3", "py-4", "py-5"), 1):
        _ran(store, root, cell, index, language="r" if cell == "r-1" else "python")

    # One Artifact each time, so the file name alone cannot tell them apart.
    assert first["artifact_id"] == second["artifact_id"]
    assert first["version_id"] != second["version_id"]
    assert draft["artifact_id"] == final["artifact_id"]
    assert draft["version_id"] != final["version_id"]
    assert again == final

    python = {
        "py-1": [figure, first],
        "py-2": [second],
        "py-3": [final],
        "py-4": [final],
        "py-5": [],
    }
    r = {"r-1": [from_r]}
    service = NotebookExportService(store)
    for language, expected in (("python", python), ("r", r)):
        assert _listed(service.notebook(root, language)) == expected
        assert _listed(service.clean_notebook(root, language)) == expected
    assert _logged(store, root) == {**python, **r}


def test_the_output_list_does_not_shrink_the_input_record(tmp_path):
    """A Cell wrote a draft from one file and the final from another. It left
    one version behind and read two."""
    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    save = partial(_saved, config, store, root)
    dose = save("py-1", "dose.csv", b"dose\n1\n")
    fit = save("py-1", "fit.json", b"{}")
    save("py-2", "report.csv", b"draft\n", input_version_ids=[dose["version_id"]])
    final = save(
        "py-2", "report.csv", b"final\n", input_version_ids=[fit["version_id"]]
    )
    _ran(store, root, "py-1", 1)
    _ran(store, root, "py-2", 2, files_read=["dose.csv", "fit.json", "notes.txt"])

    cell = NotebookExportService(store).notebook(root, "python")["cells"][1]
    metadata = cell["metadata"]["openai4s"]

    assert metadata["output_versions"] == [final]
    assert sorted(metadata["read_versions"], key=lambda row: row["filename"]) == [
        {"filename": "dose.csv", "version_id": dose["version_id"]},
        {"filename": "fit.json", "version_id": fit["version_id"]},
    ]
    assert metadata["unlinked_reads"] == ["notes.txt"]


def test_what_the_clean_notebook_cannot_embed_is_still_in_the_list(tmp_path):
    """An over-limit figure and a table appear by name only, and the name does
    not say which version it was."""
    from openai4s.server import notebook_export

    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    save = partial(_saved, config, store, root)
    payloads = {
        "small.png": _PNG,
        "big.png": _PNG + b"\0" * notebook_export._MAX_EMBED_BYTES,
        "table.csv": b"dose\n1\n",
    }
    rows = {name: save("py-1", name, data) for name, data in payloads.items()}
    frozen = {rows[name]["version_id"]: data for name, data in payloads.items()}
    _ran(store, root, "py-1", 1)

    service = NotebookExportService(store, read_version_bytes=frozen.get)
    document = service.clean_notebook(root)
    [cell] = [c for c in document["cells"] if c["cell_type"] == "code"]

    figure, names = cell["outputs"]
    assert figure["metadata"]["openai4s"]["version_id"] == (
        rows["small.png"]["version_id"]
    )
    assert names["text"] == ["[OpenAI4S artifacts] big.png, table.csv"]
    listed = {"py-1": [rows["big.png"], rows["small.png"], rows["table.csv"]]}
    assert _listed(document) == listed
    assert _listed(service.notebook(root, "python")) == listed


def test_a_version_whose_bytes_are_gone_is_still_listed(tmp_path):
    """The list says which version a Cell left behind, not that the bytes can
    still be read."""
    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    figure = _saved(config, store, root, "py-1", "dose.png", _PNG)
    _ran(store, root, "py-1", 1)
    domain = _domain(config, store)

    raw, clean = _downloads(domain, root)
    assert _listed(raw) == _listed(clean) == {"py-1": [figure]}
    [shown] = clean["cells"][-1]["outputs"]
    assert shown["output_type"] == "display_data"

    Path(store.version_meta(figure["version_id"])["snapshot_path"]).unlink()

    raw, clean = _downloads(domain, root)
    assert _listed(raw) == _listed(clean) == {"py-1": [figure]}
    [named] = clean["cells"][-1]["outputs"]
    assert named["text"] == ["[OpenAI4S artifacts] dose.png"]


def test_switching_branch_lists_only_the_cells_of_the_open_branch(tmp_path):
    """Three Cells wrote one file name: before the fork, on the root after it,
    and on the fork. Each download lists the shared Cell and its own."""
    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default", status="ready")
    domain = _domain(config, store)
    save = partial(_saved, config, store, root)
    shared = save("py-shared", "table.csv", b"dose\n1\n")
    _ran(store, root, "py-shared", 1)
    base = domain.create_checkpoint(root, reason="fork base")["checkpoint_id"]
    fork = domain.fork_branch(root, from_checkpoint_id=base)["branch_id"]
    on_root = save("py-root", "table.csv", b"dose\n2\n")
    _ran(store, root, "py-root", 2)
    on_fork = save("py-fork", "table.csv", b"dose\n3\n")
    _ran(store, root, "py-fork", 3)
    turn = store.append_action_group(
        root_frame_id=root, branch_id=fork, turn_id="turn-fork", kind="code"
    )
    store.allocate_execution_attempt(
        group_id=turn["group_id"], producing_cell_id="py-fork"
    )

    for document in _downloads(domain, root):
        assert document["metadata"]["openai4s"]["branch_id"] == root
        assert _listed(document) == {"py-shared": [shared], "py-root": [on_root]}

    domain.publish_activation(
        root, branch_id=fork, checkpoint_id=base, expected_current_branch_id=root
    )
    for document in _downloads(domain, root):
        assert document["metadata"]["openai4s"]["branch_id"] == fork
        assert _listed(document) == {"py-shared": [shared], "py-fork": [on_fork]}


def test_a_sub_agents_notebook_lists_what_its_own_cells_wrote(tmp_path):
    """The Cell that delegated registers a sub-agent's files, so their versions
    name that Cell. The sub-agent's notebook lists each under the Cell that
    wrote it last, as the Notebook view does, or under none if that Cell is one
    the notebook leaves out."""
    from openai4s.agent.cell_record import DelegatedCellRecorder

    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    kid = store.new_frame(parent_id=root, kind="delegate", name="kid", depth=1)
    _ran(store, root, "py-1", 1)
    for cell, language, error, written in (
        ("kid-1", "python", None, ["dose.png", "fit.csv", "counts.csv"]),
        ("kid-2", "python", "ValueError: bad dose\n", ["fit.csv", "draft.csv"]),
        ("kid-3", "r", None, ["counts.csv"]),
        ("kid-4", "python", None, ["draft.csv"]),
    ):
        DelegatedCellRecorder(store, kid).after(
            SimpleNamespace(language=language, code=f"step('{cell}')"),
            None,
            {"id": cell, "stdout": "", "error": error, "files_written": written},
        )
    save = partial(_saved, config, store, kid, root_frame_id=root)
    # kid-2 saved this one itself. What kid-4 wrote over it is not saved yet,
    # so nothing says which version kid-4 left.
    draft = save("kid-2", "draft.csv", b"draft\n")
    figure = save("py-1", "dose.png", _PNG)
    fit = save("py-1", "fit.csv", b"fit\n")
    counts = save("py-1", "counts.csv", b"gene\nTP53\n")

    service = NotebookExportService(
        store, read_version_bytes={figure["version_id"]: _PNG}.get
    )
    raw = {"kid-1": [figure], "kid-2": [draft, fit], "kid-4": []}
    clean = service.clean_notebook(kid, "python")
    assert _logged(store, kid) == {**raw, "kid-3": [counts]}
    assert _listed(service.notebook(kid, "python")) == raw
    assert _listed(clean) == {"kid-1": [figure], "kid-4": []}
    assert _listed(service.notebook(kid, "r")) == {"kid-3": [counts]}
    assert _listed(service.clean_notebook(kid, "r")) == {"kid-3": [counts]}
    # So the clean notebook shows the sub-agent's figure, as a session's does.
    [cell] = [c for c in clean["cells"] if c.get("execution_count") == 1]
    assert [o["output_type"] for o in cell["outputs"]] == ["display_data"]
    # The Cell that delegated still lists them all.
    assert _listed(service.notebook(root, "python")) == {"py-1": [counts, figure, fit]}

    # Renamed since, one of them to the name another Cell wrote: the lists show
    # the names of today, each under the Cell that wrote the file.
    figure = {**figure, "filename": "old.png"}
    counts = {**counts, "filename": "dose.png"}
    for row in (figure, counts):
        old = store.version_meta(row["version_id"])["path"]
        store.move_artifact(
            row["artifact_id"],
            row["filename"],
            old_path=old,
            new_path=str(Path(old).with_name(row["filename"])),
        )
    clean = service.clean_notebook(kid, "python")
    assert _logged(store, kid) == {**raw, "kid-1": [figure], "kid-3": [counts]}
    assert _listed(clean) == {"kid-1": [figure], "kid-4": []}
    assert _listed(service.clean_notebook(kid, "r")) == {"kid-3": [counts]}
    [cell] = [c for c in clean["cells"] if c.get("execution_count") == 1]
    assert [o["output_type"] for o in cell["outputs"]] == ["display_data"]


@pytest.mark.parametrize("variant", [None, "clean"])
def test_the_same_record_exports_to_the_same_zip(tmp_path, variant):
    """Byte for byte, also after a restart, and with checksums that match."""
    from openai4s.store import Store

    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    save = partial(_saved, config, store, root)
    # Saved in an order that is not the order they are listed in.
    later = save("py-1", "z.csv", b"z\n")
    first = save("py-1", "a.csv", b"a\n")
    from_r = save("r-1", "counts.csv", b"gene\nTP53\n")
    _ran(store, root, "py-1", 1)
    _ran(store, root, "r-1", 2, language="r")

    exported = NotebookExportService(store).export(root, variant=variant)
    assert exported["data"] == (
        NotebookExportService(store).export(root, variant=variant)["data"]
    )
    store.close()
    reopened = Store(config.db_path)
    assert exported["data"] == (
        NotebookExportService(reopened).export(root, variant=variant)["data"]
    )
    reopened.close()

    listed = {}
    with zipfile.ZipFile(io.BytesIO(exported["data"])) as archive:
        for item in json.loads(archive.read("manifest.json"))["files"]:
            data = archive.read(item["name"])
            assert item["size"] == len(data)
            assert item["sha256"] == hashlib.sha256(data).hexdigest()
            listed.update(_listed(json.loads(data)))
    assert listed == {"py-1": [first, later], "r-1": [from_r]}


def test_a_failed_cell_keeps_its_error_and_lists_what_it_had_written(tmp_path):
    config, store = _real_store(tmp_path)
    root = store.new_frame(kind="turn", project_id="default")
    written = _saved(config, store, root, "py-1", "partial.csv", b"dose\n1\n")
    error = "Traceback (most recent call last):\nValueError: bad dose\n"
    _ran(store, root, "py-1", 1, result={"stdout": "row 1\n", "error": error})

    service = NotebookExportService(store)
    [cell] = service.notebook(root, "python")["cells"]

    assert cell["metadata"]["openai4s"]["status"] == "error"
    assert cell["metadata"]["openai4s"]["output_versions"] == [written]
    assert cell["outputs"] == [
        {"name": "stdout", "output_type": "stream", "text": ["row 1\n"]},
        {
            "ename": "OpenAI4SCellError",
            "evalue": "Traceback (most recent call last):",
            "output_type": "error",
            "traceback": [
                "Traceback (most recent call last):\n",
                "ValueError: bad dose\n",
            ],
        },
    ]
    # The clean form still leaves the Cell out, and says so.
    clean = service.clean_notebook(root)
    assert _listed(clean) == {}
    assert clean["metadata"]["openai4s"]["left_out"]["failed_cells"] == 1


def test_a_cell_with_no_confirmed_version_lists_none():
    """``plot.png`` is a name the Cell reported. A store that cannot say which
    version that was, and a Cell old enough to have no id, confirm nothing."""
    for document in (
        NotebookExportService(_Store()).notebook("root-1", "python"),
        NotebookExportService(_Store()).clean_notebook("root-1", "python"),
    ):
        assert _listed(document) == {"cell-python": []}
        assert "plot.png" in json.dumps(document["cells"])

    store = _CleanStore()
    store.cells = [{"cell_index": 3, "code": "y = 2\n", "created_at": 900}]
    service = NotebookExportService(store)
    assert _listed(service.notebook("root-1", "python")) == {"export-3": []}
    assert _listed(service.clean_notebook("root-1", "python")) == {"clean-1": []}


def test_only_the_cells_that_ran_carry_an_output_list():
    document = NotebookExportService(_CleanStore()).clean_notebook("root-1", "python")

    header, stub, plan, plot, fetch, final = document["cells"]
    assert stub["metadata"] == {"openai4s": {"stub": "host"}}
    assert header["metadata"] == plan["metadata"] == final["metadata"] == {}
    assert plot["metadata"]["openai4s"]["output_versions"] == [
        {"filename": "plot.png", "artifact_id": "a1", "version_id": "v-plot"}
    ]
    assert fetch["metadata"]["openai4s"]["output_versions"] == []


def test_the_output_list_has_one_order_and_no_repeats():
    from openai4s.server.notebook_export import _output_versions

    expected = [
        {"filename": "a.csv", "artifact_id": "a-1", "version_id": "v-3"},
        {"filename": "a.csv", "artifact_id": "a-2", "version_id": "v-1"},
        {"filename": "a.csv", "artifact_id": "a-2", "version_id": "v-2"},
        {"filename": "b.csv", "artifact_id": "a-1", "version_id": "v-1"},
    ]
    rows = [{**row, "url": f"/versions/{row['version_id']}"} for row in expected]
    for shuffled in itertools.permutations([*rows, dict(rows[0])]):
        assert _output_versions(shuffled) == expected


@pytest.mark.parametrize("variant", [None, "clean"])
@pytest.mark.parametrize(
    "reader",
    [
        "get_frame",
        "list_artifacts",
        "list_versions",
        "list_artifact_capture_observations",
    ],
)
def test_an_export_that_cannot_read_the_outputs_fails(reader, variant):
    """An empty list says no version is confirmed. A read that failed has not
    said that, so it must not turn into one."""
    store = _CleanStore()

    def broken(*_args, **_kwargs):
        raise OSError("disk I/O error")

    setattr(store, reader, broken)
    with pytest.raises(OSError, match="disk I/O error"):
        NotebookExportService(store).export(
            "root-1", language="python", variant=variant
        )


class _CountedStore(_CleanStore):
    """Counts how often an export reads the Artifact records."""

    def __init__(self, extra_cells):
        super().__init__()
        self.reads = Counter()
        self.cells += [
            {
                "producing_cell_id": f"c-extra-{index}",
                "cell_index": 20 + index,
                "code": f"y{index} = {index}\n",
                "created_at": 6000 + index,
                "language": "python",
            }
            for index in range(extra_cells)
        ]

    def list_artifacts(self, query):
        self.reads["list_artifacts"] += 1
        return super().list_artifacts(query)

    def list_versions(self, artifact_id):
        self.reads["list_versions"] += 1
        return super().list_versions(artifact_id)

    def list_artifact_capture_observations(self, *, artifact_id):
        self.reads["list_artifact_capture_observations"] += 1
        return []

    def lineage_inputs(self, version_id, *, producing_cell_id=None):
        self.reads["lineage_inputs"] += 1
        return []


@pytest.mark.parametrize("extra_cells", [0, 100])
def test_the_raw_notebook_asks_for_the_output_list_once(monkeypatch, extra_cells):
    """One batch however many Cells there are. The input record keeps a read of
    its own: it needs every version a Cell wrote, not only the last."""
    from openai4s.server import execution_sources

    asked = []
    real = execution_sources.output_artifact_bindings

    def recorded(*args, **kwargs):
        asked.append("last versions" if kwargs.get("newest_only") else "all versions")
        return real(*args, **kwargs)

    monkeypatch.setattr(execution_sources, "output_artifact_bindings", recorded)
    store = _CountedStore(extra_cells)
    document = NotebookExportService(store).notebook("root-1", "python")

    assert sorted(asked) == ["all versions", "last versions"]
    assert store.reads == {
        "list_artifacts": 2,
        "list_versions": 2,
        "list_artifact_capture_observations": 2,
        "lineage_inputs": 1,
    }
    assert len(_listed(document)) == 6 + extra_cells


@pytest.mark.parametrize("extra_cells", [0, 100])
def test_the_clean_notebook_reads_the_outputs_once(extra_cells):
    """It shares the raw notebook's document metadata, and must not build that
    notebook's Cells, with their own reads, only to throw them away."""
    store = _CountedStore(extra_cells)
    document = NotebookExportService(store).clean_notebook("root-1", "python")

    assert store.reads == {
        "list_artifacts": 1,
        "list_versions": 1,
        "list_artifact_capture_observations": 1,
    }
    assert len(_listed(document)) == 2 + extra_cells


def test_both_exports_describe_the_document_the_same_way():
    """The clean notebook says what the raw one says, plus three keys."""
    service = NotebookExportService(_CleanStore())
    specs = {
        "python": (
            {
                "display_name": "Python (OpenAI4S export)",
                "language": "python",
                "name": "python3",
            },
            {
                "file_extension": ".py",
                "mimetype": "text/x-python",
                "name": "python",
            },
        ),
        "r": (
            {"display_name": "R (OpenAI4S export)", "language": "R", "name": "ir"},
            {"file_extension": ".r", "mimetype": "text/x-r-source", "name": "R"},
        ),
    }
    left_out = {
        "python": {"failed_cells": 1, "diagnostic_cells": 2},
        "r": {"failed_cells": 0, "diagnostic_cells": 0},
    }
    for language, (kernelspec, language_info) in specs.items():
        about = {
            "root_frame_id": "root-1",
            "branch_id": "root-1",
            "language": language,
            "history_is_read_only": True,
            "completion_contract": "host.submit_output from Python scientific cells",
        }
        clean_about = {
            **about,
            "variant": "clean",
            "left_out": left_out[language],
            "raw_export": "language=bundle (the execution log, every cell)",
        }
        for document, expected in (
            (service.notebook("root-1", language), about),
            (service.clean_notebook("root-1", language), clean_about),
        ):
            assert document.pop("cells")
            assert document == {
                "metadata": {
                    "kernelspec": kernelspec,
                    "language_info": language_info,
                    "openai4s": expected,
                },
                "nbformat": 4,
                "nbformat_minor": 5,
            }
